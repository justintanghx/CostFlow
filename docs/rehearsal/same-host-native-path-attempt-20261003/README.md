# Native synthetic recovery passed — production remains separate

The parent approved exactly one run of frozen source
`900b738bbbf5b6d82a6e36a118c9b94ca3b59739`, tree
`323d04356f4164050a25a61c1525974a0f913097`.
Activation commit `129f982e1296894aaf50bf475d5cb250d4dbf020`, tree
`a16d41015ffeed21f056c997ec8ffd7bcb6fde45`, changed only the workflow name,
activation gate and source/tree values on
`cloud/same-host-recovery-path-qualify-20261003`. No implementation or limit was
changed for execution.

[Run 37146137477](https://github.com/justintanghx/CostFlow/actions/runs/37146137477),
attempt1, **completed/success**. Job111270363295 ran from 2026-10-03 18:57:28 to
18:59:28 UTC; qualification, receipt validation and one-day artifact upload all
passed. No retry or production call followed.

| Stage | Actual result |
| --- | --- |
| Bounded source decode | Passed; 3,332 decoded bytes, SHA-256 matches the real source pg_dump; 16MiB admitted upper bound, real zstd process and retained FD/file/resource checks |
| Fresh target restore | `database_diagnostic_passed`; controller exit0; PostgreSQL150008, 37 rows, 1 table, 6 schemas, 24 roles and2 extensions; normal retained cleanup passed |
| Source versus target oracle | Exact comparison passed for version, row count, row-content MD5, owner, ACL, RLS flag/policy, sequence value and ordered extensions |
| Controller loss | Actual SIGKILL, child exit-9; intrinsic container expiry observed, not OOM |
| Retained loss cleanup | `owned_cleanup_passed`; exact expired container removed and its owned decoded file removed |
| Final container absence | All three exact source/positive/loss run names absent; `owned_container_cleanup:true` |

These target/oracle/controller-loss results are new qualification beyond the
earlier source-only checks. The prior pinned-image/source startup and synthetic
pg_dump/zstd/cleanup success evidence remains unchanged in the first two
attempt archives. It is not relabeled as a newly completed target restore.

The native runner actually selected `/srv`, UID/GID0,0755, device2049, matching
`/`. Its uniquely created root/state/daily directories were0700, and the
retained child used the same verified binding. Production `/opt` permissions,
fixed path/command allowlists, helper bytes and TAT packets were unchanged.
`production_paths_qualified`, `production_backup_restore_qualified` and
`full_stack_qualified` are all **false**; no production data was used.

The immutable [receipt](receipt.json) is **28,664 bytes**, SHA-256
`9938c3dc763bab5b3730e4dda57f262f8e2fe57b5291993d3b3e067177a9a602`.
Its decoded fixture SHA-256 is
`55d9fae36f34afabbfa88e7ddf7a0957e5cf1eddd312a76270373f6450387e46`.
[Run metadata](run.json) binds source, activation, job and all six stage results.
Artifact11281959731 is a3,188-byte ZIP, SHA-256
`8046ba95cb6a8029eac1d66dcd0f9d603fe7082d29da3f66e6a8ffb192453f0c`,
expiring 2026-10-04 18:59:25 UTC. Only `receipt.json` was uploaded. Raw dump,
private source/config/marker files and image layers were not uploaded or put in
Git; remaining private files retain the ephemeral-VM disposal policy, whose
teardown is not witnessed here.

The intentionally killed controller has no valid terminal helper result; its
bounded atomic snapshot remains at its last command. The independent expiry,
retained cleanup and exact absence checks establish its terminal outcome.
The receipt reports119 diagnostic events dropped under the existing rolling
24KiB diagnostic bound; explicit check flags and helper summaries remain.
Neither detail is a failure or a substitute for the independent assertions.

All original guards held: standard Ubuntu24.04,25-minute job,1080s work plus120s
cleanup reserve, one fixed649MiB image pull with240s deadline, initial10GiB disk/
4GiB memory, runtime4GiB/2GiB reserves and4GiB observed growth bound, one serial
PG768MiB/no swap/1CPU/256PIDs/256MiB PGDATA, network none/no ports/read-only PG
root/no extra capabilities, 8MiB dump/16MiB decoded,24KiB diagnostics within64KiB
receipt, one-day artifact. Initial root/memory availability was14,345,584,640/
7,365,926,912 bytes; latest12,008,001,536/7,275,356,160 bytes. One image pull
completed. No install, prune, limit relaxation or new paid resource was added.

The existing approved $0/Stop/1,657.7-minute allowance was reused within30 hours.
GitHub timing reports zero Ubuntu billable milliseconds and125,000ms run
duration; this is not a fresh currency/billing API review.

Remaining acceptance is the actual production path/archive and coverage,
host resource budget and narrowly authorized wrapper, full ten-container
deployment/migration/rollback, and owner-selected secure encrypted destination
and offhost retention. No production restore or rollout follows automatically.
The creation-only/attempt1 activation is consumed; preparation defaults remain
disabled. Ordinary local output expires2026-10-10; clean owned task worktrees
retire within24hours after archive/merge. Saved e7a82530 and Python3.13.7 remain
unchanged.
