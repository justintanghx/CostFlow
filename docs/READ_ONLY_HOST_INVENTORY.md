# Server operations connection preparation

Prepared from `justintanghx/CostFlow` integration commit
`d9098f39bfea8bb916124c33cff1c2b5cf06080a`, tree
`6568c90afd373315abcfa48ede656534a3696234`. The streamlined follow-up is based on
integration `1f566bdc519cc83c8baaf4dc5a617d3b9395ea47`, tree
`c0ed7c05cb0852ad83c633a94ccddc0c31d02e39`; it leaves report code unchanged.
The installation review follows preparation commit
`fe0c3d4d422531411d9a74f778fa059d8a20b02e`, tree
`1fc191c101b379c5c442bf8d9d53a8a1107d8463`, and also leaves report code unchanged.
This is the single runbook for the connection, missing recovery facts and
staged action-time approvals. The preserved
`e7a82530ea6c2cbd1a886192da50636cb5bc23d9` checkout and locked Python 3.13.7
environment remain separate. Repository `AGENTS.md`, cloud development,
server-reference and storage instructions were reviewed; this source has no
`.agents/skills` directory and the workspace `.agents` directory is empty.

**Preparation only; installation and activation are blocked.** This agent has
not read, printed or used credentials, opened a Tencent service API,
TAT/SSH/OS/DB connection, or performed helper installation,
account/policy/permission, certificate trust, network change, backup transfer,
CI, purchase or a production operation. The owner separately reports executing
the reviewed read-only bootstrap in their existing OrcaTerm session; its
nonsecret receipt is recorded below. That execution authorizes no installation
or later invocation. The existing Personal Vault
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
`enabled=false`, `execution_supported=false`, $0 incremental spend, unresolved
owner UIN/principal/CommandId and disabled host approval. Its `disabled_policy`
denies all TAT. Nothing attaches it to the existing read-only identity. Its
separate proposed policy is for review only; filling placeholders does not
activate or authorize anything. No command ID is invented.

The candidate command bytes are:

```sh
exec /usr/bin/env -i LANG=C LC_ALL=C /usr/bin/timeout --signal=TERM --kill-after=2s 45s /usr/bin/python3.10 -I -S -B /usr/local/libexec/costflow/host-inventory.py
```

After approval the operator would create one fixed SHELL command, parameters disabled,
Username `root`, cwd `/`, timeout 50 seconds, no COS output settings. Root is
needed solely for the bounded metadata portion; no unrestricted sudo, shell,
Docker-group/socket membership, SSH or DB access is granted to the developer.
The developer cannot install, update or choose the helper or report identity.
An owner-created command must be treated as immutable: owner administrators
can technically modify it, so any byte/hash/prerequisite change requires a new
review/ID and revocation of the old grant.

The proposed addition to the existing `costflow-dot-ops` identity has exactly `tat:InvokeCommand` and
`tat:DescribeInvocationTasks` against both the exact command resource and
`qcs::lighthouse:ap-shanghai:uin/<OWNER_UIN>:instance/lhins-aj1j9uqu`.
There is no wildcard allow. Explicit deny covers command creation/modification,
RunCommand, deletion/cloning, invoker creation/modification/enabling and shell
sessions; other APIs are not granted. The authorized operator must verify the resolved
`costflow-dot-ops` principal's **total effective** policies and resource checks; an example policy
alone does not prove exclusion of broader attached grants. Do not broaden
resources if a scoped request fails. No account-wide TAT read policy is needed.
Operator acceptance must test both-resource enforcement: allow only the exact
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

The authorized operator must establish a trusted TAT pre-exec boundary: neither changed
Username/cwd nor user-writable shell profiles, `BASH_ENV`, `ENV`, `LD_*`, Python
hooks, current-directory imports or descriptor handling may execute code before
the fixed helper. `env -i` and in-Python checks run too late to repair pre-exec
loader/shell hooks. Non-root launch must fail before Docker; root launch must
use trusted startup. Shorter TAT timeout may safely terminate; a longer one must
not defeat the independent hard bound. Uninterruptible kernel I/O has no
userspace termination guarantee.

COS override happens in the TAT agent, outside this helper. Sanitized JSON does
not prevent unwanted output copies, COS fees or repeated-invocation load. Do not
grant raw TAT access until the operator verifies enforceable controls over
startup, output upload, invocation rate/concurrency and $0 spend. If direct CAM
cannot enforce them, keep the raw credential in owner custody and use an
already-operated trusted mediation boundary that fixes/rejects request fields;
its implementation and exact scope require separate review. A client that
voluntarily omits fields is not such a boundary. No new paid broker/service is
proposed or provisioned. If no suitable existing boundary is available, persistent
TAT access remains blocked and the owner may perform a separately approved fixed
capture. Minimal future logins is a goal, not a claim that access already works.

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

