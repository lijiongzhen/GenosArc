"""Retain independent input/output evidence for source-layout CPU validation."""

from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.metadata
import json
import platform
import random
import shutil
import sys
import time
from pathlib import Path

from genosarc import __release__
from genosarc.source_layout import (
    assemble_fasta, file_sha256, read_source_region, save_source_layout,
)
from validation.fasta_boundaries.cases import Case, cases, manifest
from validation.provenance import capture_provenance


SEED = 20261103


def sequence_oracle(data: bytes) -> list[bytes]:
    """Independent test oracle; does not call the production FASTA parser."""
    sequences = []
    for line in data.splitlines():
        if line.startswith(b">"):
            sequences.append(bytearray())
        elif line:
            sequences[-1].extend(line)
    return [bytes(sequence) for sequence in sequences]


def random_cases(count: int) -> list[Case]:
    rng = random.Random(SEED)
    result = []
    for number in range(count):
        lines = [b""] if rng.choice((True, False)) else []
        for record in range(rng.randint(2, 7)):
            name = f"record{6 - record}_{record}"
            lines.append(f">{name}\tdescription with spaces  ".encode())
            size = rng.choice((0, 0, 1, 3, 17, 64, 65, 321, 1001))
            sequence = bytes(rng.choice(b"ACGTRYSWKMBDHVNacgtryswkmbdhvn") for _ in range(size))
            position = 0
            while position < size:
                take = rng.randint(1, 83)
                lines.append(sequence[position:position + take])
                position += take
                if rng.randrange(5) == 0:
                    lines.append(b"")
        if rng.choice((True, False)):
            lines.append(b"")
        # An empty last physical line is represented by its terminator.
        final_terminator = rng.choice((True, False)) or not lines[-1]
        data = b"".join(
            line + (rng.choice((b"\n", b"\r\n")) if final_terminator or index < len(lines) - 1 else b"")
            for index, line in enumerate(lines)
        )
        result.append(Case(f"random_{number:04d}", data))
    return result


