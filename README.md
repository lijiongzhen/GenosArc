# GenosArc W512 2.1.0

Complete, byte-preserving DNA FASTA archives using pretrained Genos sequence
probabilities. This release freezes the two W512 configurations used in the
manuscript. [Chinese guide](README.zh-CN.md).

Version 2.1 adds an explicit **portable** mode for configurable per-GPU batch
and GPU count, intended for local NVIDIA CUDA reproduction such as one A40.
The default **manuscript** mode keeps the original eight-C550 settings below.
See [A40 and adjustable batch](docs/A40_AND_BATCH.md) for commands and validation
scope. Changing batch is supported when creating a new archive; decoding must
keep the archive's batch and runtime.

Real Genos-1.2B acceptance passed on one NVIDIA A40 with W512, batch 16,
BF16/SDPA and the 134,441-byte synthetic recovery fixture. Independent
decoding reproduced every byte and the CDF transcript. See the
[acceptance record](evidence/a40_genos12b_b16_acceptance.json).
A40 full-genome runs, other batches and Genos-10B on A40 remain unverified.

This is the standalone W512 software repository. Install from the repository
root. The earlier rc5 project is maintained separately as
`lijiongzhen/GenosArc--v1`. See [MetaX acceptance commands](docs/MUXI_ACCEPTANCE.md)
and the [terminal upload guide](docs/GITHUB_TERMINAL.zh-CN.md).

Both public manuscript profiles passed real-checkpoint encoding and independent
decoding on eight MetaX C550 GPUs on 2026-12-28. CDF transcripts, full-file
SHA-256 and byte comparisons passed for the synthetic recovery fixture.
See the [MetaX acceptance record](evidence/muxi_manuscript_acceptance.json)
for the configuration and test scope; these short runs are not performance
benchmarks.

## Public Model Dependency

**Model weights are not included in this repository or its software packages.**
Genos-1.2B and original Genos-10B are publicly released pretrained models:

