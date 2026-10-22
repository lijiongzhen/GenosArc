# Frozen schemas

The three JSON Schema files and `docs/FORMAT_SPEC.md` define the version 1
archive/index contract. Their SHA256 values are recorded in
`SCHEMA_LOCK.json` and verified by the test suite.

The v1 contract is frozen. Any incompatible change requires a new format
version; corrections to the schema lock must be reviewed as format changes.
