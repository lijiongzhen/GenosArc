"""Preserve source FASTA layout and assemble it from independently restored chunks."""

from __future__ import annotations

import argparse
import bisect
import gzip
import hashlib
import io
import json
import os
import tempfile
from pathlib import Path

from .fasta_input import DNA_IUPAC, INPUT_CONTRACT, LINE_ENDINGS, iter_fasta_lines
from .schema import validate


LAYOUT_FORMAT = "genosarc-source-layout-v1"
INDEX_FORMAT = "genosarc-source-sequence-index-v1"
ASSEMBLY_FORMAT = "genosarc-source-assembly-v1"
BUFFER_SIZE = 1024 * 1024


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for data in iter(lambda: handle.read(BUFFER_SIZE), b""):
            digest.update(data)
    return digest.hexdigest()


def _write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")


def _relative_file(root: Path, relative: str) -> Path:
    path = Path(relative)
    resolved = (root / path).resolve()
    if path.is_absolute() or ".." in path.parts or not resolved.is_relative_to(root.resolve()):
        raise ValueError(f"file escapes the bundle directory: {relative!r}")
    return resolved


def _publish_new(temporary: Path, destination: Path) -> None:
    # A hard link publishes atomically and refuses to replace an existing result.
    os.link(temporary, destination)
    temporary.unlink()


