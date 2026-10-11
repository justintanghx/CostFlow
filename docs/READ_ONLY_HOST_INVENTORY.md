# Server operations connection preparation

## Current accepted fixed report and new epoch — 2026-10-11

The independently reviewed October11 one-report result supersedes the stopped
executor/ledger state below. This is a new accepted epoch after an explicit
continuity break; it does not establish continuity of all earlier history.
Source is `22bbe1c68477c63b858661eff11ba1cacec476ba`, epoch
`298eba05d7f141328df430d38a45085b`, zero-parent anchor
`ef8614d28556b74a88797254d477283672f85113`, custody ref
`refs/heads/ops/host-report-custody-v1`. Completed sequence1 is commit
`d0229776e32d052b37d0531b42a2f41210563e95`, tree
`21e2347eb94aab50159570b87b46a206191fc9b5`.

The sole Invoke `inv-v9qttggxkt` / task `invt-v9qttggxku` was `SUCCESS`
(CLI16.93seconds). A read-only query of that same invocation took1.87seconds,
with zero additional Invokes or writes. Its report at `2026-10-11T00:59:18Z`
observed MemAvailable1,496,051,712B, SwapFree1,101,824B, root
available13,980,729,344B, 4CPU and10 running containers (5healthy,5without
healthcheck). `recovery_metadata=not_supplied`, `coverage_verified=false`;
memory and swap were below the proposed recovery2304MiB/32MiB floors.
These are that snapshot's measurements, not a new preflight or production
recovery qualification. Unknown submission outcomes still block execution; this
consumed one-fixed-report authority permits no further report or arbitrary
server command.

Evidence is Library `libfile_088b7b5a16388191a04982830085761b`,
`CostFlow-first-fixed-report-SUCCESS-inv-v9qttggxkt-20261011.zip`, 23,527B,
SHA-256 `2a736c5ec6e6ca6e951a93719596f3f7b31389d6ed87f4e3caa98bbe6c628e53`.
This documentation task confirmed Library name/size only; the independently
reviewed fields and hash above were supplied by the parent, and ZIP bytes were
not independently reverified. No activation/secret, Tencent call or report
rerun was used for this update.

<a id="current-report-provenance-and-continuity--2026-10-06"></a>

## Historical report provenance and continuity stop — 2026-10-06

The parent checked the original thread history and corrected the executor
attribution. October3 task `01a1012d-4ad2-7008-a73f-5dae611d601c` performed the
first report `inv-t9eu1wgpw8/invt-t9eu1wgpw9`; it now holds only its older ledger
and has explicitly stopped all new reports. October5's accepted
`inv-u9h4ru0nx7/invt-u9h4ru0nx8`, observed at `2026-10-05T04:26:37Z`, was run by
the workstream D thread under the parent's bounded one-report instruction. The original
turn is `01a10a4e-2584-72cf-9e93-56371b5af8e1`, result is
`resultmsg_03d18aaf6cd3d6f7016ac3272ccb0087d0aaf2551aa4fd7d1c` and instruction is
`fco_01a10a4e-270d-70fa-8af7-2109b3f4d17f`. These are parent-confirmed provenance
references, not a new cloud read or a state-transfer receipt.

