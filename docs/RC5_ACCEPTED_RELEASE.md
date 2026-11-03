# GenosArc v1.0.0-rc5 Accepted Release

The private test prerelease promotes the existing accepted wheel unchanged.
Its code commit is `8ccb906878e421de48930d591ff8babe66ff5455` and its tag is
`v1.0.0-rc5`. No model weights are redistributed. The repository remains
private while the full-scale experiments and publication metadata are completed.

The release page is
<https://github.com/lijiongzhen/GenosArc/releases/tag/v1.0.0-rc5>.
The machine-readable summary is
[`release/evidence/v1.0.0-rc5/acceptance_summary.json`](../release/evidence/v1.0.0-rc5/acceptance_summary.json).

## Artifact identity

| Item | Frozen value |
| --- | --- |
| Package version | `1.0.0rc5` |
| Wheel | `genosarc-1.0.0rc5-py3-none-any.whl` |
| Wheel SHA256 | `d3bbf9233178964d8a90bef9f03679fc5cfe2f27d0ef441ddabc4c5826b01bd4` |
| Source tar SHA256 | `f607f74f780ec3e4e9793cc51fe2cb8c82e6876b72358474667e752eaf6e4610` |
| Schema lock SHA256 | `3c58c1477f4445e679479e6fd2c3c662f51e9c8ee9efdf90eef896645d6acbf1` |
| Writer format | `genosarc-gfarcb/v2` |
| Source-layout companion | `genosarc-source-layout-v1` |
| Coordinate indexes | chunk/global index v1 |
| Model revision | `7774c6bff2af54869436ffa02ef51e944ebbb8a8` |
| Muxi runtime | eight MetaX C550 GPUs; PyTorch `2.6.0+metax20251108.683` |

The release manifest combines the original candidate's actual build-tool
versions with later CPU and GPU acceptance. It does not present the promotion
machine's environment as the environment that built the wheel.

## Acceptance evidence

The isolated installed-wheel CPU gate passed 58 unit tests, 66 fixed FASTA
cases including intended rejections, 1,000 fixed-seed checks, 148 accepted
source-layout roundtrips, 18 expected layout rejections, and 32 installed CLI
commands. CPU layout checks use simulated decoded fragments, as identified
in their reports.

On 3 November 2026, the same wheel passed a real single-node Muxi matrix:

| Check | Observation |
| --- | --- |
| Direct archive v2 roundtrips | 8/8 byte and SHA256 matches |
| Chunk archive v2 roundtrips | 4/4 byte and SHA256 matches |
| Full-source assembly | six original records restored from four actual decoded chunks |
| Source bytes | 10,751,759 |
| Source and restored SHA256 | `6eb0921261307127e9d56101146a65253393b4d1340123e657e328d111232e1a` |
| Lifecycle matrix | two real CLI rejections and four simulated stall/orphan cases passed |
| Normal completion | exit code 0; all 54 phase process groups reaped |
| Wall time | 9,254.17 seconds |
| Reserved eight-GPU node time | 20.56 GPU-hours, including setup and CPU phases |

The matrix covers complex UTF-8 titles, title whitespace, mixed case and DNA
IUPAC symbols, multiple and empty records, blank lines, variable line widths,
mixed LF/CRLF, and present or absent terminal newline. Six direct cases and
three chunk cases contain ACGT and execute model inference; the remaining
zero-ACGT archives use the side-information path.

The assembly path used saved source layout and actual restored chunks. The
original input participated only in the final independent byte comparison.
The attached evidence preserves the exact twelve archives, input fixtures,
decoded chunk files, layout companions and sanitized reports. It supports a
new CPU assembly check without rerunning model inference.

The simulated failures validate the supervisor's timeout and cleanup logic;
they do not claim a real GPU hardware or driver failure was induced.
This is a one-node acceptance, not a 60-rank or complete-genome experiment.

## Download and verification

Authorized GitHub users can download all private release assets:

```bash
gh release download v1.0.0-rc5 \
  --repo lijiongzhen/GenosArc \
  --dir GenosArc-rc5
cd GenosArc-rc5
sha256sum -c SHA256SUMS
```

Install the fixed runtime requirements in a task-local Python 3.10 environment
that inherits the compatible vendor PyTorch, then install this downloaded
wheel with `python -m pip install --no-deps`. The model must be available in a
local directory; compression does not fetch weights automatically.

The tag's source archive, embedded README and schema lock retain their
earlier CPU-stage status wording because the accepted bytes are immutable.
The release manifest and acceptance summary report the later GPU acceptance.
Documentation on the default branch may therefore be newer than the code tag.

## Next validation

Use this exact wheel for full hg38 and T2T-YAO paternal/maternal experiments.
Full-source byte comparisons, layout companions, indexes, timing and resource
accounting should accompany each run. No current claim of full-genome rc5
validation or cross-platform archive interchange is made by this acceptance.
Copyright-holder confirmation and final publication author metadata remain
separate from this private prerelease.
