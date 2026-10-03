# Server operations connection preparation

Prepared from `justintanghx/CostFlow` integration commit
`d9098f39bfea8bb916124c33cff1c2b5cf06080a`, tree
`6568c90afd373315abcfa48ede656534a3696234`. This is the single runbook for the
connection, missing recovery facts and owner approval bundle. The preserved
`e7a82530ea6c2cbd1a886192da50636cb5bc23d9` checkout and locked Python 3.13.7
environment remain separate. Repository `AGENTS.md`, cloud development,
server-reference and storage instructions were reviewed; this source has no
`.agents/skills` directory and the workspace `.agents` directory is empty.

**Preparation only; activation is blocked.** No credentials were read, printed
or used. No Tencent service API, TAT/SSH/OS/DB connection, helper installation,
account/policy/permission, certificate trust, network change, backup transfer,
CI, purchase or production operation was performed. The existing Personal Vault
`costflow-dot-ops` authority remains exactly `DescribeDockerContainers`,
`DescribeFirewallRules`, `DescribeInstancesTrafficPackages`; it grants no TAT,
SSH, operating-system or database authority. Historical approval is not new
bootstrap authority. Production deployment needs a separate release approval.

## Existing paths and the proposed connection

Use the saved cloud development environment while the PC is off. GitHub keeps
reviewed source, locked environment configuration and ordinary task branches.
The existing Shanghai Lighthouse `lhins-aj1j9uqu` remains production: the supplied
capacity is Ubuntu 22.04, Docker 26, 4 vCPU, 4 GB RAM, 40 GB disk, 300 GB/month.
These are supplied facts, not fresh observations. Do not put a second staging
stack, builds or restore containers on this constrained production server.

Reuse these retained boundaries:

| Existing path | Use in this preparation |
| --- | --- |
| `scripts/tencent_readonly.py` / [client contract](TENCENT_READONLY_CLIENT.md) | Keep the existing three-read scope unchanged; no TAT extension or secret discovery. |
| `scripts/ops_host_inventory.py` | Evolve the existing fixed candidate; no parallel executor. Repository path and unresolved approval make direct execution fail closed. |
| [server rebuild reference](../deployment/server-reference/README.md) | Keep its inert runtime definition and discovery bundles; do not render or run archived Compose/SQL. |
| `admin_service/backup.sh` | Inspect source only. It writes a compressed dump of `postgres`, retains hourly/daily copies and attempts an existing OneDrive copy. Copy failure or missing rclone can still end with backup success. Its historical client-local recovery assumption is not current recovery evidence. |
| `scripts/phase9_ops_backup_restore_monitoring.py` | Do not expose through this grant: it uses SSH and raw configuration/log evidence and can install monitoring or restore on production. |
| `scripts/phase9_local_dump_restore.py`, `staging_restore_binding.py`, application/business gates | Reuse after separate private capture and isolated-target approval. No new backup or restore stack. |

The proposed routine returns one bounded JSON report. A fixed privileged portion
reads only the selected Docker metadata and optional owner-published metadata
file. It then clears supplementary groups, sets all real/effective/saved GID and
UID to the owner-confirmed nonlogin identity, checks IDs/groups and zero
`CapInh`, `CapPrm`, `CapEff`, `CapAmb`, and performs no further subprocesses.
Host reads, Docker-output parsing and report serialization follow the drop.
The capability bounding set is not asserted zero; no executable is launched
after the drop. The raw Docker output stays in memory and is never printed.
This split reduces routine privilege; it is **not a proven security boundary**.

