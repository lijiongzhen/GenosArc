# GenosArc

GenosArc is a lossless FASTA archive codec driven by probabilities from the
public Genos-1.2B genomic foundation model. This public repository provides the
software, experimental records, test data and reproduction instructions for
the GigaScience Technical Note, *GenosArc: high-ratio lossless FASTA compression
using a genomic foundation model*.

## Publication Software and Evidence

The experiments use **two distinct, frozen software artifacts**:

| Experiments | Software | Tested execution |
| --- | --- | --- |
| Complete hg38 and T2T-YAO paternal/maternal FASTA; indexed region extraction | Original `1.0.0rc5` | MetaX C550, batch 320; complete genomes on 60 ranks x 8 GPUs |
| Three technical repetitions of one 1 Mb hg38 interval | `1.0.0rc5+batch.1` extension | One NVIDIA A40, batch 64 |

The original [rc5 release](https://github.com/lijiongzhen/GenosArc/releases/tag/v1.0.0-rc5)
and its wheel are unchanged. The default-branch codec remains rc5. The A40
extension's **original wheel, matching source snapshot, source manifest and
patch** are provided separately in the
[publication evidence release](https://github.com/lijiongzhen/GenosArc/releases/tag/v2026.12.03-experiments).
Do not rebuild an existing version and substitute it for the original wheel.

See the [publication guide](publication/README.md) for input preprocessing,
checksums, environments, commands, original measurements, exclusions and
downloadable compressed genome archives. The records cover 3 whole genomes,
3 A40 repetitions and 135 successful executions of 45 distinct region queries.
The whole-genome archive bundles are 286,492,767 (hg38), 266,107,292 (paternal)
and 283,320,064 (maternal) bytes, excluding the shared model. All three original
FASTA files were restored byte for byte. Region outputs are checked for
sequence equality and have newly formatted FASTA headers and line wrapping.

CPU-only evidence verification requires Python 3.10+ and no GPU/model:

```bash
python3 publication/verify_records.py
```

This recomputes summary metrics and checks the evidence manifest; it does not
rerun inference. Historical rc5 acceptance documents describe the earlier
single-node acceptance stage. The publication guide records the subsequent
complete experiments.

## Frozen Codec Profile

| Setting | Value |
| --- | --- |
| Profile | `speed-v1` |
| Payload block / anchor | 4,096 / 64 A/C/G/T bases |
| Integer CDF / temperature | 12 bits / 1.0 |
| Side streams | Brotli level 11 |
| Scheduling | `contiguous-wave-v1` |
| Inference dtype / determinism | BF16 / strict deterministic |
| Wave batch | 320 on C550; 64 for the A40 experiment |

The batch and worker schedule are recorded in each archive and must be replayed
at decoding. The original rc5 reader requires batch 320. The separate extension
accepts positive recorded batch sizes. Cross-platform archive interchange is
not claimed; A40 usability was tested on one declared fragment, not complete
genomes or a C550/A40 speed comparison.

## Model Dependency

- Source: [BGI-HangzhouAI/Genos](https://github.com/BGI-HangzhouAI/Genos)
- Weights: [Genos-1.2B](https://huggingface.co/BGI-HangzhouAI/Genos-1.2B)
- Frozen revision: `7774c6bff2af54869436ffa02ef51e944ebbb8a8`
- Asset-set SHA256: `364cc0b34960b88a3e629d3f6ccbb03d08d4d63d34c52cdc7ee7425dbb7be2c0`

Model files are downloaded separately and are not redistributed here. See
[model file hashes and upstream license statements](docs/MODEL_ASSET.md).
The shared model files total 4,984,430,154 bytes and are excluded from archive
bundle sizes.

## Install and Use

Install the accelerator-specific PyTorch stack separately, then the frozen
runtime dependencies and the appropriate **downloaded release wheel**. Complete
instructions for both versions are in [the reproduction guide](publication/REPRODUCING.md).
PyPI distribution is not required or claimed.

```bash
python3 -m venv .venv
source .venv/bin/activate
# Install the target platform's PyTorch build first.
python -m pip install -r environments/muxi-c550-rc5-requirements.txt
python -m pip install --no-deps genosarc-1.0.0rc5-py3-none-any.whl
genosarc --version
genosarc --help
```

The following C550 example uses the original rc5 wheel:

```bash
genosarc roundtrip --model /path/to/Genos-1.2B --input input.fa --out-dir output \
  --per-gpu-batch 320 --workers 8 --gpu-ids 0,1,2,3,4,5,6,7 \
  --dtype bf16 --strict-deterministic
genosarc extract-region --index hg38/whole_genome_coordinate_index.json.gz \
  --region chr1:1000000-2000000 --model /path/to/Genos-1.2B --output region.fa
```

Coordinates are 1-based inclusive by default. Extraction decodes complete
overlapping access units and returns only the requested interval. Full cluster
execution is documented in [the 60-rank launcher](cluster/muxi_60x8/README.md).

## Formats and Tests

Archive v2 preserves FASTA layout, including record order, headers and line
endings. Chunk/global indexes use relative archive references. See the
[input contract](docs/FASTA_INPUT_CONTRACT.md),
[archive/index specification](docs/FORMAT_SPEC_V2.md),
[source layout specification](docs/SOURCE_LAYOUT_SPEC.md), and `schemas/`.

With the runtime dependencies installed, run the codec's CPU tests with:

```bash
python -m unittest discover -s tests -v
```

These tests use synthetic fixtures and mocked inference. Actual GPU experiment
records and their limitations are documented separately under `publication/`.

## License and Maintainer

GenosArc software is licensed under [Apache License 2.0](LICENSE). Upstream
model and dependency terms are recorded separately. Source FASTA data retain
their upstream terms; official locations and identifiers are included in the
publication records.

Maintainer: Jiongzhen Li ([lijiongzhen](https://github.com/lijiongzhen),
lijiongzhen@genomics.cn). Software-author and article-author metadata are
separate from the maintainer role.
