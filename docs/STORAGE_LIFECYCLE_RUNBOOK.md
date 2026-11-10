# Storage lifecycle and replaceable-machine runbook

This runbook keeps CostFlow maintainable without treating a developer computer
as permanent infrastructure. It defines authority, retention, read-only audit,
cleanup approval, deployment preflight, and recovery after changing machines.

## 1. Authority map

| Asset | Authority | Local C/D role |
|---|---|---|
| Source and task branches | GitHub | disposable checkout/worktree |
| Released installers | GitHub Release and the existing release object store | download cache |
| Production database | live production PostgreSQL; recovery authority is the provider backup proven to target that exact instance, otherwise the existing verified export | optional restore cache |
| Secondary database export | the already-operated OneDrive/server path, when its latest run is verified | no SLA |
| Production runtime | immutable deployed image plus one identified rollback | no local authority |
| Recovery credentials | separately controlled secret/offline stores | never committed or made unique to C/D |

Do not add a parallel repository-owned backup service merely to duplicate cloud
provider retention, incremental backup, or point-in-time recovery. First verify
the provider console's target identity: a managed-database policy does not by
itself cover PostgreSQL running inside a server Docker container, and a server
snapshot is a different recovery layer. Repository code may inspect existing
evidence; provider policy and credentials stay outside Git.

## 2. Everyday development

- Use one primary checkout and no more than four active task worktrees.
- Start work from an explicit GitHub commit or branch and record the task/worktree
  mapping when more than one worktree exists.
- Commit and push completed work before a planned shutdown or an overnight pause.
- Never depend on an uncommitted C/D copy for future bug fixes or feature work.
- Retire a merged or abandoned worktree within 24 hours after its task is
  archived. Keep the Git branch unless branch deletion is separately approved.
- Ordinary build/test output may be removed after 7 days. Raw release evidence
  may be removed after the successor release is accepted, within 30 days.

## 3. Read-only inventory

`scripts/storage_lifecycle_audit.py` creates an approval manifest and never
deletes anything. Each candidate must be passed as a literal path below a
literal allowed parent.

Example for CostFlow worktrees:

```powershell
python scripts/storage_lifecycle_audit.py `
  --scope gate-l `
  --allowed-parent 'C:\Users\name\.codex\worktrees' `
  --authority-repository 'C:\path\to\CostFlow' `
  --candidate 'C:\Users\name\.codex\worktrees\exact-id' `
  --json-out 'C:\safe-output\gate-l.json'
