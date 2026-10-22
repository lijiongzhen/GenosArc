#!/usr/bin/env python3
"""Run the proven 8-GPU codec with coordinate-contiguous batch waves."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Sequence


def option_value(name: str, default: str | None = None) -> str:
    try:
        return sys.argv[sys.argv.index(name) + 1]
    except (ValueError, IndexError) as exc:
        if default is not None:
            return default
        raise SystemExit(f"missing required option {name}") from exc


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def contiguous_wave_spans(item_count: int, workers: int, per_gpu_batch: int) -> list[tuple[int, int, int, int]]:
    """Return (superwave, worker, start, end) spans with a balanced tail."""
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


def contiguous_wave_shards(
    items: Sequence[Any], workers: int, per_gpu_batch: int
) -> list[list[Any]]:
    """Assign contiguous slices per superwave; never stripe blocks across GPUs."""
    if workers <= 0:
        raise ValueError("workers must be positive")
    groups: list[list[Any]] = [[] for _ in range(workers)]
    serial = []
    anchored = []
    serial_positions = []
    for position, item in enumerate(items):
        anchor = item.get("anchor") if isinstance(item, dict) else item[1]
        if anchor:
            anchored.append(item)
        else:
            serial.append(item)
            serial_positions.append(position)

    # The only anchor-free block is the chunk prologue. Keep it on worker 0.
    if serial_positions not in ([], [0]):
        raise RuntimeError(
            f"expected at most one anchor-free prologue at block 0, got {serial_positions}"
        )
    groups[0].extend(serial)
    for _superwave, worker_id, start, end in contiguous_wave_spans(
        len(anchored), len(groups), per_gpu_batch
    ):
        groups[worker_id].extend(anchored[start:end])
    return groups


def main() -> int:
    from . import archive_codec
    from . import multigpu_codec as codec
    from .schema import validate_archive_metadata

    if "-h" in sys.argv or "--help" in sys.argv:
        return int(codec.main())

    per_gpu_batch = int(option_value("--per-gpu-batch", "320"))
    requested_workers = int(option_value("--workers", "8"))
    side_compression = option_value("--side-compression", "brotli_11")
    out_dir = Path(option_value("--out-dir"))
    deterministic = "--deterministic" in sys.argv and "--no-deterministic" not in sys.argv
    strict_deterministic = "--strict-deterministic" in sys.argv
    if per_gpu_batch <= 0 or requested_workers <= 0:
        raise SystemExit("--per-gpu-batch and --workers must be positive")
    frozen = {
        "--block-size": (int(option_value("--block-size", "4096")), 4096),
        "--anchor-len": (int(option_value("--anchor-len", "64")), 64),
        "--cdf-bits": (int(option_value("--cdf-bits", "12")), 12),
        "--temperature": (float(option_value("--temperature", "1.0")), 1.0),
        "--side-compression": (side_compression, "brotli_11"),
    }
    mismatches = [
        f"{name}={observed!r} (required {expected!r})"
        for name, (observed, expected) in frozen.items()
        if observed != expected
    ]
    if mismatches:
        raise SystemExit("speed-v1 profile mismatch: " + ", ".join(mismatches))

    codec.shard_round_robin = lambda items, workers: contiguous_wave_shards(
        items, workers, per_gpu_batch
    )

    def write_archive_with_schedule(path, metadata, blobs):
        codec = metadata.setdefault("codec", {})
        codec.update(
            {
                "scheduling": "contiguous-wave-v1",
                "wave_assignment": "coordinate-contiguous-slices-per-superwave",
                "tail_assignment": "balanced-contiguous-slices",
                "wave_batch_size": per_gpu_batch,
                "workers": requested_workers,
                "serial_prologue_blocks": min(int(metadata.get("block_count", 0)), 1),
                "deterministic": deterministic,
                "strict_deterministic": strict_deterministic,
            }
        )
        validate_archive_metadata(metadata)
        # The fixed V2B header drops extension keys. The legacy JSON-header
        # writer stores the same blobs while preserving scheduling metadata.
        archive_codec.write_archive(path, metadata, blobs)

    codec.write_archive_v2b = write_archive_with_schedule
    status = int(codec.main())
    if status != 0:
        return status

    summary_path = out_dir / "roundtrip_summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    block_count = int(summary["encode"]["block_count"])
    workers = int(summary["settings"]["workers"])
    if workers != requested_workers:
        raise RuntimeError(
            f"summary worker count {workers} != requested worker count {requested_workers}"
        )
    anchored_blocks = max(block_count - 1, 0)
    spans = contiguous_wave_spans(anchored_blocks, workers, per_gpu_batch)
    schedule = {
        "version": 1,
        "scheduling": "contiguous-wave-v1",
        "implementation": "genosarc",
        "per_gpu_batch": per_gpu_batch,
        "workers": workers,
        "deterministic": deterministic,
        "strict_deterministic": strict_deterministic,
        "serial_prologue_blocks": min(block_count, 1),
        "anchored_blocks": anchored_blocks,
        "anchored_waves": len(spans),
        "superwaves": max((span[0] for span in spans), default=-1) + 1,
        "worker_assignment": "coordinate-contiguous slices per superwave",
        "tail_assignment": "balanced contiguous slices across workers",
        "row_assignment": "increasing block id within each wave",
    }
    summary["settings"]["scheduling"] = schedule["scheduling"]
    summary["settings"]["access_schedule"] = schedule
    summary["settings"]["deterministic"] = deterministic
    summary["settings"]["strict_deterministic"] = strict_deterministic
    summary["settings"]["side_compression"] = side_compression
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")

    archive = Path(summary["encode"]["archive"])
    persisted_metadata, _ = archive_codec.read_archive(archive)
    persisted_codec = persisted_metadata.get("codec", {})
    if persisted_codec.get("scheduling") != "contiguous-wave-v1":
        raise RuntimeError("archive did not persist contiguous-wave scheduling metadata")
    if int(persisted_codec.get("wave_batch_size", -1)) != per_gpu_batch:
        raise RuntimeError("archive did not persist the requested wave batch size")
    if int(persisted_codec.get("workers", -1)) != requested_workers:
        raise RuntimeError("archive did not persist the requested worker count")
    if int(persisted_codec.get("serial_prologue_blocks", -1)) != min(block_count, 1):
        raise RuntimeError("archive did not persist the expected serial prologue count")
    schedule["archive"] = str(archive)
    schedule["archive_sha256"] = sha256_file(archive)
    schedule_path = out_dir / "execution_schedule.json"
    schedule_path.write_text(json.dumps(schedule, indent=2, sort_keys=True), encoding="utf-8")
    print(f"[CONTIGUOUS_SCHEDULE] {schedule_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
