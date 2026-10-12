# Fixed TLS diagnostic extension — offline preparation

This is source preparation, not installation, an active diagnostic route or a
new production grant. The retained report executor, fixed CommandId
`cmd-im4yg8hw`, one-shot activation, Git custody history and existing Invoke/query
semantics are unchanged. Do not edit a consumed activation JSON to reuse it.

## Reviewable entry and fixed scope

`python scripts/host_report_git_orchestration.py --diagnostic-plan` produces an
offline scope plan. It reads no credentials, activation record, SDK, production
file or Git custody state, and performs no network or execution request. It
accepts no other argument in combination with this flag. Existing default,
`--live-report`, `--query-known` and `--prepare-cache` modes retain their behavior.

The extension in `ops_host_inventory.py` is deliberately **not called
by the retained v2 collect/main entry**. The independent versioned host entry
now calls its raw collector and post-drop adapter; see
[the finite v1 install review](TLS_DIAGNOSTIC_V1_INSTALL_REVIEW.md). Its only proposed target is Shanghai
Lighthouse `lhins-aj1j9uqu`; its only certificate input is the owner-confirmed
public chain `/etc/nginx/ssl/api.costflowx.com/fullchain.pem`. It never selects
a caller path, private key, CSR, root-site certificate, URL, shell fragment,
environment variable or database. OpenSSL receives only the fixed `x509`
metadata options and hostname `api.costflowx.com`.

`_read_tls_extension` retains the existing exact-entry/owner-hash/environment
preflight, root-owned nonsymlink path checks and subprocess deadline/output
limits. Raw public metadata stays inside the privileged collection phase;
`_tls_extension` is the closed adapter intended **after the existing irreversible
UID/group/capability drop**, before final JSON serialization. Unknown, duplicate
or malformed output fails with a constant code. Child stderr is discarded.
Only fixed schema/instance/hostname, UTC validity bounds, leaf SHA-256 fingerprint
and hostname-match boolean are returned. An expired or hostname-mismatched
certificate remains a visible observation, not a healthy claim.

This measures the **leaf certificate on disk**, not intermediate expiry or the
chain currently served by Nginx or a public edge. It performs no DNS/TLS/HTTP
probe or trust-chain verification. A loaded/served-chain mismatch still needs
separately authorized strict TLS verification.

## Owner-confirmed existing TLS monitor identity

The owner supplied a read-only identity observation at
`2026-10-12T04:28:36Z`: `costflow-tls-monitor.timer`,
`costflow-tls-monitor.service`, script `/usr/local/sbin/costflow-tls-monitor`,
`OnBootSec=2min`, `OnUnitActiveSec=15min`. These exact names are now source
literals, not caller parameters. The script path is identity metadata only;
the extension neither reads nor executes it. The timer's returned `Unit` must
match the fixed service, not an arbitrary target.

The fixed `systemctl show` property allowlist is `Id`, `Unit`, `LoadState`,
`UnitFileState`, `ActiveState`, `SubState`, `Result`, `ExecMainStatus`,
`ExecMainStartTimestamp`, `ExecMainExitTimestamp`, `LastTriggerUSec`.
There is no listing/glob, `status`, journal, `ExecStart`, `Environment`, status
text or task execution. Both units are queried separately: an enabled, active,
waiting timer must not conceal a failed service/exit status. Child timezone and
locale are fixed; returned timestamps normalize to UTC. Missing optional
timestamps mean unknown, not success; command errors block the observation.

The plan's `monitor_expected_schedule` records the owner-confirmed schedule,
not a fresh schedule read or a proof of execution. No unit file is dumped.
Neither unit status nor a start/exit timestamp proves a successful certificate
check or alert delivery. The identity observation is historical scope evidence,
not current health. `activation_ready` remains false because the
independent custody epoch/anchor and clean source activation bindings
do not exist. Owner installation and actual CommandId/grant readbacks were
subsequently supplied; see the custody initialization review. Source helper/report
bindings are now implemented.

