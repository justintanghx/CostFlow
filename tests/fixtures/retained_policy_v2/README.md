# Retained vendor_names.v2 replay inputs

These four byte-exact Python snapshots are test data, not maintained application
modules. They were retained from local immutable image
`sha256:bd839f907fce60ec68236c0742ba5dd82b7a7293e26a38fafd8aaf96a5ab58b1`.
The replay test verifies their original SHA-256 identities before importing them
with SourceFileLoader. Do not format or update the snapshots to current code.
They contain source only, not database rows, credentials, or production evidence.

The existing optional environment bindings can still select independently
retained copies; the exact hash checks are unchanged. These fixtures make the
local Python policy replay reproducible. They do not supply the two historical
container images or establish that production rollback is safe.