def save_source_layout(
    source: Path,
    out_dir: Path,
    chunk_size: int = 27_000_000,
    checkpoint_stride: int = BUFFER_SIZE,
    expected_source_sha256: str | None = None,
) -> dict:
    """Stream the source once; store layout events, sequence hashes and seek checkpoints."""
    if chunk_size <= 0 or checkpoint_stride <= 0:
        raise ValueError("chunk size and checkpoint stride must be positive")
    out_dir.mkdir(parents=True, exist_ok=True)
    names = ("source_layout.events.jsonl.gz", "source_sequence_index.json", "source_layout.json")
    if any((out_dir / name).exists() for name in names):
        raise FileExistsError("source layout already exists; use a new output directory")
    records, chunks, seek_records = [], [], []
    source_hash, event_hash = hashlib.sha256(), hashlib.sha256()
    source_bytes = event_bytes = line_count = 0
    current = None
    record_hash, chunk_hash = hashlib.sha256(), hashlib.sha256()
    chunk_start = chunk_length = next_checkpoint = 0
    pending = None

    with tempfile.TemporaryDirectory(prefix=".source-layout-", dir=out_dir) as temporary:
        staging = Path(temporary)
        with (staging / names[0]).open("wb") as raw_events, gzip.GzipFile(
            filename="", mode="wb", fileobj=raw_events, mtime=0, compresslevel=6
        ) as events:

            def emit(event: dict) -> None:
                nonlocal event_bytes
                data = (json.dumps(event, separators=(",", ":"), ensure_ascii=True) + "\n").encode()
                event_hash.update(data)
                event_bytes += len(data)
                events.write(data)

            def flush_lines() -> None:
                nonlocal pending
                if pending is not None:
                    emit(pending)
                    pending = None

            def finish_chunk() -> None:
                nonlocal chunk_start, chunk_length, chunk_hash
                if not chunk_length:
                    return
                number = len(chunks)
                chunks.append({
                    "chunk_id": number,
                    "record_index": current["record_index"],
                    "contig": current["name"],
                    "start0": chunk_start,
                    "end0": chunk_start + chunk_length,
                    "length": chunk_length,
                    "sequence_sha256": chunk_hash.hexdigest(),
                    "decoded_fasta": f"cases/chunk{number:05d}/decoded.fa",
                })
                chunk_start += chunk_length
                chunk_length, chunk_hash = 0, hashlib.sha256()

            def finish_record() -> None:
                if current is not None:
                    finish_chunk()
                    current["sequence_sha256"] = record_hash.hexdigest()

            with source.open("rb") as handle:
                for line in iter_fasta_lines(handle):
                    source_hash.update(line.raw)
                    source_bytes += len(line.raw)
                    line_count += 1
                    ending = LINE_ENDINGS.index(line.ending)
                    if line.name is not None:
                        flush_lines()
                        finish_record()
                        current = {
                            "record_index": len(records), "name": line.name,
                            "length": 0, "sequence_sha256": "",
                        }
                        records.append(current)
                        seek_records.append({"name": line.name, "length": 0, "checkpoints": []})
                        record_hash = hashlib.sha256()
                        chunk_start = chunk_length = next_checkpoint = 0
                        emit({"kind": "header", "content": line.content.decode("utf-8"), "ending": ending})
                        continue
                    length = len(line.content)
                    if pending is not None and pending["length"] == length and pending["ending"] == ending:
                        pending["repeat"] += 1
                    else:
                        flush_lines()
                        pending = {"kind": "sequence", "length": length, "repeat": 1, "ending": ending}
                    if current is None:
                        continue  # Leading blank lines are part of the original layout.
                    position = current["length"]
                    while next_checkpoint < position + length:
                        seek_records[-1]["checkpoints"].append(
                            [next_checkpoint, line.offset + next_checkpoint - position]
                        )
                        next_checkpoint += checkpoint_stride
                    record_hash.update(line.content)
                    offset = 0
                    while offset < length:
                        take = min(length - offset, chunk_size - chunk_length)
                        chunk_hash.update(line.content[offset : offset + take])
                        chunk_length += take
                        offset += take
                        if chunk_length == chunk_size:
                            finish_chunk()
                    current["length"] += length
                    seek_records[-1]["length"] += length
            flush_lines()
            finish_record()
        source_sha = source_hash.hexdigest()
        if expected_source_sha256 and source_sha != expected_source_sha256:
            raise ValueError(f"source SHA256 mismatch: {source_sha} != {expected_source_sha256}")
        layout = {
            "format": LAYOUT_FORMAT, "input_contract": INPUT_CONTRACT,
            "source_bytes": source_bytes, "source_sha256": source_sha,
            "source_lines": line_count, "records": records, "chunks": chunks,
            "events": {
                "path": names[0], "compression": "gzip", "raw_bytes": event_bytes,
                "raw_sha256": event_hash.hexdigest(),
                "stored_bytes": (staging / names[0]).stat().st_size,
                "stored_sha256": file_sha256(staging / names[0]),
            },
        }
        validate(layout, "source-layout")
        _write_json(staging / names[1], {
            "format": INDEX_FORMAT, "source_bytes": source_bytes,
            "source_sha256": source_sha, "records": seek_records,
        })
        _write_json(staging / names[2], layout)
        published = []
        try:
            for name in names:
                _publish_new(staging / name, out_dir / name)
                published.append(out_dir / name)
        except Exception:
            for path in published:
                path.unlink()
            raise
    return layout


def read_source_region(source: Path, index: dict, contig: str, start0: int, end0: int) -> bytes:
    """Read a planned interval without assuming fixed line widths or terminators."""
    if index.get("format") != INDEX_FORMAT or source.stat().st_size != index["source_bytes"]:
        raise ValueError("source sequence index or source file size mismatch")
    row = next((item for item in index["records"] if item["name"] == contig), None)
    if row is None or not 0 <= start0 < end0 <= row["length"]:
        raise ValueError("requested source interval is outside contig bounds")
    checkpoints = row["checkpoints"]
    slot = bisect.bisect_right([item[0] for item in checkpoints], start0) - 1
    if slot < 0:
        raise ValueError("source sequence index has no initial checkpoint")
    position, offset = checkpoints[slot]
    result = bytearray()
    with source.open("rb") as handle:
        handle.seek(offset)
        while position < end0:
            raw = handle.read(min(BUFFER_SIZE, end0 - position))
            if not raw:
                raise ValueError("source ended before the requested interval")
            data = raw.translate(None, b"\r\n")
            if data.translate(None, DNA_IUPAC):
                raise ValueError("source sequence index encountered non-sequence bytes")
            skip = max(0, start0 - position)
            result.extend(data[skip:])
            position += len(data)
    return bytes(result)


