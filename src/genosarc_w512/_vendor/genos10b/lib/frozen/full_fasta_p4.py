#!/usr/bin/env python3
"""P4 full-FASTA wrapper around the unchanged Rolling Assigned V1 hot path."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import multiprocessing as mp
import os
import struct
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

from fasta_adapter import (
    OLD_SOURCE, SIDE_NAMES, file_sha, inventory, layout, make_plan, read_sample,
    side_sample, validate_plan, write_json,
)

RELEASE = Path(os.environ.get(
    "ROLLING_RELEASE_ROOT",
    "/mnt/genos100-new/peixunban/foolpepper/04.Genos_compression/release/rolling_assigned_v1",
))
MAGIC = b"GENOSARC_FULL_FASTA_ROLLING_ASSIGNED_P4_V1\n"
ARCHIVE_NAME = "full_fasta.gfra1"
CODEC_KEYS = (
    "workers", "per_gpu_batch", "block_size", "kv_window", "warmup_bases", "cdf_bits",
    "temperature", "cdf_tie_eps", "side_compression", "device", "dtype",
    "base_token_ids", "deterministic", "strict_deterministic", "trust_remote_code",
    "gpu_ids", "progress_every_waves", "target_chain_bases",
)


def core_module():
    sys.path.insert(0, str(RELEASE / "src"))
    import zero_context_rolling_assigned_experiment as core
    return core


def position_limit(model: Path) -> int:
    config = json.loads((model / "config.json").read_text())
    limit = config.get("max_position_embeddings")
    if not isinstance(limit, int) or limit <= 0:
        raise ValueError("model must declare a positive max_position_embeddings")
    if config.get("sliding_window") is not None:
        raise ValueError("model-native sliding_window is not supported by this adapter")
    rope = config.get("rope_scaling")
    if rope and rope.get("rope_type", rope.get("type", "default")) != "default":
        raise ValueError("scaled/dynamic RoPE is not supported")
    return limit


def implementation_fingerprint():
    paths = list((RELEASE / "src").glob("*.py"))
    paths += list((Path(__file__).parent).glob("*.py"))
    paths.append(Path(__file__).with_name("run_muxi8_p4.sh"))
    paths += [OLD_SOURCE / "genosarc" / name for name in (
        "fasta_codec.py", "fasta_input.py", "probability_codec.py", "range_codec.py",
    )]
    return {str(path.resolve()): file_sha(path) for path in sorted(paths)}


def model_fingerprint(model: Path):
    files = sorted(path for path in model.iterdir() if path.is_file() and path.suffix in (
        ".json", ".safetensors", ".bin", ".model", ".py", ".txt",
    ))
    if not any(path.suffix in (".safetensors", ".bin") for path in files):
        raise ValueError("model checkpoint has no local weights")
    print("[MODEL] hashing checkpoint and tokenizer files", flush=True)
    return {path.name: dict(bytes=path.stat().st_size, sha256=file_sha(path)) for path in files}


def runtime(args):
    import torch
    import transformers

    result = dict(
        torch=torch.__version__, transformers=transformers.__version__, device=args.device,
        attention=os.environ.get("ATTN_IMPLEMENTATION", "sdpa"),
        cuda_visible_devices=os.environ.get("CUDA_VISIBLE_DEVICES"),
    )
    if result["attention"] != "sdpa":
        raise ValueError("P4 requires ATTN_IMPLEMENTATION=sdpa (or unset)")
    if args.device == "cuda":
        if transformers.__version__ != "4.52.4":
            raise RuntimeError("use the original Muxi Python environment with Transformers 4.52.4")
        if not torch.cuda.is_available() or torch.cuda.device_count() < args.workers:
            raise RuntimeError(f"P4 requires {args.workers} visible Muxi GPUs")
        result["gpus"] = [torch.cuda.get_device_name(i) for i in range(args.workers)]
    core = core_module()
    core.common.make_blob("preflight", b"A" * 4096, args.side_compression)
    return result


def preflight(args):
    sample = read_sample(args.fasta, args.max_input_bytes)
    limit = position_limit(args.model)
    target = args.target_chain_bases or None
    plan = make_plan(sample["runs"], args.workers, args.per_gpu_batch, limit, target)
    report = inventory(sample, plan, args.workers, args.per_gpu_batch, target)
    report.update(status="cpu_preflight_passed", position_limit=limit,
                  fasta=str(args.fasta.resolve()), model=str(args.model.resolve()),
                  input_contract=sample["input_contract"], scope="P4 engineering acceptance")
    if args.check_runtime:
        report["runtime"] = runtime(args)
    if args.report:
        write_json(args.report, report)
    print(json.dumps(report, indent=2), flush=True)
    return report


def block_layout(plan, block_size, warmup):
    index = 0
    for chain in plan:
        points = [0]
        for boundary in ([warmup] if 0 < warmup < chain["length"] else []) + [chain["length"]]:
            while points[-1] + block_size < boundary:
                points.append(points[-1] + block_size)
            if points[-1] != boundary:
                points.append(boundary)
        for depth, (left, right) in enumerate(zip(points, points[1:])):
            yield dict(index=index, chain_index=chain["index"], depth=depth,
                       chain_offset=left, payload_len=right-left, scored=left >= warmup,
                       acgt_start=chain["acgt_start"]+left)
            index += 1


def encode_chains(acgt, plan, args):
    chains = [[] for _ in plan]
    for block in block_layout(plan, args.block_size, args.warmup_bases):
        start = block.pop("acgt_start")
        block["payload"] = acgt[start:start + block["payload_len"]]
        chains[block["chain_index"]].append(block)
    return chains


def worker(job):
    direction, rank, settings, chains = job
    core = core_module()
    args = SimpleNamespace(**settings)
    core.base.set_worker_gpu(settings, rank)
    core.base.setup_deterministic(args.deterministic, args.strict_deterministic)
    stats = core._empty_stats()
    stats["rank"] = rank
    stats["logical_groups"] = math.ceil(len(chains) / args.per_gpu_batch)
    if not chains:
        return [], stats
    started = time.perf_counter()
    model_options = core.base.model_args(args)
    model_options.attn_implementation = "sdpa"
    model, _, mapping, alphabet_ids = core.base.load_codec_model(model_options)
    stats["model_load_sec"] = time.perf_counter() - started
    stats["assigned_chain_count"] = stats["cold_start_count"] = len(chains)
    output = []
    work_start = time.perf_counter()
    try:
        for group_index, offset in enumerate(range(0, len(chains), args.per_gpu_batch)):
            batch = chains[offset:offset + args.per_gpu_batch]
            batch += [[] for _ in range(args.per_gpu_batch - len(batch))]
            state = core.RingState(model, args.device, mapping, args.kv_window)
            stats["ring_state_create_count"] += 1
            try:
                for depth in range(max(map(len, batch))):
                    core.base.synchronize_device(args.device)
                    before = time.perf_counter()
                    rows, totals, retained = core._process_wave(
                        model, args, mapping, alphabet_ids, batch, depth, direction, state,
                    )
                    core.base.synchronize_device(args.device)
                    elapsed = time.perf_counter() - before
                    if retained is not state or not totals["state_retained"]:
                        raise RuntimeError("Rolling state changed inside one group")
                    output.extend(rows)
                    stats["processed_wave_count"] += 1
                    stats["state_lifecycle_check_count"] += 1
                    for source, target in (("payload_bases", "all_payload_bases"),
                                           ("predicted_bases", "all_predicted_bases"),
                                           ("float_nll", "all_float_nll"),
                                           ("quantized_nll", "all_quantized_nll")):
                        stats[target] += totals[source]
                    stats["max_cache_len"] = max(stats["max_cache_len"], totals["max_cache_len"])
                    stats["max_final_cache_len"] = max(stats["max_final_cache_len"], totals["final_cache_len"])
                    if totals["scored"]:
                        for source, target in (("payload_bases", "scored_payload_bases"),
                                               ("predicted_bases", "scored_predicted_bases"),
                                               ("float_nll", "scored_float_nll"),
                                               ("quantized_nll", "scored_quantized_nll"),
                                               ("selected_stream_bytes", "scored_selected_stream_bytes")):
                            stats[target] += totals[source]
                        if totals["full_real_wave"]:
                            stats["scored_full_wave_count"] += 1
                            stats["scored_full_wave_bases"] += totals["payload_bases"]
                            stats["scored_full_wave_gpu_seconds"] += elapsed
                        else:
                            stats["partial_wave_count"] += 1
                    else:
                        stats["warmup_wave_count"] += 1
                    if args.progress_every_waves and (depth + 1) % args.progress_every_waves == 0:
                        print(f"[P4_{direction.upper()}] gpu={rank} group={group_index} depth={depth+1}", flush=True)
            finally:
                state.release()
        stats["work_sec"] = time.perf_counter() - work_start
        if args.device == "cuda":
            import torch
            stats["peak_allocated_bytes"] = torch.cuda.max_memory_allocated()
            stats["peak_reserved_bytes"] = torch.cuda.max_memory_reserved()
    finally:
        core.base.cleanup_model(model, args.device)
    return output, stats


def parallel(direction, args, chains):
    shards = [[] for _ in range(args.workers)]
    for i, chain in enumerate(chains):
        shards[i % args.workers].append(chain)
    settings = {key: getattr(args, key) for key in CODEC_KEYS}
    settings["model"] = str(args.model)
    jobs = [(direction, rank, settings, shard) for rank, shard in enumerate(shards)]
    if args.workers == 1:
        results = [worker(jobs[0])]
    else:
        with mp.get_context("spawn").Pool(args.workers) as pool:
            results = pool.map(worker, jobs)
    records = sorted((row for rows, _ in results for row in rows), key=lambda row: row["index"])
    stats = [value for _, value in results]
    metrics = core_module().metrics_from_stats(stats)
    metrics["state_lifecycle_verified"] = all(
        row["ring_state_create_count"] == row["logical_groups"]
        and row["processed_wave_count"] == row["state_lifecycle_check_count"] for row in stats
    )
    if not metrics["state_lifecycle_verified"]:
        raise ValueError("group state lifecycle check failed")
    return records, metrics


def save_archive(path, metadata, raw):
    core = core_module()
    metadata = dict(metadata)
    stored = []
    infos = []
    for name, value in raw.items():
        info, payload = core.common.make_blob(name, value, "raw" if name == "block_streams" else metadata["codec"]["side_compression"])
        infos.append(asdict(info))
        stored.append(payload)
    metadata["blobs"] = infos
    header = json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode()
    if path.exists():
        raise FileExistsError(path)
    temporary = path.with_suffix(".partial")
    try:
        with temporary.open("xb") as handle:
            handle.write(MAGIC + struct.pack("<Q", len(header)) + header)
            for value in stored:
                handle.write(value)
        temporary.rename(path)
    finally:
        temporary.unlink(missing_ok=True)


def load_archive(path):
    with path.open("rb") as handle:
        if handle.read(len(MAGIC)) != MAGIC:
            raise ValueError("not a P4 full-FASTA archive")
        size = handle.read(8)
        if len(size) != 8:
            raise ValueError("truncated header length")
        size = struct.unpack("<Q", size)[0]
        if not 0 < size <= min(path.stat().st_size, 32 * 1024 * 1024):
            raise ValueError("invalid header size")
        metadata = json.loads(handle.read(size))
        if metadata.get("format") != "genosarc-full-fasta-rolling-p4" or metadata.get("version") != 1:
            raise ValueError("unsupported full-FASTA archive version")
        if metadata.get("payload_stream_rule") != "model_range_only_no_raw_fallback":
            raise ValueError("unsupported sequence coding rule")
        stored = {}
        for info in metadata["blobs"]:
            if info["name"] in stored or not 0 <= info["stored_bytes"] <= path.stat().st_size:
                raise ValueError("invalid blob descriptor")
            value = handle.read(info["stored_bytes"])
            if len(value) != info["stored_bytes"] or hashlib.sha256(value).hexdigest() != info["stored_sha256"]:
                raise ValueError(f"truncated or corrupt blob: {info['name']}")
            stored[info["name"]] = value
        if handle.read(1):
            raise ValueError("unexpected archive suffix")
    return metadata, core_module().common.load_raw_blobs(metadata, stored)


def encode(args):
    started = time.perf_counter()
    rt = runtime(args)
    fingerprint = model_fingerprint(args.model)
    sample = read_sample(args.fasta, args.max_input_bytes)
    limit = position_limit(args.model)
    target = args.target_chain_bases or None
    plan = make_plan(sample["runs"], args.workers, args.per_gpu_batch, limit, target)
    facts = inventory(sample, plan, args.workers, args.per_gpu_batch, target)
    preflight_file = args.out_dir / "preflight.json"
    if preflight_file.exists():
        checked = json.loads(preflight_file.read_text())
        if checked["original_sha256"] != facts["original_sha256"]:
            raise ValueError("FASTA changed after preflight")
    write_json(args.out_dir / "input_inventory.json", facts)
    chains = encode_chains(sample["acgt"], plan, args)
    print(f"[ENCODE] records={facts['records']} bases={facts['total_sequence_chars']} chains={len(plan)} length={facts['min_chain_bases']}..{facts['max_chain_bases']}", flush=True)
    records, metrics = parallel("encode", args, chains)
    core = core_module()
    if [row["index"] for row in records] != list(range(len(records))) or sum(row["payload_len"] for row in records) != len(sample["acgt"]):
        raise ValueError("encoded sequence coverage mismatch")
    if metrics["all_predicted_bases"] != len(sample["acgt"]) - len(plan):
        raise ValueError("model-only predicted base coverage mismatch")
    streams = b"".join(row["stream"] for row in records)
    raw = dict(
        block_streams=streams,
        block_index=b"".join(core.INDEX.pack(row["payload_len"], len(row["stream"])) for row in records),
        chain_first_symbols=core.common.pack_acgt(bytes(sample["acgt"][chain["acgt_start"]] for chain in plan)),
        chain_plan=json.dumps(dict(chains=plan, runs=sample["runs"]), separators=(",", ":")).encode(),
        **sample["side_streams"],
    )
    metadata = dict(
        format="genosarc-full-fasta-rolling-p4", version=1,
        scheduler="continuous_runs_length_weighted_floor_partition_v1",
        lane_rule="chain_index_mod_workers_then_fixed_batch_groups_dummy_A_v1",
        payload_stream_rule="model_range_only_no_raw_fallback",
        codec={key: getattr(args, key) for key in CODEC_KEYS},
        model_fingerprint=fingerprint, implementation_fingerprint=implementation_fingerprint(),
        runtime=rt, sample=facts, position_limit=limit,
        block_count=len(records), cdf_sha256=core.cdf_digest(records),
        environment=dict(os.environ),
    )
    # Only the Muxi baseline and codec-relevant environment belong in the archive.
    metadata["environment"] = {key: value for key, value in metadata["environment"].items()
                               if key.startswith(("MACA_", "MCCL_", "NVTE_", "TORCH_", "PYTORCH_"))
                               or key in ("CUDA_VISIBLE_DEVICES", "CUDA_DEVICE_MAX_CONNECTIONS", "NCCL_ASYNC_ERROR_HANDLING",
                                          "GLOO_SOCKET_IFNAME", "SET_DEVICE_NUMA_PREFERRED", "MAX_JOBS", "MALLOC_THRESHOLD")}
    archive = args.out_dir / ARCHIVE_NAME
    save_archive(archive, metadata, raw)
    elapsed = time.perf_counter() - started
    result = dict(
        status="encoded_awaiting_independent_decode", archive=str(archive),
        archive_bytes=archive.stat().st_size,
        archive_bpb=archive.stat().st_size * 8 / sample["total_sequence_chars"] if sample["total_sequence_chars"] else None,
        archive_to_fasta_ratio=archive.stat().st_size / sample["original_bytes"],
        range_stream_bytes=len(streams), encode_end_to_end_sec=elapsed,
        allocated_gpu_hours=elapsed * args.workers / 3600 if args.device == "cuda" else 0,
        model_weights_included=False, input=facts, metrics=metrics,
    )
    write_json(args.out_dir / "encode_summary.json", result)
    print(f"[ENCODED] {archive}", flush=True)


def decode(args):
    started = time.perf_counter()
    core = core_module()
    metadata, raw = load_archive(args.archive)
    if implementation_fingerprint() != metadata["implementation_fingerprint"]:
        raise ValueError("implementation changed since encoding")
    if model_fingerprint(args.model) != metadata["model_fingerprint"]:
        raise ValueError("model/tokenizer differs from encoder")
    opts = SimpleNamespace(**(vars(args) | metadata["codec"]))
    if runtime(opts) != metadata["runtime"]:
        raise ValueError("decoder runtime/GPU mapping differs from encoder")
    sample = metadata["sample"]
    if args.max_input_bytes and sample["original_bytes"] > args.max_input_bytes:
        raise ValueError("archive exceeds P4 input size limit")
    plan_blob = json.loads(raw["chain_plan"])
    plan = plan_blob["chains"]
    validate_plan(plan, plan_blob["runs"], sample["acgt_bases"], metadata["position_limit"])
    seeds = core.unpack_first_symbols(raw["chain_first_symbols"], len(plan))
    chains = [[] for _ in plan]
    stream_offset = 0
    layouts = list(block_layout(plan, opts.block_size, opts.warmup_bases))
    if len(layouts) != metadata["block_count"] or len(raw["block_index"]) != len(layouts) * core.INDEX.size:
        raise ValueError("block index does not match saved chain schedule")
    for i, block in enumerate(layouts):
        length, size = core.INDEX.unpack_from(raw["block_index"], i * core.INDEX.size)
        if length != block["payload_len"] or stream_offset + size > len(raw["block_streams"]):
            raise ValueError("invalid block stream span")
        block.pop("acgt_start")
        block.update(stream=raw["block_streams"][stream_offset:stream_offset + size],
                     chain_first_symbol=seeds[block["chain_index"]])
        chains[block["chain_index"]].append(block)
        stream_offset += size
    if stream_offset != len(raw["block_streams"]):
        raise ValueError("unexpected model stream suffix")
    records, metrics = parallel("decode", opts, chains)
    if core.cdf_digest(records) != metadata["cdf_sha256"]:
        raise ValueError("encoder/decoder CDF transcripts differ")
    acgt = b"".join(row["payload"] for row in records)
    restored = layout.reconstruct_full_fasta(acgt, side_sample(raw, sample["total_sequence_chars"]))
    if hashlib.sha256(acgt).hexdigest() != sample["acgt_sha256"] or hashlib.sha256(restored).hexdigest() != sample["original_sha256"]:
        raise ValueError("restored ACGT or complete FASTA SHA mismatch")
    if len(restored) != sample["original_bytes"]:
        raise ValueError("restored complete FASTA length mismatch")
    output = args.out_dir / "decoded.fa"
    if output.exists():
        raise FileExistsError(output)
    partial = output.with_suffix(".partial")
    with partial.open("xb") as handle:
        handle.write(restored)
    partial.rename(output)
    elapsed = time.perf_counter() - started
    result = dict(
        status="decoded_verified", decoded_fasta=str(output),
        original_sha256=sample["original_sha256"], full_fasta_roundtrip_ok=True,
        cdf_transcript_identical=True, decode_end_to_end_sec=elapsed,
        allocated_gpu_hours=elapsed * opts.workers / 3600 if opts.device == "cuda" else 0,
        metrics=metrics,
    )
    write_json(args.out_dir / "decode_summary.json", result)
    print(f"[DECODED] {output} full_fasta_roundtrip_ok=True", flush=True)


def verify(args):
    encoded = json.loads((args.out_dir / "encode_summary.json").read_text())
    decoded = json.loads((args.out_dir / "decode_summary.json").read_text())
    restored = args.out_dir / "decoded.fa"
    if file_sha(args.fasta) != encoded["input"]["original_sha256"]:
        raise ValueError("input FASTA changed since encoding")
    subprocess.run(["cmp", "--", str(args.fasta), str(restored)], check=True)
    if not decoded["full_fasta_roundtrip_ok"] or not decoded["cdf_transcript_identical"]:
        raise ValueError("decoder did not pass required checks")
    report = dict(
        status="complete", full_fasta_roundtrip_ok=True, bytewise_cmp_ok=True,
        cdf_transcript_identical=True, encode=encoded, decode=decoded,
        total_allocated_gpu_hours=encoded["allocated_gpu_hours"] + decoded["allocated_gpu_hours"],
        scope="P4 engineering acceptance; not a full-genome performance result",
    )
    write_json(args.out_dir / "p4_summary.json", report)
    fields = dict(status="complete", archive_bytes=encoded["archive_bytes"],
                  archive_bpb=encoded["archive_bpb"], archive_to_fasta_ratio=encoded["archive_to_fasta_ratio"],
                  encode_sec=encoded["encode_end_to_end_sec"], decode_sec=decoded["decode_end_to_end_sec"],
                  allocated_gpu_hours=report["total_allocated_gpu_hours"], roundtrip=True, cmp=True, cdf=True)
    with (args.out_dir / "p4_summary.tsv").open("x") as handle:
        handle.write("\t".join(fields) + "\n" + "\t".join(map(str, fields.values())) + "\n")
    print("[P4 PASS] bytewise_cmp_ok=True cdf_transcript_identical=True", flush=True)
    print(json.dumps(fields, indent=2), flush=True)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("preflight", "encode", "decode", "verify"))
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--fasta", type=Path)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--check-runtime", action="store_true")
    for name, default in (("workers", 8), ("per-gpu-batch", 3072), ("block-size", 512),
                          ("kv-window", 512), ("warmup-bases", 1024), ("cdf-bits", 12),
                          ("max-input-bytes", 268435456), ("progress-every-waves", 1),
                          ("target-chain-bases", 0)):
        parser.add_argument("--" + name, type=int, default=default)
    parser.add_argument("--gpu-ids", default="0,1,2,3,4,5,6,7")
    parser.add_argument("--device", choices=("cuda", "cpu"), default="cuda")
    parser.add_argument("--dtype", choices=("bf16", "fp32"), default="bf16")
    parser.add_argument("--temperature", type=float, default=1.0)
    parser.add_argument("--cdf-tie-eps", type=float, default=0.0)
    parser.add_argument("--side-compression", default="brotli_11")
    parser.add_argument("--base-token-ids")
    parser.add_argument("--deterministic", action="store_true")
    parser.add_argument("--strict-deterministic", action="store_true")
    parser.add_argument("--trust-remote-code", action="store_true")
    args = parser.parse_args()
    for name in ("workers", "per_gpu_batch", "block_size", "kv_window"):
        if getattr(args, name) <= 0:
            parser.error(f"{name} must be positive")
    if min(args.warmup_bases, args.max_input_bytes, args.progress_every_waves,
           args.target_chain_bases) < 0:
        parser.error("warmup/size limit/progress must be nonnegative")
    if not 2 <= args.cdf_bits <= 24 or args.temperature <= 0 or args.cdf_tie_eps < 0:
        parser.error("invalid probability coding parameters")
    if args.command in ("preflight", "encode", "verify") and not args.fasta:
        parser.error("this command requires --fasta")
    if args.command == "decode" and not args.archive:
        parser.error("decode requires --archive")
    if args.device == "cuda" and (args.workers != 8 or args.gpu_ids != "0,1,2,3,4,5,6,7"):
        parser.error("Muxi P4 uses exactly eight GPUs with the canonical mapping")
    args.out_dir = args.out_dir.resolve()
    args.model = args.model.resolve()
    return args


def main():
    args = parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    try:
        globals()[args.command](args)
    except Exception as exc:
        failure = args.out_dir / f"{args.command}_failure.json"
        if not failure.exists():
            write_json(failure, dict(status="failed", error=f"{type(exc).__name__}: {exc}"))
        raise


if __name__ == "__main__":
    main()
