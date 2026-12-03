# Experimental Scope and Accounting

## Complete Genomes

Original rc5, batch 320, BF16 and strict deterministic mode were used on
60 ranks x 8 MetaX C550 GPUs. Successful runs were `hg38_run01`,
`yao_paternal_run04` and `yao_maternal_run01`. Earlier paternal attempts are
not additional successful replicates. These are three different genome inputs,
with one completed run each, not three repetitions of one genome.

| Input | FASTA bytes | Sequence bases | Chunks | Bundle bytes |
| --- | ---: | ---: | ---: | ---: |
| hg38 canonical 25 | 3,139,758,018 | 3,088,286,401 | 127 | 286,492,767 |
| T2T-YAO v2.0 paternal | 2,943,678,513 | 2,914,531,173 | 119 | 266,107,292 |
| T2T-YAO v2.0 maternal | 3,053,496,334 | 3,023,261,607 | 122 | 283,320,064 |

Bundle bytes equal chunk archive bytes + source layout assets + gzip-compressed
global index bytes. Tar packaging overhead and the optional uncompressed index
in the download are excluded. The five shared model files total 4,984,430,154
bytes and are counted separately. Bits/base is 8 x bundle bytes / all reference
sequence bases, including non-ACGT positions.

Full-source reconstruction consumed restored chunks and saved layout data,
without reading the original input for reconstruction. The input was used only
for final byte comparison. Per-chunk success alone is insufficient.

Use `resource_accounting.json` for the manuscript's monotonic rank-0 wall time
and 480-GPU reservation hours. `completion_status.json` also contains an
epoch-based scheduler wall interval that differs by several seconds. These
are different timing boundaries. Reservation hours and worker-slot hours are
elapsed allocation measures, not utilization integrals or billing records.
Scheduler Pending time is excluded.

## Full-FASTA Baselines

Figure 2 includes MFCompress, MBGC2 default, NAF, AGC default, xz, bgzip, gzip
and zstd. MBGC2 and AGC report medians of three runs; the other tools have one
validated run. Exact versions/parameters and recovery semantics are retained
in each `metrics.tsv`. GeCo3's historical sequence-only measurement is retained
but excluded from the full-FASTA comparison. These tested configurations are
not a claim of optimal settings across tools. Timings across CPU tools and the
C550 allocation are not a controlled cross-hardware speedup comparison.

## NVIDIA A40

The original `1.0.0rc5+batch.1` wheel adds configurable positive wave-batch
sizes to rc5 and records/replays the chosen batch. Only three installed package
files differ: `__init__.py`, `codec_commands.py`, `verify.py`. Model, integer
CDF, probability/codec kernels and schema files are unchanged. Base commit,
wheel hashes and original file hashes are provided. This is not the software
artifact used for the complete genomes.

The input is hg38 `chr15:75000001-76000000`, 1 Mb, GC 47.1614%, no N bases.
All three technical repetitions use this same previously selected interval,
batch 64, one A40 (GPU 0), one worker, BF16, requested SDPA attention, strict
determinism and fresh encoder/decoder CLI processes. Anchored waves are
64, 64, 64, 52 after the serial prologue. Requested attention is recorded;
the actual CUDA attention kernel was not instrumented.

Run04 contains all three accepted repetitions. Run01-03 were interrupted and
contributed zero accepted repetitions; the prior precheck is excluded from
statistics. The protocol records exclusions and their hashes. Archive bytes
are 68,548 / 68,544 / 68,548. Mean and sample SD use n=3, ddof=1. Whole archive
hashes differ due to runtime metadata; stored blob hashes are identical. All
three decoded FASTA files match the input byte for byte.

Wall times include model loading and no extra warmup. GPU memory is
one-second sampled device usage including cache, not an exact allocator peak.
GPU 0 had no foreign compute. During repetition 2, other users' GPU 1 compute
was observed in 5 encoder and 23 decoder monitoring samples; host CPU load was
not isolated. Timings demonstrate usability, not isolated performance or a
whole-genome/A40 speed claim.

## Indexed Regions

45 fixed intervals (seed 20261021) were executed on three independent C550
nodes: 10 each of 1 kb, 100 kb and 1 Mb; 5 each of 2 Mb, 10 Mb and 1 Mb
boundary cases. Each node used 8 GPU queues, with one GPU per independent CLI
query. Successful records come from run01/replicate_01,
run04/replicate_02 and run01/replicate_03. Interrupted attempts and the excluded
host attempt are documented in the verification manifest, not pooled into
the 135 successful results.

The original hg38 index and archives were used. Coordinates are 1-based
inclusive. Sequence hashes, interval lengths and access units are checked.
Output FASTA uses a new region header and 80-base lines, so sequence equality
is the region guarantee; original fragment FASTA layout preservation is not
claimed. All 45 outputs have identical FASTA hashes across the three nodes.
Repeated executions are not independent biological samples.

CLI wall time includes a new process/model loading. Filesystem/model caches
were not cleared. Access amplification is all decoded access-unit reference
bases / requested reference bases. Medians and quartiles use linear
interpolation at (n-1)*p over successful executions. No inferential hypothesis
tests are reported.

## Runtime Compatibility

Use the original C550 software/model/runtime to replay C550 archives, and the
recorded A40 extension/runtime for A40 archives. Deterministic execution does
not establish cross-platform CDF identity. Cross-platform archive decoding
and arbitrary hardware/software versions have not been validated.
