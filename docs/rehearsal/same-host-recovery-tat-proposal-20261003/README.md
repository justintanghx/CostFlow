# Same-host recovery and bounded TAT access: review proposal

**Apply is blocked.** The parent's latest steering prefers using the existing
local daily backup on `lhins-aj1j9uqu`, without copying production data to this
workspace or creating another stack. The parent forwarded the owner's literal
**A/B approval at15:39:46 UTC**, event
`Sentinel_647e19172f348191a2983f386a0767ff`, recorded in [scope](scope.json).
This supplies intent for the limited channel/helper and same-host trial; no
helper, command, grant or server action has been applied by this workstream.
C is outside this workstream's interpreted scope. Unattended recovery tonight
is not promised by missing access/control/resource evidence.

The existing fixed report command `cmd-im4yg8hw` and UID/GID998 reporter remain
outside backup/database authority. The repository's fixed TAT reader allows
only `DescribeCommands` and its activation gates remain false in this worktree.
The parent's statement that the current credential can run the fixed report is
forwarded access context, not independently verified effective CAM policy.
No credential values were read or used here. The owner console login was
reported expired. Finish the separate report read/network workstream without
turning its grant into restore authority.

## Feasibility and authorization boundary

[Tencent's CAM table](https://cloud.tencent.com/document/product/598/70026)
supports command and Lighthouse-instance resources for `InvokeCommand` and
`DescribeInvocationTasks`; `CreateCommand` is operation-level. The proposed
instance resource is exactly
`qcs::lighthouse:ap-shanghai:uin/100049796149:instance/lhins-aj1j9uqu`.
New command IDs must be returned by owner creation and verified before any
policy can name them; they cannot be invented. Keep the report command intact.

The [official SDK request model](https://raw.githubusercontent.com/TencentCloud/tencentcloud-sdk-python/master/tencentcloud/tat/v20201028/models.py)
also accepts `Parameters`, `Username`, `WorkingDirectory`, `Timeout`,
`OutputCOSBucketUrl` and `OutputCOSKeyPrefix`. The inspected documentation does
not establish a CAM condition that locks all of these. ID-only grants cannot
be claimed to enforce a no-COS, fixed-user, fixed-directory or single-flight
interface. A client allowlist alone is preparation, not the cloud authority
boundary. Pre-shell agent/startup trust must also be accepted before root code.

Reuse an **already operated, verified fixed-call mediator** if one exists:
hold the existing credential outside the caller, resolve fixed command/instance
IDs, reject all override fields, enforce one flight and bounded task readback.
Availability is currently unverified. No new broker, daemon, account, key or
paid service is proposed. Otherwise retain owner custody for invocation; direct
unattended access is blocked until equivalent enforcement is demonstrated.
Do not attach a raw persistent execution grant and call the controls complete.

## Smallest task and helper contract

Reuse `phase9_local_dump_restore.py`, `staging_restore_binding.py`, the retained
coverage/oracle definitions and `production_deploy_gate.py`; no second backup
framework or general shell runner. The missing safety adapters are explicit
implementation work, not a tested runnable packet. See [scope](scope.json).

The first concrete candidate is the [fixed local backup/resource check](resource-preflight.command.txt)
and its [owner CreateCommand input](resource-preflight.create-command-input.json).
It embeds the standalone [helper](../../../scripts/ops_same_host_restore_preflight.py)
and requires no uploaded file or installed helper. Its exact size/hash are in
[scope](scope.json). It reads bounded meminfo/root statvfs, hashes the one dated
local daily backup (≤256MiB), recognizes only its safe format-header enum, and
hashes the two installed `/opt/costflow` backup/upload scripts (≤1MiB each) plus
root/ubuntu crontabs (≤64KiB each). It emits only safe hashes, stable-file flags,
constant script-mention flags and bounded numeric schedule fields; it never
emits content, commands, passwords, arbitrary paths or role names. Raw backup
bytes are streamed and not copied. Fixed dirfd/no-follow walks, nonwritable
ownership, one-link leaves, no-atime and before/after FD/path identities must
pass; the known root:GID112 cron-spool mode1730 are the sole explicit
parent exception reused from V3. Unsafe/unavailable selected files return
visible constant errors, without permission repair or alternate-path fallback.

It **never admits or starts a restore**. Exit0 means a bounded observation;
check per-file status and deployment-floor booleans. A deployment-floor failure
does not block this small read-only inspection. Python3.10 runs with isolated
stdlib/env,45s wall+2s kill grace,10s process CPU,32FDs/no core and≤8KiB output.
The saved command has parameters disabled, root, `/`,50s and no configured COS
output. Actual command ID/settings, startup and override controls still need
acceptance before invocation. No provider/CAM/agent acceptance is claimed by
offline tests. Cron literal references and script mentions do not prove the
effective schedule or completed full backup. Decompression/restore/source
consistency remain unverified even if the full selected-file SHA256 succeeds.

Use separate parameter-disabled commands for these fixed operations if status
or cleanup needs independent invocation. Each body calls a reviewed, root-owned
helper with one literal operation; accept no caller path, image, SQL, command,
environment, account, retention or destination argument:

1. **Inspect:** read only the selected installed backup/upload scripts and
   selected schedule definitions, returning hashes and sanitized scheduling /
   coverage flags; open only the daily file
   `/opt/costflow/backups/daily/costflow-20261003.dump.zst` without following
   symlinks, bind its identity and stream a bounded hash/format check. The prior
   stat is root0644/174,699,150 bytes, not content/completion qualification.
   Do not execute the backup/upload scripts or expose cron content. Installed
   script hashes differ from the repository; repository rules remain historical.
2. **Recover once:** after fresh independently measured recovery-budget checks and exact file/image binding,
   decompress under a reviewed output-byte/deadline limit into this run's
   private directory and use one disposable PostgreSQL container, preserving
   owners and ACLs. `.zst` does not establish the format of decoded bytes.
   Acquire a single-flight lock and durable one-attempt state; do not race the
   existing backup job. An unknown schedule/lock interaction blocks admission.
3. **Status:** return only bounded state, constant error codes, aggregate counts,
   hashes, resource/cleanup facts and coverage gaps from this operation. No raw
   dump TOC, rows, SQL errors, role names, tokens, config or logs enter TAT output.
4. **Cleanup:** verify this run's exact container ID, image ID and ownership
   labels, then remove only that container and a literal manifest of this run's
   private files. Keep the production backup, all production containers, report
   helper and existing auth/config untouched. No Docker prune or broad deletion.

Root helper/code/config parents must be root-owned, not writable by the caller;
outputs use0700 directories/0600 files. Do not grant the caller Docker-group or
socket access. The installer requires owner/existing privileged-operator action
and a reviewed hash-bound payload. The report UID998 cannot install this helper.
The eventual new `CommandId`, helper/payload SHA256, exact command settings and
resource policy must be read back before activation. No executable installer or
paste is provided here because these bindings and controls are unresolved.

## Same-host admission and stopping rules

Keep the existing **15GiB deployment root-free floor**:16,106,127,360 bytes,
plus≤65% root use and≥12GiB projected free for deployment. The historic sample
is13,866,549,248 bytes(12.91GiB), short by2,239,578,112 bytes; it fails deployment.
This is a deployment gate, not a prohibition on
read-only checks and not an existing generic restore threshold: the retained
local restore has container limits but no15GiB root gate. Do not change the
production deployment constants or select its version-floor exception.

A smaller isolated diagnostic can be feasible below15GiB **only with its own
fresh complete budget**: decoded archive, PG data/index/WAL/temp growth,
private outputs, Docker backing store and preserved production reserve, with
enforced bounds/abort supervision and no concurrent jobs. No numeric trial
budget or production reserve has been accepted yet. Compressed174.7MB does not
establish expanded/target bytes; obtain the bounded format/hash facts first.
No production deletion or storage purchase is authorized to make a trial fit.

Latest forwarded available memory is 1,658,535,936 bytes (1.54 GiB); historic
swap-free is204,800 bytes. A1 GiB container leaves about558 MiB at that sample
for changing production load and helper/decompression/verifier overhead. This
does not prove safe headroom. Measure fresh host/cgroup limits and load, define
the complete memory/disk/WAL budget and resource abort thresholds before apply;
missing measurements or an unsupported control blocks recovery. Existing
1CPU/1024MiB/no-swap/256PIDs/2MiB×1 log limits are an upper-bound starting point,
not acceptance of production load. Watch disk, memory, OOM events, timeout and
production health; stop the owned trial on adverse movement. Never stop,
restart or throttle production to rescue the trial without separate approval.

Use the already installed and verified **exact immutable Supabase PG15.8 image**
with `--pull never`; no image pull/build on production. One container only,
`--network none`, **no published ports**, no production volume/socket mounts,
no host namespace and no application stack. Inspect the effective runtime
network/port/mount/resource settings before database work. Background jobs and
restored auth secrets must have no live egress path. The retained tool currently
publishes a loopback port and uses Docker's default network; it cannot meet this
contract unchanged. Its formal application verifier currently expects a host
connection. A tested no-network/database-only adapter is still needed; never
label that diagnostic a current-release application or ten-container pass.

The selected workspace is not a usable fallback: the one public pinned-image
pull failed registering a layer with `no space left on device`; no complete
Supabase image or restore container was created. Workspace free space did not
prove Docker backing-store capacity. No retry, prune, transfer or platform
change followed. See [readiness](readiness.json).

## What a first trial can establish

An exact-hash daily dump restored to a disposable no-network cluster can show
archive readability and measured restored aggregates, roles/ACL behavior and
identified coverage gaps. Counts derived from that same dump are not an
independent source oracle. Do not fabricate source commit/tree, active count,
globals, `_supabase`, attachment/config/key evidence or select the historical
2.2.2 path to avoid current2.4.6 bindings. Missing globals/roles or incompatible
vendor extensions fail visibly; do not drop ownership/ACLs or add permissive
roles to make the restore pass. The legacy repository backup covers only one
database; installed `.dump.zst` behavior is still unread. Whole-system recovery
and deployment remain blocked on complete source-backed coverage and the
retained current-release application/migration gates.

## Owner actions and decisions still required

The [Chinese handoff](owner-decisions.zh-CN.txt) consolidates outstanding items;
it is not a second approval request. The parent's verbatim A/B reply is now
received. Approval supplies intent within its scope; it does not establish
missing installation capability, safe CAM semantics, resource headroom or
unimplemented guards. Owner/existing privileged operator must finish a reviewed
one-time helper installation and fixed-command creation. Autonomy follows only
after verified access, target and controls; otherwise report the precise blocker.
The existing OneDrive metadata approval is consumed and supplies no future call.
Same-host recovery needs no external payload transfer or destination decision.
Offhost encrypted retention/privacy/key custody remains separate, unresolved
work using an owner-selected already operated destination and zero added spend.
