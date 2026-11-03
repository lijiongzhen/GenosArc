# GenosArc

GenosArc is a lossless FASTA archive codec that converts probabilities from
the public Genos-1.2B genomic language model into integer CDFs and range-coded
payloads. This repository is the publication-oriented extraction of the code
used for the GigaScience Technical Note experiments.

The `1.0.0-rc5` private test prerelease contains the
frozen whole-file codec, coordinate-contiguous wave scheduler, complete-file
verification, coordinate indexes, indexed region extraction, and a generic
60-rank x 8-GPU Muxi launcher.

rc5 introduces byte-preserving FASTA layout in archive v2. The same existing
wheel passed its isolated installed-wheel CPU gate and real single-node,
eight-GPU Muxi inference acceptance; it was promoted without rebuilding.
See [the input contract](docs/FASTA_INPUT_CONTRACT.md) and
[the accepted rc5 release](docs/RC5_ACCEPTED_RELEASE.md) for artifact identity,
evidence and tested scope.
Distributed jobs also save a [source-layout companion](docs/SOURCE_LAYOUT_SPEC.md)
and assemble the original full-file bytes after restoring all chunks. The
acceptance reconstructed a six-record original FASTA from four actual decoded
chunks. Full 60-rank, hg38 and T2T-YAO rc5 experiments remain the next stage.

The release tag points to the accepted code commit; documentation on the
default branch can include later acceptance reports. The tagged schema lock
and wheel README retain their build-time CPU-stage wording. The release
manifest and acceptance summary record the subsequent GPU acceptance.

## Frozen publication profile

The primary profile is `speed-v1`:

| Setting | Value |
| --- | ---: |
| payload block | 4,096 A/C/G/T bases |
| anchor | 64 A/C/G/T bases |
| integer CDF | 12 bits |
| temperature | 1.0 |
| side streams | Brotli level 11 |
| Muxi C550 wave batch | 320 blocks/GPU |
| scheduling | `contiguous-wave-v1` |
| model inference dtype | BF16 |
| deterministic mode | enabled, strict |

The execution batch is recorded in every archive, and archives must be decoded
with their recorded schedule. MetaX C550 on the Muxi platform is the officially
supported and publication-validated v1 runtime. NVIDIA A40 support is planned
for a later compatibility test; it is not part of the current v1 support
claim. Cross-platform archive interchange is not claimed.

## Model dependency

The model is public and ungated:

- repository: <https://github.com/BGI-HangzhouAI/Genos>
- weights: <https://huggingface.co/BGI-HangzhouAI/Genos-1.2B>
- frozen Hugging Face revision: `7774c6bff2af54869436ffa02ef51e944ebbb8a8`
- experiment asset-set SHA256: `364cc0b34960b88a3e629d3f6ccbb03d08d4d63d34c52cdc7ee7425dbb7be2c0`

The model files are not redistributed in this repository. See
[`docs/MODEL_ASSET.md`](docs/MODEL_ASSET.md) for file hashes and license notes.
The upstream Genos GitHub repository identifies Apache-2.0, while the
Genos-1.2B Hugging Face model card identifies MIT; GenosArc records both
statements rather than replacing either one.

## Install

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install --requirement environments/muxi-c550-rc5-requirements.txt
python -m pip install --no-deps -e .
```

Install the PyTorch build appropriate for the target accelerator separately.
The supported v1 environment uses a MetaX-provided PyTorch build on C550.
Publication runs then install the task-local packages from
`environments/muxi-c550-rc5-requirements.txt`; the lock intentionally does not
replace the vendor PyTorch stack. Compression and decompression accept only a
local Genos-1.2B directory whose frozen metadata hashes match the release.

The canonical repository is <https://github.com/lijiongzhen/GenosArc>. It is
private while the release-candidate experiments are completed and will be
made public before manuscript submission. Authorized users can install a
tagged release candidate from GitHub; PyPI publication remains undecided. The
`.gfarcb` suffix identifies archives created by GenosArc; it is not a software
download format. See
[`docs/DISTRIBUTION.md`](docs/DISTRIBUTION.md) for the current and planned
installation paths.

## Current commands

```bash
genosarc --version
genosarc --help
genosarc compress --model /path/to/Genos-1.2B --input input.fa --output input.gfarcb
genosarc decompress --model /path/to/Genos-1.2B --input input.gfarcb --output restored.fa
genosarc verify --archive input.gfarcb --model /path/to/Genos-1.2B
genosarc verify --archive input.gfarcb --structural-only
genosarc extract-region \
  --index whole_genome_coordinate_index.json \
  --region chr1:1000000-2000000 \
  --model /path/to/Genos-1.2B \
  --output chr1_1000000_2000000.fa
genosarc build-chunk-index --help
genosarc build-global-index --help
genosarc inspect-archive ARCHIVE.gfarcb
genosarc validate-index coordinate-index.json
genosarc migrate-archive-v1 \
  --input legacy.gfarcb \
  --output release.gfarcb \
  --model-provenance model_provenance_final.json
```

The region syntax is 1-based inclusive by default. GenosArc decodes every
complete access unit overlapping the request and returns only the requested
coordinate interval; the report records access amplification and decoded wave
identities.

Example Muxi roundtrip test:

```bash
genosarc roundtrip \
  --model /path/to/Genos-1.2B \
  --input input.fa \
  --out-dir output \
  --per-gpu-batch 320 \
  --workers 8 \
  --gpu-ids 0,1,2,3,4,5,6,7 \
  --dtype bf16 \
  --strict-deterministic
```

The generic publication launcher is under `cluster/muxi_60x8/`. It invokes
only an installed `genosarc 1.0.0-rc5` executable and rejects another version;
it never imports source files from this checkout or an experiment directory.

Release tooling and the historical single-node 27 Mb workflow are under
`release/`. The accepted rc5 artifact uses the separate archive v2 boundary
and full-source assembly matrix documented in
[`docs/RC5_ACCEPTED_RELEASE.md`](docs/RC5_ACCEPTED_RELEASE.md). Its release
manifest binds the original Git commit and tag, unchanged wheel SHA256,
schema lock, model identity and CPU/Muxi acceptance evidence. Download the
attached wheel rather than rebuilding the same rc5 version.

## Formats

The publication writer is frozen to:

- archive metadata: `genosarc-gfarcb` version 2, with v1 read compatibility;
- physical archive: `GFARC_BLOCK_V2` with a canonical JSON header;
- chunk coordinate index: `org.genosarc.chunk-coordinate-index` version 1;
- global coordinate index: `org.genosarc.global-coordinate-index` version 1.

All new indexes store archive references as relative paths. Full definitions
and compatibility rules are in [`docs/FORMAT_SPEC_V2.md`](docs/FORMAT_SPEC_V2.md)
and the machine-readable JSON Schemas under `schemas/`.
The supported execution path and retained compatibility modules are described
in [`docs/CODE_LAYOUT.md`](docs/CODE_LAYOUT.md).

## License

GenosArc is licensed under Apache License 2.0. The first planned public-release
year is 2026, but the exact legal copyright holder must be confirmed before
the repository is made public. Third-party model and dependency terms are
documented separately. See
[`PROJECT_CONFIRMATIONS.md`](PROJECT_CONFIRMATIONS.md).

## Maintainer

The initial repository maintainer is Jiongzhen Li
(<lijiongzhen@genomics.cn>, GitHub `lijiongzhen`). The complete software-author
and article-author lists remain separate publication metadata.
