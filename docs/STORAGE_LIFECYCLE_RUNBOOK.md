# CostFlow storage lifecycle and replaceable-machine runbook

This runbook defines how CostFlow source, release assets, database backups,
worktrees, and operational evidence survive the loss or shutdown of any desktop.
It is an operating guide, not standing authority to delete or mutate production.

## 1. Authority map

| Content | Durable authority | Local-machine role |
|---|---|---|
| Source and task branches | GitHub | disposable clone/worktree |
| Signed installers | GitHub Release plus COS | download/build cache |
| Database backups | private COS plus OneDrive | restore cache, seven days maximum |
| Recovery private key | two encrypted offline media in separate locations | never stored on C: or D: |
| Release/rollback evidence | GitHub/COS hash-bound manifests | raw logs with bounded retention |

C: and D: are not backup tiers and never satisfy an RPO, a backup completion
check, or a deployment gate. A powered-off development machine must not affect
backup generation, cloud upload, monitoring, or restore drills.

## 2. Stop conditions

Stop cleanup and deployment when any of these is true:

- source, current release, rollback, backup object, or target path identity is
  incomplete or has changed since its evidence was captured;
- a candidate contains dirty, untracked, ignored, or unreferenced detached
  content that has not been listed with its permanent-loss risk and approved;
- COS hourly is older than two hours or OneDrive daily is older than 26 hours;
- either cloud hash readback or the required restore drill is missing or RED;
- root free space is below 15 GiB before deploy or projected below 12 GiB after;
- the intended current and rollback image sets are absent, overlap, or differ
  from the approved full image IDs;
- the only recovery private-key copy, source branch, installer, or manifest is
  on the machine or server being cleaned.

Never use `git clean`, `git reset --hard`, checkout-based discarding, broad
recursive deletion, `docker system prune -a`, cloud `sync`, or wildcard cloud
deletion. Do not manually delete Docker/WSL/VM disk images, WinSxS, Installer,
System Volume Information, `.git`, `.codex`, or `.agents`.

## 3. Server backup installation

The root-managed unit is `ops/systemd/costflow-backup.service`, triggered hourly
by `ops/systemd/costflow-backup.timer`. It calls `admin_service/backup.sh
scheduled`; the script streams PostgreSQL bytes directly into GPG and writes no
plaintext dump.

Before installation:

1. Record the exact production database container/name, current image IDs,
   rollback image IDs, root free space, existing backup jobs, and old backup
   ranges. Do not disable the old job yet.
2. Create a dedicated private Tencent COS bucket outside the public
   `costflow/velopack` prefix. Enable private ACL, versioning, and server-side
   encryption. Use a dedicated OneDrive backup directory. Read these settings
   back through the provider APIs; configuration intent is not evidence.
3. Generate the recovery key away from production. Put two encrypted private-key
   exports with strong, independently recorded passphrases on separate offline
   media. Test both exports. Import only the public encryption key on the server.
   Use a separate offline evidence-signing key for cloud-authority readback; its
   full fingerprint and detached signature are mandatory runtime inputs. Neither
   private key may be present in the server keyring. The recovery-encryption
   recipient and evidence signer must be different full fingerprints; backup,
   watchdog, evidence generation, and the production gate all reject reuse of
   one key for both roles.
4. Install the public key under the root-only GPG home. Create a root-owned rclone
   configuration at `/etc/costflow/rclone.conf` with mode `0600`; both remotes
   must be readable by root and must be different destinations.
5. Create `/etc/costflow/cloud-backup-authority.json` from actual provider/API
   readback, using `ops/systemd/cloud-backup-authority.json.example` as its
   schema. Record distinct COS and OneDrive authority IDs and backend types.
   COS must include private-ACL, enabled-versioning, and enabled-SSE readbacks;
   each check carries the SHA-256 of its sanitized provider response. Set a
   `valid_until` no more than 31 days after capture, install the file as root
   mode `0600`, and bind its full SHA-256 in `backup.env`. The checked-in example
   is intentionally RED and is never acceptable as evidence.
