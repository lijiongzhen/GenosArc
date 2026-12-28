# Installation And Model Assets

## Supported Deployment

The manuscript runtime recorded inside every audited archive is:

- Linux; eight MetaX C550 GPUs visible as `0,1,2,3,4,5,6,7`.
- Python 3.10 on the original MACA image, with `/opt/maca` and `mx-smi`.
- PyTorch `2.6.0+metax20251108.683`; Transformers `4.52.4`; BF16/SDPA.
- MACA environment exports retained in `src/genosarc_w512/muxi_env.sh`.

The historical records do not provide a portable container image digest or a
complete original Python lock file. `requirements-codec.txt` lists direct
dependencies; it is not a claim that an arbitrary environment will regenerate
the same probabilities. Use the original MACA image and archive its full package
list and vendor runtime externally. CUDA/NVIDIA, CPU production decoding, other
MetaX runtime builds and different GPU counts do not reproduce those historical
archives. Version 2.1 adds an explicit portable entry for new NVIDIA CUDA
archives with a chosen batch and GPU count. It does not load MACA environment
exports. See [A40 and batch](A40_AND_BATCH.md); its real A40 checkpoint acceptance
must be checked with a local encode/decode run before claiming GPU validation.

Reserve one complete eight-GPU node per job, approximately 60 GiB or more free
GPU memory per card and at least 256 GiB available host RAM plus headroom for
the measured human assemblies. Memory grows with input structure and size.
Also reserve disk for the archive, restored FASTA, logs and temporary results.

## Install The Source Or Wheel

With the vendor PyTorch already installed:

```bash
python -m pip install -r environments/requirements-codec.txt
python -m pip install --no-deps .
genosarc-w512 --version
genosarc-w512 check-release
```

For a prebuilt wheel:

```bash
python -m pip install --no-deps /path/to/genosarc_w512-2.1.0-py3-none-any.whl
```

The distribution name and command are `genosarc-w512`, separate from the legacy
`genosarc` rc5 package. Preserve an old environment/release when recovering old
rc5 archives. This release understands W512 `.gfra1` archives only.

### Recovery Example Without Installation

From a complete source checkout, `examples/roundtrip.sh` loads the adjacent
`src/` package and uses `${PYTHON:-python3} -m genosarc_w512` for every command.
It does not depend on the `genosarc-w512` console script being installed or on
PATH. The matching platform Python and codec dependencies are still required.
Set `PYTHON=/path/to/python` to choose that interpreter. This is useful for
fresh containers that mount the source and models but have no local package
installation. See [MetaX acceptance](MUXI_ACCEPTANCE.md) for complete commands.

## Supply Checkpoints Separately

The model project is [Zhejiang Lab Genos](https://github.com/zhejianglab/Genos).
The models are publicly released; weights are downloaded separately and are
not included in this repository. [Model sources](MODEL_SOURCES.md) gives direct
weight URLs, exact public revisions verified against both manuscript manifests,
and download/check commands.
Obtain the exact Genos-1.2B or original Genos-10B v1 checkpoint used in the
experiment. A later revision, v2 model, conversion or quantized copy is not
interchangeable. No weights are redistributed here.

`src/genosarc_w512/models/genos12b.json` and `genos10b.json` record each asset's
size and SHA-256 directly from manuscript archive headers, along with runtime
requirements. They provide exact identity even if a local mount path changes.
Public upstream URLs alone do not establish that a downloaded revision matches.

```bash
genosarc-w512 check-model --profile genos12b --model /path/to/Genos-1.2B
genosarc-w512 check-model --profile genos10b --model /path/to/Genos-10B
```

Keep the original file set. The codec fingerprints top-level `.json`,
`.safetensors`, `.bin`, `.model`, `.py` and `.txt` files. Adding files with these
extensions to a checkpoint directory can change its identity. Keep deployment
notes and package lists outside the checkpoint directory. The public launcher
fully hashes assets before GPU jobs; the frozen codec also validates them.

Current local manuscript paths are intentionally not install defaults. Use
`--model` explicitly when moving the software to another machine. Model and
tokenizer loading follows the original trusted checkpoint code path; review
and use the known manuscript assets.

## Lightweight Checks Without A GPU

The public CLI, release check and archive-header inspection need only Python:

```bash
python -m pip install --no-deps .
genosarc-w512 check-release
genosarc-w512 inspect /path/to/full_fasta.gfra1
```

With a matching checkpoint `config.json`, `preflight` parses the FASTA and
checks its chain plan without loading model weights or starting GPUs. This
scan still retains data in RAM; it is not a streaming low-memory validation.
