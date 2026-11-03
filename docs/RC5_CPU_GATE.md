# rc5 CPU gate and next validation steps

The working release is 1.0.0-rc5, with archive v2 and unchanged speed-v1
inference settings. The rc4 tag and frozen rc4 checkout are not modified.
This gate does not create a Git tag, GitHub release, or final release wheel.

## CPU validation

Use an isolated environment with the required numpy, jsonschema, and
Brotli==1.2.1 packages. From the checkout:

    PYTHONPATH=src:. python -m unittest discover -s tests -v
    PYTHONPATH=src:. python -m validation.fasta_boundaries.run_cpu_validation \
      --out-root /absolute/new/output/path
    PYTHONPATH=src:. python -m validation.source_layout.run_cpu_validation \
      --out-root /absolute/another/new/output/path

The output directory must not exist. The frozen corpus is checked before any
case is run. Inputs, persisted side streams, reconstructed files, per-case TSV,
and summary JSON are retained. GPU inference is explicitly marked untested.
The source-layout gate additionally retains portable bundles of layout metadata,
compressed events and simulated decoded fragments. Planning sources and sparse
seek indexes are removed before restoration. Original disk bytes, sizes and
SHA256 values are checked independently after assembly.

## Remaining gates

1. Review this diff, commit the rc5 candidate, build/install its wheel, and
   rerun CPU verification against installed code.
2. Validate the CPU-tested source-layout/assembly path with actual distributed
   compression and decompression. The launcher now enforces full-source
   byte/SHA256 acceptance; the CPU gate uses simulated restored fragments.
3. Run the frozen positive FASTA corpus through actual Muxi model inference,
   including block/wave tails and an 8-GPU multi-record acceptance run.
4. Confirm old-v1 GPU archive recovery and existing lifecycle fault cases.
5. Freeze the validated artifact identity before full hg38 and T2T-YAO runs.

The historical rc4 acceptance results remain historical rc4 evidence.

## Installed-wheel CPU acceptance

After fixing a local candidate commit, export that exact commit with git
archive and build its wheel using the frozen build tools. Install the runtime
requirements and wheel into a new Python 3.10 virtual environment without
system-site-packages. No model assets or accelerator runtime are required.

From an empty work directory, run the exported
release/run_installed_cpu_gate.py with the runtime Python's -I option and
--bundle, --wheel, --commit and --out-root arguments. The output root must be
new. Tests and reference files come from the export; production modules must
come from the installed wheel. The gate rejects a source PYTHONPATH, inherited
system packages, incorrect dependency versions or installed files differing
from the candidate wheel/export.

Each phase records installed-code provenance before and after execution.
The four bounded phases cover unit tests, frozen FASTA side-stream checks,
source-layout assembly with simulated decoded fragments, and actual installed
CLI operations. This produces an acceptance_status.json binding the candidate
commit, wheel SHA256, schema lock, declared model identity and exact installed
dependencies. Model identity is recorded, not rehashed or inferred on a GPU.
No final release tag or GitHub publication is needed for this local gate.