The root portion uses only absolute `/usr/bin/docker`, a fixed empty config and
`unix:///run/docker.sock`; commands are fixed `version`, `container ls`, selected
formatted `container inspect`, and `stats --all --no-stream` of the ten fixed
names. There is no shell interpolation or caller-controlled command/path/SQL.
Children have a cleared environment apart from `LANG=C,LC_ALL=C`, cwd `/`,
closed inherited descriptors, null stdin/stderr, eight-second deadlines and
64 KiB stdout bounds. Internal alarm: 40 seconds; external timeout: 45 seconds
plus two-second kill grace. Only its own CLI child can be killed. No Docker
exec, full inspect, logs, Env, labels, commands, mounts or listeners are read for
the report. Success contains fixed names, `sha256:` image IDs, state/health enums,
CPU/memory samples, host CPU/uptime/memory/swap/root-space counters, routine hash
and UTC timestamp. Image IDs do not establish registry RepoDigest, source
provenance, complete reconstruction or application health. Missing, additional
or duplicate containers block the result; never silently expand its allowlist.

The optional fixed file `/etc/costflow-host-inventory/recovery-metadata.json`
contains only closed hashes, UTC timestamps, bytes, booleans and coverage enums.
It is read only when its exact SHA-256 is in the root-owned approval. No file
scan, backup contents, dump, database rows, database connections, environment or
credential store is used to manufacture it. It can contain an owner-captured
source fingerprint, migration-ledger fingerprint, hourly/secondary backup
metadata and coverage status. Output always says `owner_asserted_unverified`,
`coverage_verified=false`; absence says `not_supplied`. Capture age and staleness
(over ten minutes), backup age and the existing recommended 2-hour/26-hour bounds
are visible. Valid or fresh metadata does not prove completion, readback, PITR,
coverage or migration acceptance. The report's instance ID is an approved
expected binding; the host identity must be independently established by owner.
Samples are sequential, not an atomic snapshot.

## Disabled template and exact authority design

[ops.connection.template.json](../deployment/server-reference/ops.connection.template.json)
is inert data, not a CAM installer, workflow, renderer or API request. It records
`enabled=false`, `execution_supported=false`, $0 incremental spend, unresolved
owner UIN/principal/CommandId and disabled host approval. Its `disabled_policy`
denies all TAT. Nothing attaches it to the existing read-only identity. Its
separate proposed policy is for review only; filling placeholders does not
activate or authorize anything. No command ID is invented.

The candidate command bytes are:

```sh
exec /usr/bin/env -i LANG=C LC_ALL=C /usr/bin/timeout --signal=TERM --kill-after=2s 45s /usr/bin/python3.10 -I -S -B /usr/local/libexec/costflow/host-inventory.py
```

An owner would create a new fixed SHELL command, parameters disabled,
Username `root`, cwd `/`, timeout 50 seconds, no COS output settings. Root is
needed solely for the bounded metadata portion; no unrestricted sudo, shell,
Docker-group/socket membership, SSH or DB access is granted to the developer.
The developer cannot install, update or choose the helper or report identity.
An owner-created command must be treated as immutable: owner administrators
can technically modify it, so any byte/hash/prerequisite change requires a new
review/ID and revocation of the old grant.

The proposed CAM allowlist has exactly `tat:InvokeCommand` and
`tat:DescribeInvocationTasks` against both the exact command resource and
`qcs::lighthouse:ap-shanghai:uin/<OWNER_UIN>:instance/lhins-aj1j9uqu`.
There is no wildcard allow. Explicit deny covers command creation/modification,
RunCommand, deletion/cloning, invoker creation/modification/enabling and shell
sessions; other APIs are not granted. The owner must verify the dedicated
principal's **total effective** policies and resource checks; an example policy
alone does not prove exclusion of broader attached grants. Do not broaden
resources if a scoped request fails. No account-wide TAT read policy is needed.
Owner acceptance must test both-resource enforcement: allow only the exact
command on the exact instance; deny another command on this instance, this
command on another instance and mixed/bulk instance lists. For task readback,
deny unrelated invocations, other commands' output on this instance and requests
with omitted or drifted filters. If CAM exposes unrelated task output despite
exact resources, omit the direct readback grant and keep retrieval in owner
custody/approved mediation; filters alone are not an authorization boundary.

