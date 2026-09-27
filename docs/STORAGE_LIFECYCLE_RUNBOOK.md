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
- A deployment must stop if root free space is below 15 GiB, projected
  post-deploy free space is below 12 GiB, accepted backup evidence is stale, or
  current/rollback image identity is incomplete.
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
all three sets must be disjoint and `images.installed` must equal their exact
union. This is a temporary deployment inventory, not permission to retain extra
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
12 GiB projected afterward and at most 67% root usage. Full deployment retains
the 15 GiB/65% thresholds and its approved deployment budget. A floor receipt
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
