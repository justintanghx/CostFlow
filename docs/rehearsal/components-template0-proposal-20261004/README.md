# Clean synthetic sources: disabled component proposal

2026-10-04. This is offline preparation after the [blocked repaired native
attempt](../components-repaired-native-attempt-20261004/README.md). It grants no
new run, retry, production access or deployment. The two consumed activation
refs and their receipts are unchanged. The new creation-only proposal ref is
`refs/heads/cloud/same-host-components-template0-20261004`; the
[workflow](../../../.github/workflows/same-host-components-synthetic.yml) is
still disabled and its source/review/budget fields are blank.

## What the evidence establishes

The previous native source seeded and dumped the image's bootstrap `postgres`
directly. Its journal also shows successful creation of the secondary `_supabase`
through the retained template0 helper; this was not two inherited template1
databases. Recovery targets are separately created from `template0`. The primary
bootstrap/synthetic mismatch unnecessarily included preinstalled GraphQL objects
in a test of globals, two ordinary DBs, sequences and files.

[public-bootstrap-provenance.json](public-bootstrap-provenance.json) binds the
exact image/platform/config identities and its 12,944-byte migration layer.
Only that public layer was downloaded, without Docker pull/start. Six image
files match immutable official tag blobs at
[`b2c91b0a29332cec79473ee8a6dfa0e205cd0aaa`](https://github.com/supabase/postgres/tree/b2c91b0a29332cec79473ee8a6dfa0e205cd0aaa).
The image's [migration driver](https://github.com/supabase/postgres/blob/b2c91b0a29332cec79473ee8a6dfa0e205cd0aaa/migrations/db/migrate.sh)
runs schema migrations as `supabase_admin`. Its
[GraphQL hook](https://github.com/supabase/postgres/blob/b2c91b0a29332cec79473ee8a6dfa0e205cd0aaa/migrations/db/migrations/20231017062225_grant_pg_graphql_permissions_for_custom_roles.sql)
creates `graphql_public.graphql("operationName" text, query text, variables jsonb,
extensions jsonb)` when the extension's resolve function is created, and cycles
the extension. This is source-backed owner/creation inference; the old native
receipt contains no actual GraphQL catalog query or original dump TOC.

The [actual local SQL evidence](local-sql-evidence.json) reproduces the generic
PostgreSQL mechanism with PG17.11 and the existing `hstore` extension:

| Check | Actual result |
| --- | --- |
| Event-created four-argument wrapper | Automatically an `hstore` extension member, owner `supabase_admin`; no standalone function definition in the dump TOC. |
| ACL changed after extension creation | TOC includes the wrapper FUNCTION ACL. A clean target creates the extension before the restored event trigger can create its extra wrapper; full pg_restore fails with return code1 and the same missing-function signature. SQLSTATE is not printed. The extension already exists in the target, showing partial writes are possible. |
| Ordinary standalone function control | Full definition plus owner, exact signature, security-definer flag and ACL including grant option roundtrip with pg_restore return code0. No owner/ACL suppression. |
| Two clean source DBs | Retained `createdb --template=template0 --owner=supabase_admin`; only public schema/plpgsql/no event triggers or user relations/routines/types before seed; no GraphQL in either synthetic dump TOC. |
| Retained component SQL cases | Positive final DB/global/sequence oracles match; corrupt secondary fails after primary restoration; late primary drift reaches and fails the final oracle. Each owned server stops and socket absence is verified. |

The surrogate requires an ACL difference after extension creation. It does not
establish the exact Supabase15 `pg_init_privs` or original TOC behavior. It is
consistent with the observed native ACL failure, **not native Supabase15
qualification**. The reference pg_graphql release/control/resolve source is
also not an observation of the installed native extension version. Do not
infer a SQLSTATE for the historical or reproduced pg_restore error.

## Minimal proposed adaptation and retained safeguards

The [existing candidate](../../../tests/native_same_host_components_recovery.py)
now creates physical `components_source_primary` and
`components_source_secondary` using the retained helper. Logical coverage labels
remain `postgres`/`_supabase`; they do not imply backup of real Supabase bootstrap
databases. Before seeding, exact baseline checks block any unexpected extension,
schema, event trigger or user relation/routine/type. Both complete custom dumps retain the fixture's
pgcrypto extension, table owner/ACL/RLS/policy, sequences and DB/role settings.
All existing final oracles and independent failure cases remain enabled.

There is no schema filter, TOC exclusion, target wrapper stub, global
`--no-acl`, `--no-owner`, ignored pg_restore error, or production-helper change.
A future explicitly authorized native candidate would capture a bounded,
read-only synthetic bootstrap GraphQL catalog (extension version, routine
signature, owner and extension membership) before making its clean fixtures.
That observation is not present yet. A passed receipt also requires both clean
source baselines.

[plan.json](plan.json) preserves one standard Linux job, one attempt, at most
15minutes, 128KiB/one-day text artifact, one image pull, serial single-container
execution, 1CPU/768MiB/no swap, 256MiB PGDATA and 8MiB file tmpfs, no network or
published ports. These are synthetic limits, not production sizing policy.
[approval.template.json](approval.template.json) is inert. The proposed ref had
no remote ref or runs at preparation readback; future execution must recheck
freshness and receive a new frozen-source/budget approval.

Final focused checks: **64 passed** (56 offline and8 actual local PG17 tests),
0 failed/errored/skipped. All nine final-suite servers exited0 and
socket absence was verified. Ruff, three-file compile, workflow-disabled
readback and local links passed; bindings are in [validation.json](validation.json).
No full product gate, old native lane or new native attempt was run.

Production still needs privately captured extension versions/membership,
function definitions/signatures/owners/ACL/init privileges, event-trigger order,
complete dump TOCs and independent security/content/migration oracles against
the fixed Supabase15 target. Any necessary bootstrap reconciliation must be
reviewed through the existing restore path. Passing a clean synthetic fixture
would not waive that work, real-data coverage, owner-selected encrypted offhost
custody, capacity acceptance, application startup or the ten-service stack.

Preparation remains in `/workspace/CostFlow-recovery-d`. Private outputs and
the literal test roots are listed in validation; ordinary outputs expire after
seven days. Saved `e7a82530` and Python3.13.7 are preserved. Existing pinned image,
production helper/runtime and accepted old single-DB adapter are unchanged.
