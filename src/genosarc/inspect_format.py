"""Inspect and validate GenosArc archives and coordinate indexes."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from .archive_codec import read_archive
from .schema import validate_archive_metadata, validate_chunk_index, validate_global_index


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(16 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def inspect_archive(path: Path) -> dict[str, object]:
    metadata, stored = read_archive(path)
    if metadata.get("format") == "genosarc-gfarcb":
        validate_archive_metadata(metadata)
        schema_status = f"valid-v{metadata['version']}"
    else:
        schema_status = "legacy-compatible"
    return {
        "path": str(path),
        "bytes": path.stat().st_size,
        "sha256": sha256_file(path),
        "schema_status": schema_status,
        "format": metadata.get("format"),
        "version": metadata.get("version"),
        "codec": metadata.get("codec"),
        "sample": metadata.get("sample"),
        "block_count": metadata.get("block_count"),
        "blobs": [
            {"name": item["name"], "stored_bytes": len(stored[item["name"]])}
            for item in metadata.get("blobs", [])
        ],
    }


def validate_index(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    schema_id = payload.get("schema_id")
    if schema_id == "org.genosarc.chunk-coordinate-index":
        validate_chunk_index(payload)
    elif schema_id == "org.genosarc.global-coordinate-index":
        validate_global_index(payload)
    else:
        raise ValueError(f"unsupported or missing schema_id: {schema_id!r}")
    return {
        "path": str(path),
        "sha256": sha256_file(path),
        "schema_id": schema_id,
        "schema_version": payload["schema_version"],
        "status": "valid",
    }


def main_archive() -> int:
    parser = argparse.ArgumentParser(description="Inspect a GenosArc archive.")
    parser.add_argument("archive")
    args = parser.parse_args()
    print(json.dumps(inspect_archive(Path(args.archive)), indent=2, sort_keys=True))
    return 0


def main_index() -> int:
    parser = argparse.ArgumentParser(description="Validate a GenosArc coordinate index.")
    parser.add_argument("index")
    args = parser.parse_args()
    print(json.dumps(validate_index(Path(args.index)), indent=2, sort_keys=True))
    return 0

