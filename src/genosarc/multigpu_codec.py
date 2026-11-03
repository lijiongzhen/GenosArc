#!/usr/bin/env python3
"""Multi-GPU batched block-anchor FASTA codec used by GenosArc."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import multiprocessing as mp
import os
import sys
import time
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from .batched_codec import (  # noqa: E402
    block_items_from_acgt,
    cleanup_model,
    decode_anchored_wave,
    encode_anchored_wave,
    model_args,
)
from .archive_codec import (  # noqa: E402
    BlockMeta,
    CodecStats,
    build_block_tasks,
    decode_block,
    decode_compact_block_index,
    encode_block,
    encode_compact_block_index,
    make_blob,
    raw_side_sample,
    read_archive,
    write_archive,
    write_archive_v2b,
)
from .archive_codec import load_raw_blobs  # noqa: E402
from .fasta_codec import read_fasta_sample, reconstruct_full_fasta  # noqa: E402
from .heartbeat import write_worker_heartbeat  # noqa: E402
from .range_codec import load_codec_model, setup_deterministic, sha256_hex  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Multi-GPU batched block-anchor roundtrip.")
    parser.add_argument("--model", required=True)
    parser.add_argument("--model-repository", default="BGI-HangzhouAI/Genos-1.2B")
    parser.add_argument(
        "--model-revision",
        default="7774c6bff2af54869436ffa02ef51e944ebbb8a8",
    )
    parser.add_argument(
        "--model-sha256",
        default="364cc0b34960b88a3e629d3f6ccbb03d08d4d63d34c52cdc7ee7425dbb7be2c0",
        help="SHA256 of the canonical five-file model asset set",
    )
    parser.add_argument("--fasta", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--max-sequence-chars", type=int, default=5_000_000)
    parser.add_argument("--block-size", type=int, default=4096)
    parser.add_argument("--anchor-len", type=int, default=64)
    parser.add_argument("--per-gpu-batch", type=int, default=320)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--gpu-ids", default="0,1,2,3,4,5,6,7")
    parser.add_argument("--cdf-bits", type=int, default=12)
    parser.add_argument("--temperature", type=float, default=1.0)
    parser.add_argument("--side-compression", default="brotli_11")
    parser.add_argument("--device", choices=["cuda", "cpu"], default="cuda")
    parser.add_argument("--dtype", choices=["auto", "bf16", "fp16", "fp32"], default="bf16")
    parser.add_argument("--trust-remote-code", action="store_true")
    parser.add_argument("--base-token-ids", default=None)
    parser.add_argument("--deterministic", action=argparse.BooleanOptionalAction, default=False)
    parser.add_argument("--strict-deterministic", action="store_true")
    parser.add_argument("--cdf-tie-eps", type=float, default=0.0)
    parser.add_argument("--progress-every-waves", type=int, default=1)
    return parser.parse_args()


def parse_csv(value: str) -> List[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def shard_round_robin(items: Sequence[Any], workers: int) -> List[List[Any]]:
    groups: List[List[Any]] = [[] for _ in range(max(workers, 1))]
    for index, item in enumerate(items):
        groups[index % len(groups)].append(item)
    return groups


def worker_args_dict(args: argparse.Namespace) -> Dict[str, Any]:
    return {
        "model": args.model,
        "device": args.device,
        "dtype": args.dtype,
        "trust_remote_code": args.trust_remote_code,
        "base_token_ids": args.base_token_ids,
        "deterministic": args.deterministic,
        "strict_deterministic": args.strict_deterministic,
        "per_gpu_batch": args.per_gpu_batch,
        "cdf_bits": args.cdf_bits,
        "temperature": args.temperature,
        "cdf_tie_eps": args.cdf_tie_eps,
        "progress_every_waves": args.progress_every_waves,
    }


def set_worker_gpu(args_dict: Dict[str, Any], gpu_id: str) -> None:
    if args_dict["device"] == "cuda":
        import torch

        torch.cuda.set_device(int(gpu_id))


def encode_worker(payload: Tuple[int, int, str, Dict[str, Any], List[Dict[str, Any]]]) -> Dict[str, Any]:
    worker_id, _local_rank, gpu_id, args_dict, items = payload
    args = SimpleNamespace(**args_dict)
    encoded: List[Dict[str, Any]] = []
    total_acgt = 0
    total_predicted = 0
    total_float_nll = 0.0
    total_quantized_nll = 0.0
    total_true_prob = 0.0
    start = time.time()
    model = None

    try:
        write_worker_heartbeat("encode", "worker_start", worker_id, gpu_id, 1)
        set_worker_gpu(args_dict, gpu_id)
        setup_deterministic(args.deterministic, args.strict_deterministic)
        write_worker_heartbeat("encode", "gpu_ready", worker_id, gpu_id, 2)
        write_worker_heartbeat("encode", "model_load_start", worker_id, gpu_id, 3)
        model, _, base_to_id, alphabet_ids = load_codec_model(model_args(args))
        write_worker_heartbeat("encode", "model_load_complete", worker_id, gpu_id, 4)

        serial = [item for item in items if not item["anchor"]]
        anchored = [item for item in items if item["anchor"]]

        for item in serial:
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
                item["payload"],
                item["anchor"],
                args.cdf_bits,
                args.temperature,
                args.cdf_tie_eps,
            )
            encoded.append(
                {
                    "index": int(item["index"]),
                    "range_bytes": range_bytes,
                    "first_symbol": first_symbol,
                    "encoded_symbols": predicted,
                }
            )
            total_acgt += len(item["payload"])
            total_predicted += predicted
            total_float_nll += float_nll
            total_quantized_nll += quantized_nll
            total_true_prob += true_prob_sum
            print(
                "[MGPU_ENCODE_FIRST] "
                f"worker={worker_id} gpu={gpu_id} block={item['index']} "
                f"elapsed={time.time() - block_start:.1f}s",
                flush=True,
            )
            write_worker_heartbeat(
                "encode",
                "first_block_complete",
                worker_id,
                gpu_id,
                5,
                block_index=int(item["index"]),
            )

        for wave_index, offset in enumerate(range(0, len(anchored), args.per_gpu_batch), start=1):
            wave_items = anchored[offset : offset + args.per_gpu_batch]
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
            for item, range_bytes in zip(wave_items, wave_ranges):
                encoded.append(
                    {
                        "index": int(item["index"]),
                        "range_bytes": range_bytes,
                        "first_symbol": 255,
                        "encoded_symbols": len(item["payload"]),
                    }
                )
                total_acgt += len(item["payload"])
            total_predicted += int(wave_stats["predicted"])
            total_float_nll += float(wave_stats["nll_float"])
            total_quantized_nll += float(wave_stats["nll_quantized"])
            total_true_prob += float(wave_stats["true_prob_sum"])
            write_worker_heartbeat(
                "encode",
                "wave_complete",
                worker_id,
                gpu_id,
                1000 + wave_index,
                wave_index=wave_index,
                wave_blocks=len(wave_items),
                completed_blocks=len(encoded),
                total_blocks=len(items),
            )
            if wave_index % max(args.progress_every_waves, 1) == 0:
                elapsed = time.time() - start
                print(
                    "[MGPU_ENCODE_WAVE] "
                    f"worker={worker_id} gpu={gpu_id} wave={wave_index} "
                    f"batch={len(wave_items)} blocks={len(encoded)}/{len(items)} "
                    f"speed={total_acgt / elapsed if elapsed else 0.0:.1f} acgt/s "
                    f"wave_elapsed={time.time() - wave_start:.1f}s",
                    flush=True,
                )
    except BaseException as exc:
        write_worker_heartbeat(
            "encode", "worker_failed", worker_id, gpu_id, 2_000_000,
            error_type=type(exc).__name__, error=str(exc)[:1000],
        )
        raise
    finally:
        if model is not None:
            cleanup_model(model, args.device)

    elapsed = time.time() - start
    write_worker_heartbeat(
        "encode", "worker_complete", worker_id, gpu_id, 3_000_000,
        completed_blocks=len(encoded), total_blocks=len(items), elapsed_sec=elapsed,
    )
    return {
        "worker_id": worker_id,
        "gpu_id": gpu_id,
        "encoded": encoded,
        "stats": {
            "acgt_bases": total_acgt,
            "predicted_bases": total_predicted,
            "blocks": len(items),
            "elapsed_sec": elapsed,
            "acgt_bases_per_sec": total_acgt / elapsed if elapsed else 0.0,
            "float_nll": total_float_nll,
            "quantized_nll": total_quantized_nll,
            "true_prob_sum": total_true_prob,
        },
    }


def decode_worker(payload: Tuple[int, int, str, Dict[str, Any], Dict[str, Any], List[Any]]) -> Dict[str, Any]:
    worker_id, _local_rank, gpu_id, args_dict, metadata, tasks = payload
    args = SimpleNamespace(**args_dict)
    payloads: List[Tuple[int, bytes]] = []
    total_acgt = 0
    total_predicted = 0
    total_quantized_nll = 0.0
    start = time.time()
    model = None

    try:
        write_worker_heartbeat("decode", "worker_start", worker_id, gpu_id, 1)
        set_worker_gpu(args_dict, gpu_id)
        setup_deterministic(args.deterministic, args.strict_deterministic)
        write_worker_heartbeat("decode", "gpu_ready", worker_id, gpu_id, 2)
        write_worker_heartbeat("decode", "model_load_start", worker_id, gpu_id, 3)
        model, _, base_to_id, alphabet_ids = load_codec_model(model_args(args))
        write_worker_heartbeat("decode", "model_load_complete", worker_id, gpu_id, 4)

        serial = [task for task in tasks if not task[1]]
        anchored = [task for task in tasks if task[1]]

        for block, anchor, range_bytes in serial:
            block_start = time.time()
            payload_bytes, predicted, quantized_nll = decode_block(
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
            if block.get("payload_sha256") and hashlib.sha256(payload_bytes).hexdigest() != block["payload_sha256"]:
                raise ValueError(f"payload SHA mismatch for block {block['index']}")
            payloads.append((int(block["index"]), payload_bytes))
            total_acgt += len(payload_bytes)
            total_predicted += predicted
            total_quantized_nll += quantized_nll
            print(
                "[MGPU_DECODE_FIRST] "
                f"worker={worker_id} gpu={gpu_id} block={block['index']} "
                f"elapsed={time.time() - block_start:.1f}s",
                flush=True,
            )
            write_worker_heartbeat(
                "decode",
                "first_block_complete",
                worker_id,
                gpu_id,
                5,
                block_index=int(block["index"]),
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
            for block_index, payload_bytes in wave_payloads:
                block = wave_tasks[[int(task[0]["index"]) for task in wave_tasks].index(block_index)][0]
                if block.get("payload_sha256") and hashlib.sha256(payload_bytes).hexdigest() != block["payload_sha256"]:
                    raise ValueError(f"payload SHA mismatch for block {block_index}")
            payloads.extend(wave_payloads)
            total_acgt += sum(len(payload_bytes) for _idx, payload_bytes in wave_payloads)
            total_predicted += int(wave_stats["predicted"])
            total_quantized_nll += float(wave_stats["nll_quantized"])
            write_worker_heartbeat(
                "decode",
                "wave_complete",
                worker_id,
                gpu_id,
                1000 + wave_index,
                wave_index=wave_index,
                wave_blocks=len(wave_tasks),
                completed_blocks=len(payloads),
                total_blocks=len(tasks),
            )
            if wave_index % max(args.progress_every_waves, 1) == 0:
                elapsed = time.time() - start
                print(
                    "[MGPU_DECODE_WAVE] "
                    f"worker={worker_id} gpu={gpu_id} wave={wave_index} "
                    f"batch={len(wave_tasks)} blocks={len(payloads)}/{len(tasks)} "
                    f"speed={total_acgt / elapsed if elapsed else 0.0:.1f} acgt/s "
                    f"wave_elapsed={time.time() - wave_start:.1f}s",
                    flush=True,
                )
    except BaseException as exc:
        write_worker_heartbeat(
            "decode", "worker_failed", worker_id, gpu_id, 2_000_000,
            error_type=type(exc).__name__, error=str(exc)[:1000],
        )
        raise
    finally:
        if model is not None:
            cleanup_model(model, args.device)

    elapsed = time.time() - start
    write_worker_heartbeat(
        "decode", "worker_complete", worker_id, gpu_id, 3_000_000,
        completed_blocks=len(payloads), total_blocks=len(tasks), elapsed_sec=elapsed,
    )
    return {
        "worker_id": worker_id,
        "gpu_id": gpu_id,
        "payloads": payloads,
        "stats": {
            "acgt_bases": total_acgt,
            "predicted_bases": total_predicted,
            "blocks": len(tasks),
            "elapsed_sec": elapsed,
            "acgt_bases_per_sec": total_acgt / elapsed if elapsed else 0.0,
            "quantized_nll": total_quantized_nll,
        },
    }


def run_encode_multigpu(
    args: argparse.Namespace,
    *,
    shard_function: Callable[[Sequence[Any], int], List[List[Any]]] | None = None,
    archive_writer: Callable[[Path, Dict[str, Any], Dict[str, bytes]], None] | None = None,
) -> Dict[str, Any]:
    out_dir = Path(args.out_dir)
    archive = Path(getattr(args, "archive", "") or out_dir / "sample.gfarcb")
    archive.parent.mkdir(parents=True, exist_ok=True)
    shard_function = shard_function or shard_round_robin
    archive_writer = archive_writer or write_archive
    sample = read_fasta_sample(Path(args.fasta), args.max_sequence_chars)
    acgt = sample["acgt"]
    items = block_items_from_acgt(acgt, args.block_size, args.anchor_len)
    gpu_ids = parse_csv(args.gpu_ids)
    workers = min(max(args.workers, 1), len(gpu_ids), max(len(items), 1))

    print(
        "[MGPU_ENCODE_READ] "
        f"total={sample['total_sequence_chars']} acgt={len(acgt)} "
        f"blocks={len(items)} workers={workers} gpus={','.join(gpu_ids[:workers])} "
        f"per_gpu_batch={args.per_gpu_batch}",
        flush=True,
    )

    start = time.time()
    if items:
        groups = shard_function(items, workers)
        jobs = []
        for worker_id, group in enumerate(groups):
            if not group:
                continue
            local_rank = worker_id % len(gpu_ids)
            jobs.append((worker_id, local_rank, gpu_ids[local_rank], worker_args_dict(args), group))
        ctx = mp.get_context("spawn")
        with ctx.Pool(processes=len(jobs)) as pool:
            worker_results = pool.map(encode_worker, jobs)
    else:
        worker_results = []
    encode_elapsed = time.time() - start

    by_index: Dict[int, Dict[str, Any]] = {}
    worker_stats = []
    total_predicted = 0
    total_float_nll = 0.0
    total_quantized_nll = 0.0
    total_true_prob = 0.0
    for result in worker_results:
        stats = result["stats"]
        worker_stats.append(stats | {"worker_id": result["worker_id"], "gpu_id": result["gpu_id"]})
        total_predicted += int(stats["predicted_bases"])
        total_float_nll += float(stats["float_nll"])
        total_quantized_nll += float(stats["quantized_nll"])
        total_true_prob += float(stats["true_prob_sum"])
        for record in result["encoded"]:
            by_index[int(record["index"])] = record
        print(
            "[MGPU_ENCODE_WORKER_RESULT] "
            f"worker={result['worker_id']} gpu={result['gpu_id']} "
            f"blocks={stats['blocks']} speed={stats['acgt_bases_per_sec']:.1f} acgt/s "
            f"elapsed={stats['elapsed_sec']:.1f}s",
            flush=True,
        )

    if len(by_index) != len(items):
        raise RuntimeError(f"encoded block count mismatch: {len(by_index)} != {len(items)}")

    block_ranges = bytearray()
    blocks: List[BlockMeta] = []
    for item in items:
        record = by_index[int(item["index"])]
        range_bytes = record["range_bytes"]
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
                first_symbol=int(record["first_symbol"]),
                encoded_symbols=int(record["encoded_symbols"]),
                payload_sha256=hashlib.sha256(item["payload"]).hexdigest(),
            )
        )

    packed_anchors = bytearray().join(item["anchor_packed"] for item in items)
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
        "format": "genosarc-gfarcb",
        "version": 2,
        "physical_format": "GFARC_BLOCK_V2-json-header",
        "model": {
            "repository": args.model_repository,
            "revision": args.model_revision,
            "asset_set_sha256": args.model_sha256,
        },
        "codec": {
            "profile": "speed-v1",
            "alphabet": "ACGT",
            "block_size": args.block_size,
            "anchor_len": args.anchor_len,
            "cdf_bits": args.cdf_bits,
            "temperature": args.temperature,
            "cdf_tie_eps": args.cdf_tie_eps,
            "side_compression": args.side_compression,
            "encode_mode": "batched-step-multigpu",
            "per_gpu_batch": args.per_gpu_batch,
            "workers": workers,
            "gpu_ids": gpu_ids[:workers],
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
            "original_sha256": sample["original_sha256"],
            "original_bytes": sample["original_bytes"],
            "input_contract": sample["input_contract"],
            "input_scope": sample["input_scope"],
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
        "worker_stats": worker_stats,
    }
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive_writer(archive, metadata, blobs)
    archive_bytes = archive.stat().st_size
    metadata.update(
        {
            "archive": str(archive),
            "archive_bytes": archive_bytes,
            "archive_bits_per_total_base": (
                archive_bytes * 8 / int(sample["total_sequence_chars"])
                if sample["total_sequence_chars"] else None
            ),
            "archive_bits_per_acgt_base": archive_bytes * 8 / len(acgt) if acgt else None,
            "range_bytes": len(block_ranges),
            "range_bits_per_acgt_base": len(block_ranges) * 8 / len(acgt) if acgt else None,
            "packed_anchor_raw_bytes": len(packed_anchors),
            "block_index_compact_raw_bytes": len(block_index),
            "blocks_full": [asdict(block) for block in blocks],
        }
    )
    summary = archive.with_suffix(archive.suffix + ".multigpu_encode_summary.json")
    summary.write_text(json.dumps(metadata, indent=2, sort_keys=True), encoding="utf-8")
    print(
        "[MGPU_ENCODE_RESULT] "
        f"archive={archive_bytes} bytes speed={metadata['encode_stats']['acgt_bases_per_sec']:.1f} acgt/s "
        f"elapsed={encode_elapsed:.1f}s summary={summary}",
        flush=True,
    )
    return metadata


def run_decode_multigpu(
    args: argparse.Namespace,
    archive: Path,
    *,
    shard_function: Callable[[Sequence[Any], int], List[List[Any]]] | None = None,
) -> Dict[str, Any]:
    shard_function = shard_function or shard_round_robin
    metadata, stored = read_archive(archive)
    raw = load_raw_blobs(metadata, stored)
    if not metadata.get("blocks"):
        metadata["blocks"] = decode_compact_block_index(
            raw["block_index_compact"],
            int(metadata["codec"]["block_size"]),
            int(metadata["codec"]["anchor_len"]),
        )
    tasks = build_block_tasks(metadata, raw)
    gpu_ids = parse_csv(args.gpu_ids)
    workers = min(max(args.workers, 1), len(gpu_ids), max(len(tasks), 1))

    print(
        "[MGPU_DECODE_READ] "
        f"archive={archive} tasks={len(tasks)} workers={workers} "
        f"gpus={','.join(gpu_ids[:workers])} per_gpu_batch={args.per_gpu_batch}",
        flush=True,
    )

    start = time.time()
    if tasks:
        groups = shard_function(tasks, workers)
        jobs = []
        for worker_id, group in enumerate(groups):
            if not group:
                continue
            local_rank = worker_id % len(gpu_ids)
            jobs.append((worker_id, local_rank, gpu_ids[local_rank], worker_args_dict(args), metadata, group))
        ctx = mp.get_context("spawn")
        with ctx.Pool(processes=len(jobs)) as pool:
            worker_results = pool.map(decode_worker, jobs)
    else:
        worker_results = []
    decode_elapsed = time.time() - start

    payloads: List[Tuple[int, bytes]] = []
    worker_stats = []
    total_acgt = 0
    total_predicted = 0
    total_quantized_nll = 0.0
    for result in worker_results:
        stats = result["stats"]
        worker_stats.append(stats | {"worker_id": result["worker_id"], "gpu_id": result["gpu_id"]})
        payloads.extend(result["payloads"])
        total_acgt += int(stats["acgt_bases"])
        total_predicted += int(stats["predicted_bases"])
        total_quantized_nll += float(stats["quantized_nll"])
        print(
            "[MGPU_DECODE_WORKER_RESULT] "
            f"worker={result['worker_id']} gpu={result['gpu_id']} "
            f"blocks={stats['blocks']} speed={stats['acgt_bases_per_sec']:.1f} acgt/s "
            f"elapsed={stats['elapsed_sec']:.1f}s",
            flush=True,
        )

    payloads.sort(key=lambda item: item[0])
    acgt = b"".join(payload for _idx, payload in payloads)
    sample_meta = metadata["sample"]
    side_sample = raw_side_sample(
        raw, int(sample_meta["total_sequence_chars"]),
        version=2 if metadata.get("physical_format") == "GFARC_BLOCK_V2-json-header" else 1,
    )
    restored = reconstruct_full_fasta(acgt, side_sample)
    if "original_bytes" in sample_meta and len(restored) != int(sample_meta["original_bytes"]):
        raise ValueError("restored FASTA byte count differs from archive source byte count")
    out_fasta = Path(getattr(args, "out_fasta", "") or Path(args.out_dir) / "decoded.fa")
    out_fasta.parent.mkdir(parents=True, exist_ok=True)
    out_fasta.write_bytes(restored)
    result = {
        "archive": str(archive),
        "out_fasta": str(out_fasta),
        "acgt_sha256": sha256_hex(acgt),
        "expected_acgt_sha256": sample_meta["acgt_sha256"],
        "restored_sha256": sha256_hex(restored),
        "expected_original_sha256": sample_meta["original_sha256"],
        "acgt_roundtrip_ok": sha256_hex(acgt) == sample_meta["acgt_sha256"],
        "full_fasta_roundtrip_ok": sha256_hex(restored) == sample_meta["original_sha256"],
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
        "worker_stats": worker_stats,
    }
    summary = archive.with_suffix(archive.suffix + ".multigpu_decode_summary.json")
    summary.write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
    print(
        "[MGPU_DECODE_RESULT] "
        f"full_fasta_roundtrip={result['full_fasta_roundtrip_ok']} "
        f"speed={result['decode_stats']['acgt_bases_per_sec']:.1f} acgt/s "
        f"elapsed={decode_elapsed:.1f}s summary={summary}",
        flush=True,
    )
    return result


def main() -> int:
    args = parse_args()
    if args.workers <= 0:
        raise ValueError("--workers must be > 0")
    if args.per_gpu_batch <= 0:
        raise ValueError("--per-gpu-batch must be > 0")
    setup_deterministic(args.deterministic, args.strict_deterministic)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    total_start = time.time()
    encode_result = run_encode_multigpu(args)
    decode_result = run_decode_multigpu(args, Path(encode_result["archive"]))
    summary = {
        "settings": {
            "model": args.model,
            "fasta": args.fasta,
            "max_sequence_chars": args.max_sequence_chars,
            "block_size": args.block_size,
            "anchor_len": args.anchor_len,
            "per_gpu_batch": args.per_gpu_batch,
            "workers": args.workers,
            "gpu_ids": parse_csv(args.gpu_ids),
            "cdf_bits": args.cdf_bits,
            "temperature": args.temperature,
            "device": args.device,
            "dtype": args.dtype,
        },
        "encode": encode_result,
        "decode": decode_result,
        "elapsed_total_sec": time.time() - total_start,
    }
    summary_path = out_dir / "roundtrip_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    print(f"[MGPU_ROUNDTRIP] wrote {summary_path}", flush=True)
    return 0 if decode_result["full_fasta_roundtrip_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