6. Install `/etc/costflow/backup.env` from
   `ops/systemd/costflow-backup.env.example`, owned by `root:root` with mode
   `0600`. Replace placeholders without committing or logging credentials.
7. Configure an external alert destination independent of the development PC.
   Install a populated `/etc/costflow/backup-alert.curl.conf` from the example
   as root mode `0600`; the endpoint and optional authentication header live
   only in this file and never in command arguments or output. The file accepts
   exactly one HTTPS `url` plus optional `header` entries; other curl directives
   fail preflight. Set only its path plus sanitized provider/destination IDs in
   `backup.env`. Before enabling the timer, run
   `/opt/costflow/backup_alert.sh canary costflow-backup.service`, confirm the
   external receipt, and preserve the generated immutable file under
   `/opt/costflow/alert-receipts/`. The script atomically updates the
   secret-free `/opt/costflow/alerting-status.json`; ordinary failure
   notifications do not rewrite canary evidence. A 2xx response is insufficient:
   the provider must return a `costflow.external_alert_ack.v1` clear-signed by a
   separately approved acknowledgement key, binding provider, target hash,
   event ID, acceptance time, and delivery ID. Install only that public key in
   the root-owned `0700` alert keyring and bind its full fingerprint in
   `backup.env`.
   The recovery-encryption recipient, cloud-authority evidence signer, and
   external alert acknowledgement signer are three distinct key identities;
   evidence generation and deployment reject reuse between any two roles.
8. Install `backup.sh`, `backup_alert.sh`, `backup_watchdog.sh`,
   `restore_evidence_verify.py`, and `production_storage_gate.py` under
   root-managed non-writable paths. Install the Ed25519 public-key trust policy
   at `/etc/costflow/restore-trust-policy.json`; bind its independently approved
   SHA-256 and exact external publisher IDs in `backup.env`. Install the backup
   and watchdog service/timers plus alert template with root ownership. Run alert
   preflight as a separate health check: stale alert
   evidence blocks cleanup and deployment but must never stop backup creation
   or upload. `OnFailure` invokes the external notifier. Run
   `systemd-analyze verify` and a
   controlled service-failure test after the direct canary, then confirm both at
   the external destination before enabling the timer under explicit production
   authority. Do not put credentials or private keys in unit arguments.

Schedule and outputs:

- every hour: `pg_dump -Fc` of the business database, encrypted to COS;
- on the first successful scheduled run in each UTC day: the database plus
  `pg_dumpall --globals-only`, encrypted to COS and OneDrive;
- on the first successful daily run in each UTC month: the daily database and
  globals are copied under immutable monthly names in both clouds;
- before release: database, globals, allowlisted configuration, and an exact
  rollback manifest are encrypted and uploaded to both clouds.

Object names contain the backup type and UTC backup ID. Upload uses `rclone
copyto`, refuses overwrite, and reads back the complete ciphertext SHA-256.
Local publication uses a process-unique temporary file plus atomic rename;
failure cleanup is limited to that exact task-owned temporary file. A nonblocking
root-owned file lock prevents scheduled, daily, and release runs from sharing the
backup directory concurrently. Every status record embeds the sanitized,
SHA-bound and separately signed cloud-authority evidence. Missing, mismatched,
unsigned, label-only, or unverified evidence stops backup generation before
PostgreSQL is read. Expiry alone does not stop new encrypted backups and uploads;
it is recorded as stale and blocks cleanup and deployment until provider
readback is refreshed.
`backup.sh` deliberately emits `costflow.backup_status.v2`; this component-status
schema is an input to, and is distinct from, the production storage-gate v4
schema. It does not generate a separate authority-status file: the hourly and
daily status files each carry the same approved authority object and its
full-file SHA-256.

## 4. Initial dual-cloud qualification

Keep the previous backup job running until all steps pass consecutively:

1. Two scheduled hourly backups upload to COS successfully.
2. One daily backup uploads its database and globals to both COS and OneDrive.
3. List the exact objects independently in both clouds and compare the full
   ciphertext SHA-256 with the local/status value.
