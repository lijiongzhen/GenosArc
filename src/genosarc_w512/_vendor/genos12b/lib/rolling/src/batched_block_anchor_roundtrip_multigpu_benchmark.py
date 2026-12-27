#!/usr/bin/env python3
"""Fixed-length multi-GPU benchmark with full-wave hot-path timing.

The codec behavior is inherited from the inspected block-anchor baseline, but
this independent entry records compact benchmark metrics without modifying the
six frozen vendor source files.
"""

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
from typing import Any, Dict, List, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from batched_block_anchor_roundtrip import (  # noqa: E402
    block_items_from_acgt,
    cleanup_model,
    decode_anchored_wave,
    encode_anchored_wave,
    model_args,
)
from block_anchor_fasta_archive_codec import (  # noqa: E402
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
    write_archive_v2b,
)
from block_anchor_fasta_archive_codec import load_raw_blobs  # noqa: E402
from full_fasta_range_archive_probe import read_fasta_sample, reconstruct_full_fasta  # noqa: E402
from streaming_fasta_archive_codec import load_codec_model, setup_deterministic, sha256_hex  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Multi-GPU batched block-anchor roundtrip.")
    parser.add_argument("--model", required=True)
    parser.add_argument("--fasta", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--max-sequence-chars", type=int, default=5_000_000)
    parser.add_argument("--block-size", type=int, default=8192)
    parser.add_argument("--anchor-len", type=int, default=64)
    parser.add_argument("--per-gpu-batch", type=int, default=64)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--gpu-ids", default="0,1,2,3,4,5,6,7")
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
    parser.add_argument(
        "--progress-every-waves",
        type=int,
        default=0,
        help="Print cumulative progress every N waves; 0 disables hot-loop progress logs.",
    )
    parser.add_argument(
        "--require-full-wave",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Require every GPU worker to receive at least one full per-gpu batch.",
    )
    parser.add_argument(
        "--require-exact-sequence-chars",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Fail when the FASTA contains fewer sequence characters than requested.",
    )
    parser.add_argument(
        "--decode",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Run archive decode and lossless roundtrip verification after encoding.",
    )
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


def set_worker_gpu(args_dict: Dict[str, Any], local_rank: int) -> None:
    if args_dict["device"] == "cuda":
        import torch

        torch.cuda.set_device(int(local_rank))


def synchronize_device(device: str) -> None:
    """Close a hot-path timing boundary without adding logging in the loop."""
    if device == "cuda":
        import torch

        torch.cuda.synchronize()


def full_wave_hot_summary(worker_stats: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Aggregate useful bases per GPU-second over full-batch waves only."""
    eligible = [stats for stats in worker_stats if int(stats["full_wave_count"]) > 0]
    bases = sum(int(stats["full_wave_bases"]) for stats in eligible)
    hot_elapsed = sum(float(stats["full_wave_hot_elapsed_sec"]) for stats in eligible)
    active_call_elapsed = sum(
        float(stats["full_wave_active_call_elapsed_sec"]) for stats in eligible
    )
    inter_wave_gap = sum(
        float(stats["full_wave_inter_wave_gap_sec"]) for stats in eligible
    )
    per_worker_speeds = [
        float(stats["full_wave_hot_bases_per_sec"]) for stats in eligible
    ]
    return {
        "definition": (
            "full-wave payload bases divided by the synchronized full-wave hot window; "
            "excludes input preparation, model load, unanchored block 0, partial waves, "
            "archive finalization, and model cleanup"
        ),
        "workers_total": len(worker_stats),
        "workers_with_full_wave": len(eligible),
        "all_workers_have_full_wave": len(eligible) == len(worker_stats),
        "full_wave_count": sum(int(stats["full_wave_count"]) for stats in eligible),
        "full_wave_bases": bases,
        "full_wave_hot_gpu_seconds": hot_elapsed,
        "full_wave_active_call_gpu_seconds": active_call_elapsed,
        "full_wave_inter_wave_gap_gpu_seconds": inter_wave_gap,
        "bases_per_gpu_second": bases / hot_elapsed if hot_elapsed else 0.0,
        "per_worker_bases_per_sec_min": min(per_worker_speeds) if per_worker_speeds else 0.0,
        "per_worker_bases_per_sec_max": max(per_worker_speeds) if per_worker_speeds else 0.0,
        "per_worker_bases_per_sec_mean": (
            sum(per_worker_speeds) / len(per_worker_speeds) if per_worker_speeds else 0.0
        ),
    }


def encode_worker(payload: Tuple[int, int, str, Dict[str, Any], List[Dict[str, Any]]]) -> Dict[str, Any]:
    worker_id, local_rank, gpu_id, args_dict, items = payload
    set_worker_gpu(args_dict, local_rank)
    args = SimpleNamespace(**args_dict)
    setup_deterministic(args.deterministic, args.strict_deterministic)
    model_load_start = time.perf_counter()
    model, _, base_to_id, alphabet_ids = load_codec_model(model_args(args))
    model_load_elapsed = time.perf_counter() - model_load_start

    encoded: List[Dict[str, Any]] = []
    total_acgt = 0
    total_predicted = 0
    total_float_nll = 0.0
    total_quantized_nll = 0.0
    total_true_prob = 0.0
    start = time.perf_counter()
    work_elapsed = 0.0
    cleanup_elapsed = 0.0
    full_wave_count = 0
    partial_wave_count = 0
    full_wave_bases = 0
    full_wave_active_call_elapsed = 0.0
    full_wave_window_start = None
    full_wave_hot_elapsed = 0.0

    try:
        serial = [item for item in items if not item["anchor"]]
        anchored = [item for item in items if item["anchor"]]

        for item in serial:
            block_start = time.perf_counter()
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
                f"elapsed={time.perf_counter() - block_start:.1f}s",
                flush=True,
            )

        for wave_index, offset in enumerate(range(0, len(anchored), args.per_gpu_batch), start=1):
            wave_items = anchored[offset : offset + args.per_gpu_batch]
            is_full_wave = len(wave_items) == args.per_gpu_batch
            if is_full_wave:
                synchronize_device(args.device)
                active_start = time.perf_counter()
                if full_wave_window_start is None:
                    full_wave_window_start = active_start
            else:
                active_start = None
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
            if is_full_wave:
                synchronize_device(args.device)
                active_end = time.perf_counter()
                full_wave_count += 1
                full_wave_bases += sum(len(item["payload"]) for item in wave_items)
                full_wave_active_call_elapsed += active_end - active_start
                full_wave_hot_elapsed = active_end - full_wave_window_start
            else:
                partial_wave_count += 1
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
            if args.progress_every_waves > 0 and wave_index % args.progress_every_waves == 0:
                elapsed = time.perf_counter() - start
                print(
                    "[MGPU_ENCODE_WAVE] "
                    f"worker={worker_id} gpu={gpu_id} wave={wave_index} "
                    f"batch={len(wave_items)} blocks={len(encoded)}/{len(items)} "
                    f"speed={total_acgt / elapsed if elapsed else 0.0:.1f} acgt/s "
                    f"full_wave={is_full_wave}",
                    flush=True,
                )
        work_elapsed = time.perf_counter() - start
    finally:
        cleanup_start = time.perf_counter()
        cleanup_model(model, args.device)
        cleanup_elapsed = time.perf_counter() - cleanup_start

    full_wave_inter_wave_gap = max(
        full_wave_hot_elapsed - full_wave_active_call_elapsed,
        0.0,
    )
    return {
        "worker_id": worker_id,
        "gpu_id": gpu_id,
        "encoded": encoded,
        "stats": {
            "acgt_bases": total_acgt,
            "predicted_bases": total_predicted,
            "blocks": len(items),
            "elapsed_sec": work_elapsed,
            "acgt_bases_per_sec": total_acgt / work_elapsed if work_elapsed else 0.0,
            "float_nll": total_float_nll,
            "quantized_nll": total_quantized_nll,
            "true_prob_sum": total_true_prob,
            "model_load_elapsed_sec": model_load_elapsed,
            "cleanup_elapsed_sec": cleanup_elapsed,
            "full_wave_count": full_wave_count,
            "partial_wave_count": partial_wave_count,
            "full_wave_bases": full_wave_bases,
            "full_wave_hot_elapsed_sec": full_wave_hot_elapsed,
            "full_wave_active_call_elapsed_sec": full_wave_active_call_elapsed,
            "full_wave_inter_wave_gap_sec": full_wave_inter_wave_gap,
            "full_wave_hot_bases_per_sec": (
                full_wave_bases / full_wave_hot_elapsed if full_wave_hot_elapsed else 0.0
            ),
        },
    }


def decode_worker(payload: Tuple[int, int, str, Dict[str, Any], Dict[str, Any], List[Any]]) -> Dict[str, Any]:
    worker_id, local_rank, gpu_id, args_dict, metadata, tasks = payload
    set_worker_gpu(args_dict, local_rank)
    args = SimpleNamespace(**args_dict)
    setup_deterministic(args.deterministic, args.strict_deterministic)
    model_load_start = time.perf_counter()
    model, _, base_to_id, alphabet_ids = load_codec_model(model_args(args))
    model_load_elapsed = time.perf_counter() - model_load_start

    payloads: List[Tuple[int, bytes]] = []
    total_acgt = 0
    total_predicted = 0
    total_quantized_nll = 0.0
    start = time.perf_counter()
    work_elapsed = 0.0
    cleanup_elapsed = 0.0
    full_wave_count = 0
    partial_wave_count = 0
    full_wave_bases = 0
    full_wave_active_call_elapsed = 0.0
    full_wave_window_start = None
    full_wave_hot_elapsed = 0.0

    try:
        serial = [task for task in tasks if not task[1]]
        anchored = [task for task in tasks if task[1]]

        for block, anchor, range_bytes in serial:
            block_start = time.perf_counter()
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
                f"elapsed={time.perf_counter() - block_start:.1f}s",
                flush=True,
            )

        for wave_index, offset in enumerate(range(0, len(anchored), args.per_gpu_batch), start=1):
            wave_tasks = anchored[offset : offset + args.per_gpu_batch]
            is_full_wave = len(wave_tasks) == args.per_gpu_batch
            if is_full_wave:
                synchronize_device(args.device)
                active_start = time.perf_counter()
                if full_wave_window_start is None:
                    full_wave_window_start = active_start
            else:
                active_start = None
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
            if is_full_wave:
                synchronize_device(args.device)
                active_end = time.perf_counter()
                full_wave_count += 1
                full_wave_bases += sum(
                    int(task[0]["payload_len"]) for task in wave_tasks
                )
                full_wave_active_call_elapsed += active_end - active_start
                full_wave_hot_elapsed = active_end - full_wave_window_start
            else:
                partial_wave_count += 1
            for block_index, payload_bytes in wave_payloads:
                block = wave_tasks[[int(task[0]["index"]) for task in wave_tasks].index(block_index)][0]
                if block.get("payload_sha256") and hashlib.sha256(payload_bytes).hexdigest() != block["payload_sha256"]:
                    raise ValueError(f"payload SHA mismatch for block {block_index}")
            payloads.extend(wave_payloads)
            total_acgt += sum(len(payload_bytes) for _idx, payload_bytes in wave_payloads)
            total_predicted += int(wave_stats["predicted"])
            total_quantized_nll += float(wave_stats["nll_quantized"])
            if args.progress_every_waves > 0 and wave_index % args.progress_every_waves == 0:
                elapsed = time.perf_counter() - start
                print(
                    "[MGPU_DECODE_WAVE] "
                    f"worker={worker_id} gpu={gpu_id} wave={wave_index} "
                    f"batch={len(wave_tasks)} blocks={len(payloads)}/{len(tasks)} "
                    f"speed={total_acgt / elapsed if elapsed else 0.0:.1f} acgt/s "
                    f"full_wave={is_full_wave}",
                    flush=True,
                )
        work_elapsed = time.perf_counter() - start
    finally:
        cleanup_start = time.perf_counter()
        cleanup_model(model, args.device)
        cleanup_elapsed = time.perf_counter() - cleanup_start

    full_wave_inter_wave_gap = max(
        full_wave_hot_elapsed - full_wave_active_call_elapsed,
        0.0,
    )
    return {
        "worker_id": worker_id,
        "gpu_id": gpu_id,
        "payloads": payloads,
        "stats": {
            "acgt_bases": total_acgt,
            "predicted_bases": total_predicted,
            "blocks": len(tasks),
            "elapsed_sec": work_elapsed,
            "acgt_bases_per_sec": total_acgt / work_elapsed if work_elapsed else 0.0,
            "quantized_nll": total_quantized_nll,
            "model_load_elapsed_sec": model_load_elapsed,
            "cleanup_elapsed_sec": cleanup_elapsed,
            "full_wave_count": full_wave_count,
            "partial_wave_count": partial_wave_count,
            "full_wave_bases": full_wave_bases,
            "full_wave_hot_elapsed_sec": full_wave_hot_elapsed,
            "full_wave_active_call_elapsed_sec": full_wave_active_call_elapsed,
            "full_wave_inter_wave_gap_sec": full_wave_inter_wave_gap,
            "full_wave_hot_bases_per_sec": (
                full_wave_bases / full_wave_hot_elapsed if full_wave_hot_elapsed else 0.0
            ),
        },
    }


def run_encode_multigpu(args: argparse.Namespace) -> Dict[str, Any]:
    encode_end_to_end_start = time.perf_counter()
    input_prepare_start = time.perf_counter()
    out_dir = Path(args.out_dir)
    archive = out_dir / "sample.batched.8gpu.gfarcb"
    sample = read_fasta_sample(Path(args.fasta), args.max_sequence_chars)
    if (
        args.require_exact_sequence_chars
        and int(sample["total_sequence_chars"]) != args.max_sequence_chars
    ):
        raise ValueError(
            "FASTA sequence length does not match --max-sequence-chars: "
            f"{sample['total_sequence_chars']} != {args.max_sequence_chars}"
        )
    acgt = sample["acgt"]
    items = block_items_from_acgt(acgt, args.block_size, args.anchor_len)
    gpu_ids = parse_csv(args.gpu_ids)
    workers = min(max(args.workers, 1), len(gpu_ids), max(len(items), 1))
    groups = shard_round_robin(items, workers) if items else []
    anchored_counts = [sum(bool(item["anchor"]) for item in group) for group in groups]
    if args.require_full_wave and any(
        count < args.per_gpu_batch for count in anchored_counts
    ):
        raise ValueError(
            "at least one worker cannot form a full wave: "
            f"anchored_blocks_per_worker={anchored_counts} "
            f"per_gpu_batch={args.per_gpu_batch}"
        )
    input_prepare_elapsed = time.perf_counter() - input_prepare_start

    print(
        "[MGPU_ENCODE_READ] "
        f"total={sample['total_sequence_chars']} acgt={len(acgt)} "
        f"blocks={len(items)} workers={workers} gpus={','.join(gpu_ids[:workers])} "
        f"per_gpu_batch={args.per_gpu_batch}",
        flush=True,
    )

    worker_pool_start = time.perf_counter()
    if items:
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
    encode_elapsed = time.perf_counter() - worker_pool_start

    archive_finalize_start = time.perf_counter()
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
        "worker_stats": worker_stats,
        "full_wave_hot_stats": full_wave_hot_summary(worker_stats),
    }
    archive.parent.mkdir(parents=True, exist_ok=True)
    write_archive_v2b(archive, metadata, blobs)
    archive_bytes = archive.stat().st_size
    archive_finalize_elapsed = time.perf_counter() - archive_finalize_start
    encode_end_to_end_elapsed = time.perf_counter() - encode_end_to_end_start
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
            "block_layout_summary": {
                "total_blocks": len(blocks),
                "anchored_blocks": sum(block.anchor_bases > 0 for block in blocks),
                "full_payload_blocks": sum(
                    block.payload_len == args.block_size for block in blocks
                ),
                "tail_payload_bases": (
                    blocks[-1].payload_len
                    if blocks and blocks[-1].payload_len != args.block_size
                    else 0
                ),
            },
            "timing": {
                "input_read_and_block_prepare_sec": input_prepare_elapsed,
                "input_read_and_block_prepare_bases_per_sec": (
                    len(acgt) / input_prepare_elapsed if input_prepare_elapsed else 0.0
                ),
                "worker_pool_wall_sec": encode_elapsed,
                "archive_assemble_compress_write_sec": archive_finalize_elapsed,
                "archive_assemble_compress_write_bases_per_sec": (
                    len(acgt) / archive_finalize_elapsed if archive_finalize_elapsed else 0.0
                ),
                "encode_end_to_end_sec": encode_end_to_end_elapsed,
                "encode_end_to_end_bases_per_sec": (
                    len(acgt) / encode_end_to_end_elapsed if encode_end_to_end_elapsed else 0.0
                ),
                "summary_json_write_excluded": True,
            },
        }
    )
    print(
        "[MGPU_ENCODE_RESULT] "
        f"archive={archive_bytes} bytes bpb={metadata['archive_bits_per_total_base']:.6f} "
        f"hot_speed={metadata['full_wave_hot_stats']['bases_per_gpu_second']:.1f} bases/gpu-s "
        f"end_to_end={encode_end_to_end_elapsed:.1f}s",
        flush=True,
    )
    return metadata


def run_decode_multigpu(args: argparse.Namespace, archive: Path) -> Dict[str, Any]:
    decode_end_to_end_start = time.perf_counter()
    archive_prepare_start = time.perf_counter()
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
    groups = shard_round_robin(tasks, workers) if tasks else []
    archive_prepare_elapsed = time.perf_counter() - archive_prepare_start

    print(
        "[MGPU_DECODE_READ] "
        f"archive={archive} tasks={len(tasks)} workers={workers} "
        f"gpus={','.join(gpu_ids[:workers])} per_gpu_batch={args.per_gpu_batch}",
        flush=True,
    )

    worker_pool_start = time.perf_counter()
    if tasks:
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
    decode_elapsed = time.perf_counter() - worker_pool_start

    restore_verify_start = time.perf_counter()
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

    payloads.sort(key=lambda item: item[0])
    acgt = b"".join(payload for _idx, payload in payloads)
    sample_meta = metadata["sample"]
    side_sample = raw_side_sample(raw, int(sample_meta["total_sequence_chars"]))
    restored = reconstruct_full_fasta(acgt, side_sample)
    out_fasta = Path(args.out_dir) / "decoded.8gpu.fa"
    out_fasta.write_bytes(restored)
    acgt_sha = sha256_hex(acgt)
    restored_sha = sha256_hex(restored)
    restore_verify_elapsed = time.perf_counter() - restore_verify_start
    decode_end_to_end_elapsed = time.perf_counter() - decode_end_to_end_start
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
        "worker_stats": worker_stats,
        "full_wave_hot_stats": full_wave_hot_summary(worker_stats),
        "timing": {
            "archive_read_decompress_task_prepare_sec": archive_prepare_elapsed,
            "archive_read_decompress_task_prepare_bases_per_sec": (
                len(acgt) / archive_prepare_elapsed if archive_prepare_elapsed else 0.0
            ),
            "worker_pool_wall_sec": decode_elapsed,
            "restore_write_verify_sec": restore_verify_elapsed,
            "restore_write_verify_bases_per_sec": (
                len(acgt) / restore_verify_elapsed if restore_verify_elapsed else 0.0
            ),
            "decode_end_to_end_sec": decode_end_to_end_elapsed,
            "decode_end_to_end_bases_per_sec": (
                len(acgt) / decode_end_to_end_elapsed if decode_end_to_end_elapsed else 0.0
            ),
            "summary_json_write_excluded": True,
        },
    }
    print(
        "[MGPU_DECODE_RESULT] "
        f"full_fasta_roundtrip={result['full_fasta_roundtrip_ok']} "
        f"hot_speed={result['full_wave_hot_stats']['bases_per_gpu_second']:.1f} bases/gpu-s "
        f"end_to_end={decode_end_to_end_elapsed:.1f}s",
        flush=True,
    )
    return result


def main() -> int:
    args = parse_args()
    if args.workers <= 0:
        raise ValueError("--workers must be > 0")
    if args.per_gpu_batch <= 0:
        raise ValueError("--per-gpu-batch must be > 0")
    if args.max_sequence_chars <= 0:
        raise ValueError("--max-sequence-chars must be > 0")
    if args.block_size <= 0:
        raise ValueError("--block-size must be > 0")
    if args.anchor_len <= 0:
        raise ValueError("--anchor-len must be > 0")
    if args.progress_every_waves < 0:
        raise ValueError("--progress-every-waves must be >= 0")
    setup_deterministic(args.deterministic, args.strict_deterministic)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    total_start = time.perf_counter()
    encode_result = run_encode_multigpu(args)
    decode_result = None
    if args.decode:
        decode_result = run_decode_multigpu(args, Path(encode_result["archive"]))
    else:
        print(
            "[MGPU_ENCODE_ONLY] decode and lossless roundtrip verification skipped",
            flush=True,
        )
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
            "require_full_wave": args.require_full_wave,
            "require_exact_sequence_chars": args.require_exact_sequence_chars,
            "decode_enabled": args.decode,
            "progress_every_waves": args.progress_every_waves,
        },
        "encode": encode_result,
        "decode": decode_result,
        "elapsed_total_sec": time.perf_counter() - total_start,
    }
    summary_path = out_dir / "batched_block_anchor_roundtrip_8gpu_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    print(f"[MGPU_SUMMARY] wrote {summary_path}", flush=True)
    if decode_result is None:
        return 0
    return 0 if decode_result["full_fasta_roundtrip_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
