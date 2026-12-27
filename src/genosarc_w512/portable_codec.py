#!/usr/bin/env python3
"""Configurable launch adapter; the frozen inference and coding loops are unchanged."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MARKER = "portable/portable_codec.py"


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("encode", "decode", "preflight"))
    parser.add_argument("--profile", choices=("genos12b", "genos10b"), required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--fasta", type=Path)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--per-gpu-batch", type=int, default=16)
    parser.add_argument("--gpu-ids", default="0")
    parser.add_argument("--device", choices=("cuda", "cpu"), default="cuda")
    parser.add_argument("--dtype", choices=("bf16", "fp32"), default="bf16")
    parser.add_argument("--max-input-bytes", type=int, default=4294967296)
    parser.add_argument("--progress-every-waves", type=int, default=10)
    parser.add_argument("--kv-window", type=int, choices=(512,), default=512)
    parser.add_argument("--block-size", type=int, choices=(512,), default=512)
    parser.add_argument("--warmup-bases", type=int, choices=(1024,), default=1024)
    parser.add_argument("--cdf-bits", type=int, choices=(12,), default=12)
    parser.add_argument("--temperature", type=float, choices=(1.0,), default=1.0)
    parser.add_argument("--cdf-tie-eps", type=float, choices=(0.0,), default=0.0)
    parser.add_argument("--side-compression", choices=("brotli_11",), default="brotli_11")
    parser.add_argument("--target-chain-bases", type=int, choices=(16384,), default=16384)
    parser.add_argument("--trust-remote-code", action="store_true")
    args = parser.parse_args()
    if min(args.workers, args.per_gpu_batch, args.max_input_bytes) <= 0:
        parser.error("workers, batch and size limit must be positive")
    if args.device == "cuda" and len(args.gpu_ids.split(",")) != args.workers:
        parser.error("worker count must equal the visible GPU count")
    if args.command == "decode" and not args.archive:
        parser.error("decode requires --archive")
    if args.command != "decode" and not args.fasta:
        parser.error("encode/preflight require --fasta")
    args.base_token_ids = None
    args.deterministic = args.strict_deterministic = args.check_runtime = False
    args.model, args.out_dir = args.model.resolve(), args.out_dir.resolve()
    return args


def main():
    args = parse_args()
    sys.path.insert(0, str(ROOT / "_vendor" / args.profile))
    import codec as portable

    engine = portable.engine
    def fingerprint():
        return {**portable.portable_fingerprint(), MARKER: engine.file_sha(Path(__file__))}
    engine.implementation_fingerprint = fingerprint
    args.out_dir.mkdir(parents=True, exist_ok=True)
    try:
        guarded = ("full_fasta.gfra1", "full_fasta.partial", "encode_summary.json", "input_inventory.json") \
            if args.command == "encode" else ("decoded.fa", "decoded.partial", "decode_summary.json")
        if args.command != "preflight" and any((args.out_dir / name).exists() for name in guarded):
            raise FileExistsError("codec output already exists")
        if args.command == "decode":
            metadata = portable.archive_header(args.archive)
            if MARKER not in metadata.get("implementation_fingerprint", {}):
                raise ValueError("portable entry cannot decode a manuscript-runtime archive")
            for key in ("workers", "per_gpu_batch", "gpu_ids", "device", "dtype"):
                if getattr(args, key) != metadata["codec"].get(key):
                    raise ValueError(f"decoder {key} must match the encoded archive")
        getattr(engine, args.command)(args)
    except Exception as exc:
        failure = args.out_dir / f"{args.command}_failure.json"
        if not failure.exists():
            failure.write_text(json.dumps(dict(status="failed", error=f"{type(exc).__name__}: {exc}"), indent=2) + "\n")
        raise


if __name__ == "__main__":
    main()