## Reuse and next activation boundary

The independent versioned diagnostic helper/report binding reuses
`host_report_git_orchestration.py`, the retained pinned Tencent SDK,
`host_report_git_custody.py` and fixed request/query protocol. The extension is
not accepted as a v2 report under the old helper hash. The v1 live/query/cache
CLI flags exist; initial unregistered blocking is tested, and owner binding
now supplies the actual CommandId/grant. They remain blocked without the
separate clean source/custody activation. No custody branch/epoch or activation
file is created here. Helper/body/library hashes are source-derived;
none pretends to be a production installation receipt.

After independent review and a separate owner safety approval, activation needs:

1. Recheck the bound monitor identity and host certificate/tool ownership.
2. Bind a reviewed versioned helper entry and closed report schema to its real
   bytes/hash; preserve the installed old helper/CommandId and consumed grant.
3. Have the owner register one immutable, parameter-disabled diagnostic command
   for this exact instance, and bind its actual returned CommandId and settings
   in the existing reader/operation definition. No invented or reused ID.
4. Review the exact instance/command grant and caller fencing; initialize or
   transition custody only through the existing reviewed continuity procedure,
   after resolving unknown submissions. No JSON reset or automatic epoch expiry.
5. Install only the reviewed bytes through the owner-controlled trusted launcher
   and activate the source/operation-bound existing entry; perform a fresh bounded
   readback before accepting a production result.

CAS/one-executor coordination and the rule that an unknown submission is never
retried remain in the existing custody code. A known invocation may only be
queried through its bound IDs. No deploy/rollback/renew/reload/restart interface,
installer, task registration, CAM change, credential setup or CI is included.

**CAM is not a proof that every invocation field is closed.** Resource scoping
does not by itself fence user/cwd/timeout/parameter/COS overrides, direct raw
credential callers, agent startup hooks or account-wide request frequency.
Keep the existing local fixed-payload/settings guards and separately verify
the actual grant and trusted launcher. Do not claim this source seam closes
those provider/agent gaps or grants arbitrary SSH/shell authority.

## Offline validation

Run the focused synthetic TLS tests plus retained host/report/custody/native-Git
tests. New TLS tests forbid real child processes, sockets, SDK/credential access
and custody initialization. Existing custody fixtures use only temporary local
Git refs to exercise CAS, unknown submissions and query recovery. Optional SDK
tests initially skipped when the optional runtime was absent. The prior incident
venv contained common/Lighthouse 3.1.177 but no TAT 3.1.106; those 19 skips were
not reported as passes.

On 2026-10-12, a separately authorized supplemental venv used Python 3.13.7 and
the unchanged hash-locked `tencent-tat-readonly-sdk.txt` (including the retained
Lighthouse lock). Official PyPI wheels were installed with `--require-hashes`,
`--only-binary=:all:` and no cloud credentials. `pip check` passed. The exact
previously skipped **19 SDK tests passed, zero skips, plus 31 subtests**. The
real SDK's models/signing/serialization ran against intercepted HTTP responses;
global HTTP/DNS/socket/netrc guards recorded zero unintercepted attempts. Git
fixtures used owned temporary local bare repositories. The isolated doctor
imports SDK/locks and reads the kernel clock only. No actual API query/Invoke,
credential read, production operation or new grant occurred.

Independent review also required two test-only `os.geteuid` monkeypatch calls
to use `raising=False`, supporting platforms without that attribute. The
affected synthetic test file plus related subprocess/privilege-boundary subset
passed **48 tests with zero skips**. No test partition or skip was added; this
is not native Windows qualification. The prior **195 passes and 91 subtests**
remain separate historical evidence; the unchanged implementation suite was
not mechanically rerun. Supplemental JUnit and environment manifests are
separate artifacts bound to the final review commit.

No application code, dependency lock or installed project/system Python is
changed, so generated product API documentation is unaffected.
