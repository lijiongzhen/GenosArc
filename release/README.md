# Frozen release procedure

`build_frozen_release.sh` accepts only a clean, exactly tagged Git commit. It
exports that commit with `git archive`, runs the tests, builds the wheel from
the exported tree, fingerprints the frozen model files, and writes a combined
`release_manifest.json`. The manifest binds the Git commit and tree, wheel and
source hashes, schema lock, and model revision and asset-set fingerprint.

The build is intentionally rejected when the checkout has tracked or untracked
changes or when `HEAD` is not exactly tagged `v1.0.0-rc2`.

`muxi_acceptance_27mb/run_muxi_acceptance_27mb.sh` installs that wheel into a
new venv which inherits only the platform-provided accelerator dependencies.
The test processes the first 27,000,000 bases of the frozen hg38 source on one
eight-GPU Muxi node and requires byte-exact restoration, structural archive
verification, and a valid coordinate index. Before execution it also requires
the runner checkout to be clean and at the exact commit recorded by the release
manifest.

The acceptance runner records its current phase atomically and bounds every
bootstrap operation. Encoding and decoding must reach their first completed
wave within 30 minutes, subsequent log progress may not stop for 30 minutes,
and the complete roundtrip is limited to three hours. A timeout terminates the
child process group and leaves `acceptance_failure.txt` for diagnosis.
