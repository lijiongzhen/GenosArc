# GenosArc format specification v1

This document freezes the writer contract for the publication release. A
reader may retain compatibility with older experimental archives, but a v1
writer must emit only the formats below.

## Archive container

Physical layout, in byte order:

1. ASCII magic `GFARC_BLOCK_V1\n`.
2. Unsigned 64-bit little-endian JSON-header length.
3. UTF-8 metadata JSON encoded with sorted keys and compact separators.
4. Stored blobs concatenated in the exact order listed by `metadata.blobs`.
5. End of file; trailing bytes are invalid.

The metadata JSON must validate against `archive-metadata-v1.schema.json`.
Every blob records raw and stored byte lengths plus SHA256 digests. Readers
must verify stored SHA256 before decompression and raw SHA256 afterwards.

`model.repository`, `model.revision`, and `model.asset_set_sha256` identify the
required model. Local filesystem paths are forbidden in archive metadata.

The reader retains support for experimental `GFARC_BLOCK_V2B` archives only
to recover earlier results. V2B is not a publication writer format.

## Access units

`contiguous-wave-v1` contains three access-unit kinds:

- `serial-prologue`: the anchor-free first block of a chunk;
- `anchored-wave`: up to `wave_batch_size` consecutive anchored blocks;
- `side-only`: a chunk with no A/C/G/T payload, such as an all-N interval.

An anchored unit is decoded as one complete wave. Version 1 does not promise
independent single-block decoding inside a wave.

## Coordinate indexes

All stored intervals use 0-based, half-open coordinates. User interfaces may
accept 1-based inclusive regions but must convert them explicitly.

The chunk index maps every access unit to:

- original reference coordinates;
- normalized A/C/G/T offsets;
- range and packed-anchor offsets;
- N and other-symbol ordinal ranges;
- worker and wave scheduling identifiers.

Units must be dense, ordered, non-overlapping, and cover the complete chunk.
The global index concatenates chunk indexes, records contig boundaries, and
must cover the complete input manifest without gaps or overlaps.

`archive` and `manifest` fields are portable POSIX-style relative references.
Absolute paths are invalid. The path is resolved relative to the JSON file or
bundle root that contains it.

## Versioning rules

The following changes require format version 2:

- a different byte layout or checksum rule;
- a change to range/CDF semantics;
- a change to coordinate or interval semantics;
- a change to access-unit grouping needed for correct decoding;
- removal or semantic reinterpretation of a required field.

Adding optional diagnostic fields is allowed only after updating the schema
without changing the meaning of existing fields. Experimental fields must not
be silently added to a frozen publication archive.

