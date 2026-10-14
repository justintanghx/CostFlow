# Legacy backup completion and reusable local checks

2026-10-04 preparation. `admin_service/backup.sh` now fails visibly when its
legacy daily-copy command fails or rclone is absent. It retains the newly
published local export and skips local rotation on those failures. This is a
repair to the existing hourly single-`postgres` route, not a new backup service,
complete consistent capture, encrypted transfer or production installation.

The same script's separate `--encrypted-copy` implementation is unchanged.
Use its retained owner-selected bundle/hash/recipient/config/destination contract
for a complete privately reviewed encrypted bundle. The no-argument legacy path
still performs its historical plaintext daily copy and cannot qualify secure
offhost recovery. Do not install or execute it as a discovery command.

## Default route and observable exits

The existing `COSTFLOW_BACKUP_DIR`, `COSTFLOW_DB_CONTAINER`,
`COSTFLOW_RCLONE_REMOTE` and `COSTFLOW_RCLONE_CONFIG` inputs remain. Defaults,
cron timezone, single database and14/60day local windows are unchanged. New
directories/files use umask077; existing archive permissions are not rewritten.
The operator must independently accept private directory ownership/ancestors,
installed source/image/configuration, routing and measured resource limits.

The Linux process takes a nonblocking advisory lock on the existing backup
directory, with no separate daemon or lock-file state. Only cooperating callers
of this script are serialized; another uploader/capture script is not fenced.
[flock's descriptor/directory locking contract](https://man7.org/linux/man-pages/man1/flock.1.html)
does not provide a host-wide writer fence or a controller-loss lifetime bound.

It exclusively creates an unused hourly `.tmp`, runs the existing `pg_dump`,
requires nonempty output and uses that container's `pg_restore --list` through
stdin before hourly publication. [PG15 defines `--list` as a table-of-contents
listing and omitted filename as stdin](https://www.postgresql.org/docs/15/app-pgrestore.html).
This can reject bad headers/TOCs; it does **not** prove every data stream,
complete coverage or restored BUSINESS/security semantics. Failed partials are
kept for exact owner review, never removed or reused automatically. Preexisting
hourly/daily partial paths, including symlinks/FIFOs/directories, are rejected
before opening. Noclobber and these checks rely on accepted private ancestors
and cooperating writers; they do not claim a race-proof general path adapter.
Publication uses GNU `mv -nT` and requires the partial to disappear: a raced-in
final file/directory is preserved, and a skipped/failed move cannot report
publication success or proceed to copy/rotation.

During the00hour, the first daily archive is published through a separate
exclusive `.tmp`; an existing nonempty regular daily file is preserved.
Symlinks/nonregular/empty daily candidates block. Daytime execution does not
manufacture a daily archive for that day. After the daily copy command returns0,
the existing local14/60day rotation runs. Either rotation failure prevents the
completion message; a partial rotation is not claimed to be reversible.

| Default-route exit | Meaning and retained state |
| --- | --- |
| 0 | Hourly TOC listing, legacy daily-copy command and local rotation completed. Final output explicitly states `complete_recovery_qualified=false offhost_readback_verified=false`. It is not a complete recovery receipt or proof that the current hourly export is offhost. |
| 2 | Unsafe/colliding output, unusable directory/lock or another cooperating backup. No conflicting artifact is overwritten. A daily-input failure can occur after hourly publication. |
| 3 | Dump or hourly/daily publication failed. Preserve existing/partial files and any already-published hourly export. No copy or rotation follows. |
| 4 | Empty output or archive listing rejected. Hourly `.tmp` remains; no new final dump, copy or rotation follows. |
| 5 | rclone absent or daily copy failed. Current local export and expired local archives remain; no completion output or rotation follows. |
| 6 | Local rotation failed after copy-command completion. No success output; exact partial deletion state requires review. |

All nonzero exits must remain visible to the existing scheduler/monitor.
These defined exits do not replace unexpected shell/tool failure handling.
Neither rclone exit0 nor a local file/schedule establishes destination bytes,
private sharing, encryption/decryption custody, quota or provider retention.

## Reuse from an authorized GitHub/Linux checkout

Use the existing Python3.13.7 environment and a new private output directory.
The tests close their PATH around synthetic Docker/rclone adapters; they never
invoke a Docker daemon, provider, production DSN or installed server script:

```bash
bash -n admin_service/backup.sh
python -B -m pytest -q tests/test_backup_legacy_terminal.py \
  -k 'not native_archive' --junitxml="$UNUSED_PRIVATE_JUNIT"
python -B -m pytest -q tests/test_backup_encrypted_transfer.py \
  tests/test_server_rebuild_reference.py --junitxml="$OTHER_UNUSED_PRIVATE_JUNIT"
```

The optional native archive case reuses the existing component SQL fixture and
an already-qualified local PostgreSQL install. It creates one tiny two-row
Unix-socket-only database with16MiB shared buffers/eight connections, an intrinsic
180second expiry and verified process/socket cleanup. It exercises actual
`pg_dump`/`pg_restore` clients while translating the wrapper's Docker argv;
it does not qualify Docker/Supabase15 or perform a restore. Use a short, unused
private test-root path because Unix sockets have a bounded pathname:

```bash
test ! -e "$SHORT_UNUSED_PRIVATE_TEST_ROOT"
COSTFLOW_TEST_PG_BIN="$EXISTING_PG_BIN" \
COSTFLOW_TEST_PG_SHARE="$EXISTING_PG_SHARE" \
COSTFLOW_TEST_SQL_EVIDENCE="$UNUSED_PRIVATE_NATIVE_EVIDENCE" \
  python -B -m pytest -q \
  tests/test_backup_legacy_terminal.py::test_native_archive_listing_accepts_real_dump_and_rejects_damaged_header \
  --basetemp="$SHORT_UNUSED_PRIVATE_TEST_ROOT" --junitxml="$UNUSED_PRIVATE_NATIVE_JUNIT"
```

These are reusable test commands, not a newly activated workflow. The actual
[repair evidence](../../docs/rehearsal/backup-terminal-repair-20261004/README.md)
retains the original false-success reproduction, failed long-socket attempt and
accepted native client check. No previously passed GHA was repeated.

## Minimum owner facts before a server operation

Through the existing administrator channel, reconcile the installed backup and
uploader bytes, effective scheduler/user/timezone, overlap/fencing and actual
destination/config. The forwarded installed hash `67892ba7…6621` does not prove
equivalence with this repository candidate. Confirm current directory ownership,
existing GNU tools and matching container-side dump/list clients, and accept
measured whole-operation time/I/O/memory/disk limits. This legacy path still has
no intrinsic dump/copy deadline or independently enforced capacity admission.
No generic root runner, new grant or repair of provider credentials is proposed.

For real recovery, privately capture the four existing owner discovery bundles
and select an already-operated $0 encrypted destination with existing recipient
and separately recoverable decryption custody. Verify complete coverage, a
consistent capture epoch, independent source oracle and actual readback before
admitting the existing bounded restore helper. See
[OWNER_RECOVERY_SETUP.md](OWNER_RECOVERY_SETUP.md) for that exact sequence.

## Prepared single-database snapshot generation

The existing `scripts/phase9_capture_business_restore_expected.py` now also
accepts `--generate-dump` with explicit `--timeout-seconds` (1–3600),
`--max-dump-bytes` (64KiB–64GiB) and `--reserve-disk-bytes` (1MiB–64GiB).
This is a prepared Linux foreground operation, with no server installation,
scheduler, workflow, transfer or production authorization. Existing legacy
`backup.sh` behavior is unchanged. Do not run it for discovery.

Reuse the existing source/spec/independent database-identity inputs and the
explicit `COSTFLOW_AUTHORITY_DSN`. `COSTFLOW_AUTHORITY_DUMP` must name a new
output; omit `COSTFLOW_AUTHORITY_DUMP_SHA256`, which is derived from the new
bytes. The dump, expected-manifest and capture-evidence outputs must be distinct
unused paths in the same accepted private directory. Generation deliberately
rejects SSH transport and an externally supplied `--snapshot-id`: it owns the
exporting session's lifetime and requires one accepted database endpoint.

One `REPEATABLE READ READ ONLY` transaction checks the independent identity and
exports `pg_export_snapshot()`. One serial, full-database `pg_dump` uses that
snapshot, custom format, no internal compression, and preserves owners/ACLs.
The existing oracle collector reads on the exporting transaction itself.
Rollback/close occur after both operations. PostgreSQL15 specifies the
[snapshot lifetime](https://www.postgresql.org/docs/15/functions-admin.html#FUNCTIONS-SNAPSHOT-SYNCHRONIZATION)
and [`pg_dump --snapshot`](https://www.postgresql.org/docs/15/app-pgdump.html).
The hashed generation extension references the unchanged existing capture
binding, dump hash and manifest hash, alongside the hashed snapshot ID. Existing
capture readers retain their exact binding shape. No raw DSN, snapshot ID,
subprocess output or exception text is logged.

The default psycopg connection uses `autocommit=True` so its explicit read-only
RR `BEGIN` is not preceded by psycopg's implicit default transaction. The owned
dump-client interval defers cancellation signals, polls pending cancellation
and the deadline, and completes bounded group cleanup before redelivery. Child
pre-exec restores unblocked signals. Exact Linux test-function ownership keeps
these signal/resource cases off Windows while retaining neutral capture tests.

A Linux main-thread deadline covers connect, SQL, dump, hash and publication,
with a separate five-second cleanup allowance. The retained capture runner
terminates its verified process group on ordinary failure/timeout, limits each
child file to the explicit dump ceiling, retains at most64KiB per diagnostic
stream, and monitors output growth/disk reserve. Reserve monitoring is not a
hard filesystem quota. A killed controller, endpoint failover, client version,
real PostgreSQL snapshot semantics and measured production cost remain unqualified.
Nonzero dump exits, diagnostics (including warnings), bad headers, capacity
loss, oracle failure or deadline prevent a successful terminal. Header checking
is not archive/readability or restoration qualification.

Files use0700/0600 staging and no-overwrite hardlink publication. Publication
failure removes only the new links still matching their recorded inode; an
independent conflicting file is retained. These three links are not one atomic
filesystem transaction. Ordinary failure removes the owned temporary dump;
cleanup failure stays visibly failed and requires exact owner review. The
exporting transaction never commits.

The terminal explicitly retains `complete_recovery_qualified=false`. Other
databases, cluster globals/roles/tablespaces, external attachments, non-MVCC
sequence state and production-equivalent runtime are not coordinated or proven
by this step. Pure adapter tests establish controller behavior only; this
preparation does not complete the four cloud acceptance gates.

Run37198736182 already qualifies synthetic two-DB/six-file components and actual
receipt delivery. Its evidence does not admit real data, a ten-service stack or
container migration. Keep the accepted baseline and checksum-bound013–086 gate
before any Auth/Supavisor startup; their exact-version migrations/tenant eval,
renewed oracle/security ledger, worker/ingress and retention-policy gates remain
separately accepted operations. Existing Compose profiles do not enforce those
barriers. There is no production/server/credential access, installation, CI
activation, account/key/storage/grant creation or added cloud spend in this repair.
