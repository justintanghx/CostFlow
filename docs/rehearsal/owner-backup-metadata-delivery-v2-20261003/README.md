# CostFlow owner metadata V2 preparation — 2026-10-03

V2 corrects the original collector's rejection of Ubuntu's normal cron spool
without granting a writable-parent content-read exception. It returns useful
static backup/rclone metadata while explicitly leaving cron routing unverified.
The previous V1 execution was blocked and consumed its approval; no production
operation or retry was performed by this workstream.

## Delivered bytes

[The scope](../../ops_backup_metadata_owner_v2.scope.json) binds all byte counts
and hashes for the versioned source, inert delivery template, uploaded program,
two-part launcher and Chinese instructions. The uploaded program embeds the
source exactly; it does not fetch code, expose tokens, execute rclone/backup
scripts, read dumps, or use the report-only TAT/UID 998 route. The upload name is
`costflow-backup-metadata-owner-v2-20261003.py`; chunks are 750/820 bytes.
Original V1 files remain unchanged at their `6237554c` hashes.

## Scope and trust

- Read only three observed script files, one observed private rclone config,
  and bounded small checksum sidecars in three observed backup directories.
  Stat backup artifacts without reading their contents. Do not discover
  nested home projects or follow declared overrides.
- Do not read system-cron content or the optional owner completion record.
  Their empty/null fields and explicit unread flags do not assert absence.
- The separate user-cron branch requires root-owned, nonwritable ordinary
  ancestors, then exact spool UID 0/GID 112/mode 1730. Stat only root's
  UID 0 and ubuntu's UID 1000 single-link mode-0600 files with GID 112;
  never open their contents. Preserve the ordinary reader's `0022` rejection.
- Optional cron absence/drift remains visible and core metadata can continue.
  Deadline failures remain fatal. Neither `metadata_only` nor stat identity
  establishes complete cron routing, credential validity, backup completeness,
  full hash verification, a private destination or production recovery.
- Ownership failures return bounded numeric identities and fixed
  stage/category/reason codes; arbitrary exception/path/input bytes cannot
  enter diagnostics. Blocked child diagnostics survive delivery.

## Cleanup decision

Independent review reproduced the inherited stat-then-unlink race against the
uploaded file: its owner could replace the pathname between the two calls,
causing deletion of a replacement. V2 preserves the upload and reports
`preserved_fresh_upload`. It still checks its sealed launch identity and
freshness before the probe; root-private probe/directory staging remains
exclusive and cleanup checks the created identities.

The upload's preservation permits another technical launch within 600 seconds
after cleanup. **One launch is an approval requirement, not a technical lock.**
The instructions require one launch, no retries, fresh approval for later runs
and optional disposal of only the owner's fresh upload through the existing
file UI after receipt. No existing ownership/permission changes were introduced.

## Evidence and qualification

`owner-forwarded-stat.json` normalizes the parent's forwarded owner event at
12:33:17 UTC. Its 34 path observations are not a raw signed host response or an
independent no-follow inspection by this workstream. The report matches the
normal spool mode in the [official Ubuntu cron source](https://archive.ubuntu.com/ubuntu/pool/main/c/cron/cron_3.0pl1-137ubuntu3.debian.tar.xz),
whose exact checksummed reference was recorded in the prior permission-diagnosis
bundle. No maintainer script was executed and no package signature verification
is claimed by that source read.

`focused-tests.xml`: project Python 3.13.7, **67 passed, 3 skipped, 31 successful
subtests**, no errors/failures. The three skipped real ownership mutations run
under Ubuntu root below. The check also preserves all six V1 byte bindings.

`native-ubuntu310-tests.log`: **63 test methods passed, no skips**, using official
Ubuntu 22.04 Python 3.10.12 and actual synthetic root UID 0, ubuntu UID 1000,
cron GID 112. `ubuntu-test-environment.json` records the base-image digest,
local test-image identity, ten official package hashes and bounded runtime.
Packages were installed into a synthetic offline image, not the retained
project interpreter. Tests use network none, read-only image/repository, a
16 MiB private tmpfs, 256 MiB memory, one CPU and 64 PIDs. Synthetic child limits
exercise the unchanged delivery/probe budgets and sealed-memory launcher.
No Tencent server or additional production stack is involved. The test package
revision differs from the pinned host binary; live host preflight is unqualified.

Covered: exact normal spool metadata without leaf opens; wrong UID/GID/mode,
symlink/hardlink/ancestor checks and replacement drift; optional drift with
core continuation; no broad group-write rule; fixed known paths; skipped system
cron/completion/declared extra content; no dump/token/unselected-alias output;
actionable probe/delivery/launcher diagnostics; actual sealed descriptors,
child output/stderr bounds, source identity, staging collision and cleanup;
preserved-upload replacement race and truthful absence of a one-shot lock.

Ruff Python-3.10 checks and formatting pass. All sources parse as Python 3.10.
No full product rerun, production-equivalent ten-container/data restore,
authenticated account/private-folder readback or CI activation is claimed.

## Exact next actions and remaining barriers

1. Save the exact V2 program and instructions through the Library multi-file
   upload workflow, in that order. The parent has a working Library route;
   this workspace's V2 ordered helper batch also failed during hosted-app
   tools/list connection discovery, before upload preparation or file creation
   (exit 1, sanitized `network` failure). No direct-tool fallback or batch
   restart was attempted. Obtain
   returned file identities rather than inventing Library links.
2. Obtain fresh owner approval for this V2 scope and hashes. Prior V1 approval
   and permissions-stat approval do not authorize V2 execution.
3. Only after that approval, the owner selects the existing `lhins-aj1j9uqu`
   private OrcaTerm connection, uploads this new nonsecret file into `/tmp`
   without overwriting, and pastes the two exact blocks once within ten minutes.
   Return the bounded private receipt. Any blocked/unknown outcome stops; no
   retry, chmod/chown, alternate host path, grant or automatic cleanup follows.
4. Use static results to resolve the actual existing destination, account,
   private folder, encryption-material custody and retention decision. Current
   OneDrive access/atomic provider readback and real production recovery remain
   unqualified. The 15 GiB production deployment floor also remains unmet by
   the historical resource report; no deployment or extra load is authorized.

Artifacts are on the normal preparation branch for integration-owner review.
No main/integration ref was modified. The immutable baseline checkout/Python
are retained. Workspace test images/package inputs and logs expire after seven
days; retire the task worktree within 24 hours after archival. No broad Docker
prune or filesystem cleanup is authorized by this evidence.
