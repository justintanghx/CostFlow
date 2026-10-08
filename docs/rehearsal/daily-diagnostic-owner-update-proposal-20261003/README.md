# One deferred recovery operator package

Prepared for the next owner window. **No action or permission is requested tonight.**
Reuse Shanghai **cmd-580w5nc8**, change **Content only**, and preserve every setting
in [plan.json](plan.json). This creates no command, account, CAM policy, grant,
key, storage destination or scheduled job and performs no production operation.
The UID/GID998 report and **cmd-im4yg8hw** retain their separate report-only scope.

The complete [new command](new.command.txt) is **20,497 bytes**, SHA-256
**76849a4fe0258864f7c1212287f05782b9bf22b3b15cdb2179910cc68073fc5a**,
without final LF. One captured Shanghai date selects today's daily file, or
previous day's only when today's is explicitly absent. A present unsafe current
file, incomplete marker or observation race blocks selection. The body reads
fixed resource metadata and at most one accepted file, starts no container/DB,
returns no dump bytes and always reports **restore_admitted=false**.

Read these deliverables together:

- [Ten-service source audit](source-recovery-audit.json), derived from the canonical
  inert [runtime reference](../../../deployment/server-reference/runtime.reference.json).
- [Backup detection and repair proposal](backup-repair-proposal.json), distinguishing
  repository default behavior from the still-unobserved installed script.
- [Resource worksheet](resource-model.json), leaving unmeasured production inputs null.
- Canonical [complete recovery runbook](../../RESTORE_PORTABILITY_PREPARATION.md)
  and [bounded diagnostic runbook](../../SAME_HOST_RESTORE_DIAGNOSTIC_PREPARATION.md).

## One Content update and one separately accepted future observation

The existing child policy authorizes no ModifyCommand. The owner uses an
already-authorized owner console/API; this package requests no policy expansion.

1. Describe the existing command. Require the accepted old wire identity:
   **11,668 bytes**, SHA-256
   **9e7f628b321a0ba327cc132834de88cbdbde973fe6b7bff4a169261c5d8f5066**,
   no final LF, plus every unchanged setting in [plan.json](plan.json).
   Stop on unexpected differences; do not overwrite an unknown newer body.
2. Submit [modify-existing-command.input.json](modify-existing-command.input.json)
   to ModifyCommand in ap-shanghai. Its only fields are CommandId and Base64
   Content. Describe again and verify exact new bytes/hash and every unchanged
   setting: Timeout **50**, root, /, no parameters and no COS output. Archive
   sanitized readback. **No automatic invocation follows.**
3. Review the prepared **--daily-diagnostic** caller profile in
   [tencent_tat_backup_check.py](../../../scripts/tencent_tat_backup_check.py).
   The default historical profile still rejects the new body. The new profile
   accepts only this exact body and a closed canonical output of at most8KiB.
   A transport success containing **partial_observation** is a blocked diagnostic,
   never backup success or restore admission. Nonzero exit/startup/transport
   failures remain constant caller errors; arbitrary provider output is not echoed.
4. After new explicit body/operation acceptance, exclusively preprovision
   [the new ledger seed](new-execution-ledger.seed.json) under the **existing**
   /workspace/.costflow-ops-backup-check directory: owner0700, seed0600,
   regular/single-link, never overwrite. Its fixed filename is
   **backup-check-76849a4fe0258864f7c1212287f05782b9bf22b3b15cdb2179910cc68073fc5a.state.json**.
   Keep original backup-check.state.json and backup-check.lock intact. The caller
   requires the old attempt to be consumed and successfully terminal; unresolved
   or blocked old state, or a replaced accepted directory/new version record,
   stops the route. Both profiles acquire the same
   existing command lock. The new record becomes consumed durably before Invoke;
   uncertainty or controller loss never permits replay.
5. Review and populate the disabled
   [new activation template](../../../deployment/server-reference/backup-daily-check.activation.template.json)
   at the existing private activation location. Bind exact body/policy, new owner
   decision and body review/readback, existing grant/route, selected worker,
   boundary/no-COS acceptance, and actual directory/new-ledger device and inode.
   All gates default false. Historical old-body approval is rejected for this
   version. No SDK, credential value, network call or ledger write occurs while
   this gate is disabled.
6. Only after separate acceptance, the existing caller can read settings and
   perform **one** observation on the existing command. No automatic retry,
   DB/image inspection, backup repair, decode or restore follows the observation.

