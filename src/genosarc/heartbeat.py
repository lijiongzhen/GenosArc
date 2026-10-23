"""Atomic runtime heartbeats for supervised accelerator workers."""

from __future__ import annotations

import json
import os
import socket
import time
from pathlib import Path
from typing import Any


def write_worker_heartbeat(
    phase: str,
    event: str,
    worker_id: int,
    gpu_id: str,
    sequence: int,
    **details: Any,
) -> Path | None:
    """Write one worker's latest state without changing the archive format."""

    root_value = os.environ.get("GENOSARC_HEARTBEAT_DIR")
    if not root_value:
        return None

    root = Path(root_value)
    root.mkdir(parents=True, exist_ok=True)
    target = root / f"worker_{worker_id:03d}.json"
    temporary = root / f".{target.name}.tmp.{os.getpid()}"
    payload = {
        "format": "genosarc-heartbeat-v1",
        "phase": phase,
        "event": event,
        "worker_id": worker_id,
        "gpu_id": str(gpu_id),
        "sequence": sequence,
        "pid": os.getpid(),
        "host": socket.gethostname(),
        "updated_epoch_ns": time.time_ns(),
        "updated_monotonic_ns": time.monotonic_ns(),
        "details": details,
    }
    temporary.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, target)
    return target
