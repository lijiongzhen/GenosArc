"""Byte-preserving FASTA layout and continuous-run scheduling for P4."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
from pathlib import Path

OLD_SOURCE = Path(os.environ.get(
    "GENOSARC_RC5_SOURCE",
    "/mnt/genos100-new/peixunban/lijiongzhen/yasuo/gigascience/output/"
    "20261104_genosarc_rc5_full_genomes/preparation/source/src",
))
if not (OLD_SOURCE / "genosarc/fasta_codec.py").is_file():
    raise FileNotFoundError(f"rc5 FASTA dependency missing: {OLD_SOURCE}")
sys.path.insert(0, str(OLD_SOURCE))
from genosarc import fasta_codec as layout  # noqa: E402
from genosarc.fasta_input import iter_fasta_lines  # noqa: E402
from genosarc.range_codec import side_sample_from_streams  # noqa: E402

ACGT_RUN = re.compile(b"[ACGTacgt]+")
SIDE_NAMES = (
    "headers", "header_lengths", "event_types", "event_lengths", "event_endings",
    "n_position_deltas", "other_position_deltas", "other_chars",
    "lowercase_position_deltas",
)


def file_sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path: Path, value):
    with path.open("x", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2, sort_keys=True)
        handle.write("\n")


def read_sample(path: Path, max_input_bytes: int = 256 * 1024 * 1024):
    if max_input_bytes and path.stat().st_size > max_input_bytes:
        raise ValueError("P4 input exceeds MAX_INPUT_BYTES; provide a test file, not the full genome")
    sample = layout.read_fasta_sample(path, None)
    runs = []
    record = -1
    coordinate = 0
    acgt_cursor = 0
    scan_hash = hashlib.sha256()
    with path.open("rb") as handle:
        for line in iter_fasta_lines(handle):
            scan_hash.update(line.raw)
            if line.name is not None:
                record += 1
                coordinate = 0
                continue
            for match in ACGT_RUN.finditer(line.content):
                start, end = coordinate + match.start(), coordinate + match.end()
                if runs and runs[-1]["record"] == record and runs[-1]["end"] == start:
                    runs[-1]["end"] = end
                else:
                    runs.append(dict(record=record, start=start, end=end, acgt_start=acgt_cursor))
                acgt_cursor += match.end() - match.start()
            coordinate += len(line.content)
    if scan_hash.hexdigest() != sample["original_sha256"]:
        raise ValueError("FASTA changed while it was being parsed")
    if acgt_cursor != len(sample["acgt"]):
        raise ValueError("continuous-run coverage differs from extracted ACGT")
    sample["runs"] = runs
    return sample


def make_plan(runs, workers: int, batch: int, position_limit: int,
              target_chain_bases: int | None = None):
    if min(workers, batch, position_limit) <= 0:
        raise ValueError("workers, batch and position limit must be positive")
    lengths = [run["end"] - run["start"] for run in runs]
    if any(n <= 0 for n in lengths):
        raise ValueError("empty continuous run")
    if not lengths:
        return []
    if target_chain_bases is not None:
        if target_chain_bases <= 0:
            raise ValueError("target_chain_bases must be positive when supplied")
        plan = []
        for run_id, (run, length) in enumerate(zip(runs, lengths)):
            for left in range(0, length, target_chain_bases):
                right = min(left + target_chain_bases, length)
                plan.append(dict(
                    index=len(plan), run=run_id, record=run["record"],
                    record_start=run["start"] + left,
                    acgt_start=run["acgt_start"] + left,
                    length=right - left,
                ))
        validate_plan(plan, runs, sum(lengths), position_limit)
        return plan
    quotas = [math.ceil(n / position_limit) for n in lengths]
    target = min(sum(lengths), max(workers * batch, sum(quotas)))
    extra = target - sum(quotas)
    capacities = [n - q for n, q in zip(lengths, quotas)]
    capacity = sum(capacities)
    if extra:
        additions = [extra * value // capacity for value in capacities]
        remainder = extra - sum(additions)
        order = sorted(range(len(runs)), key=lambda i: (-(extra * capacities[i] % capacity), i))
        for i in order[:remainder]:
            additions[i] += 1
        quotas = [q + add for q, add in zip(quotas, additions)]
    plan = []
    for run_id, (run, n, count) in enumerate(zip(runs, lengths, quotas)):
        for i in range(count):
            left, right = i * n // count, (i + 1) * n // count
            chain = dict(
                index=len(plan), run=run_id, record=run["record"],
                record_start=run["start"] + left, acgt_start=run["acgt_start"] + left,
                length=right - left,
            )
            plan.append(chain)
    validate_plan(plan, runs, sum(lengths), position_limit)
    return plan


def validate_plan(plan, runs, acgt_bases: int, position_limit: int):
    cursor = 0
    run_id = 0
    for i, chain in enumerate(plan):
        while run_id < len(runs) and cursor == runs[run_id]["acgt_start"] + runs[run_id]["end"] - runs[run_id]["start"]:
            run_id += 1
        if run_id >= len(runs):
            raise ValueError("chain extends past continuous runs")
        run = runs[run_id]
        if chain != dict(
            index=i, run=run_id, record=run["record"],
            record_start=run["start"] + cursor - run["acgt_start"],
            acgt_start=cursor, length=chain["length"],
        ):
            raise ValueError("non-contiguous or reordered chain plan")
        if not 1 <= chain["length"] <= position_limit:
            raise ValueError("chain length outside model position range")
        cursor += chain["length"]
        if cursor > run["acgt_start"] + run["end"] - run["start"]:
            raise ValueError("chain crosses an N, other symbol or record boundary")
    if cursor != acgt_bases:
        raise ValueError("chain plan does not cover all ACGT bases")


def side_sample(raw, total):
    result = side_sample_from_streams(raw, total)
    result["event_endings"] = raw["event_endings"]
    return result


def inventory(sample, plan, workers, batch, target_chain_bases=None):
    lengths = [chain["length"] for chain in plan]
    return dict(
        original_bytes=sample["original_bytes"], original_sha256=sample["original_sha256"],
        total_sequence_chars=sample["total_sequence_chars"], acgt_bases=len(sample["acgt"]),
        acgt_sha256=hashlib.sha256(sample["acgt"]).hexdigest(), records=sample["records"],
        n_bases=len(sample["n_positions"]), other_bases=len(sample["other_positions"]),
        lowercase_bases=len(sample["lowercase_positions"]), continuous_runs=len(sample["runs"]),
        chain_count=len(plan), min_chain_bases=min(lengths, default=0),
        max_chain_bases=max(lengths, default=0), workers=workers, per_gpu_batch=batch,
        requested_chain_bases=target_chain_bases,
        logical_rounds=math.ceil(len(plan) / (workers * batch)),
        has_lf=1 in sample["event_endings"], has_crlf=2 in sample["event_endings"],
        final_line_without_newline=bool(sample["event_endings"] and sample["event_endings"][-1] == 0),
    )
