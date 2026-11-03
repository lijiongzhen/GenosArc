"""Byte-preserving genomic FASTA input contract, independent of model code."""

from __future__ import annotations

from dataclasses import dataclass
from typing import BinaryIO, Iterator


INPUT_CONTRACT = "genosarc-fasta-input-v1"
DNA_IUPAC = b"ACGTRYSWKMBDHVNacgtryswkmbdhvn"
LINE_ENDINGS = (b"", b"\n", b"\r\n")


@dataclass(frozen=True)
class FastaLine:
    content: bytes
    ending: bytes
    offset: int
    name: str | None
    raw: bytes


def iter_fasta_lines(handle: BinaryIO) -> Iterator[FastaLine]:
    """Validate records and yield original line content and terminators."""
    names: set[str] = set()
    offset = 0
    for number, raw in enumerate(handle, 1):
        if raw.endswith(b"\r\n"):
            content, ending = raw[:-2], b"\r\n"
        elif raw.endswith(b"\n"):
            content, ending = raw[:-1], b"\n"
        else:
            content, ending = raw, b""
        context = f"FASTA line {number}, byte {offset}"
        if b"\r" in content:
            raise ValueError(f"{context}: bare CR is unsupported; use LF or CRLF")
        name = None
        if content.startswith(b">"):
            try:
                title = content[1:].decode("utf-8", errors="strict")
            except UnicodeDecodeError as exc:
                raise ValueError(f"{context}: header is not valid UTF-8") from exc
            if any(value < 32 and value != 9 or value == 127 for value in content):
                raise ValueError(f"{context}: control character in header")
            fields = title.split(maxsplit=1)
            if not fields:
                raise ValueError(f"{context}: empty FASTA record name")
            name = fields[0]
            if name in names:
                raise ValueError(f"{context}: duplicate FASTA record name {name!r}")
            names.add(name)
        elif content:
            if not names:
                raise ValueError(f"{context}: sequence data occurs before the first FASTA header")
            invalid = content.translate(None, DNA_IUPAC)
            if invalid:
                bad = invalid[0]
                column = content.index(bad)
                raise ValueError(
                    f"{context}, column {column + 1}: unsupported sequence byte 0x{bad:02x}; "
                    "expected ASCII DNA IUPAC symbols"
                )
        yield FastaLine(content, ending, offset, name, raw)
        offset += len(raw)
    if not names:
        raise ValueError("FASTA contains no records")
