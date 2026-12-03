# Publication Evidence, 2026-12-03

This directory accompanies the submitted Technical Note *GenosArc: high-ratio
lossless FASTA compression using a genomic foundation model*. It makes the
existing experiments inspectable and reproducible. It does not report new GPU
experiments or change the submitted measurements.

## Download

All assets are attached to the
[publication evidence release](https://github.com/lijiongzhen/GenosArc/releases/tag/v2026.12.03-experiments).
[`software/assets.json`](software/assets.json) records the seven original
software/data assets' sizes and SHA256 values. `SHA256SUMS` in the release
also covers the packaged experimental records.

| Asset | Contents |
| --- | --- |
| `genosarc-1.0.0rc5+batch.1-py3-none-any.whl` | Original A40 wheel, SHA256 `8f31e105a5dc4ccb2a1353b3a1b92b6b91248fde1d9f61e0404e8489f7bb8dd9` |
| `genosarc-1.0.0rc5-batch.1-original-source.tar.gz` | Original matching A40 source snapshot, SHA256 `7c4bcfe96334a6d573ead020b160b797772ea4aea6b8d80d46d97f8dfb2f2273` |
| `genosarc-experimental-records-20261203.tar.gz` | This publication directory, including records, manifests, commands and documentation |
| `genosarc-a40-test-data-20261203.tar.gz` | Exact 1 Mb input FASTA and all 3 original A40 archives |
| `genosarc-hg38-archives-20261203.tar.gz` | All 127 original hg38 chunk archives, layout assets and coordinate index |
| `genosarc-yao_paternal-archives-20261203.tar.gz` | All 119 paternal chunk archives, layout assets and coordinate index |
| `genosarc-yao_maternal-archives-20261203.tar.gz` | All 122 maternal chunk archives, layout assets and coordinate index |
| `genosarc-region-expected-outputs-20261203.tar.gz` | The 45 distinct, sequence-validated expected region FASTA outputs |

The original rc5 wheel/source remain in the
[rc5 release](https://github.com/lijiongzhen/GenosArc/releases/tag/v1.0.0-rc5).
Its wheel SHA256 is `d3bbf9233178964d8a90bef9f03679fc5cfe2f27d0ef441ddabc4c5826b01bd4`;
its code commit is `8ccb906878e421de48930d591ff8babe66ff5455`.

## Evidence Map

| Submitted result | Machine-readable evidence |
| --- | --- |
| Complete genomes | [`records/whole_genomes/summary.json`](records/whole_genomes/summary.json); resource accounting, completion, exact assembly reports, 180 worker statuses and per-chunk verification records |
| Eight full-FASTA baselines in Figure 2 | [`records/baselines/combined_practical_summary.tsv`](records/baselines/combined_practical_summary.tsv); per-run `metrics.tsv`, tool versions and encode/decode commands |
| A40 three technical repetitions | [`records/a40/summary/results.tsv`](records/a40/summary/results.tsv); individual results, archive/blob hashes, runtime, protocol and exclusions |
| Region access | [`records/region_access/region_access_queries.tsv`](records/region_access/region_access_queries.tsv); fixed 45-query plan, all 135 individual CLI reports/results and sequence hashes |
| Inputs and normalization | [`records/inputs/input_verification.json`](records/inputs/input_verification.json); official URLs, exact uncompressed hashes, T2T-YAO compressed hashes and preprocessing scripts |
| A40 source identity | [`software/a40/source_manifest.json`](software/a40/source_manifest.json), [`source_changes.patch`](software/a40/source_changes.patch), original wheel/source assets |
| Export provenance | [`provenance/export_manifest.json`](provenance/export_manifest.json): original/export SHA256, source-relative path and byte-identity flag |

See [REPRODUCING.md](REPRODUCING.md) for installation and commands, and
[METHODS_AND_LIMITS.md](METHODS_AND_LIMITS.md) for statistical units,
runtime restrictions, exclusions and accounting definitions.

## Verify Without a GPU

From the repository root:

```bash
python3 publication/verify_records.py
# Also check downloaded binary assets:
python3 publication/verify_records.py --assets /path/to/downloaded/assets
```

The verifier uses only the Python standard library. It checks this directory's
file hashes, source/restored identities, all 180 worker statuses, the 3 A40
results, 135 query executions and original baseline measurements. It recomputes
A40 means/sample SDs and region medians/IQRs. Saved validation records are not
a new GPU decoding experiment.

The public JSON/TSV records preserve measurements and experimental identities.
Internal absolute paths, host/pod names and GPU UUIDs are replaced with labeled
placeholders. Source/export hashes therefore differ when appropriate.
Historical launchers are retained as `.txt` reference files because they had
site-specific paths; runnable public entry points are under `reproduce/`.
Original wheel, source snapshot, archives, layout/index assets and sequences
are not rewritten. Historical source documentation is a build-time snapshot;
use this guide for completed experiment status.
