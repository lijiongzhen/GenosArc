#!/usr/bin/env python3
"""Assigned Decode-Chain model-only Rolling KV experiment.

功能：
    在模型推理开始前创建 ``workers * per_gpu_batch`` 条 DecodeChain，将完整
    ACGT 输入按连续坐标近似等长地分配给这些 chain。每条 chain 仅在自己的起点
    冷启动一次，随后同一个 RingState 跨越所有归档/测速 chunk 持续滚动，直到该
    chain 的分配区间结束。每条 chain 只有首碱基使用 packed 2-bit seed，其余碱基
    全部使用模型 CDF12 Range 码流。

相对 ``zero_context_rolling_flex_experiment.py`` 的改动：
    * 删除固定 ``CHAIN_LENGTH`` 参数及周期性按长度重启；
    * ``PER_GPU_BATCH`` 同时表示每卡预分配的 DecodeChain/lane 数；
    * chain 边界由总碱基数、workers 和 per_gpu_batch 确定性均分得到；
    * 每个 worker 在整个方向上只创建一个 batched RingState；
    * 支持均分后长度相差 1 bp 的尾端 active-row，短 row 只做确定性 dummy 推进，
      不写码流、不计 NLL、不改变其他 row 的因果上下文；
    * 使用独立 magic、归档后缀、runtime revision 和 summary 文件名。
    * 2026-09-15 将独立入口的默认规模更新为每卡 768 条 chain、100,663,296 bp，
      用于 Genos-10B/Genos-10B-v2 的 W64/W128/W256 同 batch 六组对照。

不变项：
    固定容量原位环形 KV、单调 RoPE 位置、批量 CDF 搬运、完整 FASTA SHA-256
    回环、编码/解码 CDF transcript 对照，以及旧 V2/V3/Flex V1 的代码和格式。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import multiprocessing as mp
import os
import struct
import time
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import packed_anchor_chain_experiment as common
from streaming_fasta_archive_codec import ArithmeticDecoder, ArithmeticEncoder, decode_symbol, encode_symbol
from zero_context_chain_codec import RingState, batched_cdfs


base = common.baseline
MAGIC = b"GFARC_ZERO_CONTEXT_ROLLING_ASSIGNED_V1\n"
FLEX_V1_MAGIC = b"GFARC_ZERO_CONTEXT_ROLLING_FLEX_V1\n"
INDEX = struct.Struct("<II")  # payload length, model Range stream length
ALPHABET = b"ACGT"
DUMMY_BASE = ord("A")
RUNTIME_REVISION = "zero_context_rolling_assigned_v1"
CODEC_KEYS = (
    "strategy", "block_size", "kv_window", "warmup_bases",
    "per_gpu_batch", "workers", "cdf_bits", "temperature", "cdf_tie_eps",
    "side_compression", "dtype", "deterministic", "strict_deterministic",
    "base_token_ids",
)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def assigned_chain_bounds(total_bases: int, workers: int, per_gpu_batch: int):
    """Return contiguous, exhaustive DecodeChain bounds with no fixed length."""

    chain_count = workers * per_gpu_batch
    if total_bases <= 0:
        raise ValueError("assigned DecodeChain input must be non-empty")
    if chain_count <= 0 or chain_count > total_bases:
        raise ValueError("DecodeChain count must be in [1, total_bases]")
    return [
        (
            (chain_index * total_bases) // chain_count,
            ((chain_index + 1) * total_bases) // chain_count,
        )
        for chain_index in range(chain_count)
    ]


def _chain_points(length: int, block_size: int, warmup_bases: int):
    """Split one assigned chain into archive chunks, once at its warmup edge."""

    points = [0]
    boundaries = [length]
    if 0 < warmup_bases < length:
        boundaries.insert(0, warmup_bases)
    for boundary in boundaries:
        while points[-1] + block_size < boundary:
            points.append(points[-1] + block_size)
        if points[-1] != boundary:
            points.append(boundary)
    return points


def iter_block_layout(
    total_bases: int,
    block_size: int,
    workers: int,
    per_gpu_batch: int,
    warmup_bases: int,
):
    """Yield the deterministic archive layout for pre-assigned DecodeChains."""

    block_index = 0
    for chain_index, (chain_start, chain_end) in enumerate(
        assigned_chain_bounds(total_bases, workers, per_gpu_batch)
    ):
        length = chain_end - chain_start
        points = _chain_points(length, block_size, warmup_bases)
        for depth, (start, end) in enumerate(zip(points, points[1:])):
            yield {
                "index": block_index,
                "chain_index": chain_index,
                "depth": depth,
                "chain_offset": start,
                "payload_len": end - start,
                "scored": start >= warmup_bases,
                "acgt_start": chain_start + start,
            }
            block_index += 1


def make_chains(
    acgt: bytes,
    block_size: int,
    workers: int,
    per_gpu_batch: int,
    warmup_bases: int,
):
    """Materialize assigned chains while preserving source coordinate order."""

    chains = []
    current = None
    for item in iter_block_layout(
        len(acgt), block_size, workers, per_gpu_batch, warmup_bases
    ):
        if current is None or item["chain_index"] != current[0]["chain_index"]:
            current = []
            chains.append(current)
        block = dict(item)
        start = block.pop("acgt_start")
        block["payload"] = acgt[start : start + block["payload_len"]]
        current.append(block)
    return chains


def distribute(chains, workers: int, per_gpu_batch: int):
    """Round-robin assigned chains so every worker owns exactly one full batch."""

    expected = workers * per_gpu_batch
    if len(chains) != expected:
        raise ValueError(f"expected {expected} assigned chains, found {len(chains)}")
    groups = [[] for _ in range(workers)]
    for chain_index, chain in enumerate(chains):
        groups[chain_index % workers].append(chain)
    if any(len(group) != per_gpu_batch for group in groups):
        raise RuntimeError("assigned DecodeChain distribution is not a full batch per worker")
    return groups


def pack_first_symbols(chains) -> bytes:
    return common.pack_acgt(bytes(chain[0]["payload"][0] for chain in chains))


def unpack_first_symbols(data: bytes, count: int) -> bytes:
    expected = (count + 3) // 4
    if len(data) != expected:
        raise ValueError("invalid packed assigned-chain first-symbol length")
    return common.unpack_acgt(data, count)


def cdf_digest(records) -> str:
    digest = hashlib.sha256()
    for record in sorted(records, key=lambda value: value["index"]):
        digest.update(struct.pack("<Q", record["index"]))
        digest.update(bytes.fromhex(record["cdf_sha256"]))
    return digest.hexdigest()


def _process_wave(model, args, mapping, alphabet_ids, batch, depth, direction, state):
    """Process one chunk depth without resetting any assigned DecodeChain state."""

    blocks = [chain[depth] if depth < len(chain) else None for chain in batch]
    active_blocks = [block for block in blocks if block is not None]
    if not active_blocks:
        raise ValueError("assigned wave contains no real blocks")
    chain_offsets = {block["chain_offset"] for block in active_blocks}
    if len(chain_offsets) != 1:
        raise ValueError("assigned wave must share one real chain offset")
    scored_flags = {block["scored"] for block in active_blocks}
    if len(scored_flags) != 1:
        raise ValueError("assigned wave cannot mix warmup and scored blocks")

    max_payload_len = max(block["payload_len"] for block in active_blocks)
    coders = []
    for block in blocks:
        if block is None:
            coders.append(None)
        elif direction == "encode":
            coders.append(ArithmeticEncoder())
        else:
            coders.append(ArithmeticDecoder(block["stream"]))

    outputs = [bytearray() for _ in batch]
    hashes = [hashlib.sha256() for _ in batch]
    predicted = 0
    float_nll = 0.0
    quantized_nll = 0.0
    total_freq = 1 << args.cdf_bits

    for offset in range(max_payload_len):
        row_cdfs = None
        if state.logits is not None:
            row_cdfs = batched_cdfs(
                state.logits,
                alphabet_ids,
                args.temperature,
                args.cdf_bits,
                args.cdf_tie_eps,
            )
        next_bases = []
        for row, block in enumerate(blocks):
            active = block is not None and offset < block["payload_len"]
            if not active:
                next_bases.append(DUMMY_BASE)
                continue
            if state.logits is None:
                if block["chain_offset"] != 0 or offset != 0:
                    raise ValueError("only each assigned DecodeChain's first base may be unpredicted")
                value = block["payload"][0] if direction == "encode" else block["chain_first_symbol"]
                symbol = ALPHABET.index(value)
            else:
                counts, probs = row_cdfs[row]
                hashes[row].update(struct.pack("<4I", *counts))
                if direction == "encode":
                    symbol = ALPHABET.index(block["payload"][offset])
                    encode_symbol(coders[row], counts, symbol, total_freq)
                else:
                    symbol = decode_symbol(coders[row], counts, total_freq)
                predicted += 1
                float_nll -= math.log2(max(probs[symbol], 1e-45))
                quantized_nll -= math.log2(counts[symbol] / total_freq)
                value = ALPHABET[symbol]
            outputs[row].append(value)
            next_bases.append(value)

        # Every physical row advances to keep one fixed batch shape. Rows whose
        # assigned chain already ended consume a deterministic dummy A; those
        # states are never used for a later real symbol and never enter metrics.
        state.consume_bases(next_bases)

    records = []
    for row, block in enumerate(blocks):
        if block is None:
            continue
        payload = bytes(outputs[row])
        if len(payload) != block["payload_len"]:
            raise RuntimeError("assigned row produced the wrong payload length")
        if direction == "encode" and payload != block["payload"]:
            raise ValueError("assigned encoder payload reconstruction mismatch")
        stream = coders[row].finish() if direction == "encode" else block["stream"]
        records.append({
            "index": block["index"],
            "chain_index": block["chain_index"],
            "depth": depth,
            "chain_offset": block["chain_offset"],
            "payload_len": len(payload),
            "payload": payload if direction == "decode" else None,
            "stream": stream,
            "cdf_sha256": hashes[row].hexdigest(),
            "predicted_bases": len(payload) - (1 if block["chain_offset"] == 0 else 0),
            "scored": block["scored"],
        })

    final_cache_len = state.cache.get_seq_length()
    expected = min(args.kv_window, state.next_position)
    if final_cache_len != expected or state.max_cache_len > args.kv_window:
        raise RuntimeError(
            "assigned rolling cache bound violated: "
            f"final={final_cache_len} expected={expected} max={state.max_cache_len} "
            f"limit={args.kv_window}"
        )
    full_real_wave = (
        len(active_blocks) == len(batch)
        and all(block["payload_len"] == max_payload_len for block in active_blocks)
    )
    totals = {
        "predicted_bases": predicted,
        "float_nll": float_nll,
        "quantized_nll": quantized_nll,
        "payload_bases": sum(len(output) for output in outputs),
        "selected_stream_bytes": sum(len(record["stream"]) for record in records),
        "max_cache_len": state.max_cache_len,
        "final_cache_len": final_cache_len,
        "state_retained": True,
        "scored": active_blocks[0]["scored"],
        "full_real_wave": full_real_wave,
    }
    return records, totals, state


def _empty_stats():
    return {
        "model_load_sec": 0.0,
        "work_sec": 0.0,
        "all_payload_bases": 0,
        "all_predicted_bases": 0,
        "all_float_nll": 0.0,
        "all_quantized_nll": 0.0,
        "scored_payload_bases": 0,
        "scored_predicted_bases": 0,
        "scored_float_nll": 0.0,
        "scored_quantized_nll": 0.0,
        "scored_selected_stream_bytes": 0,
        "scored_full_wave_bases": 0,
        "scored_full_wave_gpu_seconds": 0.0,
        "scored_full_wave_count": 0,
        "warmup_wave_count": 0,
        "partial_wave_count": 0,
        "max_cache_len": 0,
        "max_final_cache_len": 0,
        "processed_wave_count": 0,
        "state_lifecycle_check_count": 0,
        "ring_state_create_count": 0,
        "assigned_chain_count": 0,
        "cold_start_count": 0,
        "peak_allocated_bytes": 0,
        "peak_reserved_bytes": 0,
    }


def run_worker(job):
    direction, rank, settings, chains = job
    args = SimpleNamespace(**settings)
    base.set_worker_gpu(settings, rank)
    base.setup_deterministic(args.deterministic, args.strict_deterministic)
    stats = _empty_stats()
    if len(chains) != args.per_gpu_batch:
        raise ValueError("each worker must receive exactly per_gpu_batch assigned DecodeChains")

    started = time.perf_counter()
    model, _, mapping, alphabet_ids = base.load_codec_model(base.model_args(args))
    stats["model_load_sec"] = time.perf_counter() - started
    stats["assigned_chain_count"] = len(chains)
    stats["cold_start_count"] = len(chains)
    records = []
    work_start = time.perf_counter()
    persistent = RingState(model, args.device, mapping, args.kv_window)
    stats["ring_state_create_count"] = 1
    try:
        for depth in range(max(len(chain) for chain in chains)):
            base.synchronize_device(args.device)
            wave_start = time.perf_counter()
            previous_state = persistent
            rows, totals, next_state = _process_wave(
                model, args, mapping, alphabet_ids, chains, depth, direction, persistent
            )
            if next_state is not previous_state or not totals["state_retained"]:
                raise RuntimeError("assigned rolling strategy replaced its persistent state")
            persistent = next_state
            stats["state_lifecycle_check_count"] += 1
            stats["processed_wave_count"] += 1
            base.synchronize_device(args.device)
            elapsed = time.perf_counter() - wave_start
            records.extend(rows)
            stats["all_payload_bases"] += totals["payload_bases"]
            stats["all_predicted_bases"] += totals["predicted_bases"]
            stats["all_float_nll"] += totals["float_nll"]
            stats["all_quantized_nll"] += totals["quantized_nll"]
            stats["max_cache_len"] = max(stats["max_cache_len"], totals["max_cache_len"])
            stats["max_final_cache_len"] = max(
                stats["max_final_cache_len"], totals["final_cache_len"]
            )
            if totals["scored"]:
                stats["scored_payload_bases"] += totals["payload_bases"]
                stats["scored_predicted_bases"] += totals["predicted_bases"]
                stats["scored_float_nll"] += totals["float_nll"]
                stats["scored_quantized_nll"] += totals["quantized_nll"]
                stats["scored_selected_stream_bytes"] += totals["selected_stream_bytes"]
                if totals["full_real_wave"]:
                    stats["scored_full_wave_count"] += 1
                    stats["scored_full_wave_bases"] += totals["payload_bases"]
                    stats["scored_full_wave_gpu_seconds"] += elapsed
                else:
                    stats["partial_wave_count"] += 1
            else:
                stats["warmup_wave_count"] += 1
            if args.progress_every_waves and (depth + 1) % args.progress_every_waves == 0:
                print(
                    f"[ROLLING_ASSIGNED_{direction.upper()}] worker={rank} "
                    f"depth={depth + 1} full_real={totals['full_real_wave']} "
                    f"scored={totals['scored']}",
                    flush=True,
                )
        stats["work_sec"] = time.perf_counter() - work_start
        if args.device == "cuda":
            import torch

            stats["peak_allocated_bytes"] = torch.cuda.max_memory_allocated()
            stats["peak_reserved_bytes"] = torch.cuda.max_memory_reserved()
    finally:
        persistent.release()
        base.cleanup_model(model, args.device)
    return records, stats


def parallel(direction, args, groups):
    jobs = [(direction, rank, vars(args), chains) for rank, chains in enumerate(groups)]
    if args.workers == 1:
        results = [run_worker(jobs[0])]
    else:
        with mp.get_context("spawn").Pool(len(jobs)) as pool:
            results = pool.map(run_worker, jobs)
    records = sorted(
        (record for rows, _ in results for record in rows),
        key=lambda value: value["index"],
    )
    return records, [stats for _, stats in results]


def metrics_from_stats(stats):
    def total(key):
        return sum(value[key] for value in stats)

    all_predicted = total("all_predicted_bases")
    scored_bases = total("scored_payload_bases")
    scored_predicted = total("scored_predicted_bases")
    hot_seconds = total("scored_full_wave_gpu_seconds")
    hot_bases = total("scored_full_wave_bases")
    return {
        "scored_region": "each assigned DecodeChain after its one warmup prefix",
        "scored_payload_bases": scored_bases,
        "scored_float_nll_bpb": total("scored_float_nll") / scored_predicted if scored_predicted else None,
        "scored_quantized_nll_bpb": total("scored_quantized_nll") / scored_predicted if scored_predicted else None,
        "scored_selected_payload_bpb": total("scored_selected_stream_bytes") * 8 / scored_bases if scored_bases else None,
        "scored_hot_bases_per_gpu_second": hot_bases / hot_seconds if hot_seconds else None,
        "scored_full_wave_bases": hot_bases,
        "scored_full_wave_gpu_seconds": hot_seconds,
        "all_workers_have_scored_full_wave": all(
            value["scored_full_wave_count"] > 0 for value in stats
        ),
        "all_predicted_bases": all_predicted,
        "all_float_nll_bpb": total("all_float_nll") / all_predicted if all_predicted else None,
        "all_quantized_nll_bpb": total("all_quantized_nll") / all_predicted if all_predicted else None,
        "raw_fallback_blocks": 0,
        "state_lifecycle_verified": all(
            value["processed_wave_count"] == value["state_lifecycle_check_count"]
            and value["ring_state_create_count"] == 1
            and value["cold_start_count"] == value["assigned_chain_count"]
            for value in stats
        ),
        "one_cold_start_per_assigned_chain": all(
            value["cold_start_count"] == value["assigned_chain_count"]
            for value in stats
        ),
        "worker_stats": stats,
    }


def save_archive(path: Path, metadata, raw):
    metadata = dict(metadata)
    stored = []
    infos = []
    for name, data in raw.items():
        method = "raw" if name == "block_streams" else metadata["codec"]["side_compression"]
        info, payload = common.make_blob(name, data, method)
        infos.append(asdict(info))
        stored.append(payload)
    metadata["blobs"] = infos
    header = json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode()
    with path.open("xb") as handle:
        handle.write(MAGIC + struct.pack("<Q", len(header)) + header)
        for payload in stored:
            handle.write(payload)


def load_archive(path: Path):
    with path.open("rb") as handle:
        if handle.read(len(MAGIC)) != MAGIC:
            raise ValueError("not a Rolling Assigned V1 archive")
        raw_length = handle.read(8)
        if len(raw_length) != 8:
            raise ValueError("truncated archive header length")
        length = struct.unpack("<Q", raw_length)[0]
        if length > path.stat().st_size:
            raise ValueError("invalid archive header length")
        metadata = json.loads(handle.read(length))
        stored = {}
        for info in metadata["blobs"]:
            data = handle.read(info["stored_bytes"])
            if len(data) != info["stored_bytes"] or sha(data) != info["stored_sha256"]:
                raise ValueError(f"stored blob mismatch: {info['name']}")
            stored[info["name"]] = data
        if handle.read(1):
            raise ValueError("unexpected archive suffix")
    if metadata.get("format") != "genos-zero-context-rolling-assigned" or metadata.get("version") != 1:
        raise ValueError("unsupported Rolling Assigned archive version")
    if metadata.get("payload_stream_rule") != "model_range_only_no_raw_fallback":
        raise ValueError("unsupported payload stream rule")
    return metadata, common.load_raw_blobs(metadata, stored)


def archive_metrics(path: Path, metadata, stream_bytes: int):
    n = metadata["sample"]["acgt_bases"]
    size = path.stat().st_size
    return {
        "archive": str(path),
        "archive_bytes": size,
        "archive_bpb": size * 8 / n,
        "selected_payload_stream_bytes": stream_bytes,
        "selected_payload_stream_bpb": stream_bytes * 8 / n,
        "archive_to_fasta_ratio": size / metadata["sample"]["original_bytes"],
        "payload_stream_rule": metadata["payload_stream_rule"],
        "model_weights_included": False,
    }


def _chain_length_stats(total_bases: int, workers: int, per_gpu_batch: int):
    lengths = [end - start for start, end in assigned_chain_bounds(total_bases, workers, per_gpu_batch)]
    return min(lengths), max(lengths)


def encode(args):
    import torch
    import transformers

    started = time.perf_counter()
    sample = base.read_fasta_sample(Path(args.fasta), args.max_sequence_chars)
    acgt = sample["acgt"]
    if (
        not acgt
        or sample["records"] != 1
        or sample["n_positions"]
        or sample["other_positions"]
        or sample["lowercase_positions"]
    ):
        raise ValueError("requires one complete uppercase ACGT-only FASTA record")
    if args.require_exact_sequence_chars and len(acgt) != args.max_sequence_chars:
        raise ValueError("input sequence length differs from max-sequence-chars")
    if Path(args.fasta).read_bytes() != sample["original"]:
        raise ValueError("implicit FASTA truncation is forbidden")

    min_chain_bases, max_chain_bases = _chain_length_stats(
        len(acgt), args.workers, args.per_gpu_batch
    )
    if min_chain_bases <= args.warmup_bases:
        raise ValueError(
            "assigned DecodeChains must contain at least one scored base after warmup: "
            f"min_chain={min_chain_bases} warmup={args.warmup_bases}"
        )
    chains = make_chains(
        acgt, args.block_size, args.workers, args.per_gpu_batch, args.warmup_bases
    )
    groups = distribute(chains, args.workers, args.per_gpu_batch)
    prepared = time.perf_counter()
    records, stats = parallel("encode", args, groups)
    encoded = time.perf_counter()
    if [record["index"] for record in records] != list(range(len(records))):
        raise ValueError("encoded assigned-block coverage mismatch")
    if sum(record["payload_len"] for record in records) != len(acgt):
        raise ValueError("encoded assigned-chain base coverage mismatch")

    metrics = metrics_from_stats(stats)
    if args.require_full_wave and not metrics["all_workers_have_scored_full_wave"]:
        raise ValueError("not every worker completed a full real scored wave")
    streams = b"".join(record["stream"] for record in records)
    index = b"".join(
        INDEX.pack(record["payload_len"], len(record["stream"])) for record in records
    )
    first_symbols = pack_first_symbols(chains)
    metadata = {
        "format": "genos-zero-context-rolling-assigned",
        "version": 1,
        "state_rule": "preassigned_decode_chains_one_cold_start_each",
        "payload_stream_rule": "model_range_only_no_raw_fallback",
        "rolling_cache_rule": "fixed_ring_no_shift_single_token_attention",
        "scheduler_rule": "workers_times_batch_contiguous_floor_partition",
        "chunk_rule": "block_size_is_archive_timing_only_state_never_resets_at_chunk",
        "codec": {key: getattr(args, key) for key in CODEC_KEYS},
        "model_path": str(Path(args.model).resolve()),
        "attention_implementation": os.environ.get("ATTN_IMPLEMENTATION", "sdpa"),
        "runtime_revision": RUNTIME_REVISION,
        "torch_version": torch.__version__,
        "transformers_version": transformers.__version__,
        "chain_count": len(chains),
        "min_chain_bases": min_chain_bases,
        "max_chain_bases": max_chain_bases,
        "block_count": len(records),
        "cdf_sha256": cdf_digest(records),
        "sample": {
            "acgt_bases": len(acgt),
            "original_bytes": len(sample["original"]),
            "acgt_sha256": sha(acgt),
            "original_sha256": sha(sample["original"]),
        },
    }
    raw = {
        "block_streams": streams,
        "block_index": index,
        "chain_first_symbols": first_symbols,
        **sample["side_streams"],
    }
    archive = Path(args.out_dir) / "zero_context_rolling_assigned.gzra1"
    save_archive(archive, metadata, raw)
    result = archive_metrics(archive, metadata, len(streams))
    result.update(metrics)
    result.update(
        runtime_revision=RUNTIME_REVISION,
        cdf_sha256=metadata["cdf_sha256"],
        acgt_sha256=metadata["sample"]["acgt_sha256"],
        chain_count=len(chains),
        min_chain_bases=min_chain_bases,
        max_chain_bases=max_chain_bases,
        cold_start_count=len(chains),
        block_count=len(records),
        input_prepare_sec=prepared - started,
        worker_pool_sec=encoded - prepared,
        archive_finalize_sec=time.perf_counter() - encoded,
        end_to_end_sec=time.perf_counter() - started,
    )
    return result


def _decode_chains(metadata, raw):
    codec = metadata["codec"]
    layouts = list(iter_block_layout(
        metadata["sample"]["acgt_bases"],
        codec["block_size"],
        codec["workers"],
        codec["per_gpu_batch"],
        codec["warmup_bases"],
    ))
    expected_chain_count = codec["workers"] * codec["per_gpu_batch"]
    if metadata["chain_count"] != expected_chain_count:
        raise ValueError("archive chain count differs from assigned scheduler")
    if len(layouts) != metadata["block_count"]:
        raise ValueError("archive block count differs from assigned schedule")
    if len(raw["block_index"]) != len(layouts) * INDEX.size:
        raise ValueError("invalid assigned block index size")

    first_symbols = unpack_first_symbols(raw["chain_first_symbols"], expected_chain_count)
    chains = [[] for _ in range(expected_chain_count)]
    stream_offset = 0
    for layout, index_offset in zip(layouts, range(0, len(raw["block_index"]), INDEX.size)):
        payload_len, stream_len = INDEX.unpack_from(raw["block_index"], index_offset)
        if payload_len != layout["payload_len"]:
            raise ValueError("payload length differs from assigned schedule")
        if stream_offset + stream_len > len(raw["block_streams"]):
            raise ValueError("truncated assigned block stream")
        block = dict(layout)
        block.pop("acgt_start")
        block.update(
            stream=raw["block_streams"][stream_offset : stream_offset + stream_len],
            chain_first_symbol=first_symbols[layout["chain_index"]],
        )
        chains[layout["chain_index"]].append(block)
        stream_offset += stream_len
    if stream_offset != len(raw["block_streams"]):
        raise ValueError("unexpected assigned block stream suffix")
    if any(not chain for chain in chains):
        raise ValueError("empty assigned DecodeChain in archive")
    return chains


def decode(args, archive: Path):
    import torch
    import transformers

    started = time.perf_counter()
    metadata, raw = load_archive(archive)
    if str(Path(args.model).resolve()) != metadata["model_path"]:
        raise ValueError("decoder model path differs from encoder")
    for key, actual in (
        ("torch_version", torch.__version__),
        ("transformers_version", transformers.__version__),
        ("attention_implementation", os.environ.get("ATTN_IMPLEMENTATION", "sdpa")),
    ):
        if metadata[key] != actual:
            raise ValueError(f"{key} differs between encoder and decoder")
    opts = SimpleNamespace(**(vars(args) | metadata["codec"]))
    chains = _decode_chains(metadata, raw)
    groups = distribute(chains, opts.workers, opts.per_gpu_batch)
    prepared = time.perf_counter()
    records, stats = parallel("decode", opts, groups)
    decoded = time.perf_counter()
    if cdf_digest(records) != metadata["cdf_sha256"]:
        raise ValueError("CDF transcript differs between assigned encode and decode")
    acgt = b"".join(record["payload"] for record in records)
    restored = base.reconstruct_full_fasta(acgt, base.raw_side_sample(raw, len(acgt)))
    if sha(acgt) != metadata["sample"]["acgt_sha256"] or sha(restored) != metadata["sample"]["original_sha256"]:
        raise ValueError("lossless assigned-chain FASTA SHA-256 roundtrip failed")
    out = Path(args.out_dir) / "decoded.fa"
    with out.open("xb") as handle:
        handle.write(restored)
    result = metrics_from_stats(stats)
    result.update(
        archive=str(archive),
        out_fasta=str(out),
        full_fasta_roundtrip_ok=True,
        cdf_transcript_identical=True,
        cdf_sha256=metadata["cdf_sha256"],
        runtime_revision=metadata["runtime_revision"],
        payload_stream_rule=metadata["payload_stream_rule"],
        acgt_sha256=sha(acgt),
        original_sha256=sha(restored),
        cold_start_count=metadata["chain_count"],
        archive_prepare_sec=prepared - started,
        worker_pool_sec=decoded - prepared,
        restore_write_verify_sec=time.perf_counter() - decoded,
        end_to_end_sec=time.perf_counter() - started,
    )
    print(
        "[ROLLING_ASSIGNED_DECODE_RESULT] full_fasta_roundtrip=True "
        "cdf_transcript_identical=True one_cold_start_per_chain=True",
        flush=True,
    )
    return result


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--fasta")
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--strategy", choices=("rolling",), default="rolling")
    for name, default in (
        ("block-size", 256),
        ("anchor-len", 1),  # shared runner compatibility only; unused by this codec
        ("kv-window", int(os.environ.get("KV_WINDOW", "256"))),
        ("warmup-bases", int(os.environ.get("WARMUP_BASES", "1024"))),
        ("per-gpu-batch", 768),
        ("workers", 8),
        ("cdf-bits", 12),
        ("max-sequence-chars", 100663296),
        ("progress-every-waves", 0),
    ):
        parser.add_argument("--" + name, type=int, default=default)
    parser.add_argument("--gpu-ids", default="0,1,2,3,4,5,6,7")
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    parser.add_argument("--dtype", choices=("auto", "fp32", "bf16", "fp16"), default="bf16")
    parser.add_argument("--temperature", type=float, default=1.0)
    parser.add_argument("--cdf-tie-eps", type=float, default=0.0)
    parser.add_argument("--side-compression", default="brotli_11")
    parser.add_argument("--base-token-ids")
    parser.add_argument("--trust-remote-code", action="store_true")
    parser.add_argument("--strict-deterministic", action="store_true")
    for name, default in (
        ("decode", True),
        ("deterministic", False),
        ("require-full-wave", True),
        ("require-exact-sequence-chars", True),
    ):
        parser.add_argument("--" + name, action=argparse.BooleanOptionalAction, default=default)
    args = parser.parse_args()
    for key in (
        "block_size", "anchor_len", "kv_window", "per_gpu_batch",
        "workers", "max_sequence_chars",
    ):
        if getattr(args, key) <= 0:
            parser.error(f"{key} must be positive")
    if args.warmup_bases < 0:
        parser.error("warmup-bases must be non-negative")
    if args.workers > len(base.parse_csv(args.gpu_ids)):
        parser.error("workers exceeds GPU IDs")
    if not args.archive and not args.fasta:
        parser.error("provide --fasta or --archive")
    if not 2 <= args.cdf_bits <= 24 or args.temperature <= 0 or args.progress_every_waves < 0:
        parser.error("invalid CDF, temperature, or progress setting")
    return args


def main():
    args = parse_args()
    out = Path(args.out_dir).resolve()
    allowed = Path(__file__).resolve().parents[1] / "outputs"
    if allowed not in out.parents:
        raise ValueError(f"output must be below {allowed}")
    out.mkdir(parents=True, exist_ok=True)
    summary = out / "zero_context_rolling_assigned_summary.json"
    if summary.exists() or any(out.glob("*.gzra1")) or any(out.glob("decoded.fa")):
        raise ValueError("refusing to overwrite an existing assigned-chain experiment")
    result = {
        "settings": {
            key: str(value) if isinstance(value, Path) else value
            for key, value in vars(args).items()
        },
        "status": "running",
    }
    started = time.perf_counter()
    try:
        if args.archive:
            result["decode"] = decode(args, args.archive)
        else:
            result["encode"] = encode(args)
            summary.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
            result["decode"] = decode(args, Path(result["encode"]["archive"])) if args.decode else None
        result["status"] = "complete" if result.get("decode") else "encode_only_unverified"
    except Exception as exc:
        result.update(status="failed", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        result["elapsed_total_sec"] = time.perf_counter() - started
        summary.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(f"[ROLLING_ASSIGNED_SUMMARY] {summary}", flush=True)


if __name__ == "__main__":
    main()
