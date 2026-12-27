# Packaging Validation: 2026-12-28

## Version 2.1.0

- New public suite: 14 tests passed, including two optional real CPU inference
  and arithmetic-code roundtrips through the configurable adapter.
- Both profile adapters were tested at W512, batch 2, one worker, CPU/FP32,
  using a tiny random Mixtral checkpoint. The input crosses the 512-base cache
  boundary and includes mixed case, ambiguity symbols, CRLF and empty records.
  Independent decoding after source deletion and package relocation reproduced
  every original byte; CDF transcript and full-file SHA-256 checks passed.
- A different decoding batch was rejected for both profiles. Unit checks also
  cover unchanged manuscript defaults, configurable GPU lists, invalid batch
  rejection, and automatic restoration of portable archive parameters.
- All 46 historical archive source fingerprints still match the unchanged
  vendor snapshots. The packaged manifest checks 62 files.
- Public CPU preflight with the real 1.2B configuration passed at batch 16,
  one worker: the recovery example has 16 chains, with a maximum length of
  9,363 bases. This is a layout/partition check, not real Genos inference.
- Test environment: Python 3.10, PyTorch `2.7.1+cu126`, Transformers `4.52.4`.
  Real-model A40 acceptance has not been run. The available A40 cards were
  occupied by other jobs; no new GPU inference was launched for these checks.

## Version 2.0.0 Baseline

- Source audit: all 46 recorded archive implementation fingerprints match the
  corresponding frozen snapshot, with 23 complete-file accepted runs per profile.
- Public release tests: 7 passed. They cover source freeze, relocation, mutation
  rejection, bounded headers, profile recognition/parameters, source comparison,
  wrong model rejection and prevention of output overwrite.
- Genos-1.2B snapshot regression: 7 passed, including two true inference/codec
  tests with a tiny random Mixtral model.
- Genos-10B snapshot regression: 7 passed, including the same independent CPU
  roundtrip and legacy-archive recovery tests.
- Tiny-model regression environment: Python 3.10, PyTorch `2.7.1+cu126`,
  Transformers `4.52.4`, explicit CPU/FP32; no GPU inference was used.
- Public CPU preflight: passed with the real 1.2B configuration and generated
  synthetic recovery input. It contains 131,093 sequence characters, mixed
  case, ambiguity symbols, empty records, LF/CRLF and no final newline.
  Its 36,864 chains have lengths 2-4 bp, so the model prediction path will be
  used during the real-node recovery example.

The new public launcher's real-checkpoint eight-C550 recovery example has not
been executed on this packaging host. Run `examples/roundtrip.sh` for each
profile on the validated MACA node before publishing the tag. The CPU results
and historical source audit do not replace that deployment check.
