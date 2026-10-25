# Release readiness

Assessment date: 2026-10-25.

## Private rc4 candidate

The rc4 metadata and local wheel have passed local build validation. This does
not yet constitute the frozen rc4 release because the changes are not committed
or tagged and the wheel has not been downloaded from GitHub. The canonical
private repository is <https://github.com/lijiongzhen/GenosArc> and the initial
maintainer is Jiongzhen Li (`lijiongzhen`, <lijiongzhen@genomics.cn>).

The archive and coordinate-index schemas remain frozen at v1. The rc4 release
must be built from a clean commit carrying the exact `v1.0.0-rc4` tag. The
wheel is built once, uploaded to the private GitHub pre-release, downloaded for
the Muxi acceptance run, and verified against `release_manifest.json`.

## Pattern-based repository audit

The tracked tree and Git patch history were checked for common GitHub tokens,
cloud access keys, private-key headers, password assignments, and secret/token
assignments. No candidate credential was found. Git does not track model
weights, FASTA inputs, `.gfarcb` archives, wheels, build directories, output
directories, Python bytecode, or test caches.

No user-specific experiment path is present in release code or documentation.
The only functional `/mnt` path is an intentionally invalid absolute-path
fixture in an index-schema unit test. `/opt/maca` is a platform runtime
default, not a user or data path.

This audit is pattern based and does not replace GitHub secret scanning or a
final manual review before the repository becomes public.

## Public-release blockers

- Exact legal copyright holder for the 2026 notice.
- Complete software authors for the final `CITATION.cff`.
- Article authors, affiliations, corresponding author, and ORCID identifiers.
- Zenodo or Software Heritage selection and persistent identifier.
- Final decision on optional PyPI publication.
- Successful private rc4 Muxi acceptance, complete hg38 run, and complete
  T2T-YAO paternal and maternal runs.
- A final history, Actions-log, issue, Release-asset, and credential audit
  immediately before changing repository visibility to public.
- Muxi compatibility validation of the locked dependencies and accepted-risk
  Transformers triage in `docs/SECURITY_AUDIT_RC4.md`.