4. Download one COS daily object to an isolated restore environment, decrypt
   with one offline-key copy, and restore into a disposable PostgreSQL instance.
5. Repeat from OneDrive using the second offline-key copy and a fresh instance.
6. For each restore, verify schema/migration level, critical table counts,
   authentication, representative API reads/writes, and a background task.
7. Save sanitized restore results, object names, hashes, times, and environment
   identity. Never save credentials or key material in the receipt.

Only after this chain is GREEN may the old OneDrive cron be disabled.
Historical server backups, images, deploy directories, and even locally expired
backup tiers still require their own approved exact Gate-S manifest. The backup
runtime has no automatic local or cloud retention-deletion path.

## 5. Retention and monitoring

Target retention:

| Tier | Hourly | Daily | Monthly |
|---|---:|---:|---:|
| Server | 48 hours | 14 days | none required |
| Private COS | 7 days | 180 days | 12 months |
| OneDrive | none required | 180 days | 12 months |
| D: restore cache | none | seven days maximum | none |

The table is a target for producing approval candidates, not authority for a
timer to delete anything. Local and cloud expiry are separate operations: list
each exact immutable path or object name, bind its hash and date, obtain approval
for the immutable manifest, then delete only those entries with a dedicated
one-shot operation. Never use age globs, wildcard scans, mirror/sync semantics,
or deletion from the scheduled backup runtime. Versioned or locked objects
follow the provider's retention controls and must not be bypassed.

`admin_service/backup_retention.py plan` is the read-only candidate generator.
Give it the literal backup root, root-only rclone config, exact COS and OneDrive
remote roots, and a new `--manifest-out` path. It inventories only the policy
tiers above, protects objects referenced by latest-status files, captures file/
object identities, and creates the manifest exclusively. It never deletes.
For monthly retention, a period counts toward the latest 12 only when one backup
ID on that destination contains exactly the encrypted database, encrypted
globals, and both corresponding `.sha256` sidecars. Incomplete or unknown
monthly groups are preserved fail-closed and do not evict an older complete
recovery month.
After an operator has reviewed every candidate and approved the immutable
manifest SHA-256 under an explicit Gate-S approval ID, run the separate `apply`
mode with that exact SHA, approval ID, and a new result path. Apply first
revalidates the complete manifest, roots, rclone-config identity, latest-status
snapshots, and every candidate without deleting; only then may it use exact
`Path.unlink()` or `rclone deletefile` calls. It never uses directory removal,
wildcards, `purge`, or `sync`, and it is intentionally not installed as a timer.

Monitor and alert on:

- timer/service failure, upload failure, or hash-readback mismatch;
- COS hourly age over two hours and OneDrive daily age over 26 hours;
- root free space, root usage, `/opt/costflow/backups` size, Docker image count,
  and current/rollback identity;
- restore-drill due dates and the last GREEN object/hash for each cloud.

The systemd `OnFailure` notifier covers service-level backup failures without a
desktop. Its curl endpoint and authentication remain in the root-only config;
logs contain only a sanitized destination ID, failed unit, timestamp, and hashed
machine identity. A configured unit is not enough: preflight requires the last
accepted controlled-canary status and re-verifies its immutable signed provider
acknowledgement, current curl-config hash, event binding, signer, ownership, and
age. The production gate combines that result with live `OnFailure` and
root-handler readback.

Install `costflow-storage-watchdog.service` and its 15-minute persistent timer as
an independent root oneshot. It must not depend on or start the backup timer. It
checks timer health, cloud freshness, disk thresholds, exact installed/current/
  rollback image sets, all running containers, and the five managed production
  services with Docker `json-file` `10m × 3` rotation. It executes
  `scripts/restore_evidence_verify.py` against caller-approved trust-policy bytes,
  so monthly COS and quarterly OneDrive receipts are re-verified cryptographically
  instead of trusting a local boolean. Expired cloud authority is RED for the
  watchdog and its external `OnFailure`, while `backup.sh` continues producing
  encrypted backups for later reconciliation.

