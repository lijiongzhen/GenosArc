# Commands And Recovery

## Preflight

```bash
genosarc-w512 preflight input.fasta runs/preflight \
  --profile genos12b --model /path/to/Genos-1.2B
```

This reads the original FASTA and plans chains on CPU. It verifies the model
configuration fingerprint but does not require weights. A successful preflight
does not mean encoding, decoding or runtime acceptance has completed.

## Encode

```bash
genosarc-w512 encode input.fasta runs/encode \
  --profile genos12b --model /path/to/Genos-1.2B
```

For 10B, change the profile to `genos10b` and supply the corresponding model.
In manuscript mode, window, batch, precision, GPU mapping and chain strategy are fixed by profile.
The default manuscript mode does not tune batch or change window size. The
explicit `--mode portable` accepts `--batch`, `--gpu-ids` and `--dtype` for new
archives; window remains W512. See [A40 and batch](A40_AND_BATCH.md).

Each output directory must be new. Existing directories are rejected without
overwriting data. Encode completion alone is not lossless recovery acceptance.

## Independently Decode

```bash
genosarc-w512 decode runs/encode/full_fasta.gfra1 runs/decode \
  --model /path/to/Genos-1.2B
```

No source FASTA, sidecar reports, saved CDFs or encoder process is needed. The
archive contains the chain plan, side streams and codec configuration. The
decoder recomputes probability distributions using the matching checkpoint.
Retain all of these for long-term recovery:

1. The complete `.gfra1` archive.
2. The exact checkpoint and tokenizer assets listed in the model manifest.
3. This source release or its wheel, including every `_vendor` file.
4. The validated GPU/MACA/PyTorch/Transformers environment.

The decoder verifies source/model/runtime identity, saved blob hashes, CDF
transcript, original file size and SHA-256. `decoded.fa` appears only after
the frozen decoder's checks pass. If the original is available, add
`--verify-fasta input.fasta` for an additional chunked byte-for-byte comparison.
If that optional comparison fails, treat the run as failed even though the
decoder may have already written its own verified output.

Successful decoding has `status=decoded_verified`,
`full_fasta_roundtrip_ok=true` and `cdf_transcript_identical=true` in
`decode_summary.json`; the public launcher's `run_status.txt` has `exit_code=0`.
When requested, `verification.json` also records `bytewise_cmp_ok=true`.

## Existing Manuscript Archives

Use the same decode command above. Profile selection is automatic from the
archive. Historical absolute implementation keys are supported by the frozen
compatibility adapter, which checks every recorded source hash. This does not
bypass implementation validation. Archive formats from the old rc5 release
are different and should be restored using that release.

The two snapshots remain separate because their FASTA chain adapters are not
byte-identical. Do not merge, reformat, trim or edit `_vendor`; even apparently
unused historical files can be included in archive fingerprints. The archived
default mount paths are overridden by the relocatable adapter and the explicit
`--model` argument.

## Inspect And Limits

```bash
genosarc-w512 inspect runs/encode/full_fasta.gfra1
genosarc-w512 check-release
```

`inspect` reads only bounded JSON metadata; it does not verify payload hashes
or demonstrate successful decoding. `--max-input-bytes` defaults to 4294967296
for encode, decode and preflight. Increasing it does not reduce RAM requirements.
Non-FASTA input, unsupported symbols, duplicate/invalid record names and layout
violations are checked by the frozen FASTA parser.

## Logs And Timing

The launch directory contains `launch.json`, the copied release manifest,
`run_status.txt`, direction-specific logs and, for GPU jobs, `gpu_monitor.log`
sampled using `mx-smi` every ten seconds. The codec's summary retains per-worker
peak allocated/reserved GPU bytes. `launch.json` reports wrapper elapsed time;
the codec summary reports its end-to-end codec time. These have different
boundaries because model checks, runtime checks and logging add overhead.

The release does not claim a peak host-memory measurement for every new job.
Use an external scheduler/process-tree memory monitor when collecting new
manuscript resource results. Historical resource data remains in the evidence
table with its original measurement scope.

SIGINT/SIGTERM stop the launched codec process group. Interrupted jobs remain
marked failed and should be inspected; automatic resume or partial archive
recovery is not implemented.
