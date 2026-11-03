#!/usr/bin/env python3
"""Build a coordinate-aware access-unit index for one chunk archive."""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from .archive_codec import decode_compact_block_index, load_raw_blobs, read_archive
from .schema import validate_chunk_index
from .fasta_input import iter_fasta_lines


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def scan_boundary_positions(fasta: Path, targets: list[int]) -> tuple[dict[int, int], dict[int, dict[str, int]], int, int]:
    """Map ACGT offsets to local original-sequence offsets without per-base storage."""
    wanted = sorted(set(targets))
    positions: dict[int, int] = {0: 0}
    side_counts: dict[int, dict[str, int]] = {0: {"n_before": 0, "other_before": 0}}
    target_index = 1 if wanted and wanted[0] == 0 else 0
    acgt_seen = 0
    sequence_pos = 0
    n_seen = 0
    other_seen = 0

    with fasta.open("rb") as handle:
        for line in iter_fasta_lines(handle):
            if line.name is not None:
                continue
            for raw in line.content:
                upper = raw - 32 if 97 <= raw <= 122 else raw
                if upper in b"ACGT":
                    while target_index < len(wanted) and wanted[target_index] == acgt_seen:
                        target = wanted[target_index]
                        positions[target] = sequence_pos
                        side_counts[target] = {"n_before": n_seen, "other_before": other_seen}
                        target_index += 1
                    acgt_seen += 1
                elif upper == ord("N"):
                    n_seen += 1
                else:
                    other_seen += 1
                sequence_pos += 1

    while target_index < len(wanted) and wanted[target_index] == acgt_seen:
        target = wanted[target_index]
        positions[target] = sequence_pos
        side_counts[target] = {"n_before": n_seen, "other_before": other_seen}
        target_index += 1
    missing = [target for target in wanted if target not in positions]
    if missing:
        raise RuntimeError(f"ACGT boundaries not found in FASTA: {missing[:5]}")
    return positions, side_counts, sequence_pos, acgt_seen


