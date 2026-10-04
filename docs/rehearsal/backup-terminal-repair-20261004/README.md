# Legacy backup failure terminal repaired

2026-10-04. Preparation branch `prep/cloud-backup-terminal-20261004`, based on
`823d42643c0e36fbb3dd92352f9be300eab978ff`. This fixes the existing
`admin_service/backup.sh` no-argument route and supplies reusable local checks;
it does not install or invoke a server backup or activate GitHub Actions.

## Root cause and resulting behavior

The original route rotated local archives before copying its daily directory.
Missing rclone or a failed copy still exited0 and printed `backup ok`.
[The actual synthetic reproduction](reproduction.json) records both original
failures: exit0, two rotation calls and expired archives deleted. Its first
candidate exited5, emitted no completion message and retained local archives.
The reproduction's candidate hash names that earlier candidate, **not** the
final reviewed script. Final source hashes and test results are bound separately
in [validation.json](validation.json).

The final route requires a nonempty export and container-side TOC listing before
publication. Failed/missing daily copy exits5 before any local rotation.
Cooperating callers use the existing directory's advisory lock. Existing final
and partial paths are preserved; preexisting symlink/FIFO/directory partials are
rejected before opening, and GNU `mv -nT` plus retained-partial checks rejects
publication collisions. Any defined failure prevents completion output.
The existing single-`postgres` scope, daily copy destination and14/60day local
windows remain; the separate encrypted-copy function is byte-identical to base.

The [operating runbook](../../../deployment/server-reference/BACKUP_TERMINAL.md)
documents exits, retained files, private-path prerequisites, reusable commands,
resource limits and the exact facts needed before a future server operation.
The existing offline recovery audit now detects the copy-failure/listing guards,
while continuing to report production recovery and installed-source observation
as false. Complete coverage and the existing restore/migration engine are
unchanged; no second backup or startup framework was added.

## Actual checks and bounded native evidence

Final focused local run: **157 passed**, zero failures/errors/skips, **6.780s**.
It covers the legacy terminal, retained encrypted-transfer contracts and source
rebuild audit. Native PostgreSQL execution is confined to one new tiny two-row
Unix-socket fixture using the already-present public PG17.11 clients.

| Observed input | Native `pg_restore --list` | Backup script | Consequence |
| --- | ---: | ---: | --- |
| Valid custom archive,2044bytes | 0 | 0 | TOC accepted; synthetic copy precedes actual local fixture rotation. |
| Damaged custom header,29bytes | 1 | 4 | Partial retained; no final publication/copy/rotation. |

[native-pg17.json](native-pg17.json) preserves the actual final native readback:
16MiB shared buffers, eight connections, empty `listen_addresses`, intrinsic
180second timeout, server exit0 and verified socket/server absence. Docker argv
was translated by a closed synthetic adapter; there was no Docker daemon,
Supabase15 image, production DSN, business data or provider transfer.
TOC listing is not data-stream validation or restore acceptance.

The first native attempt failed because its Unix-socket path exceeded the
platform limit: **141 passed, one failed**. Its process exited1 and the socket
was absent. A shorter unused root fixed only the fixture path; the native case
then passed. An intermediate147-check run also passed before independent review
requested the six nonregular-partial and four publication-race regressions.
The final157-check run includes those corrections. The private JUnit/evidence
hashes and accurate historical statuses are recorded in validation; failed
evidence was retained rather than rewritten as acceptance.

Bash syntax, Ruff, Python compile, Git whitespace and changed-document link
checks passed. Independent static review resolved the two path/publication
findings and accepted the final frozen hashes. It executed no tests or server
actions. No product/Qt rerun applies to these existing operating scripts;
no `costflow/` code or generated product documentation changed.

## Custody and remaining acceptance

Only synthetic text summaries, hashes and the native client observation enter
Git. Full JUnit, fixture dumps, local adapter/config files and PGDATA remain in
literal private output roots listed in validation, expiring after seven days.
No dump, key, credential or production configuration is in this archive.
The active preparation worktree remains for integration-owner review; no main
or integration ref was changed and no worktree was abandoned or merged.
Cleanup still requires a separately reviewed literal list.

[Run37198736182](https://github.com/justintanghx/CostFlow/actions/runs/37198736182)
remains the accepted synthetic component-restore and original receipt-delivery
evidence. Its original receipt/delivery hashes, restore helper, runtime
definition, native driver, saved `e7a82530` checkout and Python3.13.7 were
preserved. No accepted GHA was repeated, no CI was activated and no cloud
resource, account, grant, key or paid storage was created.

Owner gaps remain: reconcile installed script/uploader/schedule/config bytes;
select an already-operated $0 encrypted destination and decryption custody;
provide the four private complete-coverage/source-oracle/image/resource bundles;
then separately accept real restore, checksum-bound013–086 migration gates,
exact Auth/Supavisor startup and the ten-service deployment/rollback path.
The legacy route still has no intrinsic whole-operation deadline or capacity
admission and still copies plaintext daily archives. Repository exit0 is not
secure offhost readback, complete recovery or production installation proof.