### Step 2 — exact helper installation and fixed-command creation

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
sudo/socket access. Account IDs and CommandId remain null until approved
creation and actual readback. The repo's host approval remains disabled even
though its source/Python/Docker hashes can now be pinned.

#### One remaining read-only prerequisite bundle

Do not repeat the completed bootstrap just to recover its hashes. The following
facts were not in its JSON and remain unverified. Prepare **one** bounded,
fixed-path/no-argument read-only check for the existing owner terminal, plus
read-only checks in their existing Tencent administrator console. Approve the
exact reviewed check bytes before running it; the table and null manifest fields
are scope, not an executable payload or new authority. Return fixed booleans,
hashes and byte counters only, not configuration contents, environment values,
account password fields or raw exception/agent output.

| Check | Exact missing fact / stop condition |
| --- | --- |
| Host selection and startup | Confirm the existing terminal belongs to the selected instance and has existing approved administrator authority. Verify trusted owner launcher before Python starts; the prior Python process cannot prove pre-exec loader/shell safety. Recheck the four known binary pins immediately before mutation and stop on drift. |
| Installation parents | Existing `/usr/local`, `/etc` and their ancestors must be root-owned, nonsymlink and not group/world writable. `/usr/local/libexec` is either trusted existing or absent; only the absent case creates that explicit parent. Absence of leaf paths did not validate these ancestors. Recheck leaf/account-name absence; do not overwrite or repurpose collisions. |
| OS and Python runtime | Trusted `/usr/lib/os-release` establishes Ubuntu 22.04 without publishing its contents. Under `-I -S -B`, allow only `/usr/lib/python310.zip`, `/usr/lib/python3.10`, `/usr/lib/python3.10/lib-dynload`; loaded report stdlib origins and ancestors must be trusted. Verify the same libraries the retained helper imports, not arbitrary user modules. These checks still do not prove earlier loader hooks safe. |
| Install and rollback tools | Existing root-owned nonsymlink executable `/usr/sbin/groupadd`, `/usr/sbin/useradd`, `/usr/bin/install`, `/usr/bin/id`, `/usr/bin/rm`, `/usr/bin/rmdir`, `/usr/sbin/userdel`, `/usr/sbin/groupdel` and trusted ancestors, with actual hashes bound in the final operator payload. Missing tools stop; no package installation. Docker's executable bit was not reported and must also be checked. |
| Existing disk space | Report available bytes on the existing `/usr/local` and `/etc` filesystems. Require at least 10 MiB each for this small source/config/account operation; do not allocate capacity or capture backup bytes. The helper itself is 21,788 bytes. |
| Owner console and byte delivery | Read back the selected Shanghai instance/main account and existing administrator command-management channel. Confirm `costflow-host-report-v2` is unused, existing agent online, instance RUNNING and VPC. OrcaTerm is not evidence of any of those TAT prerequisites. Resolve an existing owner-controlled plaintext delivery method for the exact helper bytes; no unsupported automatic control, new credential/channel, remote download-and-run or new agent/network. |

Do not require the owner to select numeric IDs, paths or command settings.
The operator collects this bundle, prepares its exact check/installation bytes
and records pass/fail. A failed or unknown prerequisite blocks installation.
Docker daemon 26, the exact ten-container set, actual privilege/capability drop,
bounded report and timing remain checks of the **one approved owner-run report**
after installation; there is no extra general Docker/DB discovery in this bundle.
Full backup/recovery facts and later CAM acceptance remain their separate scopes.

Minimal read-only approval draft, after its exact payload has been reviewed:

> 是否同意在同一台 `lhins-aj1j9uqu` 上做一次补充只读安装前检查，
> 核对 Ubuntu/标准库、目标父目录、现有安装及回滚工具和可用空间，
> 并在你已有的腾讯控制台只读确认账号、TAT 状态和固定命令名？
> 只返回固定的检查结果和哈希；不写文件、不安装、不改权限、不读业务数据或密钥。
> 任一项不通过就停止；不增加服务或登录凭据。

#### Exact installation manifest, still disabled

`installation_review_manifest` in the existing template is the concrete review
record. It is not an installer. Source is the unchanged 21,788-byte
`scripts/ops_host_inventory.py` from `c9f48a492d61ebaaf699a1098cc3abe8e0d08d4a`,
SHA-256 `13d581e1267786686892eb89667334473622715cf587fd4f2770191d78c02f6e`.
Only the separately approved owner can deliver/install those exact bytes.

