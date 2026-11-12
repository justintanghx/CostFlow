# Contract schema metadata readback

This is a read-only evidence packet, not a migration or deployment entry.
Use only the previously authorized costflow-prod SSH route and the existing
verified maintenance container/user/database binding. Do not discover or open a
different account or target. Pass the fixed `readonly_packet()` from
`scripts/contract_schema_metadata.py` to the existing psql stdin transport with
`-X -qAt -v ON_ERROR_STOP=1`; never put a DSN or password in arguments or output.
The packet uses a repeatable-read READ ONLY transaction, ten-second statement
timeout, two-second lock timeout, and fifteen-second idle transaction timeout.
It contains no SET ROLE, DDL, ledger initialization or business-data query.

Collect just the single JSON row, UTC collection time, exact source SHA-256,
verified target identifier and command outcome. On failure retain a sanitized
error category, not raw connection errors or shell environment. An interrupted
connection cannot leave a write transaction because the packet is read-only.
Do not instantiate a broader archive collector or run its other operations.
Missing ledger/catalog access is a blocker, never permission to create objects.

The row identifies actual session_user/current_user, creator defaults in global
and public namespaces, relevant role inheritance, existing journal owner and
ACL/RLS, and complete migration ledger identities. Creator defaults apply only
to the effective current_user, not every inherited role. A missing journal is
reported as null and never synthesized. Historical archived defaults are not
substitutes for this observation.

This maintenance result deliberately reports runtime_rls_proven=false and
migration_authorized=false. Actual runtime RLS must be read through the existing
costflow_business runtime connection and validated separately; do not SET ROLE
on the maintenance session and present it as runtime evidence. The package does
not accept a migration, alter 092, grant rights or change either release lane.
