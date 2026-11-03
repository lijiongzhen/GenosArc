"""Public compression and decompression commands for the frozen v1 profile."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .archive_codec import load_raw_blobs, read_archive, write_archive
from .contiguous import contiguous_wave_shards
from .multigpu_codec import parse_csv, run_decode_multigpu, run_encode_multigpu
from .schema import validate_archive_metadata


MODEL_REPOSITORY = "BGI-HangzhouAI/Genos-1.2B"
MODEL_REVISION = "7774c6bff2af54869436ffa02ef51e944ebbb8a8"
MODEL_ASSET_SET_SHA256 = (
    "364cc0b34960b88a3e629d3f6ccbb03d08d4d63d34c52cdc7ee7425dbb7be2c0"
)
PROFILE = "speed-v1"
BLOCK_SIZE = 4096
ANCHOR_LEN = 64
CDF_BITS = 12
PER_GPU_BATCH = 320
SIDE_COMPRESSION = "brotli_11"


def _positive(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("value must be positive")
    return parsed


def add_runtime_arguments(
    parser: argparse.ArgumentParser, *, encode: bool, model_required: bool = True
) -> None:
    parser.add_argument(
        "--model", required=model_required, help="Local Genos-1.2B model directory"
    )
    parser.add_argument("--gpu-ids", default="0,1,2,3,4,5,6,7")
    parser.add_argument("--workers", type=_positive, default=8 if encode else None)
    parser.add_argument("--dtype", choices=("auto", "bf16", "fp16", "fp32"), default="bf16")
    parser.add_argument("--device", choices=("cuda", "cpu"), default="cuda")
    parser.add_argument("--trust-remote-code", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--base-token-ids")
    parser.add_argument("--deterministic", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument(
        "--strict-deterministic", action=argparse.BooleanOptionalAction, default=True
    )
    parser.add_argument("--progress-every-waves", type=_positive, default=1)
    if encode:
        parser.add_argument("--profile", choices=(PROFILE,), default=PROFILE)
        parser.add_argument("--per-gpu-batch", type=_positive, default=PER_GPU_BATCH)
        parser.add_argument("--max-sequence-chars", type=_positive)
        parser.add_argument("--model-repository", default=MODEL_REPOSITORY)
        parser.add_argument("--model-revision", default=MODEL_REVISION)
        parser.add_argument("--model-sha256", default=MODEL_ASSET_SET_SHA256)
        parser.add_argument(
            "--model-provenance",
            help="JSON report produced by genosarc fingerprint-model",
        )


def _validate_runtime_args(args: argparse.Namespace) -> None:
    gpu_ids = parse_csv(args.gpu_ids)
    if not gpu_ids:
        raise SystemExit("--gpu-ids must contain at least one device")
    try:
        numeric_gpu_ids = [int(value) for value in gpu_ids]
    except ValueError as exc:
        raise SystemExit("--gpu-ids must be a comma-separated list of integers") from exc
    if any(value < 0 for value in numeric_gpu_ids) or len(set(numeric_gpu_ids)) != len(
        numeric_gpu_ids
    ):
        raise SystemExit("--gpu-ids must contain distinct non-negative integers")
    if args.workers is not None and args.workers > len(gpu_ids):
        raise SystemExit(
            f"--workers={args.workers} exceeds the {len(gpu_ids)} entries in --gpu-ids"
        )
    if args.device == "cpu" and args.workers not in (None, 1):
        raise SystemExit("CPU execution requires --workers 1")
    runtime_mismatches = {}
    required_runtime = {
        "device": "cuda",
        "dtype": "bf16",
        "trust_remote_code": True,
        "deterministic": True,
        "strict_deterministic": True,
    }
    for name, expected in required_runtime.items():
        if getattr(args, name) != expected:
            runtime_mismatches[name] = {
                "expected": expected,
                "observed": getattr(args, name),
            }
    if hasattr(args, "per_gpu_batch") and args.per_gpu_batch != PER_GPU_BATCH:
        runtime_mismatches["per_gpu_batch"] = {
            "expected": PER_GPU_BATCH,
            "observed": args.per_gpu_batch,
        }
    if runtime_mismatches:
        raise SystemExit(f"speed-v1 runtime is frozen: {runtime_mismatches}")
    if hasattr(args, "model_revision"):
        frozen = {
            "model_repository": MODEL_REPOSITORY,
            "model_revision": MODEL_REVISION,
            "model_sha256": MODEL_ASSET_SET_SHA256,
        }
        mismatches = {
            name: {"expected": expected, "observed": getattr(args, name)}
            for name, expected in frozen.items()
            if getattr(args, name) != expected
        }
        if mismatches:
            raise SystemExit(f"speed-v1 model provenance is frozen: {mismatches}")


def _writer(args: argparse.Namespace):
    def write_current(path: Path, metadata: dict[str, Any], blobs: dict[str, bytes]) -> None:
        codec = metadata.setdefault("codec", {})
        actual_workers = int(codec["workers"])
        codec.update(
            {
                "scheduling": "contiguous-wave-v1",
                "wave_assignment": "coordinate-contiguous-slices-per-superwave",
                "tail_assignment": "balanced-contiguous-slices",
                "wave_batch_size": int(args.per_gpu_batch),
                "serial_prologue_blocks": min(int(metadata.get("block_count", 0)), 1),
                "deterministic": bool(args.deterministic),
                "strict_deterministic": bool(args.strict_deterministic),
                "workers": actual_workers,
            }
        )
        validate_archive_metadata(metadata)
        write_archive(path, metadata, blobs)

    return write_current


def validate_model_provenance(args: argparse.Namespace) -> None:
    if not args.model_provenance:
        return
    path = Path(args.model_provenance).resolve()
    report = json.loads(path.read_text(encoding="utf-8"))
    checks = {
        "match": report.get("match") is True,
        "path": Path(str(report.get("path", ""))).resolve() == Path(args.model).resolve(),
        "revision": report.get("model_revision") == args.model_revision,
        "asset_set": report.get("aggregate_sha256") == args.model_sha256,
    }
    if not all(checks.values()):
        raise SystemExit(f"model provenance does not match this compression: {checks}")


def _encode_namespace(args: argparse.Namespace) -> argparse.Namespace:
    return SimpleNamespace(
        model=args.model,
        model_repository=args.model_repository,
        model_revision=args.model_revision,
        model_sha256=args.model_sha256,
        fasta=str(Path(args.input)),
        archive=str(Path(args.output)),
        out_dir=str(Path(args.output).parent),
        max_sequence_chars=args.max_sequence_chars,
        block_size=BLOCK_SIZE,
        anchor_len=ANCHOR_LEN,
        per_gpu_batch=args.per_gpu_batch,
        workers=args.workers,
        gpu_ids=args.gpu_ids,
        cdf_bits=CDF_BITS,
        temperature=1.0,
        side_compression=SIDE_COMPRESSION,
        device=args.device,
        dtype=args.dtype,
        trust_remote_code=args.trust_remote_code,
        base_token_ids=args.base_token_ids,
        deterministic=args.deterministic,
        strict_deterministic=args.strict_deterministic,
        cdf_tie_eps=0.0,
        progress_every_waves=args.progress_every_waves,
    )


def _decode_namespace(
    args: argparse.Namespace,
    metadata: dict[str, Any],
    *,
    out_dir: Path,
    out_fasta: Path,
) -> argparse.Namespace:
    codec = metadata["codec"]
    model = metadata["model"]
    if model.get("revision") != MODEL_REVISION or model.get(
        "asset_set_sha256"
    ) != MODEL_ASSET_SET_SHA256:
        raise ValueError("archive does not use the frozen Genos-1.2B revision/assets")
    workers = int(codec["workers"])
    if args.workers is not None and args.workers != workers:
        raise SystemExit(
            f"archive requires --workers {workers}; the recorded wave schedule cannot be changed"
        )
    gpu_ids = parse_csv(args.gpu_ids)
    if workers > len(gpu_ids):
        raise SystemExit(
            f"archive requires {workers} workers but --gpu-ids supplies {len(gpu_ids)} devices"
        )
    return SimpleNamespace(
        model=args.model,
        out_dir=str(out_dir),
        out_fasta=str(out_fasta),
        workers=workers,
        gpu_ids=",".join(gpu_ids[:workers]),
        per_gpu_batch=int(codec["wave_batch_size"]),
        cdf_bits=int(codec["cdf_bits"]),
        temperature=float(codec["temperature"]),
        cdf_tie_eps=float(codec.get("cdf_tie_eps", 0.0)),
        device=args.device,
        dtype=args.dtype,
        trust_remote_code=args.trust_remote_code,
        base_token_ids=args.base_token_ids,
        deterministic=bool(codec.get("deterministic", True)),
        strict_deterministic=bool(codec.get("strict_deterministic", True)),
        progress_every_waves=args.progress_every_waves,
    )


def validate_v1_archive(path: Path, *, verify_raw_blobs: bool = True) -> dict[str, Any]:
    metadata, stored = read_archive(path)
    validate_archive_metadata(metadata)
    codec = metadata["codec"]
    if codec.get("scheduling") != "contiguous-wave-v1":
        raise ValueError("archive is not scheduled as contiguous-wave-v1")
    if int(codec.get("per_gpu_batch", -1)) != int(codec.get("wave_batch_size", -2)):
        raise ValueError("archive per_gpu_batch and wave_batch_size disagree")
    if int(codec["wave_batch_size"]) != PER_GPU_BATCH:
        raise ValueError(f"archive does not use the frozen wave batch {PER_GPU_BATCH}")
    if codec.get("deterministic") is not True or codec.get("strict_deterministic") is not True:
        raise ValueError("archive does not record deterministic and strict-deterministic execution")
    if verify_raw_blobs:
        load_raw_blobs(metadata, stored)
    return metadata


def compress_main() -> int:
    parser = argparse.ArgumentParser(
        description="Compress one FASTA file into a byte-preserving GenosArc v2 archive."
    )
    parser.add_argument("--input", "--fasta", dest="input", required=True)
    parser.add_argument("--output", "--archive", dest="output", required=True)
    add_runtime_arguments(parser, encode=True)
    args = parser.parse_args()
    _validate_runtime_args(args)
    validate_model_provenance(args)
    input_path = Path(args.input)
    output_path = Path(args.output)
    if not input_path.is_file():
        raise SystemExit(f"input FASTA does not exist: {input_path}")
    if output_path.suffix != ".gfarcb":
        raise SystemExit("GenosArc archives must use the .gfarcb suffix")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    namespace = _encode_namespace(args)
    result = run_encode_multigpu(
        namespace,
        shard_function=lambda items, workers: contiguous_wave_shards(
            items, workers, args.per_gpu_batch
        ),
        archive_writer=_writer(args),
    )
    persisted = validate_v1_archive(output_path)
    summary = {
        "status": "ok",
        "operation": "compress",
        "archive": str(output_path),
        "archive_bytes": output_path.stat().st_size,
        "archive_bits_per_total_base": result["archive_bits_per_total_base"],
        "input_sha256": persisted["sample"]["original_sha256"],
        "input_scope": persisted["sample"]["input_scope"],
        "input_bytes": persisted["sample"]["original_bytes"],
        "profile": PROFILE,
        "model_revision": persisted["model"]["revision"],
    }
    print(json.dumps(summary, indent=2, sort_keys=True), flush=True)
    return 0


def _load_decode_archive(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise SystemExit(f"archive does not exist: {path}")
    return validate_v1_archive(path)


def decompress_archive(
    args: argparse.Namespace,
    archive: Path,
    output: Path,
) -> dict[str, Any]:
    metadata = _load_decode_archive(archive)
    namespace = _decode_namespace(args, metadata, out_dir=output.parent, out_fasta=output)
    batch = int(metadata["codec"]["wave_batch_size"])
    return run_decode_multigpu(
        namespace,
        archive,
        shard_function=lambda items, workers: contiguous_wave_shards(items, workers, batch),
    )


def decompress_main() -> int:
    parser = argparse.ArgumentParser(
        description="Restore a complete FASTA file from a GenosArc v1 or v2 archive."
    )
    parser.add_argument("--input", "--archive", dest="input", required=True)
    parser.add_argument("--output", "--fasta", dest="output", required=True)
    add_runtime_arguments(parser, encode=False)
    args = parser.parse_args()
    _validate_runtime_args(args)
    archive = Path(args.input)
    output = Path(args.output)
    result = decompress_archive(args, archive, output)
    print(
        json.dumps(
            {"status": "ok", "operation": "decompress", **result},
            indent=2,
            sort_keys=True,
        )
    )
    return 0 if result["full_fasta_roundtrip_ok"] else 1


def roundtrip_main() -> int:
    parser = argparse.ArgumentParser(
        description="Compress and fully restore one FASTA file using the v1 profile."
    )
    parser.add_argument("--input", "--fasta", dest="input", required=True)
    parser.add_argument("--out-dir", required=True)
    add_runtime_arguments(parser, encode=True)
    args = parser.parse_args()
    _validate_runtime_args(args)
    validate_model_provenance(args)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    args.output = str(out_dir / "sample.gfarcb")
    namespace = _encode_namespace(args)
    started = time.time()
    encoded = run_encode_multigpu(
        namespace,
        shard_function=lambda items, workers: contiguous_wave_shards(
            items, workers, args.per_gpu_batch
        ),
        archive_writer=_writer(args),
    )
    decode_args = argparse.Namespace(**vars(args))
    decoded = decompress_archive(decode_args, Path(args.output), out_dir / "decoded.fa")
    summary = {
        "settings": {
            "profile": PROFILE,
            "model": args.model,
            "fasta": args.input,
            "workers": args.workers,
            "gpu_ids": parse_csv(args.gpu_ids),
            "per_gpu_batch": args.per_gpu_batch,
            "scheduling": "contiguous-wave-v1",
        },
        "encode": encoded,
        "decode": decoded,
        "elapsed_total_sec": time.time() - started,
    }
    summary_path = out_dir / "roundtrip_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    print(f"[GENOSARC_ROUNDTRIP] wrote {summary_path}", flush=True)
    return 0 if decoded["full_fasta_roundtrip_ok"] else 1
