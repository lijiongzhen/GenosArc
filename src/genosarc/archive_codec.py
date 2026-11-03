#!/usr/bin/env python3
"""Archive, range-coding, and compatibility primitives for GenosArc.

The publication path groups anchored blocks into contiguous decode waves. This
module retains low-level block and legacy-container helpers used by that path.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import multiprocessing as mp
import os
import struct
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from .fasta_codec import (  # noqa: E402
    read_fasta_sample,
    read_legacy_fasta_sample,
    reconstruct_full_fasta,
)
from .range_codec import (  # noqa: E402
    ArithmeticDecoder,
    ArithmeticEncoder,
    KvStepper,
    compress_blob,
    decode_symbol,
    decompress_blob,
    encode_symbol,
    load_codec_model,
    release_model,
    setup_deterministic,
    sha256_hex,
    side_sample_from_streams,
    symbol_cdf_from_logits,
)


MAGIC = b"GFARC_BLOCK_V1\n"
MAGIC_V2 = b"GFARC_BLOCK_V2\n"
MAGIC_V2B = b"GFARC_BLOCK_V2B\n"
SYMBOL_TO_BASE = "ACGT"
BASE_TO_SYMBOL = {base: idx for idx, base in enumerate(SYMBOL_TO_BASE)}
UINT64_NONE = (1 << 64) - 1

BLOB_NAMES = [
    "block_ranges",
    "packed_anchors",
    "block_index",
    "headers",
    "header_lengths",
    "event_types",
    "event_lengths",
    "n_position_deltas",
    "other_position_deltas",
    "other_chars",
    "lowercase_position_deltas",
    "block_index_compact",
    "cdf_overrides",
]
BLOB_NAME_TO_ID = {name: idx for idx, name in enumerate(BLOB_NAMES)}
COMPRESSION_METHODS = [
    "raw",
    "brotli_11",
    "zstd_19",
    "zlib9",
    "gzip9",
    "bz2_9",
    "lzma_9",
]
COMPRESSION_METHOD_TO_ID = {name: idx for idx, name in enumerate(COMPRESSION_METHODS)}


@dataclass
class BlobMeta:
    name: str
    method: str
    raw_bytes: int
    stored_bytes: int
    raw_sha256: str
    stored_sha256: str


@dataclass
class BlockMeta:
    index: int
    acgt_start: int
    payload_len: int
    anchor_bases: int
    anchor_offset: int
    anchor_bytes: int
    range_offset: int
    range_bytes: int
    first_symbol: int
    encoded_symbols: int
    payload_sha256: str


@dataclass
class CodecStats:
    acgt_bases: int
    predicted_bases: int
    blocks: int
    elapsed_sec: float
    acgt_bases_per_sec: float
    predicted_bases_per_sec: float
    float_nll_bits_per_predicted_base: float
    quantized_nll_bits_per_predicted_base: float
    mean_true_probability: float


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Block/anchor Genos FASTA codec.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    def add_common(sub):
        sub.add_argument("--model", required=True)
        sub.add_argument("--device", default="cuda", choices=["cuda", "cpu"])
        sub.add_argument("--dtype", default="bf16", choices=["auto", "bf16", "fp16", "fp32"])
        sub.add_argument("--trust-remote-code", action="store_true")
        sub.add_argument("--base-token-ids", default=None)
        sub.add_argument("--deterministic", action=argparse.BooleanOptionalAction, default=False)
        sub.add_argument("--strict-deterministic", action="store_true")
        sub.add_argument("--progress-every-blocks", type=int, default=1)
        sub.add_argument(
            "--cdf-tie-eps",
            type=float,
            default=0.0,
            help="Optional remainder bucketing tolerance for stable CDF count allocation.",
        )

    def add_encode_mode(sub):
        sub.add_argument(
            "--encode-mode",
            default="step",
            choices=["step", "teacher-forced"],
            help="step preserves the decoder-style single-token path; teacher-forced batches known payload tokens.",
        )
        sub.add_argument(
            "--encode-chunk-size",
            type=int,
            default=4096,
            help="payload-token chunk size for teacher-forced encode.",
        )

    enc = subparsers.add_parser("encode")
    add_common(enc)
    add_encode_mode(enc)
    enc.add_argument("--fasta", required=True)
    enc.add_argument("--archive", required=True)
    enc.add_argument("--max-sequence-chars", type=int, default=100_000)
    enc.add_argument("--block-size", type=int, default=4096)
    enc.add_argument("--anchor-len", type=int, default=64)
    enc.add_argument("--cdf-bits", type=int, default=12)
    enc.add_argument("--temperature", type=float, default=1.0)
    enc.add_argument("--side-compression", default="brotli_11")

    dec = subparsers.add_parser("decode")
    add_common(dec)
    dec.add_argument("--archive", required=True)
    dec.add_argument("--out-fasta", default=None)
    dec.add_argument("--decode-workers", type=int, default=1)
    dec.add_argument("--decode-gpus", default="0")

    rt = subparsers.add_parser("roundtrip")
    add_common(rt)
    add_encode_mode(rt)
    rt.add_argument("--fasta", required=True)
    rt.add_argument("--out-dir", required=True)
    rt.add_argument("--max-sequence-chars", type=int, default=100_000)
    rt.add_argument("--block-size", type=int, default=4096)
    rt.add_argument("--anchor-len", type=int, default=64)
    rt.add_argument("--cdf-bits", type=int, default=12)
    rt.add_argument("--temperature", type=float, default=1.0)
    rt.add_argument("--side-compression", default="brotli_11")
    rt.add_argument("--decode-workers", type=int, default=1)
    rt.add_argument("--decode-gpus", default="0")

    repack = subparsers.add_parser("repack-v2b")
    repack.add_argument("--input-archive", required=True)
    repack.add_argument("--output-archive", required=True)
    repack.add_argument("--block-index-compression", default="brotli_11")

    check = subparsers.add_parser("check-teacher-cdf")
    add_common(check)
    check.add_argument("--fasta", required=True)
    check.add_argument("--out-json", required=True)
    check.add_argument("--max-sequence-chars-list", default="1000,4000,10000")
    check.add_argument("--anchor-lens", default="64,128")
    check.add_argument("--teacher-chunk-sizes", default="256,1024,4096")
    check.add_argument("--block-size", type=int, default=4096)
    check.add_argument("--cdf-bits", type=int, default=12)
    check.add_argument("--temperature", type=float, default=1.0)
    check.add_argument("--max-mismatch-details", type=int, default=5)
    return parser.parse_args()


def pack_acgt(seq: bytes) -> bytes:
    out = bytearray()
    current = 0
    nbits = 0
    for raw in seq:
        current = (current << 2) | BASE_TO_SYMBOL[chr(raw)]
        nbits += 2
        if nbits == 8:
            out.append(current)
            current = 0
            nbits = 0
    if nbits:
        current <<= 8 - nbits
        out.append(current)
    return bytes(out)


def unpack_acgt(data: bytes, bases: int) -> bytes:
    out = bytearray()
    produced = 0
    for byte in data:
        for shift in (6, 4, 2, 0):
            if produced >= bases:
                return bytes(out)
            out.append(ord(SYMBOL_TO_BASE[(byte >> shift) & 0x03]))
            produced += 1
    if produced != bases:
        raise ValueError("packed ACGT stream ended early")
    return bytes(out)


def make_blob(name: str, data: bytes, method: str) -> Tuple[BlobMeta, bytes]:
    if method == "raw":
        payload = data
        actual = "raw"
    else:
        compressed = compress_blob(data, method)
        if len(compressed) < len(data):
            payload = compressed
            actual = method
        else:
            payload = data
            actual = "raw"
    return (
        BlobMeta(
            name=name,
            method=actual,
            raw_bytes=len(data),
            stored_bytes=len(payload),
            raw_sha256=sha256_hex(data),
            stored_sha256=sha256_hex(payload),
        ),
        payload,
    )


BLOCK_INDEX_STRUCT = struct.Struct("<QQHHQQBBH32sQ")
COMPACT_BLOCK_INDEX_STRUCT = struct.Struct("<IIB3s")


def encode_block_index(blocks: List[BlockMeta]) -> bytes:
    out = bytearray()
    for block in blocks:
        out.extend(
            BLOCK_INDEX_STRUCT.pack(
                int(block.acgt_start),
                int(block.payload_len),
                int(block.anchor_bases),
                int(block.anchor_bytes),
                int(block.anchor_offset),
                int(block.range_offset),
                int(block.first_symbol),
                0,
                0,
                bytes.fromhex(block.payload_sha256),
                int(block.range_bytes),
            )
        )
    return bytes(out)


def decode_block_index(data: bytes) -> List[Dict[str, object]]:
    if len(data) % BLOCK_INDEX_STRUCT.size:
        raise ValueError("block index blob has invalid length")
    blocks: List[Dict[str, object]] = []
    for index, offset in enumerate(range(0, len(data), BLOCK_INDEX_STRUCT.size)):
        (
            acgt_start,
            payload_len,
            anchor_bases,
            anchor_bytes,
            anchor_offset,
            range_offset,
            first_symbol,
            _flags,
            _reserved,
            payload_sha,
            range_bytes,
        ) = BLOCK_INDEX_STRUCT.unpack_from(data, offset)
        blocks.append(
            {
                "index": index,
                "acgt_start": acgt_start,
                "payload_len": payload_len,
                "anchor_bases": anchor_bases,
                "anchor_offset": anchor_offset,
                "anchor_bytes": anchor_bytes,
                "range_offset": range_offset,
                "range_bytes": range_bytes,
                "first_symbol": first_symbol,
                "encoded_symbols": payload_len if anchor_bases else max(payload_len - 1, 0),
                "payload_sha256": payload_sha.hex(),
            }
        )
    return blocks


def encode_compact_block_index(blocks: List[BlockMeta]) -> bytes:
    out = bytearray()
    for block in blocks:
        out.extend(
            COMPACT_BLOCK_INDEX_STRUCT.pack(
                int(block.payload_len),
                int(block.range_bytes),
                int(block.first_symbol),
                b"\x00\x00\x00",
            )
        )
    return bytes(out)


def decode_compact_block_index(
    data: bytes,
    block_size: int,
    anchor_len: int,
) -> List[Dict[str, object]]:
    if len(data) % COMPACT_BLOCK_INDEX_STRUCT.size:
        raise ValueError("compact block index blob has invalid length")
    blocks: List[Dict[str, object]] = []
    acgt_start = 0
    range_offset = 0
    anchor_offset = 0
    for index, offset in enumerate(range(0, len(data), COMPACT_BLOCK_INDEX_STRUCT.size)):
        payload_len, range_bytes, first_symbol, _reserved = (
            COMPACT_BLOCK_INDEX_STRUCT.unpack_from(data, offset)
        )
        anchor_bases = min(anchor_len, acgt_start)
        anchor_bytes = (anchor_bases + 3) // 4
        blocks.append(
            {
                "index": index,
                "acgt_start": acgt_start,
                "payload_len": payload_len,
                "anchor_bases": anchor_bases,
                "anchor_offset": anchor_offset,
                "anchor_bytes": anchor_bytes,
                "range_offset": range_offset,
                "range_bytes": range_bytes,
                "first_symbol": first_symbol,
                "encoded_symbols": payload_len if anchor_bases else max(payload_len - 1, 0),
                "payload_sha256": None,
            }
        )
        acgt_start += payload_len
        range_offset += range_bytes
        anchor_offset += anchor_bytes
    return blocks


def write_archive(path: Path, metadata: Dict[str, object], blobs: Dict[str, bytes]) -> None:
    version = int(metadata["version"])
    if version not in (1, 2):
        raise ValueError(f"unsupported JSON archive version: {version}")
    if version == 1 and "event_endings" in blobs:
        raise ValueError("byte-preserving line endings require archive v2")
    header = json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode("utf-8")
    with path.open("wb") as handle:
        handle.write(MAGIC_V2 if version == 2 else MAGIC)
        handle.write(struct.pack("<Q", len(header)))
        handle.write(header)
        for blob_meta in metadata["blobs"]:
            handle.write(blobs[blob_meta["name"]])


def binary_header_from_metadata(metadata: Dict[str, object]) -> bytes:
    codec = metadata["codec"]
    sample = metadata["sample"]
    max_sequence_chars = sample.get("max_sequence_chars")
    max_sequence_value = (
        UINT64_NONE if max_sequence_chars is None else int(max_sequence_chars)
    )
    header = bytearray()
    header.extend(
        struct.pack(
            "<HHHHddQQQQQQQQQQ",
            2,
            int(codec["block_size"]),
            int(codec["anchor_len"]),
            int(codec["cdf_bits"]),
            float(codec["temperature"]),
            float(codec.get("cdf_tie_eps", 0.0)),
            max_sequence_value,
            int(sample["total_sequence_chars"]),
            int(sample["acgt_bases"]),
            int(sample["n_bases"]),
            int(sample["other_bases"]),
            int(sample["lowercase_bases"]),
            int(sample["records"]),
            int(sample["seq_lines"]),
            int(metadata["block_count"]),
            int(metadata["encode_stats"]["predicted_bases"]),
        )
    )
    header.extend(bytes.fromhex(sample["original_sha256"]))
    header.extend(bytes.fromhex(sample["acgt_sha256"]))
    header.extend(bytes([len(metadata["blobs"])]))
    for blob_meta in metadata["blobs"]:
        name = blob_meta["name"]
        method = blob_meta["method"]
        if name not in BLOB_NAME_TO_ID:
            raise ValueError(f"unknown blob name for V2B header: {name}")
        if method not in COMPRESSION_METHOD_TO_ID:
            raise ValueError(f"unknown compression method for V2B header: {method}")
        header.extend(
            struct.pack(
                "<BBQQ",
                BLOB_NAME_TO_ID[name],
                COMPRESSION_METHOD_TO_ID[method],
                int(blob_meta["raw_bytes"]),
                int(blob_meta["stored_bytes"]),
            )
        )
        header.extend(bytes.fromhex(blob_meta["raw_sha256"]))
        header.extend(bytes.fromhex(blob_meta["stored_sha256"]))
    return bytes(header)


def metadata_from_binary_header(header: bytes) -> Dict[str, object]:
    offset = 0
    fixed_format = "<HHHHddQQQQQQQQQQ"
    fixed_size = struct.calcsize(fixed_format)
    (
        version,
        block_size,
        anchor_len,
        cdf_bits,
        temperature,
        cdf_tie_eps,
        max_sequence_chars,
        total_sequence_chars,
        acgt_bases,
        n_bases,
        other_bases,
        lowercase_bases,
        records,
        seq_lines,
        block_count,
        predicted_bases,
    ) = struct.unpack_from(fixed_format, header, offset)
    offset += fixed_size
    if version != 2:
        raise ValueError(f"unsupported block archive binary version: {version}")
    original_sha = header[offset : offset + 32].hex()
    offset += 32
    acgt_sha = header[offset : offset + 32].hex()
    offset += 32
    blob_count = header[offset]
    offset += 1
    blob_format = "<BBQQ"
    blob_fixed = struct.calcsize(blob_format)
    blobs = []
    for _ in range(blob_count):
        blob_id, method_id, raw_bytes, stored_bytes = struct.unpack_from(
            blob_format,
            header,
            offset,
        )
        offset += blob_fixed
        raw_sha = header[offset : offset + 32].hex()
        offset += 32
        stored_sha = header[offset : offset + 32].hex()
        offset += 32
        blobs.append(
            {
                "name": BLOB_NAMES[blob_id],
                "method": COMPRESSION_METHODS[method_id],
                "raw_bytes": raw_bytes,
                "stored_bytes": stored_bytes,
                "raw_sha256": raw_sha,
                "stored_sha256": stored_sha,
            }
        )
    if offset != len(header):
        raise ValueError("V2B header has trailing bytes")
    return {
        "format": "genos-fasta-block-anchor-prototype",
        "version": 2,
        "model_path": None,
        "codec": {
            "alphabet": "ACGT",
            "block_size": block_size,
            "anchor_len": anchor_len,
            "cdf_bits": cdf_bits,
            "temperature": temperature,
            "cdf_tie_eps": cdf_tie_eps,
            "side_compression": None,
        },
        "sample": {
            "max_sequence_chars": (
                None if max_sequence_chars == UINT64_NONE else max_sequence_chars
            ),
            "total_sequence_chars": total_sequence_chars,
            "acgt_bases": acgt_bases,
            "n_bases": n_bases,
            "other_bases": other_bases,
            "lowercase_bases": lowercase_bases,
            "records": records,
            "seq_lines": seq_lines,
            "original_sha256": original_sha,
            "acgt_sha256": acgt_sha,
        },
        "block_count": block_count,
        "blocks": [],
        "blobs": blobs,
        "encode_stats": {
            "predicted_bases": predicted_bases,
        },
    }


def write_archive_v2b(path: Path, metadata: Dict[str, object], blobs: Dict[str, bytes]) -> None:
    if "event_endings" in blobs:
        raise ValueError("legacy V2B cannot preserve line endings; use the v2 JSON writer")
    header = binary_header_from_metadata(metadata)
    with path.open("wb") as handle:
        handle.write(MAGIC_V2B)
        handle.write(struct.pack("<I", len(header)))
        handle.write(header)
        for blob_meta in metadata["blobs"]:
            handle.write(blobs[blob_meta["name"]])


def read_archive(path: Path) -> Tuple[Dict[str, object], Dict[str, bytes]]:
    with path.open("rb") as handle:
        magic = handle.read(len(MAGIC_V2B))
        if magic == MAGIC_V2B:
            header_len = struct.unpack("<I", handle.read(4))[0]
            metadata = metadata_from_binary_header(handle.read(header_len))
        elif magic.startswith((MAGIC, MAGIC_V2)):
            remainder = magic[len(MAGIC) :]
            header_len_bytes = remainder + handle.read(8 - len(remainder))
            header_len = struct.unpack("<Q", header_len_bytes)[0]
            metadata = json.loads(handle.read(header_len).decode("utf-8"))
            expected_version = 2 if magic.startswith(MAGIC_V2) else 1
            if (
                expected_version == 2 or metadata.get("format") == "genosarc-gfarcb"
            ) and int(metadata.get("version", 1)) != expected_version:
                raise ValueError("archive magic and metadata version disagree")
        else:
            raise ValueError(f"bad block archive magic: {magic!r}")
        blobs: Dict[str, bytes] = {}
        for blob_meta in metadata["blobs"]:
            payload = handle.read(int(blob_meta["stored_bytes"]))
            if sha256_hex(payload) != blob_meta["stored_sha256"]:
                raise ValueError(f"stored SHA mismatch for {blob_meta['name']}")
            blobs[blob_meta["name"]] = payload
        if handle.read(1):
            raise ValueError("archive has trailing bytes")
    return metadata, blobs


def warm_anchor(
    stepper: KvStepper,
    base_to_id: Dict[str, int],
    anchor: bytes,
):
    past = None
    logits = None
    for raw in anchor:
        logits, past = stepper.step(base_to_id[chr(raw)], past)
    return logits, past


def forward_token_ids(
    model,
    device: str,
    token_ids: Sequence[int],
    past_key_values=None,
):
    if not token_ids:
        raise ValueError("forward_token_ids needs at least one token")
    import torch

    input_ids = torch.tensor(
        [list(map(int, token_ids))],
        dtype=torch.long,
        device=device,
    )
    kwargs = {
        "input_ids": input_ids,
        "use_cache": True,
    }
    if past_key_values is not None:
        kwargs["past_key_values"] = past_key_values
    outputs = model(**kwargs)
    return outputs.logits[0, :, :], outputs.past_key_values


def payload_token_ids(payload: bytes, base_to_id: Dict[str, int], start: int, end: int) -> List[int]:
    return [base_to_id[chr(raw)] for raw in payload[start:end]]


def stable_cdf_from_logits(
    logits,
    alphabet_ids,
    temperature: float,
    cdf_bits: int,
    cdf_tie_eps: float = 0.0,
) -> Tuple[List[int], List[float]]:
    if cdf_tie_eps <= 0:
        return symbol_cdf_from_logits(logits, alphabet_ids, temperature, cdf_bits)
    total = 1 << cdf_bits
    values = logits.index_select(dim=-1, index=alphabet_ids).float().cpu().tolist()
    values = [float(value) / temperature for value in values]
    max_value = max(values)
    exp_values = [math.exp(value - max_value) for value in values]
    exp_total = sum(exp_values)
    probs = [value / exp_total for value in exp_values]
    scaled = [prob * float(total) for prob in probs]
    counts = [max(int(math.floor(value)), 1) for value in scaled]
    diff = total - sum(counts)
    remainders = [value - math.floor(value) for value in scaled]
    alphabet_size = len(counts)

    def stable_remainder_order() -> List[int]:
        ordered = sorted(range(alphabet_size), key=lambda idx: -remainders[idx])
        out: List[int] = []
        group: List[int] = []
        group_top = None
        for idx in ordered:
            if group_top is None or group_top - remainders[idx] <= cdf_tie_eps:
                group.append(idx)
                if group_top is None:
                    group_top = remainders[idx]
                continue
            out.extend(sorted(group))
            group = [idx]
            group_top = remainders[idx]
        if group:
            out.extend(sorted(group))
        return out

    if diff > 0:
        order = stable_remainder_order()
        for idx in range(diff):
            counts[order[idx % alphabet_size]] += 1
    elif diff < 0:
        order = sorted(range(alphabet_size), key=lambda idx: (-counts[idx], idx))
        need = -diff
        idx = 0
        while need:
            target = order[idx % alphabet_size]
            if counts[target] > 1:
                counts[target] -= 1
                need -= 1
            idx += 1

    return counts, probs


def encode_block(
    model,
    device: str,
    base_to_id: Dict[str, int],
    alphabet_ids,
    payload: bytes,
    anchor: bytes,
    cdf_bits: int,
    temperature: float,
    cdf_tie_eps: float = 0.0,
) -> Tuple[bytes, int, int, float, float, float]:
    total_freq = 1 << cdf_bits
    stepper = KvStepper(model, device, base_to_id.values())
    enc = ArithmeticEncoder()
    predicted = 0
    nll_float = 0.0
    nll_quantized = 0.0
    true_prob_sum = 0.0
    if not payload:
        return b"", 255, 0, 0.0, 0.0, 0.0

    logits, past = warm_anchor(stepper, base_to_id, anchor)
    if anchor:
        first_symbol = 255
        start_offset = 0
    else:
        first_symbol = BASE_TO_SYMBOL[chr(payload[0])]
        if len(payload) == 1:
            return b"", first_symbol, 0, 0.0, 0.0, 0.0
        logits, past = stepper.step(base_to_id[chr(payload[0])], None)
        start_offset = 1

    for offset in range(start_offset, len(payload)):
        symbol = BASE_TO_SYMBOL[chr(payload[offset])]
        counts, probs = stable_cdf_from_logits(
            logits,
            alphabet_ids,
            temperature,
            cdf_bits,
            cdf_tie_eps,
        )
        encode_symbol(enc, counts, symbol, total_freq)
        predicted += 1
        true_prob = max(probs[symbol], 1e-45)
        nll_float += -math.log2(true_prob)
        nll_quantized += -math.log2(counts[symbol] / total_freq)
        true_prob_sum += true_prob
        if offset < len(payload) - 1:
            logits, past = stepper.step(base_to_id[chr(payload[offset])], past)
    return enc.finish(), first_symbol, predicted, nll_float, nll_quantized, true_prob_sum


def encode_block_teacher_forced(
    model,
    device: str,
    base_to_id: Dict[str, int],
    alphabet_ids,
    payload: bytes,
    anchor: bytes,
    cdf_bits: int,
    temperature: float,
    chunk_size: int,
    cdf_tie_eps: float = 0.0,
) -> Tuple[bytes, int, int, float, float, float]:
    if chunk_size <= 0:
        raise ValueError("teacher-forced chunk size must be > 0")
    total_freq = 1 << cdf_bits
    stepper = KvStepper(model, device, base_to_id.values())
    enc = ArithmeticEncoder()
    predicted = 0
    nll_float = 0.0
    nll_quantized = 0.0
    true_prob_sum = 0.0
    if not payload:
        return b"", 255, 0, 0.0, 0.0, 0.0

    current_logits, past = warm_anchor(stepper, base_to_id, anchor)
    if anchor:
        first_symbol = 255
        start_offset = 0
    else:
        first_symbol = BASE_TO_SYMBOL[chr(payload[0])]
        if len(payload) == 1:
            return b"", first_symbol, 0, 0.0, 0.0, 0.0
        current_logits, past = stepper.step(base_to_id[chr(payload[0])], None)
        start_offset = 1

    offset = start_offset
    while offset < len(payload):
        end = min(len(payload), offset + chunk_size)
        logits_seq, past = forward_token_ids(
            model,
            device,
            payload_token_ids(payload, base_to_id, offset, end),
            past,
        )
        for rel, payload_offset in enumerate(range(offset, end)):
            logits = current_logits if rel == 0 else logits_seq[rel - 1]
            symbol = BASE_TO_SYMBOL[chr(payload[payload_offset])]
            counts, probs = stable_cdf_from_logits(
                logits,
                alphabet_ids,
                temperature,
                cdf_bits,
                cdf_tie_eps,
            )
            encode_symbol(enc, counts, symbol, total_freq)
            predicted += 1
            true_prob = max(probs[symbol], 1e-45)
            nll_float += -math.log2(true_prob)
            nll_quantized += -math.log2(counts[symbol] / total_freq)
            true_prob_sum += true_prob
        current_logits = logits_seq[end - offset - 1]
        offset = end
    return enc.finish(), first_symbol, predicted, nll_float, nll_quantized, true_prob_sum


def block_cdfs_step(
    model,
    device: str,
    base_to_id: Dict[str, int],
    alphabet_ids,
    payload: bytes,
    anchor: bytes,
    cdf_bits: int,
    temperature: float,
    cdf_tie_eps: float = 0.0,
) -> Tuple[List[Tuple[int, int, int, int]], List[Tuple[int, int]]]:
    stepper = KvStepper(model, device, base_to_id.values())
    cdfs: List[Tuple[int, int, int, int]] = []
    symbols: List[Tuple[int, int]] = []
    if not payload:
        return cdfs, symbols

    logits, past = warm_anchor(stepper, base_to_id, anchor)
    if anchor:
        start_offset = 0
    else:
        if len(payload) == 1:
            return cdfs, symbols
        logits, past = stepper.step(base_to_id[chr(payload[0])], None)
        start_offset = 1

    for offset in range(start_offset, len(payload)):
        symbol = BASE_TO_SYMBOL[chr(payload[offset])]
        counts, _ = stable_cdf_from_logits(
            logits,
            alphabet_ids,
            temperature,
            cdf_bits,
            cdf_tie_eps,
        )
        cdfs.append(tuple(counts))
        symbols.append((offset, symbol))
        if offset < len(payload) - 1:
            logits, past = stepper.step(base_to_id[chr(payload[offset])], past)
    return cdfs, symbols


def block_cdfs_teacher_forced(
    model,
    device: str,
    base_to_id: Dict[str, int],
    alphabet_ids,
    payload: bytes,
    anchor: bytes,
    cdf_bits: int,
    temperature: float,
    chunk_size: int,
    cdf_tie_eps: float = 0.0,
) -> Tuple[List[Tuple[int, int, int, int]], List[Tuple[int, int]]]:
    if chunk_size <= 0:
        raise ValueError("teacher-forced chunk size must be > 0")
    stepper = KvStepper(model, device, base_to_id.values())
    cdfs: List[Tuple[int, int, int, int]] = []
    symbols: List[Tuple[int, int]] = []
    if not payload:
        return cdfs, symbols

    current_logits, past = warm_anchor(stepper, base_to_id, anchor)
    if anchor:
        start_offset = 0
    else:
        if len(payload) == 1:
            return cdfs, symbols
        current_logits, past = stepper.step(base_to_id[chr(payload[0])], None)
        start_offset = 1

    offset = start_offset
    while offset < len(payload):
        end = min(len(payload), offset + chunk_size)
        logits_seq, past = forward_token_ids(
            model,
            device,
            payload_token_ids(payload, base_to_id, offset, end),
            past,
        )
        for rel, payload_offset in enumerate(range(offset, end)):
            logits = current_logits if rel == 0 else logits_seq[rel - 1]
            symbol = BASE_TO_SYMBOL[chr(payload[payload_offset])]
            counts, _ = stable_cdf_from_logits(
                logits,
                alphabet_ids,
                temperature,
                cdf_bits,
                cdf_tie_eps,
            )
            cdfs.append(tuple(counts))
            symbols.append((payload_offset, symbol))
        current_logits = logits_seq[end - offset - 1]
        offset = end
    return cdfs, symbols


def decode_block(
    model,
    device: str,
    base_to_id: Dict[str, int],
    alphabet_ids,
    range_bytes: bytes,
    payload_len: int,
    anchor: bytes,
    first_symbol: int,
    cdf_bits: int,
    temperature: float,
    cdf_tie_eps: float = 0.0,
) -> Tuple[bytes, int, float]:
    total_freq = 1 << cdf_bits
    stepper = KvStepper(model, device, base_to_id.values())
    dec = ArithmeticDecoder(range_bytes)
    out = bytearray()
    predicted = 0
    nll_quantized = 0.0
    if payload_len == 0:
        return b"", 0, 0.0

    logits, past = warm_anchor(stepper, base_to_id, anchor)
    if anchor:
        start_offset = 0
    else:
        if first_symbol > 3:
            raise ValueError("first block without anchor needs a raw first symbol")
        first_base = SYMBOL_TO_BASE[first_symbol]
        out.append(ord(first_base))
        if payload_len == 1:
            return bytes(out), 0, 0.0
        logits, past = stepper.step(base_to_id[first_base], None)
        start_offset = 1

    for offset in range(start_offset, payload_len):
        counts, _ = stable_cdf_from_logits(
            logits,
            alphabet_ids,
            temperature,
            cdf_bits,
            cdf_tie_eps,
        )
        symbol = decode_symbol(dec, counts, total_freq)
        base = SYMBOL_TO_BASE[symbol]
        out.append(ord(base))
        predicted += 1
        nll_quantized += -math.log2(counts[symbol] / total_freq)
        if offset < payload_len - 1:
            logits, past = stepper.step(base_to_id[base], past)
    return bytes(out), predicted, nll_quantized


def load_raw_blobs(metadata: Dict[str, object], stored: Dict[str, bytes]) -> Dict[str, bytes]:
    raw: Dict[str, bytes] = {}
    for blob_meta in metadata["blobs"]:
        payload = stored[blob_meta["name"]]
        data = decompress_blob(payload, blob_meta["method"])
        if sha256_hex(data) != blob_meta["raw_sha256"]:
            raise ValueError(f"raw SHA mismatch for {blob_meta['name']}")
        raw[blob_meta["name"]] = data
    return raw


def encode_archive(args: argparse.Namespace) -> Dict[str, object]:
    start_total = time.time()
    archive = Path(args.archive)
    archive.parent.mkdir(parents=True, exist_ok=True)
    sample = read_legacy_fasta_sample(Path(args.fasta), args.max_sequence_chars)
    acgt = sample["acgt"]
    print(
        "[READ] "
        f"total={sample['total_sequence_chars']} acgt={len(acgt)} "
        f"n={len(sample['n_positions'])} records={sample['records']}",
        flush=True,
    )

    model, _, base_to_id, alphabet_ids = load_codec_model(args)
    block_ranges = bytearray()
    packed_anchors = bytearray()
    blocks: List[BlockMeta] = []
    total_predicted = 0
    total_float_nll = 0.0
    total_quantized_nll = 0.0
    total_true_prob = 0.0
    encode_start = time.time()

    for index, start in enumerate(range(0, len(acgt), args.block_size)):
        payload = acgt[start : start + args.block_size]
        anchor_start = max(0, start - args.anchor_len)
        anchor = acgt[anchor_start:start]
        anchor_packed = pack_acgt(anchor)
        anchor_offset = len(packed_anchors)
        packed_anchors.extend(anchor_packed)
        range_offset = len(block_ranges)
        block_start = time.time()
        if args.encode_mode == "teacher-forced":
            (
                range_bytes,
                first_symbol,
                predicted,
                float_nll,
                quantized_nll,
                true_prob_sum,
            ) = encode_block_teacher_forced(
                model,
                args.device,
                base_to_id,
                alphabet_ids,
                payload,
                anchor,
                args.cdf_bits,
                args.temperature,
                args.encode_chunk_size,
                args.cdf_tie_eps,
            )
        else:
            (
                range_bytes,
                first_symbol,
                predicted,
                float_nll,
                quantized_nll,
                true_prob_sum,
            ) = encode_block(
                model,
                args.device,
                base_to_id,
                alphabet_ids,
                payload,
                anchor,
                args.cdf_bits,
                args.temperature,
                args.cdf_tie_eps,
            )
        block_ranges.extend(range_bytes)
        total_predicted += predicted
        total_float_nll += float_nll
        total_quantized_nll += quantized_nll
        total_true_prob += true_prob_sum
        blocks.append(
            BlockMeta(
                index=index,
                acgt_start=start,
                payload_len=len(payload),
                anchor_bases=len(anchor),
                anchor_offset=anchor_offset,
                anchor_bytes=len(anchor_packed),
                range_offset=range_offset,
                range_bytes=len(range_bytes),
                first_symbol=first_symbol,
                encoded_symbols=predicted,
                payload_sha256=hashlib.sha256(payload).hexdigest(),
            )
        )
        if (index + 1) % max(args.progress_every_blocks, 1) == 0:
            elapsed = time.time() - encode_start
            done = min(start + len(payload), len(acgt))
            print(
                "[BLOCK_ENCODE] "
                f"block={index + 1}/{math.ceil(len(acgt) / args.block_size)} "
                f"acgt={done}/{len(acgt)} predicted={total_predicted} "
                f"nll={total_float_nll / total_predicted if total_predicted else 0.0:.6f} "
                f"speed={done / elapsed:.1f} acgt/s "
                f"block_elapsed={time.time() - block_start:.1f}s "
                f"elapsed={elapsed:.1f}s",
                flush=True,
            )
    release_model(model, args.device)
    encode_elapsed = time.time() - encode_start

    block_index = encode_compact_block_index(blocks)
    blob_specs: List[Tuple[str, bytes, str]] = [
        ("block_ranges", bytes(block_ranges), "raw"),
        ("packed_anchors", bytes(packed_anchors), args.side_compression),
        ("block_index_compact", block_index, args.side_compression),
    ]
    for name, data in sample["side_streams"].items():
        blob_specs.append((name, data, args.side_compression))

    blobs: Dict[str, bytes] = {}
    blob_meta = []
    for name, data, method in blob_specs:
        meta, payload = make_blob(name, data, method)
        blobs[name] = payload
        blob_meta.append(asdict(meta))

    metadata: Dict[str, object] = {
        "format": "genos-fasta-block-anchor-prototype",
        "version": 1,
        "model_path": args.model,
        "codec": {
            "alphabet": "ACGT",
            "block_size": args.block_size,
            "anchor_len": args.anchor_len,
            "cdf_bits": args.cdf_bits,
            "temperature": args.temperature,
            "cdf_tie_eps": args.cdf_tie_eps,
            "side_compression": args.side_compression,
            "encode_mode": args.encode_mode,
            "encode_chunk_size": args.encode_chunk_size,
        },
        "sample": {
            "max_sequence_chars": args.max_sequence_chars,
            "total_sequence_chars": int(sample["total_sequence_chars"]),
            "acgt_bases": len(acgt),
            "n_bases": len(sample["n_positions"]),
            "other_bases": len(sample["other_positions"]),
            "lowercase_bases": len(sample["lowercase_positions"]),
            "records": int(sample["records"]),
            "seq_lines": int(sample["seq_lines"]),
            "original_sha256": sha256_hex(sample["original"]),
            "acgt_sha256": sha256_hex(acgt),
        },
        "block_count": len(blocks),
        "blocks": [],
        "blobs": blob_meta,
        "encode_stats": asdict(
            CodecStats(
                acgt_bases=len(acgt),
                predicted_bases=total_predicted,
                blocks=len(blocks),
                elapsed_sec=encode_elapsed,
                acgt_bases_per_sec=len(acgt) / encode_elapsed if encode_elapsed else 0.0,
                predicted_bases_per_sec=(
                    total_predicted / encode_elapsed if encode_elapsed else 0.0
                ),
                float_nll_bits_per_predicted_base=(
                    total_float_nll / total_predicted if total_predicted else 0.0
                ),
                quantized_nll_bits_per_predicted_base=(
                    total_quantized_nll / total_predicted if total_predicted else 0.0
                ),
                mean_true_probability=(
                    total_true_prob / total_predicted if total_predicted else 0.0
                ),
            )
        ),
    }
    archive_metadata = dict(metadata)
    write_archive_v2b(archive, archive_metadata, blobs)
    archive_bytes = archive.stat().st_size
    metadata["archive_bytes"] = archive_bytes
    metadata["archive_bits_per_total_base"] = (
        archive_bytes * 8 / int(sample["total_sequence_chars"])
        if int(sample["total_sequence_chars"])
        else 0.0
    )
    metadata["archive_bits_per_acgt_base"] = (
        archive_bytes * 8 / len(acgt) if acgt else 0.0
    )
    metadata["range_bytes"] = len(block_ranges)
    metadata["range_bits_per_acgt_base"] = (
        len(block_ranges) * 8 / len(acgt) if acgt else 0.0
    )
    metadata["packed_anchor_raw_bytes"] = len(packed_anchors)
    metadata["block_index_compact_raw_bytes"] = len(block_index)
    metadata["blocks"] = [asdict(block) for block in blocks]
    metadata["elapsed_total_sec"] = time.time() - start_total
    summary = archive.with_suffix(archive.suffix + ".encode_summary.json")
    summary.write_text(json.dumps(metadata, indent=2, sort_keys=True), encoding="utf-8")
    print(
        "[BLOCK_ENCODE_RESULT] "
        f"archive={archive_bytes} bytes "
        f"bits/total-base={metadata['archive_bits_per_total_base']:.6f} "
        f"range_bits/acgt-base={metadata['range_bits_per_acgt_base']:.6f} "
        f"summary={summary}",
        flush=True,
    )
    return metadata


def raw_side_sample(
    raw: Dict[str, bytes], total_sequence_chars: int, *, version: int = 1
) -> Dict[str, object]:
    if version == 2 and "event_endings" not in raw:
        raise ValueError("archive v2 is missing the event_endings layout stream")
    side = side_sample_from_streams(
        {
            "headers": raw["headers"],
            "header_lengths": raw["header_lengths"],
            "event_types": raw["event_types"],
            "event_lengths": raw["event_lengths"],
            "n_position_deltas": raw["n_position_deltas"],
            "other_position_deltas": raw["other_position_deltas"],
            "other_chars": raw["other_chars"],
            "lowercase_position_deltas": raw["lowercase_position_deltas"],
        },
        total_sequence_chars,
    )
    return {
        "total_sequence_chars": total_sequence_chars,
        "headers": raw["headers"],
        "header_lengths_values": side["header_lengths_values"],
        "event_types": raw["event_types"],
        "event_lengths_values": side["event_lengths_values"],
        "n_positions": side["n_positions"],
        "other_positions": side["other_positions"],
        "other_chars": raw["other_chars"],
        "lowercase_positions": side["lowercase_positions"],
        **({"event_endings": raw["event_endings"]} if "event_endings" in raw else {}),
    }


def build_block_tasks(metadata: Dict[str, object], raw: Dict[str, bytes]):
    tasks = []
    ranges = raw["block_ranges"]
    anchors = raw["packed_anchors"]
    for block in metadata["blocks"]:
        anchor = unpack_acgt(
            anchors[
                int(block["anchor_offset"]) : int(block["anchor_offset"])
                + int(block["anchor_bytes"])
            ],
            int(block["anchor_bases"]),
        )
        range_bytes = ranges[
            int(block["range_offset"]) : int(block["range_offset"])
            + int(block["range_bytes"])
        ]
        tasks.append((block, anchor, range_bytes))
    return tasks


def decode_tasks_serial(args, metadata, tasks) -> Tuple[List[Tuple[int, bytes]], CodecStats]:
    start = time.time()
    model, _, base_to_id, alphabet_ids = load_codec_model(args)
    payloads: List[Tuple[int, bytes]] = []
    total_predicted = 0
    total_quantized_nll = 0.0
    total_acgt = 0
    for idx, (block, anchor, range_bytes) in enumerate(tasks):
        block_start = time.time()
        payload, predicted, quantized_nll = decode_block(
            model,
            args.device,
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
        if block.get("payload_sha256") and hashlib.sha256(payload).hexdigest() != block["payload_sha256"]:
            raise ValueError(f"payload SHA mismatch for block {block['index']}")
        payloads.append((int(block["index"]), payload))
        total_acgt += len(payload)
        total_predicted += predicted
        total_quantized_nll += quantized_nll
        if (idx + 1) % max(args.progress_every_blocks, 1) == 0:
            elapsed = time.time() - start
            print(
                "[BLOCK_DECODE] "
                f"block={idx + 1}/{len(tasks)} acgt={total_acgt} "
                f"predicted={total_predicted} "
                f"nll={total_quantized_nll / total_predicted if total_predicted else 0.0:.6f} "
                f"speed={total_acgt / elapsed:.1f} acgt/s "
                f"block_elapsed={time.time() - block_start:.1f}s "
                f"elapsed={elapsed:.1f}s",
                flush=True,
            )
    release_model(model, args.device)
    elapsed = time.time() - start
    return payloads, CodecStats(
        acgt_bases=total_acgt,
        predicted_bases=total_predicted,
        blocks=len(tasks),
        elapsed_sec=elapsed,
        acgt_bases_per_sec=total_acgt / elapsed if elapsed else 0.0,
        predicted_bases_per_sec=total_predicted / elapsed if elapsed else 0.0,
        float_nll_bits_per_predicted_base=0.0,
        quantized_nll_bits_per_predicted_base=(
            total_quantized_nll / total_predicted if total_predicted else 0.0
        ),
        mean_true_probability=0.0,
    )


def worker_decode_group(payload):
    worker_id, gpu_id, args_dict, metadata, tasks = payload
    if args_dict["device"] == "cuda":
        os.environ["CUDA_VISIBLE_DEVICES"] = str(gpu_id)
    args = SimpleNamespace(**args_dict)
    setup_deterministic(args.deterministic, args.strict_deterministic)
    model, _, base_to_id, alphabet_ids = load_codec_model(args)
    out = []
    total_predicted = 0
    total_quantized_nll = 0.0
    total_acgt = 0
    start = time.time()
    for block, anchor, range_bytes in tasks:
        payload_bytes, predicted, quantized_nll = decode_block(
            model,
            args.device,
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
        if block.get("payload_sha256") and hashlib.sha256(payload_bytes).hexdigest() != block["payload_sha256"]:
            raise ValueError(f"payload SHA mismatch for block {block['index']}")
        out.append((int(block["index"]), payload_bytes))
        total_acgt += len(payload_bytes)
        total_predicted += predicted
        total_quantized_nll += quantized_nll
    release_model(model, args.device)
    elapsed = time.time() - start
    return {
        "worker_id": worker_id,
        "gpu_id": gpu_id,
        "payloads": out,
        "stats": {
            "acgt_bases": total_acgt,
            "predicted_bases": total_predicted,
            "blocks": len(tasks),
            "elapsed_sec": elapsed,
            "acgt_bases_per_sec": total_acgt / elapsed if elapsed else 0.0,
            "quantized_nll_bits_per_predicted_base": (
                total_quantized_nll / total_predicted if total_predicted else 0.0
            ),
        },
    }


def decode_tasks_parallel(args, metadata, tasks):
    workers = max(1, args.decode_workers)
    gpu_ids = [item.strip() for item in args.decode_gpus.split(",") if item.strip()] or ["0"]
    groups = [[] for _ in range(workers)]
    for i, task in enumerate(tasks):
        groups[i % workers].append(task)
    args_dict = {
        "model": args.model,
        "device": args.device,
        "dtype": args.dtype,
        "trust_remote_code": args.trust_remote_code,
        "base_token_ids": args.base_token_ids,
        "alphabet": "ACGT",
        "deterministic": args.deterministic,
        "strict_deterministic": args.strict_deterministic,
    }
    jobs = [
        (i, gpu_ids[i % len(gpu_ids)], args_dict, metadata, group)
        for i, group in enumerate(groups)
        if group
    ]
    if not jobs:
        return [], CodecStats(
            acgt_bases=0,
            predicted_bases=0,
            blocks=0,
            elapsed_sec=0.0,
            acgt_bases_per_sec=0.0,
            predicted_bases_per_sec=0.0,
            float_nll_bits_per_predicted_base=0.0,
            quantized_nll_bits_per_predicted_base=0.0,
            mean_true_probability=0.0,
        ), []
    print(
        "[BLOCK_DECODE_PARALLEL] "
        f"workers={len(jobs)} gpus={','.join(gpu_ids)} blocks={len(tasks)}",
        flush=True,
    )
    start = time.time()
    ctx = mp.get_context("spawn")
    with ctx.Pool(processes=len(jobs)) as pool:
        results = pool.map(worker_decode_group, jobs)
    elapsed = time.time() - start
    payloads = []
    total_acgt = 0
    total_predicted = 0
    weighted_nll = 0.0
    worker_stats = []
    for result in results:
        payloads.extend(result["payloads"])
        stats = result["stats"]
        worker_stats.append(stats | {"worker_id": result["worker_id"], "gpu_id": result["gpu_id"]})
        total_acgt += stats["acgt_bases"]
        total_predicted += stats["predicted_bases"]
        weighted_nll += (
            stats["quantized_nll_bits_per_predicted_base"] * stats["predicted_bases"]
        )
        print(
            "[BLOCK_DECODE_WORKER] "
            f"id={result['worker_id']} gpu={result['gpu_id']} "
            f"blocks={stats['blocks']} acgt={stats['acgt_bases']} "
            f"speed={stats['acgt_bases_per_sec']:.1f} acgt/s "
            f"elapsed={stats['elapsed_sec']:.1f}s",
            flush=True,
        )
    stats = CodecStats(
        acgt_bases=total_acgt,
        predicted_bases=total_predicted,
        blocks=len(tasks),
        elapsed_sec=elapsed,
        acgt_bases_per_sec=total_acgt / elapsed if elapsed else 0.0,
        predicted_bases_per_sec=total_predicted / elapsed if elapsed else 0.0,
        float_nll_bits_per_predicted_base=0.0,
        quantized_nll_bits_per_predicted_base=(
            weighted_nll / total_predicted if total_predicted else 0.0
        ),
        mean_true_probability=0.0,
    )
    return payloads, stats, worker_stats


def parse_int_list(value: str) -> List[int]:
    out = []
    for item in value.split(","):
        item = item.strip()
        if not item:
            continue
        out.append(int(item))
    if not out:
        raise ValueError("integer list cannot be empty")
    return out


def compare_teacher_cdfs(args: argparse.Namespace) -> Dict[str, object]:
    sample_sizes = parse_int_list(args.max_sequence_chars_list)
    anchor_lens = parse_int_list(args.anchor_lens)
    teacher_chunk_sizes = parse_int_list(args.teacher_chunk_sizes)
    model, _, base_to_id, alphabet_ids = load_codec_model(args)
    rows = []
    start_total = time.time()
    try:
        for max_sequence_chars in sample_sizes:
            sample = read_fasta_sample(Path(args.fasta), max_sequence_chars)
            acgt = sample["acgt"]
            for anchor_len in anchor_lens:
                step_blocks = []
                step_start = time.time()
                for block_index, block_start in enumerate(
                    range(0, len(acgt), args.block_size)
                ):
                    payload = acgt[block_start : block_start + args.block_size]
                    anchor_start = max(0, block_start - anchor_len)
                    anchor = acgt[anchor_start:block_start]
                    step_cdfs, step_symbols = block_cdfs_step(
                        model,
                        args.device,
                        base_to_id,
                        alphabet_ids,
                        payload,
                        anchor,
                        args.cdf_bits,
                        args.temperature,
                        args.cdf_tie_eps,
                    )
                    step_blocks.append(
                        {
                            "block_index": block_index,
                            "block_start": block_start,
                            "payload": payload,
                            "anchor": anchor,
                            "step_cdfs": step_cdfs,
                            "step_symbols": step_symbols,
                        }
                    )
                step_elapsed = time.time() - step_start
                for teacher_chunk_size in teacher_chunk_sizes:
                    start = time.time()
                    checked_positions = 0
                    mismatch_count = 0
                    mismatch_details = []
                    for block_item in step_blocks:
                        block_index = int(block_item["block_index"])
                        block_start = int(block_item["block_start"])
                        payload = block_item["payload"]
                        anchor = block_item["anchor"]
                        step_cdfs = block_item["step_cdfs"]
                        step_symbols = block_item["step_symbols"]
                        teacher_cdfs, teacher_symbols = block_cdfs_teacher_forced(
                            model,
                            args.device,
                            base_to_id,
                            alphabet_ids,
                            payload,
                            anchor,
                            args.cdf_bits,
                            args.temperature,
                            teacher_chunk_size,
                            args.cdf_tie_eps,
                        )
                        if step_symbols != teacher_symbols:
                            raise ValueError(
                                "step and teacher-forced symbol offsets diverged "
                                f"at sample={max_sequence_chars} anchor={anchor_len} "
                                f"chunk={teacher_chunk_size} block={block_index}"
                            )
                        for idx, (step_counts, teacher_counts) in enumerate(
                            zip(step_cdfs, teacher_cdfs)
                        ):
                            checked_positions += 1
                            if step_counts == teacher_counts:
                                continue
                            mismatch_count += 1
                            if len(mismatch_details) < args.max_mismatch_details:
                                payload_offset, symbol = step_symbols[idx]
                                mismatch_details.append(
                                    {
                                        "block_index": block_index,
                                        "payload_offset": payload_offset,
                                        "global_acgt_offset": block_start
                                        + payload_offset,
                                        "symbol": SYMBOL_TO_BASE[symbol],
                                        "step_counts": list(step_counts),
                                        "teacher_counts": list(teacher_counts),
                                    }
                                )
                    elapsed = time.time() - start
                    row = {
                        "max_sequence_chars": max_sequence_chars,
                        "total_sequence_chars": int(sample["total_sequence_chars"]),
                        "acgt_bases": len(acgt),
                        "block_size": args.block_size,
                        "block_count": len(step_blocks),
                        "anchor_len": anchor_len,
                        "teacher_chunk_size": teacher_chunk_size,
                        "cdf_bits": args.cdf_bits,
                        "temperature": args.temperature,
                        "step_elapsed_sec_shared": step_elapsed,
                        "checked_positions": checked_positions,
                        "mismatch_count": mismatch_count,
                        "cdf_exact": mismatch_count == 0,
                        "elapsed_sec": elapsed,
                        "mismatch_details": mismatch_details,
                    }
                    rows.append(row)
                    print(
                        "[TEACHER_CDF_CHECK] "
                        f"sample={max_sequence_chars} acgt={len(acgt)} "
                        f"anchor={anchor_len} chunk={teacher_chunk_size} "
                        f"checked={checked_positions} mismatches={mismatch_count} "
                        f"elapsed={elapsed:.1f}s",
                        flush=True,
                    )
    finally:
        release_model(model, args.device)
    result = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "fasta": args.fasta,
        "model": args.model,
        "device": args.device,
        "dtype": args.dtype,
        "block_size": args.block_size,
        "cdf_bits": args.cdf_bits,
        "temperature": args.temperature,
        "all_cdf_exact": all(row["cdf_exact"] for row in rows),
        "rows": rows,
        "elapsed_total_sec": time.time() - start_total,
    }
    out_json = Path(args.out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
    print(
        "[TEACHER_CDF_CHECK_RESULT] "
        f"all_cdf_exact={result['all_cdf_exact']} "
        f"rows={len(rows)} out={out_json}",
        flush=True,
    )
    return result


def decode_archive(args: argparse.Namespace) -> Dict[str, object]:
    archive = Path(args.archive)
    metadata, stored = read_archive(archive)
    raw = load_raw_blobs(metadata, stored)
    if not metadata.get("blocks"):
        if "block_index_compact" in raw:
            metadata["blocks"] = decode_compact_block_index(
                raw["block_index_compact"],
                int(metadata["codec"]["block_size"]),
                int(metadata["codec"]["anchor_len"]),
            )
        elif "block_index" in raw:
            metadata["blocks"] = decode_block_index(raw["block_index"])
        else:
            raise ValueError("archive has no block metadata or block index blob")
    tasks = build_block_tasks(metadata, raw)
    start = time.time()
    if args.decode_workers > 1 and args.device == "cuda":
        payloads, stats, worker_stats = decode_tasks_parallel(args, metadata, tasks)
    else:
        payloads, stats = decode_tasks_serial(args, metadata, tasks)
        worker_stats = []
    payloads.sort(key=lambda item: item[0])
    acgt = b"".join(payload for _, payload in payloads)
    sample_meta = metadata["sample"]
    acgt_sha = sha256_hex(acgt)
    side_sample = raw_side_sample(raw, int(sample_meta["total_sequence_chars"]))
    restored = reconstruct_full_fasta(acgt, side_sample)
    restored_sha = sha256_hex(restored)
    out_fasta = Path(args.out_fasta) if args.out_fasta else None
    if out_fasta:
        out_fasta.parent.mkdir(parents=True, exist_ok=True)
        out_fasta.write_bytes(restored)
    result = {
        "archive": str(archive),
        "out_fasta": str(out_fasta) if out_fasta else None,
        "acgt_sha256": acgt_sha,
        "expected_acgt_sha256": sample_meta["acgt_sha256"],
        "restored_sha256": restored_sha,
        "expected_original_sha256": sample_meta["original_sha256"],
        "acgt_roundtrip_ok": acgt_sha == sample_meta["acgt_sha256"],
        "full_fasta_roundtrip_ok": restored_sha == sample_meta["original_sha256"],
        "decode_stats": asdict(stats),
        "worker_stats": worker_stats,
        "elapsed_total_sec": time.time() - start,
    }
    summary = archive.with_suffix(archive.suffix + ".decode_summary.json")
    summary.write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
    print(
        "[BLOCK_DECODE_RESULT] "
        f"acgt_roundtrip={result['acgt_roundtrip_ok']} "
        f"full_fasta_roundtrip={result['full_fasta_roundtrip_ok']} "
        f"speed={stats.acgt_bases_per_sec:.1f} acgt/s "
        f"elapsed={stats.elapsed_sec:.1f}s "
        f"summary={summary}",
        flush=True,
    )
    return result


def roundtrip(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    args.archive = str(out_dir / "sample.gfarcb")
    args.out_fasta = str(out_dir / "decoded.fa")
    encode_result = encode_archive(args)
    decode_result = decode_archive(args)
    summary = {
        "encode": encode_result,
        "decode": decode_result,
    }
    summary_path = out_dir / "block_anchor_roundtrip_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    print(f"[BLOCK_ROUNDTRIP] wrote {summary_path}", flush=True)
    return 0 if decode_result["full_fasta_roundtrip_ok"] else 1


def repack_v2b(args: argparse.Namespace) -> int:
    input_archive = Path(args.input_archive)
    output_archive = Path(args.output_archive)
    output_archive.parent.mkdir(parents=True, exist_ok=True)
    metadata, stored = read_archive(input_archive)
    raw = load_raw_blobs(metadata, stored)
    if not metadata.get("blocks"):
        if "block_index_compact" in raw:
            metadata["blocks"] = decode_compact_block_index(
                raw["block_index_compact"],
                int(metadata["codec"]["block_size"]),
                int(metadata["codec"]["anchor_len"]),
            )
        elif "block_index" in raw:
            metadata["blocks"] = decode_block_index(raw["block_index"])
        else:
            raise ValueError("input archive has no blocks or block index")
    blocks = [
        BlockMeta(
            index=int(block["index"]),
            acgt_start=int(block["acgt_start"]),
            payload_len=int(block["payload_len"]),
            anchor_bases=int(block["anchor_bases"]),
            anchor_offset=int(block["anchor_offset"]),
            anchor_bytes=int(block["anchor_bytes"]),
            range_offset=int(block["range_offset"]),
            range_bytes=int(block["range_bytes"]),
            first_symbol=int(block["first_symbol"]),
            encoded_symbols=int(block.get("encoded_symbols", 0)),
            payload_sha256=str(block["payload_sha256"]),
        )
        for block in metadata["blocks"]
    ]
    raw["block_index_compact"] = encode_compact_block_index(blocks)

    blob_order = [
        "block_ranges",
        "packed_anchors",
        "block_index_compact",
        "headers",
        "header_lengths",
        "event_types",
        "event_lengths",
        "n_position_deltas",
        "other_position_deltas",
        "other_chars",
        "lowercase_position_deltas",
    ]
    blobs: Dict[str, bytes] = {}
    blob_meta = []
    for name in blob_order:
        method = "raw" if name == "block_ranges" else args.block_index_compression
        meta, payload = make_blob(name, raw[name], method)
        blobs[name] = payload
        blob_meta.append(asdict(meta))

    v2_metadata = {
        "format": "genos-fasta-block-anchor-prototype",
        "version": 2,
        "model_path": metadata.get("model_path"),
        "codec": metadata["codec"],
        "sample": metadata["sample"],
        "block_count": len(blocks),
        "blocks": [],
        "blobs": blob_meta,
        "encode_stats": metadata.get(
            "encode_stats",
            {"predicted_bases": sum(block.encoded_symbols for block in blocks)},
        ),
    }
    write_archive_v2b(output_archive, v2_metadata, blobs)
    archive_bytes = output_archive.stat().st_size
    summary = dict(v2_metadata)
    summary["archive_bytes"] = archive_bytes
    summary["archive_bits_per_total_base"] = (
        archive_bytes * 8 / int(metadata["sample"]["total_sequence_chars"])
    )
    summary["archive_bits_per_acgt_base"] = (
        archive_bytes * 8 / int(metadata["sample"]["acgt_bases"])
    )
    summary["range_bytes"] = len(raw["block_ranges"])
    summary["range_bits_per_acgt_base"] = (
        len(raw["block_ranges"]) * 8 / int(metadata["sample"]["acgt_bases"])
    )
    summary["packed_anchor_raw_bytes"] = len(raw["packed_anchors"])
    summary["block_index_compact_raw_bytes"] = len(raw["block_index_compact"])
    summary["blocks"] = [asdict(block) for block in blocks]
    summary_path = output_archive.with_suffix(output_archive.suffix + ".repack_summary.json")
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    print(
        "[BLOCK_REPACK_V2B] "
        f"input={input_archive.stat().st_size} bytes "
        f"output={archive_bytes} bytes "
        f"bits/total-base={summary['archive_bits_per_total_base']:.6f} "
        f"summary={summary_path}",
        flush=True,
    )
    return 0


def main() -> int:
    args = parse_args()
    args.alphabet = "ACGT"
    if not hasattr(args, "deterministic"):
        args.deterministic = False
    if not hasattr(args, "strict_deterministic"):
        args.strict_deterministic = False
    setup_deterministic(args.deterministic, args.strict_deterministic)
    if getattr(args, "block_size", 1) <= 0:
        raise ValueError("--block-size must be > 0")
    if getattr(args, "anchor_len", 0) < 0:
        raise ValueError("--anchor-len must be >= 0")
    if getattr(args, "temperature", 1.0) <= 0:
        raise ValueError("--temperature must be > 0")
    if getattr(args, "encode_chunk_size", 1) <= 0:
        raise ValueError("--encode-chunk-size must be > 0")
    if args.command == "repack-v2b":
        return repack_v2b(args)
    if args.command == "check-teacher-cdf":
        result = compare_teacher_cdfs(args)
        return 0 if result["all_cdf_exact"] else 1
    if args.command == "encode":
        encode_archive(args)
        return 0
    if args.command == "decode":
        result = decode_archive(args)
        return 0 if result["full_fasta_roundtrip_ok"] else 1
    if args.command == "roundtrip":
        return roundtrip(args)
    raise ValueError(args.command)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("Interrupted", file=sys.stderr)
        raise SystemExit(130)