**ID scoping alone is insufficient.** InvokeCommand permits Username,
WorkingDirectory, Timeout and output-COS overrides even with custom parameters
disabled. No CAM condition restricting these fields was verified here. The
future caller request should contain only the exact CommandId and one exact
InstanceId; returned invocation/task/instance/command identities must match.
Poll only that invocation with command/instance filters, a bounded deadline and
`HideOutput=false`; decode bounded output and accept only the routine's closed
JSON schema and exit status. Discard raw API/agent errors, command documents and
output URLs; reject truncation/dropped bytes, uploads, duplicates and drift.
No network client or usable credential for this path is added in preparation.

The owner must establish a trusted TAT pre-exec boundary: neither changed
Username/cwd nor user-writable shell profiles, `BASH_ENV`, `ENV`, `LD_*`, Python
hooks, current-directory imports or descriptor handling may execute code before
the fixed helper. `env -i` and in-Python checks run too late to repair pre-exec
loader/shell hooks. Non-root launch must fail before Docker; root launch must
use trusted startup. Shorter TAT timeout may safely terminate; a longer one must
not defeat the independent hard bound. Uninterruptible kernel I/O has no
userspace termination guarantee.

COS override happens in the TAT agent, outside this helper. Sanitized JSON does
not prevent unwanted output copies, COS fees or repeated-invocation load. Do not
grant raw TAT credentials until the owner verifies enforceable controls over
startup, output upload, invocation rate/concurrency and $0 spend. If direct CAM
cannot enforce them, keep the raw credential in owner custody and use an
already-operated trusted mediation boundary that fixes/rejects request fields;
its implementation and exact scope require separate review. A client that
voluntarily omits fields is not such a boundary. No new paid broker/service is
proposed or provisioned. If no suitable existing boundary is available, persistent
TAT access remains blocked and the owner may perform a separately approved fixed
capture. Minimal future logins is a goal, not a claim that access already works.

## Production facts still needed, obtained privately by the owner

Use the existing server-reference discovery bundles; do not turn its 152
parameters into 152 manual questions. The three Lighthouse read APIs cannot
establish the following:

| Bundle | Exact missing facts and acceptance evidence |
| --- | --- |
| Deployed configuration | Active Compose plus every overlay and hashes; complete service inventory; each installed/current/rollback image ID and RepoDigest/platform; command/entrypoint and resource/restart/log budgets. Environment **key names** and approved nonsecret settings only; secret custody references stay private. Confirm actual PGDATA and custom-config mounts, proxy/Kong/pooler/TLS declarations and their hashes, network/bindings and ownership. Never print `.env`, full inspect, private keys or tokens. |
| Database recovery | Exact source instance/container/database fingerprints and capture time; all database names and sizes, including `postgres` and any `_supabase`/`_supavisor` or other discovered DB; server/extension versions, schemas and reviewed settings. Global role attributes/memberships, owner/default ACL/RLS and provider/application migration-ledger hashes. Ordinary `pg_dump` omits cluster-global roles; existing NOLOGIN placeholders do not recover memberships/passwords. Do not export role password hashes through this connection. Independently capture the BUSINESS expected manifest and matching scenario/gate; restored output cannot define expectations. |
| Persistence and custody | Every persistent mount and any attachments/object/file storage, actual service presence/absence, counts/size/ownership and consistency boundary; `/etc/postgresql-custom` and pgsodium/decryption custody; service config/TLS/JWT/DB/API-key relationships and approved private handoff for required secrets. Determine what each existing snapshot/dump/export actually covers. A dump or container image does not cover external files or keys. |
| Existing backup and target policy | Actual installed backup script/hash/cron and timezone, latest completed hourly and secondary artifacts' UTC times/bytes/hashes/source binding, independent source/destination readback and failures. Verify existing OneDrive config custody and retention/quota without reading tokens. Provider product/backup ID, exact protected volume/DB, completion, retention/PITR/RPO and restore evidence; managed-DB policy is not coverage of Docker PostgreSQL. Measure root free space and transfer traffic headroom, accepted RPO/RTO, private destination and distinct recovery target. |

