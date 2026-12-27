#!/usr/bin/env python3
"""Full FASTA archive probe with Genos probability range coding.

This prototype combines:

* ACGT sequence stream: Genos logits -> softmax -> quantized CDF -> range coder
* Side streams: FASTA headers, line layout, N positions, other symbols, lowercase

The current decoder uses encoder-side CDF replay to validate range coding and
full FASTA reconstruction. A production decoder should regenerate CDFs from
Genos while decoding.
"""

from __future__ import annotations

import argparse
import bz2
import gzip
import hashlib
import json
import lzma
import math
import sys
import time
import zlib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from probability_range_fasta_probe import (  # noqa: E402
    decode_range,
    encode_range,
    infer_base_token_ids,
    load_model_and_tokenizer,
    parse_base_token_ids,
    quantize_counts,
    reconstruct_sequence,
)


BASES = "ACGTN"


@dataclass
class ArchiveComponent:
    raw_bytes: int
    best_method: str
    best_bytes: int
    bits_per_total_base: float


@dataclass
class ArchiveResult:
    cdf_bits: int
    main_range_bytes: int
    main_range_bits_per_acgt_base: float
    main_range_bits_per_total_base: float
    first_symbols_component: ArchiveComponent
    side_components: Dict[str, ArchiveComponent]
    archive_total_bytes: int
    archive_total_bits_per_total_base: float
    archive_total_bits_per_acgt_base: float
    float_nll_bits_per_acgt_base: float
    float_nll_bits_per_total_base: float
    quantized_nll_bits_per_acgt_base: float
    quantized_nll_bits_per_total_base: float
    overhead_vs_float_nll_bits_per_total_base: float
    roundtrip_ok: bool
    restored_sha256: str


