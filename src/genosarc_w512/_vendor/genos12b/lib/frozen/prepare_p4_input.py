#!/usr/bin/env python3
"""Create a named engineering fixture from one continuous reference interval."""
from __future__ import annotations

import argparse
import gzip
import hashlib
from pathlib import Path

from fasta_adapter import file_sha, iter_fasta_lines, write_json


def selected_interval(source: Path, contig: str, start: int, bases: int) -> bytes:
    if not contig or min(start, bases) <= 0:
        raise ValueError("contig and positive 1-based start/length are required")
    left, right = start - 1, start - 1 + bases
    fai = Path(str(source) + ".fai")
    if source.suffix != ".gz" and fai.is_file():
        with fai.open() as index, source.open("rb") as handle:
            for row in index:
                name, length, offset, width, stride = row.split()[:5]
                if name != contig:
                    continue
                length, offset, width, stride = map(int, (length, offset, width, stride))
                if right > length:
                    raise ValueError(f"requested {contig}:{start}-{right} exceeds length {length}")
                if width <= 0 or stride - width not in (0, 1, 2):
                    raise ValueError("invalid FAI line geometry")
                handle.seek(offset + left // width * stride + left % width)
                sequence = bytearray()
                position = left
                while position < right:
                    amount = min(right - position, width - position % width)
                    chunk = handle.read(amount)
                    if len(chunk) != amount or b"\n" in chunk or b"\r" in chunk:
                        raise ValueError("FAI does not match FASTA")
                    sequence.extend(chunk)
                    position += amount
                    if position < right:
                        ending = handle.read(stride - width)
                        if ending != {0: b"", 1: b"\n", 2: b"\r\n"}[stride - width]:
                            raise ValueError("FAI line endings do not match FASTA")
                return bytes(sequence)
        raise ValueError(f"contig {contig!r} not found in {fai}")
    else:
        opener = gzip.open if source.suffix == ".gz" else open
        with opener(source, "rb") as handle:
            active = False
            position = 0
            sequence = bytearray()
            for line in iter_fasta_lines(handle):
                if line.name is not None:
                    if active:
                        break
                    active = line.name == contig
                elif active:
                    end = position + len(line.content)
                    if end > left:
                        sequence.extend(line.content[max(0, left - position):right - position])
                    position = end
                    if position >= right:
                        return bytes(sequence)
        raise ValueError(f"contig {contig!r} missing or interval {start}-{right} exceeds its length")


def prepare(source: Path, output: Path, bases: int, contig: str, start: int):
    output.parent.mkdir(parents=True, exist_ok=True)
    manifest = output.with_suffix(".manifest.json")
    if output.exists() or manifest.exists():
        raise FileExistsError(f"refusing to overwrite fixture or manifest: {output}")
    pending = output.with_suffix(".partial")
    try:
        sequence = selected_interval(source, contig, start, bases)
        end = start + len(sequence) - 1
        selected = [dict(record=contig, start_1based=start, end_1based=end,
                         sequence_sha256=hashlib.sha256(sequence).hexdigest())]
        with pending.open("xb") as handle:
            handle.write(f">p4_real_0 source={contig}:{start}-{end}\n".encode())
            for offset in range(0, len(sequence), 80):
                handle.write(sequence[offset:offset + 80] + b"\n")
            # Engineering-only records exercise the wrapper in the same GPU job.
            handle.write(
                b">p4_boundary_n_only\r\nNNnnNNNnnn\r\n"
                b">p4_boundary_iupac trailing spaces  \nAcGtNnRYSWKMBDHVryswkmbdhv\r\n\n"
                b">p4_boundary_one_base\nA\n"
                b">p4_boundary_empty\r\n"
                b">p4_boundary_short\nTg\n"
                b">p4_boundary_unterminated\r\nacGTNry"
            )
        # The rc5 parser validates the whole fixture, including source alphabet.
        with pending.open("rb") as handle:
            for _ in iter_fasta_lines(handle):
                pass
        pending.rename(output)
        value = dict(
            purpose="P4 engineering fixture; not a full reference assembly or biological benchmark",
            source_fasta=str(source.resolve()), selected_intervals=selected,
            real_sequence_bases=bases, synthetic_boundary_records=6,
            coordinate_system="1-based inclusive",
            selection="single continuous reference interval; retain N, IUPAC and case without filtering",
            fasta=str(output.resolve()), fasta_bytes=output.stat().st_size,
            fasta_sha256=file_sha(output),
        )
        write_json(manifest, value)
        print(f"[PREPARED] {output} sha256={value['fasta_sha256']}", flush=True)
    except BaseException:
        pending.unlink(missing_ok=True)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--bases", type=int, default=100_663_296)
    parser.add_argument("--contig", default="chr12")
    parser.add_argument("--start", type=int, default=30_000_001, help="1-based inclusive start")
    args = parser.parse_args()
    if min(args.bases, args.start) <= 0:
        parser.error("sequence length and start must be positive")
    prepare(args.source, args.output, args.bases, args.contig, args.start)


if __name__ == "__main__":
    main()
