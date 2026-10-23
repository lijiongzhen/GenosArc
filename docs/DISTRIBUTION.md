# Distribution and installation

The names `GenosArc` and `genosarc` do not create a download service by
themselves. Users can install the software directly only after a source
repository or package artifact is made accessible.

## Current local checkout

The current draft can be installed from this checkout:

```bash
cd /path/to/GenosArc
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install .
genosarc --help
```

Use `python -m pip install -e .` only for development, where source edits
should immediately affect the installed command.

## After the GitHub repository is created

Users can clone a tagged release and install it:

```bash
git clone --branch v1.0.0-rc3 --depth 1 \
  https://github.com/OWNER/GenosArc.git
python -m pip install ./GenosArc
genosarc --help
```

They can also install a tag directly without retaining a checkout:

```bash
python -m pip install \
  "genosarc @ git+https://github.com/OWNER/GenosArc.git@v1.0.0-rc3"
```

Replace `OWNER` only after the final GitHub organization or user is known.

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
