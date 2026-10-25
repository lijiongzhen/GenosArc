# Security policy

## Supported version

Security and integrity fixes are currently developed against the latest
`1.0.0` release candidate and the `main` branch.

## Reporting a vulnerability

Do not open a public issue for a suspected vulnerability, archive-integrity
problem, credential exposure, or unsafe crafted input. Contact Jiongzhen Li at
<lijiongzhen@genomics.cn> with the affected version, reproduction steps, and
expected impact. GitHub private vulnerability reporting will become the
preferred route once it is enabled for the public repository.

GenosArc archives require the recorded compatible model and runtime family.
A cross-platform decode mismatch is not automatically a security issue, but
unexpected acceptance of corrupted metadata or stored blobs should be reported.

## Model trust boundary

GenosArc only loads a model from an existing local directory and passes
`local_files_only=True` to Transformers. The private rc4 candidate retains the
`trust_remote_code` setting used by the validated experiment runtime, so model
directories remain executable-code trust boundaries even though the frozen
Genos configuration uses the built-in Mixtral implementation. Use only the
documented Genos-1.2B revision after its metadata and asset-set SHA256 values
have been verified; do not point the CLI at an untrusted or writable model
directory. See `docs/TRANSFORMERS_4_52_4_ADVISORY_TRIAGE.md`.