No formal handoff record between the October3 task and D has been located.
**At the October6 stop, the executor was pending explicit designation and verified
actual state continuity.** Earlier statements retaining the October3 worker are
historical operating instructions, superseded by this stop state. Neither its
old ledger nor D's completed one-report instruction authorizes another report.
Preserve all original state; do not copy, merge, reset or seed a ledger, activate
private/public configuration, change a task binding or invoke the command.
A later recovery-instruction tool call was cancelled without confirmed delivery;
no report or recovery execution is authorized by this correction. The existing
template remains inert and its historical task field is not proof of current
execution identity. The [owner recovery page](../deployment/server-reference/OWNER_RECOVERY_SETUP.md#host-only-refresh-stopped-at-the-current-activation-gate)
retained the matching diagnostic facts and unresolved continuity boundary at
that stop; the accepted October11 new epoch above supersedes this entry.

## Latest fixed control-plane read — 2026-10-06

The existing optional Python3.13.7 SDK runtime completed the already authorized
fixed three-query Lighthouse read at04:29:03–04:29:05UTC:10 Docker containers,
13 firewall rules and1 traffic package, all successful with complete API
pagination. No SDK installation, TAT invocation, permission change or business-row
read occurred. The raw allowlisted response is owner-only outside Git; the
[safe readback](rehearsal/ten-service-cleanup-wait-20261006/production-recovery-gap-audit.json)
publishes counts/timestamps and a receipt hash, without cloud request/container/
account IDs, firewall CIDRs, mounts, credentials or private proof contents.

These GETs expose only control-plane metadata, not DB/catalogs, backup contents,
installed backup/cron, OneDrive, memory/root capacity or image/config provenance.
The October11 report above is the latest accepted actual resource measurement;
the October5 host report below is historical. Its TAT invocation and the old
backup observer are consumed, not reusable.
Use the [existing owner recovery page](../deployment/server-reference/OWNER_RECOVERY_SETUP.md#read-only-recovery-inventory--2026-10-06)
for the minimal private inputs and future bounded operation. Native synthetic
ten-service qualification is tracked by the [single latest qualification entry](CLOUD_FULL_PLAN_STATUS.md),
and does not establish production recovery readiness.

## Historical accepted on-demand observation — 2026-10-05

The bounded October5 delegation successfully used the existing credential and
network route for one `cmd-im4yg8hw` invocation on Shanghai `lhins-aj1j9uqu`.
The [published nonsecret report and exact audit evidence](rehearsal/live-host-report-20261005/README.md)
bind **2026-10-05T04:26:37Z**, invocation **inv-u9h4ru0nx7** and task
**invt-u9h4ru0nx8**. Ten containers were running, five healthy and five without
healthcheck; available memory was 1,743,695,872 bytes, root free space
13,888,229,376 bytes and swap free 266,240 bytes. Recovery metadata remained
`not_supplied`, `coverage_verified=false`. This closes actual usability of this
fixed read-only path in that environment; it is not recovery/deployment or
future state-continuity acceptance. No command, grant or security setting changed.

The same packet explains the minimum remaining recovery fields, the existing
Content-only backup diagnostic proposal and why its consumed old ledger cannot
be replayed. The **15 GiB / 65% full ten-service deployment** floors both fail
when applied to this report's snapshot. They do not gate read-only metadata or
decide bounded single-database restore feasibility. That path requires measured
decode/PGDATA peaks, memory load and per-operation reserves under the existing
$0 budget; unknown measurements do not imply a need to buy resources. No new
host report or backup command was called while preparing this publication.
Later sections preserve dated historical preparation
and approval facts; their earlier unavailable-route statements do not override
this new measured result or grant broader access.

## Historical preparation scope

Prepared from `justintanghx/CostFlow` integration commit
`d9098f39bfea8bb916124c33cff1c2b5cf06080a`, tree
`6568c90afd373315abcfa48ede656534a3696234`. The streamlined follow-up is based on
integration `1f566bdc519cc83c8baaf4dc5a617d3b9395ea47`, tree
`c0ed7c05cb0852ad83c633a94ccddc0c31d02e39`; it leaves report code unchanged.
The conditional installer follows preparation commit
`c685545c01f86e74b885876b95b505d301242aee`, tree
`c205202402a53e81d459a7a5908f00ca42b86ac3`, and leaves report code unchanged.
The invocation adapter follows reviewed proposal commit
`324f25df41f46482e283422ad397f5f3d6676bf5`, tree
`5e01fb33a9f120ac5000cee6172c262bcd8cfe16`; helper, installer, existing readers
and locks remain unchanged.
The sanitized first-report archive follows adapter commit
`bccb5247aa864db6a22c4395b381501f2ae8c412`, tree
`b698105b06edcd19bd73aab3b0a5b18e69e07902`; it changes only this runbook and
disabled template metadata.
This is the single runbook for the connection, missing recovery facts and
staged action-time approvals. The preserved
`e7a82530ea6c2cbd1a886192da50636cb5bc23d9` checkout and locked Python 3.13.7
environment remain separate. Repository `AGENTS.md`, cloud development,
server-reference and storage instructions were reviewed; this source has no
`.agents/skills` directory and the workspace `.agents` directory is empty.

**The first fixed TAT report is accepted in the designated fresh Recovery
executor. Published activation remains disabled; successor state continuity
is not yet established.**
Approval was forwarded at `2026-10-03T10:29:48Z`, reply
`Sentinel_e3a31a06673881918e5d1871c4e7e170`, to request
`Sentinel_2036075d792c81918e84c64c83a17c2f`. The owner confirmed
`CostFlowDotOpsFixedHostReport` creation/association at `2026-10-03T10:32:30Z`,
`Sentinel_369045608e3881919c30e7fe4e35d82c`. These are parent-forwarded text
confirmations, not this worker's policy mutation/API receipt. Published source
activation stays disabled; the designated fresh Recovery task completed the
reviewed local activation and first report below. No live report is run in this
preparation environment. Fresh Recovery task
`01a1012d-4ad2-7008-a73f-5dae611d601c` successfully authenticated
`DescribeCommands` at `2026-10-03T10:11:39Z`, RequestId
`580e30c1-640a-497c-bed6-108510e06dd9`. The parent forwarded a sanitized
success summary: exact 162-byte body/hash, name/type/root/cwd/50-second settings,
`EnableParameter=false`, both default-parameter fields empty and both COS fields
empty. This worker received that summary, not the raw API response, and made
no authenticated request. The earlier CONNECT403/read-route blockers below
belong to the earlier environment and are superseded by this fresh-task success.
Keep the already-approved exact-command read grant for future drift checks;
the owner did not approve automatic removal. The same fresh task subsequently
submitted exactly one invocation at `2026-10-03T11:03:25Z`; its accepted report
has observation time `2026-10-03T11:03:29Z`. The sanitized receipt and executor
continuity requirements are archived below. This preparation worker did not
invoke it; validation-completion and forwarding times were not supplied.

This agent has not read, printed or used credentials, opened a Tencent service API,
TAT/SSH/OS/DB connection, or performed helper installation,
account/policy/permission, certificate trust, network change, backup transfer,
CI, purchase or a production operation. The owner separately reports executing
the reviewed bootstrap and one specifically approved v3 host installation in
their existing OrcaTerm session. The sanitized forwarded success summary below
qualifies only that owner-reported host installation and report; it authorizes
no later invocation or grant. This worker's authorized scope for the existing
Personal Vault `costflow-dot-ops` credential remains `DescribeDockerContainers`,
`DescribeFirewallRules`, `DescribeInstancesTrafficPackages`; it grants no TAT,
SSH, operating-system or database authority. Historical approval is not new
bootstrap authority. Later screenshots show two existing CAM policy names;
their names alone do not prove total effective permissions or expand this
worker's authority. Production deployment needs a separate release approval.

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
UID to the operator-read-back nonlogin identity, checks IDs/groups and zero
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
expected binding; the authorized operator must independently establish host identity.
Samples are sequential, not an atomic snapshot.

## Disabled template and exact authority design

[ops.connection.template.json](../deployment/server-reference/ops.connection.template.json)
is inert data, not a CAM installer, workflow, renderer or API request. It records
`enabled=false`, `execution_supported=false`, $0 incremental spend and disabled
host approval with owner-observed UID/GID 998/998. Owner UIN `100049796149`,
numeric principal `100053394717` and CommandId `cmd-im4yg8hw` are bound from
owner screenshots visually inspected by the parent. The fresh authenticated
read summary above verifies command bytes/settings; neither screenshots nor
that successful read prove complete effective policies. Its `disabled_policy`
denies all TAT. Nothing attaches it to the existing read-only identity. Its
separate proposed policy is for review only; filling placeholders does not
activate or authorize anything. No command ID is invented.

The candidate command bytes are:

```sh
exec /usr/bin/env -i LANG=C LC_ALL=C /usr/bin/timeout --signal=TERM --kill-after=2s 45s /usr/bin/python3.10 -I -S -B /usr/local/libexec/costflow/host-inventory.py
```

The historical creation candidate expected one fixed SHELL command, parameters
disabled, Username `root`, cwd `/`, timeout 50 seconds and no COS output settings.
The fresh read confirms those settings; this is not a new creation instruction. Root is
needed solely for the bounded metadata portion; no unrestricted sudo, shell,
Docker-group/socket membership, SSH or DB access is granted to the developer.
The developer cannot install, update or choose the helper or report identity.
An owner-created command must be treated as immutable: owner administrators
can technically modify it, so any byte/hash/prerequisite change requires a new
review/ID and an owner-directed update of the old grant.

The proposed addition to the existing `costflow-dot-ops` identity has exactly `tat:InvokeCommand` and
`tat:DescribeInvocationTasks` against both the exact command resource and
`qcs::lighthouse:ap-shanghai:uin/100049796149:instance/lhins-aj1j9uqu`.
There is no wildcard allow. Explicit deny covers `CreateCommand`, `ModifyCommand`
and `RunCommand`, following Tencent's fixed-command authorization example;
deletion, invokers, sessions and other APIs receive no new allow. The operator reviews the resolved
`costflow-dot-ops` principal's **total effective** policies and resource checks; an example policy
alone does not prove exclusion of broader attached grants. Do not broaden
resources if a scoped request fails. No account-wide TAT read policy is needed.
Tencent's authorization examples support checking command and instance
resources together. Exact filters and successful readback are client controls,
not proof of account-wide isolation. Record any unverified effective-policy
isolation explicitly; do not run other commands/instances or retrieve unrelated
output to test denial. This does not require a new broker or unsafe production
probe before the owner can approve the limited capability and its residuals.

**ID scoping limits content, not every request field.** InvokeCommand permits Username,
WorkingDirectory, Timeout and output-COS overrides even with custom parameters
disabled. No CAM condition restricting these fields was verified here. The
future caller request should contain only the exact CommandId and one exact
InstanceId; returned invocation/task/instance/command identities must match.
Poll only that invocation with command/instance filters, a bounded deadline and
`HideOutput=false`; decode bounded output and accept only the routine's closed
JSON schema and exit status. Discard raw API/agent errors, command documents and
output URLs; reject truncation/dropped bytes, uploads, duplicates and drift.
The separate fixed adapter below is prepared offline; no credential or live
call is added by this preparation.

The following assessment uses the unchanged helper and Tencent's public agent
at revision `3c448fe41fa502d0d3294181d37018380235c6be`:
[startup source](https://github.com/Tencent/tat-agent/blob/3c448fe41fa502d0d3294181d37018380235c6be/src/executor/unix.rs),
[task/output source](https://github.com/Tencent/tat-agent/blob/3c448fe41fa502d0d3294181d37018380235c6be/src/executor/task.rs).
This is explanatory source evidence, **not a match to the installed agent**.

| Field or residual | Actual consequence and concrete control |
| --- | --- |
| Username | Existing NSS account selection, not caller-supplied shell text. Nonroot starts fail the helper's root check before Docker. The agent first runs that account's existing shell profiles, so existing startup integrity is a host trust assumption; the helper cannot repair it. Approved calls inherit verified `root`. |
| WorkingDirectory | The helper uses absolute executables/files, isolated Python and resets cwd to `/`; an override does not select helper code, data or imports. The public agent passes cwd through its process API, but earlier shell startup may use relative paths. Approved calls inherit `/`; no profile/agent alteration is authorized. |
| Timeout | Smaller values can interrupt/lose the report. Larger values cannot extend the helper's 40-second deadline or the fixed 45-second timeout plus 2-second kill grace. Pre-helper profiles and later COS processing remain outside those inner limits; uninterruptible kernel I/O has no userspace kill guarantee. Approved calls inherit 50 seconds. |
| COS output | The agent can create a local output log and attempt upload independently of the helper, using TAT temporary credentials or existing instance-role credentials. Actual upload authorization is unknown. It could copy sanitized output and any profile output, write storage and incur charges. Approved calls omit both COS fields, reject upload indicators, and add no bucket, role or upload permission. Resource scoping alone does not forbid a malicious override. |
| Repeated invocation | Exact calls still consume CPU, Docker reads, agent task/log space and traffic. The approved interface is single-flight, on demand, at most one report/hour, with no automatic invocation retry or schedule. This is an operating limit, not a CAM rate constraint against a compromised raw credential. |
| Command/admin drift and task reads | The developer gets no creation/edit/RunCommand authority. Owner admins can still alter a saved command. Compare the exact body/settings before every report and require matching command, instance, invocation, helper hash and closed output schema. Scoped reads may expose historical results of this same command/instance; do not claim per-invocation CAM isolation. |

No documented CAM conditions for these override fields or rate were verified;
do not invent condition keys. The proposed two-resource grant is a meaningful
limited report capability, while startup trust, optional uploads and abusive
frequency remain disclosed residuals. The owner can approve that practical
tradeoff without purchasing infrastructure. Approved fixed calls use the free
TAT service and add no paid service or COS copy; this is not a guarantee of zero
cost after raw-credential compromise. Minimal future logins remains the goal;
the reviewed adapter and first accepted report below establish this limited
path in the designated executor. Successor execution still needs confirmed
guard-state continuity; backup and recovery remain unqualified.

## Production facts still needed, collected privately by the operator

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

## Staged action-time approvals (drafts, not requests to execute now)

The owner approves purpose and authority. The operator resolves IDs, hashes,
account allocation, command settings, compatibility and failure diagnosis. Nulls
in the inert template are pending technical readback, not a form for the owner.
The target identity is **`costflow-dot-ops`**, not an unspecified new principal.
Its current three Lighthouse metadata actions remain intact. No new identity,
key, service, workflow, agent installation or network setting is assumed.

### Defaults already selected

- OS identity: system user/group `costflow-report`, OS-allocated system UID/GID,
  password login disabled, `/usr/sbin/nologin`, home `/nonexistent`, no home
  creation, no supplementary groups, Docker group, socket or sudo access. The
  operator reads back actual positive IDs below 65534 after creation and binds
  them in the host approval. No manual numeric allocation. Existing name/group
  collisions stop; never repurpose an account or overwrite its configuration.
- Report installation: existing fixed paths above; root-owned helper 0755,
  approval 0600, directories 0755 except the empty Docker config 0700. No new
  binary/packages. Socket permissions are checked, not changed. The optional
  recovery metadata file stays omitted (`metadata_sha256=null`) for this first
  connection; backup capture is a later decision.
- Fixed TAT command: `costflow-host-report-v2`, SHELL, root for the bounded
  metadata portion followed by the implemented drop, cwd `/`, parameters off,
  timeout 50 seconds, the exact env/timeout/Python body above, COS output omitted.
  These are operator settings, not owner choices. The body hash is computed over
  UTF-8 bytes with no trailing newline. Source helper SHA-256 is
  `13d581e1267786686892eb89667334473622715cf587fd4f2770191d78c02f6e`.
- Action window: propose the next owner-confirmed ten-minute console session;
  stamp its actual UTC start/end in the operator record. No automatic later run
  or indefinite bootstrap authority. Stop on failed prerequisites, identity or
  hash drift, unexpected existing paths, output risk or added spend.

### Step 1 — one read-only compatibility check, no delegated grant

Read-only console metadata resolves the main-account UIN, the actual numeric
principal behind `costflow-dot-ops`, region/instance binding, current effective
policies and existing TAT agent/VPC status. These are facts to discover, not
owner decisions, and they cannot be fetched with an assumed extra API action on
the current three-action key. Do not open Vault or read credential values.

The single minimal OS bootstrap below checks existing executable hashes and
path ownership, Docker socket permissions, host namespace/PID 1, fixed-install
path collisions and availability of the conventional account/group names. It neither installs anything nor reads
containers, databases, dumps, environment values, credentials or configuration
contents. These facts establish whether the existing candidate fits; they do
not prove TAT startup/override safety. Missing prerequisites are an operator
stop report, not instructions for the owner to diagnose Linux.

The completed, owner-reported channel was their existing **OrcaTerm interactive
terminal**, using the reviewed noninteractive-sudo wrapper and two pastes in
one session. This agent did not control it. No TAT execution or new delegated
grant is asserted.

Original, unexecuted TAT channel proposal: **the owner's existing administrator
session in Tencent Lighthouse console / API Explorer**, targeted only at `lhins-aj1j9uqu` in
`ap-shanghai`. Confirm the already-online TAT agent and VPC first. In that owner
session use one `tat:RunCommand`, `SaveCommand=false`, `EnableParameter=false`,
Username root, WorkingDirectory `/`, Timeout 30, no COS settings, and the exact
bootstrap content below; read back only its own sanitized result. This uses
existing administrator authority and a temporary execution record, not a
persistent command or new grant. **Never grant RunCommand to `costflow-dot-ops`.**
The current key cannot perform this bootstrap. No API/console channel is
connected or usable by this task merely because it is documented. If the owner
cannot establish that existing session/online agent, stop and report the channel
blocker; do not silently switch to SSH, WebShell, install an agent or change VPC.

Original TAT approval wording, retained as an unexecuted proposal; it is not
another request to repeat the completed manual bootstrap:

> Approve one read-only compatibility check on your existing Shanghai production
> server `lhins-aj1j9uqu`, through your administrator console session? It runs
> once for at most 30 seconds and reports versions, executable hashes and
> permission checks. It does not install anything, change access, read business
> data or expose secrets. `costflow-dot-ops` keeps its current permissions.

### Minimal read-only bootstrap

This is a reviewable command body for the separately approved owner session,
not a repository executor or a command run by this task. No parameter is accepted.
The operator binds its exact text/hash when requesting Step 1 approval.
Bootstrap body SHA-256 (UTF-8, no trailing newline):
`6449deb71c741abbeb94af51e607c2e9fc71ffaa674867c5a446b165c526e2b5`.

```sh
exec /usr/bin/env -i LANG=C LC_ALL=C /usr/bin/timeout --signal=TERM --kill-after=2s 20s /usr/bin/python3.10 -I -S -B - 2>/dev/null <<'PY'
import os
import sys
os.environ.clear()
os.chdir('/')
import grp
import hashlib
import json
import pwd
import stat
from pathlib import Path

def trusted(path, kind):
    for item in (path, *path.parents):
        info = item.lstat()
        leaf = item == path
        if info.st_uid != 0 or stat.S_ISLNK(info.st_mode):
            return False
        if leaf and kind == 'socket':
            return stat.S_ISSOCK(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o660 and all(
                trusted(parent, 'directory') for parent in path.parents)
        if info.st_mode & 0o022 or not (stat.S_ISDIR(info.st_mode) if not leaf or kind == 'directory' else stat.S_ISREG(info.st_mode)):
            return False
    return True

try:
    if os.getuid() != 0 or os.geteuid() != 0:
        raise RuntimeError()
    binaries = {}
    for name in ('python3.10', 'docker', 'env', 'timeout'):
        path = Path('/usr/bin') / name
        safe = trusted(path, 'file')
        digest = None
        if safe and path.stat().st_size <= 134217728:
            with path.open('rb') as handle:
                hashed = hashlib.sha256()
                for chunk in iter(lambda: handle.read(1048576), b''):
                    hashed.update(chunk)
            digest = hashed.hexdigest()
        binaries[name] = {'trusted': safe, 'sha256': digest}
    try:
        pwd.getpwnam('costflow-report')
        account_available = False
    except KeyError:
        account_available = True
    try:
        grp.getgrnam('costflow-report')
        group_available = False
    except KeyError:
        group_available = True
    install_paths = {}
    for name in ('/usr/local/libexec/costflow', '/usr/local/libexec/costflow/host-inventory.py', '/etc/costflow-host-inventory'):
        try:
            Path(name).lstat()
            install_paths[name] = 'present_requires_review'
        except FileNotFoundError:
            install_paths[name] = 'absent'
    socket = Path('/run/docker.sock')
    info = socket.lstat()
    print(json.dumps({
        'schema': 'costflow.ops_bootstrap_readback.v1', 'status': 'observed',
        'python_version': list(sys.version_info[:3]), 'binaries': binaries,
        'install_paths': install_paths,
        'socket_trusted': trusted(socket, 'socket'), 'socket_gid': info.st_gid,
        'nonlogin_shell_trusted': trusted(Path('/usr/sbin/nologin'), 'file'),
        'account_name_available': account_available, 'group_name_available': group_available,
        'systemd_pid1': Path('/proc/1/comm').read_text().strip() == 'systemd',
        'host_network_namespace': os.stat('/proc/self/ns/net').st_ino == os.stat('/proc/1/ns/net').st_ino
    }, separators=(',', ':')))
except Exception:
    print('{"schema":"costflow.ops_bootstrap_readback.v1","status":"blocked"}')
    raise SystemExit(1)
PY
```

Fixed code emits only version integers, SHA-256 values, booleans/numeric group
ID and fixed-path collision enums; no raw account/password fields, OS configuration, exception text or stderr.
It writes no files, uses isolated no-bytecode Python and has a separate timeout.
The owning console must itself have trusted startup and sanitized diagnostics;
`env -i` does not repair pre-exec hooks. If trusted interpreter/path prerequisites
cannot be established through that existing channel, do not run it as root.
A successful bootstrap still leaves the installation, fixed command and grant
unapproved. Additional facts in the discovery bundles require their own bounded
read/capture authority; they are not swept into this compatibility check.

### Step 2 — one conditional host-only installation

#### Owner-supplied bootstrap receipt and pins

The template retains the exact sanitized JSON supplied in
`messageSentinel_9215e7143c8c8191b9f32c315f4ae6f4`, bound to the owner's reported
`lhins-aj1j9uqu` / `ap-shanghai` terminal selection. This is **owner-supplied
readback, not independently authenticated remote proof**. Execution UTC was not
in the bootstrap; it stays null. The approved body SHA-256 is
`6449deb71c741abbeb94af51e607c2e9fc71ffaa674867c5a446b165c526e2b5`;
the complete noninteractive-sudo 30-second wrapper SHA-256 is
`8ea139c6ceb7d756413e970b03d15c63ebc8d01b81a83d984278cafbd575f6f0`.
The owner used two pastes of 1568 and 1567 bytes in the same interactive session.
The receipt does not assert that TAT RunCommand was used.

| Existing executable | Owner-supplied SHA-256 |
| --- | --- |
| `/usr/bin/python3.10` (reported 3.10.12) | `45692c3da2492563eabf0a8f5dc18d20dc9c34ffe3a18202563e00bae684be91` |
| `/usr/bin/docker` | `847c97fffe421bc650ddc375068c86fb00841439869a24f8b515e1265a903b76` |
| `/usr/bin/env` | `9b5a2c349d5f54684960e3282e56dadce404ce27bb136bd3b3f6bc18390d4d40` |
| `/usr/bin/timeout` | `0618e1ae490fafc2fa57664dae2f6f7c11f469f97e7083406f823d9083d43361` |

The owner reports all four trusted, the three fixed installation paths absent,
the socket trusted, nologin trusted, account/group names available, and systemd
PID 1 / host network namespace checks true. **Socket GID 999 is not report_gid
or permission to join the Docker group.** The new report group must have its own
OS-allocated GID, different from the socket GID; no supplementary groups or
sudo/socket access. At this bootstrap stage account IDs and CommandId were
unresolved; the later v3 receipt supplies account IDs 998/998, while CommandId
remains unresolved. The repo's host approval remains disabled even
though its source/Python/Docker hashes can now be pinned.

#### Automatic prerequisites, not another manual preflight

The completed bootstrap is enough to prepare one conditional installation.
The owner need not repeat it or supply numeric IDs, paths or Linux diagnostics.
The reviewed installer checks **all** remaining local prerequisites before its
first account or installation-file change. A failed preflight returns one fixed
`blocked` receipt and performs no such mutation. Uploading the nonsecret package
is itself an explicitly approved temporary source-file write, outside preflight.

| Automatic check | Stop condition |
| --- | --- |
| Fixed entry | Linux, actual `/usr/bin/python3.10` 3.10.12, isolated/no-site/no-bytecode flags, real/effective UID/GID zero; sealed-memory entry only, no arguments. |
| Source/runtime | Embedded report exact 21,788 bytes/hash; four bootstrap binary pins unchanged and executable; trusted root-owned nonsymlink ancestors. Ubuntu 22.04, fixed isolated stdlib paths and loaded module ownership. Existing `/etc/ld.so.preload` blocks pending separate loader review without reading it. |
| Host/socket | systemd PID 1, same host network namespace, existing root-owned Docker socket 0660/GID 999 and trusted executable nologin. The instance label is expected binding; owner independently selects the correct terminal. |
| Targets/resources | Trusted `/usr/local`, `/etc`, existing-or-absent `/usr/local/libexec`; target directories and conventional user/group absent; at least 10 MiB available on both existing target filesystems. No repair, overwrite, account reuse, packages or purchased capacity. |
| Account tools | Trusted existing executable `/usr/sbin/groupadd`, `/usr/sbin/useradd`, `/usr/sbin/userdel`, `/usr/sbin/groupdel`; capture their actual hashes during preflight and recheck before each fixed invocation. File operations use Python stdlib, not install/rm or a shell. Missing tools stop. |

Checks after Python starts cannot prove earlier interpreter/loader/shell trust
retroactively. This is an ordinary owner-admin operation through their existing
trusted OrcaTerm channel, not a proven hostile-host or TAT security boundary.
Existing owner root authority and correct selected instance remain owner-channel
assumptions. No external TAT facts or extra console preflight block this host-only
package. Command-name/account/agent/VPC and CAM checks belong to later work.

#### Exact upload package and bounded installation

The two handoff files are generated offline from this checkout:

- `costflow-host-inventory-install-v3-fixed.py`: readable installer plus the
  unchanged reporter embedded as a raw bytes literal. No compressed/base64 or
  dynamic eval/exec source. Its installed helper remains the original hash.
- `costflow-host-inventory-launch-v3-fixed.txt`: two short terminal pastes,
  pinned to the exact package size/SHA-256. It never downloads source.

Use the owner's **existing OrcaTerm file upload**, saving the first file exactly
at `/tmp/costflow-host-inventory-install-v3-fixed.py` on the selected instance.
The fixed temporary upload is nonsecret reviewed source, under 64 KiB. Do not
paste the full package or run it directly. After exact action-time approval,
paste its two manifest chunks in order in the same retained interactive shell,
each at most 900 ASCII characters. The first leaves the heredoc open: wait for
the continuation prompt, then paste the second including its final newline.
Do not use separate AI command executions. Their exact concatenation is the
launcher file. Its existing
noninteractive sudo authority starts fixed isolated Python with a cleared
environment/cwd `/`, an outer 120-second timeout and two-second kill grace.
No new sudoers entry, login or credential is created.

The launcher opens the fixed upload with no-follow/nonblocking/close-on-exec,
requires a regular file of the exact approved size, reads bounded bytes once,
closes it and verifies the approved SHA-256. It copies that snapshot to a memfd,
verifies WRITE/GROW/SHRINK/SEAL seals, closes other descriptors above stderr and
executes fixed isolated Python from the sealed descriptor. It never hashes then
reopens mutable upload bytes. Seal failure returns `blocked`; no direct-file
fallback and no protected disk staging before preflight.

The repository `scripts/ops_host_inventory_install.py` has an empty payload and
cannot install directly. Packaging replaces its single `REPORT_SOURCE = b""`
literal with `rb` plus triple-single-quoted exact reporter bytes; assert the
report has no triple-single quote, verify its bytes/hash and parse the resulting
package as Python 3.10. The handoff package/launcher sizes and hashes are pinned
in `installation_review_manifest.package_delivery`. Regeneration or any byte
change requires review and fresh hashes before approval.

The exact manifest uses only these actions after local checks pass:

1. Create only new system group/user `costflow-report`; OS allocates actual IDs.
   User settings: locked password marker `!`, nologin, home `/nonexistent`, no
   home creation, `--no-log-init`, `--system` (which suppresses mail spool creation
   in the reviewed shadow source). No supplementary groups,
   Docker socket access or sudo. Verify positive IDs below 65534, distinct from
   socket GID 999, primary-group-only membership and exact name/shell/home.
   Normal OS account database/lock/backup-record writes are included; existing
   identities and membership are not deliberately changed.
2. Create `/usr/local/libexec` only if absent, plus root:root 0755
   `/usr/local/libexec/costflow`, `/etc/costflow-host-inventory`; create empty
   `/etc/costflow-host-inventory/docker` root:root 0700. Preserve existing parent
   modes and socket permissions. No stack, container or daemon is installed.
3. Exclusively create the fixed `.host-inventory.py.pending` as 0600, write
   embedded bytes, fsync, set root:root 0755, then hard-link to the absent fixed
   final helper and unlink that exact pending file. No overwrite of an existing
   final path. Track each actual inode and hash, including partial written data.
4. Exclusively write `.approval.json.pending` root:root 0600 with verified actual
   UID/GID, source/Python/Docker pins, this instance and `metadata_sha256=null`.
   Promote to absent `approval.json` with `enabled=false`. Recheck account/files
   and pins. Immediately before the one report, write enabled pending JSON and
   replace **only this installation's matching disabled approval inode/hash**.
   Its trusted new parent permits only root writes; hostile concurrent root
   mutation is outside the trusted-owner assumption.
5. Run the existing exact 45-second report once, with its own private process
   group, null stderr and at most 64 KiB stdout. Account tools each have five
   seconds; installer alarm 90 seconds, outer 120 seconds. Cleanup kills only
   each spawned command's private group, including its children. Accept only
   the report's closed success schema/instance/helper hash. Output one sanitized
   `installed_host_only` receipt with actual IDs, tool hashes and report.
   `tat_created=false`, `grants_changed=false` always. Optional recovery metadata
   is omitted. No Env, full inspect, logs, DB data, credentials or backup capture.

On failure after mutation, guarded rollback removes only matching newly created
literal files and empty directories and invokes fixed `userdel costflow-report`
/ `groupdel costflow-report` only after the tracked actual IDs and memberships
still match. No force, recursive deletion, home removal or system-wide scan.
The OS account tools may refuse deletion for an in-use identity. Unknown tool
completion, file/identity drift or cleanup failure yields `rollback_incomplete`;
the owner stops and retains that receipt for a separately reviewed recovery.
Timeout, SIGKILL, crash or uninterruptible I/O can leave partial state or no
receipt. Cleanup is not guaranteed. The public `/tmp` upload is not deleted by
the installer; it can remain until separately approved exact cleanup or normal
host temporary-file lifecycle. Nothing in rollback changes TAT/grants.

**One owner approval draft, after independent review of the pinned files:**

> 是否批准只在 `lhins-aj1j9uqu` 上，通过你现有 OrcaTerm 上传这份固定哈希的
> 小安装包，然后粘贴一次随附短命令？程序先自动检查全部本机前提，未通过就
> 不新增账号或安装文件；通过后只新增禁登录报告账号及清单中的固定文件，
> 运行一次受限报告，失败只清理本次可核验的新建内容。操作限本次确认的窗口，
> 不修改应用、容器、数据库、备份或网络，不新增费用、凭据、sudo/Docker 权限，
> 也不创建 TAT 命令或授予 `costflow-dot-ops` 新权限。

Confirm a single owner ten-minute window and correct existing terminal. No
additional manual host-discovery round is needed. Do not execute on the owner's
behalf in this preparation task. Successful owner host acceptance would qualify
that report on this host, not persistent access, backup or full recovery.

#### Offline diagnostic candidate after the blocked owner attempt

The frozen owner-approved source is commit
`6b70c58f7978ad4c99c081bc0a87438ba4ddf661`, tree
`fe5891447787d276e71fb1bf6edbe4877ae2e97c`. Its 39,843-byte package SHA-256 is
`6e8603886847ab5b6127a5e924f87f7656172c3d961b6c76ed453e43d8e70ad2`; its
1,588-byte launcher SHA-256 is
`09b401062a1fd8deac5691377427c0b5931b169908c20c279d10c2dd32ee65ca`.
Preserve those files and the original receipt. This separate candidate changes
failure diagnostics and has **no inherited execution approval**. Its delivery
manifest remains disabled and uses fresh source/package/launcher bindings.
The v2 diagnostic upload uses a distinct fixed temporary filename, preserving
the original source upload; only delivery names/path differ from the reviewed
diagnostic installer bytes.

The owner supplied an actual `rollback_incomplete` receipt with
`error=command_failed`, `local_preflight_passed=true`, both report IDs null and
both grant/TAT flags false. In the frozen source, that confines the primary
nonzero exit to groupadd or useradd, before installation directories/files or
the report. It does not identify which tool, its exit status, or account side
effects. No userdel ran; groupdel may have run after a failed useradd. At
04:18:27 UTC on 2026-10-03, owner readback reported both fixed getent lookups
returned 2, package `passwd` version `1:4.8.1-2ubuntu2.2`, and both account tools'
help commands returned 0 under the original LANG/LC_ALL-only environment.
The owner also reported both installation directories absent. At that readback,
no named-account or installation-directory residue was observed; this does not prove
account database/lock/backup files untouched or reconstruct the lost original
stderr. Do not retry or clean up from these observations alone.

The v2 diagnostic candidate kept the same command arguments, cleared LANG/LC_ALL
environment, cwd, privilege requirements, deadlines, preflight and guarded
rollback. It adds closed `failure` fields: fixed stage, actual numeric returncode
when observed and its `wait`/`pre_cleanup_poll`/`unobserved` source, fixed
reason/source enums, stderr status, numeric OS errno where
applicable, and a process-cleanup-incomplete flag. The primary detail is copied
before rollback; at most two account-cleanup failures are reported separately.
Raw exception text, stderr, account files/rows and credentials are never emitted.

Only the four fixed account tools receive an in-memory stderr pipe, drained
under the existing five-second deadline. At most 4 KiB is retained; exceeding
that cap stops the command with `diagnostic_limit`, preserving conservative
incomplete rollback semantics. A status observed before a cleanup kill may be
retained; a still-running command's original status remains null. A cleanup-induced
kill status is never substituted for it. The report still
has null stderr. A whole-message exact C-language match, consistent with its
numeric exit status, can classify a database lock/open/write failure. No path or
text capture enters the receipt. Other messages use advisory stock-shadow exit
categories or `unclassified_nonzero_exit`; unknown or additional text is discarded.
A signal remains a numeric negative wait status. Timeout/OS/cleanup failures
have their own codes, and cleanup cannot replace the captured primary cause.
Uncertain primary process cleanup forces `rollback_incomplete` even when guarded
rollback of tracked files/accounts succeeds.
These categories guide a subsequent precise read-only check, never an automatic
repair, retry, lock deletion or widened privilege.

[Ubuntu's Jammy package/source entry](https://packages.ubuntu.com/jammy/passwd)
and its [official source descriptor](https://archive.ubuntu.com/ubuntu/pool/main/s/shadow/shadow_4.8.1-2ubuntu2.2.dsc)
identify shadow 4.8.1. The reviewed upstream source and Ubuntu patch sets contain
no missing-PATH fatal check in groupadd/useradd; known cache helpers use absolute
paths. Missing PATH is therefore not a supported diagnosis of this incident.
The reported installed version matches; exact binary provenance is not proven
by a package-version string. The current-identity, no-PATH help diagnostic exits
before account locks in the reviewed source and proves only startup/option handling.

All new checks are synthetic subprocess/NSS/filesystem failures in the saved
development environment. No security account is created, no production command
is retried, and no grants, credentials or services change. A new exact attempt
requires reviewed host-state resolution, candidate hashes and fresh owner approval.

#### V3 fixed account arguments after the diagnostic attempt

At 05:02:16 UTC on 2026-10-03 the owner returned the v2 receipt with
`status=rollback_incomplete`, `failure.stage=create_user`, actual wait returncode
3, `reason=account_argument_rejected`, `stderr_status=unrecognized` and no
rollback failures. Group creation/readback succeeded; user creation failed before
installer-directory writes or the report. The guarded group deletion returned
successfully, but current account/group absence is not inferred from that alone.
The prior 04:18 readback predates this attempt. No automatic cleanup or retry is
authorized; v2's one approved diagnostic attempt was consumed.

The installer mistakenly used `-K CREATE_MAIL_SPOOL=no`. In the
[official Ubuntu shadow 4.8.1 source](https://archive.ubuntu.com/ubuntu/pool/main/s/shadow/shadow_4.8.1.orig.tar.xz),
`src/useradd.c`'s `case 'K'` calls `lib/getdef.c`'s `putdef_str` for login.defs
keys. `CREATE_MAIL_SPOOL` is absent from that table and is instead parsed from
`/etc/default/useradd`; rejection exits 3 before account locks/writes. The
[Ubuntu .2 patches](https://archive.ubuntu.com/ubuntu/pool/main/s/shadow/shadow_4.8.1-2ubuntu2.2.debian.tar.xz)
do not change these paths. `case 'r'` sets `rflg`, and `create_mail()` runs only
under `if (!rflg)`: retained `--system` suppresses the spool even if defaults say
yes. `--no-create-home` separately suppresses home creation. Exact installed
binary provenance remains unverified; the source proves this argv defect and
supports the receipt attribution.

V3 removes exactly the two tokens `-K`, `CREATE_MAIL_SPOOL=no`, retaining every
other argument, diagnostic field, bound, pin, privilege requirement, preflight,
rollback and unchanged reporter. No default configuration is modified. Before
any mutation its existing NSS checks reject either named user or group, and
its existing path checks reject installation-directory residue. A collision
returns `blocked`; it never adopts or removes existing state. Fresh current-state
preflight is automatic in the approved installer, not an additional manual
discovery round. Its manifest and approval remain disabled. Distinct v3 filenames
preserve both earlier packages, and execution needs one new exact owner approval.

Synthetic regressions explicitly reject the invalid -K key, require the source's
system-user no-spool option and all retained argv, and verify current user-only,
group-only or both collisions stop before installation or cleanup. They do not
execute account tools or qualify real-host behavior.

#### Owner-reported v3 host acceptance and next fixed-command proposal

Owner approval at 05:30:05 UTC (`Sentinel_f0a7bedf70a88191b12a95904caabd4d`,
request `Sentinel_d1e091c8fcd48191a819b73fb74b4332`) covered one exact v3 attempt.
At 05:39:17 UTC the parent forwarded the sanitized success summary from
`Sentinel_50dc9b53cff4819180a680dd5fe50416`; the report was observed at
05:38:28Z on 2026-10-03. It matches the frozen installation source
`effdf7362a82e4a7b1b22d1198abf0f786cd42be`, tree
`5309b55b32a0714b65af4030b14cc65b519400ba`: `installed_host_only`, target
`lhins-aj1j9uqu`, report UID/GID **998/998**, helper/routine SHA-256
`13d581e1267786686892eb89667334473622715cf587fd4f2770191d78c02f6e`, and an
`observed` report with schema `costflow.read_only_host_inventory.v2`.
Both TAT-created and grants-changed flags are false. No identity/result mismatch
is apparent in the supplied fields. The agent received a summary, not the full
receipt, tool-hash map or ten individual container records, and has no receipt
byte hash or independently authenticated host session. The existing JSON
template archives exactly those forwarded metadata with this provenance; no
missing records or raw receipt are reconstructed.

All ten known containers were reported running; auth, Kong, REST, pooler and DB
healthy. The one-second sample reports host CPU 36.591% across four CPUs and DB
CPU 100.72%; a container can consume more than one core-equivalent, and these
samples do not establish sustained load. Available memory was 1,774,362,624 bytes;
swap free was only **204,800 bytes (200 KiB)**. Root available space was
13,866,549,248 bytes (12.9 GiB), below the retained 15 GiB deployment floor.
No cleanup, tuning or capacity change follows from these observations.
Recovery metadata remains `not_supplied` and coverage unverified. The host
installation does not qualify deployment, backup, transfer or isolated restore.

This successful installer must not be rerun: its retained account/path collision
checks would block the now-existing installation. Both earlier failed packages
and the accepted v3 artifacts remain unchanged. Disabled repository candidates
bind the observed 998/998; subsequent owner screenshots below also bind owner
UIN `100049796149`, principal `100053394717` and CommandId `cmd-im4yg8hw`.
The actual host's approval state is not replaced by
the disabled repository template.

The historical bounded proposal was **save one command only**, through the owner's
existing administrator Tencent console/API Explorer, after fresh exact approval.
It needs no additional OrcaTerm installation. Use command name
`costflow-host-report-v2`, SHELL, parameters false as a candidate expectation,
root, cwd `/`, timeout 50,
and the already-reviewed fixed body. Its decoded UTF-8 content without trailing
newline remains SHA-256
`5d1e40859ed3c4bef70117c0a9925b59c13a79268f8cc64de4b32c86ba3e0320`.
`next_fixed_command_creation_proposal.create_input` contains the exact normal
API Base64 encoding and omits default parameters, COS output and tags. Saving
does not invoke it or bind it to an instance; later invocation and CAM resources
must enforce the exact target separately. Stop on a name collision, wrong account/host binding or
missing prerequisites; no command reuse/edit, agent installation/update, grant,
new key or production call is included. Read back the actual created CommandId
and decoded content/settings. The cloud browser's Tencent restriction remains
in force; this preparation does not bypass it.

The report is one limited capability of the intended PC-off operations
connection. On-demand reporting and separately scoped backup/recovery/deployment
remain the goal; hourly collection does not complete it. The next proposal is
the direct exact-command/exact-instance capability in Step 3 below. A future
no-argument `costflow_host_report()` client must construct only the reviewed
request, keep credentials inside the owner's existing secure cloud channel,
and return bounded sanitized JSON. It must not accept caller-selected fields.
These controls reduce mistakes; they do not make a holder of the raw credential
unable to call the underlying API with different allowed overrides.

Tencent's [CAM resource table](https://cloud.tencent.com/document/product/598/70026)
and [authorization examples](https://cloud.tencent.com/document/product/1340/56294)
support the command-plus-instance pattern and fixed-command denies. The
[InvokeCommand API](https://cloud.tencent.com/document/api/1340/52678) permits
execution-user/cwd/timeout/COS overrides. The risk table above states their
bounded effects and genuine residuals; absence of request-field CAM conditions
is disclosed rather than treated as a requirement to build a new service.

An optional **future alternative** is an owner-controlled native hourly
TAT schedule with **result-read permission only** for `costflow-dot-ops`.
[CreateInvoker](https://cloud.tencent.com/document/api/1340/61762) documents
SCHEDULE execution on Lighthouse. The disabled
`future_native_scheduled_read_only_route` fixes one actual saved command and
`lhins-aj1j9uqu`, root, hourly `0 * * * *`, no parameters or COS. Tencent's
[ScheduleSettings](https://cloud.tencent.com/document/api/1340/52687) parses
cron in Beijing time; this cadence is hourly in UTC too. This is a proposal,
not an authorized schedule. CreateInvoker has no documented initially-disabled
input: its creation must be approved as enabling recurring production execution.

Its separate proposed CAM addition allows only `tat:DescribeInvocationTasks`
on the exact command and instance; it explicitly denies InvokeCommand, RunCommand,
command/invoker edits and shell sessions. The caller cannot select execution
overrides or trigger extra runs because it receives no execution authority.
The owner retains schedule/command control. This offers hourly snapshots rather
than on-demand freshness, and avoids a new daemon, broker or paid service.
Existing-agent startup, scheduling/overlap/log retention/$0 behavior, exact task
resource isolation and a first scheduled accepted result still require review
and fresh exact approval. Reject truncated output (`Dropped != 0`), uploads,
wrong identities and stale/failed reports; never accept hourly output as fresh
release/deployment evidence. If resource-isolated reads cannot be verified,
do not attach that read grant. No native invoker or grant is created here.
The historical creation-only approval below **does not include** this alternative.

The completed command-saving handoff is the Library TXT
`costflow-tat-save-command-only-20261003.txt`. It provides the decoded readable
body and settings for the existing Lighthouse console: Shanghai → 自动化助手 →
命令列表 → 创建命令 → 确定. It stops at saving and returning the actual ID.
The console receives readable text; Base64 is only the API representation.
At that historical creation handoff, account UIN `100049796149` was
only a prior-context claim. Later owner console evidence below now binds it. Saving this command needs
no manually entered UIN; actual console/CAM account and principal evidence must
be bound before a later grant. No credential values are sought to establish it.

### Saved command evidence and the next small owner step

The owner saved `cmd-im4yg8hw`, named `costflow-host-report-v2`. The parent
visually inspected screenshots showing SHELL, root, cwd `/` and timeout 50
seconds. The first saved body contained a real newline after `45s` and was
rejected. After the owner's correction, the parent confirmed the complete
expected one-line body across its left/right views. The latest edit-dialog
image shows execution-record upload **off**. Its full visible dialog has no
parameter control: do not ask the owner to find one. The body has no parameter
placeholders. At that stage the parameter/default/COS API fields still needed
readback; the fresh 2026-10-03T10:11:39Z read now confirms them. The images
themselves are not API-byte verification or acceptance of an execution boundary. The parent
instructed the owner to cancel inspection without further edits or execution.
The template retains the exact Library evidence references under
`saved_command_owner_screenshot_evidence`; no screenshot files or credentials
are copied into Git.

The identity lookup is complete; do not ask the owner for another account
screen. At 2026-10-03 09:05:29 UTC the parent received and visually inspected
Library screenshot `libfile_104d4e6d93a4819198a587b8171f1dc7`. It shows username
`costflow-dot-ops`, numeric subaccount ID `100053394717` and programmatic access.
Its quick-login URL contains `/login/subAccount/100049796149` for that username,
binding owner UIN `100049796149` from visible console evidence rather than
reusing the earlier unverified number. This worker did not independently inspect
the image or authenticate those fields through an API. The visible existing
policies are `CostFlowDotOpsReadOnly` and `QcloudCollPasswordManageAccess`;
preserve both. Their names do not verify policy documents or all direct/group/
boundary effective permissions. No credential value is needed for this lookup.

### Completed command-settings read and retained scoped permission

`next_permission_proposal.command_settings_read_only_policy` records the approved exact
`tat:DescribeCommands` on
`qcs::tat:ap-shanghai:uin/100049796149:command/cmd-im4yg8hw`.
Tencent's [current CAM table](https://cloud.tencent.com/document/product/598/70026)
documents that resource-level read. This is a separately approved preparation
permission, **not** an addition hidden inside the later two-action execution
proposal, and it does not make the operations connection complete. The new
policy has only this single allow; it adds no invocation or other action and
no wildcard resource. It does not add denies that could override either
existing policy. The repository's separate `disabled_policy` and future
execution policies are never pasted or attached as this read-only addition.
Both existing policies remain; no account-wide TAT read or preset full/read-only
policy is proposed.

The exact copy-and-paste policy is:

```json
{
  "version": "2.0",
  "statement": [
    {
      "effect": "allow",
      "action": ["tat:DescribeCommands"],
      "resource": ["qcs::tat:ap-shanghai:uin/100049796149:command/cmd-im4yg8hw"]
    }
  ]
}
```

The owner approved exactly this single-command read addition at
2026-10-03 09:11:09 UTC, reply `批准` in
`Sentinel_33c78aac30fc81919c9707100ffae54d`, to the 09:06:04 request
`Sentinel_81e77b4745f88191b44cd59eefcd1d3a`. This does not approve execution,
new credentials or a network-setting change. **Do not create or associate the
policy again: the fresh task has successfully read the command.**
The earlier hold was superseded; the owner did not authorize automatic removal.
Keep this approved scoped permission for ongoing drift checks until the owner
revokes it or approves a different scope. This task makes no grant mutation.

The recovered existing route is [tencent_readonly.py](../scripts/tencent_readonly.py)
and its [client contract](TENCENT_READONLY_CLIENT.md), originally
`cloud/tencent-readonly-client-20261002` commit
`2410557bb27cd8c830d3c649872dc1201875e7a0`, tree
`0cc0dfbf5a5512edca964a37d7bcbdb36846b849`. Current client bytes match that
source exactly. It uses the owner's existing Personal environment keys
`TENCENTCLOUD_SECRET_ID` and `TENCENTCLOUD_SECRET_KEY` for normal TC3 provider
authentication; both key names are present in this saved environment. Presence
checks did not read values and do not prove current credentials valid. This is
the recovered credential channel, not GitHub secrets or a missing new account.
No new key or credential transfer is needed.

The current client pins `lighthouse.tencentcloudapi.com` and its three original
reads. An offline check of `payload_for("DescribeCommands")` returned
`ActionRejected`, with no SDK import, credential access or network request.
Its recovered SDK path also requires the optional common/Lighthouse 3.1.177
distributions, absent from the locked Python 3.13.7 and other inspected runtimes.
The existing [optional hash lock](../requirements/tencent-readonly-sdk.txt)
and isolated-runtime setup remain reusable; the locked app environment is not
changed. The separate fixed TAT reader and optional runtime described below
are now prepared offline. The retained Lighthouse client, its tests and its
hash lock are byte-identical to this task's starting commit
`9fdc10dc5e4ab4176362a8fd07cfeee8301e52ea`. Only the client source bytes are
asserted identical to the earlier recovered `2410557bb` commit above.
No callable Tencent/Vault connector is exposed here as an alternative.

The earlier unauthenticated HEAD probe returned proxy CONNECT403, endpoint
status000 and curl exit56, without reaching Tencent or using an action/header.
Hostname approval later arrived at `2026-10-03T09:23:17Z`, reference
`Sentinel_8795f586268481919cdcfc3c73a500b1`. The fresh Recovery task's successful
authenticated read now supersedes that old route blocker. This worker changed
no network/trust setting and made no live request. Do not ask the owner to
repeat the hostname, identity lookup or command-read approvals.

#### Fixed command-settings reader and optional runtime

[tencent_tat_readonly.py](../scripts/tencent_tat_readonly.py) accepts only the
default dry run, `--help`, or the exact `--live-read` flag. Dry run imports no
SDK and reads no environment values, credentials or network. It pins
`DescribeCommands`, `tat.tencentcloudapi.com`, `ap-shanghai`, API version
`2020-10-28`, and `{CommandIds:["cmd-im4yg8hw"], Limit:1, Offset:0}`. It has
no filters, parameter input, command selection, pagination, retry, regional
fallback, execution or mutation path. The inspected official SDK request
model has no `ContentEncoding` argument; response Content is Base64 decoded
internally with strict validation.

The signed POST is checked again at the final transport. TLS verification is
**enabled** and requires the existing fixed
`/etc/ssl/certs/ca-certificates.crt`: regular file, no symlink, no group/other
write permission; no caller-supplied CA, certifi fallback or `verify=False`.
This saved environment exposes that approved mounted bundle as UID65534,
mode0644; this preparation does not alter its ownership, content or trust.
The SDK retains its existing configured proxy; Requests cannot rediscover
netrc credentials. Every redirect status is rejected at the adapter before
Requests can prepare a redirect or consume its body. Decompressed response
bytes are bounded to 65,536 before SDK JSON/model parsing, including chunked
responses, and the response is closed on acceptance or rejection. The decoded
command has a separate 4,096-byte ceiling. The 25-second timeout bounds each
connect/read operation, **not total wall time**; the eventual approved live
entry should additionally use the existing `/usr/bin/timeout` with a fixed
60-second process bound. No live entry is run now.

Only exact returned command identity/count is accepted. Output contains the
fixed command ID, expected body hash only when bytes match, booleans and
closed match/empty/nonempty/unverified setting statuses. It never prints
Content, default parameter values, command descriptions, output COS URLs,
observed drift hashes, signed headers, raw responses or exception text. The
SDK's omitted/null fields remain **unverified**, including parameter and COS
fields; these cannot satisfy `settings_accepted`. A read can succeed while
settings fail acceptance, in which case the CLI returns failure. This read
does not establish safe Invoke overrides, host coverage or persistent access.

`next_permission_proposal.command_settings_read_activation` stays disabled.
Before any SDK import or credential value access, the live path requires the
exact pinned owner/principal/instance/command, canonical read-policy hash,
network approval, actual grant association and two nonsecret confirmation
references. Operator evidence flags cannot enforce policy against a caller
who edits the repository; actual CAM and environment egress remain authority
boundaries. This gate deliberately does not require command settings that
only this first read can establish. All execution activation remains separate.

[tencent-tat-readonly-sdk.txt](../requirements/tencent-tat-readonly-sdk.txt)
extends the existing seven-distribution optional lock with the official TAT
3.1.106 wheel, SHA-256
`5281ed2c64e8aaa72e1a58aeb91d91f04171332c509edf21da0f8c2978d63797`.
Its common `>=3.1.106,<4` dependency accepts retained common3.1.177. A new
Python3.13.7 runtime was prepared at
`/tmp/costflow-tat-read-runtime-fYKzUd/venv`: all eight hash-bound wheels were
downloaded from official PyPI, then installed offline with
`--require-hashes --only-binary=:all: --no-index`. Installation and tests
removed both Tencent credential variables. The application venv and Python
pins were preserved. This optional directory is temporary task output, not
an installed persistent connection; recreate it in a new approved isolated
path using the committed lock when needed. Never update the app lock or reuse
an occupied runtime path.

Offline verification uses synthetic credentials and mocked adapters only:

```sh
env -u TENCENTCLOUD_SECRET_ID -u TENCENTCLOUD_SECRET_KEY \
  /tmp/costflow-tat-read-runtime-fYKzUd/venv/bin/python -m unittest discover \
  -s tests -p 'test_tencent*readonly_client.py' -v
env -u TENCENTCLOUD_SECRET_ID -u TENCENTCLOUD_SECRET_KEY \
  /tmp/costflow-tat-read-runtime-fYKzUd/venv/bin/python -I \
  scripts/tencent_tat_readonly.py
```

All 48 Lighthouse/TAT contracts passed with the actual pinned SDKs; no SDK
tests skipped. In the unchanged app runtime without optional SDKs, the new
reader's 17 core contracts pass and its five SDK contracts explicitly skip;
missing/mismatched SDKs still fail before credential access. The retained
Lighthouse suite imports its repository package
and therefore uses the first command without `-I`; the standalone reader
supports `-I` through a literal neighboring helper import. The optional
runtime supports request signing/serialization/deserialization tests, not a
live authentication or production-equivalent security acceptance. No
credential values, authenticated Tencent request, grant, network change,
server operation or CI trigger was performed by this worker.

The later isolated fixture correction passes all **176 retained host-report
and installer tests** on locked Python3.13.7, with independent reproduction.
The `approved_preflight` fixture now mocks only the fixed Docker configuration
directory and delegates unrelated `Path.stat`/`iterdir` calls, including the
Python3.13 `follow_symlinks` argument. Its template check asserts the exact
saved command, owner, principal, instance and region instead of historical
unresolved null IDs. Disabled-policy and host-rejection assertions remain.
This resolves test-fixture debt, not a production/helper bug: accepted V3
helper/installer bytes and the reviewed TAT reader remain unchanged from
`098283b459d1af6398f4c5c3a599226631bd789e`. No installed-file modification or
live production/security acceptance follows from these synthetic checks.

### Current readback acceptance and next capability

Fresh task `01a1012d-4ad2-7008-a73f-5dae611d601c` authenticated
`DescribeCommands` successfully at `2026-10-03T10:11:39Z`, RequestId
`580e30c1-640a-497c-bed6-108510e06dd9`. The parent reports exact body hash
`5d1e40859ed3c4bef70117c0a9925b59c13a79268f8cc64de4b32c86ba3e0320`,
name `costflow-host-report-v2`, SHELL, root, `/`, timeout50, parameters false,
both defaults empty and both COS fields empty. TLS was enabled; redirects,
retries and invocation were absent. These are forwarded authenticated-result
facts, not this worker's own API receipt. No raw content/default values/URLs
are archived. Retain the already-approved exact `DescribeCommands` grant;
neither lack of negative tests nor completed readback authorizes its removal.
The repository's read and execution activation flags stay disabled; they are
not a representation of the fresh task's actual permission state.

The owner has approved the exact two-action capability in Step 3 and reports
association. Do not repeat that approval or recreate the policy. The
command body/settings prerequisite is resolved. Existing host/agent startup
trust, inability of CAM resource scoping to prevent COS/rate overrides, and
unobserved total-effective-policy isolation are disclosed in the risk table;
they are not a demand for another service, new credential or indefinite probes.
The later explicit report approval supplies first-report authority; this worker
still remains offline and the designated fresh worker waits for reviewed code.

Later operation-specific, no-argument commands can reuse the report's fixed
paths, cleared environment, privilege drop and bounded output design, each
bound to its own reviewed manifest and separately approved authority. The
current command remains report-only; the helper cannot control agent startup
or optional uploads.

| Next operation | Bounded preparation and separate approval |
|---|---|
| Backup/capture and transfer | First verify existing completed backup coverage and OneDrive/server/provider copies. Bind the exact database fingerprint, all databases/global roles, attachments/config/decryption custody, private destination, byte/traffic budget and capture window. Prefer verified existing backup bytes; additional capture extends the existing backup path. Do not blindly call `admin_service/backup.sh`: it accepts environment paths and deletes retention files. A reviewed fixed adapter must not expose those choices or inherit unrelated retention actions. Return sanitized completion/checksum metadata only; backup bytes stay in the approved private channel, never TAT output, Git or CI. |
| Isolated recovery | Reuse `staging_restore_binding.py`, `phase9_local_dump_restore.py` and the retained application/business restore gates on the approved existing nonproduction cloud target, bound to private checksummed inputs and approved image/source. Preserve ownership/ACL/global roles and required auth extensions. No restore stack on production; no additional purchased service. |
| Release deployment/rollback | Reuse `production_deploy_gate.py` and the existing deployment/release-binding code in a release-specific fixed helper with frozen image/Compose/migration/source and rollback identities. Verify accepted backup, fresh resource evidence and the exact mutation list before applying. The last 12.9 GiB free sample fails the 15 GiB deployment floor; any cleanup requires its own literal approved manifest. Grant only that operation's command for the approved window and revoke it afterward unless continuing authority is explicitly approved. |

These helpers, any grants and the production operations are later work requiring
exact approval. No arbitrary shell, general sudo/Docker membership or blanket
execution grant is proposed. Optional scheduled reports do not replace this path.

Historical creation-only approval draft; the owner has now saved and corrected
`cmd-im4yg8hw`. Do not repeat creation or modification from this draft:

> Approve saving one new `costflow-host-report-v2` command in Shanghai with the
> exact reviewed body/hash and settings above, using my existing administrator
> console, then reading back its actual ID and settings? This saves the command
> only; invocation, agent changes, policy attachment, credential handoff and
> persistent access require their own later exact approval.

### Historical owner-console command creation, outside this package

The historical creation step required successful host acceptance, existing owner
account, fixed name availability, online agent/instance/VPC and owner authorization
to create `costflow-host-report-v2`: SHELL, parameters false as a candidate expectation, Username root,
cwd `/`, timeout 50, no COS/default parameters; exact body/hash above. Read back
actual CommandId/content/settings. CreateCommand is owner operation-level
resource `*`; never grant it to the developer, reuse an existing command or
invent an ID. No TAT call, creation, invocation or grant is included in Step 2.
The current command readback is accepted above; Step 3 discloses the
remaining startup/COS/rate trust assumptions. Use only separately approved
existing isolated resources for any additional real rehearsal. Do not add a broker, test server or unsafe production hook/COS probe.

### Step 3 — one owner decision for exact report invocation and result read

**Owner approved and association owner-reported; adapter source disabled.** The
approved addition is one policy named
`CostFlowDotOpsFixedHostReport` to existing `costflow-dot-ops`, user ID
`100053394717`, owner UIN `100049796149`, in Shanghai. Keep the existing three
Lighthouse reads, both original policy associations and the approved
`CostFlowDotOpsFixedCommandReadOnly` association. No new key, preset TAT policy,
shell, SSH, database, schedule, command update or production deployment is part
of this decision. The exact JSON is the template's
`proposed_policy_for_owner_review_only`:

```json
{
  "version": "2.0",
  "statement": [
    {
      "effect": "allow",
      "action": ["tat:InvokeCommand", "tat:DescribeInvocationTasks"],
      "resource": [
        "qcs::tat:ap-shanghai:uin/100049796149:command/cmd-im4yg8hw",
        "qcs::lighthouse:ap-shanghai:uin/100049796149:instance/lhins-aj1j9uqu"
      ]
    },
    {
      "effect": "deny",
      "action": ["tat:CreateCommand", "tat:ModifyCommand", "tat:RunCommand"],
      "resource": ["*"]
    }
  ]
}
```

The deny follows Tencent's documented fixed-command example. It adds no allow
for deletion, invokers, sessions or other APIs. Review actual existing policy
documents and associations if available, without changing them or retrieving
unrelated content. An observed broad pre-existing grant must be reported, not
silently removed or mistaken for authority from this proposal. If the exact
scoped policy is rejected, stop; do not broaden resources/actions.

The approved request is exactly:

```json
{"CommandId":"cmd-im4yg8hw","InstanceIds":["lhins-aj1j9uqu"]}
```

There are no parameters, executable content or user/cwd/timeout/COS overrides.
Verified saved settings therefore supply root, `/` and 50 seconds. Immediately
before submitting, use the retained exact-command read to verify unchanged
body/settings. Submit **once**, with no automatic invocation retry: a transport
failure may occur after Tencent accepted the request. Do not resubmit blindly.
No invocation/task ID is invented; use only the actual returned InvocationId.

Result retrieval uses only `DescribeInvocationTasks`, with all three exact
filters `command-id`, `instance-id`, `invocation-id`, each with one value;
`Limit=1`, `Offset=0`, `HideOutput=false`. Do not combine Filters with
InvocationTaskIds or add DescribeInvocations/DescribeInstances. A future client
may poll at most 12 times over 90 seconds, with no request retries and a fixed
process deadline. Zero tasks is pending; more than one or wrong identities is
failure. This client bounds waiting, not remote cancellation. No CancelInvocation
grant is requested. Preserve the actual InvocationId on an ambiguous timeout
and arrange an exact follow-up under existing report authority instead of
another invocation. Calls remain single-flight, on demand and at most one
invocation/hour; no cron, TAT invoker or CI trigger is added.

For the first report, acceptance requires all of the following:

- Matching command, instance, returned invocation and one task identity, and
  unchanged recorded command body/root/cwd/timeout/no parameters/no COS.
- `TaskStatus=SUCCESS`, exit0, `Dropped=0`, no output URL/upload indicator or
  COS error, and no unexpected records. Native public agent output has a
  24KiB reporting ceiling; helper64KiB alone does not prove no truncation.
- Strict bounded Base64/JSON decoding of one closed `costflow.read_only_host_inventory.v2`
  report, expected instance, helper hash
  `13d581e1267786686892eb89667334473622715cf587fd4f2770191d78c02f6e`,
  fresh timestamp and the ten fixed container names. Reject extra profile text,
  unknown fields, raw errors and secret/business/backup data. Do not print raw
  CommandDocument, provider ErrorInfo, output URL or rejected output.

An accepted first report establishes this limited execution/readback path,
not a full hostile-caller boundary, full effective-policy isolation, installed
agent-source match, backup or recovery. Record those limits. Exact CAM resources
support restricting command/instance; client filters do not promise that a
raw credential cannot read historical results of this same report. Do not
retrieve another command's output or execute another resource for denial tests:
the inspected Invoke API has no dry-run. No negative live probes are required
in this approval bundle.

If the first report fails, stop automated reporting and keep the failure
sanitized; do not widen permission, reinstall, retry invocation or silently
revoke any existing grant. The owner can detach only the new report policy
if a concrete scope/startup/upload/drift issue appears. Existing approved reads
remain until owner-directed revocation. After a successful first report,
retain this exact report policy for the same bounded on-demand use; no repeated
manual add/remove or owner login is required for each routine report.

The owner approved this one decision; retain its wording as scope evidence,
not a request to repeat approval:

> 批准给现有 `costflow-dot-ops` 增加上述两项权限，仅用于
> `cmd-im4yg8hw` 在 `lhins-aj1j9uqu` 的固定只读报告，并先执行一次及读取结果；
> 成功后保留这项权限，供云端按需使用（一次只运行一份、每小时最多一次）。
> 保留已批准的命令读取权限和原有策略，不创建密钥、服务或 COS 副本。
> 我接受上表说明的现有代理/启动脚本信任，以及 CAM 无法限制 COS 覆盖和
> 恶意重复调用的剩余风险；这些风险并不等于获得任意命令或数据库权限。
> 若首份报告失败，停止调用并报告，不自动扩大或撤销权限。

The owner reports completing this CAM sequence; do not repeat it:

1. 「访问管理 → 策略 → 新建自定义策略 → 按策略语法创建」；需要模板时选「空白模板」。
2. 名称填 `CostFlowDotOpsFixedHostReport`，只粘贴上面的 JSON 并保存。
   同名已存在时先只读比对，不覆盖、不新建重复策略。
3. 点「关联用户/用户组」，只选择 `costflow-dot-ops`（ID `100053394717`），确认。
4. 保留原有两条策略及 `CostFlowDotOpsFixedCommandReadOnly`，不选择其他用户/策略，
   不创建密钥，也不在自动化助手手动点执行；返回新增关联的非敏感确认。

Tencent's [syntax guide](https://www.tencentcloud.com/document/product/598/58328)
and [association guide](https://www.tencentcloud.com/document/product/598/10602)
document these UI steps. Credential access stays in the existing owner-entered
Personal secure cloud channel; no key is copied to GitHub, chat or CI. This
preparation does not change the live grant or run a report. The fixed adapter
and closed result validator below were reviewed before the designated fresh
worker's accepted first report; no general-purpose TAT runner is needed.

### Fixed adapter and designated live handoff

#### First-report acceptance archive

The parent forwarded the fresh worker's sanitized acceptance summary; this
worker did not receive or inspect the raw provider response or full host report.
The receipt contains approved operational bindings only, with no credentials,
environment values, business records, dumps or backup bytes.

| Receipt field | Accepted value |
| --- | --- |
| Executor task | `01a1012d-4ad2-7008-a73f-5dae611d601c` |
| Exact command / instance | `cmd-im4yg8hw` / `lhins-aj1j9uqu` |
| Invoke count and time | Exactly one; `2026-10-03T11:03:25Z` |
| Invocation / task | `inv-t9eu1wgpw8` / `invt-t9eu1wgpw9` |
| Invoke RequestId | `707c49e0-a92c-4c24-aee5-6e2695ae5207` |
| Report observation time | `2026-10-03T11:03:29Z`; validation-completion and forwarding times were not supplied |
| Acceptance | `SUCCESS`, exit0, `Dropped=0`, one closed JSON report, exact body/settings and helper SHA, no upload indicator; TLS on |
| Container observation | All ten fixed containers running; this summary does not qualify application health |
| Recovery metadata | `not_supplied`; backup coverage remains unverified |
| Earliest next explicit invocation | `2026-10-03T12:03:25Z`, subject to the current authoritative ledger and all other checks; this is not a schedule |

The accepted body SHA remains
`5d1e40859ed3c4bef70117c0a9925b59c13a79268f8cc64de4b32c86ba3e0320`;
helper SHA remains
`13d581e1267786686892eb89667334473622715cf587fd4f2770191d78c02f6e`.
The fresh executor preserves `/workspace/.costflow-ops`. There is no second
invocation, automatic retry, schedule, grant mutation or recovery qualification
in this archival change. Keep the existing approved report and command-read
grants for the same bounded on-demand use; no repeat owner login is needed.

#### Executor persistence and successor handoff

The hourly limit and nonconcurrent execution are approved operating limits.
The implementation enforces them only for processes sharing the designated
executor's lock and ledger. CAM does not impose a distributed hourly limit, and
another environment with a new directory could initialize a fresh ledger.
Therefore a new task or AI must never activate a new executor merely because
the source, credential or acceptance receipt is available.

The October3 operating instruction was to route successor report requests
through that fresh worker pending continuity. The [current provenance correction](#current-report-provenance-and-continuity--2026-10-06)
supersedes that routing: the old worker has stopped, D's October5 call is
historical and no current executor is designated. Keep activation disabled and
stop new reports until the parent resolves actual continuity and designation;
do not run a connectivity invocation. For any future accepted same-executor
continuation, the designated worker must verify
the original private state directory, permanent lock and durable ledger still
exist with their required ownership/modes, and read the latest actual attempt
state while holding the same lock. Confirm actual IDs, submission time and
terminal/blocked status before any call. This archived receipt is evidence,
never a replacement ledger or a reason to clear a pending/blocked attempt.

Moving execution to a different saved environment requires a coordinated
handoff before activation: designate one successor, stop old-executor
submissions and confirm no live caller, preserve the exact latest ledger
through an approved private state-transfer channel, and verify its readback,
ownership, file safety, durability and clock continuity at the successor. The
old executor must remain disabled before the successor begins using its local
lock. Advisory lock files do not coordinate two machines. No state transfer,
lock replacement or executor-binding change is performed by this archive;
the current adapter still pins the designated task identity. Any successor
binding/source change must be reviewed before use.

Never delete/recreate the state directory, initialize a clean successor ledger,
seed it from Git timestamps/IDs, copy activated configuration, or treat the
hour's expiry as permission to resolve an ambiguous submission. Keep the live
ledger outside Git and CI artifacts; a repository copy would fork and stale
the operating state. If continuity, quiescence or latest-attempt identity is
unconfirmed, stop submissions and retain the existing executor. Resolve an
unresolved attempt through the approved exact readback or authoritative
owner/provider evidence, with no automatic reset or invocation retry. This
handoff procedure records operating obligations, not universal distributed
enforcement or a full hostile-caller security boundary.

#### Retained adapter contract

[tencent_tat_report.py](../scripts/tencent_tat_report.py) is a separate fixed
client reusing the unchanged settings reader's pinned SDK, existing-CA checks,
64KiB decompressed response bound, quiet diagnostic handling and closed
command-settings validator. It never widens the original three-action
Lighthouse client or the one-action TAT reader. Default/import/`--help` read no
credential values, import no SDK, open no network and write no state. The only
live form is exactly `--live-report`; there are no caller paths, IDs, parameters
or overrides. The source `fixed_adapter_activation` stays disabled even though
owner approval and association evidence are archived separately.

After its receipt gate, the client holds a permanent nonblocking lock in
`/workspace/.costflow-ops/host-report.lock` throughout settings read, dispatch,
polling and validation. A separate bounded owner-only0600/nonsymlink/single-link
ledger `host-report.state.json` records one attempt **durably before dispatch**.
Only a genuinely new directory created by the client initializes those files;
missing either file or both in an established directory fails without recreation.
Failed fsync/write prevents submission. Known unfinished invocations can only
resume the same exact filtered result read; unknown/malformed Invoke responses
leave an unresolved reservation and forbid another submission, even after one
hour. Terminal validation failures block subsequent calls. No automatic reset,
retry, file removal or state recreation is provided. Successful terminal
readback permits another explicit report only after 3600 seconds; clock rollback
or malformed state blocks. The lock and ledger coordinate only processes sharing
this one designated saved environment, not raw credentials or other Recovery
environments. Confirm persistent-state continuity before activation; never start
each turn with a new ledger or copy an activated configuration into a fresh
environment. Exceptional unresolved state needs authoritative owner/provider
resolution, not a guessed ID, broad list query or automatic resubmission.

Every submitted request is checked again at the signed transport: exact
endpoint/version/region/action/payload, TLS on with existing fixed CA, redirects
rejected before body/netrc processing, no SDK/HTTP retries, at most one command
read, one invocation and 12 exact polls. One90-second SIGALRM and independent
monotonic checks bound the full live process; a fixed outer `/usr/bin/timeout`
with95 seconds plus2-second kill grace provides the final process bound.
This does not cancel remote work; unresolved ledger state survives local exit.
The decoded task output ceiling is24KiB (encoded ceiling32768 bytes).
Only the helper's compact ASCII JSON plus one newline is accepted; duplicate
keys, profile text, extra fields, NaN/Infinity, wrong types/IDs/body/settings,
truncation, failed status and upload indicators are rejected without logging
their values. Valid unhealthy/stopped container states remain observations,
not application-health acceptance. Current recovery metadata is exactly
`not_supplied`/coveragefalse; publishing metadata remains separately approved.

The parent historically designated **fresh Recovery task
`01a1012d-4ad2-7008-a73f-5dae611d601c`** for the accepted October3 first report.
This does not establish its current authority: it has stopped new reports;
the October5 D report has the separate bounded provenance recorded above and
no formal handoff has been located. Current reports and activation remain
stopped pending explicit designation and actual continuity. For a future
separately instructed accepted use, give the designated worker the published
canonical adapter SHA/tree and review/check results; it must fetch/verify that
immutable source, preserve Python3.13.7 and the locked app environment, and use
the existing separately hash-locked optional SDK runtime. No new secret,
GitHub credential, trust change or policy mutation is needed. It locally records
the already-received owner, association and authenticated-route references plus
designated-state continuity in the inert gate; these flags are operating
evidence, not a security boundary or another owner decision. Published source
remains disabled. Bind the actual absolute runtime/script paths and run the
single approved live entry under the outer timeout; retain only sanitized
accepted report/error, known invocation/task IDs and request ID. On ambiguity
or failed acceptance, preserve ledger state and stop. Backup bytes, raw provider
objects/errors/URLs and credentials never enter Git, CI logs/artifacts or output.

Offline checks use only synthetic credentials/responses and temporary state:

```sh
env -u TENCENTCLOUD_SECRET_ID -u TENCENTCLOUD_SECRET_KEY \
  /tmp/costflow-tat-read-runtime-fYKzUd/venv/bin/python -m unittest discover \
  -s tests -p 'test_tencent*.py'
env -u TENCENTCLOUD_SECRET_ID -u TENCENTCLOUD_SECRET_KEY \
  /workspace/CostFlow-Recovery-venv/bin/python -I scripts/tencent_tat_report.py
```

The first command exercises actual pinned SDK signing/transport only through
mocked adapters; it never connects to Tencent. Test-owned state is temporary;
the designated live state directory is not initialized by these checks.
Final offline validation passes **77 Tencent client contracts** with all pinned
SDK cases enabled (29 new adapter contracts plus48 retained reader contracts).
The unchanged application runtime passes199 host/installer/adapter tests, with
six optional-SDK adapter cases explicitly skipped. Ruff, source preservation,
disabled-policy/receipt gates, bounds and AST/compile checks pass. Linux-only
adapter tests skip before importing POSIX-only code on other platforms; this
does not qualify Windows behavior. No authenticated call or live-state directory
is created by these checks.

### Separate upcoming owner decisions

1. **Private backup destination and transfer:** later propose one concrete
   existing private recovery destination and isolated nonproduction target,
   measured quota/traffic headroom, exact artifacts/bytes, capture window,
   encryption custody and retention/cleanup. The owner chooses whether those
   private data may be copied there. No dump/file/credential capture or transfer
   is included in Steps 1–3. Use the existing backup and restore code; no new
   storage or services. Actual bytes never enter Git/CI logs/artifacts or TAT
   output/COS overrides. Private source/destination checksum readback precedes
   restore acceptance.
2. **Signing-secret custody:** later propose the existing signing identity,
   exact authorized cloud signer/job and secure handoff/custody method for a
   specific release. The owner decides whether to authorize that use. Existing
   public certificate/signer fingerprints and tool compatibility are discoverable
   facts; private key/PFX/password entry is owner secure handoff, not a setup
   question or a permission implied by this server connection. No key export,
   certificate trust import, signing execution or replacement credential here.

Production deployment/cutover is another release-specific approval. Neither
upcoming decision is a prerequisite form field for the initial read-only check.

## Isolated recovery using the retained code

After the separate private recovery request is concrete and approved, obtain the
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

Only an ordinary preparation branch may be published after
independent review. At the inspected source, all push workflows restrict named
branches (main/master or exact activation branches); the follow-up `prep/server-ops-handoff-20261003` matches none.
The receipt/installation-review branch `prep/server-ops-install-review-20261003`
also matches none of the nine checked-in push workflow filters at this source.
The new `prep/server-ops-conditional-install-20261003` also matches none.
The v3 repair branch `prep/server-ops-v3-20261003` also matches none at this source.
The receipt/proposal branch `prep/server-ops-host-accepted-20261003` also matches none.
The reviewed `prep/server-ops-invocation-proposal-20261003` also matches none;
that proposal changed only this runbook and disabled template, with no workflow edits.
The adapter branch `prep/server-ops-fixed-report-client-20261003` also matches
none; it adds only the fixed adapter/tests and updates this runbook/inert template.
The acceptance branch `prep/server-ops-report-acceptance-20261003` changes only
this runbook and inert template metadata and also matches none.
Do not open a PR: existing PR CI would run. Recheck remote workflow triggers
before publication; unknown external integrations are not claimed enumerated.
Integration, Windows and fresh-cluster files remain owned by other workers.

Focused tests run under the existing locked Python 3.13.7 and mock every process,
identity change and production input. They cover isolated startup, root-owned
fixed paths/hashes, disabled/unknown approvals, cleared env/cwd, command/output/
time bounds, all-ID/group/capability drop, no child after drop, closed image/health
output, metadata binding/age/unknown fields and no partial/secret errors. They
also parse the candidate as Python 3.10 source. Installer tests use synthetic
NSS/process inputs and temporary files only, with no ownership or OS account
changes; they cover before-mutation failure, no overwrite, partial-write
tracking, ID/group exclusion, disabled-to-enabled approval and uncertain cleanup. Local tests do not qualify the
actual Ubuntu interpreter, Docker templates, TAT launcher, CAM behavior,
production backup, transfer, restore, Windows or full product gate. No full gate
or real security/recovery rehearsal is authorized by this preparation.

## Verified official references (2026-10-03)

- [Owner-console TAT quick start](https://cloud.tencent.com/document/product/1340/50821):
  existing administrator console execution channel; actual agent/VPC status still needs readback.
- [RunCommand](https://cloud.tencent.com/document/api/1340/52676):
  supports Lighthouse, no-save temporary execution and fixed execution/output settings;
  no such action is granted to the existing three-action identity here.
- [CreateCommand](https://cloud.tencent.com/document/api/1340/52684): fixed
  SHELL/parameter/user/cwd/timeout/output settings, Base64 transport of Content
  and actual returned CommandId; creating a command does not execute it.
- [DeleteCommand](https://cloud.tencent.com/document/api/1340/52683): exact-ID
  owner rollback only; an executing/associated command can refuse deletion,
  which does not authorize broad cleanup or new execution controls.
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
- [DescribeCommands](https://cloud.tencent.com/document/api/1340/52681):
  official request link embedded in the hash-verified TAT SDK; exact CommandIds,
  Limit and Offset verified against its installed model (the web fetch timed out).
- [Official TAT 3.1.106 PyPI metadata](https://pypi.org/pypi/tencentcloud-sdk-python-tat/3.1.106/json):
  version-specific wheel hash and compatible common dependency; wheel model/client
  inspected offline for DescribeCommands and Command response fields.
- [DescribeInvocationTasks](https://cloud.tencent.com/document/api/1340/52680):
  invocation/command/instance filters, hidden-output default and task result.
- [Tencent public agent startup](https://github.com/Tencent/tat-agent/blob/3c448fe41fa502d0d3294181d37018380235c6be/src/executor/unix.rs)
  and [task/output handling](https://github.com/Tencent/tat-agent/blob/3c448fe41fa502d0d3294181d37018380235c6be/src/executor/task.rs):
  pinned reference revision, profiles before fixed body, separate COS handling
  and 24KiB native reporting ceiling; installed agent match is unverified.
- [TAT COS instance-role configuration](https://cloud.tencent.com/document/product/1340/83718):
  upload may depend on separate role permissions; none are added by this proposal.

- [Linux memfd_create/sealing manual](https://man7.org/linux/man-pages/man2/memfd_create.2.html):
  anonymous memory, descriptor execution/inheritance and verified immutable seals.
