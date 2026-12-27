#!/usr/bin/env python3
"""Streaming Genos FASTA archive codec prototype.

Unlike the earlier range probes, this decoder does not replay encoder-side CDFs.
It regenerates each ACGT CDF from Genos while decoding, using the decoded prefix
and the model KV cache. This is still a Python prototype, but it exercises the
same dependency structure required by a production decoder.
"""

from __future__ import annotations

import argparse
import bz2
import gzip
import hashlib
import json
import lzma
import math
import struct
import sys
import time
import zlib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from .fasta_codec import (  # noqa: E402
    deltas_from_positions,
    encode_varints,
    read_fasta_sample,
    reconstruct_full_fasta,
)
from .probability_codec import (  # noqa: E402
    ArithmeticDecoder,
    ArithmeticEncoder,
    infer_base_token_ids,
    load_model_and_tokenizer,
    model_sha_hint,
    parse_base_token_ids,
)


MAGIC_JSON = b"GFARC_STREAM_V1\n"
MAGIC_BINARY = b"GFARC_STREAM_V2B\n"

BLOB_NAMES = [
    "acgt_range",
    "first_symbols",
    "headers",
    "header_lengths",
    "event_types",
    "event_lengths",
    "n_position_deltas",
    "other_position_deltas",
    "other_chars",
    "lowercase_position_deltas",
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
COMPRESSION_METHOD_TO_ID = {
    name: idx for idx, name in enumerate(COMPRESSION_METHODS)
}
UINT64_NONE = (1 << 64) - 1


@dataclass
class BlobMeta:
    name: str
    method: str
    raw_bytes: int
    stored_bytes: int
    raw_sha256: str
    stored_sha256: str


@dataclass
class StreamStats:
    acgt_bases: int
    predicted_bases: int
    chunks: int
    elapsed_sec: float
    acgt_bases_per_sec: float
    predicted_bases_per_sec: float
    float_nll_bits_per_predicted_base: float
    quantized_nll_bits_per_predicted_base: float
    mean_true_probability: float


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode_varint(value: int) -> bytes:
    return encode_varints([value])


def decode_varints(data: bytes) -> List[int]:
    values: List[int] = []
    value = 0
    shift = 0
    for byte in data:
        value |= (byte & 0x7F) << shift
        if byte & 0x80:
            shift += 7
            continue
        values.append(value)
        value = 0
        shift = 0
    if shift:
        raise ValueError("truncated varint stream")
    return values


def positions_from_deltas(data: bytes) -> List[int]:
    positions: List[int] = []
    last = 0
    for delta in decode_varints(data):
        last += delta
        positions.append(last)
    return positions


def chunk_lengths(total: int, chunk_size: int) -> List[int]:
    return [
        min(chunk_size, total - start)
        for start in range(0, total, chunk_size)
    ]


def compress_blob(data: bytes, method: str) -> bytes:
    if method == "raw":
        return data
    if method == "zlib9":
        return zlib.compress(data, level=9)
    if method == "gzip9":
        return gzip.compress(data, compresslevel=9)
    if method == "bz2_9":
        return bz2.compress(data, compresslevel=9)
    if method == "lzma_9":
        return lzma.compress(data, preset=9)
    if method == "brotli_11":
        import brotli  # type: ignore

        return brotli.compress(data, quality=11)
    if method == "zstd_19":
        import zstandard as zstd  # type: ignore

        return zstd.ZstdCompressor(level=19).compress(data)
    raise ValueError(f"unknown compression method: {method}")


def decompress_blob(data: bytes, method: str) -> bytes:
    if method == "raw":
        return data
    if method == "zlib9":
        return zlib.decompress(data)
    if method == "gzip9":
        return gzip.decompress(data)
    if method == "bz2_9":
        return bz2.decompress(data)
    if method == "lzma_9":
        return lzma.decompress(data)
    if method == "brotli_11":
        import brotli  # type: ignore

        return brotli.decompress(data)
    if method == "zstd_19":
        import zstandard as zstd  # type: ignore

        return zstd.ZstdDecompressor().decompress(data)
    raise ValueError(f"unknown compression method: {method}")


def maybe_best_compress(data: bytes, method: str) -> Tuple[str, bytes]:
    if method != "best":
        return method, compress_blob(data, method)
    candidates = ["brotli_11", "zstd_19", "zlib9", "gzip9", "bz2_9", "lzma_9"]
    best_name = "raw"
    best_payload = data
    for name in candidates:
        try:
            payload = compress_blob(data, name)
        except Exception:
            continue
        if len(payload) < len(best_payload):
            best_name = name
            best_payload = payload
    return best_name, best_payload


def make_blob(name: str, data: bytes, method: str) -> Tuple[BlobMeta, bytes]:
    actual_method, payload = maybe_best_compress(data, method)
    return (
        BlobMeta(
            name=name,
            method=actual_method,
            raw_bytes=len(data),
            stored_bytes=len(payload),
            raw_sha256=sha256_hex(data),
            stored_sha256=sha256_hex(payload),
        ),
        payload,
    )


def write_archive(path: Path, metadata: Dict[str, object], blobs: Dict[str, bytes]) -> None:
    meta_bytes = json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode("utf-8")
    with path.open("wb") as handle:
        handle.write(MAGIC_JSON)
        handle.write(struct.pack("<Q", len(meta_bytes)))
        handle.write(meta_bytes)
        for blob_meta in metadata["blobs"]:
            name = blob_meta["name"]
            handle.write(blobs[name])


def metadata_to_binary_header(metadata: Dict[str, object]) -> bytes:
    codec = metadata["codec"]
    sample = metadata["sample"]
    model_sha = str(metadata.get("model_sha_hint") or "")
    model_sha_bytes = model_sha.encode("ascii", errors="ignore")[:32]
    max_sequence_chars = sample.get("max_sequence_chars")
    max_sequence_value = (
        UINT64_NONE if max_sequence_chars is None else int(max_sequence_chars)
    )
    header = bytearray()
    header.extend(
        struct.pack(
            "<HHHHddQQQQQQQQQ",
            1,
            int(codec["chunk_size"]),
            int(codec["cdf_bits"]),
            0,
            float(codec["temperature"]),
            0.0,
            max_sequence_value,
            int(sample["total_sequence_chars"]),
            int(sample["acgt_bases"]),
            int(sample["n_bases"]),
            int(sample["other_bases"]),
            int(sample["lowercase_bases"]),
            int(sample["records"]),
            int(sample["seq_lines"]),
            int(metadata["encode_stats"]["predicted_bases"]),
        )
    )
    header.extend(bytes([len(model_sha_bytes)]))
    header.extend(model_sha_bytes)
    header.extend(bytes([len(metadata["blobs"])]))
    for blob_meta in metadata["blobs"]:
        name = blob_meta["name"]
        method = blob_meta["method"]
        if name not in BLOB_NAME_TO_ID:
            raise ValueError(f"unknown blob name for binary header: {name}")
        if method not in COMPRESSION_METHOD_TO_ID:
            raise ValueError(f"unknown compression method for binary header: {method}")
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
    header.extend(bytes.fromhex(sample["original_sha256"]))
    header.extend(bytes.fromhex(sample["acgt_sha256"]))
    return bytes(header)


def binary_header_to_metadata(header: bytes) -> Dict[str, object]:
    offset = 0
    fixed_format = "<HHHHddQQQQQQQQQ"
    fixed_size = struct.calcsize(fixed_format)
    (
        version,
        chunk_size,
        cdf_bits,
        reserved,
        temperature,
        _reserved_float,
        max_sequence_chars,
        total_sequence_chars,
        acgt_bases,
        n_bases,
        other_bases,
        lowercase_bases,
        records,
        seq_lines,
        predicted_bases,
    ) = struct.unpack_from(fixed_format, header, offset)
    offset += fixed_size
    if version != 1:
        raise ValueError(f"unsupported binary archive version: {version}")
    model_sha_len = header[offset]
    offset += 1
    model_sha_hint_value = header[offset : offset + model_sha_len].decode("ascii")
    offset += model_sha_len
    blob_count = header[offset]
    offset += 1
    blobs: List[Dict[str, object]] = []
    blob_format = "<BBQQ"
    blob_fixed_size = struct.calcsize(blob_format)
    for _ in range(blob_count):
        blob_id, method_id, raw_bytes, stored_bytes = struct.unpack_from(
            blob_format,
            header,
            offset,
        )
        offset += blob_fixed_size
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
    original_sha = header[offset : offset + 32].hex()
    offset += 32
    acgt_sha = header[offset : offset + 32].hex()
    offset += 32
    if offset != len(header):
        raise ValueError("binary header has trailing bytes")
    return {
        "format": "genos-fasta-stream-archive-prototype",
        "version": 2,
        "model_path": None,
        "model_sha_hint": model_sha_hint_value or None,
        "codec": {
            "alphabet": "ACGT",
            "chunk_size": chunk_size,
            "cdf_bits": cdf_bits,
            "temperature": temperature,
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
        "encode_stats": {
            "predicted_bases": predicted_bases,
        },
        "blobs": blobs,
    }


def write_binary_archive(
    path: Path,
    metadata: Dict[str, object],
    blobs: Dict[str, bytes],
) -> None:
    header = metadata_to_binary_header(metadata)
    with path.open("wb") as handle:
        handle.write(MAGIC_BINARY)
        handle.write(struct.pack("<I", len(header)))
        handle.write(header)
        for blob_meta in metadata["blobs"]:
            handle.write(blobs[blob_meta["name"]])


def read_archive(path: Path) -> Tuple[Dict[str, object], Dict[str, bytes]]:
    with path.open("rb") as handle:
        magic = handle.read(len(MAGIC_BINARY))
        if magic == MAGIC_BINARY:
            header_len = struct.unpack("<I", handle.read(4))[0]
            metadata = binary_header_to_metadata(handle.read(header_len))
        elif magic.startswith(MAGIC_JSON):
            remainder = magic[len(MAGIC_JSON) :]
            meta_len_bytes = remainder + handle.read(8 - len(remainder))
            meta_len = struct.unpack("<Q", meta_len_bytes)[0]
            metadata = json.loads(handle.read(meta_len).decode("utf-8"))
        else:
            raise ValueError(f"bad archive magic: {magic!r}")
        blobs: Dict[str, bytes] = {}
        for blob_meta in metadata["blobs"]:
            name = blob_meta["name"]
            size = int(blob_meta["stored_bytes"])
            payload = handle.read(size)
            if len(payload) != size:
                raise ValueError(f"truncated blob: {name}")
            if sha256_hex(payload) != blob_meta["stored_sha256"]:
                raise ValueError(f"stored SHA mismatch for blob: {name}")
            blobs[name] = payload
        trailing = handle.read(1)
        if trailing:
            raise ValueError("archive has trailing bytes")
    return metadata, blobs


def symbol_cdf_from_logits(
    logits,
    alphabet_ids,
    temperature: float,
    cdf_bits: int,
) -> Tuple[List[int], List[float]]:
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

    if diff > 0:
        order = sorted(range(alphabet_size), key=lambda idx: (-remainders[idx], idx))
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


def setup_deterministic(enabled: bool, strict: bool) -> None:
    import torch

    torch.set_grad_enabled(False)
    if not enabled:
        return
    torch.backends.cuda.matmul.allow_tf32 = False
    torch.backends.cudnn.allow_tf32 = False
    torch.backends.cudnn.benchmark = False
    torch.backends.cudnn.deterministic = True
    if strict:
        try:
            torch.use_deterministic_algorithms(True, warn_only=True)
        except TypeError:
            torch.use_deterministic_algorithms(True)


class KvStepper:
    def __init__(self, model, device: str, token_ids: Iterable[int]) -> None:
        import torch

        self.model = model
        self.inputs = {
            int(token_id): torch.tensor([[int(token_id)]], dtype=torch.long, device=device)
            for token_id in token_ids
        }

    def step(self, token_id: int, past_key_values=None):
        input_ids = self.inputs[int(token_id)]
        kwargs = {
            "input_ids": input_ids,
            "use_cache": True,
        }
        if past_key_values is not None:
            kwargs["past_key_values"] = past_key_values
        outputs = self.model(**kwargs)
        return outputs.logits[0, -1, :], outputs.past_key_values


def encode_symbol(enc: ArithmeticEncoder, counts: List[int], symbol: int, total: int) -> None:
    cum_low = sum(counts[:symbol])
    enc.encode(cum_low, cum_low + counts[symbol], total)


def decode_symbol(dec: ArithmeticDecoder, counts: List[int], total: int) -> int:
    value = dec.get_value(total)
    cumulative = 0
    for symbol, count in enumerate(counts):
        next_cumulative = cumulative + count
        if value < next_cumulative:
            dec.decode(cumulative, next_cumulative, total)
            return symbol
        cumulative = next_cumulative
    raise ValueError("range value outside CDF")


def model_step(model, token_id: int, device: str, past_key_values=None):
    import torch

    input_ids = torch.tensor([[token_id]], dtype=torch.long, device=device)
    kwargs = {"input_ids": input_ids, "use_cache": True}
    if past_key_values is not None:
        kwargs["past_key_values"] = past_key_values
    outputs = model(**kwargs)
    return outputs.logits[0, -1, :], outputs.past_key_values


def progress_line(
    label: str,
    chunks_done: int,
    acgt_done: int,
    predicted_done: int,
    start_time: float,
    nll_bits: float = 0.0,
) -> None:
    elapsed = max(time.time() - start_time, 1e-9)
    nll = nll_bits / predicted_done if predicted_done else 0.0
    print(
        f"[{label}] chunks={chunks_done} acgt={acgt_done} "
        f"predicted={predicted_done} nll={nll:.6f} "
        f"speed={acgt_done / elapsed:.1f} acgt/s elapsed={elapsed:.1f}s",
        flush=True,
    )


def should_report(chunks_done: int, last_report: float, args) -> bool:
    return (
        chunks_done % max(args.progress_every_chunks, 1) == 0
        or (time.time() - last_report) >= args.progress_every_sec
    )


def should_report_symbol(predicted_done: int, last_report: float, args) -> bool:
    every = max(getattr(args, "progress_every_symbols", 0), 0)
    return (
        (every > 0 and predicted_done > 0 and predicted_done % every == 0)
        or (time.time() - last_report) >= args.progress_every_sec
    )


def stream_encode_acgt(
    model,
    device: str,
    base_to_id: Dict[str, int],
    alphabet_ids,
    acgt: bytes,
    alphabet: str,
    chunk_size: int,
    cdf_bits: int,
    temperature: float,
    args,
) -> Tuple[bytes, bytes, StreamStats]:
    import torch

    total_freq = 1 << cdf_bits
    alphabet_to_symbol = {base: idx for idx, base in enumerate(alphabet)}
    enc = ArithmeticEncoder()
    first_symbols = bytearray()
    predicted = 0
    chunks_done = 0
    nll_float = 0.0
    nll_quantized = 0.0
    true_prob_sum = 0.0
    start = time.time()
    last_report = start
    stepper = KvStepper(model, device, base_to_id.values())

    for start_idx in range(0, len(acgt), chunk_size):
        chunk = acgt[start_idx : start_idx + chunk_size]
        if not chunk:
            continue
        chunks_done += 1
        first_base = chr(chunk[0])
        first_symbols.append(alphabet_to_symbol[first_base])
        past = None
        logits = None
        if len(chunk) > 1:
            with torch.inference_mode():
                logits, past = stepper.step(base_to_id[first_base], None)
                for offset, raw_base in enumerate(chunk[1:], start=1):
                    base = chr(raw_base)
                    symbol = alphabet_to_symbol[base]
                    counts, probs = symbol_cdf_from_logits(
                        logits,
                        alphabet_ids,
                        temperature,
                        cdf_bits,
                    )
                    encode_symbol(enc, counts, symbol, total_freq)
                    predicted += 1
                    true_prob = max(probs[symbol], 1e-45)
                    nll_float += -math.log2(true_prob)
                    nll_quantized += -math.log2(counts[symbol] / total_freq)
                    true_prob_sum += true_prob
                    if should_report_symbol(predicted, last_report, args):
                        progress_line(
                            "STREAM_ENCODE",
                            chunks_done,
                            start_idx + offset + 1,
                            predicted,
                            start,
                            nll_float,
                        )
                        last_report = time.time()
                    if offset < len(chunk) - 1:
                        logits, past = stepper.step(base_to_id[base], past)
        if should_report(chunks_done, last_report, args):
            progress_line(
                "STREAM_ENCODE",
                chunks_done,
                min(start_idx + len(chunk), len(acgt)),
                predicted,
                start,
                nll_float,
            )
            last_report = time.time()

    encoded = enc.finish()
    elapsed = time.time() - start
    progress_line("STREAM_ENCODE_DONE", chunks_done, len(acgt), predicted, start, nll_float)
    return (
        encoded,
        bytes(first_symbols),
        StreamStats(
            acgt_bases=len(acgt),
            predicted_bases=predicted,
            chunks=chunks_done,
            elapsed_sec=elapsed,
            acgt_bases_per_sec=len(acgt) / elapsed if elapsed > 0 else 0.0,
            predicted_bases_per_sec=predicted / elapsed if elapsed > 0 else 0.0,
            float_nll_bits_per_predicted_base=nll_float / predicted if predicted else 0.0,
            quantized_nll_bits_per_predicted_base=(
                nll_quantized / predicted if predicted else 0.0
            ),
            mean_true_probability=true_prob_sum / predicted if predicted else 0.0,
        ),
    )


def batch_encode_acgt(
    model,
    device: str,
    base_to_id: Dict[str, int],
    alphabet_ids,
    acgt: bytes,
    alphabet: str,
    chunk_size: int,
    cdf_bits: int,
    temperature: float,
    args,
) -> Tuple[bytes, bytes, StreamStats]:
    import torch

    total_freq = 1 << cdf_bits
    alphabet_to_symbol = {base: idx for idx, base in enumerate(alphabet)}
    enc = ArithmeticEncoder()
    first_symbols = bytearray()
    predicted = 0
    chunks_done = 0
    nll_float = 0.0
    nll_quantized = 0.0
    true_prob_sum = 0.0
    start = time.time()
    last_report = start

    for start_idx in range(0, len(acgt), chunk_size):
        chunk = acgt[start_idx : start_idx + chunk_size]
        if not chunk:
            continue
        chunks_done += 1
        chunk_text = chunk.decode("ascii")
        first_symbols.append(alphabet_to_symbol[chunk_text[0]])
        if len(chunk_text) > 1:
            ids = [base_to_id[ch] for ch in chunk_text]
            true_next_symbols = [alphabet_to_symbol[ch] for ch in chunk_text[1:]]
            input_ids = torch.tensor([ids], dtype=torch.long, device=device)
            with torch.inference_mode():
                outputs = model(input_ids=input_ids)
                logits = outputs.logits[0, :-1, :]
                base_logits = logits.index_select(dim=-1, index=alphabet_ids)
                log_probs = torch.log_softmax(base_logits.float() / temperature, dim=-1)
                true_next = torch.tensor(
                    true_next_symbols,
                    dtype=torch.long,
                    device=device,
                )
                true_log_probs = log_probs.gather(1, true_next.unsqueeze(1)).squeeze(1)
                nll_float += float((-true_log_probs / math.log(2)).sum().item())
                true_prob_sum += float(true_log_probs.exp().sum().item())
                for symbol, row_logits in zip(true_next_symbols, logits):
                    counts, _ = symbol_cdf_from_logits(
                        row_logits,
                        alphabet_ids,
                        temperature,
                        cdf_bits,
                    )
                    encode_symbol(enc, counts, int(symbol), total_freq)
                    nll_quantized += -math.log2(counts[int(symbol)] / total_freq)
                    predicted += 1
        if should_report(chunks_done, last_report, args):
            progress_line(
                "BATCH_ENCODE",
                chunks_done,
                min(start_idx + len(chunk), len(acgt)),
                predicted,
                start,
                nll_float,
            )
            last_report = time.time()

    encoded = enc.finish()
    elapsed = time.time() - start
    progress_line("BATCH_ENCODE_DONE", chunks_done, len(acgt), predicted, start, nll_float)
    return (
        encoded,
        bytes(first_symbols),
        StreamStats(
            acgt_bases=len(acgt),
            predicted_bases=predicted,
            chunks=chunks_done,
            elapsed_sec=elapsed,
            acgt_bases_per_sec=len(acgt) / elapsed if elapsed > 0 else 0.0,
            predicted_bases_per_sec=predicted / elapsed if elapsed > 0 else 0.0,
            float_nll_bits_per_predicted_base=nll_float / predicted if predicted else 0.0,
            quantized_nll_bits_per_predicted_base=(
                nll_quantized / predicted if predicted else 0.0
            ),
            mean_true_probability=true_prob_sum / predicted if predicted else 0.0,
        ),
    )


def stream_decode_acgt(
    model,
    device: str,
    base_to_id: Dict[str, int],
    alphabet_ids,
    range_bytes: bytes,
    first_symbols: bytes,
    acgt_bases: int,
    alphabet: str,
    chunk_size: int,
    cdf_bits: int,
    temperature: float,
    args,
) -> Tuple[bytes, StreamStats]:
    import torch

    total_freq = 1 << cdf_bits
    lengths = chunk_lengths(acgt_bases, chunk_size)
    if len(first_symbols) != len(lengths):
        raise ValueError(
            f"first-symbol count mismatch: {len(first_symbols)} != {len(lengths)}"
        )

    dec = ArithmeticDecoder(range_bytes)
    out = bytearray()
    predicted = 0
    chunks_done = 0
    nll_quantized = 0.0
    start = time.time()
    last_report = start
    stepper = KvStepper(model, device, base_to_id.values())

    for first_symbol, length in zip(first_symbols, lengths):
        chunks_done += 1
        first_base = alphabet[int(first_symbol)]
        out.append(ord(first_base))
        past = None
        logits = None
        if length > 1:
            with torch.inference_mode():
                logits, past = stepper.step(base_to_id[first_base], None)
                for offset in range(1, length):
                    counts, _ = symbol_cdf_from_logits(
                        logits,
                        alphabet_ids,
                        temperature,
                        cdf_bits,
                    )
                    symbol = decode_symbol(dec, counts, total_freq)
                    base = alphabet[symbol]
                    out.append(ord(base))
                    predicted += 1
                    nll_quantized += -math.log2(counts[symbol] / total_freq)
                    if should_report_symbol(predicted, last_report, args):
                        progress_line(
                            "STREAM_DECODE",
                            chunks_done,
                            len(out),
                            predicted,
                            start,
                            nll_quantized,
                        )
                        last_report = time.time()
                    if offset < length - 1:
                        logits, past = stepper.step(base_to_id[base], past)
        if should_report(chunks_done, last_report, args):
            progress_line(
                "STREAM_DECODE",
                chunks_done,
                len(out),
                predicted,
                start,
                nll_quantized,
            )
            last_report = time.time()

    elapsed = time.time() - start
    progress_line("STREAM_DECODE_DONE", chunks_done, len(out), predicted, start, nll_quantized)
    return (
        bytes(out),
        StreamStats(
            acgt_bases=len(out),
            predicted_bases=predicted,
            chunks=chunks_done,
            elapsed_sec=elapsed,
            acgt_bases_per_sec=len(out) / elapsed if elapsed > 0 else 0.0,
            predicted_bases_per_sec=predicted / elapsed if elapsed > 0 else 0.0,
            float_nll_bits_per_predicted_base=0.0,
            quantized_nll_bits_per_predicted_base=(
                nll_quantized / predicted if predicted else 0.0
            ),
            mean_true_probability=0.0,
        ),
    )


def load_codec_model(args):
    import torch

    model, tokenizer = load_model_and_tokenizer(args)
    base_to_id = (
        parse_base_token_ids(args.base_token_ids)
        if args.base_token_ids
        else infer_base_token_ids(tokenizer, args.alphabet)
    )
    alphabet_ids = torch.tensor(
        [base_to_id[ch] for ch in args.alphabet],
        dtype=torch.long,
        device=args.device,
    )
    return model, tokenizer, base_to_id, alphabet_ids


def release_model(model, device: str) -> None:
    del model
    if device == "cuda":
        import torch

        torch.cuda.empty_cache()


def side_sample_from_streams(
    side_streams: Dict[str, bytes],
    total_sequence_chars: int,
) -> Dict[str, object]:
    return {
        "total_sequence_chars": total_sequence_chars,
        "headers": side_streams["headers"],
        "header_lengths_values": decode_varints(side_streams["header_lengths"]),
        "event_types": side_streams["event_types"],
        "event_lengths_values": decode_varints(side_streams["event_lengths"]),
        **({"event_endings": side_streams["event_endings"]} if "event_endings" in side_streams else {}),
        "n_positions": positions_from_deltas(side_streams["n_position_deltas"]),
        "other_positions": positions_from_deltas(side_streams["other_position_deltas"]),
        "other_chars": side_streams["other_chars"],
        "lowercase_positions": positions_from_deltas(
            side_streams["lowercase_position_deltas"]
        ),
    }


def base_metadata(args, sample: Dict[str, object], acgt: bytes) -> Dict[str, object]:
    return {
        "format": "genos-fasta-stream-archive-prototype",
        "version": 1,
        "model_path": args.model,
        "model_sha_hint": model_sha_hint(args.model),
        "codec": {
            "alphabet": args.alphabet,
            "chunk_size": args.chunk_size,
            "cdf_bits": args.cdf_bits,
            "temperature": args.temperature,
            "side_compression": args.side_compression,
            "encode_mode": args.encode_mode,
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
    }


def build_archive(args) -> Dict[str, object]:
    if args.encode_mode == "batch" and not args.allow_batch_archive:
        raise ValueError(
            "batch encode is not bit-exact with streaming KV decode on this model. "
            "Use --encode-mode streaming for a decodable archive, or pass "
            "--allow-batch-archive only for debugging."
        )
    archive_path = Path(args.archive)
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    print("[READ] extracting FASTA sample", flush=True)
    from .fasta_codec import read_legacy_fasta_sample

    sample = read_legacy_fasta_sample(Path(args.fasta), args.max_sequence_chars)
    acgt = sample["acgt"]
    print(
        "[READ] "
        f"total={sample['total_sequence_chars']} acgt={len(acgt)} "
        f"n={len(sample['n_positions'])} other={len(sample['other_positions'])} "
        f"records={sample['records']} seq_lines={sample['seq_lines']}",
        flush=True,
    )

    print(f"[MODEL] loading Genos for {args.encode_mode} encode", flush=True)
    model, _, base_to_id, alphabet_ids = load_codec_model(args)
    if args.encode_mode == "streaming":
        range_bytes, first_symbols, encode_stats = stream_encode_acgt(
            model,
            args.device,
            base_to_id,
            alphabet_ids,
            acgt,
            args.alphabet,
            args.chunk_size,
            args.cdf_bits,
            args.temperature,
            args,
        )
    else:
        range_bytes, first_symbols, encode_stats = batch_encode_acgt(
            model,
            args.device,
            base_to_id,
            alphabet_ids,
            acgt,
            args.alphabet,
            args.chunk_size,
            args.cdf_bits,
            args.temperature,
            args,
        )
    release_model(model, args.device)

    blob_specs: List[Tuple[str, bytes, str]] = [
        ("acgt_range", range_bytes, "raw"),
        ("first_symbols", first_symbols, args.side_compression),
    ]
    for name, data in sample["side_streams"].items():
        blob_specs.append((name, data, args.side_compression))

    blobs: Dict[str, bytes] = {}
    blob_meta: List[Dict[str, object]] = []
    for name, data, method in blob_specs:
        meta, payload = make_blob(name, data, method)
        blobs[name] = payload
        blob_meta.append(asdict(meta))

    metadata = base_metadata(args, sample, acgt)
    metadata["blobs"] = blob_meta
    metadata["encode_stats"] = asdict(encode_stats)
    if args.archive_format == "json":
        write_archive(archive_path, metadata, blobs)
    else:
        write_binary_archive(archive_path, metadata, blobs)
    written_bytes = archive_path.stat().st_size
    metadata["archive_bytes"] = written_bytes
    metadata["archive_bits_per_total_base"] = (
        written_bytes * 8 / int(sample["total_sequence_chars"])
        if int(sample["total_sequence_chars"])
        else 0.0
    )
    metadata["archive_bits_per_acgt_base"] = (
        written_bytes * 8 / len(acgt) if len(acgt) else 0.0
    )
    metadata["range_bytes"] = len(range_bytes)
    metadata["range_bits_per_acgt_base"] = (
        len(range_bytes) * 8 / len(acgt) if len(acgt) else 0.0
    )
    side_stored = sum(
        int(item["stored_bytes"])
        for item in blob_meta
        if item["name"] not in {"acgt_range"}
    )
    metadata["side_and_metadata_bytes"] = written_bytes - len(range_bytes)
    metadata["side_payload_bytes"] = side_stored
    summary_path = archive_path.with_suffix(archive_path.suffix + ".encode_summary.json")
    summary_path.write_text(json.dumps(metadata, indent=2, sort_keys=True), encoding="utf-8")
    print(
        "[ENCODE_RESULT] "
        f"archive={written_bytes} bytes "
        f"bits/total-base={metadata['archive_bits_per_total_base']:.6f} "
        f"format={args.archive_format} "
        f"range_bits/acgt-base={metadata['range_bits_per_acgt_base']:.6f} "
        f"summary={summary_path}",
        flush=True,
    )
    return metadata


def decode_archive(args) -> Dict[str, object]:
    archive_path = Path(args.archive)
    out_fasta = Path(args.out_fasta) if args.out_fasta else None
    print(f"[ARCHIVE] reading {archive_path}", flush=True)
    metadata, stored_blobs = read_archive(archive_path)
    codec = metadata["codec"]
    sample_meta = metadata["sample"]
    args.alphabet = codec["alphabet"]
    args.chunk_size = int(codec["chunk_size"])
    args.cdf_bits = int(codec["cdf_bits"])
    args.temperature = float(codec["temperature"])
    print(
        "[ARCHIVE] "
        f"total={sample_meta['total_sequence_chars']} "
        f"acgt={sample_meta['acgt_bases']} cdf_bits={args.cdf_bits} "
        f"chunk={args.chunk_size}",
        flush=True,
    )

    raw_blobs: Dict[str, bytes] = {}
    blob_meta_by_name = {item["name"]: item for item in metadata["blobs"]}
    for name, payload in stored_blobs.items():
        blob_meta = blob_meta_by_name[name]
        raw = decompress_blob(payload, blob_meta["method"])
        if sha256_hex(raw) != blob_meta["raw_sha256"]:
            raise ValueError(f"raw SHA mismatch for blob: {name}")
        raw_blobs[name] = raw

    print("[MODEL] loading Genos for streaming decode", flush=True)
    model, _, base_to_id, alphabet_ids = load_codec_model(args)
    acgt_decoded, decode_stats = stream_decode_acgt(
        model,
        args.device,
        base_to_id,
        alphabet_ids,
        raw_blobs["acgt_range"],
        raw_blobs["first_symbols"],
        int(sample_meta["acgt_bases"]),
        args.alphabet,
        args.chunk_size,
        args.cdf_bits,
        args.temperature,
        args,
    )
    release_model(model, args.device)

    acgt_sha = sha256_hex(acgt_decoded)
    side_streams = {
        name: raw_blobs[name]
        for name in [
            "headers",
            "header_lengths",
            "event_types",
            "event_lengths",
            "n_position_deltas",
            "other_position_deltas",
            "other_chars",
            "lowercase_position_deltas",
        ]
    }
    side_sample = side_sample_from_streams(
        side_streams,
        int(sample_meta["total_sequence_chars"]),
    )
    restored = reconstruct_full_fasta(acgt_decoded, side_sample)
    restored_sha = sha256_hex(restored)
    if out_fasta is not None:
        out_fasta.parent.mkdir(parents=True, exist_ok=True)
        out_fasta.write_bytes(restored)

    result = {
        "archive": str(archive_path),
        "out_fasta": str(out_fasta) if out_fasta else None,
        "acgt_sha256": acgt_sha,
        "expected_acgt_sha256": sample_meta["acgt_sha256"],
        "restored_sha256": restored_sha,
        "expected_original_sha256": sample_meta["original_sha256"],
        "acgt_roundtrip_ok": acgt_sha == sample_meta["acgt_sha256"],
        "full_fasta_roundtrip_ok": restored_sha == sample_meta["original_sha256"],
        "decode_stats": asdict(decode_stats),
    }
    summary_path = archive_path.with_suffix(archive_path.suffix + ".decode_summary.json")
    summary_path.write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
    print(
        "[DECODE_RESULT] "
        f"acgt_roundtrip={result['acgt_roundtrip_ok']} "
        f"full_fasta_roundtrip={result['full_fasta_roundtrip_ok']} "
        f"summary={summary_path}",
        flush=True,
    )
    return result


def roundtrip(args) -> int:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    args.archive = str(out_dir / "sample.gfarc")
    args.out_fasta = str(out_dir / "decoded.fa")
    encode_meta = build_archive(args)
    decode_result = decode_archive(args)
    summary = {
        "encode": encode_meta,
        "decode": decode_result,
    }
    summary_path = out_dir / "streaming_roundtrip_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    print(f"[ROUNDTRIP] wrote {summary_path}", flush=True)
    return 0 if decode_result["full_fasta_roundtrip_ok"] else 1


def add_common_model_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--model", required=True)
    parser.add_argument("--device", default="cuda", choices=["cuda", "cpu"])
    parser.add_argument("--dtype", default="bf16", choices=["auto", "bf16", "fp16", "fp32"])
    parser.add_argument("--trust-remote-code", action="store_true")
    parser.add_argument("--base-token-ids", default=None)
    parser.add_argument("--deterministic", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--strict-deterministic", action="store_true")
    parser.add_argument("--progress-every-chunks", type=int, default=2)
    parser.add_argument("--progress-every-sec", type=float, default=30.0)
    parser.add_argument("--progress-every-symbols", type=int, default=1024)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Streaming Genos FASTA archive encoder/decoder prototype."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    enc = subparsers.add_parser("encode")
    add_common_model_args(enc)
    enc.add_argument("--fasta", required=True)
    enc.add_argument("--archive", required=True)
    enc.add_argument("--max-sequence-chars", type=int, default=170_000)
    enc.add_argument("--chunk-size", type=int, default=4096)
    enc.add_argument("--alphabet", default="ACGT")
    enc.add_argument("--cdf-bits", type=int, default=12)
    enc.add_argument("--temperature", type=float, default=1.0)
    enc.add_argument(
        "--side-compression",
        default="brotli_11",
        choices=["raw", "best", "brotli_11", "zstd_19", "zlib9", "gzip9", "bz2_9", "lzma_9"],
    )
    enc.add_argument("--archive-format", default="binary", choices=["binary", "json"])
    enc.add_argument("--encode-mode", default="streaming", choices=["streaming", "batch"])
    enc.add_argument("--allow-batch-archive", action="store_true")

    dec = subparsers.add_parser("decode")
    add_common_model_args(dec)
    dec.add_argument("--archive", required=True)
    dec.add_argument("--out-fasta", default=None)

    rt = subparsers.add_parser("roundtrip")
    add_common_model_args(rt)
    rt.add_argument("--fasta", required=True)
    rt.add_argument("--out-dir", required=True)
    rt.add_argument("--max-sequence-chars", type=int, default=170_000)
    rt.add_argument("--chunk-size", type=int, default=4096)
    rt.add_argument("--alphabet", default="ACGT")
    rt.add_argument("--cdf-bits", type=int, default=12)
    rt.add_argument("--temperature", type=float, default=1.0)
    rt.add_argument(
        "--side-compression",
        default="brotli_11",
        choices=["raw", "best", "brotli_11", "zstd_19", "zlib9", "gzip9", "bz2_9", "lzma_9"],
    )
    rt.add_argument("--archive-format", default="binary", choices=["binary", "json"])
    rt.add_argument("--encode-mode", default="streaming", choices=["streaming", "batch"])
    rt.add_argument("--allow-batch-archive", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    setup_deterministic(args.deterministic, args.strict_deterministic)
    if getattr(args, "alphabet", "ACGT") != "ACGT":
        raise ValueError("streaming archive prototype currently expects --alphabet ACGT")
    if getattr(args, "temperature", 1.0) <= 0:
        raise ValueError("--temperature must be > 0")
    if args.command == "encode":
        build_archive(args)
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
