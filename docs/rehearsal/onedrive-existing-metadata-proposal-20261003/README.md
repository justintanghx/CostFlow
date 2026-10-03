# Existing OneDrive metadata proposal, 2026-10-03

**Superseded:** the [v1.74.3 bound packet](../onedrive-metadata-owner-20261003/README.md)
now includes both owner local observations, an official executable checksum
comparison, one small sanitized runner and one owner approval/705-byte paste.
The v1.60.1/null-identity preparation below and its scope are historical. In
particular, v1.74.3 uses randomized config backup names rather than fixed `.old`.
Do not request another local prerequisite cycle or use this old proposal as
current execution authority.

This is a concrete review scope, **not an execution-ready launcher or an approval
request to run now**. No server or remote-account call has been made. The
[local identity packet](../onedrive-local-identity-owner-20261003/README.md) is now
materialized for parent review and fresh owner approval. The current scope
supersedes `c913b9de`'s before-version manual audit, memory-floor and mandatory
kernel-limit draft gates; that commit's validation manifest remains historical.

The [machine-readable scope](scope.json) selects the existing declaration
`onedrive:CostFlowBackups`, config `/home/ubuntu/.config/rclone/rclone.conf`,
and two exact keys from the [owner-forwarded V3 observation](../owner-backup-metadata-v3-result-20261003/README.md).
It never falls back to `onedrive:costflow-backups`. The declaration is observed;
the effective scheduled route is still unknown because cron/environment contents
were outside V3. This explicit selection is for review, not destination acceptance.

## Minimal next actions through the retained private owner console

1. Parent reviews the prepared, separately bound **local-only** identity packet
   using the existing no-follow reader/launcher, then obtains fresh
   approval. Report existing rclone path/hash/owner/mode/link/type and observed
   version; selected config backend, hashed existing drive binding, drive-type/
   region enums and override-presence booleans; fresh host headroom and
   measured process memory. Do not print configuration or token
   values, call a provider, install a tool, inspect unrelated accounts or change
   grants. The actual server rclone binary/version is absent from V3. Binary
   identity is read back while invoking local version mode; do not guess `/usr/bin/rclone`
   from this workspace or treat its `v1.60.1-DEV` as a server observation.
2. Bind the actual binary/drive/region and review its backend semantics. Reject
   ambiguous config, custom authentication endpoints, unreviewed root-folder or
   account overrides, encrypted config requiring a password, absent existing
   drive identity, unsafe paths or required new tooling. Choose practical time,
   output and measured process-memory limits from the local result.
   Reuse the existing metadata delivery mechanics; do not introduce another
   backup, credentials, Graph-client or job framework. The old V3 package is
   frozen and local-only: never alter or reuse it as remote execution authority.
3. Materialize and synthetically test a fresh hash-bound metadata-only packet
   **after** those identity facts are available. The scope is at most three
   sequential rclone invocations: quota, the exact latest observed hourly key,
   and the exact daily key. Obtain a new approval that names both metadata reads
   **and existing-authentication maintenance** before any remote account call.
   Use the already-selected OrcaTerm connection, one fresh nonsecret upload and
   reviewed console paste chunks; no new connection/account/grant and no change
   to saved report TAT command `cmd-im4yg8hw` or UID/GID 998. One owner launch;
   no rerun or broadened search when a key is absent or the action is interrupted.

The owner need only approve the completed scope and use the prepared file/console
chunks. Technical path, binary, credential and limiter choices belong to the
operator. The scope JSON keeps missing bindings null and execution readiness
false; these three prerequisite actions are not hidden authorization.

## Exact remote request shapes

These are internal argv shapes for the future bounded packet, **not commands to
paste directly**. Raw provider output must never reach the console, Git or CI.
The executable remains intentionally unbound until the local identity gate.
Append the scope JSON's fixed common flags, including the literal existing
config, disabled password prompt, quiet stats, error-only internal logging,
one high/low-level retry setting and fixed socket deadlines.

```text
about onedrive:CostFlowBackups --json
lsjson onedrive:CostFlowBackups/hourly/costflow-20261003-210001.dump.zst --stat --files-only --no-mimetype
lsjson onedrive:CostFlowBackups/daily/costflow-20261003.dump.zst --stat --files-only --no-mimetype
```

Return only quota bytes/null and the two approved object keys with size/mtime
or generic `not_observed`. No hash request, content, recursion, root/sibling
enumeration, child listing, sharing or permission operation. A directory,
missing key, nonzero exit or malformed result cannot become an observed file.
Quota success alone does not establish that `CostFlowBackups` exists; an exact
file observation can establish that its parent path resolved at that time, not
a complete folder inventory. These old fixed keys can legitimately be absent
or not yet uploaded; do not substitute newer keys without review.

