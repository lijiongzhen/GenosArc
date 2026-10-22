"""Repackage a validated Speed archive into the frozen GenosArc v1 header."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from .archive_codec import read_archive, write_archive
from .schema import validate_archive_metadata


MODEL_REPOSITORY = "BGI-HangzhouAI/Genos-1.2B"
MODEL_REVISION = "7774c6bff2af54869436ffa02ef51e944ebbb8a8"
MODEL_ASSET_SHA256 = "364cc0b34960b88a3e629d3f6ccbb03d08d4d63d34c52cdc7ee7425dbb7be2c0"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(16 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_model_provenance(path: Path) -> dict[str, object]:
    provenance = json.loads(path.read_text(encoding="utf-8"))
    if provenance.get("aggregate_sha256") != MODEL_ASSET_SHA256:
        raise ValueError("model provenance does not match the frozen Genos-1.2B assets")
    if provenance.get("content_hashed") is not True or provenance.get("match") is not True:
        raise ValueError("model provenance is not a successful content-hash verification")
    return provenance


def migrate(
    input_archive: Path,
    output_archive: Path,
    model_provenance_path: Path,
) -> dict[str, object]:
    if output_archive.exists():
        raise FileExistsError(f"refusing to overwrite {output_archive}")
    model_provenance = verify_model_provenance(model_provenance_path)
    metadata, stored = read_archive(input_archive)
    codec = metadata.get("codec", {})
    required = {
        "block_size": 4096,
        "anchor_len": 64,
        "cdf_bits": 12,
        "temperature": 1.0,
        "side_compression": "brotli_11",
        "encode_mode": "batched-step-multigpu",
        "scheduling": "contiguous-wave-v1",
    }
    mismatches = {
        key: {"observed": codec.get(key), "required": value}
        for key, value in required.items()
        if codec.get(key) != value
    }
    if mismatches:
        raise ValueError(f"archive is not speed-v1: {mismatches}")

    migrated = dict(metadata)
    migrated.pop("model_path", None)
    migrated.update(
        {
            "format": "genosarc-gfarcb",
            "version": 1,
            "physical_format": "GFARC_BLOCK_V1-json-header",
            "model": {
                "repository": MODEL_REPOSITORY,
                "revision": MODEL_REVISION,
                "asset_set_sha256": MODEL_ASSET_SHA256,
            },
        }
    )
    migrated["codec"] = {**codec, "profile": "speed-v1"}
    validate_archive_metadata(migrated)

    output_archive.parent.mkdir(parents=True, exist_ok=True)
    write_archive(output_archive, migrated, stored)
    observed, output_stored = read_archive(output_archive)
    validate_archive_metadata(observed)
    if observed != migrated or output_stored != stored:
        raise RuntimeError("archive payload changed during header-only migration")

    result = {
        "status": "PASS",
        "method": "header-only migration; stored blob bytes copied unchanged",
        "input_name": input_archive.name,
        "input_bytes": input_archive.stat().st_size,
        "input_sha256": sha256_file(input_archive),
        "output_name": output_archive.name,
        "output_bytes": output_archive.stat().st_size,
        "output_sha256": sha256_file(output_archive),
        "blob_count": len(stored),
        "stored_payload_bytes": sum(len(payload) for payload in stored.values()),
        "model_provenance_name": model_provenance_path.name,
        "model_provenance_sha256": sha256_file(model_provenance_path),
        "model_files": int(model_provenance["file_count"]),
    }
    summary = output_archive.with_suffix(output_archive.suffix + ".migration.json")
    summary.write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--model-provenance", required=True)
    args = parser.parse_args()
    result = migrate(
        Path(args.input),
        Path(args.output),
        Path(args.model_provenance),
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
