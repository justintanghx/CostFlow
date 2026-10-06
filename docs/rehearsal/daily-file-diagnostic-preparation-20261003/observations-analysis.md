# Selected daily file: evidence and bounded next diagnostic

Static review at preparation commit `29cbc365a0358571e61b1a93775e03c5886bde10`.
This analysis uses repository evidence only. It performs no production call,
retry, command modification, credential access, permission repair or restore.
The consumed precheck approval and ledger remain consumed; this proposed
diagnostic needs its own exact reviewed execution binding before any invocation.

## What the observations establish

The [actual precheck](../backup-precheck-result-20261003/actual-precheck-result.json)
completed once at `2026-10-03T16:41:33.545734Z`, using the accepted 11,668-byte
EOF serialization, SHA256
`9e7f628b321a0ba327cc132834de88cbdbde973fe6b7bff4a169261c5d8f5066`.
Its selected literal path, `/opt/costflow/backups/daily/costflow-20261003.dump.zst`,
returned only `selected_file_unavailable_or_unsafe`. No daily hash was obtained.
The outer success means the bounded observation completed, not that this file
was absent, corrupt, or suitable for recovery. Restore admission remained false.

| Installed observation | Meaning and limit |
|---|---|
| Backup script: 989 bytes; SHA256 `67892ba789ed7bb5a8d7db828f7f913888ccc8c970de6d3a0289626022df6621` | Stable trusted content read during this check; same hash as the earlier owner-forwarded V3 receipt. |
| Upload script: 480 bytes; SHA256 `3af85ba4f7821de4967ffb20970d1338c33491fe7ac5c0019165bf40935aac75` | Same bounded identity result and prior hash match. |
| Backup mentions `pg_dump`, `zstd`; upload mentions `age`, `rclone` | Substrings occur somewhere in the scripts; comments, variable values and flags can match. They do not prove executed commands, compression or encryption. In particular, `--min-age` contains `age`. |
| Neither script mentions `pg_dumpall` or `_supabase` | Those literal substrings were absent. Globals, schema coverage and role/ACL handling cannot be inferred. |
| Root cron: 294 bytes; SHA256 `e1f699db10c107e72a036839dba2b116f5dd256a10a78ce23560ed012792ba25`; ubuntu cron: 251 bytes; SHA256 `213ba5876e3cc2fa860663b8b7a3e0f84ba201dfb9b11b9d8154e757445defa6` | Stable readable user-cron files; these are new hashes, not a comparison with V3, which deliberately did not read cron contents. |
| Both cron parsers report `observed`, with zero exact-path mentions | No recognized literal token for the two selected script paths matched the narrow parser. Relative paths, variables, wrappers, shell punctuation, other scripts, named cron fields, system cron and systemd timers are not excluded. This is not proof that scheduling stopped. |

The [V3 receipt](../owner-backup-metadata-v3-result-20261003/owner-forwarded-receipt.json)
is a sanitized owner-forwarded normalization, not independently obtained raw
console evidence. At `13:33:13Z` it reported one daily-directory entry:
`costflow-20261003.dump.zst`, 174,699,150 bytes, root-owned, mode 0644,
mtime `2026-10-02T16:01:07Z`. Those were explicitly untrusted, non-atomic stats;
no dump body, complete hash, checksum assertion or capture completion was verified.
Matching script hashes support identical bytes at the two observation times,
not uninterrupted identity or unchanged scheduling between them.

The installed script contents are not available in these retained results.
Current repository [backup.sh](../../../admin_service/backup.sh) is 9,575 bytes,
SHA256 `e0d3f8aa61ce9c0ec2322998fc9dc635ba9f511b9c822ad0ba6b8bef2ff636e1`;
[onedrive-upload.sh](../../../admin_service/onedrive-upload.sh) is 2,205 bytes,
SHA256 `116ac8d5af2ea02c8afa47da19f5c15b258f6ad6a14490189de680acdd2ab2ca`.
Neither matches its installed counterpart. The repository legacy path uses
shell `date`, hourly `.dump.tmp` then `mv`, midnight daily `.dump` copy, 14/60-day
local retention and rclone copy. Its upload comments describe `/etc/cron.d`
scheduling, outside the checked user-cron files. These are repository behavior
and useful counterexamples, not evidence of installed behavior or its timezone.

