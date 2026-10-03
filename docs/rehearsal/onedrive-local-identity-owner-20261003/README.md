# One small local OneDrive identity check

This preparation provides the next actionable local check: one fixed
[owner helper](costflow-onedrive-local-identity-owner-20261003.py) and
[two short console chunks](owner.command.txt). **Parent review and a fresh owner
approval are still required; no server operation has been performed.** Use the
existing owner-selected private OrcaTerm connection to `lhins-aj1j9uqu`.
Do not expand saved TAT report command `cmd-im4yg8hw` or UID/GID 998 access.

The helper embeds the frozen V3 reader unchanged and reuses V3's checksum-bound
sealed-memory launcher. It does not create root-private staging, install a tool,
write a config, make an account call or create a cgroup/systemd unit. It preserves
the fresh nonsecret owner upload. One execution is an approval rule; the upload
can technically be relaunched within its ten-minute freshness window. No retry.

## Fixed useful observations

- Stat/hash the two normal existing executable candidates, `/usr/local/bin/rclone`
  then `/usr/bin/rclone`, using root-owned no-follow paths. Hash in chunks, maximum
  256 MiB per binary. The first present safe ordinary ELF candidate gets exactly
  one `--config /dev/null version` call through the same open descriptor. Return
  only a strict version string, exit/status and numeric memory measurement;
  discard all other stdout/stderr. An unsafe first candidate never silently
  executes the second. The order is explicit; this does not claim to observe the
  scheduled job's PATH. Missing/unsafe/changed candidates remain visible.
- Read only `/home/ubuntu/.config/rclone/rclone.conf`, maximum 64 KiB, through the
  existing reader with the already-observed root/ubuntu ownership trust. Require
  a private ordinary single-link file and compare its identity before/after.
  Return selected alias/type, drive-type/region enums, drive/root-folder binding
  SHA256 and override-presence booleans. Private IDs are hashed before output.
  Discard unrelated sections and tokens; never decode token JSON, authenticate
  with it or export it. Reading the bounded config does bring credential-bearing
  bytes into process memory, as V3 did; do not claim those bytes were never read.
- Report current `MemAvailable`, helper peak RSS and version-child peak RSS.
  Observe them without a new arbitrary free-memory floor. Existing Ubuntu Python,
  `env` and `timeout` pins, root console, home identity and fresh-upload checks
  remain. The helper does not inspect cron, dumps, backup contents, databases,
  Docker or other processes' arguments/environment.

Limits: 25 seconds internal wall time; 35 seconds outer plus three seconds kill
grace; eight seconds for the one version child; 8 KiB child capture and 8 KiB
sanitized receipt; 12 CPU seconds, 48 FDs, no core or regular-file writes. The
version child has a 128 MiB **RSS polling watchdog**, with a kernel peak readback
after exit. This is a responsible stop/measurement boundary, **not a kernel hard
memory limit**. No 128 MiB RLIMIT_AS is set or inherited from a V3 delivery wrapper:
only its launcher function is reused. Go's normal large virtual reservation is
allowed. The intended operation trusts the existing root-owned rclone binary;
it does not purport to sandbox hostile replacement code.

## Execution handoff after approval

The [Chinese instructions](owner-instructions.zh-CN.txt) contain the exact chunks;
the [scope](scope.json) binds helper/template/support/launcher/instruction bytes.
After review, the parent uses its working private Library/file delivery route,
then obtains fresh approval for **this local-only action**. Upload only the named
nonsecret helper to the literal `/tmp/` path, launch once and return the sanitized
receipt privately. Do not upload config/tokens or paste raw `rclone` output.
No ordinary installation or host permission change is needed. A failed or
ambiguous result stops; the operator reviews the available facts rather than
requesting owner troubleshooting or blindly rerunning.

## Practical next remote scope

This advances the [existing OneDrive metadata proposal](../onedrive-existing-metadata-proposal-20261003/README.md).
Its previous mandatory kernel-memory boundary, before-version manual code-review
gate and 384 MiB free-memory floor are **superseded for readiness by this narrowly
scoped local helper**. They must not become indefinite invented blockers.
Use the observed version/hash/drive type and memory facts to bind the small
future metadata operation. Resolve documented defaults against that actual
version; do not equate candidate order with job routing or a config drive ID
with verified target privacy. Existing-user/root path trust and version/hash
readback are sufficient for this diagnostic; this is not malicious-binary testing.

Future account access still needs a fresh reviewed packet and explicit approval.
Keep one in-flight operation, three sequential quota/exact-file invocations,
bounded time/output, and a measured process-memory budget with owned-child
monitoring. An already-available cgroup/systemd transient unit may enforce a
hard memory limit **only when its exact ephemeral creation/retirement is included
in the approved scope**; do not change security or create a unit during this local
check. If no such unit is selected, describe the measurement/watchdog honestly
and assess it against observed available memory; do not require paid resources,
new isolation or a staging stack for these lightweight metadata requests.

Approval must explain existing-account initialization/path metadata and token
refresh: rclone can fetch the configured drive's root item to resolve the exact
`CostFlowBackups` path, and existing OAuth refresh can contact the provider and
replace its stored config using auth temp/`.old` files. Metadata-only describes
the backup/object scope; it cannot promise zero network or zero auth-file writes.
No new login, consent, scopes, account, upload, backup deletion, sharing or
permission change is included. No refresh/account call belongs to this local
helper. Privacy, transfer, encrypted custody, retention and real-data/full-stack
restore stay separate gates.

## Focused evidence

The [qualification](qualification.json) records 15 project tests plus four
subtests and 15 native Ubuntu 22.04/Python 3.10.12 tests without skips, using only
synthetic files and the workspace rclone binary. The native container was
network-disabled, read-only, 256 MiB/one CPU, with a 16 MiB synthetic tmpfs.
Rclone ran `version` with `/dev/null` config only. This does not identify the
server's rclone or qualify production execution/account access. All 18 V1/V2/V3
frozen artifacts remain unchanged. No full product/cluster rerun was relevant.
