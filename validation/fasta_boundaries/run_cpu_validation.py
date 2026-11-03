"""Materialize frozen bytes and validate side-information paths without a GPU."""

from __future__ import annotations

import argparse
import csv
from dataclasses import asdict
import hashlib
import importlib.metadata
import json
from pathlib import Path
import platform
import random
import sys
import tempfile

from genosarc import __release__
from genosarc.archive_codec import make_blob, raw_side_sample
from genosarc.fasta_codec import read_fasta_sample, reconstruct_full_fasta
from genosarc.range_codec import decompress_blob
from validation.fasta_boundaries.cases import Case, cases, manifest, wrapped
from validation.provenance import capture_provenance


HERE = Path(__file__).resolve().parent


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def check_case(case: Case, root: Path) -> dict:
    directory = root / case.case_id
    directory.mkdir()
    source = directory / "input.fa"
    source.write_bytes(case.data)
    expected_sha = hashlib.sha256(source.read_bytes()).hexdigest()
    row = {"case_id": case.case_id, "expectation": case.expectation,
           "input_bytes": len(case.data), "input_sha256": expected_sha, "pass": False}
    try:
        try:
            sample = read_fasta_sample(source, None)
        except ValueError as exc:
            if case.expectation != "reject" or case.error_contains not in str(exc):
                raise
            row.update({"pass": True, "rejected": True, "diagnostic": str(exc)})
            return row
        if case.expectation == "reject":
            raise AssertionError("unsupported input was accepted")
        require(sample["original"] == source.read_bytes(), "parser changed original bytes")
        require(sample["original_sha256"] == expected_sha, "parser source hash is not the disk hash")
        for method in ("raw", "brotli_11"):
            specifications = []
            for name, data in sample["side_streams"].items():
                specification, payload = make_blob(name, data, method)
                stored = directory / f"{name}.{method}"
                stored.write_bytes(payload)
                specifications.append(asdict(specification))
            side_manifest = directory / f"side_streams_{method}.json"
            side_manifest.write_text(json.dumps(specifications, indent=2, sort_keys=True) + "\n")
            raw = {}
            for specification in json.loads(side_manifest.read_text()):
                name = specification["name"]
                stored = directory / f"{name}.{method}"
                loaded = stored.read_bytes()
                require(hashlib.sha256(loaded).hexdigest() == specification["stored_sha256"], "stored side-stream SHA256 mismatch")
                raw[name] = decompress_blob(loaded, specification["method"])
                require(hashlib.sha256(raw[name]).hexdigest() == specification["raw_sha256"], "raw side-stream SHA256 mismatch")
            side = raw_side_sample(raw, sample["total_sequence_chars"], version=2)
            restored = directory / f"restored_{method}.fa"
            restored.write_bytes(reconstruct_full_fasta(sample["acgt"], side))
            require(restored.stat().st_size == source.stat().st_size, "restored byte count differs")
            require(restored.read_bytes() == source.read_bytes(), "restored bytes differ")
            require(hashlib.sha256(restored.read_bytes()).hexdigest() == expected_sha, "restored SHA256 differs")
        row.update({"pass": True, "rejected": False, "restored_sha256": expected_sha,
                    "total_sequence_chars": sample["total_sequence_chars"],
                    "acgt_bases": len(sample["acgt"]), "records": sample["records"]})
    except Exception as exc:
        row["error"] = f"{type(exc).__name__}: {exc}"
    return row


def randomized_checks(count: int = 1000) -> int:
    rng = random.Random(20261103)
    with tempfile.TemporaryDirectory() as temporary:
        source = Path(temporary) / "random.fa"
        for _ in range(count):
            lines = []
            for record in range(rng.randint(1, 5)):
                lines.append(f">record{record} description  ".encode())
                sequence = bytes(rng.choice(b"ACGTRYSWKMBDHVNacgtryswkmbdhvn") for _ in range(rng.randint(0, 200)))
                lines.extend(wrapped(sequence, (rng.randint(1, 70),)))
                if rng.choice((True, False)):
                    lines.append(b"")
            raw = b"".join(line + rng.choice((b"\n", b"\r\n")) for line in lines)
            if rng.choice((True, False)):
                raw = raw[:-2] if raw.endswith(b"\r\n") else raw[:-1]
            source.write_bytes(raw)
            sample = read_fasta_sample(source, None)
            side = raw_side_sample(sample["side_streams"], sample["total_sequence_chars"], version=2)
            if reconstruct_full_fasta(sample["acgt"], side) != source.read_bytes():
                raise AssertionError("fixed-seed randomized FASTA roundtrip failed")
    return count


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-root", type=Path)
    parser.add_argument("--freeze-manifest", action="store_true")
    args = parser.parse_args()
    locked_path = HERE / "manifest.json"
    observed = manifest()
    if args.freeze_manifest:
        if locked_path.exists():
            parser.error("manifest already exists; do not silently replace frozen test bytes")
        locked_path.write_text(json.dumps(observed, indent=2, sort_keys=True) + "\n")
        return 0
    if json.loads(locked_path.read_text()) != observed:
        raise SystemExit("test case bytes differ from the frozen manifest")
    if args.out_root is None:
        parser.error("--out-root is required")
    args.out_root.mkdir(parents=True, exist_ok=False)
    results = [check_case(case, args.out_root) for case in cases()]
    random_passed = randomized_checks()
    repo = HERE.parents[1]
    source_files = {}
    for subdirectory in ("src", "tests", "validation", "schemas"):
        for path in sorted((repo / subdirectory).rglob("*")):
            if path.is_file() and path.suffix in (".py", ".json"):
                source_files[path.relative_to(repo).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    summary = {
        "release": __release__, "validation_level": "cpu-parser-side-stream-reconstruction",
        "gpu_model_inference_tested": False, "python": platform.python_version(),
        **capture_provenance(repo),
        "dependencies": {name: importlib.metadata.version(name) for name in ("Brotli", "numpy", "jsonschema")},
        "source_reference_files_sha256": source_files,
        "source_reference_tree_sha256": hashlib.sha256(json.dumps(source_files, sort_keys=True).encode()).hexdigest(),
        "manifest_sha256": hashlib.sha256(locked_path.read_bytes()).hexdigest(),
        "cases": len(results), "passed": sum(row["pass"] for row in results),
        "accepted_cases": sum(row["expectation"] == "accept" for row in results),
        "rejection_cases": sum(row["expectation"] == "reject" for row in results),
        "random_seed": 20261103, "random_cases_passed": random_passed,
        "complete": all(row["pass"] for row in results), "results": results,
    }
    (args.out_root / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    fields = sorted(set().union(*(row.keys() for row in results)))
    with (args.out_root / "case_results.tsv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, delimiter="\t")
        writer.writeheader()
        writer.writerows(results)
    print(json.dumps({key: value for key, value in summary.items() if key not in (
        "results", "source_reference_files_sha256", "executed_package_files_sha256"
    )}, indent=2))
    return 0 if summary["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