After qualification, keep `/opt/costflow/backups` at about 3 GiB or less, Docker
at current plus one verified rollback, Docker JSON logs at `10MB × 3`, and
journald at its configured 512 MiB ceiling. Under explicit production authority,
install `ops/systemd/journald-costflow.conf` as
  `/etc/systemd/journald.conf.d/60-costflow-storage.conf`, install the reviewed
  `ops/docker/daemon.json` values as Docker daemon defaults, recreate containers
  under an explicit deployment transaction, restart journald, and
read back `journalctl --disk-usage`; do not edit or vacuum historical journals
as part of that configuration step. If cleanup cannot leave at least
15 GiB free and at most 65% root usage, expand the disk before another deploy.

Perform an isolated COS restore monthly and an isolated OneDrive restore
quarterly. The restore environment may be disposable cloud infrastructure; the
development PC is neither required nor preferred.

## 6. Production deployment storage gate

Production receives an offline-built, hash-bound image and starts it with
no-build semantics. It must never run a production image build. Set
`PHASE9_COSTFLOW_BUSINESS_IMAGE` to either the full `sha256:<64 hex>` image ID or
an immutable `repository@sha256:<64 hex>` reference. Mutable tags are rejected.
Before the first remote mutation, the deploy script resolves that reference and
requires its full Docker image ID to equal `--expected-business-image-id`. The
same approved image must run `business_api`, `projection_job_executor`, and
`diagnostics_retention`; apply and rollback both use Compose `--no-build`.
Production apply never uploads, extracts, archives, or restores the
`business_api` source directory. The frozen local source archive plus Git
commit/tree remain local release-origin evidence only. Before mutation,
rollback captures the exact prior Compose/container identity and preserves only
the env, Compose, and Kong configuration with byte-size and SHA-256 readback.
Restore verifies each copy before and after replacement. Its generated overlay
pins every prior managed service to the approved image IDs already present on
the server; rollback rechecks those images locally and uses `--no-deps`,
`--no-build`, and `--pull never`. Apply resolves all three managed Compose image
references to the approved current image ID before migrations or upgrade jobs.

The admin deployment uses the same gate and a persistent
`costflow.admin_config_transaction.v2` journal. That journal binds both
configuration-file generations and the exact prior admin container/Compose/image
identity. Crash recovery restores and verifies the prior runtime before declaring
rollback, or finishes cleanup when a hash-verified candidate already reached its
terminal state. Transaction-owned backups and the journal are removed only after
the selected terminal has been written and verified.

Generate, rather than hand-edit, a fresh JSON evidence object matching
`costflow.production_storage_gate.v4` with
`scripts/phase9_ops_backup_restore_monitoring.py`. Supply a new immutable output
path and all of these inputs explicitly:

- `--cos-restore-evidence` and `--onedrive-restore-evidence`;
- an operator-selected `--restore-trust-policy`;
- every full current and rollback image ID, by repeating
  `--expected-current-image-id` and `--expected-rollback-image-id`;
- `--expected-cloud-authority-evidence-sha256`, equal to the approved root-only
  provider-readback file bound into `backup.env`;
- `--expected-gpg-recipient-fingerprint`, equal to the exact public encryption
  key used by every backup status;
- `--expected-cloud-authority-signer-fingerprint`, equal to the separate public
  evidence-signing key that verified the detached authority signature; and
- `--expected-alert-receipt-signer-fingerprint`, equal to the operator-approved
  external alert acknowledgement signer, distinct from both the recovery
  recipient and cloud-authority signer;
- exactly five `--expected-service-image SERVICE=sha256:<image-id>` inputs for
  `business_api`, `projection_job_executor`, `diagnostics_retention`,
  `admin_service`, and `ai-gateway`; and
- a positive `--projected-deploy-bytes` value for this exact deployment.

The resulting v4 gate binds:

- a capture no older than ten minutes; consistent root total/used/free bytes;
  root usage at most 65%; root free space at least 15 GiB; backup-directory size
  at most 3 GiB; and exact `projected free = root free - projected deploy bytes`
  with at least 12 GiB remaining;