Offline readback: invoke scripts/tencent_backup_command_binding.py with
**--command-id cmd-580w5nc8 --daily-diagnostic --readback-json** and the owner's
private command-dict path. Require **command_settings.settings_accepted=true**;
exit0 alone does not mean settings matched. scripts/tencent_tat_backup_check.py
**--daily-diagnostic** alone describes an inactive dry run with no credentials/SDK.

[old.accepted-wire.command.txt](old.accepted-wire.command.txt) and
[rollback-content-only.input.json](rollback-content-only.input.json) preserve the
exact old body for an owner-chosen Content rollback and readback. **Never reset
or replay its consumed ledger.** Content rollback is distinct from data recovery
or deployment rollback. The original Content-only proposal cites the official
[ModifyCommand API](https://cloud.tencent.com/document/api/1340/52677); the request
continues to preserve EnableParameter rather than attempting to set it.

## Stable diagnosis and bounded failure handling

| Observation | Next owner decision; no automatic repair |
| --- | --- |
| parent_open / leaf_stat with ENOENT | Check the precise fixed component or allowed leaf. Today's absence permits yesterday only through retained selection logic. |
| EACCES / EPERM at an exact phase | Review that path through the existing administrator. Do not broaden CAM, UID998 access or chmod recursively. |
| Parent/leaf predicates | Review returned mode/UID/link/age/size facts. Root-owned0644 is allowed; group-writable0664 is rejected. Unsafe current never triggers fallback. |
| entry_limit_exceeded | More than16 entries. Preserve backups; do not delete or relax the bound to force success. A reviewed bounded selection amendment is needed if ordinary60-day retention exceeds this limit. |
| Incomplete marker or identity/path/selection change | Treat capture as incomplete/concurrently changing. Preserve evidence; another observation requires a newly accepted operation/version after resolution. |
| Valid hash observation | Binds file name/hash/bytes and fresh host sample. It proves no archive readability, completion, common epoch, oracle, globals, attachments, image identity, transfer or retention. |

Precise phase, errno number/name, fixed component index and safe inode/mode facts
replace the historical generic selected-file error. Unknown filenames, script
content, credentials, cron arguments and dump payload never appear. The server
body is unchanged from [native diagnostic preparation](../daily-file-diagnostic-preparation-20261003/README.md).
New caller/profile tests add no server invocation and do not rerun accepted CI.

## Ten services: source and remaining gaps

| Service | Retained source / build | Configuration, migration and custody prerequisites |
| --- | --- | --- |
| DB | Supabase PG15 override; owner tag15.8.1.085 | Exact digest/platform/entrypoint, PGDATA/config/pgsodium mounts; every DB, mapped globals, extensions/settings and baseline. Never empty-init restored PGDATA. |
| Auth | Archived upstream Compose; owner tag2.189.0 | Effective GoTrue settings and JWT/DB/SMTP/OAuth/hook locators; version-specific startup auth migrations need restored auth schema/roles. |
| Kong | Kong overlay/declarations/entrypoint; owner tag3.9.1 | Exact routes/plugins/listeners, JWT and existing TLS/key custody. Upstream examples include unobserved extra services. |
| REST | Archived Compose; owner tag14.12 | DSN/JWT locators, exposed schemas, authenticator/anon roles, ACL/RLS and schema-cache readiness. |
| Supavisor | Compose/pooler.exs/initialization; owner tag2.9.5 | DB/JWT/Vault/secret-key locators; _supabase DB and _supavisor schema/tenant state, own startup migrations and pool mode. |
| Business | Root-context business_api Dockerfile/requirements | Accepted prebuilt digest and source/dependency identity; DSN/settings; established baseline and exact ledger, reviewed ascending013–086 migrations. |
| Admin | admin_service context, Dockerfile/requirements/schema.sql | Service-role/allowlist settings; restored UUID shape and032 ACL/RLS. Incompatible restored tables block. |
| AI | ai_gateway context, Dockerfile/requirements/config/store | AI/DB/JWT locators and provider policy; mapped ai_gw role and negative privilege readback. Raw role SQL is not hardened provisioning. |
| Projection | Shared Business image; compute_projection_jobs module | Exact worker command/DSN/settings; durable job transitions and lease recovery before startup. |
| Retention | Shared Business image; job snippet | Exact target/command and independent deletion-policy approval; copying/autostarting production deletion flags is blocked. |

The JSON audit binds each local source/dependency file, setting names and secret
**locator names**, with no secret values. Eight distinct image inputs cover ten
services. Every production image, command, effective inventory and resource
input remains unresolved. Product bases float (python:3.13-slim/python:3.12-slim);
Business/Admin direct versions are specified but transitive dependencies lack
hash locking, and AI dependencies use wildcard versions. Repository source can
be reviewed/built elsewhere; actual deployed images cannot be reconstructed from
tags alone. Production accepts prebuilt hash-bound images, never an on-host build.

The11 upstream files remain pinned to43ffe6b, whose defaults differ from owner
versions; compatibility is unverified. Two restore-helper hashes were refreshed
in the inert reference to current retained files. This repairs repository
validation and changes no production-parity claim. Reproduce the audit with
**python -B scripts/server_rebuild_reference.py --recovery-audit**.

## Minimum remaining owner work, after wake

Use one existing administrator window to collect the four canonical bundles
privately: deployed config/current+rollback image identities; complete database
scope/roles/ledger and consistent recovery evidence; persistent files/attachment
inventory and secret/key custody; existing target, traffic/quota/retention and
peak resource policy. The restricted command above cannot collect DB data,
Docker/image inspection or credentials and does not authorize administrator work.

Choose **one already-operated private destination**: the discovered existing
OneDrive route or a verified existing Tencent recovery/export destination.
Confirm actual account/path, unused object name, current quota/traffic, existing
native age recipients/separate decryption custody and bounded existing1–60day
retention. Forwarded metadata declared **onedrive:CostFlowBackups** in the
installed upload script; repository default spells **onedrive:costflow-backups**.
Effective cron routing remains unknown; do not infer equivalence. No production
dump goes to Git, CI artifacts or a new bucket. No key/storage is created.

Review [capture repair proposal](backup-repair-proposal.json) against the **actual
installed** script. Accept one measured maintenance window only after reserves,
independent oracle and abort/resume are complete. This package rewrites no legacy
schedule. Reuse existing encrypted-copy and manifest validators after destination
selection; success supplies neither remote retention nor full restore acceptance.

Before any production diagnostic candidate, bind actual daily name/hash/bytes,
precheck bytes/hash/freshness, decoder hash and bounded decoded size; then actual
cached immutable Supabase image **and image ID**, startup fingerprint, decoded
source binding, PGDATA peak, reserves and accepted decisions. Populate existing
decode/diagnostic templates privately. **Never copy tiny synthetic fixtures or
CI capacity into production fields.** Complete restore additionally requires all
coverage components and independent source oracle. This host is not an accepted
ten-stack restore target; [resource-model.json](resource-model.json) explains why.

Deployment uses existing production gate: recent complete backup, current and
verified rollback images, fresh resources and migration evidence before mutation.
Failed gates stop. Application image rollback requires proven schema compatibility;
otherwise writers remain stopped for the separately accepted whole-data recovery.
Keep verified previous images/config and source readback until business, TLS/login/
session, role/RLS, worker and retention checks all accept the target.

Native synthetic run[37146137477](https://github.com/justintanghx/CostFlow/actions/runs/37146137477)
passed real source-dump→bounded decode→Supabase restore oracle, intrinsic expiry
after SIGKILL and owned cleanup. Earlier fresh synthetic run37082582776 passed
15 sessions/17 restores+TLS. Neither qualifies actual production data, complete
globals/attachments recovery or ten-container deployment. The accepted native
lane is consumed and **is not rerun by this package**.

## Current development integration review

The selected source is `c33cd213d8c39db91b10a4b84cc0bff6415e6472`, tree
`503424b945ba46074db372f5a708d3e258eb054d`. Its frozen implementation manifest,
independent-review and validation files describe that source commit; they are
historical evidence, not hashes of every later integration document. The caller,
shared guard and exact output/body profiles are selected without code changes.
The retained native-qualified restore helper/harness/path adapter and old/new
saved command bytes remain unchanged. No production state is provisioned here.

Integration review makes the resource worksheet's capture peak conservative:
include all retained capture artifacts, tar, ciphertext and verification overhead
while they coexist. Serial packaging/encryption does not prove that prior-stage
files disappeared. Subtract an artifact only after separately accepted exact
disposal is verified; no disposal is performed by this preparation. All actual
production measurements/acceptance fields remain unresolved and inert.
See the [complete current acceptance inventory](../../CLOUD_CHAIN_PENDING_20261003.md)
for configuration written, synthetic checks passed and actual acceptance pending.
