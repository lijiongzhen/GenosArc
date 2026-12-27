#!/usr/bin/env python3
"""PPT 0907 slide 11: checkpoint anchors with matched encode/decode scheduling.

Experimental format, deliberately distinct from the frozen V2B archive. A paired
all-anchor archive uses the exact same range streams and chain schedule. No KV
state is reused between blocks. Only single-record, uppercase ACGT FASTA is
accepted; the complete input file must roundtrip byte for byte.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing as mp
import os
import struct
import time
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import batched_block_anchor_roundtrip_multigpu_benchmark as baseline
from block_anchor_fasta_archive_codec import (
    COMPACT_BLOCK_INDEX_STRUCT, decode_compact_block_index, load_raw_blobs,
    make_blob, pack_acgt, unpack_acgt,
)

MAGIC = b"GFARC_DECODE_CHAIN_V1\n"
REFERENCE_FASTA = Path(os.environ["REFERENCE_FASTA"]).resolve() if os.environ.get("REFERENCE_FASTA") else None


def sha(data):
    return hashlib.sha256(data).hexdigest()


def chain_groups(blocks, k, workers):
    """Assign contiguous chains round-robin, never interleave a chain across GPUs."""
    groups = [[] for _ in range(workers)]
    for c, start in enumerate(range(0, len(blocks), k)):
        groups[c % workers].append(blocks[start:start + k])
    return groups


def waves(chains, batch):
    """Identical order and shapes in both directions, including short A and tails."""
    for start in range(0, len(chains), batch):
        lanes = chains[start:start + batch]
        for depth in range(max(map(len, lanes))):
            buckets = {}
            for lane, chain in enumerate(lanes, start):
                if depth < len(chain):
                    block = chain[depth]
                    buckets.setdefault(block["anchor_bases"], []).append((lane, block))
            for anchor_len in sorted(buckets):
                yield buckets[anchor_len]


def derived_context(previous, payload, anchor_len):
    # Rolling A-base history also handles A > P and the first short contexts.
    return (previous + payload)[-anchor_len:]


def write_archive(path, metadata, raw):
    metadata = dict(metadata)
    blobs = []
    stored = []
    for name, data in raw.items():
        info, payload = make_blob(name, data, "raw" if name == "block_ranges" else metadata["codec"]["side_compression"])
        blobs.append(asdict(info))
        stored.append(payload)
    metadata["blobs"] = blobs
    header = json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode()
    with path.open("xb") as f:
        f.write(MAGIC)
        f.write(struct.pack("<Q", len(header)))
        f.write(header)
        for payload in stored:
            f.write(payload)
    return archive_metrics(path, metadata)


def read_archive(path):
    with path.open("rb") as f:
        if f.read(len(MAGIC)) != MAGIC:
            raise ValueError("not a Decode Chain V1 archive")
        size_bytes = f.read(8)
        if len(size_bytes) != 8:
            raise ValueError("truncated header length")
        size = struct.unpack("<Q", size_bytes)[0]
        if size > path.stat().st_size:
            raise ValueError("invalid header length")
        metadata = json.loads(f.read(size))
        stored = {}
        for b in metadata["blobs"]:
            data = f.read(b["stored_bytes"])
            if len(data) != b["stored_bytes"] or sha(data) != b["stored_sha256"]:
                raise ValueError(f"stored SHA/length mismatch: {b['name']}")
            stored[b["name"]] = data
        if f.read(1):
            raise ValueError("unexpected archive suffix")
    return metadata, load_raw_blobs(metadata, stored)


def archive_metrics(path, metadata):
    n = metadata["sample"]["acgt_bases"]
    sizes = {b["name"]: b["stored_bytes"] for b in metadata["blobs"]}
    total = path.stat().st_size
    anchor = next(b for b in metadata["blobs"] if b["name"] == "packed_anchors")
    ratio = total / metadata["sample"]["original_bytes"]
    return {
        "archive": str(path), "archive_bytes": total,
        "archive_bpb": total * 8 / n,
        "range_bpb": sizes["block_ranges"] * 8 / n,
        "anchor_raw_bytes": anchor["raw_bytes"],
        "anchor_stored_bytes": anchor["stored_bytes"],
        "anchor_stored_bpb": anchor["stored_bytes"] * 8 / n,
        "index_stored_bpb": sizes["block_index_compact"] * 8 / n,
        "other_metadata_and_fasta_side_bpb": (total - sizes["block_ranges"] - sizes["packed_anchors"] - sizes["block_index_compact"]) * 8 / n,
        "archive_to_fasta_ratio": ratio, "space_saving_fraction": 1 - ratio,
        "equivalent_hg38_fasta_bytes_estimate": (
            metadata["reference_fasta_bytes"] * ratio if metadata.get("reference_fasta_bytes") else None
        ),
        "model_weights_included": False,
    }


def worker(job):
    direction, rank, settings, chains = job
    args = SimpleNamespace(**settings)
    baseline.set_worker_gpu(settings, rank)
    baseline.setup_deterministic(args.deterministic, args.strict_deterministic)
    t = time.perf_counter()
    model, _, base_to_id, alphabet_ids = baseline.load_codec_model(baseline.model_args(args))
    stats = {"model_load_sec": time.perf_counter() - t, "full_wave_count": 0,
             "partial_wave_count": 0, "full_wave_bases": 0, "full_wave_gpu_seconds": 0.0,
             "all_wave_gpu_seconds": 0.0, "float_nll": 0.0, "quantized_nll": 0.0,
             "predicted_bases": 0}
    output = []
    contexts = {}
    work_start = time.perf_counter()
    try:
        for wave_num, wave in enumerate(waves(chains, args.per_gpu_batch), 1):
            baseline.synchronize_device(args.device)
            t = time.perf_counter()
            tasks = []
            for lane, block in wave:
                if direction == "encode":
                    anchor = block["anchor"]
                    if lane in contexts and anchor != contexts[lane]:
                        raise ValueError("encoder derived context differs from original sequence")
                elif block["saved_anchor"] is not None:
                    anchor = block["saved_anchor"]
                    if lane in contexts and anchor != contexts[lane]:
                        raise ValueError("stored anchor differs from decoded history")
                else:
                    anchor = contexts[lane]
                if len(anchor) != block["anchor_bases"]:
                    raise ValueError("context length mismatch")
                tasks.append((block, anchor, block.get("range_bytes", b"")))
            has_anchor = bool(tasks[0][1])
            if direction == "encode":
                items = [dict(b, anchor=a) for b, a, _ in tasks]
                if has_anchor:
                    streams, counts = baseline.encode_anchored_wave(model, args.device, base_to_id, alphabet_ids, items, args.cdf_bits, args.temperature, args.cdf_tie_eps)
                    first = [255] * len(items)
                else:
                    b, a, _ = tasks[0]
                    stream, symbol, predicted, nf, nq, _ = baseline.encode_block(model, args.device, base_to_id, alphabet_ids, b["payload"], a, args.cdf_bits, args.temperature, args.cdf_tie_eps)
                    streams, first = [stream], [symbol]
                    counts = {"predicted": predicted, "nll_float": nf, "nll_quantized": nq}
                payloads = [b["payload"] for b, _, _ in tasks]
                output.extend((b["index"], stream, symbol) for (b, _, _), stream, symbol in zip(tasks, streams, first))
            else:
                if has_anchor:
                    pairs, counts = baseline.decode_anchored_wave(model, args.device, base_to_id, alphabet_ids, tasks, args.cdf_bits, args.temperature, args.cdf_tie_eps)
                    payloads = [p for _, p in pairs]
                else:
                    b, a, stream = tasks[0]
                    p, predicted, nq = baseline.decode_block(model, args.device, base_to_id, alphabet_ids, stream, b["payload_len"], a, b["first_symbol"], args.cdf_bits, args.temperature, args.cdf_tie_eps)
                    pairs, payloads = [(b["index"], p)], [p]
                    counts = {"predicted": predicted, "nll_quantized": nq}
                output.extend(pairs)
            for (lane, _), (_, anchor, _), payload in zip(wave, tasks, payloads):
                contexts[lane] = derived_context(anchor, payload, args.anchor_len)
            baseline.synchronize_device(args.device)
            elapsed = time.perf_counter() - t
            full = has_anchor and len(wave) == args.per_gpu_batch
            stats["all_wave_gpu_seconds"] += elapsed
            if full:
                stats["full_wave_count"] += 1
                stats["full_wave_bases"] += sum(map(len, payloads))
                stats["full_wave_gpu_seconds"] += elapsed
            else:
                stats["partial_wave_count"] += 1
            stats["float_nll"] += counts.get("nll_float", 0)
            stats["quantized_nll"] += counts["nll_quantized"]
            stats["predicted_bases"] += counts["predicted"]
            if args.progress_every_waves and wave_num % args.progress_every_waves == 0:
                print(f"[CHAIN_{direction.upper()}] worker={rank} wave={wave_num} batch={len(wave)}", flush=True)
        stats["work_sec"] = time.perf_counter() - work_start
        if args.device == "cuda":
            import torch
            stats["peak_allocated_bytes"] = torch.cuda.max_memory_allocated()
            stats["peak_reserved_bytes"] = torch.cuda.max_memory_reserved()
    finally:
        baseline.cleanup_model(model, args.device)
    return output, stats


def run_workers(direction, args, groups):
    jobs = [(direction, rank, vars(args), chains) for rank, chains in enumerate(groups) if chains]
    with mp.get_context("spawn").Pool(len(jobs)) as pool:
        results = pool.map(worker, jobs)
    return sorted((record for records, _ in results for record in records)), [s for _, s in results]


def hot_metrics(stats):
    seconds = sum(s["full_wave_gpu_seconds"] for s in stats)
    bases = sum(s["full_wave_bases"] for s in stats)
    return {"bases_per_gpu_second": bases / seconds if seconds else None,
            "full_wave_bases": bases, "full_wave_gpu_seconds": seconds,
            "all_workers_have_full_wave": all(s["full_wave_count"] > 0 for s in stats),
            "definition": "sum of synchronized full-wave times including context preparation, model, CDF and range coder; excludes partial waves, model loading and archive I/O"}


def decode(args, path):
    start = time.perf_counter()
    metadata, raw = read_archive(path)
    if os.environ.get("ATTN_IMPLEMENTATION", "sdpa") != metadata["attention_implementation"]:
        raise ValueError("ATTN_IMPLEMENTATION differs from encoder; reproduce the archived attention backend")
    if str(Path(args.model).resolve()) != str(Path(metadata["model_path"]).resolve()):
        raise ValueError("model path differs from encoder; use the same checkpoint")
    settings = metadata["codec"]
    # Shapes and worker placement are part of the reproducibility contract.
    dec_args = SimpleNamespace(**(vars(args) | settings))
    blocks = decode_compact_block_index(raw["block_index_compact"], dec_args.block_size, dec_args.anchor_len)
    if not blocks or sum(b["payload_len"] for b in blocks) != metadata["sample"]["acgt_bases"]:
        raise ValueError("block index payload length mismatch")
    if sum(b["range_bytes"] for b in blocks) != len(raw["block_ranges"]):
        raise ValueError("block index range length mismatch")
    offset = 0
    for b in blocks:
        saved = metadata["anchor_storage"] == "all" or b["index"] % dec_args.checkpoint_blocks == 0
        size = (b["anchor_bases"] + 3) // 4 if saved else 0
        b["saved_anchor"] = unpack_acgt(raw["packed_anchors"][offset:offset + size], b["anchor_bases"]) if saved else None
        offset += size
        r = b["range_offset"]
        b["range_bytes"] = raw["block_ranges"][r:r + b["range_bytes"]]
    if offset != len(raw["packed_anchors"]):
        raise ValueError("checkpoint anchor stream length mismatch")
    groups = chain_groups(blocks, dec_args.checkpoint_blocks, dec_args.workers)
    records, stats = run_workers("decode", dec_args, groups)
    acgt = b"".join(p for _, p in records)
    side = baseline.raw_side_sample(raw, metadata["sample"]["acgt_bases"])
    restored = baseline.reconstruct_full_fasta(acgt, side)
    ok = sha(acgt) == metadata["sample"]["acgt_sha256"] and sha(restored) == metadata["sample"]["original_sha256"]
    result = {"full_fasta_roundtrip_ok": ok, "acgt_sha256": sha(acgt),
              "original_sha256": sha(restored), "end_to_end_sec": time.perf_counter() - start,
              "hot": hot_metrics(stats), "worker_stats": stats}
    if not ok:
        raise ValueError(f"full FASTA SHA-256 mismatch for {path}")
    out = Path(args.out_dir) / (path.stem + ".decoded.fa")
    with out.open("xb") as f:
        f.write(restored)
    result["end_to_end_sec"] = time.perf_counter() - start
    print(f"[CHAIN_DECODE_RESULT] archive={path.name} full_fasta_roundtrip=True", flush=True)
    return result


def encode(args):
    start = time.perf_counter()
    sample = baseline.read_fasta_sample(Path(args.fasta), args.max_sequence_chars)
    acgt = sample["acgt"]
    if not acgt or sample["records"] != 1 or sample["n_positions"] or sample["other_positions"] or sample["lowercase_positions"]:
        raise ValueError("requires one nonempty uppercase ACGT-only FASTA record; no filtering or joining")
    if args.require_exact_sequence_chars and len(acgt) != args.max_sequence_chars:
        raise ValueError("sequence length differs from requested length")
    if Path(args.fasta).read_bytes() != sample["original"]:
        raise ValueError("requires complete LF-terminated FASTA; use an explicit continuous input file, not implicit truncation")
    items = baseline.block_items_from_acgt(acgt, args.block_size, args.anchor_len)
    for item in items:
        item["anchor_bases"] = len(item["anchor"])
    groups = chain_groups(items, args.checkpoint_blocks, args.workers)
    full_counts = [sum(len(w) == args.per_gpu_batch and w[0][1]["anchor_bases"] > 0 for w in waves(g, args.per_gpu_batch)) if g else 0 for g in groups]
    if any(not g for g in groups):
        raise ValueError("fewer chains than workers")
    if args.require_full_wave and not all(full_counts):
        raise ValueError(f"not enough independent chains for full waves: {full_counts}; reduce batch/K or use a longer continuous input")
    print(f"[CHAIN_LAYOUT] blocks={len(items)} chains={sum(map(len, groups))} full_waves_per_worker={full_counts}", flush=True)
    records, stats = run_workers("encode", args, groups)
    if [r[0] for r in records] != list(range(len(items))):
        raise ValueError("encoded block coverage mismatch")
    ranges = b"".join(r[1] for r in records)
    index = b"".join(COMPACT_BLOCK_INDEX_STRUCT.pack(len(item["payload"]), len(r[1]), r[2], b"\0\0\0") for item, r in zip(items, records))
    metadata = {
        "format": "genos-decode-chain-experiment", "version": 1,
        "codec": {key: getattr(args, key) for key in (
            "block_size", "anchor_len", "checkpoint_blocks", "per_gpu_batch", "workers",
            "cdf_bits", "temperature", "cdf_tie_eps", "side_compression", "dtype",
            "deterministic", "strict_deterministic", "base_token_ids")},
        "model_path": str(Path(args.model).resolve()), "attention_implementation": os.environ.get("ATTN_IMPLEMENTATION", "sdpa"),
        "reference_fasta": str(REFERENCE_FASTA) if REFERENCE_FASTA else None,
        "reference_fasta_bytes": (
            REFERENCE_FASTA.stat().st_size
            if REFERENCE_FASTA is not None and REFERENCE_FASTA.is_file()
            else None
        ),
        "sample": {"acgt_bases": len(acgt), "original_bytes": len(sample["original"]),
                   "acgt_sha256": sha(acgt), "original_sha256": sha(sample["original"])},
    }
    results = {}
    for mode in ("all", "checkpoint"):
        anchors = b"".join(item["anchor_packed"] for item in items if mode == "all" or item["index"] % args.checkpoint_blocks == 0)
        raw = {"block_ranges": ranges, "block_index_compact": index, "packed_anchors": anchors, **sample["side_streams"]}
        path = Path(args.out_dir) / f"{mode}.gchain"
        results[mode] = write_archive(path, metadata | {"anchor_storage": mode}, raw)
    # Verify equality from the written artifacts, not only the shared source buffer.
    _, full = read_archive(Path(results["all"]["archive"]))
    _, sparse = read_archive(Path(results["checkpoint"]["archive"]))
    if full["block_ranges"] != sparse["block_ranges"] or full["block_index_compact"] != sparse["block_index_compact"]:
        raise ValueError("paired archives changed range bytes/index")
    return {"archives": results, "range_stream_identical": True,
            "range_sha256": sha(ranges), "worker_stats": stats, "hot": hot_metrics(stats),
            "end_to_end_paired_encode_sec": time.perf_counter() - start,
            "archive_bpb_saved": results["all"]["archive_bpb"] - results["checkpoint"]["archive_bpb"],
            "timing_note": "one shared encoding pass plus writing both archives; not two independent compression measurements"}


def parse_args():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model", required=True)
    p.add_argument("--fasta")
    p.add_argument("--archive", type=Path, help="decode only; source FASTA is not read")
    p.add_argument("--out-dir", required=True)
    for name, default in (("block-size", 256), ("anchor-len", 256), ("per-gpu-batch", 224),
                          ("workers", 8), ("cdf-bits", 12), ("max-sequence-chars", 14745600),
                          ("checkpoint-blocks", int(os.environ.get("CHECKPOINT_BLOCKS", "8"))),
                          ("progress-every-waves", 0)):
        p.add_argument("--" + name, type=int, default=default)
    p.add_argument("--gpu-ids", default="0,1,2,3,4,5,6,7")
    p.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    p.add_argument("--dtype", choices=("fp32", "bf16", "fp16", "auto"), default="bf16")
    p.add_argument("--temperature", type=float, default=1.0)
    p.add_argument("--cdf-tie-eps", type=float, default=0.0)
    p.add_argument("--side-compression", default="brotli_11")
    p.add_argument("--base-token-ids")
    p.add_argument("--trust-remote-code", action="store_true")
    p.add_argument("--strict-deterministic", action="store_true")
    for name, default in (("decode", True), ("deterministic", False),
                          ("require-full-wave", True), ("require-exact-sequence-chars", True)):
        p.add_argument("--" + name, action=argparse.BooleanOptionalAction, default=default)
    args = p.parse_args()
    for key in ("block_size", "anchor_len", "per_gpu_batch", "workers", "checkpoint_blocks", "max_sequence_chars"):
        if getattr(args, key) <= 0:
            p.error(f"{key} must be positive")
    if args.progress_every_waves < 0 or not 2 <= args.cdf_bits <= 24 or args.temperature <= 0:
        p.error("require progress >= 0, 2 <= cdf_bits <= 24 and temperature > 0")
    if not args.archive and not args.fasta:
        p.error("--fasta or --archive is required")
    if args.workers > len(baseline.parse_csv(args.gpu_ids)):
        p.error("workers exceeds GPU IDs")
    return args


def main():
    args = parse_args()
    out = Path(args.out_dir).resolve()
    allowed = Path(__file__).resolve().parents[1] / "outputs"
    if allowed not in out.parents:
        raise ValueError(f"out-dir must be a subdirectory of {allowed}")
    out.mkdir(parents=True, exist_ok=True)
    summary_path = out / "batched_block_anchor_roundtrip_8gpu_summary.json"
    if summary_path.exists() or any(out.glob("*.gchain")) or any(out.glob("*.decoded.fa")):
        raise ValueError("refusing to overwrite previous experiment outputs")
    start = time.perf_counter()
    result = {"settings": {k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items()}}
    if args.archive:
        result["decode"] = decode(args, args.archive)
    else:
        result["encode"] = encode(args)
        if args.decode:
            result["decode"] = {mode: decode(args, Path(info["archive"])) for mode, info in result["encode"]["archives"].items()}
        else:
            result["decode"] = None
    result["elapsed_total_sec"] = time.perf_counter() - start
    summary_path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(f"[CHAIN_SUMMARY] {summary_path}", flush=True)


if __name__ == "__main__":
    main()
