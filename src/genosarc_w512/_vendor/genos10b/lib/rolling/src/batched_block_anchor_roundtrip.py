#!/usr/bin/env python3
"""Batched stepwise block-anchor FASTA roundtrip prototype.

This is a real archive roundtrip path, unlike step_batch_block_benchmark.py.
It keeps decoder-style stepwise prediction inside each block, but advances
multiple independent anchored blocks in one GPU batch.
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import json
import math
import sys
import time
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from block_anchor_fasta_archive_codec import (  # noqa: E402
    BASE_TO_SYMBOL,
    SYMBOL_TO_BASE,
    ArithmeticDecoder,
    ArithmeticEncoder,
    BlockMeta,
    CodecStats,
    build_block_tasks,
    decode_block,
    decode_compact_block_index,
    encode_block,
    encode_compact_block_index,
    encode_symbol,
    make_blob,
    pack_acgt,
    read_archive,
    raw_side_sample,
    stable_cdf_from_logits,
    write_archive_v2b,
)
from full_fasta_range_archive_probe import read_fasta_sample, reconstruct_full_fasta  # noqa: E402
from streaming_fasta_archive_codec import (  # noqa: E402
    decode_symbol,
    load_codec_model,
    release_model,
    setup_deterministic,
    sha256_hex,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Batched block-anchor roundtrip prototype.")
    parser.add_argument("--model", required=True)
    parser.add_argument("--fasta", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--max-sequence-chars", type=int, default=2_000_000)
    parser.add_argument("--block-size", type=int, default=8192)
    parser.add_argument("--anchor-len", type=int, default=64)
    parser.add_argument("--per-gpu-batch", type=int, default=96)
    parser.add_argument("--cdf-bits", type=int, default=6)
    parser.add_argument("--temperature", type=float, default=1.0)
    parser.add_argument("--side-compression", default="brotli_11")
    parser.add_argument("--device", choices=["cuda", "cpu"], default="cuda")
    parser.add_argument("--dtype", choices=["auto", "bf16", "fp16", "fp32"], default="fp32")
    parser.add_argument("--trust-remote-code", action="store_true")
    parser.add_argument("--base-token-ids", default=None)
    parser.add_argument("--deterministic", action=argparse.BooleanOptionalAction, default=False)
    parser.add_argument("--strict-deterministic", action="store_true")
    parser.add_argument("--cdf-tie-eps", type=float, default=0.0)
    parser.add_argument("--progress-every-waves", type=int, default=1)
    return parser.parse_args()


def model_args(args: argparse.Namespace) -> SimpleNamespace:
    return SimpleNamespace(
        model=args.model,
        device=args.device,
        dtype=args.dtype,
        trust_remote_code=args.trust_remote_code,
        base_token_ids=args.base_token_ids,
        alphabet="ACGT",
    )


def cleanup_model(model: Any, device: str) -> None:
    release_model(model, device)
    gc.collect()
    if device == "cuda":
        try:
            import torch

            torch.cuda.empty_cache()
        except Exception:
            pass


def block_items_from_acgt(acgt: bytes, block_size: int, anchor_len: int) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    packed_anchor_offset = 0
    for index, start in enumerate(range(0, len(acgt), block_size)):
        payload = acgt[start : start + block_size]
        anchor_start = max(0, start - anchor_len)
        anchor = acgt[anchor_start:start]
        anchor_packed = pack_acgt(anchor)
        items.append(
            {
                "index": index,
                "acgt_start": start,
                "payload": payload,
                "anchor": anchor,
                "anchor_packed": anchor_packed,
                "anchor_offset": packed_anchor_offset,
            }
        )
        packed_anchor_offset += len(anchor_packed)
    return items


def finish_counts(
    predicted: int,
    nll_float: float,
    nll_quantized: float,
    true_prob_sum: float,
) -> Dict[str, float]:
    return {
        "predicted": predicted,
        "nll_float": nll_float,
        "nll_quantized": nll_quantized,
        "true_prob_sum": true_prob_sum,
    }


def encode_anchored_wave(
    model,
    device: str,
    base_to_id: Dict[str, int],
    alphabet_ids,
    items: Sequence[Dict[str, Any]],
    cdf_bits: int,
    temperature: float,
    cdf_tie_eps: float,
) -> Tuple[List[bytes], Dict[str, float]]:
    import torch

    total_freq = 1 << cdf_bits
    batch = len(items)
    if batch == 0:
        return [], finish_counts(0, 0.0, 0.0, 0.0)
    anchor_lens = {len(item["anchor"]) for item in items}
    if len(anchor_lens) != 1 or 0 in anchor_lens:
        raise ValueError("batched anchored wave requires equal non-empty anchor lengths")

    payloads = [item["payload"] for item in items]
    max_len = max(len(payload) for payload in payloads)
    encoders = [ArithmeticEncoder() for _ in items]
    predicted = 0
    nll_float = 0.0
    nll_quantized = 0.0
    true_prob_sum = 0.0

    anchor_ids = [[base_to_id[chr(raw)] for raw in item["anchor"]] for item in items]
    with torch.inference_mode():
        input_ids = torch.tensor(anchor_ids, dtype=torch.long, device=device)
        outputs = model(input_ids=input_ids, use_cache=True)
        logits = outputs.logits[:, -1, :]
        past = outputs.past_key_values

        for offset in range(max_len):
            next_token_ids = [base_to_id["A"]] * batch
            need_next = False
            for row, payload in enumerate(payloads):
                if offset >= len(payload):
                    continue
                symbol = BASE_TO_SYMBOL[chr(payload[offset])]
                counts, probs = stable_cdf_from_logits(
                    logits[row],
                    alphabet_ids,
                    temperature,
                    cdf_bits,
                    cdf_tie_eps,
                )
                encode_symbol(encoders[row], counts, symbol, total_freq)
                predicted += 1
                true_prob = max(probs[symbol], 1e-45)
                nll_float += -math.log2(true_prob)
                nll_quantized += -math.log2(counts[symbol] / total_freq)
                true_prob_sum += true_prob
                if offset < len(payload) - 1:
                    next_token_ids[row] = base_to_id[chr(payload[offset])]
                    need_next = True
            if need_next:
                step_ids = torch.tensor(next_token_ids, dtype=torch.long, device=device).view(batch, 1)
                outputs = model(input_ids=step_ids, past_key_values=past, use_cache=True)
                logits = outputs.logits[:, -1, :]
                past = outputs.past_key_values

    return [encoder.finish() for encoder in encoders], finish_counts(
        predicted,
        nll_float,
        nll_quantized,
        true_prob_sum,
    )


def encode_archive_batched(args: argparse.Namespace) -> Dict[str, Any]:
    start_total = time.time()
    out_dir = Path(args.out_dir)
    archive = out_dir / "sample.batched.gfarcb"
    sample = read_fasta_sample(Path(args.fasta), args.max_sequence_chars)
    acgt = sample["acgt"]
    items = block_items_from_acgt(acgt, args.block_size, args.anchor_len)
    print(
        "[BATCHED_READ] "
        f"total={sample['total_sequence_chars']} acgt={len(acgt)} blocks={len(items)}",
        flush=True,
    )

    model, _, base_to_id, alphabet_ids = load_codec_model(model_args(args))
    block_ranges = bytearray()
    packed_anchors = bytearray().join(item["anchor_packed"] for item in items)
    blocks: List[BlockMeta] = []
    total_predicted = 0
    total_float_nll = 0.0
    total_quantized_nll = 0.0
    total_true_prob = 0.0
    encode_start = time.time()

    try:
        if items:
            first = items[0]
            range_offset = len(block_ranges)
            block_start = time.time()
            (
                range_bytes,
                first_symbol,
                predicted,
                float_nll,
                quantized_nll,
                true_prob_sum,
            ) = encode_block(
                model,
                args.device,
                base_to_id,
                alphabet_ids,
                first["payload"],
                first["anchor"],
                args.cdf_bits,
                args.temperature,
                args.cdf_tie_eps,
            )
            block_ranges.extend(range_bytes)
            total_predicted += predicted
            total_float_nll += float_nll
            total_quantized_nll += quantized_nll
            total_true_prob += true_prob_sum
            blocks.append(
                BlockMeta(
                    index=int(first["index"]),
                    acgt_start=int(first["acgt_start"]),
                    payload_len=len(first["payload"]),
                    anchor_bases=len(first["anchor"]),
                    anchor_offset=int(first["anchor_offset"]),
                    anchor_bytes=len(first["anchor_packed"]),
                    range_offset=range_offset,
                    range_bytes=len(range_bytes),
                    first_symbol=first_symbol,
                    encoded_symbols=predicted,
                    payload_sha256=hashlib.sha256(first["payload"]).hexdigest(),
                )
            )
            print(
                "[BATCHED_ENCODE_FIRST] "
                f"block=1/{len(items)} predicted={predicted} "
                f"block_elapsed={time.time() - block_start:.1f}s",
                flush=True,
            )

        anchored = items[1:]
        for wave_index, offset in enumerate(range(0, len(anchored), args.per_gpu_batch), start=1):
            wave_items = anchored[offset : offset + args.per_gpu_batch]
            range_offset_start = len(block_ranges)
            wave_start = time.time()
            wave_ranges, wave_stats = encode_anchored_wave(
                model,
                args.device,
                base_to_id,
                alphabet_ids,
                wave_items,
                args.cdf_bits,
                args.temperature,
                args.cdf_tie_eps,
            )
            wave_predicted = int(wave_stats["predicted"])
            for item, range_bytes in zip(wave_items, wave_ranges):
                range_offset = len(block_ranges)
                block_ranges.extend(range_bytes)
                blocks.append(
                    BlockMeta(
                        index=int(item["index"]),
                        acgt_start=int(item["acgt_start"]),
                        payload_len=len(item["payload"]),
                        anchor_bases=len(item["anchor"]),
                        anchor_offset=int(item["anchor_offset"]),
                        anchor_bytes=len(item["anchor_packed"]),
                        range_offset=range_offset,
                        range_bytes=len(range_bytes),
                        first_symbol=255,
                        encoded_symbols=len(item["payload"]),
                        payload_sha256=hashlib.sha256(item["payload"]).hexdigest(),
                    )
                )
            total_predicted += wave_predicted
            total_float_nll += float(wave_stats["nll_float"])
            total_quantized_nll += float(wave_stats["nll_quantized"])
            total_true_prob += float(wave_stats["true_prob_sum"])
            if wave_index % max(args.progress_every_waves, 1) == 0:
                elapsed = time.time() - encode_start
                done_blocks = 1 + offset + len(wave_items)
                done_acgt = min(done_blocks * args.block_size, len(acgt))
                print(
                    "[BATCHED_ENCODE_WAVE] "
                    f"wave={wave_index} batch={len(wave_items)} "
                    f"blocks={done_blocks}/{len(items)} "
                    f"predicted={total_predicted} "
                    f"speed={done_acgt / elapsed if elapsed else 0.0:.1f} acgt/s "
                    f"wave_elapsed={time.time() - wave_start:.1f}s "
                    f"range_added={len(block_ranges) - range_offset_start} bytes "
                    f"elapsed={elapsed:.1f}s",
                    flush=True,
                )
    finally:
        cleanup_model(model, args.device)

    encode_elapsed = time.time() - encode_start
    block_index = encode_compact_block_index(blocks)
    blob_specs: List[Tuple[str, bytes, str]] = [
        ("block_ranges", bytes(block_ranges), "raw"),
        ("packed_anchors", bytes(packed_anchors), args.side_compression),
        ("block_index_compact", block_index, args.side_compression),
    ]
    for name, data in sample["side_streams"].items():
        blob_specs.append((name, data, args.side_compression))

    blobs: Dict[str, bytes] = {}
    blob_meta = []
    for name, data, method in blob_specs:
        meta, payload = make_blob(name, data, method)
        blobs[name] = payload
        blob_meta.append(asdict(meta))

    metadata: Dict[str, Any] = {
        "format": "genos-fasta-block-anchor-prototype",
        "version": 2,
        "model_path": args.model,
        "codec": {
            "alphabet": "ACGT",
            "block_size": args.block_size,
            "anchor_len": args.anchor_len,
            "cdf_bits": args.cdf_bits,
            "temperature": args.temperature,
            "cdf_tie_eps": args.cdf_tie_eps,
            "side_compression": args.side_compression,
            "encode_mode": "batched-step",
            "per_gpu_batch": args.per_gpu_batch,
        },
        "sample": {
            "max_sequence_chars": args.max_sequence_chars,
            "total_sequence_chars": int(sample["total_sequence_chars"]),
            "acgt_bases": len(acgt),
            "n_bases": len(sample["n_positions"]),
            "other_bases": len(sample["other_positions"]),
            "lowercase_bases": len(sample["lowercase_positions"]),
            "records": int(sample["records"]),
            "seq_lines": int(sample["seq_lines"]),
            "original_sha256": sha256_hex(sample["original"]),
            "acgt_sha256": sha256_hex(acgt),
        },
        "block_count": len(blocks),
        "blocks": [],
        "blobs": blob_meta,
        "encode_stats": asdict(
            CodecStats(
                acgt_bases=len(acgt),
                predicted_bases=total_predicted,
                blocks=len(blocks),
                elapsed_sec=encode_elapsed,
                acgt_bases_per_sec=len(acgt) / encode_elapsed if encode_elapsed else 0.0,
                predicted_bases_per_sec=total_predicted / encode_elapsed if encode_elapsed else 0.0,
                float_nll_bits_per_predicted_base=(
                    total_float_nll / total_predicted if total_predicted else 0.0
                ),
                quantized_nll_bits_per_predicted_base=(
                    total_quantized_nll / total_predicted if total_predicted else 0.0
                ),
                mean_true_probability=(
                    total_true_prob / total_predicted if total_predicted else 0.0
                ),
            )
        ),
    }
    archive.parent.mkdir(parents=True, exist_ok=True)
    write_archive_v2b(archive, metadata, blobs)
    archive_bytes = archive.stat().st_size
    metadata.update(
        {
            "archive": str(archive),
            "archive_bytes": archive_bytes,
            "archive_bits_per_total_base": archive_bytes * 8 / int(sample["total_sequence_chars"]),
            "archive_bits_per_acgt_base": archive_bytes * 8 / len(acgt) if acgt else 0.0,
            "range_bytes": len(block_ranges),
            "range_bits_per_acgt_base": len(block_ranges) * 8 / len(acgt) if acgt else 0.0,
            "packed_anchor_raw_bytes": len(packed_anchors),
            "block_index_compact_raw_bytes": len(block_index),
            "blocks_full": [asdict(block) for block in blocks],
            "elapsed_total_sec": time.time() - start_total,
        }
    )
    summary = archive.with_suffix(archive.suffix + ".batched_encode_summary.json")
    summary.write_text(json.dumps(metadata, indent=2, sort_keys=True), encoding="utf-8")
    print(
        "[BATCHED_ENCODE_RESULT] "
        f"archive={archive_bytes} bytes "
        f"bits/total-base={metadata['archive_bits_per_total_base']:.6f} "
        f"range_bits/acgt-base={metadata['range_bits_per_acgt_base']:.6f} "
        f"speed={metadata['encode_stats']['acgt_bases_per_sec']:.1f} acgt/s "
        f"summary={summary}",
        flush=True,
    )
    return metadata


def decode_anchored_wave(
    model,
    device: str,
    base_to_id: Dict[str, int],
    alphabet_ids,
    tasks: Sequence[Tuple[Dict[str, Any], bytes, bytes]],
    cdf_bits: int,
    temperature: float,
    cdf_tie_eps: float,
) -> Tuple[List[Tuple[int, bytes]], Dict[str, float]]:
    import torch

    total_freq = 1 << cdf_bits
    batch = len(tasks)
    if batch == 0:
        return [], finish_counts(0, 0.0, 0.0, 0.0)
    anchor_lens = {len(anchor) for _block, anchor, _range_bytes in tasks}
    if len(anchor_lens) != 1 or 0 in anchor_lens:
        raise ValueError("batched anchored decode wave requires equal non-empty anchor lengths")
    payload_lens = [int(block["payload_len"]) for block, _anchor, _range_bytes in tasks]
    max_len = max(payload_lens)
    decoders = [ArithmeticDecoder(range_bytes) for _block, _anchor, range_bytes in tasks]
    outs = [bytearray() for _ in tasks]
    predicted = 0
    nll_quantized = 0.0

    anchor_ids = [[base_to_id[chr(raw)] for raw in anchor] for _block, anchor, _range_bytes in tasks]
    with torch.inference_mode():
        input_ids = torch.tensor(anchor_ids, dtype=torch.long, device=device)
        outputs = model(input_ids=input_ids, use_cache=True)
        logits = outputs.logits[:, -1, :]
        past = outputs.past_key_values

        for offset in range(max_len):
            next_token_ids = [base_to_id["A"]] * batch
            need_next = False
            for row, payload_len in enumerate(payload_lens):
                if offset >= payload_len:
                    continue
                counts, _ = stable_cdf_from_logits(
                    logits[row],
                    alphabet_ids,
                    temperature,
                    cdf_bits,
                    cdf_tie_eps,
                )
                symbol = decode_symbol(decoders[row], counts, total_freq)
                base = SYMBOL_TO_BASE[symbol]
                outs[row].append(ord(base))
                predicted += 1
                nll_quantized += -math.log2(counts[symbol] / total_freq)
                if offset < payload_len - 1:
                    next_token_ids[row] = base_to_id[base]
                    need_next = True
            if need_next:
                step_ids = torch.tensor(next_token_ids, dtype=torch.long, device=device).view(batch, 1)
                outputs = model(input_ids=step_ids, past_key_values=past, use_cache=True)
                logits = outputs.logits[:, -1, :]
                past = outputs.past_key_values

    payloads = [(int(block["index"]), bytes(out)) for (block, _anchor, _range_bytes), out in zip(tasks, outs)]
    return payloads, finish_counts(predicted, 0.0, nll_quantized, 0.0)


def decode_archive_batched(args: argparse.Namespace, archive: Path) -> Dict[str, Any]:
    start_total = time.time()
    metadata, stored = read_archive(archive)
    raw = {}
    from block_anchor_fasta_archive_codec import load_raw_blobs

    raw = load_raw_blobs(metadata, stored)
    if not metadata.get("blocks"):
        if "block_index_compact" in raw:
            metadata["blocks"] = decode_compact_block_index(
                raw["block_index_compact"],
                int(metadata["codec"]["block_size"]),
                int(metadata["codec"]["anchor_len"]),
            )
        else:
            raise ValueError("archive has no compact block index")
    tasks = build_block_tasks(metadata, raw)
    print(
        "[BATCHED_DECODE_READ] "
        f"archive={archive} tasks={len(tasks)} batch={args.per_gpu_batch}",
        flush=True,
    )

    model, _, base_to_id, alphabet_ids = load_codec_model(model_args(args))
    payloads: List[Tuple[int, bytes]] = []
    total_predicted = 0
    total_quantized_nll = 0.0
    decode_start = time.time()
    try:
        first_serial: List[Tuple[Dict[str, Any], bytes, bytes]] = []
        anchored: List[Tuple[Dict[str, Any], bytes, bytes]] = []
        for task in tasks:
            _block, anchor, _range_bytes = task
            if anchor:
                anchored.append(task)
            else:
                first_serial.append(task)

        for block, anchor, range_bytes in first_serial:
            block_start = time.time()
            payload, predicted, quantized_nll = decode_block(
                model,
                args.device,
                base_to_id,
                alphabet_ids,
                range_bytes,
                int(block["payload_len"]),
                anchor,
                int(block["first_symbol"]),
                int(metadata["codec"]["cdf_bits"]),
                float(metadata["codec"]["temperature"]),
                float(metadata["codec"].get("cdf_tie_eps", 0.0)),
            )
            payloads.append((int(block["index"]), payload))
            total_predicted += predicted
            total_quantized_nll += quantized_nll
            print(
                "[BATCHED_DECODE_FIRST] "
                f"block={block['index']} predicted={predicted} "
                f"block_elapsed={time.time() - block_start:.1f}s",
                flush=True,
            )

        for wave_index, offset in enumerate(range(0, len(anchored), args.per_gpu_batch), start=1):
            wave_tasks = anchored[offset : offset + args.per_gpu_batch]
            wave_start = time.time()
            wave_payloads, wave_stats = decode_anchored_wave(
                model,
                args.device,
                base_to_id,
                alphabet_ids,
                wave_tasks,
                int(metadata["codec"]["cdf_bits"]),
                float(metadata["codec"]["temperature"]),
                float(metadata["codec"].get("cdf_tie_eps", 0.0)),
            )
            payloads.extend(wave_payloads)
            total_predicted += int(wave_stats["predicted"])
            total_quantized_nll += float(wave_stats["nll_quantized"])
            if wave_index % max(args.progress_every_waves, 1) == 0:
                elapsed = time.time() - decode_start
                done_blocks = len(first_serial) + offset + len(wave_tasks)
                done_acgt = sum(len(payload) for _idx, payload in payloads)
                print(
                    "[BATCHED_DECODE_WAVE] "
                    f"wave={wave_index} batch={len(wave_tasks)} "
                    f"blocks={done_blocks}/{len(tasks)} "
                    f"predicted={total_predicted} "
                    f"speed={done_acgt / elapsed if elapsed else 0.0:.1f} acgt/s "
                    f"wave_elapsed={time.time() - wave_start:.1f}s "
                    f"elapsed={elapsed:.1f}s",
                    flush=True,
                )
    finally:
        cleanup_model(model, args.device)

    decode_elapsed = time.time() - decode_start
    payloads.sort(key=lambda item: item[0])
    acgt = b"".join(payload for _idx, payload in payloads)
    sample_meta = metadata["sample"]
    side_sample = raw_side_sample(raw, int(sample_meta["total_sequence_chars"]))
    restored = reconstruct_full_fasta(acgt, side_sample)
    out_fasta = Path(args.out_dir) / "decoded.fa"
    out_fasta.write_bytes(restored)
    acgt_sha = sha256_hex(acgt)
    restored_sha = sha256_hex(restored)
    result = {
        "archive": str(archive),
        "out_fasta": str(out_fasta),
        "acgt_sha256": acgt_sha,
        "expected_acgt_sha256": sample_meta["acgt_sha256"],
        "restored_sha256": restored_sha,
        "expected_original_sha256": sample_meta["original_sha256"],
        "acgt_roundtrip_ok": acgt_sha == sample_meta["acgt_sha256"],
        "full_fasta_roundtrip_ok": restored_sha == sample_meta["original_sha256"],
        "decode_stats": asdict(
            CodecStats(
                acgt_bases=len(acgt),
                predicted_bases=total_predicted,
                blocks=len(tasks),
                elapsed_sec=decode_elapsed,
                acgt_bases_per_sec=len(acgt) / decode_elapsed if decode_elapsed else 0.0,
                predicted_bases_per_sec=total_predicted / decode_elapsed if decode_elapsed else 0.0,
                float_nll_bits_per_predicted_base=0.0,
                quantized_nll_bits_per_predicted_base=(
                    total_quantized_nll / total_predicted if total_predicted else 0.0
                ),
                mean_true_probability=0.0,
            )
        ),
        "elapsed_total_sec": time.time() - start_total,
    }
    summary = archive.with_suffix(archive.suffix + ".batched_decode_summary.json")
    summary.write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
    print(
        "[BATCHED_DECODE_RESULT] "
        f"acgt_roundtrip={result['acgt_roundtrip_ok']} "
        f"full_fasta_roundtrip={result['full_fasta_roundtrip_ok']} "
        f"speed={result['decode_stats']['acgt_bases_per_sec']:.1f} acgt/s "
        f"elapsed={decode_elapsed:.1f}s "
        f"summary={summary}",
        flush=True,
    )
    return result


def main() -> int:
    args = parse_args()
    if args.per_gpu_batch <= 0:
        raise ValueError("--per-gpu-batch must be > 0")
    if args.block_size <= 0:
        raise ValueError("--block-size must be > 0")
    if args.anchor_len <= 0:
        raise ValueError("--anchor-len must be > 0 for batched anchored waves")
    setup_deterministic(args.deterministic, args.strict_deterministic)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    encode_result = encode_archive_batched(args)
    archive = Path(encode_result["archive"])
    decode_result = decode_archive_batched(args, archive)
    summary = {
        "settings": {
            "model": args.model,
            "fasta": args.fasta,
            "max_sequence_chars": args.max_sequence_chars,
            "block_size": args.block_size,
            "anchor_len": args.anchor_len,
            "per_gpu_batch": args.per_gpu_batch,
            "cdf_bits": args.cdf_bits,
            "temperature": args.temperature,
            "device": args.device,
            "dtype": args.dtype,
        },
        "encode": encode_result,
        "decode": decode_result,
    }
    summary_path = out_dir / "batched_block_anchor_roundtrip_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    print(f"[BATCHED_ROUNDTRIP] wrote {summary_path}", flush=True)
    return 0 if decode_result["full_fasta_roundtrip_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
