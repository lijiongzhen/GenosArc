# Reproducing the Submitted Experiments

## Download and Verify

Use repository tag `v2026.12.03-experiments` and assets from the corresponding
release. Check downloaded assets with the release `SHA256SUMS`. For a partial
download, use the selected entries from `software/assets.json`.

```bash
sha256sum --check SHA256SUMS
python3 publication/verify_records.py --assets /path/to/assets
```

The records directory has a separate `publication/SHA256SUMS`. Unpack genome
bundles without moving their internal `cases/` tree: indexes reference archive
files by relative path.

## Install C550 Software

Download the original `genosarc-1.0.0rc5-py3-none-any.whl` from release
`v1.0.0-rc5`. Start from the MetaX-provided PyTorch environment:

```bash
python3 -m venv --system-site-packages .venv-c550
source .venv-c550/bin/activate
python -m pip install -r environments/muxi-c550-rc5-requirements.txt
python -m pip install --no-deps /path/to/genosarc-1.0.0rc5-py3-none-any.whl
genosarc --version  # genosarc 1.0.0-rc5
```

Actual C550 execution runtimes are recorded in
`records/region_access/replicate_01/runtime.json` and the other replicates.
The vendor GPU runtime is supplied by the platform, not the GenosArc wheel.

## Install A40 Software

Recorded A40 execution used Python 3.10.20, PyTorch `2.7.1+cu126`,
CUDA compatibility 12.6, driver `580.173.02`, compute capability 8.6.
The CPU preparation environment is not the GPU execution environment.

```bash
python3.10 -m venv .venv-a40
source .venv-a40/bin/activate
python -m pip install torch==2.7.1 --index-url https://download.pytorch.org/whl/cu126
python -m pip install -r publication/records/a40/environment/requirements-runtime.txt
python -m pip install --no-deps '/path/to/genosarc-1.0.0rc5+batch.1-py3-none-any.whl'
genosarc --version  # genosarc 1.0.0-rc5+batch.1
```

`requirements-lock.txt` preserves the observed environment as evidence.
Its historical local wheel paths are redacted; it is not a portable pip
requirements file. Install using the commands above.

The original matching source is supplied for inspection, not as a replacement
build of the same wheel. Restore script execute permissions before CPU tests,
because the original source tar stored shell scripts without execute bits:

```bash
tar -xzf genosarc-1.0.0rc5-batch.1-original-source.tar.gz
find source/cluster source/release -type f -name '*.sh' -exec chmod u+x {} +
# With the A40 environment active, run from source/:
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python -m unittest discover -s tests -v
```

The snapshot has 64 CPU tests (including six configurable-batch tests) using
synthetic data and mocked inference. `software/a40/source_manifest.json`
records every source file hash; execute permissions do not change these
hashes. The historical patch omits two then-untracked additions; the complete
source snapshot/manifest also contain `docs/CONFIGURABLE_BATCH.md` and
`tests/test_configurable_batch.py`.

## Download the Pinned Model

```bash
huggingface-cli download BGI-HangzhouAI/Genos-1.2B \
  --revision 7774c6bff2af54869436ffa02ef51e944ebbb8a8 --local-dir Genos-1.2B
genosarc fingerprint-model --model /absolute/path/Genos-1.2B --output model_provenance.json
```

Check asset-set SHA256 against
`364cc0b34960b88a3e629d3f6ccbb03d08d4d63d34c52cdc7ee7425dbb7be2c0`.
Individual hashes and upstream license statements are in
[MODEL_ASSET.md](../docs/MODEL_ASSET.md).

## Exact Inputs

The hg38 script downloads official UCSC `hg38.fa.gz`, checks source MD5
`1c9dcaddfa41027f17cd8f7a82c7293b`, extracts chr1-22/X/Y/M in that order,
uppercases sequence, shortens headers and writes 60-base LF lines. It checks
output SHA256, byte count, record count and base count. Run in a writable copy
of its directory; more than 8 GB free space is needed for the downloaded,
expanded and normalized files. Requires samtools, awk and curl.

```bash
bash publication/reproduce/reconstruct_ucsc_hg38_canonical.sh
bash publication/reproduce/fetch_yao.sh /path/to/new-yao-data
```

T2T-YAO files are decompressed without normalization. Official accessions,
URLs and compressed/uncompressed hashes are under `records/inputs/`.
The A40 test-data asset already contains the exact `high_gc.fa`; it does not
require downloading complete hg38.

## Complete Genomes

For a new 60-rank x 8-C550 encoding/decoding allocation, use the
[generic cluster launcher](../cluster/muxi_60x8/README.md) with the original
rc5 wheel. Set `SOURCE_FASTA`, `EXPECTED_SOURCE_SHA256`, `MODEL` and a new
`OUT_ROOT`. Chunk size defaults to 27,000,000 reference bases. Shared storage
and 60 ranks are required; consult recorded resource accounting before launching.

Original site-specific orchestration is retained under
`historical_launchers/whole_genomes/` as text with local paths redacted.
The generic launcher uses the same codec and chunk/index/layout commands;
it is not claimed to reproduce the original allocation timing exactly.

For extraction from already encoded hg38:

```bash
genosarc extract-region --index hg38/whole_genome_coordinate_index.json.gz \
  --region chr6:47983115-47984114 --model /path/to/Genos-1.2B \
  --gpu-id 0 --dtype bf16 --output q000.fa --report q000.json
```

For full restoration of an unpacked genome bundle on an 8-C550 node:

```bash
python3 publication/reproduce/restore_bundle.py --bundle /path/to/hg38 \
  --model /path/to/Genos-1.2B --output /path/to/whole_genome_restored.fa
```

This writes a decoded FASTA alongside each archive and verifies the assembled
file against saved layout SHA256, without using the original input for
reconstruction. Allow several GB of free disk space.

## A40 Repetitions

Unpack the test-data asset and activate the extension environment:

```bash
export MODEL=/path/to/Genos-1.2B
export INPUT=/path/to/a40/preparation/inputs/high_gc.fa
export OUT_ROOT=/path/to/new-a40-run
bash publication/reproduce/run_a40.sh
```

This portable helper performs three sequential fresh-process roundtrips with
batch 64, GPU 0 only, and byte-compares every result. It does not recreate the
historical GPU monitor infrastructure; original monitor/timeout orchestration
and measurements are retained separately. Expected restored SHA256 is
`68c161530509105fccb63a745bbc46284db056a39847de98e87bdd1f96d48db5`.
Archive hashes/sizes can differ because runtime metadata is recorded.

## Region Queries and Baselines

The fixed 45-query plan includes assigned GPU queues, expected coverage and
sequence hashes. On one 8-C550 node:

```bash
python3 publication/reproduce/run_region_queries.py \
  --index /path/to/hg38/whole_genome_coordinate_index.json.gz \
  --model /path/to/Genos-1.2B --output /path/to/new-region-run
```

Repeat on three independent nodes for the original design. Each query starts
a new process; the helper verifies expected sequence and access-unit coverage.
It does not clear caches. Original phase supervisor/host admission logic is
retained as reference text under `historical_launchers/region_access/`.
For baseline versions/commands see [BASELINES.md](reproduce/BASELINES.md).

Portable helpers added for this public release have CPU/syntax verification;
the expensive GPU experiments were not rerun during packaging.