def load_layout(path: Path) -> dict:
    layout = json.loads(path.read_text(encoding="utf-8"))
    validate(layout, "source-layout")
    records = layout["records"]
    if [row["record_index"] for row in records] != list(range(len(records))):
        raise ValueError("source layout record indices must follow original order")
    if len({row["name"] for row in records}) != len(records):
        raise ValueError("source layout has duplicate record names")
    chunks = sorted(layout["chunks"], key=lambda row: (row["record_index"], row["start0"]))
    if sorted(row["chunk_id"] for row in chunks) != list(range(len(chunks))):
        raise ValueError("source layout chunk identifiers must be unique and dense")
    if len({row["decoded_fasta"] for row in chunks}) != len(chunks):
        raise ValueError("source layout reuses a restored chunk path")
    covered = [0] * len(records)
    for chunk in chunks:
        number = chunk["record_index"]
        if number >= len(records) or chunk["contig"] != records[number]["name"]:
            raise ValueError("source layout chunk refers to an unknown record")
        if chunk["start0"] != covered[number] or chunk["end0"] - chunk["start0"] != chunk["length"]:
            raise ValueError("source layout chunk coverage contains a gap or overlap")
        covered[number] = chunk["end0"]
    if covered != [row["length"] for row in records]:
        raise ValueError("source layout chunk coverage differs from record lengths")
    return layout


class _RestoredRecord:
    def __init__(self, root: Path, chunks: list[dict]):
        self.root, self.chunks = root, iter(chunks)
        self.data, self.offset = b"", 0
        self.digest, self.length = hashlib.sha256(), 0

    def take(self, length: int) -> bytes:
        result = bytearray()
        while len(result) < length:
            if self.offset == len(self.data):
                chunk = next(self.chunks, None)
                if chunk is None:
                    raise ValueError("restored chunks ended before the source record")
                data = bytearray()
                headers = 0
                path = _relative_file(self.root, chunk["decoded_fasta"])
                with path.open("rb") as handle:
                    for line in iter_fasta_lines(handle):
                        if line.name is not None:
                            headers += 1
                        else:
                            data.extend(line.content)
                        if len(data) > chunk["length"]:
                            raise ValueError(f"restored chunk length mismatch: {path}")
                if headers != 1 or len(data) != chunk["length"]:
                    raise ValueError(f"restored chunk must contain exactly one complete sequence: {path}")
                if hashlib.sha256(data).hexdigest() != chunk["sequence_sha256"]:
                    raise ValueError(f"restored chunk sequence SHA256 mismatch: {path}")
                self.data, self.offset = bytes(data), 0
            take = min(length - len(result), len(self.data) - self.offset)
            result.extend(self.data[self.offset : self.offset + take])
            self.offset += take
        self.digest.update(result)
        self.length += len(result)
        return bytes(result)

    def finish(self, record: dict) -> None:
        if self.offset != len(self.data) or next(self.chunks, None) is not None:
            raise ValueError("restored chunks contain unconsumed sequence")
        if self.length != record["length"] or self.digest.hexdigest() != record["sequence_sha256"]:
            raise ValueError("restored record length or sequence SHA256 mismatch")


def _files_equal(left: Path, right: Path) -> bool:
    with left.open("rb") as first, right.open("rb") as second:
        while True:
            a, b = first.read(BUFFER_SIZE), second.read(BUFFER_SIZE)
            if a != b:
                return False
            if not a:
                return True


