"""Validate and summarize one release-wheel acceptance run."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import socket
import sys
import time
from pathlib import Path

from . import __release__, __version__
from .cluster_tools import atomic_json
from .codec_commands import MODEL_ASSET_SET_SHA256, MODEL_REVISION
from .schema import validate_chunk_index


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(16 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _key_values(path: Path) -> dict[str, str]:
    return dict(
        line.split("=", 1)
        for line in path.read_text(encoding="utf-8").splitlines()
        if "=" in line
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate the outputs of one 27 Mb Muxi release acceptance run."
    )
    parser.add_argument("--out-root", required=True)
    parser.add_argument("--release-manifest", required=True)
    parser.add_argument("--wheel", required=True)
    parser.add_argument("--chunk-id", type=int, default=0)
    parser.add_argument("--expected-bases", type=int, default=27_000_000)
    args = parser.parse_args()

    root = Path(args.out_root).resolve()
    release_path = Path(args.release_manifest).resolve()
    wheel = Path(args.wheel).resolve()
    plan = json.loads((root / "chunk_manifest.json").read_text(encoding="utf-8"))
    release = json.loads(release_path.read_text(encoding="utf-8"))
    rows = [row for row in plan["rows"] if int(row["chunk_id"]) == args.chunk_id]
    if len(rows) != 1:
        raise SystemExit(f"chunk {args.chunk_id} is not unique in the plan")
    row = rows[0]
    case_dir = root / row["case_dir"]
    archive = case_dir / "sample.gfarcb"
    restored = case_dir / "decoded.fa"
    source_chunk = root / row["chunk_fasta"]
    status_path = case_dir / "case_status.txt"
    encode_path = archive.with_suffix(archive.suffix + ".multigpu_encode_summary.json")
    decode_path = archive.with_suffix(archive.suffix + ".multigpu_decode_summary.json")
    verify_path = archive.with_suffix(archive.suffix + ".verify.json")
    index_path = case_dir / "contiguous_wave_index.json"
    model_path = root / "model_provenance.json"
    required = [
        wheel,
        release_path,
        source_chunk,
        archive,
        restored,
        status_path,
        encode_path,
        decode_path,
        verify_path,
        index_path,
        model_path,
        root / "logs" / "runtime_check.log",
    ]
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        raise SystemExit(f"acceptance outputs are missing: {missing}")

    case_status = _key_values(status_path)
    encode = json.loads(encode_path.read_text(encoding="utf-8"))
    decode = json.loads(decode_path.read_text(encoding="utf-8"))
    verification = json.loads(verify_path.read_text(encoding="utf-8"))
    index = json.loads(index_path.read_text(encoding="utf-8"))
    model = json.loads(model_path.read_text(encoding="utf-8"))
    validate_chunk_index(index)

    release_wheels = release.get("artifacts", {}).get("wheels", [])
    release_wheel = next(
        (item for item in release_wheels if item.get("filename") == wheel.name), None
    )
    wheel_sha = _sha256(wheel)
    source_sha = _sha256(source_chunk)
    restored_sha = _sha256(restored)
    checks = {
        "release_status_frozen": release.get("release", {}).get("status") == "frozen",
        "release_version_match": release.get("package", {}).get("release") == __release__,
        "wheel_listed_in_manifest": release_wheel is not None,
        "wheel_sha256_match": bool(release_wheel)
        and release_wheel.get("sha256") == wheel_sha,
        "model_fingerprint_match": model.get("match") is True
        and model.get("model_revision") == MODEL_REVISION
        and model.get("aggregate_sha256") == MODEL_ASSET_SET_SHA256,
        "planned_length_match": int(row["length"]) == args.expected_bases,
        "case_status_ok": case_status.get("status") == "0",
        "case_roundtrip_ok": case_status.get("roundtrip_ok") == "true",
        "decoded_summary_ok": decode.get("full_fasta_roundtrip_ok") is True,
        "byte_exact_roundtrip": source_sha == restored_sha,
        "structural_verify_ok": verification.get("status") == "ok"
        and verification.get("verification_level") == "structural",
        "index_span_match": int(index.get("chunk_start0", -1)) == int(row["start0"])
        and int(index.get("chunk_end0", -1)) == int(row["end0"]),
    }
    started_path = root / "acceptance_started_epoch.txt"
    started = int(started_path.read_text().strip()) if started_path.is_file() else None
    ended = int(time.time())
    total_bases = int(encode["sample"]["total_sequence_chars"])
    archive_bytes = archive.stat().st_size
    complete = all(checks.values())
    result = {
        "format": "genosarc-muxi-acceptance-v1",
        "status": "complete" if complete else "failed",
        "complete": complete,
        "checks": checks,
        "host": socket.gethostname(),
        "python": sys.version,
        "platform": platform.platform(),
        "genosarc_version": __version__,
        "genosarc_release": __release__,
        "release_git_commit": release.get("git", {}).get("commit"),
        "release_git_tag": release.get("git", {}).get("exact_tag"),
        "wheel": str(wheel),
        "wheel_sha256": wheel_sha,
        "model_revision": model.get("model_revision"),
        "model_asset_set_sha256": model.get("aggregate_sha256"),
        "source_fasta_sha256": plan["source_sha256"],
        "region": row["region"],
        "sequence_bases": total_bases,
        "input_chunk_sha256": source_sha,
        "restored_chunk_sha256": restored_sha,
        "archive_bytes": archive_bytes,
        "archive_bits_per_sequence_base": archive_bytes * 8 / total_bases,
        "encode_elapsed_sec": encode["encode_stats"]["elapsed_sec"],
        "encode_acgt_bases_per_sec": encode["encode_stats"]["acgt_bases_per_sec"],
        "decode_elapsed_sec": decode["decode_stats"]["elapsed_sec"],
        "decode_acgt_bases_per_sec": decode["decode_stats"]["acgt_bases_per_sec"],
        "acceptance_started_epoch": started,
        "acceptance_ended_epoch": ended,
        "acceptance_wall_seconds": ended - started if started else None,
        "allocated_gpu_hours": (ended - started) * 8 / 3600 if started else None,
    }
    atomic_json(root / "acceptance_status.json", result)
    (root / "acceptance_status.txt").write_text(
        "\n".join(
            f"{key}={value}"
            for key, value in result.items()
            if not isinstance(value, (dict, list))
        )
        + "\n",
        encoding="utf-8",
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
