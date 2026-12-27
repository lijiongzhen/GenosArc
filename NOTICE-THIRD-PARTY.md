# License And Third-Party Notices

The GenosArc W512 source package uses Apache License 2.0, continuing the license
of https://github.com/lijiongzhen/GenosArc. The license was checked against the
public repository at commit `e4bc150d940098b21ba5a466e578bc7cf956ace4`.

This package preserves source snapshots of the project's Rolling Assigned
codec, complete-FASTA adapter and rc5 FASTA layout/arithmetic-coding modules.
Their original file bytes are retained for archive fingerprint compatibility;
new packaging and launcher code is provided under the same license.

Model weights are not included. The Genos project is available at
https://github.com/zhejianglab/Genos. Its source and separately distributed
checkpoint assets are publicly released; the official project and the
`ZhejiangLab/Genos-1.2B` and `ZhejiangLab/Genos-10B` model cards identify
Apache-2.0. Direct URLs and compatible revisions are in `docs/MODEL_SOURCES.md`.
Those assets are governed by their upstream terms. This package does not
relicense those assets. Use the terms of the exact checkpoint revision you
obtain; the stored hashes establish identity, not a grant of model rights.

PyTorch/MACA, Transformers, NumPy, safetensors, tokenizers and Brotli are external
dependencies, remain under their own licenses and are not vendored in this
source package. Model hosting, packaging and CI services likewise retain their
own terms. Review the applicable upstream notices when redistributing a full
environment or container image.