def run_case(case: Case, directory: Path) -> dict:
    directory.mkdir(parents=True)
    reference = directory / "reference.fa"
    source = directory / "source_for_planning.fa"
    reference.write_bytes(case.data)
    source.write_bytes(case.data)
    source_sha = hashlib.sha256(case.data).hexdigest()
    result = {"case_id": case.case_id, "expectation": case.expectation,
              "source_bytes": len(case.data), "source_sha256": source_sha}
    chunk_size = max(7, min(65_536, len(case.data) // 8))
    try:
        layout = save_source_layout(source, directory / "planning", chunk_size, checkpoint_stride=65_536)
    except ValueError as exc:
        if case.expectation != "reject" or case.error_contains not in str(exc):
            raise
        if list((directory / "planning").iterdir()):
            raise AssertionError("invalid input published a source layout")
        result.update({"passed": True, "rejected": True, "error": str(exc)})
        return result
    if case.expectation != "accept":
        raise AssertionError(f"invalid input accepted: {case.case_id}")
    sequences = sequence_oracle(case.data)
    index = json.loads((directory / "planning/source_sequence_index.json").read_text())
    for chunk in reversed(layout["chunks"]):
        expected = sequences[chunk["record_index"]][chunk["start0"]:chunk["end0"]]
        observed = read_source_region(source, index, chunk["contig"], chunk["start0"], chunk["end0"])
        if observed != expected:
            raise AssertionError("sparse source slicing differs from the independent oracle")
        decoded = directory / "planning" / chunk["decoded_fasta"]
        decoded.parent.mkdir(parents=True, exist_ok=True)
        decoded.write_bytes(b">simulated_fragment\n" + b"\n".join(
            expected[offset:offset + 79] for offset in range(0, len(expected), 79)
        ) + b"\n")
    rng = random.Random(SEED)
    rng.shuffle(layout["chunks"])
    (directory / "planning/source_layout.json").write_text(json.dumps(layout, indent=2) + "\n")
    # Only layout plus simulated decoded files move to the restoration bundle.
    (directory / "planning/source_sequence_index.json").unlink()
    source.unlink()
    bundle = directory / "portable_bundle"
    shutil.move(str(directory / "planning"), str(bundle))
    output = directory / "restored.fa"
    report = assemble_fasta(bundle / "source_layout.json", bundle, output)
    if source.exists() or report["source_input_used_for_reconstruction"]:
        raise AssertionError("assembly depended on the original source")
    if reference.read_bytes() != output.read_bytes():
        raise AssertionError("independent disk byte comparison failed")
    if file_sha256(reference) != source_sha or file_sha256(output) != source_sha:
        raise AssertionError("independent disk SHA256 comparison failed")
    result.update({
        "passed": True, "rejected": False, "records": len(layout["records"]),
        "empty_records": sum(record["length"] == 0 for record in layout["records"]),
        "chunks": len(layout["chunks"]), "chunk_completion_order": "reverse",
        "chunk_manifest_order": "fixed-seed shuffle",
        "source_removed_before_assembly": True, "byte_equal": True,
        "restored_bytes": output.stat().st_size, "restored_sha256": file_sha256(output),
        "source_layout_bytes": (bundle / "source_layout.json").stat().st_size
            + (bundle / layout["events"]["path"]).stat().st_size,
    })
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-root", required=True)
    parser.add_argument("--random-cases", type=int, default=100)
    args = parser.parse_args()
    if args.random_cases < 0:
        parser.error("--random-cases must not be negative")
    root = Path(__file__).resolve().parents[2]
    frozen_path = root / "validation/fasta_boundaries/manifest.json"
    if json.loads(frozen_path.read_text()) != manifest():
        raise ValueError("frozen FASTA boundary corpus differs from its manifest")
    output = Path(args.out_root).resolve()
    output.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    outcomes = []
    error = None
    try:
        for case in [*cases(), *random_cases(args.random_cases)]:
            outcome = run_case(case, output / "cases" / case.case_id)
            (output / "cases" / case.case_id / "result.json").write_text(json.dumps(outcome, indent=2) + "\n")
            outcomes.append(outcome)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    with (output / "cases.tsv").open("w", newline="") as handle:
        fields = ["case_id", "expectation", "passed", "source_bytes", "source_sha256",
                  "restored_bytes", "restored_sha256", "empty_records", "chunks", "error"]
        writer = csv.DictWriter(handle, fieldnames=fields, delimiter="\t", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(outcomes)
    summary = {
        "format": "genosarc-source-layout-cpu-validation-v1", "genosarc_release": __release__,
        "passed": error is None, "error": error, "cases_completed": len(outcomes),
        "accepted_roundtrips": sum(not item["rejected"] for item in outcomes),
        "expected_rejections": sum(item["rejected"] for item in outcomes),
        "fixed_corpus_cases": len(cases()), "random_cases": args.random_cases, "seed": SEED,
        "frozen_corpus_manifest_sha256": file_sha256(frozen_path),
        "gpu_inference_tested": False, "compression_tested": False,
        "simulation": "restored sequence fragments with synthetic titles and wrapping",
        "python": sys.executable, "python_version": platform.python_version(),
        "dependencies": {name: importlib.metadata.version(name) for name in ("numpy", "Brotli", "jsonschema")},
        **capture_provenance(root),
        "source_reference_files_sha256": {
            name: file_sha256(root / name) for name in (
                "src/genosarc/source_layout.py", "src/genosarc/cluster_tools.py",
                "src/genosarc/fasta_input.py", "schemas/source-layout-v1.schema.json",
                "schemas/SCHEMA_LOCK.json", "validation/source_layout/run_cpu_validation.py",
            )
        },
        "elapsed_seconds": time.monotonic() - started,
    }
    (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