```

`gate-l` uses a live `git ls-remote` readback of GitHub `origin/main`. It records
HEAD, branch/detached state, tracked changes, untracked and ignored files,
authority reachability, size, and incomplete evidence. `gate-f` measures
explicit non-repository candidates without following symlinks or junctions.

A manifest is not deletion authority. `UNKNOWN`, dirty, untracked, ignored,
detached, cross-repository, stale-authority, or unreadable candidates require
individual review.

## 4. Exact cleanup procedure

1. Freeze new builds, worktrees, image imports, deployments, and manual backup
   deletion for the affected scope.
2. Capture current disk usage and an exact candidate manifest.
3. Separate CostFlow worktrees/builds/releases from unrelated machine data.
4. Verify released installer bytes against GitHub Release/object-store SHA-256
   before removing duplicate local copies.
5. For a worktree, review task mapping, HEAD, branch, GitHub reachability, dirty,
   untracked, ignored, and link/reparse-point evidence.
6. Approve a literal list. Rebind path, type, size/mtime and manifest identity
   immediately before deletion; stop on drift.
7. Use the owning tool where available (`git worktree remove`, Docker/WSL/VM
   manager, Storage Sense/DISM). Do not delete their backing images directly.
8. Recheck Git, application health, disk space, and retained current/rollback
   identities after cleanup.

Never use broad `git clean`, `reset --hard`, `docker system prune -a`, wildcard
recursive deletion, or manual deletion of WinSxS, Installer, System Volume
Information, WSL VHDX, Docker disks, or VM disks.

## 5. Server steady state

- Production runs prebuilt hash-bound images; it must not build images.
- Retain the running image set and one verified rollback only.
- Keep Docker logs bounded (for example, 10 MB × 3 per container) and keep the
  existing journald cap.
- Treat Tencent Cloud automatic backup/retention and point-in-time recovery as
  primary only after the console proves it targets the exact production
  PostgreSQL instance. Otherwise retain the already-operated export path until
  equivalent coverage and restore are verified.
- Treat existing server/OneDrive exports as secondary evidence, not a reason to
  accumulate duplicate archives indefinitely on the 40 GB system disk.
- A deployment must stop if current available bytes minus the remaining
  phase's additional peak is below 12 GiB, the complete same-filesystem budget
  or accepted backup evidence is missing/stale, or current/rollback image
  identity is incomplete. Utilization above 65% is a warning, not a replacement
  for the byte-reserve calculation or a requirement to purchase capacity.
- Prefer provider-side recovery or an isolated temporary environment for restore
  exercises; the developer computer need not be online.

## 6. Backup evidence accepted by deployment

The deploy entry may inspect, but must not manufacture, backup completion. A
freshness check should use an existing completed provider/export record or a
complete readable dump and reject partial/temp files. Recommended operating
bounds are: latest accepted hourly evidence no older than 2 hours and latest
accepted daily/secondary evidence no older than 26 hours.

Failure to read the evidence is failure of the preflight. It does not authorize
creating another backup framework, weakening the gate, or deleting historical
files.

Before either retained production deploy entry is run with `--apply`, capture a
read-only `costflow.production_deploy_gate.v1` JSON document and approve its
exact SHA-256. The document binds a capture time, root total/free/usage,
projected deployment bytes, `/opt/costflow/backups` bytes, completed hourly and
daily-secondary references, exact current/rollback/installed image-ID sets, and
the current and rollback image ID for every service being changed. Every backup
record carries the approved SHA-256 fingerprint of the exact production database
target. An export record also includes non-zero bytes, SHA-256, and successful
readback; a provider record instead includes provider name, backup ID, and the
provider's verified-completion state. Validate it with
`scripts/production_deploy_gate.py`; evidence older than 10 minutes is rejected.

For a 2.2.8 image replacement, `images.current` identifies the images running
before deployment and `images.rollback` identifies the previously retained
rollback. The optional `images.candidate` set identifies the preloaded new image;
all three sets must be disjoint. For the separately reviewed 2.4.26 retention
change below, an approved disjoint `images.retained` set also participates in
the exact full `images.installed` union. This is a temporary deployment inventory, not permission to retain extra
releases indefinitely. The deployment checks every managed service's live image
against current before the first write, verifies the candidate separately, and
prepares rollback to the immediately preceding current image. After acceptance,
retain new current plus that rollback; the version-floor gate uses a fresh
two-set inventory with no candidate.

For the user-approved 2.4.0 minimum-client-version promotion only, the gate
evidence must explicitly declare `operation: version_floor` and the caller must
select the same operation. This step only changes the existing configuration
and recreates the same verified API image after the signed update canary. It
requires at least 13 GiB available, at least 1 GiB operation reserve, at least
12 GiB projected afterward and at most 67% root usage. Full deployment uses
the separately reviewed remaining-peak budget below. A floor receipt
cannot authorize a full deployment or introduce a candidate image. Backup,
freshness, exact image identities, rollback and runtime checks are unchanged;
the database recovery clone remains intact. The read-only gate CLI accepts
`--operation version_floor`; this is not an option on the full deploy entry.

The deployment entries require the same evidence path/hash and the same exact
image IDs. They accept only a preloaded full `sha256:<image-id>` or
`repository@sha256:<digest>` reference, use Compose `--no-build --pull never`,
and read back the running image plus `json-file` rotation of `10m` x `3`. A
failed readback is a failed deployment, not permission to build on production.

## 7. Replacing the development computer

1. Recover repository access through the separately managed credential process.
2. Clone the GitHub repository into a fresh directory.
3. Check out the intended task branch or `main`; never reconstruct work from an
   old disk image unless GitHub lacks an explicitly identified commit.
4. Install documented dependencies and run an import/smoke check.
5. Download release or restore assets only when needed and verify their hashes.
6. Keep restored database material in an isolated temporary location and remove
   it through a separately reviewed exact cleanup.

Success means all ordinary development and production recovery can proceed while
the former C/D disks are offline.


### 2.4.26 remaining-peak deployment capacity contract

The user-authorized capacity change keeps `operation: deployment`, all backup,
image/rollback, target and freshness checks, and the 12 GiB available-byte reserve.
The fixed 15 GiB/65% blockers are replaced only by a complete
`capacity.schema: costflow.remaining_peak_budget.v1` calculation. Legacy
deployment evidence missing this budget fails closed; version-floor rules do
not change. Historical release reports describe their original rules, not a
current authorization to use a weaker operation.

`filesystem` records one stage and timestamp, root mount and filesystem identity,
all staging/Docker/temporary/backup path filesystem identities, total/used/free/
available bytes, and the independently observed df percentage. Require
`total = used + free` and `0 <= available <= free <= total`; reserved blocks in
free are not available. The legacy `root_free_bytes` output means available
bytes. df is checked against ceil(used / (used + available) * 100), then used
only for the 65% warning. `capacity` binds the exact sample hash, same stage,
full layer-inventory hash, measurement evidence and reviewed assumptions.

The fixed serial order is recovery then candidate. The four phases are
`before_stage`, `before_recovery_load`, `before_candidate_load`, `before_switch`.
Each artifact binds its archive hash, config/image ID, allocated archive bytes,
marginal unique layer bytes and import temporary bytes. Phase presence flags
must match actual installed image readback. Remaining peak is absent archives
plus not-yet-loaded marginal layers plus the maximum remaining serial import
temporary allocation, plus explicitly reviewed metadata/runtime/recovery
allowances. Completed staging and loads must not be charged again. At
`before_switch`, archives/layers/import metadata are already in the fresh
sample, import temporaries must have exited, and only remaining runtime/recovery
growth is deducted. Zero runtime growth, negative/bool/out-of-range numbers,
missing components, phase drift or inconsistent sums refuse deployment.

Zero new backup output requires already completed accepted hourly and secondary
records bound to the exact target, with one explicitly selected accepted
recovery backup proving the required latest-state identity, verified coverage and the same production write-lock owner across refresh,
staging, serial load, switch, recovery and readback. This validator does not
create backups. If another backup is necessary, stop, complete it using the
existing authorized flow, and take a fresh sample and budget. The lock does not
stop application writes: the independently reviewed coverage collector must
prove the required latest-state boundary, not equate file mtime with coverage.

Every phase refreshes df, budget consumption, backup/target/image/configuration
readback after lock acquisition. Observed consumption exceeding the reviewed
phase bound stops before the next mutation. Budget assumptions are not measured
production peaks. Exact-byte Linux controller rehearsal and externally reviewed
real evidence remain required; synthetic tests cannot generate acceptance.

The separate `/home/ubuntu/cf-backup.sh` daily job at 03:00 Asia/Shanghai
does not hold the production flock. Zero new backup output additionally needs
fresh schedule evidence and an inactive-process check at each sample, plus an
explicit transaction deadline before the next run and a reviewed worst-case
remaining duration covering failure/recovery. Missing, active, expired or
overlapping windows refuse. The controller/real adapters must enforce that
deadline; merely writing a future timestamp is not a runtime guarantee.

Only the explicitly selected accepted `recovery_backup` must prove the required
latest-state boundary. The other required backup retains its original target,
completion, readback and age checks (hourly <=2h, daily/secondary <=26h); it need
not cover an identical latest watermark. `new_backup_bytes != 0` is refused
only by this reviewed zero-new-backup release flow: it is not a claim that a
separately budgeted backup cannot fit. Complete a required backup first, then
refresh the same operation's phase evidence using the existing backup system.

### Reviewed retained inventory, without recovery eligibility

For deployment, the complete installed set equals the disjoint union of current,
rollback, optional candidate and independently approved retained identities.
Retained is for historical or stopped-service images that must remain installed;
it does not make them current, verified recovery, or safe after candidate writes.
A required service/rollback mapping can never point at retained. Unknown extras,
missing images and category overlap still block. No deletion is implied.

The caller must explicitly supply the expected retained IDs and a separate
`costflow.retained_image_approval.v1` file with its independently approved SHA.
Its scope is `retain-only-not-rollback`, each exact image has a historical or
stopped-service category and reason with `rollback_eligible: false`, and the
review binds the full source inventory hash and review reference. The loader
verifies the approval file's bytes independently of the gate hash. Direct
validator use binds the approval's canonical JSON hash. Merely adding a retained
array to a gate is insufficient; omitted caller approval refuses. The CLI
exposes explicit `--expected-retained-image-id`, `--retained-approval` and
`--expected-retained-approval-sha256` inputs. No production approval document is
generated by tests or by the controller preparation. Version-floor inventory
rules are unchanged and do not accept this deployment category.
