# Distribution and installation

Publication update (2026-12-03): the repository is public. Original rc5 and
A40-extension wheels, source snapshots, completed experiments and current
installation instructions are linked from the
[publication guide](../publication/README.md). The release-candidate planning
notes below are retained as historical context.

The names `GenosArc` and `genosarc` do not create a download service by
themselves. Users can install the software directly only after a source
repository or package artifact is made accessible.

## Current local checkout

The current draft can be installed from this checkout:

```bash
cd /path/to/GenosArc
python -m venv .venv
source .venv/bin/activate
python -m pip install --requirement release/build-requirements.txt
python -m pip install --requirement environments/muxi-c550-rc4-requirements.txt
python -m pip install --no-deps .
genosarc --help
```

Use `python -m pip install -e .` only for development, where source edits
should immediately affect the installed command.

## Private release-candidate repository

The canonical repository is <https://github.com/lijiongzhen/GenosArc>. During
release-candidate validation it is private, so clone and Release downloads
require an authorized GitHub account. Never place a personal access token in
shell scripts, scheduler commands, or captured logs.

Authorized users can clone and install the tagged candidate:

```bash
git clone --branch v1.0.0-rc4 --depth 1 \
  git@github.com:lijiongzhen/GenosArc.git
python -m venv GenosArc/.venv
GenosArc/.venv/bin/python -m pip install \
  --requirement GenosArc/environments/muxi-c550-rc4-requirements.txt
GenosArc/.venv/bin/python -m pip install --no-deps ./GenosArc
GenosArc/.venv/bin/genosarc --help
```

After the repository becomes public, the same tag can be installed directly:

```bash
python -m pip install \
  "genosarc @ git+https://github.com/lijiongzhen/GenosArc.git@v1.0.0-rc4"
```

Publication-scale experiments install the wheel attached to the GitHub
pre-release and verify its SHA256 against `release_manifest.json`; they do not
rebuild a separate wheel on the cluster. The Muxi acceptance runner creates a
task-local virtual environment, installs the exact rc4 requirements, and then
installs the wheel with `--no-deps`. The vendor PyTorch/MetaX stack remains a
platform prerequisite and is inherited from the node environment.

## Optional PyPI release

Publishing the wheel and source distribution to PyPI enables the shortest
installation command:

```bash
python -m pip install genosarc
genosarc --help
```

Before a production upload, build the artifacts, test them in a clean virtual
environment, and publish once to TestPyPI. Prefer PyPI Trusted Publishing from
a protected GitHub Actions release workflow instead of storing a long-lived
API token in repository secrets.

## Three separate downloadable assets

- **GenosArc software**: source repository, GitHub Release artifacts, and
  optionally PyPI.
- **Genos-1.2B model**: downloaded separately from Hugging Face at the pinned
  revision in `MODEL_ASSET.md`; it is not bundled in the Python wheel.
- **`.gfarcb` archive**: a data file created by the `genosarc` CLI. The suffix
  identifies the archive format and is not an installer or download command.

The first public GitHub Release should be archived with Zenodo or Software
Heritage and the resulting persistent identifier added to `CITATION.cff` and
the article availability statement.
