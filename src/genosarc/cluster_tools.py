"""Installed-CLI helpers used by the generic Muxi multi-rank launcher."""

from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.metadata as importlib_metadata
import json
import os
import platform
import socket
import sys
import time
from importlib.resources import files
from pathlib import Path
from typing import BinaryIO

from . import __release__, __version__
from .codec_commands import MODEL_ASSET_SET_SHA256, MODEL_REVISION, PER_GPU_BATCH
from .schema import validate_global_index


BUFFER_SIZE = 16 * 1024 * 1024


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(BUFFER_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temporary, path)


def scan_fasta(path: Path) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    current: dict[str, object] | None = None
    previous_bases: int | None = None
    with path.open("rb") as handle:
        while True:
            offset = handle.tell()
            raw = handle.readline()
            if not raw:
                break
            if raw.startswith(b">"):
                if current is not None:
                    records.append(current)
                name = raw[1:].strip().split(maxsplit=1)[0].decode("utf-8")
                if not name:
                    raise ValueError(f"empty FASTA record name at byte {offset}")
                current = {
                    "name": name,
                    "length": 0,
                    "offset": handle.tell(),
                    "line_bases": None,
                    "line_width": None,
                }
                previous_bases = None
                continue
            if current is None:
                if raw.strip():
                    raise ValueError("sequence data occurs before the first FASTA header")
                continue
            sequence = raw.rstrip(b"\r\n")
            if not sequence:
                raise ValueError(
                    "blank FASTA sequence lines are not supported by the cluster slicer"
                )
            if previous_bases is not None and previous_bases != int(current["line_bases"]):
                raise ValueError(
                    f"record {current['name']} has a short non-terminal sequence line"
                )
            if current["line_bases"] is None:
                current["line_bases"] = len(sequence)
                current["line_width"] = len(raw)
            elif len(raw) - len(sequence) != int(current["line_width"]) - int(
                current["line_bases"]
            ):
                raise ValueError(f"record {current['name']} uses inconsistent newline widths")
            current["length"] = int(current["length"]) + len(sequence)
            previous_bases = len(sequence)
    if current is not None:
        records.append(current)
    if not records:
        raise ValueError("FASTA contains no records")
    empty = [str(row["name"]) for row in records if int(row["length"]) == 0]
    if empty:
        raise ValueError(f"empty FASTA records are unsupported by the v1 cluster plan: {empty}")
    names = [str(row["name"]) for row in records]
    if len(names) != len(set(names)):
        raise ValueError("FASTA record names are not unique")
    return records


