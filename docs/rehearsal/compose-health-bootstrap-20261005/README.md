# Bounded health and UUID bootstrap preparation

2026-10-05; resumes saved WIP `9e740b059e468a36391d176983a06834fc1444af`
on preparation branch `prep/cloud-compose-health-bootstrap-20261005`, based on
the accepted startup repair `25aaf10b9bd309e1052664950133f777de7f9a86`.
The separately delivered CI repair branch/commit `515a9f9a608c24dc1a15965ed0277e0116191dc0`
is unchanged. No production call, deployment, hosted CI run, image pull/build,
production credential/key/grant creation or paid resource was performed for this preparation.

## Repair and operating boundary

The existing offline renderer now emits bounded `CMD` health checks and
`service_healthy` dependencies between actual services. It reuses the retained
graph, vendor candidates and three known Python API loopback endpoints. HTTP
probes exit nonzero on non-200 status even with Python optimization enabled.
Projection/retention have no invented process-only health assertion.

Startup metadata binds scope and phase evidence hashes to the selected target
fingerprint and canonical reference. Database scope emits only DB; application
scope emits nine services after restore/schema/pooler phase acceptance; retention
scope additionally requires the deletion-policy phase. Omitted services cannot
be selected by a wildcard profile. Included services share one profile so their
dependencies remain selectable. The compiler validates supplied hashes, not the
private evidence contents. `execution_supported=false`, parity unverified,
complete ten-service metadata and conservative resource admission remain.

Admin `schema.sql` checks existing session/user ID UUID types before its first
setup DDL and rejects an incompatible text baseline with SQLSTATE42804. It does
not convert, drop or recreate restored tables. Other restored columns/constraints
still need the independent schema oracle. The existing synthetic seed/fixture
has an optional canonical UUID mode; legacy test IDs and default rehearsal
behavior remain. No numbered migration or migration/deploy guard changed.

The [operating definition](../../../deployment/server-reference/STAGING_RESOLUTION.md)
contains the scopes, bounds and four minimum source-discovery bundles. The
UUID synthetic fixture is never a production baseline or a replacement ledger.

## Actual verification

- Focused renderer, retained migration-rehearsal and Admin-security tests:
  **175 passed**, no failure/error/skip, 20.691s. This includes the actual native
  Compose parser, HTTP200/503 under `PYTHONOPTIMIZE=1`, and six serial native
  shell cases using the already-cached pinned Ubuntu image.
- Native healthy-edge cases prove a dependent starts after successful health
  readback, while unhealthy and exited dependencies never start it. Existing
  pooler-shell success/migrate-failure/eval-failure cases still pass.
- The final additional scope list/type guard passed its **11** focused cases;
  this narrow follow-up did not repeat the native cases.
- Actual PG15.8: **2 passed**, no failure/error/skip, 1.701s. UUID sessions survive
  repeated Admin SQL, Business session read/revoke reaches SQL persistence, and
  insert/delete/user-ID-update permissions remain denied. A legacy text fixture
  rejects Admin setup before account-table creation and preserves its data.
- In the same disposable PG15.8 target, the retained canonical seed and
  `_apply_migrations` execute pending versions through086. All **74 ledger rows
  for013–086** match retained filename/SHA. Deliberate061 checksum drift is
  rejected as `migration_checksum_drift`; session data remains unchanged.
  All **86 numbered source files and reference hashes remain unchanged**.
- Ruff, Python AST compilation and `git diff --check` passed. No `costflow/`
  implementation changed, so `gen_docs.py` was not needed. The full product
  acceptance gate is integration work; these are scoped preparation checks.

Native shell cases use Ubuntu digest
`sha256:b1066385161d28ddf6bc7e7b28a9170eec11484c821d1a5150d176cbde41d7f7`,
network none/no ports, read-only root,64MiB per container with equal memory/swap,
0.25CPU/32PIDs and20s intrinsic expiry. Each health case has only two containers.
PG uses the already-cached ordinary PostgreSQL image digest
`sha256:2c0d947901cfeaee8121e4f2f60fc55a4d1d6835708a21c9c70fec8eaf3f3dcb`
with the previously verified public Supabase runtime layer
`sha256:daa7c753cf32cf642610a70e0ace72bd73d924268aa6a157961ae4e8fdae3f3f`
mounted read-only. Actual `server_version_num=150008`;768MiB/equal swap,1CPU,
256PIDs,384MiB PGDATA+16MiB tmpfs, private UNIX socket, no ports/network and300s
intrinsic expiry. The private acquisition adapter is outside Git. It neither
replaces the production runner nor qualifies the complete Supabase OCI image.

Two initial private PG setup attempts stopped before SQL tests (a normalized
Docker readback expectation, then a missing UID1000 passwd entry). Both owned
containers were removed. The final adapter supplies a read-only synthetic passwd
entry for its existing nonroot UID; repository code/guards were unchanged.
Across both focused native runs and three PG attempts, all **21 owned container
IDs** were positively read back absent; no Docker volume remains. Private logs,
JUnit and adapter outputs expire2026-10-12. Public cache/runtime from the prior
CI repair is retained; no broad prune/delete was performed.

The sanitized [validation summary](validation.json) binds tested source bytes,
raw private evidence hashes, exact owned IDs, counts and qualification limits.
Raw evidence paths are local to this execution environment, not cross-environment
deliverables. Only this ordinary preparation branch is published for integration.
Independent read-only code and evidence review passed; it found no material
blocker and confirmed the above qualification limits.

## Remaining qualification

Actual selected-image vendor probes, GoTrue and Supavisor migrations/tenant
writes, the ten-service stack, provider/session/worker readiness, restored real
schema/data, TLS and full deployment/rollback remain unqualified. All-service
intrinsic lifetime/controller-loss handling is also still required before an
authorized detached full-stack run. These tests neither admit Lighthouse load
nor expand the report-only UID998/TAT command's authority. Reuse the existing
restore/deploy entries and owner-selected existing encrypted destination; no new
backup or bootstrap framework is introduced.
