# Native diagnostic attempt — exact daily parent rejection

The parent approved one run of frozen source
`5b793378135f27910ad8cc86577ee434abf1e3f0`, tree
`547786db8278511c456a897757034433f1578ab8`. Creation-only activation commit
`23e1cca7740de4b9a8df9cea4b0b6018e65f2e6d`, tree
`fd746c4c5021ebf99e40c966fa1a86dfefda72c8`, changed only the workflow name,
activation gate and frozen source/tree values. Its dedicated branch is
`cloud/same-host-recovery-diagnostic-qualify-20261003`.

[Run 37144438780](https://github.com/justintanghx/CostFlow/actions/runs/37144438780),
attempt 1, finished with failure. The job ran from 18:30:21 to 18:31:52 UTC on
2026-10-03; receipt validation and one-day artifact upload both passed. No retry,
production call, permissions change or resource-limit change followed.

The immutable [receipt](receipt.json) is 11,887 bytes, SHA-256
`ff5621b4963116304e09ba3fb7613e6a61b0fa83b983a5b0a63f4578f9508c8c`.
[Run metadata](run.json) binds source, activation, job, artifact and timing.
Artifact 11281677447 expires 2026-10-04 18:31:49 UTC. Its 2,683-byte ZIP SHA-256
is `f35e4761955ac1136ee649ba0dd03eef263dc26974b283c9d11d0f46f8da5d99`.
Only this bounded synthetic text receipt was uploaded; private fixtures remain
subject to the ephemeral VM disposal policy, whose teardown is not witnessed.

The exact failing operation is the retained daily diagnostic's parent-directory
walk. Primary failure: stage `daily_precheck`, tool `filesystem`, exception
`RestoreFailure`, error `ci_daily_precheck_not_selected`. The nested result is
`partial_observation`, phase `parent_predicates`, component index **1**, rejected
predicate `parent_group_or_other_writable`. The bound
[`COMPONENTS` and traversal](../../../scripts/ops_backup_daily_diagnostics.py)
map index 0 to `/` and index 1 to **`/opt`**. The observed `/opt` is a root-owned
directory, UID/GID 0, mode **0777**, device 2049, inode 1690. This is a deliberate
identity/permission rejection, so errno is null and there is no failing process
exit code or stderr for this operation. The harness created only the absent
CostFlow children; it did not change the pre-existing `/opt` directory.

The first native run already established pinned-image/source startup and
37-row fixture checks. This run repeated those checks. Newly retained evidence
then establishes `/usr/bin/pg_dump` version 15.8, successful synthetic custom
dump with exit 0 and zero stderr, successful dump-header readback, exact source
removal, and zstd compression with exit 0 and zero stderr. The stop occurs after
compression and before precheck persistence or bounded decode. No target restore,
restored oracle, controller SIGKILL, intrinsic expiry or retained loss-cleanup
trial was reached. Final exact-owned container absence passed.

Initial root availability was 14,345,752,576 bytes and available memory
7,391,916,032 bytes. Latest observed values were 12,008,435,712 and
7,075,889,152 bytes. The single image pull completed in 75.925 seconds. No
resource floor, growth or pull-time guard fired; resource shortage is not the
observed cause. The first run's discarded exception still prevents proving that
its historical generic failure had this same cause.

All approved guards remained: standard Ubuntu 24.04, 25-minute job, 18-minute
work deadline plus 120-second owned cleanup, one fixed image pull with 240-second
deadline, initial 10 GiB disk/4 GiB memory and runtime 4 GiB disk/2 GiB memory,
4 GiB growth bound, serial single PostgreSQL container, 768 MiB/no swap/1 CPU,
256 PIDs, 256 MiB PGDATA, network none, read-only root, no published ports,
8 MiB dump/16 MiB decoded limit, 24 KiB diagnostics within a 64 KiB receipt,
one-day artifact retention. Existing approved $0/Stop/1,657.7-minute allowance
was reused within 30 hours. GitHub timing reports zero Ubuntu billable
milliseconds and 96,000 ms run duration; this is not a fresh currency/billing
review.

The remaining actionable barrier is a synthetic runner filesystem that can
satisfy the unmodified full parent-chain guard. Any future adapter must qualify
that chain before an image pull, preserve path/device/inode checks, and avoid
weakening the guard or changing a shared pre-existing directory's permissions.
No adapter, rerun, production restore, ten-container qualification, deployment
or rollback is authorized by this evidence. Ordinary local output expires
2026-10-10; worktrees retire within 24 hours after merge/archive, without broad
cleanup.
