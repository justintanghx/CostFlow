# Cloud-chain validation archive — 2026-10-02

This directory holds exactly 62 approved sanitized records copied byte for byte from the saved Library archive. The single [INDEX.json](INDEX.json) lists each relative path, purpose, recorded candidate identity (when present), test scope/status, byte count and SHA-256. Per-stage subdirectories live under `records/`; no original or unsanitized duplicate is included.

These are historical and focused records, including known failures, skips, blocked gates, collection inventories and synthetic profiles. They do not establish full A/B/C, Windows GUI/DPAPI, 4GB, restore/migration or release acceptance. Uploading them runs no tests and changes no product or workflow.

Source chain: `bcd839db1f731cc040de7e5794b01a63f6f75cae`; archival parent: `3f56904783c5b31a03c83d1b5dfb7c52e0afe73c`. Each record keeps its original scope and identity; do not attribute all results to the source-chain head. Two files retain the Library archive’s existing redactions.

For recovery, fetch this archival branch and verify every `records` entry in INDEX.json against its SHA-256. Absolute old-workspace paths in historical payloads are metadata; this index supplies the portable paths. Database/cache snapshots, raw profiler binaries, raw workload outputs and unselected evidence referenced by inventories are excluded. Pinned dependencies, external environments and unresolved execution gates are described in the index.

Keep future evidence in a separately approved dated directory. Review retention and a literal cleanup manifest before deleting any published or temporary resources; this task deletes nothing.
