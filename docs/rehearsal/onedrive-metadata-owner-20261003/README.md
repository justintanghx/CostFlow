# Existing OneDrive: one bounded metadata observation

Prepared for parent review and **one fresh owner approval**. No server or
OneDrive account has been called by this workstream. The local prerequisites
are complete as [owner-forwarded observations](owner-local-receipt.json):
`/usr/local/bin/rclone`, v1.74.3, and selected OneDrive Personal drive binding.
There is no further local-only approval cycle or request for technical config
values. The intended host is `lhins-aj1j9uqu`; no independent cloud identity or
console transcript has been obtained.

The reported 78,778,530-byte executable SHA256
`9700aa1273ac73d6d0833c43ba63fe830516422cb131960b8c1a24ced789cba0`
matches the executable member of the official Linux AMD64 release ZIP. Its ZIP
SHA256 `dbee7ccd7a5d617e4ed4cd4555c16669b511abfe8d31164f61be35ac9e999bd2`
matches the official [release checksum asset](https://github.com/rclone/rclone/releases/download/v1.74.3/SHA256SUMS)
and [release asset page](https://github.com/rclone/rclone/releases/expanded_assets/v1.74.3).
Normal HTTPS downloads succeeded without a network-control bypass or retry.
The manifest is PGP clear-signed with SHA1; its signature and the release tag's
signature were **not independently verified**. This is a documented publisher
checksum comparison, not binary/signature qualification of the installed host.
The [source review](source-review.json) binds seven official v1.74.3 Go files.

## One owner action

After the parent reviews [scope.json](scope.json), use the single approval
paragraph in [the Chinese instructions](owner-instructions.zh-CN.txt).
Upload the one **15,760-byte noncredential program**
[costflow-onedrive-metadata-owner-20261003.py](costflow-onedrive-metadata-owner-20261003.py)
to `/tmp/costflow-onedrive-metadata-owner-20261003.py` through the existing
private OrcaTerm connection, then paste [owner.command.txt](owner.command.txt),
one complete **705-byte** command. No split heredoc, helper dependency upload,
new staging directory, installation, permission repair or ten-minute ceremony.
The paste hashes the uploaded bytes and compiles those same bytes in memory.
Ordinary owner/root-owned upload mode 0644 or 0600 is accepted; symlink,
multiple-link or group/world-writable uploads block. The uploaded file remains;
there is no automatic cleanup or technical one-shot latch. One attempt/no retry
is an approval policy. No saved TAT/report-only UID/GID998 authority is reused.

The program SHA256 is
`38efb21d589b62c4bca3a3bf7f1191fb011441a09749d52b1794fa1bf4b0759d`.
It embeds only five unchanged process/identity helpers from the existing
[local identity code](../../../scripts/ops_onedrive_local_identity.py); the
[new narrow template](../../../scripts/ops_onedrive_metadata.py) uses those
helpers directly. This adds an observation runner, not a backup or Graph-client
framework. All earlier approved packets and the larger fallback remain frozen.

## Scope and side effects

At most three sequential existing-rclone processes: account quota, then
`CostFlowBackups/hourly/costflow-20261003-210001.dump.zst`, then
`CostFlowBackups/daily/costflow-20261003.dump.zst` with `--stat --files-only
--no-mimetype`. These old exact keys may be absent; there is no alternate key,
prefix, account, root/sibling listing, recursion, content download/hash,
upload/delete/share or permission operation. A null exact-stat result remains
`not_observed`. A nonzero exit, stderr, malformed result, unsafe or changed
binding, deadline or memory/output boundary stops subsequent calls.

The runner internally checks the executable hash/ordinary root-owned path and
executes that same open fd. It reads at most 64 KiB of the existing private
root-owned config, verifies the selected drive hash/type, and accepts only the
documented default global region when absent, or explicit global. The forwarded
null region did not itself prove absence. Credential-bearing INI bytes remain
in local memory; the wrapper never decodes token JSON or emits credentials.
Existing client ID/secret overrides may be used internally by existing rclone;
custom endpoints, root-folder, tenant, grant-flow, encoding or other nonempty
unreviewed options block before networking. The known owner-writable config
directory trust is retained; normal rclone pathname opens are not an atomic
namespace lock or hostile-user sandbox.

Approval explicitly covers necessary existing drive root-item/path ancestor
bootstrap metadata and existing-authentication maintenance. Three CLI calls
are not three HTTP requests. Personal shared-item paths can reference another
drive; the configured drive hash does not establish destination privacy.
There is no `/me/drive` discovery, config wizard, new OAuth grant/consent/login,
scope expansion, credential export or new account.

Rclone v1.74.3 may refresh the stored grant up to five tries per token source,
normalize an old token format, and privately rewrite the existing config. Its
save uses sibling `rclone.conf<random>` and `rclone.conf.old<random>` files,
preserves mode/group where possible, then renames and normally removes its own
temporary files. With low-level-retries=1, config Save can attempt twice. These
auth-file writes/deletions are distinct from backup deletion. Any stderr blocks
acceptance because Save can log failure without making the CLI exit nonzero.
Current config safety is checked after calls/stop; token persistence remains
unproven and temporary files are not inventoried. An interruption never triggers
wrapper config repair, rotated-token rollback, retry or blind cleanup.

## Limits, output and qualification

120 seconds overall plus three seconds kill grace; 110 seconds internal;
30 seconds per child; CPU 90 seconds, 64 descriptors and no core dump. Child
RSS/HWM polling every 50 ms stops above 224 MiB; parent peak budget is 32 MiB
before/after bounded captures. The combined planned budget is 256 MiB, with
**polling, not a kernel hard memory cap**. Available memory is observed from at most8KiB of `/proc/meminfo` during this run; no further owner check is needed. No Go address-space cap, new free-memory
floor, cgroup/systemd unit or security-setting change. Do not launch another
manual backup/restore/transfer concurrently. Capture is at most 256 KiB per
child/768 KiB total; sanitized output is at most 8 KiB. This is not a wire-byte
cap. Config changes are only approved existing-auth maintenance.

Output contains fixed route/version/executable and drive hashes, observation
time/status, quota bytes/null, the two fixed keys with observed/not_observed,
size and validated RFC3339 mtime preserving nanoseconds, generic error code,
config-changed/current-auth-file-state indicators, aggregate available memory and child RSS. Raw IDs, names,
URLs, token/config values, OAuth responses and provider errors are discarded.
Quota and exact-object results do not accept coverage, privacy, retention,
encrypted transfer, atomic upload or real production/full10-container restore.

[Qualification](qualification.json): 31 focused project tests/29 subtests,
16 native Ubuntu 22.04/Python3.10 tests, and seven
[packaged/official-binary fixture checks](synthetic-results.json) passed.
Native fixtures used networking disabled, read-only rootfs, 256 MiB, one CPU
and 64 PIDs; official CLI destinations were synthetic local files, not OneDrive.
The isolated entry ran with its production limits. Maximum measured child peak
was 62,124,032 bytes in those fixtures; this does not predict remote peak usage.
The native test found and fixed Python3.10 nanosecond timestamp parsing.
No full product/cluster rerun was relevant. Existing e7a82530/Python3.13.7 and
reporter/frozen packets are preserved. Real account/provider behavior and auth
save still require this newly approved owner run; it has not occurred.
