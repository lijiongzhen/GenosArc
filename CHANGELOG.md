# Changes

## 2.1.0 Configurable CUDA Entry

- Add explicit portable encode mode with configurable batch, visible GPU IDs
  and BF16/FP32, intended for NVIDIA CUDA reproduction including one A40.
- Retain the original manuscript defaults and all frozen inference/coding files.
- Record portable adapter identity in archive fingerprints; decode reuses the
  saved batch, card mapping and precision and requires the original runtime.
- Add W512 small-model roundtrip tests and A40 setup/recovery instructions.
- Changing batch or GPU count changes adaptive 1.2B chain plans; portable runs
  are separate configurations, not duplicates of the manuscript measurements.

## 2.0.0 W512

- Freeze separate manuscript Genos-1.2B/W512/b4608 and Genos-10B-v1/W512/b768
  complete-FASTA codec snapshots without changing their inference or coding code.
- Add the `genosarc-w512` public command, portable packaging, exact model/runtime
  validation, source manifests and a 46-experiment source-compatibility audit.
- Include Apache-2.0 license, installation and deployment instructions,
  synthetic complete-file recovery example and CPU regression checks.
- Preserve historical source identity and complete-file `.gfra1` recovery;
  regional extraction and general cross-runtime decoding are outside this release.

This version is separate from the older GenosArc rc5 archive implementation.