def contiguous_wave_spans(item_count: int, workers: int, per_gpu_batch: int) -> list[tuple[int, int, int, int]]:
    spans = []
    cursor = 0
    capacity = workers * per_gpu_batch
    superwave = 0
    while cursor < item_count:
        count = min(capacity, item_count - cursor)
        if count == capacity:
            sizes = [per_gpu_batch] * workers
        else:
            base, extra = divmod(count, workers)
            sizes = [base + (worker < extra) for worker in range(workers)]
        for worker, size in enumerate(sizes):
            if size:
                spans.append((superwave, worker, cursor, cursor + size))
                cursor += size
        superwave += 1
    return spans


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", required=True)
    parser.add_argument("--chunk-fasta", required=True)
    parser.add_argument("--contig", required=True)
    parser.add_argument("--chunk-start0", required=True, type=int)
    parser.add_argument("--chunk-end0", required=True, type=int)
    parser.add_argument("--per-gpu-batch", type=int, help="Defaults to the archive value")
    parser.add_argument("--workers", type=int, help="Defaults to the archive value")
    parser.add_argument("--out-dir", required=True)
    args = parser.parse_args()

    archive = Path(args.archive)
    chunk_fasta = Path(args.chunk_fasta)
    out_dir = Path(args.out_dir)
    if args.chunk_end0 <= args.chunk_start0:
        raise ValueError("chunk coordinate interval is empty")
    metadata, stored = read_archive(archive)
    codec = metadata["codec"]
    if codec.get("scheduling") != "contiguous-wave-v1":
        raise RuntimeError(f"archive scheduling is not contiguous-wave-v1: {codec.get('scheduling')!r}")
    archive_batch = int(codec.get("wave_batch_size", -1))
    requested_batch = args.per_gpu_batch if args.per_gpu_batch is not None else archive_batch
    if requested_batch <= 0:
        raise ValueError("batch must be positive")
    if archive_batch != requested_batch:
        raise RuntimeError(
            f"archive wave batch mismatch: {archive_batch} != requested {requested_batch}"
        )
    archive_workers = int(codec.get("workers", -1))
    requested_workers = args.workers if args.workers is not None else archive_workers
    if requested_workers <= 0:
        raise ValueError("workers must be positive")
    if archive_workers != requested_workers:
        raise RuntimeError(
            f"archive worker count mismatch: {archive_workers} != requested {requested_workers}"
        )
    raw = load_raw_blobs(metadata, stored)
    blocks = metadata.get("blocks") or decode_compact_block_index(
        raw["block_index_compact"], int(codec["block_size"]), int(codec["anchor_len"])
    )
    blocks = list(blocks)
    for expected, block in enumerate(blocks):
        if int(block["index"]) != expected:
            raise RuntimeError("block index is not dense and increasing")

    unit_specs: list[dict[str, Any]] = []
    if blocks:
        unit_specs.append({"kind": "serial-prologue", "wave_id": -1, "blocks": blocks[:1]})
    anchored = blocks[1:]
    for wave_id, (superwave_id, worker_id, start, end) in enumerate(
        contiguous_wave_spans(len(anchored), requested_workers, requested_batch)
    ):
        unit_specs.append(
            {
                "kind": "anchored-wave",
                "wave_id": wave_id,
                "superwave_id": superwave_id,
                "worker_id": worker_id,
                "blocks": anchored[start:end],
            }
        )

    starts = [int(spec["blocks"][0]["acgt_start"]) for spec in unit_specs]
    total_acgt = int(metadata["sample"]["acgt_bases"])
    positions, side_counts, total_sequence, scanned_acgt = scan_boundary_positions(chunk_fasta, starts)
    if scanned_acgt != total_acgt:
        raise RuntimeError(f"FASTA/archive ACGT count mismatch: {scanned_acgt} != {total_acgt}")
    if total_sequence != args.chunk_end0 - args.chunk_start0:
        raise RuntimeError(
            f"FASTA/chunk interval mismatch: {total_sequence} != {args.chunk_end0 - args.chunk_start0}"
        )

    units = []
    if not blocks:
        # An all-side-channel chunk has no arithmetic-coded blocks, but it still
        # owns a reference-coordinate interval that must remain addressable.
        units.append(
            {
                "unit_id": 0,
                "kind": "side-only",
                "wave_id": -1,
                "superwave_id": -1,
                "worker_id": 0,
                "worker_wave_index": 0,
                "first_block_id": -1,
                "block_count": 0,
                "acgt_start": 0,
                "acgt_end": 0,
                "chunk_sequence_start0": 0,
                "chunk_sequence_end0": total_sequence,
                "reference_start0": args.chunk_start0,
                "reference_end0": args.chunk_end0,
                "range_offset": 0,
                "range_bytes": 0,
                "anchor_offset": 0,
                "anchor_bytes": 0,
                "n_ordinal_start": 0,
                "n_ordinal_end": int(metadata["sample"]["n_bases"]),
                "other_ordinal_start": 0,
                "other_ordinal_end": int(metadata["sample"]["other_bases"]),
            }
        )
    for unit_id, spec in enumerate(unit_specs):
        unit_blocks = spec["blocks"]
        first = unit_blocks[0]
        last = unit_blocks[-1]
        local_start0 = positions[int(first["acgt_start"])]
        local_end0 = positions[starts[unit_id + 1]] if unit_id + 1 < len(starts) else total_sequence
        acgt_end = int(last["acgt_start"]) + int(last["payload_len"])
        range_start = int(first["range_offset"])
        range_end = int(last["range_offset"]) + int(last["range_bytes"])
        anchor_start = int(first["anchor_offset"])
        anchor_end = int(last["anchor_offset"]) + int(last["anchor_bytes"])
        start_counts = side_counts[int(first["acgt_start"])]
        next_counts = (
            side_counts[starts[unit_id + 1]]
            if unit_id + 1 < len(starts)
            else {
                "n_before": int(metadata["sample"]["n_bases"]),
                "other_before": int(metadata["sample"]["other_bases"]),
            }
        )
        wave_id = int(spec["wave_id"])
        units.append(
            {
                "unit_id": unit_id,
                "kind": spec["kind"],
                "wave_id": wave_id,
                "superwave_id": -1 if wave_id < 0 else int(spec["superwave_id"]),
                "worker_id": 0 if wave_id < 0 else int(spec["worker_id"]),
                "worker_wave_index": 0 if wave_id < 0 else int(spec["superwave_id"]) + 1,
                "first_block_id": int(first["index"]),
                "block_count": len(unit_blocks),
                "acgt_start": int(first["acgt_start"]),
                "acgt_end": acgt_end,
                "chunk_sequence_start0": local_start0,
                "chunk_sequence_end0": local_end0,
                "reference_start0": args.chunk_start0 + local_start0,
                "reference_end0": args.chunk_start0 + local_end0,
                "range_offset": range_start,
                "range_bytes": range_end - range_start,
                "anchor_offset": anchor_start,
                "anchor_bytes": anchor_end - anchor_start,
                "n_ordinal_start": start_counts["n_before"],
                "n_ordinal_end": next_counts["n_before"],
                "other_ordinal_start": start_counts["other_before"],
                "other_ordinal_end": next_counts["other_before"],
            }
        )

    cursor = args.chunk_start0
    for unit in units:
        start0 = int(unit["reference_start0"])
        end0 = int(unit["reference_end0"])
        if start0 != cursor or end0 <= start0:
            raise RuntimeError(
                f"coordinate coverage is not contiguous at unit {unit['unit_id']}: "
                f"expected start {cursor}, observed [{start0}, {end0})"
            )
        cursor = end0
    if cursor != args.chunk_end0:
        raise RuntimeError(
            f"coordinate coverage ends at {cursor}, expected {args.chunk_end0}"
        )
    covered_reference_bases = sum(
        int(unit["reference_end0"]) - int(unit["reference_start0"]) for unit in units
    )

    archive_ref = Path(os.path.relpath(archive.resolve(), out_dir.resolve())).as_posix()
    result = {
        "schema_id": "org.genosarc.chunk-coordinate-index",
        "schema_version": 1,
        "version": 1,
        "scheduling": "contiguous-wave-v1",
        "coordinate_system": "0-based half-open",
        "contig": args.contig,
        "chunk_start0": args.chunk_start0,
        "chunk_end0": args.chunk_end0,
        "source_fasta_name": chunk_fasta.name,
        "source_fasta_sha256": sha256_file(chunk_fasta),
        "archive": archive_ref,
        "archive_sha256": sha256_file(archive),
        "block_size": int(codec["block_size"]),
        "anchor_len": int(codec["anchor_len"]),
        "per_gpu_batch": requested_batch,
        "workers": requested_workers,
        "covered_reference_bases": covered_reference_bases,
        "coverage_complete": True,
        "units": units,
    }
    validate_chunk_index(result)
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "contiguous_wave_index.json"
    tsv_path = out_dir / "contiguous_wave_index.tsv"
    gzip_path = out_dir / "contiguous_wave_index.json.gz"
    payload = json.dumps(result, indent=2, sort_keys=True).encode("utf-8")
    json_path.write_bytes(payload)
    gzip_path.write_bytes(gzip.compress(payload, compresslevel=9, mtime=0))
    if units:
        with tsv_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(units[0]), delimiter="\t")
            writer.writeheader()
            writer.writerows(units)

    summary = {
        "status": "ok",
        "units": len(units),
        "anchored_waves": sum(unit["kind"] == "anchored-wave" for unit in units),
        "covered_reference_bases": covered_reference_bases,
        "coverage_complete": True,
        "json_bytes": json_path.stat().st_size,
        "gzip_bytes": gzip_path.stat().st_size,
        "gzip_bits_per_reference_base": gzip_path.stat().st_size * 8 / total_sequence if total_sequence else 0.0,
        "archive_sha256": result["archive_sha256"],
    }
    summary_path = out_dir / "contiguous_wave_index_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