def assemble_fasta(
    layout_path: Path, chunks_root: Path, output: Path,
    report: Path | None = None, reference: Path | None = None,
) -> dict:
    """Restore original bytes from layout plus decoded sequence, never from the source."""
    report = report or output.with_suffix(output.suffix + ".assembly.json")
    if output.resolve() == report.resolve():
        raise ValueError("assembly output and report must use different paths")
    if output.exists() or report.exists():
        raise FileExistsError("assembly output or report already exists; use a new path")
    output.parent.mkdir(parents=True, exist_ok=True)
    report.parent.mkdir(parents=True, exist_ok=True)
    status = {"format": ASSEMBLY_FORMAT, "complete": False, "output": str(output.resolve()),
              "source_input_used_for_reconstruction": False}
    temporary = None
    try:
        layout = load_layout(layout_path)
        events = layout["events"]
        event_path = _relative_file(layout_path.parent, events["path"])
        if event_path.stat().st_size != events["stored_bytes"] or file_sha256(event_path) != events["stored_sha256"]:
            raise ValueError("source layout event blob SHA256 or size mismatch")
        by_record = [[] for _ in layout["records"]]
        for chunk in sorted(layout["chunks"], key=lambda item: (item["record_index"], item["start0"])):
            _relative_file(chunks_root, chunk["decoded_fasta"])
            by_record[chunk["record_index"]].append(chunk)
        fd, name = tempfile.mkstemp(prefix=f".{output.name}.", suffix=".tmp", dir=output.parent)
        temporary = Path(name)
        current, cursor = None, None
        record_number = written = lines = raw_bytes = 0
        raw_hash = hashlib.sha256()
        terminal_seen = False
        with os.fdopen(fd, "wb") as target, gzip.open(event_path, "rb") as source:
            for raw in source:
                raw_hash.update(raw)
                raw_bytes += len(raw)
                if raw_bytes > events["raw_bytes"] or terminal_seen:
                    raise ValueError("source layout has excess or post-EOF events")
                event = json.loads(raw)
                ending_code = event["ending"]
                if type(ending_code) is not int or ending_code not in range(3):
                    raise ValueError("invalid source layout line ending")
                ending = LINE_ENDINGS[ending_code]
                terminal_seen = ending_code == 0
                if event["kind"] == "header":
                    if cursor is not None:
                        cursor.finish(current)
                    if record_number >= len(layout["records"]):
                        raise ValueError("source layout has excess headers")
                    content = event["content"].encode("utf-8")
                    parsed = list(iter_fasta_lines(io.BytesIO(content + ending)))
                    current = layout["records"][record_number]
                    if len(parsed) != 1 or parsed[0].name != current["name"]:
                        raise ValueError("source layout header does not match original record order")
                    cursor = _RestoredRecord(chunks_root, by_record[record_number])
                    record_number += 1
                    target.write(content + ending)
                    written += len(content) + len(ending)
                    lines += 1
                elif event["kind"] == "sequence":
                    length, repeat = event["length"], event["repeat"]
                    if type(length) is not int or type(repeat) is not int or length < 0 or repeat < 1:
                        raise ValueError("invalid source layout sequence run")
                    if terminal_seen and repeat != 1:
                        raise ValueError("a non-terminated line must be the final source line")
                    if cursor is None and length:
                        raise ValueError("source layout has sequence before its first header")
                    if lines + repeat > layout["source_lines"] or written + (length + len(ending)) * repeat > layout["source_bytes"]:
                        raise ValueError("source layout exceeds declared source size")
                    for _ in range(repeat):
                        target.write(cursor.take(length) if cursor is not None else b"")
                        target.write(ending)
                    written += (length + len(ending)) * repeat
                    lines += repeat
                else:
                    raise ValueError("unknown source layout event")
        if cursor is not None:
            cursor.finish(current)
        if record_number != len(layout["records"]) or lines != layout["source_lines"]:
            raise ValueError("source layout header or line count mismatch")
        if raw_bytes != events["raw_bytes"] or raw_hash.hexdigest() != events["raw_sha256"]:
            raise ValueError("source layout raw event SHA256 or size mismatch")
        restored_sha = file_sha256(temporary)
        if temporary.stat().st_size != layout["source_bytes"] or restored_sha != layout["source_sha256"]:
            raise ValueError("assembled full source FASTA SHA256 or size mismatch")
        reference_equal = None
        if reference is not None:
            reference_equal = _files_equal(temporary, reference)
            if not reference_equal:
                raise ValueError("assembled FASTA differs from the external reference bytes")
        status.update({
            "complete": True, "source_bytes": layout["source_bytes"],
            "source_sha256": layout["source_sha256"], "restored_bytes": temporary.stat().st_size,
            "restored_sha256": restored_sha, "records": len(layout["records"]),
            "chunks": len(layout["chunks"]), "reference_bytes_equal": reference_equal,
            "layout_metadata_sha256": file_sha256(layout_path),
            "layout_events_sha256": events["stored_sha256"],
        })
        _publish_new(temporary, output)
        temporary = None
        _write_json(report, status)
        return status
    except Exception as exc:
        status.update({"complete": False, "error": f"{type(exc).__name__}: {exc}"})
        _write_json(report, status)
        raise
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def save_main() -> int:
    parser = argparse.ArgumentParser(description="Save original FASTA layout without copying its sequence.")
    parser.add_argument("--input", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--chunk-size", type=int, default=27_000_000)
    args = parser.parse_args()
    layout = save_source_layout(Path(args.input), Path(args.out_dir), args.chunk_size)
    print(json.dumps({key: layout[key] for key in ("format", "source_bytes", "source_sha256")}, indent=2))
    return 0


def assemble_main() -> int:
    parser = argparse.ArgumentParser(description="Assemble source FASTA bytes from layout and restored chunks.")
    parser.add_argument("--layout", required=True)
    parser.add_argument("--chunks-root", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--report")
    parser.add_argument("--reference", help="Optional final byte comparison; never read to reconstruct layout.")
    args = parser.parse_args()
    result = assemble_fasta(
        Path(args.layout), Path(args.chunks_root), Path(args.output),
        Path(args.report) if args.report else None,
        Path(args.reference) if args.reference else None,
    )
    print(json.dumps(result, indent=2))
    return 0


def verify_whole_file_assembly(root: Path, plan: dict) -> dict:
    """Recheck on-disk evidence; a stored complete flag alone never passes this gate."""
    layout_path = _relative_file(root, plan["source_layout"])
    layout_sha = file_sha256(layout_path)
    if layout_sha != plan["source_layout_sha256"]:
        raise ValueError("source layout metadata differs from the frozen cluster plan")
    layout = load_layout(layout_path)
    report = json.loads((root / "whole_file_assembly.json").read_text(encoding="utf-8"))
    output = root / "whole_genome_restored.fa"
    if (
        report.get("format") != ASSEMBLY_FORMAT
        or report.get("complete") is not True
        or report.get("source_input_used_for_reconstruction") is not False
        or report.get("reference_bytes_equal") is not True
        or report.get("layout_metadata_sha256") != layout_sha
        or report.get("chunks") != len(plan["rows"])
        or report.get("records") != len(layout["records"])
    ):
        raise ValueError("whole-file assembly report is absent, incomplete or inconsistent")
    for key in ("source_bytes", "source_sha256"):
        if report.get(key) != plan[key] or layout[key] != plan[key]:
            raise ValueError(f"whole-file assembly {key} differs from the frozen source")
    if report.get("restored_bytes") != plan["source_bytes"] or report.get("restored_sha256") != plan["source_sha256"]:
        raise ValueError("whole-file assembly report does not establish source byte equality")
    if output.stat().st_size != plan["source_bytes"] or file_sha256(output) != plan["source_sha256"]:
        raise ValueError("restored source file on disk fails SHA256 or size verification")
    event_path = _relative_file(layout_path.parent, layout["events"]["path"])
    if (
        event_path.stat().st_size != layout["events"]["stored_bytes"]
        or file_sha256(event_path) != layout["events"]["stored_sha256"]
        or report.get("layout_events_sha256") != layout["events"]["stored_sha256"]
    ):
        raise ValueError("source layout events changed after assembly")
    return {"source_layout_bytes": layout_path.stat().st_size + event_path.stat().st_size,
            "restored_bytes": output.stat().st_size, "restored_sha256": plan["source_sha256"]}