- Official source and documentation: [zhejianglab/Genos](https://github.com/zhejianglab/Genos).
- Weights: [Genos-1.2B](https://huggingface.co/ZhejiangLab/Genos-1.2B) and
  [Genos-10B v1](https://huggingface.co/ZhejiangLab/Genos-10B).

The official project and these model cards identify Apache-2.0. Obtain weights
separately and pass their local directory with `--model`. Exact compatible
public revisions, download commands and SHA-256 checks are documented in
[model sources](docs/MODEL_SOURCES.md). The small JSON files under
`src/genosarc_w512/models/` are verification manifests, not pretrained weights.

| Profile | Model | GPUs | Batch per GPU | Chain strategy |
| --- | --- | ---: | ---: | --- |
| `genos12b` | Genos-1.2B | 8 MetaX C550 | 4608 | Adaptive assignment of contiguous ACGT runs |
| `genos10b` | Genos-10B v1 | 8 MetaX C550 | 768 | At most 16,384 bp per contiguous chain |

Both use Rolling KV W512, BF16/SDPA, 512 bp coding blocks, 1024 bp warmup,
12-bit CDFs and Brotli-11 side streams. Warmup bases are encoded, not discarded.
The codec preserves multiple records, headers, N and other supported IUPAC
symbols, case, line wrapping, LF/CRLF endings, empty records and the final
newline state. Input is an uncompressed `.fa` / `.fasta` file.

## Install

For manuscript mode, use the validated Linux/MACA environment: Python 3.10,
MetaX PyTorch
`2.6.0+metax20251108.683`, Transformers `4.52.4`, eight visible C550 GPUs.
Keep the vendor PyTorch build. A standard PyPI PyTorch installation does not
provide the validated MetaX runtime.

```bash
python -m pip install -r environments/requirements-codec.txt
python -m pip install --no-deps .
genosarc-w512 check-release
```

The model is supplied separately. Exact checkpoint/tokenizer file hashes are
in `src/genosarc_w512/models/`. See [installation and model assets](docs/INSTALL.md).
The tool does not download or bundle weights.

## Minimal Recovery Example

After installing, run on one eight-C550 node, sequentially:

```bash
python examples/generate_example.py example-input.fa
genosarc-w512 encode example-input.fa example-output/encode \
  --profile genos12b --model /path/to/Genos-1.2B
genosarc-w512 decode example-output/encode/full_fasta.gfra1 example-output/decode \
  --model /path/to/Genos-1.2B --verify-fasta example-input.fa
cmp example-input.fa example-output/decode/decoded.fa
```

Or use `MODEL=/path/to/Genos-1.2B bash examples/roundtrip.sh`.
For 10B use `--profile genos10b` at encoding and its matching model at decoding.
Both output directories must be new. The example uses the real manuscript
profile and therefore still requires eight GPUs and a complete checkpoint;
its small synthetic input is a recovery check, not a performance benchmark.
The generator creates 131,072 main-sequence bases so the adaptive 1.2B chain
plan includes model-predicted symbols. The separate short `examples/tiny.fa`
is a layout fixture; alone it is too short to exercise that profile's predictor.

Decode automatically identifies the profile. It needs the archive, this release,
the matching model and runtime; the original FASTA and encoding directory are
not required. `--verify-fasta` adds an optional byte comparison. Decode verifies
the implementation/model/runtime fingerprints, regenerated CDF transcript,
complete output length and original SHA-256 before committing `decoded.fa`.

See [usage](docs/USAGE.md) for input checks, existing-archive recovery and outputs.

## Manuscript Evidence And Scope

The frozen sources match the recorded fingerprints of all **46** complete-file
experiments: 23 FASTA inputs for each model, with recorded independent decode,
CDF and byte comparison acceptance. [Evidence and provenance](evidence/README.md)
explains what was checked during packaging. No new full-genome GPU run was
performed to build this package.

- The two configurations have different chain strategies; their comparison is
  not a controlled parameter-count scaling experiment.
- Weights are shared external assets and are excluded from per-file archive sizes.
- Existing archives require matching numerical behavior. Changing batch, GPU
  family, runtime, checkpoint, precision or codec source is not a supported
  recovery strategy. This version has no region-extraction command.
- A default 4 GiB input/recovery limit is a file-size limit, not a RAM guarantee.
  The following resource figures apply to manuscript mode.
  Historical process-tree PSS reached approximately 138.5 GiB (1.2B) and
  204.2 GiB (10B); reserve at least 256 GiB host memory for the measured inputs
  and allow additional headroom. At least approximately 60 GiB free GPU memory
  per card is recommended. Larger inputs require a separate memory assessment.

## Repository Layout

```text
src/genosarc_w512/cli.py       portable public commands and launch checks
src/genosarc_w512/_vendor/    unchanged, independently fingerprinted codec snapshots
src/genosarc_w512/models/     exact manuscript checkpoint and runtime fingerprints
examples/                    synthetic FASTA and sequential recovery script
docs/                        installation, usage, compatibility and release guide
environments/                Python dependencies and recorded runtime
evidence/                    public result table and source compatibility audit
tests/                       release, relocation and failure-path checks
```

`_vendor` includes historical scripts and documentation because some are part
of archive fingerprints. Use `genosarc-w512` as the public interface; historical
internal mount paths are retained only in those unchanged snapshots. The
release can be moved or installed from a wheel without those original paths.

## Validation

```bash
python -m unittest discover -s tests -v
genosarc-w512 check-release
```

The included legacy tests can also run true arithmetic encode/independent decode
with a tiny random Mixtral model on CPU; see [validation](docs/VALIDATION.md).
Such tests do not substitute for an eight-C550 deployment acceptance run.
See the [packaging test results](docs/VALIDATION_RESULTS.md).

## License And Citation

Code is distributed under the [Apache License 2.0](LICENSE), consistent with
the existing GenosArc repository. Model assets and dependencies have their own
upstream terms; see [third-party notices](NOTICE-THIRD-PARTY.md).

The manuscript is unpublished at packaging time. Cite GenosArc, the exact
software version/tag and the model version used; no publication DOI is claimed.
For a tagged release and archival DOI, follow [the release guide](docs/RELEASING.md).