## Rotation is a hypothesis, not the root cause

`2026-10-03T16:41:33Z` is **Shanghai October 4, 00:41:33**. The earlier daily
mtime corresponds to Shanghai October 3, 00:01:07 and would be about 24.674 hours
old at the later check. The observed names/times are consistent with UTC+08
naming. A singleton daily directory and the intervening local midnight make
replacement or rotation to an October 4 name plausible. They do not establish
host timezone, rotation policy, deletion, the current directory contents, or
why the October 3 reader failed. A changed directory, permissions, owner,
link count, size, race or I/O failure remains possible.

## Original failure envelope

The frozen [reader](../../../scripts/ops_same_host_restore_preflight.py) collapses
all selected-file exceptions into the same error. Its possible failing stages are:

| Stage | Predicates or operations that could fail |
|---|---|
| Root and ancestor walk | Directory opens/fstats; no symlink traversal; root UID 0 and no mode 0022; ordinary ancestors UID 0 or 1000 and no mode 0022. Daily paths receive no cron-spool exception. |
| Leaf open | Exact basename with `O_NOFOLLOW`, `O_NONBLOCK`, `O_NOATIME`; absence, access denial, symlink, descriptor limits or filesystem errors can reject. |
| Initial leaf fstat | Regular file, UID 0, mode not 0022, exactly one link, positive size no greater than 256 MiB. GID is unrestricted; mode 0644 itself is permitted. |
| Streaming read | Read/hash errors, growth beyond the cap, short/changed size or changed FD identity. |
| Final revalidation | Full ancestor rewalk/comparison and matching leaf dev/inode/size/nanosecond times/owner/group/mode/link count. |

The original reader has **no age predicate** and does not reject an unrecognized
format header. Its comparison with the forwarded 174,699,150-byte size is an
output flag, not a rejection gate. Therefore age, `.zst` labeling, failed decompression or archive
corruption cannot be identified as the cause from this result. It never attempted
decompression or restore. Later successful script reads show common ancestors
were usable later, not that the daily ancestors were safe at the failed read.

## Proposed selection rule and exact next evidence

Use one captured UTC time and fixed UTC+08 to derive valid today/previous dates;
do not consult shell timezone or environment. Limit the directory scan to 16
examined entries, including unrelated names. Emit names only for the exact two
dated `.dump.zst` basenames and their `.partial`/`.tmp` suffixes. An incomplete
scan, budget overflow or listing error must be visible and block selection.
Absence must be exact no-follow `ENOENT` under the trusted stable directory,
not an omitted or truncated listing row.

Prefer today. Choose previous only when today's full name is absent and no
current-day partial/tmp exists. Never fall back after a present current file
fails trust, size, age, identity or I/O checks. Also block a previous candidate
with its own partial/tmp present; a partial's age does not authorize ignoring it.
Validate root ownership, regular type, one link, no mode 0022, positive size
through 256 MiB, mtime age through 26 hours and future skew through 60 seconds.
Freeze the date decision for the operation and state its capture time explicitly.

Report only fixed phase labels, bounded numeric errno, numeric stat facts and
enumerated predicate outcomes. Rewalk and bind the full trusted ancestor chain
and compare full leaf/FD identities before and after content access. Recheck
selected-name/partial conditions after hashing to expose rotation during the
observation. Hash **at most one file**, including failed attempts; no second-file
retry after a read failure. The historical fixed October 3 singleton may be
stat-only and deduplicated when it overlaps today/previous; it cannot become an
extra fallback or content read.

That exact diagnostic can distinguish absent, unsafe, oversized, stale,
in-progress, changed and unavailable stages without raw error text, targets,
commands or dump bytes. Its hash remains a non-atomic content observation with
coverage and capture completion unknown. Installed capture/retention/timezone
rules and effective scheduling would still require separately scoped,
sanitized owner evidence; neither the directory diagnostic nor repository
scripts establish them.
