# rc4 local security audit

Audit date: 2026-10-25.

## Scope

This audit covers the local `1.0.0-rc4` candidate source tree, Git history,
built wheel, release metadata, and the publication runtime dependency
fingerprint. It does not cover the Muxi platform, the upstream Genos model
implementation, GitHub organization settings, or artifacts that have not yet
been uploaded.

## Passed checks

- Pattern scans found no GitHub token, cloud access key, private-key header,
  password assignment, or secret/token assignment in the working tree or Git
  patch history.
- No FASTA, model weight, `.gfarcb`, wheel, cache, or file larger than 5 MiB is
  tracked in the release source tree.
- The built wheel contains neither private paths nor the pending copyright
  template. It contains the Apache-2.0 license and third-party model notice.
- The release model-provenance report records relative asset names and hashes
  but redacts the local model directory path.
- The wheel installs into an isolated Python 3.10 environment, `pip check`
  reports no broken requirements, and the installed CLI reports
  `genosarc 1.0.0-rc4`.
- Bandit reported no high-severity finding. Its Hugging Face remote-download
  findings were addressed by requiring an existing local model directory and
  passing `local_files_only=True` to Transformers.
- Bandit's seven remaining findings are low severity. They are the release
  manifest's argument-vector `git` invocation (without a shell), optional
  compressor fallbacks, and best-effort GPU cache cleanup; manual review found
  no command-injection or silent archive-integrity path in these findings.

## Dependency findings

The initial clean local validation environment produced 39 unique advisories
across five distributions. The rc4 candidate lock updates Brotli, filelock,
pip, and setuptools while keeping the validated Transformers version:

| Distribution | Version | Unique advisories | Resolution status |
| --- | ---: | ---: | --- |
| Brotli | 1.2.1 | 0 | Updated from 1.1.0; a fixed test vector has identical quality-11 bytes. |
| filelock | 3.20.3 | 0 | Patch update from the Muxi-observed 3.20.0. |
| pip | 26.2.2 | 0 | Release-build tool only. |
| setuptools | 84.2.1 | 0 | Release-build tool only. |
| transformers | 4.52.4 | 17 | Retained with a constrained trust boundary and call-path triage. |

The resulting candidate environment passes `pip check`. `pip-audit` reports
only the 17 unique Transformers advisories; their applicability and mitigations
are recorded in `docs/TRANSFORMERS_4_52_4_ADVISORY_TRIAGE.md`. The historical
Muxi Brotli package came from a conda build URL without an exact version in
`pip freeze`, so rc4 installs 1.2.1 in its task-local environment and records a
fresh runtime report.

The private rc4 candidate may proceed to compatibility testing after the
locked versions pass the 27-Mb Muxi acceptance. Transformers must not be
silently upgraded: model logits and deterministic execution are part of the
lossless codec contract. Only the pinned local Genos-1.2B asset set may be
loaded, and remote model identifiers are rejected.

## Remaining external checks

- Enable GitHub secret scanning and private vulnerability reporting.
- Review repository members, deploy keys, Actions permissions, and Release
  assets before changing visibility to public.
- Repeat dependency and credential scans on the exact tagged commit and
  downloaded wheel.
- Run the rc4 fault gate and 27-Mb acceptance on Muxi, preserving the runtime
  report and installed-package snapshot.
