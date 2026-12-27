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
