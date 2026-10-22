#!/usr/bin/env python3
"""Merge per-chunk contiguous-wave indexes into a whole-genome directory."""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import os
from pathlib import Path

from .schema import validate_global_index


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(16 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-root", required=True)
    args = parser.parse_args()
    out_root = Path(args.out_root)
    manifest_path = out_root / "chunk_manifest.tsv"
    with manifest_path.open(newline="", encoding="utf-8") as handle:
        manifest = list(csv.DictReader(handle, delimiter="\t"))

    manifest_by_contig = {}
    for row in manifest:
        manifest_by_contig.setdefault(row["contig"], []).append(row)
    for contig, rows in manifest_by_contig.items():
        cursor = 0
        for row in sorted(rows, key=lambda item: int(item["start0"])):
            start0 = int(row["start0"])
            end0 = int(row["end0"])
            length = int(row["length"])
            if start0 != cursor or end0 <= start0 or end0 - start0 != length:
                raise RuntimeError(
                    f"manifest coverage for {contig} is invalid at [{start0}, {end0}); "
                    f"expected start {cursor}, declared length {length}"
                )
            cursor = end0

    entries = []
    archives = []
    missing = []
    for chunk in sorted(manifest, key=lambda row: int(row["chunk_id"])):
        case_ref = Path(chunk["case_dir"])
        case_dir = case_ref if case_ref.is_absolute() else out_root / case_ref
        index_path = case_dir / "contiguous_wave_index.json"
        if not index_path.exists():
            missing.append(int(chunk["chunk_id"]))
            continue
        index = json.loads(index_path.read_text(encoding="utf-8"))
        chunk_id = int(chunk["chunk_id"])
        chunk_start0 = int(chunk["start0"])
        chunk_end0 = int(chunk["end0"])
        if index.get("scheduling") != "contiguous-wave-v1":
            raise RuntimeError(f"chunk {chunk_id}: unexpected scheduling metadata")
        if (
            index.get("contig") != chunk["contig"]
            or int(index.get("chunk_start0", -1)) != chunk_start0
            or int(index.get("chunk_end0", -1)) != chunk_end0
        ):
            raise RuntimeError(f"chunk {chunk_id}: manifest/index coordinates disagree")
        units = index.get("units")
        if not isinstance(units, list) or not units:
            raise RuntimeError(f"chunk {chunk_id}: coordinate index has no access units")
        cursor = chunk_start0
        for unit in units:
            start0 = int(unit["reference_start0"])
            end0 = int(unit["reference_end0"])
            if start0 != cursor or end0 <= start0:
                raise RuntimeError(
                    f"chunk {chunk_id}: coverage gap/overlap at [{start0}, {end0}), "
                    f"expected start {cursor}"
                )
            cursor = end0
        if cursor != chunk_end0:
            raise RuntimeError(
                f"chunk {chunk_id}: coverage ends at {cursor}, expected {chunk_end0}"
            )
        if index.get("coverage_complete") is not True:
            raise RuntimeError(f"chunk {chunk_id}: coverage_complete is not true")
        archive_ref = Path(index["archive"])
        archive = archive_ref if archive_ref.is_absolute() else index_path.parent / archive_ref
        if not archive.is_file():
            raise RuntimeError(f"chunk {chunk_id}: archive is missing: {archive}")
        observed_archive_sha256 = sha256_file(archive)
        if observed_archive_sha256 != index.get("archive_sha256"):
            raise RuntimeError(f"chunk {chunk_id}: archive SHA256 changed after indexing")
        archives.append(
            {
                "chunk_id": chunk_id,
                "contig": chunk["contig"],
                "start0": int(chunk["start0"]),
                "end0": int(chunk["end0"]),
                "archive": Path(
                    os.path.relpath(archive.resolve(), out_root.resolve())
                ).as_posix(),
                "archive_sha256": observed_archive_sha256,
            }
        )
        for unit in units:
            entries.append(
                {
                    "global_unit_id": len(entries),
                    "chunk_id": chunk_id,
                    "contig": chunk["contig"],
                    **unit,
                }
            )

    if missing:
        raise RuntimeError(f"missing per-chunk coordinate indexes: {missing}")

    by_contig = {}
    for entry in entries:
        by_contig.setdefault(entry["contig"], []).append(entry)
    contigs = []
    for contig, contig_entries in by_contig.items():
        contig_entries.sort(key=lambda row: (row["reference_start0"], row["global_unit_id"]))
        contigs.append(
            {
                "name": contig,
                "reference_start0": contig_entries[0]["reference_start0"],
                "reference_end0": contig_entries[-1]["reference_end0"],
                "first_global_unit_id": contig_entries[0]["global_unit_id"],
                "unit_count": len(contig_entries),
            }
        )

    total_bases = sum(int(row["length"]) for row in manifest)
    covered_bases = sum(
        int(row["reference_end0"]) - int(row["reference_start0"]) for row in entries
    )
    if covered_bases != total_bases:
        raise RuntimeError(
            f"whole-genome coordinate coverage mismatch: {covered_bases} != {total_bases}"
        )
    result = {
        "schema_id": "org.genosarc.global-coordinate-index",
        "schema_version": 1,
        "version": 1,
        "scheduling": "contiguous-wave-v1",
        "coordinate_system": "0-based half-open",
        "manifest": manifest_path.name,
        "chunks": len(manifest),
        "total_reference_bases": total_bases,
        "covered_reference_bases": covered_bases,
        "coverage_complete": True,
        "contigs": contigs,
        "archives": archives,
        "entries": entries,
    }
    validate_global_index(result)
    json_path = out_root / "whole_genome_coordinate_index.json"
    gzip_path = out_root / "whole_genome_coordinate_index.json.gz"
    tsv_path = out_root / "whole_genome_coordinate_index.tsv"
    payload = json.dumps(result, indent=2, sort_keys=True).encode("utf-8")
    json_path.write_bytes(payload)
    gzip_path.write_bytes(gzip.compress(payload, compresslevel=9, mtime=0))
    if entries:
        with tsv_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(entries[0]), delimiter="\t")
            writer.writeheader()
            writer.writerows(entries)

    summary = {
        "status": "ok",
        "chunks": len(manifest),
        "contigs": len(contigs),
        "access_units": len(entries),
        "anchored_waves": sum(row["kind"] == "anchored-wave" for row in entries),
        "total_reference_bases": total_bases,
        "covered_reference_bases": covered_bases,
        "coverage_complete": True,
        "json_bytes": json_path.stat().st_size,
        "gzip_bytes": gzip_path.stat().st_size,
        "gzip_bits_per_reference_base": gzip_path.stat().st_size * 8 / total_bases if total_bases else 0.0,
    }
    summary_path = out_root / "whole_genome_coordinate_index_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
