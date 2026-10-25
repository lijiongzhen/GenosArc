#!/usr/bin/env python3
"""Prototype probability range-coding probe for Genos FASTA compression.

This is intentionally a memory/single-file prototype, not the final archive
format. It validates the core coding path:

    Genos logits -> ACGT softmax -> quantized integer CDF -> arithmetic coding

Decode currently uses CDF replay from the encoder-side probabilities. That
verifies the range coder, quantization overhead, actual bits/base, and sequence
SHA256 roundtrip. A production decoder would regenerate the same CDFs from Genos
as it decodes.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import os
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

import numpy as np


BASES = "ACGTN"
PINNED_MODEL_REVISION = "7774c6bff2af54869436ffa02ef51e944ebbb8a8"
PINNED_MODEL_METADATA_SHA256 = {
    "config.json": "00489299f54387179d489e256f5ab65e7923b9e80e11986a63c329f49af7e0aa",
    "special_tokens_map.json": "55b06e258013887ea8f25b3ee2c56216d28785c875cfa2c16b78b89abc2c0a56",
    "tokenizer.json": "fc01d967ff1a8fd89a329e9bd565abe79743ab4c063ac82ce9ec3e73199e697e",
    "tokenizer_config.json": "d1da729e0b71e3ba18723f5d4191fb985cfd5db7f83126a7ac64ec0cd87fee91",
}


@dataclass
class PrecisionResult:
    cdf_bits: int
    total_frequency: int
    range_bytes: int
    range_bits_per_predicted_base: float
    range_bits_per_total_base: float
    first_bases_raw_bytes: int
    range_plus_first_raw_bits_per_total_base: float
    float_nll_bits_per_predicted_base: float
    float_nll_bits_per_total_base: float
    quantized_nll_bits_per_predicted_base: float
    quantized_nll_bits_per_total_base: float
    overhead_vs_float_nll_bits_per_total_base: float
    overhead_vs_quantized_nll_bits_per_total_base: float
    roundtrip_ok: bool
    decoded_sha256: str


@dataclass
class RangeProbeSummary:
    model_path: str
    fasta_path: str
    alphabet: str
    chunk_size: int
    max_bases: Optional[int]
    temperature: float
    processed_bases: int
    predicted_bases: int
    chunks: int
    first_bases: int
    sequence_sha256: str
    mean_true_probability: float
    float_nll_bits_total: float
    float_nll_bits_per_predicted_base: float
    float_nll_bits_per_total_base: float
    elapsed_collect_sec: float
    elapsed_total_sec: float
    collect_bases_per_sec: float
    results: List[PrecisionResult]
    tokenizer_name_or_path: Optional[str]
    model_sha_hint: Optional[str]


class BitOutput:
    def __init__(self) -> None:
        self.data = bytearray()
        self.current = 0
        self.nbits = 0
        self.total_bits = 0

    def write(self, bit: int) -> None:
        self.current = (self.current << 1) | (bit & 1)
        self.nbits += 1
        self.total_bits += 1
        if self.nbits == 8:
            self.data.append(self.current)
            self.current = 0
            self.nbits = 0

    def finish(self) -> bytes:
        if self.nbits:
            self.current <<= 8 - self.nbits
            self.data.append(self.current)
            self.current = 0
            self.nbits = 0
        return bytes(self.data)


class BitInput:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.index = 0
        self.current = 0
        self.nbits = 0

    def read(self) -> int:
        if self.nbits == 0:
            if self.index < len(self.data):
                self.current = self.data[self.index]
                self.index += 1
            else:
                self.current = 0
            self.nbits = 8
        self.nbits -= 1
        return (self.current >> self.nbits) & 1


class ArithmeticEncoder:
    STATE_BITS = 64
    FULL = 1 << STATE_BITS
    HALF = FULL >> 1
    QUARTER = HALF >> 1
    THREE_QUARTER = QUARTER * 3
    MASK = FULL - 1

    def __init__(self) -> None:
        self.low = 0
        self.high = self.MASK
        self.pending = 0
        self.out = BitOutput()

    def _write_with_pending(self, bit: int) -> None:
        self.out.write(bit)
        inv = bit ^ 1
        while self.pending:
            self.out.write(inv)
            self.pending -= 1

    def encode(self, cum_low: int, cum_high: int, total: int) -> None:
        width = self.high - self.low + 1
        self.high = self.low + (width * cum_high // total) - 1
        self.low = self.low + (width * cum_low // total)

        while True:
            if self.high < self.HALF:
                self._write_with_pending(0)
            elif self.low >= self.HALF:
                self._write_with_pending(1)
                self.low -= self.HALF
                self.high -= self.HALF
            elif self.low >= self.QUARTER and self.high < self.THREE_QUARTER:
                self.pending += 1
                self.low -= self.QUARTER
                self.high -= self.QUARTER
            else:
                break
            self.low = (self.low << 1) & self.MASK
            self.high = ((self.high << 1) & self.MASK) | 1

    def finish(self) -> bytes:
        self.pending += 1
        if self.low < self.QUARTER:
            self._write_with_pending(0)
        else:
            self._write_with_pending(1)
        return self.out.finish()


class ArithmeticDecoder:
    STATE_BITS = 64
    FULL = 1 << STATE_BITS
    HALF = FULL >> 1
    QUARTER = HALF >> 1
    THREE_QUARTER = QUARTER * 3
    MASK = FULL - 1

    def __init__(self, data: bytes) -> None:
        self.low = 0
        self.high = self.MASK
        self.inp = BitInput(data)
        self.code = 0
        for _ in range(self.STATE_BITS):
            self.code = (self.code << 1) | self.inp.read()

    def get_value(self, total: int) -> int:
        width = self.high - self.low + 1
        return ((self.code - self.low + 1) * total - 1) // width

    def decode(self, cum_low: int, cum_high: int, total: int) -> None:
        width = self.high - self.low + 1
        self.high = self.low + (width * cum_high // total) - 1
        self.low = self.low + (width * cum_low // total)

        while True:
            if self.high < self.HALF:
                pass
            elif self.low >= self.HALF:
                self.low -= self.HALF
                self.high -= self.HALF
                self.code -= self.HALF
            elif self.low >= self.QUARTER and self.high < self.THREE_QUARTER:
                self.low -= self.QUARTER
                self.high -= self.QUARTER
                self.code -= self.QUARTER
            else:
                break
            self.low = (self.low << 1) & self.MASK
            self.high = ((self.high << 1) & self.MASK) | 1
            self.code = ((self.code << 1) & self.MASK) | self.inp.read()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Genos probability range-coding probe.")
    parser.add_argument("--model", required=True)
    parser.add_argument("--fasta", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--chunk-size", type=int, default=4096)
    parser.add_argument("--max-bases", type=int, default=None)
    parser.add_argument("--alphabet", default="ACGT")
    parser.add_argument("--device", default="cuda", choices=["cuda", "cpu"])
    parser.add_argument("--dtype", default="bf16", choices=["auto", "bf16", "fp16", "fp32"])
    parser.add_argument("--trust-remote-code", action="store_true")
    parser.add_argument(
        "--attn-implementation",
        default=None,
        help="Optional Transformers attention backend, e.g. eager or sdpa. "
        "Also honored via ATTN_IMPLEMENTATION.",
    )
    parser.add_argument("--base-token-ids", default=None)
    parser.add_argument("--temperature", type=float, default=1.0)
    parser.add_argument("--cdf-bits-list", default="12,14,16")
    parser.add_argument("--write-range-bytes", action="store_true")
    parser.add_argument("--progress-every-chunks", type=int, default=50)
    parser.add_argument("--progress-every-sec", type=float, default=30.0)
    return parser.parse_args()


def open_text_maybe_gzip(path: Path):
    if str(path).endswith(".gz"):
        return gzip.open(path, "rt", encoding="utf-8", errors="replace")
    return path.open("rt", encoding="utf-8", errors="replace")


def iter_fasta_sequences(path: Path) -> Iterator[str]:
    seq_parts: List[str] = []
    with open_text_maybe_gzip(path) as handle:
        for line in handle:
            if line.startswith(">"):
                if seq_parts:
                    yield "".join(seq_parts)
                    seq_parts = []
                continue
            stripped = line.strip()
            if stripped:
                seq_parts.append(stripped.upper())
    if seq_parts:
        yield "".join(seq_parts)


def sanitize_sequence(seq: str, alphabet: str) -> str:
    allowed = set(alphabet)
    return "".join(ch for ch in seq if ch in allowed)


def dtype_from_arg(dtype: str):
    import torch

    if dtype == "auto":
        return "auto"
    if dtype == "bf16":
        return torch.bfloat16
    if dtype == "fp16":
        return torch.float16
    if dtype == "fp32":
        return torch.float32
    raise ValueError(dtype)


def parse_base_token_ids(mapping: str) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for item in mapping.split(","):
        key, value = item.split(":", 1)
        out[key.strip().upper()] = int(value)
    return out


def infer_base_token_ids(tokenizer, alphabet: str) -> Dict[str, int]:
    mapping: Dict[str, int] = {}
    for base in alphabet:
        ids = tokenizer.encode(base, add_special_tokens=False)
        if len(ids) != 1:
            raise RuntimeError(
                f"Base {base!r} tokenized to {ids}, not one token. "
                "Pass --base-token-ids A:...,C:...,G:...,T:...,N:..."
            )
        mapping[base] = int(ids[0])
    return mapping


def load_model_and_tokenizer(args: argparse.Namespace):
    model_path = Path(args.model).expanduser().resolve()
    if not model_path.is_dir():
        raise FileNotFoundError(
            f"model must be an existing local directory: {model_path}"
        )
    for name, expected_sha256 in PINNED_MODEL_METADATA_SHA256.items():
        path = model_path / name
        if not path.is_file():
            raise FileNotFoundError(f"required frozen model metadata is absent: {path}")
        observed_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
        if observed_sha256 != expected_sha256:
            raise ValueError(
                f"frozen model metadata SHA256 mismatch for {name}: "
                f"{observed_sha256} != {expected_sha256}"
            )

    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    attn_implementation = getattr(args, "attn_implementation", None) or os.environ.get(
        "ATTN_IMPLEMENTATION"
    )
    tokenizer = AutoTokenizer.from_pretrained(
        str(model_path),
        revision=PINNED_MODEL_REVISION,
        trust_remote_code=args.trust_remote_code,
        local_files_only=True,
    )
    model_kwargs = {
        "torch_dtype": dtype_from_arg(args.dtype),
        "trust_remote_code": args.trust_remote_code,
        "local_files_only": True,
        "device_map": None,
    }
    if attn_implementation:
        model_kwargs["attn_implementation"] = attn_implementation
        print(f"[MODEL_LOAD] attn_implementation={attn_implementation}", file=sys.stderr)
    try:
        model = AutoModelForCausalLM.from_pretrained(
            str(model_path), revision=PINNED_MODEL_REVISION, **model_kwargs
        )
    except TypeError as exc:
        if "attn_implementation" not in model_kwargs or "attn_implementation" not in str(exc):
            raise
        print(
            "[MODEL_LOAD] Transformers rejected attn_implementation; retrying default backend.",
            file=sys.stderr,
        )
        model_kwargs.pop("attn_implementation", None)
        model = AutoModelForCausalLM.from_pretrained(
            str(model_path), revision=PINNED_MODEL_REVISION, **model_kwargs
        )
    model.eval()
    if args.device == "cuda":
        if not torch.cuda.is_available():
            raise RuntimeError("CUDA requested but torch.cuda.is_available() is False")
        model.to("cuda")
    else:
        model.to("cpu")
    return model, tokenizer


def model_sha_hint(path_or_id: str) -> Optional[str]:
    path = Path(path_or_id)
    if not path.exists():
        return None
    h = hashlib.sha256()
    found = False
    for name in ["config.json", "tokenizer.json", "tokenizer_config.json"]:
        file_path = path / name
        if file_path.exists():
            h.update(name.encode("utf-8"))
            h.update(file_path.read_bytes())
            found = True
    return h.hexdigest()[:16] if found else None


def collect_probabilities(
    args: argparse.Namespace,
) -> Tuple[np.ndarray, np.ndarray, List[int], bytearray, bytes, float, float, object, object]:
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

    prob_chunks: List[np.ndarray] = []
    symbol_chunks: List[np.ndarray] = []
    chunk_lengths: List[int] = []
    first_symbols = bytearray()
    sequence = bytearray()
    processed = 0
    chunks = 0
    nll_bits_total = 0.0
    true_prob_sum = 0.0
    start = time.time()
    last_progress = start

    def progress(force: bool = False) -> None:
        nonlocal last_progress
        now = time.time()
        if not force:
            if chunks % max(args.progress_every_chunks, 1) != 0 and (
                now - last_progress
            ) < args.progress_every_sec:
                return
        predicted = sum(len(x) for x in symbol_chunks)
        nll = nll_bits_total / predicted if predicted else 0.0
        print(
            "[COLLECT] "
            f"chunks={chunks} processed={processed} predicted={predicted} "
            f"nll={nll:.6f} bits/base "
            f"speed={processed / (now - start):.1f} bases/s "
            f"elapsed={now - start:.1f}s",
            flush=True,
        )
        last_progress = now

    for seq_raw in iter_fasta_sequences(Path(args.fasta)):
        seq = sanitize_sequence(seq_raw, args.alphabet)
        if args.max_bases is not None:
            remaining = args.max_bases - processed
            if remaining <= 0:
                break
            seq = seq[:remaining]
        for start_idx in range(0, len(seq), args.chunk_size):
            chunk = seq[start_idx : start_idx + args.chunk_size]
            if not chunk:
                continue
            chunks += 1
            processed += len(chunk)
            chunk_lengths.append(len(chunk))
            first_symbols.append(args.alphabet.index(chunk[0]))
            sequence.extend(chunk.encode("ascii"))
            if len(chunk) >= 2:
                ids = [base_to_id[ch] for ch in chunk]
                input_ids = torch.tensor([ids], dtype=torch.long, device=args.device)
                true_next = torch.tensor(
                    [args.alphabet.index(ch) for ch in chunk[1:]],
                    dtype=torch.long,
                    device=args.device,
                )
                with torch.inference_mode():
                    outputs = model(input_ids=input_ids)
                    logits = outputs.logits[0, :-1, :]
                    base_logits = logits.index_select(dim=-1, index=alphabet_ids)
                    log_probs = torch.log_softmax(
                        base_logits.float() / args.temperature,
                        dim=-1,
                    )
                    probs = log_probs.exp()
                    true_log_probs = log_probs.gather(
                        1,
                        true_next.unsqueeze(1),
                    ).squeeze(1)
                    nll_bits_total += float(
                        (-true_log_probs / math.log(2)).sum().item()
                    )
                    true_prob_sum += float(true_log_probs.exp().sum().item())
                    prob_chunks.append(probs.cpu().numpy().astype(np.float32))
                    symbol_chunks.append(true_next.cpu().numpy().astype(np.uint8))
            progress()
        if args.max_bases is not None and processed >= args.max_bases:
            break

    progress(force=True)
    probabilities = (
        np.concatenate(prob_chunks, axis=0)
        if prob_chunks
        else np.zeros((0, len(args.alphabet)), dtype=np.float32)
    )
    symbols = (
        np.concatenate(symbol_chunks, axis=0)
        if symbol_chunks
        else np.zeros((0,), dtype=np.uint8)
    )
    collect_elapsed = time.time() - start
    del model
    if args.device == "cuda":
        torch.cuda.empty_cache()
    return (
        probabilities,
        symbols,
        chunk_lengths,
        first_symbols,
        bytes(sequence),
        nll_bits_total,
        true_prob_sum,
        tokenizer,
        collect_elapsed,
    )


def quantize_counts(probs: np.ndarray, cdf_bits: int) -> np.ndarray:
    total = 1 << cdf_bits
    alphabet_size = probs.shape[1]
    if total <= alphabet_size:
        raise ValueError("CDF total too small for alphabet")
    scaled = probs * float(total)
    counts = np.floor(scaled).astype(np.int64)
    counts[counts < 1] = 1
    diff = total - counts.sum(axis=1)
    remainders = scaled - np.floor(scaled)

    for i, delta in enumerate(diff.tolist()):
        if delta > 0:
            order = np.argsort(-remainders[i])
            j = 0
            while delta:
                counts[i, order[j % alphabet_size]] += 1
                delta -= 1
                j += 1
        elif delta < 0:
            order = np.argsort(-counts[i])
            j = 0
            need = -delta
            while need:
                idx = order[j % alphabet_size]
                if counts[i, idx] > 1:
                    counts[i, idx] -= 1
                    need -= 1
                j += 1
    return counts.astype(np.uint16)


def encode_range(symbols: np.ndarray, counts: np.ndarray, total: int) -> bytes:
    enc = ArithmeticEncoder()
    for sym, row in zip(symbols.tolist(), counts):
        cum_low = int(row[:sym].sum())
        freq = int(row[sym])
        enc.encode(cum_low, cum_low + freq, total)
    return enc.finish()


def decode_range(data: bytes, counts: np.ndarray, total: int) -> np.ndarray:
    dec = ArithmeticDecoder(data)
    out = np.empty((counts.shape[0],), dtype=np.uint8)
    for i, row in enumerate(counts):
        value = dec.get_value(total)
        cumulative = 0
        symbol = 0
        for j, freq_value in enumerate(row.tolist()):
            next_cumulative = cumulative + int(freq_value)
            if value < next_cumulative:
                symbol = j
                break
            cumulative = next_cumulative
        dec.decode(cumulative, cumulative + int(row[symbol]), total)
        out[i] = symbol
    return out


def reconstruct_sequence(
    decoded_symbols: np.ndarray,
    first_symbols: bytearray,
    chunk_lengths: List[int],
    alphabet: str,
) -> bytes:
    out = bytearray()
    pos = 0
    for first, length in zip(first_symbols, chunk_lengths):
        out.append(ord(alphabet[first]))
        take = max(length - 1, 0)
        for symbol in decoded_symbols[pos : pos + take].tolist():
            out.append(ord(alphabet[int(symbol)]))
        pos += take
    return bytes(out)


def main() -> int:
    args = parse_args()
    start_total = time.time()
    if args.temperature <= 0:
        raise ValueError("--temperature must be > 0")
    if args.chunk_size < 2:
        raise ValueError("--chunk-size must be >= 2")
    if any(ch not in BASES for ch in args.alphabet):
        raise ValueError(f"--alphabet must be a subset of {BASES}")
    cdf_bits_list = [int(x.strip()) for x in args.cdf_bits_list.split(",") if x.strip()]
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    (
        probabilities,
        symbols,
        chunk_lengths,
        first_symbols,
        sequence,
        nll_bits_total,
        true_prob_sum,
        tokenizer,
        collect_elapsed,
    ) = collect_probabilities(args)

    processed = len(sequence)
    predicted = len(symbols)
    sequence_sha = hashlib.sha256(sequence).hexdigest()
    results: List[PrecisionResult] = []

    for cdf_bits in cdf_bits_list:
        precision_start = time.time()
        total = 1 << cdf_bits
        print(f"[RANGE] cdf_bits={cdf_bits} quantizing", flush=True)
        counts = quantize_counts(probabilities, cdf_bits)
        true_counts = counts[np.arange(predicted), symbols] if predicted else np.array([])
        quantized_nll = (
            float((-np.log2(true_counts.astype(np.float64) / total)).sum())
            if predicted
            else 0.0
        )
        print(f"[RANGE] cdf_bits={cdf_bits} encoding {predicted} symbols", flush=True)
        encoded = encode_range(symbols, counts, total)
        print(
            f"[RANGE] cdf_bits={cdf_bits} encoded_bytes={len(encoded)} decoding",
            flush=True,
        )
        decoded = decode_range(encoded, counts, total)
        decoded_sequence = reconstruct_sequence(
            decoded,
            first_symbols,
            chunk_lengths,
            args.alphabet,
        )
        decoded_sha = hashlib.sha256(decoded_sequence).hexdigest()
        roundtrip_ok = decoded_sha == sequence_sha and np.array_equal(decoded, symbols)
        if args.write_range_bytes:
            (out_dir / f"range_cdf{cdf_bits}.bin").write_bytes(encoded)
        first_raw_bytes = len(first_symbols)
        range_bits_total = len(encoded) * 8
        range_plus_first_bits_total = (len(encoded) + first_raw_bytes) * 8
        result = PrecisionResult(
            cdf_bits=cdf_bits,
            total_frequency=total,
            range_bytes=len(encoded),
            range_bits_per_predicted_base=range_bits_total / predicted if predicted else 0.0,
            range_bits_per_total_base=range_bits_total / processed if processed else 0.0,
            first_bases_raw_bytes=first_raw_bytes,
            range_plus_first_raw_bits_per_total_base=(
                range_plus_first_bits_total / processed if processed else 0.0
            ),
            float_nll_bits_per_predicted_base=(
                nll_bits_total / predicted if predicted else 0.0
            ),
            float_nll_bits_per_total_base=nll_bits_total / processed if processed else 0.0,
            quantized_nll_bits_per_predicted_base=(
                quantized_nll / predicted if predicted else 0.0
            ),
            quantized_nll_bits_per_total_base=(
                quantized_nll / processed if processed else 0.0
            ),
            overhead_vs_float_nll_bits_per_total_base=(
                range_plus_first_bits_total / processed - nll_bits_total / processed
                if processed
                else 0.0
            ),
            overhead_vs_quantized_nll_bits_per_total_base=(
                range_plus_first_bits_total / processed - quantized_nll / processed
                if processed
                else 0.0
            ),
            roundtrip_ok=roundtrip_ok,
            decoded_sha256=decoded_sha,
        )
        results.append(result)
        print(
            "[RANGE_RESULT] "
            f"cdf_bits={cdf_bits} "
            f"actual={result.range_plus_first_raw_bits_per_total_base:.6f} "
            f"float_nll={result.float_nll_bits_per_total_base:.6f} "
            f"quant_nll={result.quantized_nll_bits_per_total_base:.6f} "
            f"overhead={result.overhead_vs_float_nll_bits_per_total_base:.6f} "
            f"roundtrip={roundtrip_ok} "
            f"elapsed={time.time() - precision_start:.1f}s",
            flush=True,
        )

    summary = RangeProbeSummary(
        model_path=args.model,
        fasta_path=args.fasta,
        alphabet=args.alphabet,
        chunk_size=args.chunk_size,
        max_bases=args.max_bases,
        temperature=args.temperature,
        processed_bases=processed,
        predicted_bases=predicted,
        chunks=len(chunk_lengths),
        first_bases=len(first_symbols),
        sequence_sha256=sequence_sha,
        mean_true_probability=true_prob_sum / predicted if predicted else 0.0,
        float_nll_bits_total=nll_bits_total,
        float_nll_bits_per_predicted_base=nll_bits_total / predicted if predicted else 0.0,
        float_nll_bits_per_total_base=nll_bits_total / processed if processed else 0.0,
        elapsed_collect_sec=collect_elapsed,
        elapsed_total_sec=time.time() - start_total,
        collect_bases_per_sec=processed / collect_elapsed if collect_elapsed > 0 else 0.0,
        results=results,
        tokenizer_name_or_path=getattr(tokenizer, "name_or_path", None),
        model_sha_hint=model_sha_hint(args.model),
    )
    summary_path = out_dir / "probability_range_summary.json"
    summary_path.write_text(
        json.dumps(asdict(summary), indent=2, sort_keys=True),
        encoding="utf-8",
    )
    tsv_path = out_dir / "probability_range_summary.tsv"
    with tsv_path.open("wt", encoding="utf-8") as handle:
        handle.write(
            "cdf_bits\tactual_bits_base\tfloat_nll_bits_base\t"
            "quantized_nll_bits_base\toverhead_vs_float_bits_base\t"
            "overhead_vs_quantized_bits_base\troundtrip_ok\trange_bytes\n"
        )
        for result in results:
            handle.write(
                f"{result.cdf_bits}\t"
                f"{result.range_plus_first_raw_bits_per_total_base:.9f}\t"
                f"{result.float_nll_bits_per_total_base:.9f}\t"
                f"{result.quantized_nll_bits_per_total_base:.9f}\t"
                f"{result.overhead_vs_float_nll_bits_per_total_base:.9f}\t"
                f"{result.overhead_vs_quantized_nll_bits_per_total_base:.9f}\t"
                f"{result.roundtrip_ok}\t"
                f"{result.range_bytes}\n"
            )
    print(f"Wrote {summary_path}")
    print(f"Wrote {tsv_path}")
    return 0 if all(r.roundtrip_ok for r in results) else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("Interrupted", file=sys.stderr)
        raise SystemExit(130)