- independent COS-hourly and OneDrive-daily object names, capture times,
  ciphertext SHA-256 values, and `hash_readback_verified: true`;
- the same SHA-bound, unexpired `costflow.cloud_backup_authority.v1` object
  embedded in the exact hourly and daily `costflow.backup_status.v2` files:
  distinct authority IDs/backend types, private COS ACL, enabled COS versioning
  and SSE, and verified OneDrive destination identity. Every referenced backup
  object must be under its matching approved remote;
- root systemd service/timer readback, a public-key-only GPG keyring, and zero
  plaintext files produced under the new runtime naming contract (frozen legacy
  plaintext remains protected until its later Gate-S);
- a fresh `costflow.external_alert_readback.v1` assembled from live systemd
  `OnFailure`/root-handler readback and the root-owned
  `/opt/costflow/alerting-status.json`. Its external provider and target hash
  must be present and its last controlled canary must carry an accepted,
  hash-bound provider response no older than 31 days;
- component status proving hourly database to COS and daily database plus
  globals to both clouds;
- independent `costflow.isolated_restore_evidence.v2` envelopes for a COS
  monthly and OneDrive quarterly restore. Each envelope must be Ed25519-signed
  by a publisher allowed for that source in the supplied
  `costflow.restore_trust_policy.v1`; a caller-provided `verified: true` is not
  accepted. The signature also binds the external evidence reference and its
  SHA-256, while the local envelope file receives its own transport hash. The
  attestation binds ciphertext readback, external ephemeral
  execution, successful download/decrypt/restore/schema/table-count/auth/API/
  background-job/destroy command receipts, no production-server contact or
  server private key, and destruction of the restore environment; and
- distinct approved current and rollback image-ID sets, with the installed image
  set equal to their exact union and no other installed image ID; and
- a live successful root watchdog service, enabled 15-minute timer, exact
  five-service image mapping, all-running-container log rotation, Docker daemon
  defaults, 512 MiB journald ceiling, unexpired authority and cryptographically
  verified dual-cloud restore receipts.

Validate the immutable result again with `scripts/production_storage_gate.py`,
passing the same trust policy, approved cloud-authority evidence SHA-256, and
alert-receipt signer plus every approved current and rollback image ID. Record
the generator-emitted storage-gate file SHA-256 as a separate caller approval;
deploy scripts reject even structurally valid gate bytes when that SHA differs.
A nonzero result blocks
deployment; do not edit evidence to satisfy the validator.

`scripts/phase9_business_api_deploy.py --apply --target prod` revalidates the
gate and therefore requires `--production-storage-evidence`,
`--expected-production-storage-evidence-sha256`, `--restore-trust-policy`,
`--expected-cloud-authority-evidence-sha256`,
`--expected-alert-receipt-signer-fingerprint`, repeated current/rollback image-ID
arguments, and `--expected-business-image-id`, in
addition to its release, source, backup, operator, and rollback inputs. The
trust-policy path, cloud-authority SHA-256, current/rollback sets, and business
image ID may instead come from the corresponding controlled environment values
`PHASE9_RESTORE_TRUST_POLICY`,
`PHASE9_EXPECTED_CLOUD_AUTHORITY_EVIDENCE_SHA256`,
`PHASE9_EXPECTED_GPG_RECIPIENT_FINGERPRINT`,
`PHASE9_EXPECTED_CLOUD_AUTHORITY_SIGNER_FINGERPRINT`,
`PHASE9_EXPECTED_ALERT_RECEIPT_SIGNER_FINGERPRINT`,
`PHASE9_EXPECTED_PRODUCTION_STORAGE_EVIDENCE_SHA256`,
`PHASE9_EXPECTED_CURRENT_IMAGE_IDS`, `PHASE9_EXPECTED_ROLLBACK_IMAGE_IDS`, and
`PHASE9_EXPECTED_BUSINESS_IMAGE_ID`; the production storage-evidence file itself
remains an explicit CLI input. Missing or mismatched input fails before deploy.

