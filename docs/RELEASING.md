# Publishing This Release

This directory is the upload-ready source tree. Preparing it does not create
a GitHub release, Git tag, PyPI upload or archival DOI. Version `2.1.0` names
this W512 package and distinguishes it from the existing rc5 software.

## Before Publication

1. On the intended eight-C550 runtime, install this package and run
   `examples/roundtrip.sh` once per profile. Keep its complete logs and model
   checks. This step passed for both profiles on 2026-12-28; see the
   [MetaX acceptance record](../evidence/muxi_manuscript_acceptance.json).
   Existing whole-genome evidence supports the unchanged codec cores.
   To claim A40 validation, also run a real-checkpoint roundtrip with
   `MODE=portable BATCH=16 GPU_IDS=0` on an available A40. The CPU tiny-model
   adapter tests alone do not establish real-model CUDA compatibility.
2. Keep the existing rc5 tags and releases available for old archives. Import
   this tree on a new branch of the existing GitHub repository and review the
   change. Avoid mixing the legacy `genosarc` package and the W512 package files.
3. Run CPU checks and build artifacts:

```bash
python -m pip install build
python -m build
python -m pip install --no-deps --force-reinstall dist/genosarc_w512-2.1.0-py3-none-any.whl
genosarc-w512 check-release
python -m unittest discover -s tests -v
```

After the public launcher passes deployment acceptance, tag `v2.1.0-w512` and
attach the sdist, wheel and SHA-256 checksum file to a GitHub release. Archive
that exact tag with an appropriate DOI service, then add the actual DOI to the
manuscript availability statement. No DOI or publication identifier should be
invented in advance.

## Freeze Policy

`src/genosarc_w512/release_manifest.json` fingerprints the packaged code,
environment exports and checkpoint manifests. `check-release` detects accidental
changes; it is a content-integrity aid, not a signed authenticity mechanism.

`tools/freeze_release.py --evidence-csv /path/to/FULL_GENOME_RESULTS.csv` was used
to match this release to the private experiment records and produce the public
evidence table. Do not run it routinely or replace a manifest to suppress a
decoder error. Altering the frozen codec requires a new version, a compatible
archive design and new recovery acceptance, while preserving prior releases.

Generated archives do not contain model weights. Preserve or independently
archive the exact permitted checkpoint assets and runtime used for publication.
