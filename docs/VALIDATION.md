# Validation Scope

The packaging audit checks the implementation fingerprint saved in each of
46 historical archives against the bundled source files. It also checks archive
size, source identity and recorded decoder acceptance against the result table.
It does not rehash every multi-gigabyte payload, rerun `cmp` for all historical
outputs or repeat whole-genome GPU jobs.

Public CPU tests cover source freeze, relocation, tampering rejection, bounded
header parsing, exact profile command construction, wrong checkpoint rejection,
output collision rejection and byte comparison including FASTA layout.

The frozen codec snapshots include optional true inference/codec regression
tests. In a compatible CPU test environment with PyTorch 2.5+ and Transformers
4.52.4, run each snapshot separately because their internal module names match:

```bash
cd src/genosarc_w512/_vendor/genos12b
GENOSARC_TEST_TINY_MODEL=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 \
  python -m unittest discover -s tests -v
```

Repeat in `_vendor/genos10b`. The random tiny Mixtral model, CPU/FP32, reduced
batch and short KV window exercise actual arithmetic coding, new-process
decoding, source deletion, path relocation, legacy fingerprint compatibility
and rejection after source modification. They are engineering tests, not Genos
compression results or cross-platform acceptance for production archives.

The deployable minimal recovery example is `examples/roundtrip.sh`. It uses
the actual checkpoint and frozen eight-C550 profile. Its acceptance is distinct
from the CPU regression tests and the existing full-genome records. Keep the
new launcher's real-node acceptance logs before tagging a public release.