1. Refresh prerequisites/pins and confirm the action window. Use the existing
   owner administrator channels only. If their actual availability or exact
   source-delivery method is not confirmed, do not offer installation as ready.
2. Create only new system group/user `costflow-report` with the fixed absolute
   groupadd/useradd arguments in the manifest, nologin, `/nonexistent`, no home,
   locked password, no supplementary groups/sudo/Docker access. OS allocation
   supplies IDs; read back positive UID/GID below 65534, the expected name/shell/
   home, and primary-group-only membership. The new GID must not be 999. New
   account records are system writes explicitly included in this approval;
   existing accounts are not modified.
3. Create `/usr/local/libexec` only if absent; otherwise verify it without
   changing it. Create `/usr/local/libexec/costflow` and
   `/etc/costflow-host-inventory` root:root 0755, and the empty
   `/etc/costflow-host-inventory/docker` root:root 0700. Do not change any existing
   directory or socket permissions.
4. Receive only the reviewed source at root:root 0600
   `/usr/local/libexec/costflow/.host-inventory.py.pending`; verify its exact size
   and hash before installing root:root 0755 `host-inventory.py`. This temporary
   file holds nonsecret reviewed source, not a production data/backup copy. Source delivery
   and its removal are explicit installation writes, excluded from the earlier
   no-file-write bootstrap. No general uploaded executor or download-and-run.
5. Render the existing closed approval schema with actual verified UID/GID,
   pinned script/Python/Docker hashes, instance `lhins-aj1j9uqu` and
   `metadata_sha256=null`. Use only root:root 0600
   `/etc/costflow-host-inventory/.approval.json.pending` and `approval.json`;
   record exact resolved bytes/hash before each final copy. Initially disabled;
   enable only after all account/path/hash checks immediately before the one
   approved owner-run report. Do not install recovery metadata or Docker config
   credentials. Remove only the two matching pending files after readback.
6. Run the exact fixed report once in the verified owner terminal. Retain only
   its bounded closed JSON / fixed blocked code. This qualifies host/report
   behavior, **not TAT startup or persistent access**. Any failed report blocks
   command creation/activation; use the reviewed literal rollback or stop safely.
7. After successful host acceptance and owner-account/name checks, use the
   existing owner administrator console to create exactly one
   `costflow-host-report-v2`, SHELL, `EnableParameter=false`, Username root,
   WorkingDirectory `/`, Timeout 50, no default parameters or COS fields.
   Content is the exact fixed 45-second command above (SHA-256
   `5d1e40859ed3c4bef70117c0a9925b59c13a79268f8cc64de4b32c86ba3e0320`,
   UTF-8/no trailing newline). The API's required Base64 is transport encoding
   of these reviewed bytes, not hidden executable code. Read back actual
   CommandId, decoded content hash, settings and account/region; never invent
   an ID or modify/reuse an existing command. CreateCommand is operation-level
   resource `*` under existing **owner** authority, never a developer grant.
   Creation does not invoke TAT. No TAT execution is included by implication.

No step changes containers, database, application, backup jobs, TLS/certificate
trust, firewall/network, existing credentials or the three current read grants.
No paid service, package, CI runner/workflow or production staging stack.

Rollback is a literal reviewed list, also in the template: remove only the new
read-back command with owner-only `tat:DeleteCommand` and that exact ID;
hash/ownership-matched new pending/helper/approval files;
then newly created directories while empty. Remove `/usr/local/libexec` only
if created here. Remove only the newly allocated account/group after actual
ID/membership/process/file-reference checks; never force deletion or remove a
home recursively. Unknown references or ownership/hash drift stop cleanup rather
than expand its scope. Do not remove existing accounts, resources or grants.

Chinese installation approval draft, **only after the prerequisite results,
exact delivery/payload bytes, source/binary/tool pins and rollback are attached**:

> 是否批准在 `lhins-aj1j9uqu` 上新增专用的禁登录报告账号及上述固定文件，
> 安装这份哈希已绑定的只读 helper，并由你在现有终端运行一次受限报告？
> 报告通过后，仅在你已有的管理员控制台创建一个固定 TAT 命令，
> 不授予 `costflow-dot-ops` 任何新权限，也不自动通过 TAT 执行。
> 这是新增账号和文件的系统写入；不会修改应用、容器、数据库、备份或网络，
> 不加入 Docker 组、不创建凭据或付费服务。只在确认的操作窗口内执行，
> 失败按随附的精确回滚清单处理。

