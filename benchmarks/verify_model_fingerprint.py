#!/usr/bin/env python3
"""Verify and record the content fingerprint of a frozen model directory."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


BUFFER_SIZE = 16 * 1024 * 1024


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(BUFFER_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--expected-aggregate", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    root = Path(args.model).resolve()
    if not root.is_dir():
        raise NotADirectoryError(root)
    files = []
    aggregate = hashlib.sha256()
    for path in sorted(root.rglob("*"), key=lambda item: item.as_posix()):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        record = {
            "path": path.relative_to(root).as_posix(),
            "size": path.stat().st_size,
            "sha256": sha256_file(path),
        }
        aggregate.update(
            json.dumps(record, sort_keys=True, separators=(",", ":")).encode("utf-8")
        )
        files.append(record)
    observed = aggregate.hexdigest()
    result = {
        "path": str(root),
        "file_count": len(files),
        "total_bytes": sum(item["size"] for item in files),
        "content_hashed": True,
        "aggregate_sha256": observed,
        "expected_aggregate_sha256": args.expected_aggregate,
        "match": observed == args.expected_aggregate,
        "files": files,
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(f".{output.name}.tmp")
    temporary.write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
    temporary.replace(output)
    print(json.dumps(result, indent=2, sort_keys=True))
    if not result["match"]:
        raise SystemExit(
            f"model fingerprint mismatch: {observed} != {args.expected_aggregate}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
