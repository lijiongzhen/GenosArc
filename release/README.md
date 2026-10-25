# Frozen release procedure

`build_frozen_release.sh` accepts only a clean, exactly tagged Git commit. It
exports that commit with `git archive`, runs the tests, builds the wheel from
the exported tree, fingerprints the frozen model files, and writes a combined
`release_manifest.json`. The manifest binds the Git commit and tree, wheel and
source hashes, schema lock, and model revision and asset-set fingerprint.
It also records the rc4 runtime-lock hash and the exact build-tool versions.
The release-facing model-provenance report omits the local model directory
while retaining relative asset names, sizes, and hashes.

The build is intentionally rejected when the checkout has tracked or untracked
changes or when `HEAD` is not exactly tagged `v1.0.0-rc4`.

`muxi_acceptance_27mb/run_muxi_acceptance_job.sh` is the foreground job entry
point. It supervises the internal acceptance runner as a process group and
installs that wheel plus the exact rc4 runtime requirements into a new venv.
The virtual environment inherits the platform-provided PyTorch/MetaX stack;
the release does not replace that vendor runtime.
The test processes the first 27,000,000 bases of the frozen hg38 source on one
eight-GPU Muxi node and requires byte-exact restoration, structural archive
verification, and a valid coordinate index. Before execution it also requires
the runner checkout to be clean and at the exact commit recorded by the release
manifest.

The acceptance runner records its current phase atomically and bounds every
bootstrap operation. Encoding and decoding must reach their first completed
wave within 30 minutes. Structured per-worker heartbeats must then advance at
least every 30 minutes. The complete job, including installation and planning,
is limited to three hours. A timeout sends TERM to the child process group,
waits 30 seconds, sends KILL to survivors, and leaves failure records for
diagnosis. Run `monitor_acceptance.sh` from a separate shell when live output is
needed; the submitted Muxi command must not append `tail -f`.

Before the full acceptance run, `run_release_fault_gate.sh` exercises five bounded
failure paths on one eight-GPU Muxi node: an invalid model path, a nine-GPU
requirement on the eight-GPU node, a simulated stuck GPU API, a stalled model
load, and a stalled worker after its first wave. The gate passes only when all
five cases terminate nonzero with the expected reason and the supervised
process group is reaped.

Prepare the release-build environment with the frozen build tools before
calling `build_frozen_release.sh`:

```bash
python -m venv /absolute/path/to/rc4-build-venv
/absolute/path/to/rc4-build-venv/bin/python -m pip install \
  --requirement /absolute/path/to/GenosArc/release/build-requirements.txt
```

Run the fault gate as a foreground one-node Muxi command before acceptance:

```bash
exec env \
  OUT_ROOT=/absolute/path/to/new-fault-gate-output \
  WHEEL=/absolute/path/to/genosarc-1.0.0rc4-py3-none-any.whl \
  /absolute/path/to/release/muxi_acceptance_27mb/run_release_fault_gate.sh
```

Submit the acceptance runner as the foreground command:

```bash
exec env \
  OUT_ROOT=/absolute/path/to/new-acceptance-output \
  WHEEL=/absolute/path/to/genosarc-1.0.0rc4-py3-none-any.whl \
  RELEASE_MANIFEST=/absolute/path/to/release_manifest.json \
  SOURCE_FASTA=/absolute/path/to/hg38.fa \
  MODEL=/absolute/path/to/Genos-1.2B \
  /absolute/path/to/release/muxi_acceptance_27mb/run_muxi_acceptance_job.sh
```

For live output, open a separate shell on a node that can see the output path:

```bash
OUT_ROOT=/absolute/path/to/new-acceptance-output \
  /absolute/path/to/release/muxi_acceptance_27mb/monitor_acceptance.sh
```