def write_fai(path: Path, records: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        for row in records:
            handle.write(
                f"{row['name']}\t{row['length']}\t{row['offset']}\t"
                f"{row['line_bases']}\t{row['line_width']}\n"
            )


def read_fai(path: Path) -> dict[str, dict[str, int | str]]:
    rows = {}
    with path.open(encoding="utf-8") as handle:
        for raw in handle:
            fields = raw.rstrip("\n").split("\t")
            if len(fields) < 5:
                raise ValueError(f"malformed FAI line: {raw!r}")
            name = fields[0]
            rows[name] = {
                "name": name,
                "length": int(fields[1]),
                "offset": int(fields[2]),
                "line_bases": int(fields[3]),
                "line_width": int(fields[4]),
            }
    return rows


def prepare_main() -> int:
    parser = argparse.ArgumentParser(
        description="Prepare a generic FASTA chunk plan for Muxi ranks."
    )
    parser.add_argument("--fasta", required=True)
    parser.add_argument("--out-root", required=True)
    parser.add_argument("--chunk-size", type=int, default=27_000_000)
    parser.add_argument("--ranks", type=int, default=60)
    parser.add_argument("--per-gpu-batch", type=int, default=PER_GPU_BATCH)
    parser.add_argument("--expected-source-sha256")
    args = parser.parse_args()
    if args.chunk_size <= 0 or args.ranks <= 0:
        raise SystemExit("--chunk-size and --ranks must be positive")
    source = Path(args.fasta).resolve()
    if not source.is_file():
        raise SystemExit(f"source FASTA does not exist: {source}")
    source_sha = sha256_file(source)
    if args.expected_source_sha256 and source_sha != args.expected_source_sha256:
        raise SystemExit(
            f"source SHA256 mismatch: {source_sha} != {args.expected_source_sha256}"
        )
    out_root = Path(args.out_root).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    records = scan_fasta(source)
    fai = out_root / "source.fasta.fai"
    write_fai(fai, records)

    rows = []
    for record in records:
        start0 = 0
        while start0 < int(record["length"]):
            end0 = min(int(record["length"]), start0 + args.chunk_size)
            chunk_id = len(rows)
            rows.append(
                {
                    "chunk_id": chunk_id,
                    "contig": record["name"],
                    "contig_length": record["length"],
                    "start0": start0,
                    "end0": end0,
                    "length": end0 - start0,
                    "region": f"{record['name']}:{start0 + 1}-{end0}",
                    "source_fasta": str(source),
                    "source_fai": str(fai),
                    "chunk_fasta": f"chunks/chunk{chunk_id:05d}.fa",
                    "case_dir": f"cases/chunk{chunk_id:05d}",
                }
            )
            start0 = end0
    if not rows:
        raise RuntimeError("chunk plan is empty")

    loads = [0] * args.ranks
    assigned: list[list[dict[str, object]]] = [[] for _ in range(args.ranks)]
    for row in sorted(rows, key=lambda item: (-int(item["length"]), int(item["chunk_id"]))):
        rank = min(range(args.ranks), key=lambda value: (loads[value], len(assigned[value]), value))
        assigned[rank].append(row)
        loads[rank] += int(row["length"])
    assignment = []
    for rank, rank_rows in enumerate(assigned):
        for slot, row in enumerate(sorted(rank_rows, key=lambda item: int(item["chunk_id"]))):
            assignment.append(
                {
                    "worker_rank": rank,
                    "slot": slot,
                    "chunk_id": row["chunk_id"],
                    "length": row["length"],
                    "region": row["region"],
                    "worker_estimated_bases": loads[rank],
                }
            )

    with (out_root / "chunk_manifest.tsv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=list(rows[0]), delimiter="\t", lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)
    with (out_root / "worker_assignment.tsv").open(
        "w", encoding="utf-8", newline=""
    ) as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=list(assignment[0]),
            delimiter="\t",
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(assignment)
    manifest = {
        "format": "genosarc-cluster-plan-v1",
        "genosarc_version": __version__,
        "genosarc_release": __release__,
        "source_fasta": str(source),
        "source_bytes": source.stat().st_size,
        "source_sha256": source_sha,
        "fai": str(fai),
        "chunk_size": args.chunk_size,
        "per_gpu_batch": args.per_gpu_batch,
        "ranks": args.ranks,
        "chunks": len(rows),
        "contigs": [row["name"] for row in records],
        "total_sequence_bases": sum(int(row["length"]) for row in records),
        "model_revision": MODEL_REVISION,
        "model_asset_set_sha256": MODEL_ASSET_SET_SHA256,
        "schema_lock": json.loads(
            files("genosarc.schemas").joinpath("SCHEMA_LOCK.json").read_text(encoding="utf-8")
        ),
        "rows": rows,
        "worker_estimated_bases": loads,
    }
    atomic_json(out_root / "chunk_manifest.json", manifest)
    (out_root / "source_fasta.sha256").write_text(
        f"{source_sha}  {source}\n", encoding="utf-8"
    )
    print(json.dumps({key: value for key, value in manifest.items() if key != "rows"}, indent=2))
    return 0


def _copy_region(
    source: BinaryIO, row: dict[str, int | str], start0: int, end0: int
) -> bytes:
    result = bytearray()
    position = start0
    line_bases = int(row["line_bases"])
    line_width = int(row["line_width"])
    while position < end0:
        line_index, column = divmod(position, line_bases)
        take = min(end0 - position, line_bases - column)
        source.seek(int(row["offset"]) + line_index * line_width + column)
        data = source.read(take)
        if len(data) != take or b"\n" in data or b"\r" in data:
            raise ValueError("FAI seek returned an incomplete or newline-containing sequence span")
        result.extend(data)
        position += take
    return bytes(result)


def slice_main() -> int:
    parser = argparse.ArgumentParser(
        description="Extract one indexed FASTA interval for a cluster job."
    )
    parser.add_argument("--fasta", required=True)
    parser.add_argument("--fai", required=True)
    parser.add_argument("--contig", required=True)
    parser.add_argument("--start0", required=True, type=int)
    parser.add_argument("--end0", required=True, type=int)
    parser.add_argument("--output", required=True)
    parser.add_argument("--line-width", type=int, default=80)
    args = parser.parse_args()
    rows = read_fai(Path(args.fai))
    if args.contig not in rows:
        raise SystemExit(f"contig is absent from FAI: {args.contig}")
    row = rows[args.contig]
    if args.start0 < 0 or args.end0 <= args.start0 or args.end0 > int(row["length"]):
        raise SystemExit("requested source interval is outside contig bounds")
    with Path(args.fasta).open("rb") as source:
        sequence = _copy_region(source, row, args.start0, args.end0)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("wb") as handle:
        handle.write(f">{args.contig}:{args.start0 + 1}-{args.end0}\n".encode("utf-8"))
        for offset in range(0, len(sequence), args.line_width):
            handle.write(sequence[offset : offset + args.line_width] + b"\n")
    summary = {
        "contig": args.contig,
        "start0": args.start0,
        "end0": args.end0,
        "bases": len(sequence),
        "sequence_sha256": hashlib.sha256(sequence).hexdigest(),
        "fasta_sha256": sha256_file(output),
        "output": str(output),
    }
    atomic_json(output.with_suffix(output.suffix + ".json"), summary)
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


def fingerprint_model_main() -> int:
    parser = argparse.ArgumentParser(
        description="Hash and verify the frozen Genos model asset set."
    )
    parser.add_argument("--model", required=True)
    parser.add_argument("--expected", default=MODEL_ASSET_SET_SHA256)
    parser.add_argument("--output", required=True)
    parser.add_argument(
        "--redact-path",
        action="store_true",
        help="Write a portable report without the local model directory path.",
    )
    args = parser.parse_args()
    root = Path(args.model).resolve()
    if not root.is_dir():
        raise SystemExit(f"model directory does not exist: {root}")
    records = []
    aggregate = hashlib.sha256()
    for path in sorted(root.rglob("*"), key=lambda item: item.as_posix()):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        record = {
            "path": path.relative_to(root).as_posix(),
            "size": path.stat().st_size,
            "sha256": sha256_file(path),
        }
        aggregate.update(json.dumps(record, sort_keys=True, separators=(",", ":")).encode())
        records.append(record)
    observed = aggregate.hexdigest()
    result = {
        "model_repository": "BGI-HangzhouAI/Genos-1.2B",
        "model_revision": MODEL_REVISION,
        "path": None if args.redact_path else str(root),
        "file_count": len(records),
        "total_bytes": sum(int(row["size"]) for row in records),
        "aggregate_sha256": observed,
        "expected_aggregate_sha256": args.expected,
        "match": observed == args.expected,
        "files": records,
    }
    atomic_json(Path(args.output), result)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["match"] else 1


def runtime_check_main() -> int:
    parser = argparse.ArgumentParser(
        description="Check one Muxi rank's installed CLI and local GPUs."
    )
    parser.add_argument("--expected-gpus", type=int, default=8)
    parser.add_argument("--require-name", default="MetaX,C550")
    parser.add_argument("--requirements")
    parser.add_argument("--output")
    args = parser.parse_args()
    started = time.monotonic()

    def checkpoint(stage: str, **details: object) -> None:
        suffix = " ".join(f"{key}={value}" for key, value in details.items())
        print(
            f"[RUNTIME CHECK] elapsed={time.monotonic() - started:.3f}s "
            f"host={socket.gethostname()} stage={stage} {suffix}".rstrip(),
            flush=True,
        )

    checkpoint("import_torch_begin")
    import torch

    checkpoint("import_torch_ok", version=torch.__version__)
    if not torch.cuda.is_available():
        raise SystemExit("CUDA-compatible runtime is unavailable")
    count = torch.cuda.device_count()
    checkpoint("device_count", value=count)
    if count != args.expected_gpus:
        raise SystemExit(f"expected {args.expected_gpus} visible GPUs, observed {count}")
    accepted = [item for item in args.require_name.split(",") if item]
    gpu_names = []
    for gpu in range(count):
        checkpoint("gpu_begin", gpu=gpu)
        name = torch.cuda.get_device_name(gpu)
        gpu_names.append(name)
        if accepted and not any(token in name for token in accepted):
            raise SystemExit(f"GPU {gpu} has unexpected name: {name}")
        torch.cuda.set_device(gpu)
        tensor = torch.ones(1, device=f"cuda:{gpu}") + 1
        observed = tensor.cpu().item()
        torch.cuda.synchronize()
        checkpoint("gpu_ok", gpu=gpu, name=repr(name), value=observed)
    package_versions = {}
    for distribution in (
        "Brotli",
        "filelock",
        "huggingface-hub",
        "jsonschema",
        "numpy",
        "pip",
        "safetensors",
        "setuptools",
        "tokenizers",
        "transformers",
        "wheel",
    ):
        try:
            package_versions[distribution] = importlib_metadata.version(distribution)
        except importlib_metadata.PackageNotFoundError:
            package_versions[distribution] = None
    locked_versions = {}
    lock_mismatches = {}
    if args.requirements:
        requirements_path = Path(args.requirements).resolve()
        if not requirements_path.is_file():
            raise SystemExit(f"requirements file is absent: {requirements_path}")
        for raw in requirements_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            name, expected = line.split("==", 1)
            try:
                observed = importlib_metadata.version(name)
            except importlib_metadata.PackageNotFoundError:
                observed = None
            locked_versions[name] = {"expected": expected, "observed": observed}
            if observed != expected:
                lock_mismatches[name] = {"expected": expected, "observed": observed}
    report = {
        "format": "genosarc-runtime-report-v1",
        "host": socket.gethostname(),
        "platform": platform.platform(),
        "python": sys.version,
        "genosarc_version": __version__,
        "genosarc_release": __release__,
        "torch": {
            "version": torch.__version__,
            "cuda_compatibility": getattr(torch.version, "cuda", None),
        },
        "gpus": {"count": count, "names": gpu_names},
        "packages": package_versions,
        "requirements": {
            "path": str(Path(args.requirements).resolve()) if args.requirements else None,
            "versions": locked_versions,
            "mismatches": lock_mismatches,
        },
        "determinism_environment": {
            name: os.environ.get(name)
            for name in (
                "ATTN_IMPLEMENTATION",
                "CUBLAS_WORKSPACE_CONFIG",
                "CUDA_DEVICE_MAX_CONNECTIONS",
                "NVIDIA_TF32_OVERRIDE",
                "TORCH_ALLOW_TF32_CUBLAS_OVERRIDE",
            )
        },
    }
    if args.output:
        atomic_json(Path(args.output), report)
        checkpoint("report_written", output=args.output)
    if lock_mismatches:
        raise SystemExit(f"runtime requirements mismatch: {lock_mismatches}")
    checkpoint("complete", gpus=count)
    return 0


def summarize_main() -> int:
    parser = argparse.ArgumentParser(description="Summarize and validate a completed cluster run.")
    parser.add_argument("--out-root", required=True)
    parser.add_argument("--expected-ranks", type=int, default=60)
    args = parser.parse_args()
    root = Path(args.out_root).resolve()
    manifest = json.loads((root / "chunk_manifest.json").read_text(encoding="utf-8"))
    rows = manifest["rows"]
    statuses = sorted((root / "worker_status").glob("rank*.status"))
    failed_workers = []
    for path in statuses:
        values = dict(
            line.split("=", 1) for line in path.read_text().splitlines() if "=" in line
        )
        if values.get("status") != "0":
            failed_workers.append(path.name)
    case_failures = []
    total_archive_bytes = 0
    total_bases = 0
    encode_seconds = 0.0
    decode_seconds = 0.0
    for row in rows:
        case_dir = root / row["case_dir"]
        status_path = case_dir / "case_status.txt"
        if not status_path.exists():
            case_failures.append({"chunk_id": row["chunk_id"], "reason": "missing_status"})
            continue
        case = dict(
            line.split("=", 1)
            for line in status_path.read_text(encoding="utf-8").splitlines()
            if "=" in line
        )
        if case.get("status") != "0" or case.get("roundtrip_ok") != "true":
            case_failures.append({"chunk_id": row["chunk_id"], "reason": case.get("reason")})
            continue
        archive = case_dir / "sample.gfarcb"
        encode = json.loads(
            archive.with_suffix(archive.suffix + ".multigpu_encode_summary.json").read_text()
        )
        decode = json.loads(
            archive.with_suffix(archive.suffix + ".multigpu_decode_summary.json").read_text()
        )
        total_archive_bytes += archive.stat().st_size
        total_bases += int(encode["sample"]["total_sequence_chars"])
        encode_seconds += float(encode["encode_stats"]["elapsed_sec"])
        decode_seconds += float(decode["decode_stats"]["elapsed_sec"])
    started_path = root / "job_started_epoch.txt"
    started = int(started_path.read_text()) if started_path.exists() else None
    ended = int(time.time())
    global_index_path = root / "whole_genome_coordinate_index.json"
    global_index_ok = False
    global_index_error = None
    try:
        global_index = json.loads(global_index_path.read_text(encoding="utf-8"))
        validate_global_index(global_index)
        global_index_ok = (
            global_index.get("coverage_complete") is True
            and int(global_index["chunks"]) == len(rows)
            and int(global_index["covered_reference_bases"])
            == int(manifest["total_sequence_bases"])
        )
        if not global_index_ok:
            global_index_error = "global index coverage or chunk count mismatch"
    except Exception as exc:
        global_index_error = f"{type(exc).__name__}: {exc}"
    source_final_status = root / "source_fasta_final_status.txt"
    source_final_ok = (
        source_final_status.read_text(encoding="utf-8").strip() == "status=PASS"
        if source_final_status.exists()
        else False
    )
    model_start = root / "model_provenance.json"
    model_final = root / "model_provenance_final.json"
    model_final_ok = False
    if model_start.exists() and model_final.exists():
        try:
            start_provenance = json.loads(model_start.read_text(encoding="utf-8"))
            final_provenance = json.loads(model_final.read_text(encoding="utf-8"))
            model_final_ok = (
                start_provenance.get("match") is True
                and final_provenance.get("match") is True
                and start_provenance.get("aggregate_sha256")
                == final_provenance.get("aggregate_sha256")
                == MODEL_ASSET_SET_SHA256
            )
        except (OSError, json.JSONDecodeError):
            model_final_ok = False
    complete = (
        len(statuses) == args.expected_ranks
        and not failed_workers
        and not case_failures
        and len(rows) > 0
        and total_bases == int(manifest["total_sequence_bases"])
        and global_index_ok
        and source_final_ok
        and model_final_ok
        and not (root / "abort_requested.txt").exists()
    )
    result = {
        "status": "complete" if complete else "failed_or_incomplete",
        "complete": complete,
        "genosarc_version": __version__,
        "genosarc_release": __release__,
        "chunks": len(rows),
        "successful_chunks": len(rows) - len(case_failures),
        "expected_ranks": args.expected_ranks,
        "worker_status_files": len(statuses),
        "failed_workers": failed_workers,
        "case_failures": case_failures,
        "global_index_ok": global_index_ok,
        "global_index_error": global_index_error,
        "source_final_sha256_ok": source_final_ok,
        "model_final_fingerprint_ok": model_final_ok,
        "total_sequence_bases": total_bases,
        "total_archive_bytes": total_archive_bytes,
        "archive_bits_per_sequence_base": (
            total_archive_bytes * 8 / total_bases if total_bases else None
        ),
        "sum_chunk_encode_seconds": encode_seconds,
        "sum_chunk_decode_seconds": decode_seconds,
        "job_started_epoch": started,
        "job_ended_epoch": ended,
        "job_wall_seconds": ended - started if started else None,
        "allocated_gpu_hours": (
            (ended - started) * args.expected_ranks * 8 / 3600 if started else None
        ),
        "source_sha256": manifest["source_sha256"],
        "model_revision": manifest["model_revision"],
        "model_asset_set_sha256": manifest["model_asset_set_sha256"],
        "schema_lock": manifest["schema_lock"],
    }
    atomic_json(root / "completion_status.json", result)
    (root / "completion_status.txt").write_text(
        "\n".join(
            f"{key}={value}"
            for key, value in result.items()
            if not isinstance(value, (list, dict))
        )
        + "\n",
        encoding="utf-8",
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if complete else 1
