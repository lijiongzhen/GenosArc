# Full-FASTA Baseline Reproduction

Use normalized hg38, SHA256
`ed20dceeb315cffa2bc3de050d846eceefc552451fef741f0dd95b0149d10fce`.
Tool versions and original commands are under `publication/records/baselines/`.

| Tool | Version | Encoding |
| --- | --- | --- |
| MFCompress | 1.01 | `MFCompressC -2 -p 8 -t 8 -o archive.mfc input.fa` |
| MBGC2 | 2.1.6 | `mbgc c -m 1 -t 8 -I -i input.fa archive.mbgc` |
| NAF | 1.3.0 | `ennaf -1 --strict --fasta --temp-dir tmp input.fa -o archive.naf` |
| AGC | 3.2.5, build 20261016.1 | `agc create -t 8 -o archive.agc input.fa` |
| xz | 5.8.4 | `xz -6 -T8 -c input.fa > archive.xz` |
| bgzip | htslib 1.24 | `bgzip -l 6 -@ 8 -c input.fa > archive.bgz` |
| gzip | 1.14 | `gzip -6 -c input.fa > archive.gz` |
| zstd | 1.5.7 | `zstd -3 -T8 -f input.fa -o archive.zst` |

Use a new working directory and `tmp/` directory per run. Wrap commands in
`/usr/bin/time -v -o encode.time.txt`; record exit status, archive bytes/SHA256
and decoded SHA256. MBGC2 and AGC have three repetitions; other entries have
one completed run in the submitted evidence.

```bash
MFCompressD -t 8 -o restored.fa archive.mfc
mbgc d -t 8 archive.mbgc decoded
unnaf --fasta --line-length 60 archive.naf -o restored.fa
agc getcol -t 8 -l 60 -o decoded archive.agc
xz -T8 -dc archive.xz > restored.fa
bgzip -@ 8 -d -c archive.bgz > restored.fa
gzip -dc archive.gz > restored.fa
zstd -q -T8 -dc archive.zst > restored.fa
```

MBGC2/AGC write a decoded directory; select its single restored input FASTA.
Require `cmp input.fa restored.fa` and matching SHA256. NAF/AGC require the
external line length 60 for this input. General recovery semantics remain as
recorded in the original metrics: passing byte comparison on this fixed input
does not establish arbitrary FASTA layout preservation.

Bits/base uses 3,088,286,401 reference sequence bases. GeCo3 is sequence-only
and excluded from Figure 2's full-FASTA group. Original tool-fetch/build and
benchmark scripts are in `publication/historical_launchers/baselines/` with
site paths redacted.
