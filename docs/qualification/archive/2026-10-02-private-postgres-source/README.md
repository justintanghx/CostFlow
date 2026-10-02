# Official PostgreSQL source qualification — 2026-10-02

[Run 37047075696](https://github.com/justintanghx/CostFlow/actions/runs/37047075696)
passed once on standard Ubuntu 24.04. This dated archive preserves the verified
29,632-byte [receipt](records/receipt.json) and [run/artifact identity](records/run-evidence.json)
after the one-day GitHub artifact expires. [INDEX.json](INDEX.json) binds their
exact byte counts, hashes, original implementation and activation identities.
No source or database trees, binaries, credentials, temporary download URLs, or
duplicate raw logs are included. Existing dated archives are unchanged.

The official PostgreSQL 15.8 archive matched SHA-256
`4403515f9a69eeb3efebc98f30b8c696122bfdf895e92b3b23f5b8e769edcb6a`.
Compilation used GCC 13.3, OpenSSL 3.0.13, Make 4.3 and two workers; the main build
took 184.24 seconds and complete provisioning/qualification took 213.6 seconds.
All ten actual synthetic database checks passed, including pgcrypto, SQL
persistence, role privileges and loopback ownership. Owned processes, groups,
observed workers and listener were absent before literal-manifest deletion of
12,177 files and 687 directories.

Implementation: `0b2f1de6520535a0178df559c0f889a55c26757b`, tree
`36a55b191003c8c72b891947985dbf21a7d64c43`. Activation:
`399d44aa13e2ed03073ebd268d45c98ab0f77279`, tree
`f113e770f66d9e9c547f6e93ca429bd62f836106`. These are historical tested identities;
later lifecycle/API preparation must not be represented as executed by this run.

This qualifies the official source-built PostgreSQL runtime only. Native auth
integration, GoTrue source compilation, Supabase container/image parity,
production parity, and the complete cloud plan remain outside its scope.
Account billing usage is separately reviewed by the parent; the receipt records
the supplied zero-cost budget snapshot and enforced bounds, not a live billing
query. Preserve these records as provenance until an explicit retention decision;
future evidence belongs in a new dated directory. Do not rerun this activation.