The production `--promote-min-client-floor --apply` path is subject to the same
v4 gate, exact gate-file SHA-256, current/rollback sets, and three-service
business image binding before its first SSH operation. Its one-service restart
uses `--no-build --pull never` and reads the running `business_api` image back;
failure restores the prior environment and verifies the same approved image.

## 7. Local Gate-L and Gate-F workflow

`scripts/storage_lifecycle_audit.py` is read-only. It resolves candidates beneath
one literal approved parent, avoids following links, records bytes and Git state,
and marks every candidate `approval_required: true`. It has no cleanup mode.

For each Gate-L or Gate-F batch:

1. Freeze new builds/worktrees and capture repo HEAD/tree/remotes plus disk free
   space. Exclude the active task worktree.
2. Pass each candidate as a literal `--candidate`; never derive candidates from
   globs, environment variables, cross-shell enumeration, or filesystem roots.
3. Add file-level hashes for releases/evidence and list dirty, untracked, ignored,
   detached, branch/ref, and task/conversation ownership.
4. Classify each item as preserve, rebuildable, approval-required, indeterminate,
   or active-task-excluded. State permanent-loss and recovery consequences.
5. Obtain approval for the exact immutable manifest. Any drift invalidates it.
6. Remove an approved clean worktree through `git worktree remove` without
   deleting its branch/tag/ref. Handle stale metadata only after a prune dry-run.
7. Run `git fsck` and supported Git GC only after physical worktree retirement
   and metadata verification. Never delete `.git/objects` manually.

A clean repository root whose HEAD is reachable from the live GitHub authority,
or a pure build/release cache for a GitHub tag and Release that can be read back,
is rebuildable and low risk; the local copy has no independent retention value.
Do not spend a separate retention budget on each historical released version.
Only local-only changes/data/keys/evidence keep a candidate in the protected or
indeterminate classes.

The owner may explicitly classify historical dirty, untracked, ignored, or
detached work as abandoned. In that case the approval manifest needs only the
exact root, HEAD/ref, changed-file names and counts, permanent-loss statement,
and approval identity; no semantic code archaeology or local quarantine is
required. This policy never applies to the active task before its branch is
committed and pushed.

If a small abandoned change still has obvious reuse value, preserve it only as
a reviewed text patch on a clearly named private archive branch, with its source
worktree, base HEAD, file list, SHA-256 and non-merge status recorded in an
index. Do not add an archive folder to `main`, and never archive secrets,
credentials, private keys, business data, browser profiles, logs, build output,
installers or database files in Git. Already published commits and Release
assets do not need this duplicate archive. An archive branch is optional and is
not a reason to delay deletion of owner-abandoned experiments.

Gate-F personal documents, photos, downloads, and application business data need
a separate approval. Use each product's management tool for Docker, WSL, VHDX,
virtual machines, and installed software; use supported Windows tools for system
components. If safe generated-content cleanup cannot meet the free-space target,
expand or migrate storage rather than deleting personal data.

## 8. Task closeout and machine replacement

At task closeout:

1. Commit the coherent change and push the task branch to GitHub.
2. Record branch/commit/tree, tests, artifact hashes, documentation status, and
   residual risks. Confirm GitHub can read the pushed commit.
3. After merge or approved abandonment, archive the conversation, then retire
   its worktree within 24 hours. Do not delete the branch merely because the
   physical worktree is gone.
4. Remove ordinary build/test output after seven days and raw release evidence
   no later than 30 days after a verified successor, using an approved manifest.
5. Keep one primary workspace and at most four active task worktrees.

To prove replaceability, use a new task-owned temporary directory on a machine
that does not reuse the existing worktree. Clone from GitHub, check out the exact
approved commit, install documented dependencies, run import/compile and the
focused startup smoke, then delete the disposable clone only after recording the
GREEN commit and commands. Do not copy source from C: or D: into this proof.

If a development computer will be shut down before closeout, push completed work
first. If incomplete work cannot be committed coherently, create a clearly named
checkpoint commit on the task branch and push it with the remaining-risk note;
never rely on a dirty local worktree as the only recovery copy.
