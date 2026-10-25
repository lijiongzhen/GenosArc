# Project decisions and remaining confirmations

This file separates decisions that are already frozen from release metadata
that must still be supplied before changing the repository to public or
tagging the final `v1.0.0` release.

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
8. **Repository**: the canonical source repository is
   <https://github.com/lijiongzhen/GenosArc>. It remains private during the
   release-candidate experiments and will be made public before submission.
9. **Initial maintainer**: Jiongzhen Li (`lijiongzhen`),
   <lijiongzhen@genomics.cn>.
10. **Copyright year**: the first planned public-release year is 2026. The
    legal copyright holder remains unconfirmed.
11. **rc4 visibility**: `v1.0.0-rc4` is a private validation release; it is not
    the public or manuscript-final software release.
12. **Model acquisition**: compression, decompression, and region extraction
    accept only a local model directory. They do not download a model from the
    network. The pinned revision and model metadata hashes are checked before
    Transformers is imported.
13. **Dependency installation**: publication jobs may create a task-local
    virtual environment and install the rc4 requirements. Transformers remains
    fixed at the validated `4.52.4`; it is not upgraded solely to silence an
    advisory scanner.

## Required before public release

1. **Copyright notice**: provide the exact legal copyright holder for
   `NOTICE`. Do not infer this from the author list, maintainer, email domain,
   or affiliation.
2. **People metadata**: provide the complete software-author list for
   `CITATION.cff` and the article authors, affiliations, corresponding author,
   and ORCID identifiers. The repository maintainer is already recorded.
3. **Persistent archive service**: choose Zenodo or Software Heritage and add
   the resulting DOI or persistent identifier after the first release.
4. **PyPI publication**: confirm whether `genosarc` should also be published to
   PyPI so users can run `python -m pip install genosarc`.
5. **Public visibility**: run the history and release-asset audit once more,
   then explicitly change the repository from private to public before
   manuscript submission.

## Retained compatibility decision

The release writer emits only the frozen v1 canonical-JSON archive. The reader
retains migration support for legacy experimental V2B headers; this does not
make V2B part of the public write format.
