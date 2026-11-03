"""Deterministic input bytes; their digests are frozen in manifest.json."""

from dataclasses import dataclass
import hashlib
import itertools


@dataclass(frozen=True)
class Case:
    case_id: str
    data: bytes
    expectation: str = "accept"
    error_contains: str = ""


def wrapped(sequence: bytes, widths: tuple[int, ...]) -> list[bytes]:
    lines = []
    position = 0
    for width in itertools.cycle(widths):
        if position >= len(sequence):
            break
        lines.append(sequence[position : position + width])
        position += width
    return lines


def cases() -> list[Case]:
    result = []
    for eol, final, width, alphabet in itertools.product(
        ("lf", "crlf", "mixed"), (True, False), ("fixed", "variable"), ("acgt", "iupac")
    ):
        sequence = b"ACGT" * 53 if alphabet == "acgt" else b"ACGTNRYWSKMBDHVacgtnrywskmbdhv" * 7
        lines = [b">chr1 description with spaces  "] + wrapped(
            sequence, (60,) if width == "fixed" else (1, 3, 17, 64, 2, 23)
        )
        endings = (b"\n",) if eol == "lf" else (b"\r\n",) if eol == "crlf" else (b"\r\n", b"\n")
        raw = b"".join(
            line + (endings[index % len(endings)] if final or index < len(lines) - 1 else b"")
            for index, line in enumerate(lines)
        )
        result.append(Case(f"layout_{eol}_{'final' if final else 'no_final'}_{width}_{alphabet}", raw))
    structures = {
        "header_ascii": b">chr1\tlong description | key=value  \nACgtNN\n",
        "header_utf8": ">chr1 中文说明 café\t保留空格  \r\nACgtNN\r\n".encode("utf-8"),
        "multiple_records": b">chr1 first\nAcgT\n>chr2 second\r\nNRyn\r\n>chr3\nG",
        "empty_first": b">empty\n>chr1\nACGT\n",
        "empty_middle": b">chr1\nACGT\n>empty\n>chr2\nNN\n",
        "empty_last": b">chr1\nACGT\n>empty",
        "all_records_empty": b">empty1\r\n>empty2",
        "n_only": b">chr1\nNNnnNN\r\nNn",
        "iupac_only": b">chr1\r\nRYSWKMBDHVryswkmbdhv\n",
        "blank_leading": b"\r\n\n>chr1\nACGT\n",
        "blank_internal": b">chr1\nAC\r\n\nGT\n",
        "blank_trailing": b">chr1\nACGT\n\r\n\n",
    }
    result.extend(Case(name, raw) for name, raw in structures.items())
    negative = {
        "empty_file": (b"", "no records"),
        "blank_only": (b"\n\r\n", "no records"),
        "before_header": (b"ACGT\n>chr1\nNN\n", "before the first"),
        "empty_identifier": (b"> \t\nACGT\n", "empty FASTA record name"),
        "duplicate_identifiers": (b">chr1 one\nAC\n>chr1 two\nGT\n", "duplicate"),
        "invalid_utf8_header": (b">chr1 \xff\nACGT\n", "valid UTF-8"),
        "header_control": (b">chr1\x00desc\nACGT\n", "control character"),
        "nonascii_sequence": (">chr1\nAC中GT\n".encode(), "unsupported sequence byte"),
        "bom": (b"\xef\xbb\xbf>chr1\nACGT\n", "before the first"),
        "bare_cr": (b">chr1\rACGT\r", "bare CR"),
        "sequence_space": (b">chr1\n AC GT \n", "unsupported sequence byte"),
        "sequence_tab": (b">chr1\nAC\tGT\n", "unsupported sequence byte"),
        "sequence_nul": (b">chr1\nAC\x00GT\n", "unsupported sequence byte"),
        "sequence_question": (b">chr1\nAC?GT\n", "unsupported sequence byte"),
        "sequence_gap": (b">chr1\nAC-GT\n", "unsupported sequence byte"),
        "sequence_dot": (b">chr1\nAC.GT\n", "unsupported sequence byte"),
        "sequence_star": (b">chr1\nAC*GT\n", "unsupported sequence byte"),
        "sequence_non_iupac": (b">chr1\nACZGT\n", "unsupported sequence byte"),
    }
    result.extend(Case(name, raw, "reject", error) for name, (raw, error) in negative.items())
    for size in (63, 64, 65, 4095, 4096, 4097, 8191, 8192, 8193, 1314815, 1314816, 1314817):
        sequence = (b"ACGT" * ((size + 3) // 4))[:size]
        # Side symbols shift original coordinates without changing ACGT block sizes.
        sequence = sequence[:64] + b"nRY" + sequence[64:4096] + b"Nry" + sequence[4096:]
        raw = b">boundary\r\n" + b"\r\n".join(wrapped(sequence, (60,)))
        result.append(Case(f"acgt_length_{size}", raw))
    return result


def manifest() -> dict:
    return {
        "format": "genosarc-fasta-boundary-cases-v1",
        "input_contract": "genosarc-fasta-input-v1",
        "cases": [
            {"case_id": case.case_id, "expectation": case.expectation,
             "error_contains": case.error_contains, "input_bytes": len(case.data),
             "input_sha256": hashlib.sha256(case.data).hexdigest()}
            for case in cases()
        ],
    }
