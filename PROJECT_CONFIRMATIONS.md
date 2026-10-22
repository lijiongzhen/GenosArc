# Project decisions and remaining confirmations

This file separates decisions that are already frozen from release metadata
that still needs to be supplied before creating the public repository or
tagging `v1.0.0-rc1`.

## Confirmed decisions

1. **Identity**: software name `GenosArc`, Python distribution and import
   package `genosarc`, CLI `genosarc`, and archive suffix `.gfarcb`.
2. **Software license**: Apache License 2.0.
3. **Model-license wording**: report both upstream statements without merging
   them: the Genos GitHub repository says Apache-2.0, and the Genos-1.2B
   Hugging Face model card says MIT.
4. **Supported v1 platform**: MetaX C550 on Muxi is the officially supported
   runtime and the paper-validation platform. NVIDIA A40/CUDA will be tested
   later and is not part of the initial v1 support claim.
5. **Release archive**: publish GitHub Releases and create a persistent
   snapshot with either Zenodo or Software Heritage.
6. **Frozen format**: do not add per-wave checksums to archive v1. Add them as
   an independent integrity sidecar or in a future archive v2.
7. **Profile scope**: the Speed profile is the publication profile; new
   `8192/64/b224` Storage-profile experiments are not planned.

## Required before public release

1. **GitHub location**: provide the final organization/user and repository URL.
2. **Copyright notice**: provide the exact legal copyright holder and year for
   `NOTICE`. Do not infer this from the author list or affiliation.
3. **People metadata**: provide authors, affiliations, corresponding email,
   ORCID identifiers, and the repository maintainer for `CITATION.cff` and
   `CODEOWNERS`.
4. **Persistent archive service**: choose Zenodo or Software Heritage and add
   the resulting DOI or persistent identifier after the first release.
5. **PyPI publication**: confirm whether `genosarc` should also be published to
   PyPI so users can run `python -m pip install genosarc`.

## Retained compatibility decision

The release writer emits only the frozen v1 canonical-JSON archive. The reader
retains migration support for legacy experimental V2B headers; this does not
make V2B part of the public write format.
