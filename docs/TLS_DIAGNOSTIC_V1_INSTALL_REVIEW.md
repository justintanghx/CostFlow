# TLS diagnostic v1 — finite install review, not authorization

This package is offline prepared and **not installed or authorized**. The old
`host-inventory.py`, `cmd-im4yg8hw`, consumed activation, `ops/host-report-custody-v1`
and `host-report-state.json` stay unchanged. The new CLI rejects live, query and
cache modes before activation/SDK/credential/state access while its actual
CommandId or grant-policy hash is missing. Neither value is guessed.

## Fixed package and executable path

| Source | Future owner-installed target | Role |
|---|---|---|
| `scripts/ops_tls_diagnostic_v1.py` | `/usr/local/libexec/costflow/tls-diagnostic-v1.py` | Fixed zero-argument host entry |
| `scripts/ops_host_inventory.py` | `/usr/local/libexec/costflow/tls-diagnostic-v1.inventory.py` | Separate immutable copy of existing safe primitives/parsers; never overwrite v2 |
| `scripts/tls_diagnostic_cli_v1.py` | Source-bound cloud checkout | Default plan, fixed cache/live/query entry |
| `scripts/tls_diagnostic_contract_v1.py` | Same source-bound checkout | Report validator, command settings and operation binding |

The host's fixed command body is:

```sh
exec /usr/bin/env -i LANG=C LC_ALL=C /usr/bin/timeout --signal=TERM --kill-after=2s 35s /usr/bin/python3.10 -I -S -B /usr/local/libexec/costflow/tls-diagnostic-v1.py
```

Only Shanghai `lhins-aj1j9uqu` is proposed. The only certificate input is
`/etc/nginx/ssl/api.costflowx.com/fullchain.pem`. The only status queries are
`costflow-tls-monitor.timer` and `costflow-tls-monitor.service`; the timer must
target that service. `/usr/local/sbin/costflow-tls-monitor` is not run/read.
No private key, environment, raw log, root-site certificate, DB, HTTP/DNS/TLS
probe, arbitrary command or path is exposed. Command output uses the prior fixed
subprocess byte/deadline/stderr controls. Three fixed children execute at most;
the host alarm is 30 seconds and the external timeout is 35 seconds plus 2-second
kill grace. Kernel uninterruptible I/O still needs the operator's trusted runner.

## Host approval and report boundary

Owner installation uses new root-owned, nonsymlink, non-group/world-writable
paths, preserving the existing v2 files. Helper/library should be immutable
root-owned `0755`/`0644`; new approval directory `0700`, approval file `0600`.
No account is created: reuse an owner-verified existing unprivileged report
UID/GID. The independent new file is
`/etc/costflow-tls-diagnostic-v1/approval.json`, with exactly:

```json
{"schema":"costflow.tls_diagnostic_approval.v1","enabled":false,"instance_id":"lhins-aj1j9uqu","helper_sha256":null,"inventory_sha256":null,"python_sha256":null,"openssl_sha256":null,"systemctl_sha256":null,"report_uid":null,"report_gid":null}
```

This is a disabled shape, not runnable approval. Populate real owner-verified
SHA-256 values and UID/GID only after approval; no JSON change renews the old
consumed grant. The host checks entry/interpreter/isolation/root/clean startup,
ownership and hashes before loading the shared library or executing children.
It checks Ubuntu22.04, host network namespace and trusted Python modules. It
irreversibly drops IDs/groups/capabilities before parsing/serializing metadata.
Failure returns a constant blocked code, never partial data or exception text.

The ASCII report schema is `costflow.tls_diagnostic_report.v1`, <=8192 bytes,
one compact JSON line. Its closed top-level fields are schema/status/instance,
UTC observation time, helper/library hashes and closed TLS metadata. The cloud
validator rejects wrong hashes/instance/unit/target, extra secret-bearing keys,
duplicate/nonfinite data, noncanonical bytes, malformed types and stale reports.
Expired or hostname-mismatched leaves and failed monitor services remain visible
observations; these are not healthy/alert-delivery claims. It measures the leaf
on disk, not intermediate validity or the served chain.

## Request/query reuse and explicit activation gaps

The client shares the existing pinned SDK, signed-request guard, native Git CAS,
single executor, one-use permit, trusted-clock/deadline and terminal validation
workflow. No new state machine or installer exists. Default `scope=None` retains
v2 values. TLS uses only `refs/heads/ops/tls-diagnostic-custody-v1`,
`tls-diagnostic-state.json`, `costflow.tls_diagnostic_custody.v1` and its own
operation hash. Mixed scope/store/package configurations reject before SDK/send
or reservation. An unknown submission remains blocked forever; only a known
invocation can be queried, never resubmitted/adopted. No state/ref is initialized
automatically, including cache preparation.

The new cloud record is `/workspace/.costflow-tls-diagnostic-v1.activation.json`,
owner-only regular file0600, independent of v2. It binds schema
`costflow.tls_diagnostic_activation.v1`, enabled flag, exact clean source commit/
tree, operation hash, installation epoch/anchor and the **existing** owner,
continuity, fenced-caller, resolved-unknown and grant-route reference fields.
At initial review, CommandId/grant were `None`. Owner-console readback has now
provided `cmd-r4ypm4jm` and the verified policy hash; they are fixed source
literals. Activation JSON cannot supply/override them. See
[TLS custody initialization](TLS_DIAGNOSTIC_V1_CUSTODY_INITIALIZATION.md). This source
revision changes the operation/source binding; review must bind this revision.
The command name is fixed `costflow-tls-diagnostic-v1`, SHELL,
root, cwd `/`, timeout50, parameters disabled, no COS output. Reads compare exact
body/settings before submission; signed requests close payload/action/endpoint.

CAM resource scoping does **not** prove all user/cwd/timeout/parameter/COS fields
are fenced. Verify actual grant and trusted TAT launcher/pre-exec environment;
local guards cannot fence raw credential callers or prior shell/loader hooks.
Owner approval must establish instance identity and fence unresolved/old callers
before creating the new independent custody anchor. No commands, grants,
references, activation files, credentials or production paths were changed here.

## Minimum installation and rollback review

After source review, the owner approves only the two new files, one new approval
file and one immutable parameter-disabled TAT command on the fixed instance,
plus the exact source-bound cloud entry and separate custody/grant setup. First
record as-found absence and the reviewed source/helper/library/body hashes.
Stop on existing/partial/conflicting paths; do not overwrite or repair v2.
Stage and hash-readback owner-only files, validate interpreter/tools/launcher and
unprivileged identity, and keep activation disabled until all bindings are real.
Register/read back the actual new CommandId/settings through the owner channel;
freeze its source binding and grant hash before allowing one acceptance report.

Rollback disables **only the new activation/grant**, fences the new caller,
resolves/retains any known or uncertain invocation and preserves custody history.
Only then remove the explicitly recorded newly installed three files/directories
or revoke/delete the exact new command through its owner-approved route. No
automatic deletion/prune, epoch reset, command replay, cert replacement, service
restart, deployment or v2 rollback is implemented. A failed acceptance blocks
activation; it does not grant retries or permission expansion.

## Evidence custody

Original nonsecret f54 SDK19, environment manifest, compat48 and initial e82
JUnit files are preserved unchanged under
`docs/rehearsal/tls-fixed-diagnostics-20261012/f54c7de9/` with a SHA-256 index.
They are historical evidence, not results for this changed wiring. New targeted
package/shared-flow/SDK tests receive a separate evidence folder and source-file
hash manifest; no earlier result is overwritten or counted as a rerun.
