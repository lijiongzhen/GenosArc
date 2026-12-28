# Manuscript Evidence

`manuscript_results.csv` contains the 46 completed full-file experiments from
the December 23 manuscript handoff: hg38 and 22 haplotype assemblies from 11
donors, once per model. Internal absolute storage paths have been removed.
The file records actual archive sizes and end-to-end codec times, not subset
extrapolations. It excludes external model weights from archive sizes.

`source_compatibility.json` maps the implementation hashes recorded inside
each archive to the bundled files. Every recorded file matched. It also states
the audit scope and the SHA-256 of the input result table used for packaging.
All 46 records have prior independent decode, CDF-transcript and byte comparison
acceptance. Packaging checks recorded evidence; it is not a new GPU experiment.

For totals and plots, use `archive_bpb = 8 * archive_bytes / sequence_bases`
and weight by summed bytes/bases. Twenty-two haplotypes are not twenty-two
independent donors. 1.2B and 10B differ in both model and chain strategy.
Training independence is not established by this software audit.

`GPU hours = allocated GPUs * codec seconds / 3600`. GPU utilization is a
separate sampled measurement, not a factor in allocated GPU hours. The GPU
and host-memory columns keep the historical measurement scope. This package
does not include raw genomes, model weights or the very large full run logs.

## Eight-C550 Deployment Acceptance

`muxi_manuscript_acceptance.json` records real-checkpoint deployment of both
public manuscript profiles on 2026-12-28, using eight MetaX C550 GPUs. Encoding
and independent decoding succeeded at batch 4608 (1.2B) and batch 768 (10B).
CDF transcripts and full-file SHA-256 matched, and the restored files passed
both the recorded and independently repeated byte comparisons. The recorded
release manifests match the current frozen package manifest.

This synthetic 134,441-byte fixture is a functionality check. The 1.2B adaptive
chains are 2-4 bases long, so they do not exercise rolling-cache eviction; the
10B chains reach 16,384 bases and exercise the W512 cache beyond warmup.
Reported durations and archive sizes are diagnostic, not performance results.
The record excludes model weights, raw logs and internal absolute paths.

## Single-A40 Functionality Acceptance

`a40_genos12b_b16_acceptance.json` records a separate real Genos-1.2B test of
the public portable launcher on one NVIDIA A40, batch 16, BF16/SDPA and W512.
The 134,441-byte synthetic FASTA completed encoding and independent decoding
with identical CDF transcripts, matching SHA-256 and byte comparison.
It includes exact source/model fingerprints and process-local PyTorch memory
peaks. Raw logs and internal absolute paths are excluded from the public record.

The GPU was shared with another job: the recorded durations are diagnostics,
not performance results. This acceptance does not cover complete genomes,
other batches, Genos-10B on A40 or decoding MetaX archives on NVIDIA hardware.
