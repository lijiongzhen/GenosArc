# Changelog

## 1.0.0-rc2 - 2026-10-22

- Added bounded startup, installation, first-wave, no-progress, and total-run
  timeouts to the Muxi acceptance workflow.
- Added atomic phase/failure state files and process-group cleanup on failure.
- Made shared-checkout Git validation independent of per-node global Git
  configuration.
- Set the cuBLAS workspace required by strict deterministic execution.

## 1.0.0-rc1 - 2026-10-22

- Added stable `compress`, `decompress`, `extract-region`, and `verify` commands.
- Added `genosarc --version` and set the release-candidate version.
- Added full-decode verification plus structural-only archive validation.
- Added exact coordinate extraction by complete contiguous-wave access units.
- Added a generic fail-fast 60-rank x 8-GPU Muxi launcher that invokes only
  the installed CLI.
- Added release provenance capture for the input, model revision and asset
  fingerprint, installed package version, and frozen schema lock.

## 0.1.0 - 2026-10-20

- Extracted the validated FASTA codec into a self-contained Python package.
- Set `speed-v1` (`4096/64/CDF12`) as the only publication writer profile.
- Added coordinate-contiguous wave scheduling.
- Froze archive metadata and chunk/global coordinate-index schemas at v1.
- Replaced absolute paths in new indexes with portable relative references.
- Added header-only migration for validated legacy Speed archives.
- Added public Genos-1.2B revision, file hashes, and license provenance.
