# Accepted live fixed host report — 2026-10-05

The current delegation authorized one execution of the existing Shanghai
`cmd-im4yg8hw` on `lhins-aj1j9uqu`. The existing injected credential mechanism
and network route actually worked. A separate authenticated settings read
matched the exact body and every required setting before the fixed report
adapter submitted one invocation. No terminal command needed to be relayed by
the owner. This establishes this on-demand read path in the observed environment;
it does not establish future credential/route/state continuity or broader access.

## Inspectable nonsecret evidence

- [host-inventory.report.json](host-inventory.report.json) is the accepted helper's
  exact compact ASCII JSON plus LF: **2,795 bytes**, SHA-256
  **a1584aa42a2cae18427975ddd6cc404a44a6c267436230e291d6e89ca755d803**.
- [observation.summary.json](observation.summary.json) binds time, command,
  invocation, task, RequestIds, source identity and limits. The executed adapter
  was from `aebb33e6f442656f26a616b02662528f0431f7d2`, tree
  `122aa7d16b737bff314c2bbb586e8994e3f6f76e`, rather than this subsequent
  documentation candidate. Its file SHA-256 is
  `72b384f9852453ad68c1a9161c7e4985e777136dce1730b9922f690a656b7eef`.
- [minimum-gap-analysis.json](minimum-gap-analysis.json) records offline capacity
  comparison, the existing Content proposal and the consumed old ledger.

Report UTC: **2026-10-05T04:26:37Z**. Invocation **inv-u9h4ru0nx7**;
task **invt-u9h4ru0nx8**. Settings preflight RequestId
`4d94b569-1307-4e8e-949d-82c2fa5b783c`; result-read RequestId
`660da7ce-8a8a-41c3-bc3a-ee5739ac9c77`. Overall calls: two DescribeCommands,
one InvokeCommand, two DescribeInvocationTasks. No invocation retry, redirect,
COS upload, backup-command invocation, command/grant change or paid resource
creation occurred. Normal TLS used the existing system CA without changes.

The verified command SHA-256 is
`5d1e40859ed3c4bef70117c0a9925b59c13a79268f8cc64de4b32c86ba3e0320`;
the installed report routine SHA-256 is
`13d581e1267786686892eb89667334473622715cf587fd4f2770191d78c02f6e`.
Only the closed public report and selected sanitized audit facts are published.
Environment, credential values, private activation, raw SDK responses/logs,
command documents and DB/backup payloads remain excluded. The original private
receipt SHA-256 is
`363a24b6751a27d315922483d4521867ed0baea3de8f95a241ace22e843bf590`;
that receipt is not copied here. Private transient output expires after seven
days; durable local report/backup lock and attempt records must be preserved.

## Observed capacity and container identity

| Host field | Value |
| --- | --- |
| CPU | 4; one-second sample 31.91% |
| MemTotal / MemAvailable | 3,564,593,152 / 1,743,695,872 bytes |
| Root total / available | 42,156,257,280 / 13,888,229,376 bytes |
| SwapTotal / SwapFree | 2,147,479,552 / 266,240 bytes |
| Containers | 10 running; five healthy, five health=none |
| Recovery metadata | not_supplied; coverage_verified=false |

The full report binds all ten image IDs and per-container samples. DB/Auth/Kong/
REST IDs match the four IDs in the retained October 3 owner-reported baseline.
The other six now have fresh observed identities; the retained baseline did not
provide their IDs. Image ID does not establish registry RepoDigest, platform,
package version, deployed source or configuration provenance. A process health
state is not application, migration or restore acceptance.

The observed root free space is **12.934422 GiB**, usage **67.06%**. Comparison
with the existing **full ten-service deployment** floors of **15 GiB minimum
free / 65% maximum usage** fails both; the deployment-floor shortfall is
**2,217,897,984 bytes**. This is a calculation from this timestamped snapshot,
not a fresh action-time preflight. These deployment floors do **not** gate a
read-only metadata observation or determine whether a bounded single-database
restore can fit. The successful report itself was a read-only observation.

A single-database decode/temporary restore uses the existing
[measured resource worksheet](../daily-diagnostic-owner-update-proposal-20261003/resource-model.json)
and [bounded diagnostic budget](../../SAME_HOST_RESTORE_DIAGNOSTIC_PREPARATION.md):
actual compressed and decoded sizes, retained live artifacts, PGDATA/WAL/index
peak, cached image/writable/config overhead, measured host memory load and
accepted production reserves. Exclusive sequential stages may use the maximum
of measured stage peaks; retained artifacts still count, and an existing source
already reflected in free space is not counted twice. Tmpfs PGDATA counts within
the container memory cap. Synthetic reserve examples and maximum allowed sizes
are not measured production needs. Fresh resources, unchanged isolation/caps
and the accepted per-operation budget must pass before mutation and throughout
execution. Missing measurements leave feasibility undetermined; neither this
snapshot nor the deployment floors imply that the single-database path is
impossible or that new resources must be purchased. Incremental resource spend
remains zero. No deployment threshold is relaxed, cleanup performed or restore
authorized by this evidence package.

## Minimum missing facts and the already-prepared Content update