This corrects the earlier generic directory `lsjson --stat` suggestion in the
canonical preparation: the [v1.60.1 StatJSON source](https://raw.githubusercontent.com/rclone/rclone/v1.60.1/fs/operations/lsjson.go)
can list a root or parent directory. `--files-only` makes the directory branch
return without a listing. The [CLI resolver](https://raw.githubusercontent.com/rclone/rclone/v1.60.1/cmd/cmd.go)
and [lsjson command](https://raw.githubusercontent.com/rclone/rclone/v1.60.1/cmd/lsjson/lsjson.go)
show how exact-file versus directory results enter that branch. The actual
installed revision must be checked before relying on these source semantics.

The [v1.60.1 OneDrive backend](https://raw.githubusercontent.com/rclone/rclone/v1.60.1/backend/onedrive/onedrive.go)
uses an existing configured drive and metadata path resolution; client
initialization can also fetch root/path metadata. Three invocations do **not**
mean three HTTP requests. Do not promise zero bootstrap metadata calls or count
scope only from rendered stdout. No `/children` listing is part of this proposal.
The final approval must name this limited root-item bootstrap metadata explicitly;
if the parent requires zero account-root item metadata, this rclone shape cannot
meet that narrower scope. A configured drive binding also does not by itself
prove the resolved folder/object drive identity (for example a remote item).
Do not describe this proposal as a verified private or single-drive destination.
Avoid `/me/drive` and account discovery: [Microsoft documents automatic drive
provisioning](https://learn.microsoft.com/en-us/graph/api/drive-get?view=graph-rest-1.0)
for some such requests. No independent Graph client is added here.

## Existing authentication maintenance is a separate, explicit scope

The future process will use the selected stored grant internally. The
[v1.60.1 OAuth implementation](https://raw.githubusercontent.com/rclone/rclone/v1.60.1/lib/oauthutil/oauthutil.go)
can refresh that grant and try up to five refreshes per client, even with the
normal retry flags set to one. This is not new login/consent, but it is an
authentication operation and cannot be implied by the consumed V3 approval.
No `config`, `authorize`, `reconnect`, browser login, scope expansion or alternate
account fallback is allowed. Rejected/revoked credentials stop the operation.

The [config storage implementation](https://raw.githubusercontent.com/rclone/rclone/v1.60.1/fs/config/configfile/configfile.go)
can create a private sibling temporary file, move the old config to
`rclone.conf.old`, replace the configured pathname and remove old/temp files.
Approval must cover those local auth-file writes/deletions explicitly. These
are **not backup-object deletion**. The
[save caller](https://raw.githubusercontent.com/rclone/rclone/v1.60.1/fs/config/config.go)
can log a save failure without failing the metadata command, so exit zero,
hash/mtime changes or successful remote reads alone cannot prove a saved token.
The future wrapper must validate auth-file safety and surface any save failure
without forwarding raw logs. Interrupted or ambiguous save stops the chain;
never roll back a rotated token, blindly remove `.old`/temp files or run a repair.
No refreshed/stored secret is copied to an agent, argv, environment, repository,
CI artifact or result. The [owner wording](owner-proposed-wording.zh-CN.txt)
states this maintenance scope plainly.

## Limits and interpretation

Proposal limits: one in-flight action, 120 seconds total, at most 30 seconds per
rclone child plus three seconds kill grace; a responsible combined **resident**
memory budget (proposed 256 MiB, checked against observed RSS/headroom), owned-child
monitoring, no core dump; 1 MiB total private
stdout/stderr capture and at most 8 KiB sanitized output. Closed stdin, cleared
environment, no routing/proxy overrides or debug/HTTP dumps, no concurrent backup,
restore or readback load, fresh memory and monthly traffic headroom checks.
A capture limit is not a network-byte cap. The old V3 Python address-space limit
does not qualify Go/rclone memory; do not inherit 128 MiB RLIMIT_AS and call it a
resident-memory budget. An existing cgroup/systemd transient unit can enforce a
hard limit only if its exact temporary creation/retirement is scope-approved.
Without it, describe measured usage and polling limits honestly and assess this
small workload; do not impose a new arbitrary free-memory floor or perfect
sandbox requirement. No extra host stack or paid infrastructure is authorized.

The sanitizer must allowlist numbers/enums/fixed keys and discard raw IDs,
names/emails, URL/link fields, config/tokens, unexpected JSON and raw errors
**before** output. Provider sizes/mtime are observations, not SHA256, complete
uploads, captured consistency, verified privacy or accepted retention. Quota
fields may be absent, unsupported or account-wide; see [rclone about](https://rclone.org/commands/rclone_about/).
Keep coverage unknown, privacy unknown, transfer false, production restore false
and provider atomic-create qualification false. Permission/privacy review,
encryption custody, retention selection, transfer and real-data/ten-container
restore each remain separate gates. This proposal makes none of those claims.

## Verification performed here

Official upstream v1.60.1 source paths above were reviewed; actual server source
binding is still absent. Focused local checks exercise the same CLI flag shapes
only against synthetic local files/directories with `/dev/null` config, never a
OneDrive backend. [Four synthetic CLI checks](offline-checks.json) passed: two
exact files, a directory in place of a file, and a missing file. The latter two
returned `null`, which must not become a successful observation. All 18 frozen
V1/V2/V3 artifact bytes matched their preparation commits. A local negative
check of `rclone version` under 128 MiB RLIMIT_AS failed startup with exit 2,
supporting the explicit Go memory-envelope gate. [Seven source hashes](source-review.json)
bind the official upstream inputs reviewed here. These checks do not qualify
authenticated provider access, refresh/save behavior, a live limiter or the
actual server binary. No full product/synthetic-cluster rerun was relevant to
this documentation-only proposal; no executable/production behavior changed.
