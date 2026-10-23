# Generic Muxi 60-rank x 8-GPU launcher

This launcher is part of the GenosArc release candidate. It runs the frozen
`speed-v1` profile on 60 scheduler ranks with eight visible MetaX C550 GPUs per
rank. It never imports repository or experiment-directory Python code. Every
Python operation is reached through the installed `genosarc` executable.

The launcher performs indexed FASTA slicing, compression, complete
decompression, byte-for-byte per-chunk comparison, structural archive
verification, chunk-index construction, global-index construction, and final
aggregation. Any failed command or roundtrip mismatch creates a shared abort
marker; active ranks terminate through their watchdogs. Each long-running phase
has a hard timeout. Encoding and decoding additionally publish atomic,
per-worker heartbeats; the watchdog compares heartbeat changes with the local
shell's monotonic `SECONDS` counter and never subtracts timestamps written by a
different node. Structural verification and chunk-index construction each have
a separate five-minute hard limit.

Install the wheel into the Muxi environment first. Submit the following command
once through the Muxi 60-rank job launcher, so that the platform invokes it on
all 60 ranks:

```bash
export SOURCE_FASTA=/absolute/path/input.fa
export MODEL=/absolute/path/Genos-1.2B
export OUT_ROOT=/absolute/path/new-output-root
export EXPECTED_SOURCE_SHA256=<sha256>

exec /absolute/path/to/run_muxi_60x8.sh
```

The launcher must remain the foreground scheduler command: do not append
`nohup`, `&`, or `tail -f`. `OUT_ROOT` must be new. The scheduler records the installed GenosArc version,
input SHA256, public model revision, model asset-set SHA256, schema lock, rank
identity, per-chunk results, global coordinate index, wall time, and allocated
GPU-hours. The source FASTA does not need a pre-existing `.fai`; rank 0 creates
and freezes a private index under the output root.
