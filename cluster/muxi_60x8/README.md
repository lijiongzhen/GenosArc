# Generic Muxi 60-rank x 8-GPU launcher

This launcher is part of the GenosArc release candidate. It runs the frozen
`speed-v1` profile on 60 scheduler ranks with eight visible MetaX C550 GPUs per
rank. It never imports repository or experiment-directory Python code. Every
Python operation is reached through the installed `genosarc` executable.

The launcher performs indexed FASTA slicing, compression, complete
decompression, byte-for-byte per-chunk comparison, structural archive
verification, chunk-index construction, global-index construction, original
source-file assembly and final aggregation. Any failed command or roundtrip
mismatch creates a shared abort
marker; active ranks terminate through their watchdogs. Each long-running phase
has a hard timeout. Encoding and decoding additionally publish atomic,
per-worker heartbeats; the watchdog compares heartbeat changes with the local
shell's monotonic `SECONDS` counter and never subtracts timestamps written by a
different node. Structural verification and chunk-index construction each have
a separate five-minute hard limit.

Install the wheel and the exact packages in
`environments/muxi-c550-rc5-requirements.txt` into the same task environment
first. The launcher verifies every locked version on every rank; it deliberately
does not perform 60 concurrent network installations. Submit the following
command once through the Muxi 60-rank job launcher, so that the platform invokes
it on all 60 ranks:

```bash
export SOURCE_FASTA=/absolute/path/input.fa
export MODEL=/absolute/path/Genos-1.2B
export OUT_ROOT=/absolute/path/new-output-root
export EXPECTED_SOURCE_SHA256=<sha256>
export RUNTIME_REQUIREMENTS=/absolute/path/to/muxi-c550-rc5-requirements.txt

exec /absolute/path/to/run_muxi_60x8.sh
```

The launcher must remain the foreground scheduler command: do not append
`nohup`, `&`, or `tail -f`. `OUT_ROOT` must be new. The rc5 launcher requires
the installed command to report `genosarc 1.0.0-rc5`. The scheduler records the installed GenosArc version,
the exact locked package versions on every rank,
input SHA256, public model revision, model asset-set SHA256, schema lock, rank
identity, per-chunk results, global coordinate index, wall time, and allocated
GPU-hours. Rank 0 stores original titles, record order, line widths, mixed LF/CRLF
and final-terminator state in a source-layout companion; it builds a sparse
sequence seek index instead of requiring fixed FASTA line widths. Empty records
remain in the layout without generating chunks. An all-empty source needs only
the CPU layout/assembly commands.

Final assembly consumes restored sequence fragments and the source layout.
It reconstructs `whole_genome_restored.fa` and directly compares it with the
original source. A matching per-chunk roundtrip alone is insufficient. The
assembly phase has a default 1,800-second hard limit, configurable through
`ASSEMBLY_TIMEOUT_SECONDS`. Final aggregation requires this full-source gate.
Archive-only bytes are reported separately from bundle bytes, which also
include required layout assets and the compressed global coordinate index.
See [the layout specification](../../docs/SOURCE_LAYOUT_SPEC.md). Completed rc5
whole-genome experiments and original site-specific orchestration are now
documented in the [publication evidence](../../publication/README.md). This
generic launcher is a portable entry point; recorded cluster timing comes
from the original orchestration, not a new run of this generic launcher.