The sanitized optional record is only a summary of this private owner evidence.
Its `backups.hourly`/`daily_secondary` are null or exact objects with
`completed_at`, `artifact_sha256`, positive `bytes`, `complete`,
`readback_verified`, and matching `source_fingerprint_sha256`. `coverage` keys
are `all_databases`, `global_roles`, `attachments`, `configuration`,
`decryption_material`, each `unknown`, `excluded` or `owner_asserted_covered`.
No free-text path, provider backup ID, credential, DB record or log is accepted.
Use null metadata hash to omit this file entirely; the shape-only template with
null timestamps/hashes is deliberately invalid as a captured production record.

## One owner approval bundle (draft, no execution authority)

The owner supplies one privately reviewed record containing these decisions:

1. **Installation and launcher:** authorize the named operator, exact instance,
   reviewed source commit/tree, script SHA-256 and capture window. Confirm TAT
   agent/VPC/startup behavior using existing owner access. Approve installation
   of the exact script at `/usr/local/libexec/costflow/host-inventory.py`, root-owned
   regular paths/ancestors with no symlinks or group/world write, and a dedicated
   nonlogin report account's actual UID/GID (positive and below 65534), with no
   Docker/sudo/socket access, writable startup paths or shared service identity.
   Bind root-owned `/etc/costflow-host-inventory/approval.json` to exact script,
   `/usr/bin/python3.10` and `/usr/bin/docker` hashes, instance and UID/GID.
   Independently approve root-controlled env/timeout/launcher/stdlib bytes.
   Existing binaries only; missing/changed prerequisites block. Approve an empty
   root-owned exactly 0700 Docker config at the fixed path, and verify the actual
   root-owned exactly 0660 `/run/docker.sock` and trusted ancestors. Approve only
   the optional bounded metadata file and its exact hash, if available.
2. **Exact restricted grant:** after startup/override/drop/socket/output tests,
   approve actual owner UIN, dedicated principal, newly created immutable
   CommandId/content hash and the exact two-action/two-resource grant above.
   Verify no broader effective policies and enforce no COS copies, bounded
   invocation rate/concurrency and zero incremental spend. Select and review any
   existing required mediation boundary; keep grant disabled if unavailable.
   Keep the old three-read identity unchanged. Credential entry, rotation and
   revocation belong to owner secure handoff, never chat/Git/CI or shell arguments.
3. **Private recovery destination and target:** name the existing private
   destination, authorized reader/operator, encryption/decryption custody,
   available quota, approved transfer-byte limit, $0 traffic headroom, retention
   and exact cleanup record. No new storage/services. Separately identify a
   nonproduction isolated cloud recovery host/target with proven capacity and
   bounded private ingress/egress; production and the preserved checkout are
   excluded. Saved cloud capacity/approval is not assumed merely from its presence.
   If no approved existing capacity/quota exists, stop rather than buy it.
4. **Capture window and stop rules:** give start/end UTC, consistent snapshot or
   application write-quiescence method and any separately approved downtime,
   exact DB/global/files/config scope and artifacts, current/rollback identities,
   private source/destination checksum/readback procedure and RPO/RTO criteria.
   Stop on identity/hash/scope drift, quota/traffic/resource pressure, incomplete
   copy, secret-output risk, changed launch semantics or failed restore/readback.
   Bootstrap rollback means owner revokes the grant/new command and removes only
   exact installed files/account entries after ownership/reference readback;
   it does not authorize touching production services, containers or data.

Credential values and backup content remain in owner-controlled secure storage.
Actual transfer must use a separately approved private channel outside Git,
GitHub Actions logs/artifacts/caches, reports and public/shared Sites. Do not route
backup bytes through TAT output/COS overrides. Verify destination bytes privately
before marking source/destination readback; transfer completion is not a restore.
The routine itself cannot create a backup, transfer or change backup retention.

