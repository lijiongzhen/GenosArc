# rc5 CPU gate and acceptance status

The working release is 1.0.0-rc5, with archive v2 and unchanged speed-v1
inference settings. The rc4 tag and frozen rc4 checkout are not modified.
The CPU gate itself does not create a Git tag or GitHub release. The exact
candidate wheel subsequently passed real Muxi inference and lifecycle
acceptance and was promoted without rebuilding. See
[the accepted release](RC5_ACCEPTED_RELEASE.md) for the frozen identity and
evidence. Original reports retain the state recorded when each gate ran.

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

## Completed gates and next validation

The candidate commit, wheel build, isolated installation and CPU verification
are complete. A separate real Muxi matrix passed eight direct archive v2
roundtrips, four real chunk roundtrips, original-file assembly and six
lifecycle cases on one eight-GPU C550 node. The eight on-platform direct fixtures
are a selected boundary matrix; the entire 66-case CPU corpus was not rerun
as GPU inference. The zero-ACGT fixtures use the side-information path.

The release freezes that accepted wheel and its original code commit. Full
60-rank, complete hg38 and complete T2T-YAO rc5 experiments remain the next
validation stage. Historical-v1 GPU archive recovery is not a requirement
for this private prerelease and is not claimed by this acceptance.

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
