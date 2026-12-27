#!/usr/bin/env python3
"""Relocatable entry around the byte-identical validated FASTA/Rolling KV code."""
from __future__ import annotations

import json
import os
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.environ["ROLLING_RELEASE_ROOT"] = str(ROOT / "lib/rolling")
os.environ["GENOSARC_RC5_SOURCE"] = str(ROOT / "lib/rc5/src")
sys.path.insert(0, str(ROOT / "lib/frozen"))
import full_fasta_p4 as engine  # noqa: E402


def portable_fingerprint():
    paths = sorted((ROOT / "lib").rglob("*.py"))
    paths += [ROOT / "lib/frozen/run_muxi8_p4.sh"]
    paths += [ROOT / name for name in ("codec.py", "encode.sh", "decode.sh", "run_common.sh")]
    return {"bundle/" + path.relative_to(ROOT).as_posix(): engine.file_sha(path) for path in paths}


def archive_header(path):
    with path.open("rb") as handle:
        if handle.read(len(engine.MAGIC)) != engine.MAGIC:
            raise ValueError("not a full-FASTA Rolling Assigned archive")
        size = handle.read(8)
        if len(size) != 8:
            raise ValueError("truncated archive header")
        length = struct.unpack("<Q", size)[0]
        if not 0 < length <= min(path.stat().st_size, 32 * 1024 * 1024):
            raise ValueError("invalid archive header length")
        return json.loads(handle.read(length))


def legacy_fingerprint(recorded):
    # Historical archives keyed hashes by absolute path. Match every original
    # file, retaining all hashes while allowing the identical code to move.
    paths = list((ROOT / "lib/rolling/src").glob("*.py"))
    paths += list((ROOT / "lib/frozen").glob("*.py"))
    paths += [ROOT / "lib/frozen/run_muxi8_p4.sh"]
    paths += [ROOT / "lib/rc5/src/genosarc" / name for name in (
        "fasta_codec.py", "fasta_input.py", "probability_codec.py", "range_codec.py",
    )]
    by_name = {path.name: path for path in paths}
    names = [Path(key).name for key in recorded]
    if len(by_name) != len(paths) or len(set(names)) != len(names) or set(names) != set(by_name):
        raise ValueError("historical archive implementation file set differs from this bundle")
    return {key: engine.file_sha(by_name[Path(key).name]) for key in recorded}


def configure_fingerprint(archive=None):
    engine.implementation_fingerprint = portable_fingerprint
    if archive is None:
        return
    recorded = archive_header(archive).get("implementation_fingerprint")
    if not isinstance(recorded, dict) or not recorded:
        raise ValueError("archive has no implementation fingerprint")
    if all(Path(key).is_absolute() for key in recorded):
        engine.implementation_fingerprint = lambda: legacy_fingerprint(recorded)


def main():
    defaults = {
        "--model": os.environ.get("MODEL", "/mnt/genos100-new/peixunban/foolpepper/00.pretrained_models/Genos-1.2B"),
        "--per-gpu-batch": "4608",
        "--max-input-bytes": "4294967296",
    }
    for option, value in defaults.items():
        if not any(arg == option or arg.startswith(option + "=") for arg in sys.argv[1:]):
            sys.argv.extend((option, value))
    args = engine.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    try:
        if args.command == "decode":
            if any((args.out_dir / name).exists() for name in ("decoded.fa", "decoded.partial", "decode_summary.json")):
                raise FileExistsError("decode output exists; use a new output directory")
            configure_fingerprint(args.archive)
        else:
            if args.command == "encode" and any((args.out_dir / name).exists() for name in (
                engine.ARCHIVE_NAME, "full_fasta.partial", "encode_summary.json", "input_inventory.json",
            )):
                raise FileExistsError("encode output exists; use a new output directory")
            configure_fingerprint()
        getattr(engine, args.command)(args)
    except Exception as exc:
        failure = args.out_dir / f"{args.command}_failure.json"
        if not failure.exists():
            engine.write_json(failure, dict(status="failed", error=f"{type(exc).__name__}: {exc}"))
        raise


if __name__ == "__main__":
    main()
