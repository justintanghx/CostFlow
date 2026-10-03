# Preferred local prerequisite: two short independent pastes

Use these two complete commands instead of a helper upload. Parent review and
fresh approval for **one execution of each** remain required. The existing
owner-selected private OrcaTerm connection targets `lhins-aj1j9uqu`; this is not
an observed cloud identity. No staging/upload, installation, permission change,
new launcher, cgroup unit or account operation is involved.

1. [Binary/stat/hash/version paste](binary.command.txt): **880 ASCII bytes**,
   12 seconds plus two seconds kill grace. Select `/usr/local/bin/rclone` if
   present, otherwise `/usr/bin/rclone`; an unsafe first candidate stops rather
   than silently executing another. Require a root-owned regular executable,
   no symlink/group/world write, one link and at most 256 MiB. Stream SHA256,
   then invoke only `--config /dev/null version` with closed stdin and cleared
   environment. Return a strict first-line version under 100 characters; discard
   other version stdout/stderr. There is no `--check`: [rclone documents that
   flag as an online version check](https://rclone.org/commands/rclone_version/).
2. [Selected config paste](config.command.txt): **895 ASCII bytes**, eight seconds
   plus two seconds kill grace. Open only the known home/config chain through
   no-follow directory descriptors and the `rclone.conf` leaf without following
   links or blocking on a special file. Require exactly root:1000, ordinary
   mode 0600, one link and at most 64 KiB. Repeated fd stats exclude read-atime
   changes. Parse only for the selected `onedrive` section's allowlisted output.
   Raw INI parsing reads bounded credential-bearing bytes, but does not decode
   OAuth token JSON or authenticate with it. Never print raw config, tokens,
   private IDs, unrequested values or exception text. Linux flags 196608 mean
   `O_DIRECTORY|O_NOFOLLOW`; 133120 mean `O_NOFOLLOW|O_NONBLOCK` (read-only is zero).

Both commands are complete, independent pastes; wait for the first result before
the second. They are not two halves of a heredoc/launcher. The
[Chinese instructions](owner-instructions.zh-CN.txt) include the exact text and
approval wording. No Library file upload or ten-minute fresh-upload ceremony is
needed. A timeout, missing field, unsafe result or `blocked` ends this check;
do not fix permissions, retry or broaden paths automatically.

## Exact safe output

| Command | Field | Meaning |
| --- | --- | --- |
| Binary | `binary` | One of the two fixed candidate paths |
| Binary | `stat` | `UID:GID:octal-mode:links:bytes:mtime-epoch-seconds:ctime-epoch-seconds:inode` |
| Binary | standard SHA256 line | 64 hex characters and the same fixed path |
| Binary | `version` | Strict `rclone v...` first line, or `unavailable` |
| Binary | `stat_unchanged` | Repeated coarse stat tuple matched: `yes`/`no` |
| Binary | error status | `absent`, `unsafe`, or `sha256=unavailable` when relevant |
| Config | `type` | `onedrive` or JSON null |
| Config | `drive_type` | `personal`, `business`, `documentLibrary` or null |
| Config | `region` | `global`, `us`, `cn`, `de` or null; missing is not guessed |
| Config | `drive_id_sha256` | SHA256 of selected configured ID, or null |
| Config failure | `status` | Only `blocked`; no raw error/config |

This is a small diagnostic, not an atomic snapshot or hostile-binary sandbox.
Binary stat/hash/version are sequential; the shell's final repeated stat uses
second-resolution times. The version pipeline does not certify the child's exit
zero. The config comparison is fd-local with normal stat time resolution, not
a namespace lock; root-folder/endpoint override values are not inventoried.
Missing values remain unknown. Do not claim effective cron PATH, installed job
routing, account validity, remote destination/privacy, quota, backup acceptance
or recovery. The unchanged [larger packet](../onedrive-local-identity-owner-20261003/README.md)
is a fallback for a specific diagnosed need, not the default owner action.

No Go address-space cap or new free-memory floor is imposed. The bounded local
version workload and 64 KiB parser replace the previous ceremony; no production
security setting is changed. The later OneDrive metadata action still needs its
own approval explaining unavoidable provider root/path initialization and
possible renewal of the **existing** stored grant/config. No upload, backup
deletion, sharing, new login or permission is authorized here.

## Focused validation

[Qualification](qualification.json) records eleven exact-command cases in the
existing network-disabled Ubuntu 22.04/Python 3.10.12 test environment. These
cover successful binary/config output, unrelated-secret redaction, nonprivate
mode, wrong group, oversized/malformed/duplicate/missing config, and symlink or
unsafe executable boundaries. The existing Debian `rclone 1.60.1+dfsg-4` binary
matched its installed package MD5 record; stdout reports `v1.60.1-DEV`. The official
upstream-release download was proxy-blocked with 403 before content was fetched;
no retries/bypass or upstream-release authenticity claim. This is a fixture
binary observation, not the actual server version. No full-suite/cluster rerun
or production/account call was performed. Earlier approved packets stay unchanged.
