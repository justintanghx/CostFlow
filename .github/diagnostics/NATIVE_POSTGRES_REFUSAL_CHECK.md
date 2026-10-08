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

Run [37307399111](https://github.com/justintanghx/CostFlow/actions/runs/37307399111)
passed on native Windows/Python 3.13.7. Its actual owned listener returned 0 and
was rejected. After closure the two-second observation returned 10035 after
2.000704 seconds; the ten-second observation returned exact 10061 after
2.012593 seconds. Eight return/exception models and PID/failed-stop models
passed. Artifact 11344396590 is 1533 bytes, ZIP SHA256
`f19a4f7b04639fb6c5bfea0cd1ea1f5e33e9d93dbd88ae02235469fb27c9bd2f`;
its JSON SHA256 is
`4b0a61437596f758efb1d5318cdf641b486093c6c70e4f6fda97ef187de7db46`.
This demonstrates the short-window failure on that actual run; the missing
original return remains unknown, and original run 37302128717 remains failed.

The new preparation ref **`prep/native-postgres-cleanup-integration-20261005`**
uses the same registered filename for a short real PG 17.11 start/stop check,
without dependencies, migrations or product tests. It starts only a new owned
loopback instance, checks its PID, exact version and successful connection, then
uses the shared cleanup CLI after pg_ctl's bounded 30-second shutdown. The CLI
preserves shutdown status, PID absence, actual socket return/timing and source
identity before returning failure. Only exact refusal within ten seconds passes;
PID presence, nonzero stop, occupied listener, timeout and other errors fail.
Both callers publish an ownership marker only after successful new initdb,
before pg_ctl start. Cleanup stops only data acquired by that same run, including
failed starts; rejected pre-existing directories are never stopped.
The retained Windows CI stop calls that same CLI and stages its exact JSON.

The short entry requires a separately reviewed budget, the exact published
head/tree, five inputs, one owner dispatch and actual same-run PG cleanup
receipt. It reserves at most eight Windows minutes/16 standard units and 64KiB
upload for one day inside the existing 2MiB storage floor. Its single summary is
at most 32KiB and preserves failures before the strict gate. No dispatch or PG
cleanup qualification is implied by this preparation. The complete product CI
and v5 control packet remain frozen pending their separate qualification and
binding decisions; original product assertions and the two passing cases are
unchanged.

Run **37310094860** on `a3bcc27fd2af165a055a907b8ca8ecd402881a83`
finished failed. `initdb` succeeded, then `pg_ctl start` reported `Access is
denied` and exited 1. Its preserved summary has PostgreSQL startup false and
unknown server version. Cleanup records the acquired data directory, absent PID
and actual refusal 10061 in 2.037 seconds, but stop-attempted false. That cleanup
readback does not establish a running server or a same-run shutdown. Native
PostgreSQL cleanup qualification and the full product gate remain false.
Original artifact 11344879404 is 1,914 bytes; ZIP SHA-256 is
`daf098adfc11fc24c5383d2a9da7d17dab3ceaff0214d1829727e289bddab9ff`.

The exact successful startup body from diagnostic commit `d1410b38` used
`costflow-native-minimum/postgres.log`, whose directory was created with default
`Path.mkdir(exist_ok=False)`. The failed entry moved the log into the private
socket-report directory created with `mkdir(mode=0o700)`. CPython 3.13.7 gives
that Windows mode a protected DACL; PostgreSQL 17.11 uses a restricted CMD
process to create/append its log. Those implementation sources and the launch
diff support log redirection denial, but the failed run captured no actual ACL
or restricted-token effective-access readback, so the mechanism remains
unproven. See [CPython source](https://github.com/python/cpython/blob/v3.13.7/Modules/posixmodule.c#L5284)
and [PostgreSQL source](https://github.com/postgres/postgres/blob/REL_17_11/src/bin/pg_ctl/pg_ctl.c#L483).

The separate preparation `prep/native-postgres-cleanup-log-layout-20261005`
restores that exact default-created log directory and log destination. It leaves
the private report directory, shared helper, owned data/stop markers, strict
refusal, time/resource limits and product CI bytes unchanged. No ACL/security
settings are rewritten and no log is pre-created. Independent review confirmed
the restoration. All new dispatches remain paused pending final source review
and a separate owner decision on one controlled trial of this existing native
PostgreSQL entry. Local cleanup tests and syntax checks do not establish a later
actual PostgreSQL startup/shutdown receipt or prove the original denial's cause.

That same entry now records fixed directories' actual Owner SID/SDDL and protected
DACL flag after initdb and before pg_ctl. A failed ACL read records only its typed
exception/HRESULT and a Win32 exception's actual native code when available;
no error message, environment or file content is copied. It records whether the
log already existed before startup, without opening/creating it. Each actual
initdb/pg_ctl-start/psql exit code is saved before the next native command and
before returning failure. If the report cannot be read/serialized/written, a
fixed log line preserves the captured command/exit code plus typed error/HRESULT;
an existing native nonzero exit remains the caller's exit. A successful native
command with failed observation persistence stops before the next command and
cannot qualify. The strict gate additionally requires all three codes
to be zero. ACL/effective-access causality remains explicitly unproven.

CPython's `OW` ACE is OWNER RIGHTS, not an explicit current-user SID, and the
mode-0700 descriptor does not specify `O:`. Actual directory ownership must be
observed; 0700 alone cannot prove access denial after administrator SID reduction.
pg_ctl adjusts its new restricted token's default DACL, not the already-existing
directory ACL. The earlier standalone restricted-CMD model is withdrawn from
execution: independent review found its exceptional finally path did not check
termination/reaping. No new CMD model, validator or workflow is used here; the
minimal restoration and read-only metadata reuse the existing same-run PG check.