`cmd-im4yg8hw` already supplies host resources and fixed-container image/state/
health facts. Its optional metadata is absent. The minimum next recovery facts
are source DB scope/fingerprint and migration-ledger identity; completed capture
time/bytes/hash/source binding and independent readback; coverage of every DB,
globals, files/attachments, configuration and decryption custody; exact current/
rollback image/config binding; independent BUSINESS oracle and approved distinct
target. Reuse the canonical four discovery bundles rather than expanding this
report into a root shell, SQL, Docker exec/full-inspect or path-selection API.

The [existing deferred operator package](../daily-diagnostic-owner-update-proposal-20261003/README.md)
can improve one smaller fact: today's Shanghai daily file, or yesterday's only
when today's is explicitly absent. It provides fixed candidate names,
mode/owner/link/size/mtime facts, bounded SHA-256/format/stable identity, selection
reason and precise failure predicates/errno. A current unsafe file, incomplete
marker, changing path or more than 16 directory entries blocks observation.
At most one selected file, bounded to 256 MiB, is hashed; returned output is
bounded to 8 KiB. `restore_admitted` always remains false.

Its exact new Content is **20,497 bytes**, SHA-256
**76849a4fe0258864f7c1212287f05782b9bf22b3b15cdb2179910cc68073fc5a**,
without final LF; the prepared Base64 has **27,332 bytes**. The prepared request
contains only `CommandId=cmd-580w5nc8` and Content. The official
[ModifyCommand API](https://cloud.tencent.com/document/api/1340/52677), checked
October 5, permits Base64 Content up to 64 KB. Preserve root, `/`, Timeout=50,
disabled parameters and empty COS output, and read back all of them. The
child's existing scope provides no ModifyCommand authority; no grant expansion
is proposed. This follow-up neither reads current backup-command settings nor
asserts the prepared new body is installed.

This proposal does **not** provide hourly metadata, a proven completed_at,
archive readability/decode, source/catalog/ledger capture, global/files/key
coverage, remote copy verification or retention. A selected daily file is not
proof of the latest completed consistent backup. It neither writes the host
inventory's optional recovery-metadata file nor updates that file's approval
hash; `cmd-im4yg8hw` remains unchanged. Complete recovery evidence still needs
the retained [recovery definition](../../RESTORE_PORTABILITY_PREPARATION.md).

## Why the old ledger cannot be reused

The saved original `costflow.fixed_backup_check_attempt.v1` record has
`submitted_at=1791045692` (**2026-10-03T16:41:32Z**), invocation
**inv-w9f5wwgcvf**, task **invt-w9f5wwgcvg**, `terminal=true`, `blocked=false`.
Its exact saved bytes hash to
`284c73d0bc5bc2fb8eeef620a94b8d97d76b48a632144ee53dc51787d8f01ab6`.
The record and activation were only inspected locally; neither was changed.

`OneShotGuard.__enter__` and `reserve` reject any non-null submitted_at.
`blocked=false` means the old attempt ended normally, not that another launch
is available. A Content change or Content rollback does not renew that approval.
Never clear, replace, copy-to-new-directory, delete or replay the old record.

The prepared DailyOneShotGuard uses the same existing backup-check.lock and a
separate hash-named version record, with automatic initialization disabled:
`backup-check-76849a4fe0258864f7c1212287f05782b9bf22b3b15cdb2179910cc68073fc5a.state.json`.
It requires the original consumed successful terminal record, exact accepted
directory/new-record device and inode, and new explicit body/operation acceptance.
The old-body approval is rejected by the new activation profile. The new record
is consumed durably before submission; ambiguity never permits a retry. No new
version record or activation was provisioned in this follow-up.

## One minimum future operator window

1. Through the already-authorized owner channel, describe the old backup command
   and require its exact accepted 11,668-byte wire body/hash and settings; stop
   on unknown newer Content. Review the prepared Content-only update and its
   rollback bytes, without changing any grant or other command setting.
2. Only after approval, update Content and read back exact bytes/hash/settings.
   Do not invoke automatically. Separately accept one bounded observation of
   this exact version; exclusively provision its prepared ledger under the
   existing private directory and bind the private activation to the existing
   route/grant/shared lock and actual directory/ledger identity. Preserve old state.
3. After those gates, use the existing daily-diagnostic profile for one
   observation. Treat partial_observation as incomplete file evidence. Report
   deployment-floor results separately; a failed deployment floor does not
   block this read-only metadata observation or reject a single-database budget.
   No repair, transfer, decode, restore, deployment or retry follows.

This is a recommendation for a consolidated later decision, not authorization
to perform those steps now. Existing encrypted private transfer/retention and
full restore inputs remain in their canonical workflows, without new keys,
destinations, paid infrastructure or a second backup framework.

## Offline publication checks

The report bytes matched the saved successful observation and passed the executed
adapter's original validator using the original dispatch/result time window.
All JSON and local documentation links passed; credential-value exclusion and
unchanged old-ledger/body hashes passed. The retained inert reference validated
with ready=false and production_parity=unverified. The daily caller's inactive
dry run returned the exact prepared hash with zero network calls or credential
access. Scripts, tests, runtime inputs, requirements and workflows are unchanged;
no full product/native/CI rerun was needed for this documentation-only publication.
All 13 workflow push filters exclude this ordinary prep branch.
