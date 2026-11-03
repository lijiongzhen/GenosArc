# Original source FASTA layout v1

Format: genosarc-source-layout-v1. Introduced in the unreleased rc5 candidate.
This is a required companion to a distributed archive bundle, not a change to
the block archive or coordinate-index schema.

## Restoration assets

- source_layout.json: original byte count/SHA256; ordered records including
  empty records; exact-case sequence hashes; chunk coordinates and hashes;
  portable relative paths to decoded chunks; event-blob sizes and hashes.
- source_layout.events.jsonl.gz: deterministic gzip (empty filename, mtime 0)
  containing run-length encoded layout events. No sequence payload is copied.
- The chunk archives. Decompress each archive to the decoded_fasta path in the
  layout manifest before running assemble-fasta.

The coordinate index remains necessary for coordinate queries. The sparse
source_sequence_index.json is a preparation aid, not a restoration dependency.
It stores sequence/raw-byte checkpoints at a fixed stride, permitting original
source slicing without fixed-width lines or uniform line terminators.

## Event stream

Each decompressed line is one JSON object, terminated by LF.

- Header: kind=header, content=the complete original UTF-8 header including its
  greater-than character, ending=terminator code.
- Sequence run: kind=sequence, length=sequence-symbol count per original line,
  repeat=number of consecutive lines of this length and terminator,
  ending=terminator code. Blank lines have length 0.

Terminator codes: 0 means absent, 1 means LF, 2 means CRLF. Code 0 is permitted
only on the last original line and cannot be repeated. Headers delimit records
even when their sequence is empty. Leading and trailing blank lines are kept.
The input alphabet and rejection rules are defined by FASTA_INPUT_CONTRACT.md.
The JSON schema is schemas/source-layout-v1.schema.json.

Chunk coordinates are zero-based half-open sequence coordinates within one
record. Ambiguity symbols count as sequence symbols. Every nonempty record has
exact chunk coverage without gaps or overlaps; empty records have no chunks.
The ordered record list defines output order, independently of chunk completion
order or chunk-manifest ordering. Chunk identifiers and restored paths are
unique. Relative paths cannot escape the bundle through parent traversal or
symlinks.

## Reconstruction and acceptance

The assembler reads only the layout and restored fragments. Synthetic chunk
headers and chunk line wrapping are discarded after validating a single record,
sequence length and exact-case SHA256 for each fragment. Sequence bytes are
consumed in source coordinate order, crossing fragment boundaries as needed to
recreate the original lines. Original headers and terminators come exclusively
from the saved layout.

Acceptance independently rereads the reconstructed disk file and compares its
byte count and SHA256 with the frozen original source. An optional --reference
adds a direct disk-byte comparison after reconstruction; it never supplies
headers, symbols, or layout. Missing or invalid fragments/layout cannot publish
a successful output. Existing outputs and reports are not overwritten.

The cluster launcher performs this comparison as a bounded final phase and
requires whole_file_assembly.json plus whole_genome_restored.fa before success.
summarize-cluster rechecks actual restored bytes, not just saved success flags.
All-empty inputs can be saved/restored using the CPU layout commands; they do
not generate a GPU work plan or nonempty coordinate intervals.

## Storage accounting and validation boundary

Cluster summaries report archive-only bytes separately from total_bundle_bytes.
The latter includes chunk archives, layout metadata, compressed layout events
and the compressed global coordinate index. The source seek index, logs,
uncompressed diagnostic indexes, restored FASTA, and model assets are excluded
and must not be represented as included in that metric.

validation/source_layout/run_cpu_validation.py saves portable simulation
bundles and independently compares raw inputs with assembled outputs. It
removes the planning source and seek index before restoration. These checks
exercise layout, slicing and merging with simulated decoded sequence fragments;
they do not establish GPU coding correctness or a compression ratio.