## Isolated recovery using the retained code

After the bundle is concretely completed and separately approved, obtain the
existing private backup with exact hash/source/time/scope and reviewed image
provenance. Follow [restore portability preparation](RESTORE_PORTABILITY_PREPARATION.md)
and [storage lifecycle](STORAGE_LIFECYCLE_RUNBOOK.md), keeping owners/ACLs and
independently supplied extension/settings assertions. The existing restore
accepts a single exact local dump into a uniquely owned container; it does not
recover every cluster database, global membership, attachment, key or config.
Reconcile those gaps privately before a full-system readiness claim. Do not use
its historical `--no-owner`/`--no-acl` examples as current acceptance.

For the currently retained 2.4.6 path, explicitly select `--release-version 2.4.6`,
`--environment staging`, the existing hash-bound staging manifest, distinct
source/target fingerprint, approved immutable Supabase image and reviewed global
roles/schemas. Reuse `phase9_application_restore_gate.py` with
`--migration-rehearsal current-snapshot-086` and independent BUSINESS expectations;
then verify auth/RLS/permissions, durable jobs, attachments/config/key access,
application health and recovery time. The default historical 2.2.2 path cannot
qualify this current restore. Existing synthetic ordinary-PG rehearsal does not
qualify the supplied Supabase image. Keep accepted rehearsal evidence and do not
repeat it to manufacture a production receipt. Identity drift refuses automatic
cleanup; owner approves exact remaining resources. Production deployment/cutover
and release-specific rollback remain a separate approval.

## Reuse from GitHub and verification scope

The reusable public configuration is the inert template, fixed report source,
locked setup and this runbook. A future separately approved private connection
configuration can refer to region/instance/CommandId/approved hashes; secure
credential custody and private destination stay outside the repository. No
GitHub secrets, environment, permissions, runners, workflows or schedules are
created. Existing production must not become a self-hosted CI runner. If a
future GitHub execution path is requested, freeze its source, scope and $0
budget and review it separately; this preparation does not start it.

Only an ordinary `prep/server-ops-approval-20261003` branch may be published after
independent review. At the inspected source, all push workflows restrict named
branches (main/master or exact activation branches); this branch matches none.
Do not open a PR: existing PR CI would run. Recheck remote workflow triggers
before publication; unknown external integrations are not claimed enumerated.
Integration, Windows and fresh-cluster files remain owned by other workers.

Focused tests run under the existing locked Python 3.13.7 and mock every process,
identity change and production input. They cover isolated startup, root-owned
fixed paths/hashes, disabled/unknown approvals, cleared env/cwd, command/output/
time bounds, all-ID/group/capability drop, no child after drop, closed image/health
output, metadata binding/age/unknown fields and no partial/secret errors. They
also parse the candidate as Python 3.10 source. Local tests do not qualify the
actual Ubuntu interpreter, Docker templates, TAT launcher, CAM behavior,
production backup, transfer, restore, Windows or full product gate. No full gate
or real security/recovery rehearsal is authorized by this preparation.

## Verified official references (2026-10-03)

- [Tencent TAT pricing](https://cloud.tencent.com/document/product/1340/50825):
  TAT functionality is free; an existing online instance is required. This does
  not promise that traffic, COS, GitHub or recovery capacity is free.
- [TAT access management](https://cloud.tencent.com/document/product/1340/56294):
  exact command/Lighthouse resource forms and deny of CreateCommand,
  ModifyCommand, RunCommand.
- [TAT CAM API authorization](https://cloud.tencent.com/document/product/598/70026):
  InvokeCommand and DescribeInvocationTasks support command and instance resources.
- [InvokeCommand](https://cloud.tencent.com/document/api/1340/52678):
  agent/VPC/online prerequisites and execution-user/cwd/timeout/COS overrides.
- [DescribeInvocationTasks](https://cloud.tencent.com/document/api/1340/52680):
  invocation/command/instance filters, hidden-output default and task result.
