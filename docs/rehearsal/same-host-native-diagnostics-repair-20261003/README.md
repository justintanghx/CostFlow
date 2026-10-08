# Frozen diagnostic repair proposal — no second native run

Prepared for parent review after the single authorized
[run 37141746691](https://github.com/justintanghx/CostFlow/actions/runs/37141746691).
Its immutable [receipt](../same-host-native-attempt-20261003/receipt.json) remains
unchanged: actual pinned Supabase PostgreSQL 150008 startup, 37-row source fixture,
isolation and final exact-owned container cleanup passed. Target restore and
controller-loss expiry/cleanup were not reached and remain unqualified.

The first failure lies after those source checks and before bounded decode
confirmation. A normal nonzero pg_dump/compression exit, a dump-header rejection,
source cleanup rejection or a returned blocked decode result would have produced
its own RestoreFailure code. The generic `ci_synthetic_operation_failed` instead
permits a filesystem/process-launch exception or timeout, a partial daily
precheck followed by KeyError, decoder identity read failure, or malformed/missing
decode JSON. The old receipt discarded exception type/errno and the private
precheck, so the exact historical command cannot be recovered. This proposal
does not call it a provider resource failure or claim the underlying runtime
failure has already been fixed.

The repaired [retained harness](../../../tests/native_same_host_supabase_recovery.py)
records every bootstrap, tool, storage, source, dump, compression, precheck, decode,
controller, oracle, expiry, cleanup and receipt stage. Failures retain a fixed
stage/tool, exception class, numeric errno and command exit code where observed;
they never retain exception messages/args, command argv, environment or raw
stdout. Cleanup failures remain separate from the original work failure.
Unsafe/unavailable output paths produce one small structured early-stop message
without overwriting an existing file.

Host `/usr/bin/docker` and `/usr/bin/zstd` path/executable/version checks now run
**before any image pull**. The pinned public OCI config records symlinks from the
Nix profile into `/usr/bin`; the source checks `/usr/bin/pg_dump --version` before
using that explicit executable. New checks do not install tools, alter PATH,
change permissions or guess a replacement executable.

pg_dump and compression retain the 8 MiB hard output limit, existing wall
deadlines and private 0600 outputs. A nonblocking stderr pipe has a 64 KiB stop
threshold; at most the first 4 KiB enters diagnostics. Capacity is checked while
those clients run. The retained decode still uses the bound executable FD,
256 MiB address-space / 128 MiB window, CPU/time and decoded-size limits. An
optional synthetic observer captures bounded decoder stderr; its default
production route keeps stderr suppressed. Retained Docker clients have the same
64 KiB per-stream hard file limits; their synthetic observer runs before private
streams close, including timeout/output-limit failures.

Only synthetic pg_dump, zstd, pg_restore, psql and pg_isready stderr is eligible.
Credential assignments, bearer strings and credential-like URLs suppress the
capture; the fixed synthetic password is redacted. Docker creation stderr,
Python traceback text, configuration Env and arbitrary tools are excluded.
Python child exits retain only a bounded exception class/errno parsed from the
private tail. No raw dump or row output enters the receipt.

Each child saves a root-private, atomic diagnostic snapshot after actual client
execution. SIGKILL can interrupt a pending write without destroying the prior
snapshot. Original restore/resource/image/identity/oracle assertions and the
test-only positive pause after the real aggregate query remain intact. Parent
collection records child exit, helper failure stage/result and safe client
events, including failures before a flight marker appears.

Daily precheck failures and decoded/helper results use fixed summaries bounded
to 4 KiB each. The diagnostic section is at most 24 KiB; older command events can
be dropped with a count while the original failure and latest evidence survive.
The entire v2 receipt remains **at most 64 KiB**, retained **one day**. Legacy v1
receipts stay readable without rewriting historical evidence.

The workflow remains **disabled** with blank frozen source/tree. The proposed
new creation-only activation ref is
`cloud/same-host-recovery-diagnostic-qualify-20261003`; the consumed activation
branch is unchanged. All reviewed limits match the first run: standard Ubuntu
24.04, 25-minute job, 18-minute work plus 120-second cleanup, one 240-second
official-image pull, initial 10 GiB disk / 4 GiB memory, runtime 4 GiB disk /
2 GiB memory reserve, 4 GiB observed root growth, one PG container, network none,
768 MiB memory / no swap / 1 CPU / 256 PIDs / 256 MiB PGDATA tmpfs. There is no
prune, retry, paid resource, server call or automatic follow-on deployment.

Offline verification injects early stops through the full mocked orchestration,
separately tests cleanup failures, and runs real local subprocess tests for
permission/launch errors, nonzero exits, timeout, file/stderr limits and corrupt
zstd input. Mocked orchestration does not qualify PostgreSQL. Test counts and
exact file hashes are recorded in [qualification.json](qualification.json).
No new full-image pull or CI execution occurred while preparing this repair.

Parent approval of the exact repaired source is still required for a future
single native run. The prior one-attempt approval is consumed. Ordinary private
test output expires 2026-10-10; worktrees retire within 24 hours of merge/archive.
