# Native socket refusal check

Original directed run [37302128717](https://github.com/justintanghx/CostFlow/actions/runs/37302128717)
executed both original ledger cases on immutable product
`5a1548a0ffa903d6ea7ef8a6637cc9e63a2cbf64`, tree
`495a21abfdc6e36146d1edfb74e498aa1af9aa48`:
2 passed, 0 failure/error/skip, exit 0, PostgreSQL 170011. Its cleanup failed at
the 2-second `connect_ex` refusal assertion after successful shutdown and PID-file
absence. The actual return code was not printed. Its `passed:false` is preserved.

CPython 3.13.7 maps Windows timeout from `connect_ex` to `WSAEWOULDBLOCK` and
maps `errno.ECONNREFUSED` to its Winsock equivalent. Timeout fits the observed
two-second delay but remains a hypothesis for the missing original return code.
See the [socket implementation](https://github.com/python/cpython/blob/v3.13.7/Modules/socketmodule.c)
and [errno implementation](https://github.com/python/cpython/blob/v3.13.7/Modules/errnomodule.c).

This preparation uses the already registered
[native-minimum-diagnostic.yml](https://github.com/justintanghx/CostFlow/actions/workflows/native-minimum-diagnostic.yml).
Select **`prep/native-postgres-refusal-check-20261005`**, verify the published
head/tree and five budget inputs, then use the separately authorized single
owner dispatch. Selecting main or the previous preparation runs another entry.

The job is Windows 2025/Python 3.13.7, maximum 8 minutes (16 standard units).
It installs no packages and runs no product tests or PostgreSQL. It checks one
owned IPv4 loopback listener on 127.0.0.1:55439, its actual closure, the old
2-second observation, and one 10-second refusal observation. An existing listener
blocks the fixture rather than being removed. Only exact ECONNREFUSED qualifies;
connection, would-block/timeout, other errors and exceptions remain failures.
Eight injected return/exception contracts plus PID-present and failed-stop
contracts are explicitly models, separate from actual socket observations.

The shared cleanup helper records actual and expected codes, UTC/monotonic
timing, PID-file absence and shutdown return status before callers assert.
Future PostgreSQL callers must bound pg_ctl shutdown (for example 30 seconds)
so shutdown plus the single socket observation fit the cleanup step. This entry
does not establish same-run PostgreSQL cleanup or reclassify the failed run.

The five budget inputs are fresh private review SHA256, UTC review at most one
hour old, unreserved included standard units at least 16, included artifact
allowance at least 2097152 bytes, and zero incremental spend confirmation true.
The single JSON report is at most 32KiB; reserve 64KiB upload for one day, no
caches. Native socket qualification, full product qualification and actual PG
cleanup are distinct fields. A full product gate needs a separate fresh decision.
