# GenosArc archive format v2

Frozen on 2026-11-03 for the rc5 CPU gate. The v1 specification and schema
remain unchanged for reading existing archives.

## Container and compatibility

The container starts with ASCII GFARC_BLOCK_V2 followed by LF, an unsigned
64-bit little-endian JSON-header length, UTF-8 JSON, and the stored blobs in
header order. Metadata version is 2 and physical_format is
GFARC_BLOCK_V2-json-header. The extension remains .gfarcb.

Blob compression, lengths, raw/stored SHA256 checks, range streams, compact
block indexes, model assets, integer CDFs, speed-v1, and contiguous-wave-v1
retain their previous meanings. Coordinate indexes remain version 1 because
neither coordinates nor decode-unit grouping change.

An rc5 reader reads v1 with its original implicit LF layout and reads v2 with
explicit endings. An rc4 reader must not read a v2 archive. Repackaging a v1
archive cannot recover source CRLF or missing final terminators already lost
before that archive was written.

## Byte-preserving side information

In addition to the v1 side streams, every v2 archive requires event_endings:
one byte for each H (header) or S (sequence/blank-line) event, in event order.

| Code | Bytes appended after the event |
| --- | --- |
| 0 | none; permitted only for the final event |
| 1 | LF (0a) |
| 2 | CRLF (0d 0a) |

Every event length excludes the terminator. Header lengths count original
UTF-8 bytes, not Unicode characters. Blank lines are zero-length S events.
Reconstruction appends the stored terminator, never an inferred LF.

The sample object additionally requires original_bytes, input_contract
(genosarc-fasta-input-v1), and input_scope (full or prefix). original_sha256
means the SHA256 of the exact bytes selected from the input. Full scope covers
the complete disk file; an explicit sampling limit identifies prefix scope.

Readers validate event cardinality, types, header coverage, sequence coverage,
line-ending codes and EOF placement, position ordering and bounds, and
non-overlap of N and other-symbol positions. Reconstruction requires exact
ACGT consumption. Structural verification also checks the original byte count
derived from layout against original_bytes.

## Scope of the rc5 gate

The input grammar is defined by FASTA_INPUT_CONTRACT.md. The release remains a
candidate until CPU results, wheel installation, actual Muxi inference,
archive-only full-file recovery, and lifecycle checks have been assessed.
Per-wave checksums and a different recovery granularity are outside this change.
