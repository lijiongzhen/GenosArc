#!/usr/bin/env python3
"""Build public provenance from the recorded, already verified experiment table."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import struct
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PACKAGE = REPO / "src/genosarc_w512"
MAGIC = b"GENOSARC_FULL_FASTA_ROLLING_ASSIGNED_P4_V1\n"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_metadata(path):
    with path.open("rb") as handle:
        if handle.read(len(MAGIC)) != MAGIC:
            raise ValueError(f"wrong archive format: {path}")
        size = struct.unpack("<Q", handle.read(8))[0]
        if not 0 < size <= 32 * 1024 * 1024:
            raise ValueError("invalid header length")
        return json.loads(handle.read(size))


def verify_implementation(profile, recorded):
    bundle = PACKAGE / "_vendor" / profile
    by_name = {}
    for path in (bundle / "lib").rglob("*"):
        if path.is_file() and path.suffix in (".py", ".sh"):
            by_name.setdefault(path.name, []).append(path)
    verified = {}
    for key, digest in recorded.items():
        if key.startswith("bundle/"):
            candidate = bundle / key.removeprefix("bundle/")
        elif Path(key).is_absolute():
            candidates = by_name.get(Path(key).name, [])
            if len(candidates) != 1:
                raise ValueError(f"ambiguous historical source: {key}")
            candidate = candidates[0]
        else:
            raise ValueError(f"unknown source fingerprint scheme: {key}")
        if sha(candidate) != digest:
            raise ValueError(f"codec differs from experiment: {profile}/{candidate.name}")
        verified[candidate.relative_to(bundle).as_posix()] = digest
    return verified


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-csv", required=True, type=Path)
    args = parser.parse_args()
    evidence = REPO / "evidence"
    evidence.mkdir(exist_ok=True)
    (PACKAGE / "models").mkdir(exist_ok=True)
    rows = list(csv.DictReader(args.evidence_csv.open()))
    expected_models = {"Genos1.2B": "genos12b", "Genos-10B": "genos10b"}
    verified_rows, profile_assets = [], {}
    for row in rows:
        if row["model"] not in expected_models:
            continue
        profile = expected_models[row["model"]]
        if row["state"] != "complete_verified" or any(row[key] != "true" for key in (
            "roundtrip_verified", "bytewise_cmp_ok", "cdf_transcript_identical", "full_fasta_roundtrip_ok",
        )):
            raise ValueError(f"unverified row: {profile}/{row['sample']}")
        archive = Path(row["archive"])
        meta = read_metadata(archive)
        if archive.stat().st_size != int(row["archive_bytes"]):
            raise ValueError("archive size differs from experiment table")
        if meta["sample"]["original_sha256"] != row["original_sha256"]:
            raise ValueError("input fingerprint differs from experiment table")
        decode = json.loads(Path(row["decode_summary"]).read_text())
        if not all(decode.get(key) is True for key in ("full_fasta_roundtrip_ok", "cdf_transcript_identical")):
            raise ValueError("decoder acceptance missing")
        if decode["original_sha256"] != row["original_sha256"]:
            raise ValueError("decoded source fingerprint differs")
        verified = verify_implementation(profile, meta["implementation_fingerprint"])
        assets = dict(profile=profile, files=meta["model_fingerprint"], runtime=meta["runtime"],
                      position_limit=meta["position_limit"])
        if profile in profile_assets and profile_assets[profile] != assets:
            raise ValueError(f"multiple checkpoint/runtime versions for {profile}")
        profile_assets[profile] = assets
        verified_rows.append(dict(profile=profile, sample=row["sample"],
                                  source_files_verified=len(verified),
                                  fingerprint_scheme="portable" if all(k.startswith("bundle/")
                                      for k in meta["implementation_fingerprint"]) else "historical_absolute",
                                  implementation_sha256=verified,
                                  original_sha256=row["original_sha256"]))
    if len(verified_rows) != 46 or any(sum(r["profile"] == p for r in verified_rows) != 23
                                        for p in expected_models.values()):
        raise ValueError("expected exactly 23 verified genomes for each profile")
    for profile, value in profile_assets.items():
        (PACKAGE / "models" / f"{profile}.json").write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
    runtime = dict(python_family="3.10", archived_runtime=profile_assets["genos12b"]["runtime"],
                   note="The archive stores these torch/transformers/GPU fields; full container and dependency locks were not recorded")
    (REPO / "environments/manuscript-runtime.json").write_text(json.dumps(runtime, indent=2, sort_keys=True) + "\n")
    audit = dict(scope="Header/source-hash and recorded decode-acceptance audit; no new GPU run or payload rehash",
                 experiment_table_sha256=sha(args.evidence_csv), experiments=verified_rows)
    (evidence / "source_compatibility.json").write_text(json.dumps(audit, indent=2, sort_keys=True) + "\n")
    fields = [key for key in rows[0] if key not in (
        "input_fasta", "input_path_visible_here", "encode_directory", "decode_directory", "archive",
        "decoded_fasta", "encode_summary", "decode_summary", "verification_file", "encode_gpu_monitor", "decode_gpu_monitor",
    )]
    with (evidence / "manuscript_results.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows({key: row[key] for key in fields} for row in rows)
    manifest = dict(version="2.1.0", release_id="genosarc-w512-v2.1.0",
                    profiles={"genos12b": dict(batch=4608, chain="adaptive_assignment", kv_window=512),
                              "genos10b": dict(batch=768, chain_max_bases=16384, kv_window=512)},
                    historical_source_audit=dict(experiments=46, genomes_per_profile=23,
                                                 source_compatibility_sha256=sha(evidence / "source_compatibility.json")),
                    files_sha256={p.relative_to(PACKAGE).as_posix(): sha(p)
                                  for p in sorted(PACKAGE.rglob("*")) if p.is_file()
                                  and "__pycache__" not in p.parts
                                  and p.name != "release_manifest.json" and p.suffix != ".pyc"})
    (PACKAGE / "release_manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    print(f"Frozen {len(manifest['files_sha256'])} files; all 46 historical codec fingerprints match")


if __name__ == "__main__":
    main()
