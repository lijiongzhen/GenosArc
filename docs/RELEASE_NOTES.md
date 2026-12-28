# GenosArc W512 v2.1.0

Complete, byte-preserving DNA FASTA encoding and independent decoding with
pretrained Genos sequence probabilities.

## Included

- Genos-1.2B manuscript profile: eight MetaX C550 GPUs, batch 4608 per GPU,
  adaptive contiguous-run chain assignment.
- Original Genos-10B v1 manuscript profile: eight MetaX C550 GPUs, batch 768 per
  GPU, chains of at most 16,384 bases.
- Rolling KV W512, BF16/SDPA, CDF12, complete FASTA layout recovery, source,
  model, runtime and decoded-file integrity checks.
- An explicit portable mode with configurable batch, GPU selection and
  precision for new local archives. Existing archives retain their original
  numerical runtime and encoding configuration requirements.
- Apache-2.0 software license, installation instructions, model asset
  fingerprints, synthetic recovery example and manuscript evidence summary.

## Validation Scope

The 46 recorded historical archive implementation fingerprints match the
unchanged codec cores (23 accepted complete-file runs for each profile).
The new 14-test suite passed, including independent CPU tiny-model W512
roundtrips for both adapters. These are engineering checks, not Genos GPU
compression measurements.

Real-checkpoint deployment acceptance of the public launcher passed for both
manuscript profiles on eight MetaX C550 GPUs on 2026-12-28. The 134,441-byte
synthetic FASTA passed independent decoding, CDF, SHA-256 and byte comparison
checks at batch 4608 (1.2B) and 768 (10B). The 10B test exercised the W512
rolling cache; the 1.2B fixture has short adaptive chains. See the
[MetaX acceptance record](../evidence/muxi_manuscript_acceptance.json).
These are deployment checks, not new full-genome performance measurements.

Real Genos-1.2B acceptance passed on one NVIDIA A40 at batch 16 and BF16/SDPA,
using the 134,441-byte synthetic recovery fixture. Independent decoding passed
CDF, full-file SHA-256 and byte comparison checks, with W512 cache exercised.
See the [acceptance record](../evidence/a40_genos12b_b16_acceptance.json).
This shared-GPU run is a functionality check, not a speed measurement;
full-genome A40 runs, other batches and Genos-10B A40 acceptance remain pending.

## Install

From the standalone W512 repository root, run:

```bash
python -m pip install -r environments/requirements-codec.txt
python -m pip install --no-deps .
genosarc-w512 check-release
```

Supply platform-appropriate PyTorch and exact checkpoint assets separately.
The wheel and source distributions do not include model weights or genomes.
The `SHA256SUMS` attachment covers the three supplied distribution artifacts.

This release does not provide regional sequence extraction or promise
cross-platform decoding of existing archives. Changing batch or GPU count may
also change the adaptive 1.2B chain partition and compression results.
