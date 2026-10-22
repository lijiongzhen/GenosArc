# Code layout

The publication writer path is deliberately narrow:

```text
genosarc CLI
  -> codec_commands.py + region_access.py + verify.py
  -> contiguous.py
  -> multigpu_codec.py
  -> batched_codec.py + archive_codec.py
  -> fasta_codec.py + range_codec.py + probability_codec.py
```

- `codec_commands.py` exposes separate compression, decompression, and
  roundtrip entry points while enforcing the frozen writer profile.
- `contiguous.py` supplies coordinate-contiguous wave assignment.
- `multigpu_codec.py` owns the supported `speed-v1` multi-GPU execution path.
- `region_access.py` resolves global coordinates and decodes complete access
  units without importing experiment code.
- `verify.py` performs structural checks and optional full semantic decode.
- `archive_codec.py` owns container I/O and keeps read compatibility with
  experimental V2B archives.
- `chunk_index.py` and `global_index.py` write the frozen portable indexes.
- `schema.py` validates all new publication metadata and indexes.
- `cluster_tools.py` contains installed-CLI helpers for the generic Muxi
  launcher; `cluster/muxi_60x8` contains only shell orchestration.
- `migrate_archive.py` changes only an old JSON header and copies stored blob
  bytes unchanged into the publication container.

Some internal modules retain older single-GPU/probe entry functions because
the validated multi-GPU implementation calls their arithmetic, FASTA, and
model helpers. They are not installed as CLI commands and are not publication
writer formats. Future cleanup must be behavior-preserving and checked against
the public test vectors before those compatibility functions are removed.
