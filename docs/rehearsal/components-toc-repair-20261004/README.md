# Pre-activation repair: complete positive receipt and native TOC evidence

2026-10-04. Parent approval named source
`41614c9fed69e4322d1430ef92ea308eeb7a0e18`, tree
`cc4cf3245ea6de5b499c0c2e76500b620fac40d3`, for one template0 native attempt.
Pre-activation inspection found a receipt bookkeeping defect and missing TOC
capture. No ref was created or native attempt started; the approval's one
execution has not been consumed. This repair changes the frozen source and
requires an updated exact source/tree acceptance before activation. The
proposed ref remains `refs/heads/cloud/same-host-components-template0-20261004`.

## Necessary corrections

The [previous proposal](../components-template0-proposal-20261004/README.md)
inserted `native_clean_template0_sources` into `CHECKS`, but positive handling
still selected `CHECKS[1:5]`. It would never set
`native_files_and_final_tree`, so a successful native case could produce a
passed receipt that failed validation and therefore was not uploaded. This was
introduced during the clean-source change; the previous64-check suite and
independent review did not cover this receipt bookkeeping path.

The [candidate](../../../tests/native_same_host_components_recovery.py) now
names the four positive component checks explicitly. The new regression
assembles the same named checks into a complete passed receipt, verifies
validation succeeds with the file flag, and verifies removing that flag blocks
promotion. Native success still requires two DBs, six file members and both
sequence drift/replay probes, plus retained helper final oracles.

Before synthetic globals/fixtures, the candidate retains the fixed image's
read-only GraphQL catalog query and now captures a **schema-only** custom dump
of its pristine bootstrap `postgres`, capped at8MiB. It is private diagnostic
metadata, never a production or business-data dump and never a restore input.
An actual same-container `pg_restore --list` reads the custom bytes over the
retained binary stdin adapter. The same operation reads both complete clean
fixture dumps. No extra container, image or database is created for this.

Each source TOC has a64KiB parsing cap. Its summary, including dump/TOC size and
SHA256, entry count, wrapper definition/ACL counts, pg_graphql extension count
and at most8 selected public GraphQL entries, is capped at4096bytes. It records
no dump SQL, data rows, unrelated object names, passwords or credentials. Full
TOCs/custom bytes remain private in the synthetic runner; only the bounded
summaries enter the existing text receipt. Actual pg_dump/pg_restore return
codes and observed stderr/SQLSTATE remain in the persistent bounded journal.
The source phase's four added client steps fit the retained journal limits.

A passed receipt requires the bootstrap catalog and all three TOC summaries,
including complete dump/TOC hash and size bindings. Both sections use closed,
bounded field/type validation. Exact GraphQL names are matched; similarly named
extensions/functions and embedded unrelated-name text are excluded. Blocked
setup can still archive valid partial metadata and its actual failure facts.
Both clean fixture summaries must contain no GraphQL wrapper or pg_graphql
extension; otherwise setup and passed-receipt validation block. Owner/ACL/RLS/security,
full database dumps and all final oracles remain enabled. There is no schema
filter, TOC exclusion, error suppression or target GraphQL stub.

## Validation and execution boundary

[local-sql-evidence.json](local-sql-evidence.json) records85 passing focused
checks, including8 actual local PG17 tests, with no failed/errored/skipped tests.
The actual retained binary stdin path returns the exact same TOC as file input
for both fixture dumps. A schema-only extension-member surrogate retains the
wrapper ACL and omits its standalone definition; the normal function control
still preserves definition, owner and full ACL. All nine local servers exited0
and socket absence was verified. Ruff, three-file compile and local link checks
passed; [validation.json](validation.json) binds the evidence and source.

This is PG17 transport/parser/receipt evidence. It does not observe native
Supabase15 catalog/TOCs or qualify the image/component/container/file route.
Those summaries will be actual native observations only after a separately
accepted run. Production extension inventory, security oracles, real-data
coverage/capacity/custody, migration/application startup and the ten-service
stack remain independent live layers.

[plan.json](plan.json) retains one standard Linux attempt at most15minutes,
128KiB/one-day text artifact and $0, one image pull and serial one-container
operation with unchanged1CPU/768MiB/no-swap/256MiB PGDATA/8MiB file budgets.
The [workflow](../../../.github/workflows/same-host-components-synthetic.yml)
remains disabled with blank frozen source/review/budget fields;
[approval.template.json](approval.template.json) is inert. The source41614
approval is retained as historical authority for that exact candidate and is
not silently rebound to this repair. New ref/run freshness and the existing
free15-minute/$0 reservation must be read back again before any activation.

Private ordinary outputs remain mode0700/0600 and expire after seven days;
their literal paths are in validation. Saved e7a82530/Python3.13.7, production
helper/runtime and the accepted old single-DB adapter remain unchanged. No
server access, Docker pull/start, new key/grant/storage/paid resource, native
execution or integration merge occurred.
