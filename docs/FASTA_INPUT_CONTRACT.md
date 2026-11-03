# GenosArc FASTA input contract v1

Contract identifier: genosarc-fasta-input-v1. Frozen on 2026-11-03 for rc5.
This contract describes single-file compression and source-preserving cluster
planning and assembly. It does not change model,
integer-CDF, payload, anchor, or wave inference parameters.

## Accepted inputs

- One or more records, with a nonempty and unique record identifier: the first
  whitespace-delimited token following the greater-than character.
- Headers encoded as valid UTF-8. Descriptions, tabs, trailing spaces, and
  non-ASCII UTF-8 text are retained byte for byte. Header control bytes other
  than tab are rejected.
- ASCII DNA IUPAC symbols ACGTRYSWKMBDHVN, in either case. N and the other
  ambiguity symbols are retained in side streams rather than predicted.
- LF and CRLF terminators, including a mixture within one file; constant or
  variable sequence-line widths; and either presence or absence of the final
  terminator. Bare CR is explicitly unsupported.
- Blank lines before, between, or after records, and empty records, including
  a file whose named records are all empty. Empty records have no queryable
  nonempty coordinate interval. Metrics with a zero denominator are undefined.

No header, case, line width, or line terminator is normalized implicitly.
Duplicate identifiers are rejected rather than assigned ambiguous coordinates.

## Rejected inputs

An empty/blank-only file, missing/empty identifiers, duplicate identifiers,
sequence before the first header, invalid UTF-8 headers, bare CR, byte-order
marks, non-ASCII sequence characters, sequence whitespace, and symbols outside
the declared DNA alphabet are rejected with a ValueError diagnostic. Sequence
gaps, question marks, dots, and stars are not in this genomic-FASTA contract.
Rejection must precede model inference and must not create a successful archive.

## Byte and coordinate definitions

Coordinates count sequence symbols, including ambiguity symbols, but exclude
headers and line terminators. ACGT offsets refer to the uppercase model stream
after removing the other symbols. Original SHA256 covers every selected input
byte, including all header, whitespace, and layout bytes.

Without a sampling limit, the source scope is full. The explicitly requested
max-sequence-chars mode archives an exact byte prefix and records scope prefix;
it must not be reported as a whole-source-file reconstruction. A cut within a
sequence line adds no synthetic terminator.

Full-file acceptance requires independent disk-byte equality, byte-count
equality, and SHA256 equality. An internal roundtrip flag alone is insufficient.
Region extraction returns the selected sequence under the documented output
FASTA layout; it does not reproduce source headers and line wrapping.

## Single-file and cluster entry points

The single-file codec and v2 cluster planner preserve the layouts above.
Cluster preparation stores a versioned original-source layout and a sparse
seek index. Empty records remain in the layout without generating GPU work.
A source with only empty records uses the CPU layout/assembly commands.

Cluster slicing creates new chunk headers and line wrapping. At completion,
the assembler restores the original source from the saved layout and decoded
sequence fragments, without reading the source as reconstruction input.
Acceptance additionally compares the restored disk file with the original
source bytes and SHA256. Chunk roundtrips or source-unchanged checks alone
cannot satisfy this gate. See SOURCE_LAYOUT_SPEC.md for the companion format.

The retained legacy --fai slicing mode requires nonempty records, fixed-width
nonterminal lines, no blank sequence lines, and consistent per-record newline
widths. These restrictions do not apply to the new --plan slicing mode.

The cluster planner splits at contig boundaries. Single-file compression can
encode multiple records in a shared ACGT stream; it does not promise that its
internal waves stop at every record boundary. This release preserves existing
wave grouping and does not introduce a new coordinate-index interpretation.

## Frozen test corpus

validation/fasta_boundaries/manifest.json records original byte lengths and
SHA256 for 36 semantic positive cases, 12 ACGT boundary positive cases, and 18
negative cases. cases.py is a deterministic binary fixture generator. Changing
input bytes requires a newly versioned corpus, not overwriting the manifest.

The CPU gate checks parsing, both raw and Brotli side-stream persistence,
reconstruction, explicit rejection, and fixed-seed combinations. It retains
the original ACGT stream as an oracle; it is not a Genos GPU inference test.
Separate real CLI tests cover v2 and legacy-v1 all-side-channel archives.