@dataclass
class FullArchiveSummary:
    model_path: str
    fasta_path: str
    max_sequence_chars: Optional[int]
    alphabet: str
    chunk_size: int
    temperature: float
    total_sequence_chars: int
    acgt_bases: int
    n_bases: int
    other_bases: int
    lowercase_bases: int
    records: int
    seq_lines: int
    chunks: int
    predicted_acgt_bases: int
    original_sha256: str
    acgt_sha256: str
    mean_true_probability: float
    elapsed_collect_sec: float
    elapsed_total_sec: float
    collect_acgt_bases_per_sec: float
    results: List[ArchiveResult]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Full FASTA range archive probe.")
    parser.add_argument("--model", required=True)
    parser.add_argument("--fasta", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--max-sequence-chars", type=int, default=1_000_000)
    parser.add_argument("--chunk-size", type=int, default=4096)
    parser.add_argument("--alphabet", default="ACGT")
    parser.add_argument("--device", default="cuda", choices=["cuda", "cpu"])
    parser.add_argument("--dtype", default="bf16", choices=["auto", "bf16", "fp16", "fp32"])
    parser.add_argument("--trust-remote-code", action="store_true")
    parser.add_argument("--base-token-ids", default=None)
    parser.add_argument("--temperature", type=float, default=1.0)
    parser.add_argument("--cdf-bits-list", default="12")
    parser.add_argument("--compression-method", choices=["best", "brotli_11", "zstd_19"], default="brotli_11")
    parser.add_argument("--write-archive-components", action="store_true")
    parser.add_argument("--progress-every-chunks", type=int, default=50)
    return parser.parse_args()


def compress_methods(data: bytes) -> Dict[str, bytes]:
    out = {
        "zlib9": zlib.compress(data, level=9),
        "gzip9": gzip.compress(data, compresslevel=9),
        "bz2_9": bz2.compress(data, compresslevel=9),
        "lzma_9": lzma.compress(data, preset=9),
    }
    try:
        import brotli  # type: ignore

        out["brotli_11"] = brotli.compress(data, quality=11)
    except Exception:
        pass
    try:
        import zstandard as zstd  # type: ignore

        out["zstd_19"] = zstd.ZstdCompressor(level=19).compress(data)
    except Exception:
        pass
    return out


def choose_component(
    name: str,
    data: bytes,
    total_bases: int,
    method: str,
    out_dir: Path,
    write: bool,
) -> Tuple[ArchiveComponent, bytes]:
    compressed = compress_methods(data)
    if method == "best":
        best_method, payload = min(compressed.items(), key=lambda item: len(item[1]))
    else:
        best_method = method
        payload = compressed.get(method)
        if payload is None:
            raise RuntimeError(f"Compression method unavailable: {method}")
    if write:
        (out_dir / f"{name}.{best_method}").write_bytes(payload)
    return (
        ArchiveComponent(
            raw_bytes=len(data),
            best_method=best_method,
            best_bytes=len(payload),
            bits_per_total_base=len(payload) * 8 / total_bases if total_bases else 0.0,
        ),
        payload,
    )


def encode_varints(values) -> bytes:
    out = bytearray()
    for value in values:
        value = int(value)
        while True:
            byte = value & 0x7F
            value >>= 7
            if value:
                out.append(byte | 0x80)
            else:
                out.append(byte)
                break
    return bytes(out)


def deltas_from_positions(positions: List[int]) -> bytes:
    last = 0
    deltas = []
    for pos in positions:
        deltas.append(pos - last)
        last = pos
    return encode_varints(deltas)


def read_fasta_sample(path: Path, max_sequence_chars: Optional[int]):
    headers = bytearray()
    header_lengths: List[int] = []
    event_types = bytearray()
    event_lengths: List[int] = []
    acgt = bytearray()
    n_positions: List[int] = []
    other_positions: List[int] = []
    other_chars = bytearray()
    lowercase_positions: List[int] = []
    original = bytearray()
    total = 0
    records = 0
    seq_lines = 0

    with path.open("rt", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if line.startswith(">"):
                header = line.rstrip("\n\r").encode("utf-8", errors="replace")
                headers.extend(header)
                header_lengths.append(len(header))
                event_types.append(ord("H"))
                event_lengths.append(len(header))
                original.extend(header + b"\n")
                records += 1
                continue

            stripped = line.rstrip("\n\r")
            if max_sequence_chars is not None:
                remaining = max_sequence_chars - total
                if remaining <= 0:
                    break
                stripped = stripped[:remaining]
            if stripped == "":
                event_types.append(ord("S"))
                event_lengths.append(0)
                original.extend(b"\n")
                seq_lines += 1
                continue

            event_types.append(ord("S"))
            event_lengths.append(len(stripped))
            seq_lines += 1
            for raw_ch in stripped:
                ch = raw_ch.upper()
                pos = total
                if raw_ch.islower():
                    lowercase_positions.append(pos)
                if ch in "ACGT":
                    acgt.append(ord(ch))
                elif ch == "N":
                    n_positions.append(pos)
                else:
                    other_positions.append(pos)
                    other_chars.append(ord(raw_ch))
                total += 1
            original.extend(stripped.encode("utf-8", errors="replace") + b"\n")
            if max_sequence_chars is not None and total >= max_sequence_chars:
                break

    side_streams = {
        "headers": bytes(headers),
        "header_lengths": encode_varints(header_lengths),
        "event_types": bytes(event_types),
        "event_lengths": encode_varints(event_lengths),
        "n_position_deltas": deltas_from_positions(n_positions),
        "other_position_deltas": deltas_from_positions(other_positions),
        "other_chars": bytes(other_chars),
        "lowercase_position_deltas": deltas_from_positions(lowercase_positions),
    }
    return {
        "original": bytes(original),
        "acgt": bytes(acgt),
        "side_streams": side_streams,
        "event_types": bytes(event_types),
        "event_lengths_values": event_lengths,
        "header_lengths_values": header_lengths,
        "headers": bytes(headers),
        "n_positions": n_positions,
        "other_positions": other_positions,
        "other_chars": bytes(other_chars),
        "lowercase_positions": lowercase_positions,
        "total_sequence_chars": total,
        "records": records,
        "seq_lines": seq_lines,
    }


def collect_probabilities_for_acgt(args: argparse.Namespace, acgt: bytes):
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
    nll_bits_total = 0.0
    true_prob_sum = 0.0
    start = time.time()

    seq = acgt.decode("ascii")
    chunks = 0
    for start_idx in range(0, len(seq), args.chunk_size):
        chunk = seq[start_idx : start_idx + args.chunk_size]
        if not chunk:
            continue
        chunks += 1
        chunk_lengths.append(len(chunk))
        first_symbols.append(args.alphabet.index(chunk[0]))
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
                true_log_probs = log_probs.gather(1, true_next.unsqueeze(1)).squeeze(1)
                nll_bits_total += float((-true_log_probs / math.log(2)).sum().item())
                true_prob_sum += float(true_log_probs.exp().sum().item())
                prob_chunks.append(probs.cpu().numpy().astype(np.float32))
                symbol_chunks.append(true_next.cpu().numpy().astype(np.uint8))
        if chunks % max(args.progress_every_chunks, 1) == 0:
            predicted = sum(len(x) for x in symbol_chunks)
            elapsed = time.time() - start
            print(
                "[ACGT_COLLECT] "
                f"chunks={chunks} acgt={min(start_idx + args.chunk_size, len(seq))} "
                f"predicted={predicted} "
                f"nll={nll_bits_total / predicted if predicted else 0.0:.6f} "
                f"speed={min(start_idx + args.chunk_size, len(seq)) / elapsed:.1f} acgt/s "
                f"elapsed={elapsed:.1f}s",
                flush=True,
            )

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
    elapsed = time.time() - start
    del model
    if args.device == "cuda":
        torch.cuda.empty_cache()
    return probabilities, symbols, chunk_lengths, first_symbols, nll_bits_total, true_prob_sum, tokenizer, elapsed


def reconstruct_full_fasta(
    acgt_decoded: bytes,
    sample: Dict[str, object],
) -> bytes:
    total = int(sample["total_sequence_chars"])
    full = bytearray(b"?" * total)
    for pos in sample["n_positions"]:
        full[pos] = ord("N")
    other_positions = sample["other_positions"]
    other_chars = sample["other_chars"]
    for pos, ch in zip(other_positions, other_chars):
        full[pos] = ch
    acgt_index = 0
    for pos in range(total):
        if full[pos] == ord("?"):
            full[pos] = acgt_decoded[acgt_index]
            acgt_index += 1
    for pos in sample["lowercase_positions"]:
        full[pos] = ord(chr(full[pos]).lower())

    out = bytearray()
    header_cursor = 0
    seq_cursor = 0
    headers = sample["headers"]
    header_lengths = sample["header_lengths_values"]
    event_lengths = sample["event_lengths_values"]
    header_index = 0
    event_types = sample["event_types"]
    for event_type, length in zip(event_types, event_lengths):
        if event_type == ord("H"):
            header_len = header_lengths[header_index]
            out.extend(headers[header_cursor : header_cursor + header_len])
            out.extend(b"\n")
            header_cursor += header_len
            header_index += 1
        else:
            out.extend(full[seq_cursor : seq_cursor + length])
            out.extend(b"\n")
            seq_cursor += length
    return bytes(out)


def main() -> int:
    args = parse_args()
    start_total = time.time()
    if args.temperature <= 0:
        raise ValueError("--temperature must be > 0")
    if args.alphabet != "ACGT":
        raise ValueError("This archive probe currently expects --alphabet ACGT")
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cdf_bits_list = [int(x.strip()) for x in args.cdf_bits_list.split(",") if x.strip()]

    print("[READ] extracting full FASTA sample and side streams", flush=True)
    sample = read_fasta_sample(Path(args.fasta), args.max_sequence_chars)
    original = sample["original"]
    acgt = sample["acgt"]
    total_bases = int(sample["total_sequence_chars"])
    original_sha = hashlib.sha256(original).hexdigest()
    acgt_sha = hashlib.sha256(acgt).hexdigest()
    print(
        "[READ] "
        f"total={total_bases} acgt={len(acgt)} "
        f"n={len(sample['n_positions'])} other={len(sample['other_positions'])} "
        f"records={sample['records']} seq_lines={sample['seq_lines']}",
        flush=True,
    )

    (
        probabilities,
        symbols,
        chunk_lengths,
        first_symbols,
        nll_bits_total,
        true_prob_sum,
        tokenizer,
        collect_elapsed,
    ) = collect_probabilities_for_acgt(args, acgt)

    side_components: Dict[str, ArchiveComponent] = {}
    side_payload_total = 0
    for name, data in sample["side_streams"].items():
        component, payload = choose_component(
            name,
            data,
            total_bases,
            args.compression_method,
            out_dir,
            args.write_archive_components,
        )
        side_components[name] = component
        side_payload_total += len(payload)

    first_component, first_payload = choose_component(
        "first_acgt_symbols",
        bytes(first_symbols),
        total_bases,
        args.compression_method,
        out_dir,
        args.write_archive_components,
    )

    results: List[ArchiveResult] = []
    for cdf_bits in cdf_bits_list:
        range_start = time.time()
        total_freq = 1 << cdf_bits
        print(f"[RANGE] cdf_bits={cdf_bits} quantizing", flush=True)
        counts = quantize_counts(probabilities, cdf_bits)
        true_counts = counts[np.arange(len(symbols)), symbols] if len(symbols) else np.array([])
        quantized_nll = (
            float((-np.log2(true_counts.astype(np.float64) / total_freq)).sum())
            if len(symbols)
            else 0.0
        )
        print(f"[RANGE] cdf_bits={cdf_bits} encoding {len(symbols)} symbols", flush=True)
        encoded = encode_range(symbols, counts, total_freq)
        if args.write_archive_components:
            (out_dir / f"acgt_range_cdf{cdf_bits}.bin").write_bytes(encoded)
        print(f"[RANGE] cdf_bits={cdf_bits} decoding", flush=True)
        decoded_symbols = decode_range(encoded, counts, total_freq)
        acgt_decoded = reconstruct_sequence(
            decoded_symbols,
            first_symbols,
            chunk_lengths,
            args.alphabet,
        )
        restored = reconstruct_full_fasta(acgt_decoded, sample)
        restored_sha = hashlib.sha256(restored).hexdigest()
        roundtrip_ok = restored_sha == original_sha
        archive_bytes = len(encoded) + len(first_payload) + side_payload_total
        result = ArchiveResult(
            cdf_bits=cdf_bits,
            main_range_bytes=len(encoded),
            main_range_bits_per_acgt_base=(
                len(encoded) * 8 / len(acgt) if acgt else 0.0
            ),
            main_range_bits_per_total_base=(
                len(encoded) * 8 / total_bases if total_bases else 0.0
            ),
            first_symbols_component=first_component,
            side_components=side_components,
            archive_total_bytes=archive_bytes,
            archive_total_bits_per_total_base=(
                archive_bytes * 8 / total_bases if total_bases else 0.0
            ),
            archive_total_bits_per_acgt_base=(
                archive_bytes * 8 / len(acgt) if acgt else 0.0
            ),
            float_nll_bits_per_acgt_base=(
                nll_bits_total / len(acgt) if acgt else 0.0
            ),
            float_nll_bits_per_total_base=(
                nll_bits_total / total_bases if total_bases else 0.0
            ),
            quantized_nll_bits_per_acgt_base=(
                quantized_nll / len(acgt) if acgt else 0.0
            ),
            quantized_nll_bits_per_total_base=(
                quantized_nll / total_bases if total_bases else 0.0
            ),
            overhead_vs_float_nll_bits_per_total_base=(
                archive_bytes * 8 / total_bases - nll_bits_total / total_bases
                if total_bases
                else 0.0
            ),
            roundtrip_ok=roundtrip_ok,
            restored_sha256=restored_sha,
        )
        results.append(result)
        print(
            "[ARCHIVE_RESULT] "
            f"cdf_bits={cdf_bits} "
            f"archive={result.archive_total_bits_per_total_base:.6f} bits/total-base "
            f"main={result.main_range_bits_per_acgt_base:.6f} bits/acgt-base "
            f"nll_total={result.float_nll_bits_per_total_base:.6f} "
            f"overhead={result.overhead_vs_float_nll_bits_per_total_base:.6f} "
            f"roundtrip={roundtrip_ok} "
            f"elapsed={time.time() - range_start:.1f}s",
            flush=True,
        )

    summary = FullArchiveSummary(
        model_path=args.model,
        fasta_path=args.fasta,
        max_sequence_chars=args.max_sequence_chars,
        alphabet=args.alphabet,
        chunk_size=args.chunk_size,
        temperature=args.temperature,
        total_sequence_chars=total_bases,
        acgt_bases=len(acgt),
        n_bases=len(sample["n_positions"]),
        other_bases=len(sample["other_positions"]),
        lowercase_bases=len(sample["lowercase_positions"]),
        records=int(sample["records"]),
        seq_lines=int(sample["seq_lines"]),
        chunks=len(chunk_lengths),
        predicted_acgt_bases=len(symbols),
        original_sha256=original_sha,
        acgt_sha256=acgt_sha,
        mean_true_probability=true_prob_sum / len(symbols) if len(symbols) else 0.0,
        elapsed_collect_sec=collect_elapsed,
        elapsed_total_sec=time.time() - start_total,
        collect_acgt_bases_per_sec=len(acgt) / collect_elapsed if collect_elapsed > 0 else 0.0,
        results=results,
    )

    json_path = out_dir / "full_fasta_range_archive_summary.json"
    json_path.write_text(
        json.dumps(asdict(summary), indent=2, sort_keys=True),
        encoding="utf-8",
    )
    tsv_path = out_dir / "full_fasta_range_archive_summary.tsv"
    with tsv_path.open("wt", encoding="utf-8") as handle:
        handle.write(
            "cdf_bits\tarchive_bits_total_base\tmain_bits_acgt_base\t"
            "main_bits_total_base\tfloat_nll_total_base\toverhead_total_base\t"
            "archive_bytes\troundtrip_ok\n"
        )
        for result in results:
            handle.write(
                f"{result.cdf_bits}\t"
                f"{result.archive_total_bits_per_total_base:.9f}\t"
                f"{result.main_range_bits_per_acgt_base:.9f}\t"
                f"{result.main_range_bits_per_total_base:.9f}\t"
                f"{result.float_nll_bits_per_total_base:.9f}\t"
                f"{result.overhead_vs_float_nll_bits_per_total_base:.9f}\t"
                f"{result.archive_total_bytes}\t"
                f"{result.roundtrip_ok}\n"
            )
    print(f"Wrote {json_path}")
    print(f"Wrote {tsv_path}")
    return 0 if all(item.roundtrip_ok for item in results) else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("Interrupted", file=sys.stderr)
        raise SystemExit(130)
