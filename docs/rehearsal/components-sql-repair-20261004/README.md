# Component SQL repair and disabled replacement candidate

2026-10-04. The first component executor query had a catalog error: it selected
`pg_authid.rolconfig`, which does not exist. Actual local PostgreSQL17.11/psql17.11
reproduced exit3 and SQLSTATE42703 before globals or the first restore. The
[repair](../../../scripts/phase9_local_dump_restore.py) joins
`pg_catalog.pg_db_role_setting.setconfig` at `setdatabase=0`, keeps the real
`pg_authid.rolpassword` fingerprint and fully qualifies the catalog/function.
[PostgreSQL15's catalog](https://www.postgresql.org/docs/15/catalog-pg-authid.html)
and [role-setting catalog](https://www.postgresql.org/docs/15/catalog-pg-db-role-setting.html)
support this correction. The [original run37190411989 archive](../components-native-attempt-20261004/README.md)
still lacks its actual SQL subprocess return code, SQLSTATE and stderr; these
new local observations do not fill or rewrite that historical gap.

The replacement [candidate](../../../tests/native_same_host_components_recovery.py)
and [workflow](../../../.github/workflows/same-host-components-synthetic.yml)
are **disabled**, with blank source/review/reservation fields. This preparation
activates no CI and grants no retry. The consumed original ref/approval remain
unchanged. A future separately reviewed creation-only ref would be
`refs/heads/cloud/same-host-components-repaired-20261004`, attempt1 only.
[plan.json](plan.json) and [approval.template.json](approval.template.json) are inert.

Final focused checks:674 passed (668 offline and6 actual PostgreSQL tests),
0 failed/errored/skipped, in14.80seconds; Ruff, five-file compile and30 local
links/anchors passed. All seven final-suite servers stopped cleanly and socket
absence was verified. No full product gate or historical native lane was rerun.

## Actual SQL/client evidence

[local-sql-evidence.json](local-sql-evidence.json) records actual subprocesses
and server lifecycle. Public Debian packages were hash/size checked against its
package index and extracted privately without an OS install; exact versions and
package SHA256 are in [package-provenance.json](package-provenance.json).
The [opt-in tests](../../../tests/test_component_sql_contract_native.py) create
private Unix-socket-only clusters with16MiB shared buffers,8 connections and an
intrinsic180second deadline. Each server stops and socket absence is verified
before the next case. There is no Docker container, network listener, production
DSN, business input, host invocation or paid resource in this local run.

| Actual check | Observed contract |
| --- | --- |
| Old executor query | psql exit3, SQLSTATE42703; corrected query handles both absent settings and a real setting row. Changing the actual password verifier changes the fingerprint; password stdout is never evidence. |
| Retained stdin bridge | Actual psql through `_run` → `_diagnostic_run` temporary-file/Popen stdin returns exact JSON plus newline. `-AtX --quiet --set=ON_ERROR_STOP=1 --single-transaction --file=-` is retained. |
| Variables / identifiers | Stdin `:'value'` and `:"name"` work; `--command` does not substitute the psql variable and reports42601. Component metadata uses the validated, quoted Python placeholder mapping, with no psql variable dependency. |
| Multi-statement failure | A middle divide-by-zero gives exit3/22012, rolls back the first CREATE ROLE and never creates the last role. |
| Oracle transaction | A writing CTE under `SET TRANSACTION READ ONLY` gives exit3/25006 and leaves no row. Read-only protection remains enabled. |
| CREATE DATABASE | Inside `--single-transaction` gives exit3/25001. Retained standalone `createdb -U supabase_admin --template=template0 --owner=supabase_admin` succeeds; an existing-target collision gives exit1, no inferred SQLSTATE and no drop/reuse. |
| Two-DB positive | Real custom dumps of37 rows in each DB restore into fresh targets, preserving owners, ACL/RLS/policy, extension and database/role-in-DB settings. Injected sequence93/called becomes41/not-called; final DB/global/sequence oracles match. |
| Corrupt secondary | Primary really restores first; secondary pg_restore fails with actual exit1. The operation is `database/restore_dump`, DB ordinal2; the new server is stopped. |
| Late primary drift | A synthetic update at final tree boundary produces `component_independent_oracle_mismatch`; the actual final oracle SQL itself returns0. The new server is stopped. |
| Helper first-query / collision failures | Exact fixed phase/op, actual client3/42703 or createdb1/unknown SQLSTATE, bounded synthetic stderr and safe default failure facts are retained. |

These are PostgreSQL17 **SQL/client** tests. Docker transport is translated to
actual local tools. File transport is excluded from this SQL-only plan, whose
empty tree boundary is simulated. They do not qualify the pinned Supabase15
image/startup, Docker mounts/cgroups, root UID/GID restoration, controller loss,
production data/capacity, TLS, application migrations or the ten-service stack.
Existing offline file/isolation/cleanup tests remain distinct evidence. The old
accepted single-DB/fresh-TLS lanes were not rerun.

The command forms agree with [psql's documented contract](https://www.postgresql.org/docs/15/app-psql.html),
[createdb](https://www.postgresql.org/docs/15/app-createdb.html) and
[CREATE DATABASE transaction restrictions](https://www.postgresql.org/docs/15/sql-createdatabase.html).
The SQL admission also rejects unquoted `ALTER ROLE ALL` in globals and mapped
metadata: it changes defaults for every role outside a per-role fingerprint.
Explicit mapped database owner/ACL references remain accepted.
[ALTER ROLE semantics](https://www.postgresql.org/docs/15/sql-alterrole.html).

## Bounded diagnostics and independent case collection

Every fixed source/target SQL/client step has a stable stage/op, DB ordinal,
step/case, actual subprocess return code and observed SQLSTATE. SQLSTATE is null
when the client does not report a verbose server code; prose is never guessed.
Stdin bytes are identified by length/SHA256. No argv, raw SQL or stdout is
serialized. Production helper failures keep only safe operation facts, without
stderr; the Python-only synthetic callback receives bounded stderr. The fixed
synthetic candidate filters credential patterns and caps stderr at4096bytes per
operation. Its nonrolling SQL journal is at most32KiB compact JSON/128 events;
it reserves space before another operation. Receipt schema is now
`costflow.synthetic_components_ci_receipt.v2`; the old v1 archive is preserved.

Unexpected case failures are marked failed before continuing. The positive and
two fault cases use fresh serial containers and independently retain outcomes.
Only exact owned identity/removal/absence and fresh resource checks permit the
next case. Cleanup, filesystem binding, capacity, deadline or journal uncertainty
stops the remaining cases with explicit `not_run_unsafe` outcomes. Startup/source
failure records all three as unrun. No broad delete or shared restored database
is introduced. Mount/file failures cannot inherit an earlier successful SQL
operation as their failure diagnosis.

The retained receipt writer still enforces64KiB. Only redundant rolling command
diagnostics are trimmed to fit; the SQL journal, case/failure/cleanup facts remain.
Regression tests cover OSError/timeout observers, strict journal bounds/no
operation eviction, first-case failure continuation, safety-stop siblings,
secret suppression and a worst-bound receipt write. The existing native base
adapter is byte-for-byte unchanged.

## Frozen scope and remaining decisions

One future standard Linux job remains15minutes,660seconds work plus90seconds
owned cleanup, one PG container at a time,1CPU/768MiB/no swap, PGDATA256MiB and
files8MiB tmpfs, no network/ports, the accepted image ID and at most one240second
public pull. No resource or production admission limit was widened.

`RESERVED_ARTIFACT_BYTES` represents the owner's explicit128KiB/one-day
reservation. It does not claim instantaneous pooled storage headroom or convert
GB-hours into free bytes. A future owner review can reuse authoritative existing
free-minute/$0 Stop evidence within the exact reviewed approval; no login,
billing read, spending-setting change, activation or approval occurs here.
The new source/tree and activation delta need their own explicit parent acceptance.

The next server read remains deferred to the owner's signed window through the
[existing short pointer](../../../deployment/server-reference/NEXT_READONLY_SAMPLE.md).
No production credentials/data, server call, grant, key, bucket or other storage
was used or created. Private encrypted destination, quota/retention and separate
key custody still need owner selection. Real isolated component restore, native
Supabase15 qualification, pre-service migration/security ledger acceptance and
full ten-service startup remain barriers in
[OWNER_RECOVERY_SETUP.md](../../../deployment/server-reference/OWNER_RECOVERY_SETUP.md).
Production dumps must never enter Git or CI artifacts.

[validation.json](validation.json) binds final code, test and review evidence.
Private local output expires after7days; paths and deletion-review requirement
are in its lifecycle record. Saved e7a82530/Python3.13.7 are preserved. Completed
work is published only to the normal preparation branch; integration is reserved
for the integration owner.
