# Changelog

## 1.0.0-rc5 - Unreleased

- Defined a genomic FASTA input contract and a SHA256-locked binary test corpus.
- Preserved UTF-8 header bytes, LF/CRLF layout, blank and empty records, and
  the final newline state without implicit normalization.
- Added archive v2 with an explicit event_endings stream, original byte count,
  and full/prefix source scope; retained reading of existing v1 archives.
- Replaced character sentinels in full-file and region reconstruction and
  checked side-stream coverage, positions, and exact ACGT consumption.
- Unified input-symbol validation between the codec, coordinate scanner, and
  FAI planner; fixed missing-final-newline and overlong-terminal-line handling.
- Added a portable source-layout companion with ordered records, exact line
  endings and sparse source slicing. Distributed completion now requires
  full-source assembly, disk-byte equality and source SHA256 verification.
- Counted required layout assets and the compressed global coordinate index
  separately from archive-only storage in cluster bundle metrics.
- Added CPU tests for side streams, all-side-channel CLI archives, source
  slicing and assembly from simulated restored chunks. Actual Muxi inference
  and distributed coding acceptance remain next gates.
- Kept model assets, Transformers, CDF rules, speed-v1 parameters, and
  coordinate-index semantics unchanged.
- Added isolated installed-wheel CPU acceptance with per-phase import origins,
  wheel/source file checks, exact dependency checks and actual CLI operations.

## 1.0.0-rc4 - 2026-10-25

- Added the canonical private GitHub repository and initial maintainer metadata.
- Added GitHub CI, dependency-update configuration, code ownership, and a
  security-reporting policy.
- Recorded the publication Muxi C550 runtime fingerprint and separated it from
  a portable CUDA development environment.
- Restricted Transformers loading to an existing local model directory with
  the frozen Genos revision and `local_files_only=True`.
- Pinned the rc4 user-space runtime and release-build environments, updated
  Brotli and filelock, and retained Transformers 4.52.4 with documented
  call-path triage and frozen model-metadata hashes.
- Added release-build tool versions to the combined release manifest and
  documented the local rc4 security audit.
- Updated release, acceptance, fault-gate, and 60-rank launcher version gates
  to require the rc4 wheel.
- Kept all archive and coordinate-index schemas and the `speed-v1` profile
  unchanged from rc3.

## 1.0.0-rc3 - 2026-10-23

- Added atomic per-worker lifecycle heartbeats for GPU setup, model loading,
  first-block processing, every completed wave, worker completion, and failure.
- Changed encode/decode no-progress detection from log activity to heartbeat
  advancement measured with each node's monotonic shell clock.
- Added a foreground Muxi acceptance entry point with a three-hour whole-job
  deadline and TERM-to-KILL process-group cleanup.
- Separated live monitoring from the submitted job command so a trailing
  `tail -f` cannot keep a completed allocation alive.
- Added a five-case Muxi fault gate for invalid model paths, insufficient GPU
  visibility, and bounded GPU/model/wave hangs.
- Kept all archive and coordinate-index schemas locked at v1.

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
