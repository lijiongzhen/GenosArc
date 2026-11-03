"""Validate a GenosArc archive structurally and, by default, by full decode."""

from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
import time
from pathlib import Path

from .archive_codec import decode_compact_block_index, load_raw_blobs, raw_side_sample, read_archive
from .codec_commands import (
    MODEL_ASSET_SET_SHA256,
    MODEL_REVISION,
    PER_GPU_BATCH,
    _validate_runtime_args,
    add_runtime_arguments,
    decompress_archive,
)
from .schema import validate_archive_metadata
from .fasta_codec import validate_fasta_side_sample


REQUIRED_BLOBS = {
    "block_ranges",
    "packed_anchors",
    "block_index_compact",
    "headers",
    "header_lengths",
    "event_types",
    "event_lengths",
    "n_position_deltas",
    "other_position_deltas",
    "other_chars",
    "lowercase_position_deltas",
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(16 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_structure(path: Path) -> dict[str, object]:
    metadata, stored = read_archive(path)
    validate_archive_metadata(metadata)
    raw = load_raw_blobs(metadata, stored)
    required = REQUIRED_BLOBS | ({"event_endings"} if metadata["version"] == 2 else set())
    missing = sorted(required - set(raw))
    if missing:
        raise ValueError(f"archive is missing required blobs: {missing}")
    codec = metadata["codec"]
    if codec.get("scheduling") != "contiguous-wave-v1":
        raise ValueError("archive scheduling is not contiguous-wave-v1")
    if int(codec["per_gpu_batch"]) != int(codec["wave_batch_size"]):
        raise ValueError("per_gpu_batch and wave_batch_size disagree")
    if int(codec["wave_batch_size"]) != PER_GPU_BATCH:
        raise ValueError("archive does not use the frozen wave batch")
    if codec.get("deterministic") is not True or codec.get("strict_deterministic") is not True:
        raise ValueError("archive does not record strict deterministic execution")
    if (
        metadata["model"]["revision"] != MODEL_REVISION
        or metadata["model"]["asset_set_sha256"] != MODEL_ASSET_SET_SHA256
    ):
        raise ValueError("archive does not use the frozen Genos-1.2B model assets")
    blocks = decode_compact_block_index(
        raw["block_index_compact"], int(codec["block_size"]), int(codec["anchor_len"])
    )
    if len(blocks) != int(metadata["block_count"]):
        raise ValueError("compact block count does not match metadata")
    acgt_cursor = 0
    range_cursor = 0
    anchor_cursor = 0
    for expected_index, block in enumerate(blocks):
        if int(block["index"]) != expected_index:
            raise ValueError("block indexes are not dense")
        if int(block["acgt_start"]) != acgt_cursor:
            raise ValueError(f"block {expected_index} ACGT offset is not contiguous")
        if int(block["range_offset"]) != range_cursor:
            raise ValueError(f"block {expected_index} range offset is not contiguous")
        if int(block["anchor_offset"]) != anchor_cursor:
            raise ValueError(f"block {expected_index} anchor offset is not contiguous")
        acgt_cursor += int(block["payload_len"])
        range_cursor += int(block["range_bytes"])
        anchor_cursor += int(block["anchor_bytes"])
    if acgt_cursor != int(metadata["sample"]["acgt_bases"]):
        raise ValueError("block ACGT coverage does not match sample metadata")
    if range_cursor != len(raw["block_ranges"]):
        raise ValueError("block ranges do not exactly cover block_ranges blob")
    if anchor_cursor != len(raw["packed_anchors"]):
        raise ValueError("block anchors do not exactly cover packed_anchors blob")
    sample = raw_side_sample(
        raw, int(metadata["sample"]["total_sequence_chars"]), version=int(metadata["version"])
    )
    validate_fasta_side_sample(sample)
    observed_side = {
        "n_bases": len(sample["n_positions"]),
        "other_bases": len(sample["other_positions"]),
        "lowercase_bases": len(sample["lowercase_positions"]),
        "records": len(sample["header_lengths_values"]),
        "seq_lines": sum(value == ord("S") for value in sample["event_types"]),
    }
    for key, value in observed_side.items():
        if value != int(metadata["sample"][key]):
            raise ValueError(f"side stream {key}={value} != metadata {metadata['sample'][key]}")
    total = int(metadata["sample"]["total_sequence_chars"])
    if (
        int(metadata["sample"]["acgt_bases"])
        + observed_side["n_bases"]
        + observed_side["other_bases"]
        != total
    ):
        raise ValueError("ACGT, N, and other-symbol counts do not sum to total sequence bases")
    if metadata["version"] == 2:
        from .fasta_input import LINE_ENDINGS

        original_bytes = len(sample["headers"]) + total + sum(
            len(LINE_ENDINGS[code]) for code in sample["event_endings"]
        )
        if original_bytes != int(metadata["sample"]["original_bytes"]):
            raise ValueError("layout byte count does not match original_bytes")
    return {
        "schema": f"genosarc-gfarcb/v{metadata['version']}",
        "archive_sha256": sha256_file(path),
        "archive_bytes": path.stat().st_size,
        "stored_blob_checksums": "pass",
        "raw_blob_checksums": "pass",
        "block_layout": "pass",
        "side_stream_counts": "pass",
        "blocks": len(blocks),
        "total_sequence_chars": total,
        "original_sha256": metadata["sample"]["original_sha256"],
        "model_revision": metadata["model"]["revision"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Verify the v1 schema and every blob checksum, then perform a full semantic "
            "decode unless --structural-only is selected."
        )
    )
    parser.add_argument("--archive", required=True)
    parser.add_argument("--report")
    parser.add_argument("--work-dir")
    parser.add_argument("--structural-only", action="store_true")
    add_runtime_arguments(parser, encode=False, model_required=False)
    args = parser.parse_args()
    archive = Path(args.archive).resolve()
    if not archive.is_file():
        raise SystemExit(f"archive does not exist: {archive}")
    if not args.structural_only and not args.model:
        parser.error("--model is required for full verification; use --structural-only otherwise")
    started = time.time()
    result: dict[str, object] = {
        "status": "running",
        "operation": "verify",
        "archive": str(archive),
        "verification_level": "structural" if args.structural_only else "full-decode",
        "structural": verify_structure(archive),
    }
    if not args.structural_only:
        _validate_runtime_args(args)
        work_parent = Path(args.work_dir).resolve() if args.work_dir else None
        if work_parent:
            work_parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="genosarc-verify-", dir=work_parent) as directory:
            decoded = decompress_archive(args, archive, Path(directory) / "decoded.fa")
        result["semantic"] = {
            "acgt_roundtrip_ok": decoded["acgt_roundtrip_ok"],
            "full_fasta_roundtrip_ok": decoded["full_fasta_roundtrip_ok"],
            "restored_sha256": decoded["restored_sha256"],
            "expected_original_sha256": decoded["expected_original_sha256"],
            "decode_stats": decoded["decode_stats"],
        }
        if not decoded["acgt_roundtrip_ok"] or not decoded["full_fasta_roundtrip_ok"]:
            result["status"] = "failed"
        else:
            result["status"] = "ok"
    else:
        result["status"] = "ok"
    result["elapsed_sec"] = time.time() - started
    report = (
        Path(args.report)
        if args.report
        else archive.with_suffix(archive.suffix + ".verify.json")
    )
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