TAT launcher/override, output destination, readback isolation, rate/concurrency
and $0 controls remain unverified. Rehearse adversarial cases only in existing
isolated approved resources; do not inject hooks or unsafe COS destinations into
production and do not silently add test resources or a service. Creating the
fixed command or passing the owner-terminal report establishes none of those
TAT properties. There is no temporary developer grant in Step 2. Any later
owner-only TAT test needs its own exact action-time scope; the conditional grant
and safe CAM acceptance are governed by Step 3.

### Step 3 — conditional exact grant and CAM acceptance

The operator resolves actual UIN, numeric `costflow-dot-ops` principal and
CommandId from the administrator readback, computes the exact policy hash and
attaches the pre-grant host/startup/override acceptance and bounded CAM check
plan. Those values must replace placeholders **before**
asking for this approval. The existing three Lighthouse actions are preserved;
the proposed new allow actions are only:

- `tat:InvokeCommand`
- `tat:DescribeInvocationTasks`

Both are scoped to the exact resolved command
`qcs::tat:ap-shanghai:uin/<READ_BACK_UIN>:command/<READ_BACK_COMMAND_ID>` and
`qcs::lighthouse:ap-shanghai:uin/<READ_BACK_UIN>:instance/lhins-aj1j9uqu`.
Apply the template's explicit denies for command creation/modification/RunCommand,
delete/clone, invoker creation/modification/enabling and shell sessions. The
Step 3 approval conditionally authorizes applying this fully resolved new policy,
one fixed report/readback and the attached non-mutating CAM/readback checks in
the same owner-confirmed window. Verify all effective policies and exact
command-plus-instance isolation, then retain the new grant only if acceptance
passes; otherwise remove only this new policy/grant, preserving the three reads. CAM action
names/resources are technical content for operator review, not configuration
questions for the owner. Do not silently add DescribeCommands, broad TAT reads,
SSH, sudo, DB or backup access. If readback cannot be isolated, no direct
DescribeInvocationTasks grant is offered until a separately reviewed exact
retrieval boundary exists.

Use `HideOutput=true` for readback-denial probes until the exact invocation is
accepted; unexpected results are discarded and fail acceptance. Never retrieve
or log unrelated task output. TAT InvokeCommand has no documented dry-run in
the inspected API: do not probe an unapproved instance/command by executing it,
or call CreateCommand/RunCommand to test a deny. Any negative execution test
requires separately enumerated owner-approved benign test resources or a proven
existing authorization-evaluation channel. If those are unavailable, record the
unverified scope and do not retain/claim fully accepted persistent access. This
is an operator validation blocker, not an owner request to invent test IDs.

Keep all InvokeCommand override defenses above: trusted pre-exec launcher,
no arguments, fixed cwd/paths, scrubbed environment, privilege drop, independent
timeouts, bounded/closed output, no COS copies and enforceable rate/concurrency
and $0 spend. A client that merely omits overrides is insufficient. If no
already-operated mediation/control boundary can enforce those properties,
**do not offer the persistent grant as ready**. Continue only owner-run fixed
reports under exact action-time approval; do not add a service to solve it here.

Small approval wording, only when actual resource lines, pre-grant acceptance
and safe CAM check/revocation plan are attached (placeholders are not actionable):

> Approve conditionally adding only `tat:InvokeCommand` and
> `tat:DescribeInvocationTasks` to `costflow-dot-ops`, limited to this report
> command and `lhins-aj1j9uqu`, then running one report and the attached safe
> permission checks? We retain the grant only if they pass and remove the new
> grant if they fail. This expands three metadata reads to persistent execution
> of one root-started, privilege-dropping report for PC-off cloud development.
> It excludes command editing, arbitrary commands, other servers, SSH, database
> access and COS uploads. Accepted access remains until revoked.

Record the owner confirmation against the exact policy/command/acceptance
hashes and check plan immediately before the conditional grant. Owner secure handoff supplies the existing
credential only to the approved custody/channel; this task never opens, prints,
rotates, replaces or transfers it. If existing credential custody cannot enforce
the accepted boundary, that is a separate concrete custody approval/blocker,
not permission to create another key. Read back effective grants after an
approved action. Report success only if those actual grants and a bounded report
readback succeed. Revoke the exact new grant on drift; keep existing three reads.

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
- [DescribeInvocationTasks](https://cloud.tencent.com/document/api/1340/52680):
  invocation/command/instance filters, hidden-output default and task result.
