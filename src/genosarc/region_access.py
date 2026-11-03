"""Restore exact FASTA-coordinate intervals by replaying complete access units."""

from __future__ import annotations

import argparse
import bisect
import gzip
import hashlib
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .archive_codec import (
    build_block_tasks,
    decode_block,
    decode_compact_block_index,
    load_raw_blobs,
    raw_side_sample,
    read_archive,
)
from .batched_codec import decode_anchored_wave
from .range_codec import load_codec_model, release_model, setup_deterministic
from .schema import validate_global_index


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(16 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_json(path: Path) -> dict[str, Any]:
    data = path.read_bytes()
    if path.suffix == ".gz":
        data = gzip.decompress(data)
    return json.loads(data)


def parse_region(value: str, coordinates: str) -> tuple[str, int, int]:
    try:
        contig, interval = value.rsplit(":", 1)
        left_text, right_text = interval.replace(",", "").split("-", 1)
        left, right = int(left_text), int(right_text)
    except (ValueError, TypeError) as exc:
        raise argparse.ArgumentTypeError(
            "region must have the form CONTIG:START-END"
        ) from exc
    if not contig:
        raise argparse.ArgumentTypeError("region contig is empty")
    if coordinates == "1-based-inclusive":
        if left < 1 or right < left:
            raise argparse.ArgumentTypeError("1-based coordinates require 1 <= START <= END")
        return contig, left - 1, right
    if left < 0 or right <= left:
        raise argparse.ArgumentTypeError("0-based coordinates require 0 <= START < END")
    return contig, left, right


def reconstruct_unit(decoded_acgt: bytes, side: dict[str, Any], unit: dict[str, Any]) -> bytes:
    start = int(unit["chunk_sequence_start0"])
    end = int(unit["chunk_sequence_end0"])
    out = bytearray(end - start)
    filled = bytearray(end - start)

    n_positions = side["n_positions"]
    n_left = int(unit.get("n_ordinal_start", bisect.bisect_left(n_positions, start)))
    n_right = int(unit.get("n_ordinal_end", bisect.bisect_left(n_positions, end)))
    for position in n_positions[n_left:n_right]:
        out[int(position) - start] = ord("N")
        filled[int(position) - start] = 1

    other_positions = side["other_positions"]
    other_chars = side["other_chars"]
    other_left = int(
        unit.get("other_ordinal_start", bisect.bisect_left(other_positions, start))
    )
    other_right = int(
        unit.get("other_ordinal_end", bisect.bisect_left(other_positions, end))
    )
    for ordinal in range(other_left, other_right):
        out[int(other_positions[ordinal]) - start] = other_chars[ordinal]
        filled[int(other_positions[ordinal]) - start] = 1

    acgt_offset = 0
    for position, value in enumerate(out):
        if not filled[position]:
            if acgt_offset >= len(decoded_acgt):
                raise RuntimeError("decoded ACGT stream ended before unit reconstruction")
            out[position] = decoded_acgt[acgt_offset]
            acgt_offset += 1
    if acgt_offset != len(decoded_acgt):
        raise RuntimeError(f"unit has {len(decoded_acgt) - acgt_offset} unused ACGT bases")

    lowercase = side["lowercase_positions"]
    for position in lowercase[
        bisect.bisect_left(lowercase, start) : bisect.bisect_left(lowercase, end)
    ]:
        local = int(position) - start
        if 65 <= out[local] <= 90:
            out[local] += 32
    return bytes(out)


class ArchiveBundleStore:
    def __init__(self, index_path: Path, index: dict[str, Any]):
        self.index_path = index_path
        self.index = index
        self.archive_rows = {int(row["chunk_id"]): row for row in index["archives"]}
        self.bundles: dict[int, dict[str, Any]] = {}

    def bundle(self, chunk_id: int) -> dict[str, Any]:
        if chunk_id in self.bundles:
            return self.bundles[chunk_id]
        row = self.archive_rows[chunk_id]
        archive = (self.index_path.parent / row["archive"]).resolve()
        if sha256_file(archive) != row["archive_sha256"]:
            raise ValueError(f"archive SHA256 mismatch: {archive}")
        metadata, stored = read_archive(archive)
        from .schema import validate_archive_metadata

        validate_archive_metadata(metadata)
        raw = load_raw_blobs(metadata, stored)
        if not metadata.get("blocks"):
            metadata["blocks"] = decode_compact_block_index(
                raw["block_index_compact"],
                int(metadata["codec"]["block_size"]),
                int(metadata["codec"]["anchor_len"]),
            )
        bundle = {
            "archive": archive,
            "metadata": metadata,
            "raw": raw,
            "tasks": build_block_tasks(metadata, raw),
            "side": raw_side_sample(
                raw, int(metadata["sample"]["total_sequence_chars"]),
                version=int(metadata["version"]),
            ),
        }
        self.bundles[chunk_id] = bundle
        return bundle


def decode_unit(
    bundle: dict[str, Any],
    unit: dict[str, Any],
    model_bundle: tuple[Any, Any, dict[str, int], Any],
    device: str,
) -> tuple[bytes, dict[str, Any]]:
    metadata = bundle["metadata"]
    tasks = bundle["tasks"]
    model, _tokenizer, base_to_id, alphabet_ids = model_bundle
    first = int(unit["first_block_id"])
    count = int(unit["block_count"])
    if device == "cuda":
        import torch

        torch.cuda.synchronize()
    started = time.perf_counter()
    if unit["kind"] == "side-only":
        payloads: list[tuple[int, bytes]] = []
    elif unit["kind"] == "serial-prologue":
        block, anchor, range_bytes = tasks[first]
        payload, _predicted, _nll = decode_block(
            model,
            device,
            base_to_id,
            alphabet_ids,
            range_bytes,
            int(block["payload_len"]),
            anchor,
            int(block["first_symbol"]),
            int(metadata["codec"]["cdf_bits"]),
            float(metadata["codec"]["temperature"]),
            float(metadata["codec"].get("cdf_tie_eps", 0.0)),
        )
        payloads = [(first, payload)]
    elif unit["kind"] == "anchored-wave":
        selected = tasks[first : first + count]
        if len(selected) != count:
            raise RuntimeError("access-unit task slice is incomplete")
        payloads, _stats = decode_anchored_wave(
            model,
            device,
            base_to_id,
            alphabet_ids,
            selected,
            int(metadata["codec"]["cdf_bits"]),
            float(metadata["codec"]["temperature"]),
            float(metadata["codec"].get("cdf_tie_eps", 0.0)),
        )
    else:
        raise RuntimeError(f"unsupported access-unit kind: {unit['kind']}")
    if device == "cuda":
        import torch

        torch.cuda.synchronize()
    elapsed = time.perf_counter() - started
    payloads.sort(key=lambda item: item[0])
    acgt = b"".join(payload for _block, payload in payloads)
    expected = int(unit["acgt_end"]) - int(unit["acgt_start"])
    if len(acgt) != expected:
        raise RuntimeError(f"decoded unit ACGT length {len(acgt)} != {expected}")
    sequence = reconstruct_unit(acgt, bundle["side"], unit)
    return sequence, {
        "global_unit_id": int(unit["global_unit_id"]),
        "chunk_id": int(unit["chunk_id"]),
        "kind": unit["kind"],
        "blocks": count,
        "decoded_acgt_bases": len(acgt),
        "decoded_reference_bases": len(sequence),
        "decode_elapsed_sec": elapsed,
    }


def write_fasta(path: Path, header: str, sequence: bytes, line_width: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        handle.write(b">" + header.encode("utf-8") + b"\n")
        for offset in range(0, len(sequence), line_width):
            handle.write(sequence[offset : offset + line_width] + b"\n")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Restore a coordinate interval by decoding complete contiguous-wave access units."
        )
    )
    parser.add_argument("--index", required=True, help="Global coordinate index JSON or JSON.GZ")
    parser.add_argument("--region", required=True, help="CONTIG:START-END")
    parser.add_argument(
        "--coordinates",
        choices=("1-based-inclusive", "0-based-half-open"),
        default="1-based-inclusive",
    )
    parser.add_argument("--model", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--report")
    parser.add_argument("--line-width", type=int, default=80)
    parser.add_argument("--device", choices=("cuda", "cpu"), default="cuda")
    parser.add_argument("--gpu-id", type=int, default=0)
    parser.add_argument("--dtype", choices=("auto", "bf16", "fp16", "fp32"), default="bf16")
    parser.add_argument("--trust-remote-code", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--base-token-ids")
    args = parser.parse_args()
    if args.line_width <= 0:
        raise SystemExit("--line-width must be positive")
    if args.device != "cuda" or args.dtype != "bf16" or not args.trust_remote_code:
        raise SystemExit(
            "GenosArc v1 region extraction requires CUDA-compatible execution, "
            "bf16, and trust-remote-code"
        )
    index_path = Path(args.index).resolve()
    index = load_json(index_path)
    validate_global_index(index)
    contig, start0, end0 = parse_region(args.region, args.coordinates)
    contig_rows = [row for row in index["contigs"] if row["name"] == contig]
    if not contig_rows:
        raise SystemExit(f"contig is absent from index: {contig}")
    contig_meta = contig_rows[0]
    if start0 < int(contig_meta["reference_start0"]) or end0 > int(
        contig_meta["reference_end0"]
    ):
        raise SystemExit(f"region lies outside indexed contig bounds: {args.region}")
    units = [
        row
        for row in index["entries"]
        if row["contig"] == contig
        and int(row["reference_start0"]) < end0
        and int(row["reference_end0"]) > start0
    ]
    units.sort(key=lambda row: int(row["reference_start0"]))
    if not units:
        raise SystemExit(f"no access unit overlaps {args.region}")

    if args.device == "cuda":
        import torch

        torch.cuda.set_device(args.gpu_id)
    setup_deterministic(True, True)
    model_args = SimpleNamespace(
        model=args.model,
        device=args.device,
        dtype=args.dtype,
        trust_remote_code=args.trust_remote_code,
        base_token_ids=args.base_token_ids,
        alphabet="ACGT",
    )
    store = ArchiveBundleStore(index_path, index)
    model_bundle = load_codec_model(model_args)
    started = time.perf_counter()
    pieces = []
    unit_stats = []
    cursor = start0
    try:
        for unit in units:
            sequence, stats = decode_unit(
                store.bundle(int(unit["chunk_id"])), unit, model_bundle, args.device
            )
            unit_start = int(unit["reference_start0"])
            unit_end = int(unit["reference_end0"])
            left = max(start0, unit_start)
            right = min(end0, unit_end)
            if left != cursor:
                raise RuntimeError(f"coordinate coverage gap at {contig}:{cursor}")
            pieces.append(sequence[left - unit_start : right - unit_start])
            cursor = right
            unit_stats.append(stats)
    finally:
        release_model(model_bundle[0], args.device)
    if cursor != end0:
        raise RuntimeError(f"decoded interval ends at {cursor}, expected {end0}")
    decoded = b"".join(pieces)
    if len(decoded) != end0 - start0:
        raise RuntimeError("decoded interval length mismatch")
    output = Path(args.output)
    canonical = f"{contig}:{start0 + 1}-{end0}"
    write_fasta(output, canonical, decoded, args.line_width)
    result = {
        "status": "ok",
        "operation": "extract-region",
        "region_1based_inclusive": canonical,
        "start0": start0,
        "end0": end0,
        "requested_bases": len(decoded),
        "decoded_reference_bases": sum(row["decoded_reference_bases"] for row in unit_stats),
        "access_amplification": sum(row["decoded_reference_bases"] for row in unit_stats)
        / len(decoded),
        "access_units": len(unit_stats),
        "sequence_sha256": sha256_bytes(decoded),
        "output": str(output),
        "elapsed_sec": time.perf_counter() - started,
        "units": unit_stats,
    }
    report = Path(args.report) if args.report else output.with_suffix(output.suffix + ".json")
    report.write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
