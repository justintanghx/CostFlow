# One actual bounded backup precheck

**The fixed check completed once. Recovery was not admitted or run.** After
explicit parent acceptance of the uniquely reviewed final-LF serialization,
the caller bound exactly11668B/SHA256
`9e7f628b321a0ba327cc132834de88cbdbde973fe6b7bff4a169261c5d8f5066`.
It reread and matched all settings, submitted one Invoke with no override fields,
and verified the exact task/document/exit/no-COS/closed output. No command or
grant was changed. The frozen11669B/`a579a1…` packet/helper remains unchanged.
Only this exact EOF variant is accepted; original body, CRLF, extra LF, spaces
and other variants are rejected by this adapter. See [acceptance](wire-acceptance.json)
and [prior syntax/identical-Python/native proof](../backup-check-client-readback-20261003/README.md).

[Actual result](actual-precheck-result.json), observed `2026-10-03T16:41:33.545734Z`:

| Fact | Result |
|---|---|
| Invocation/task | inv-w9f5wwgcvf / invt-w9f5wwgcvg |
| RequestId |8f8a56d1-ea9d-4c3f-b53d-b2eef0b69606 |
| MemAvailable |1,683,107,840B (1.57GiB) |
| Root available/usage |13,969,723,392B (13.01GiB) /66.86% |
| SwapFree |57,344,000B (54.69MiB), of2,147,479,552B |
| Selected daily |blocked: selected_file_unavailable_or_unsafe; no SHA obtained |
| Backup script |989B, stable SHA67892ba789ed7bb5a8d7db828f7f913888ccc8c970de6d3a0289626022df6621 |
| Upload script |480B, stable SHA3af85ba4f7821de4967ffb20970d1338c33491fe7ac5c0019165bf40935aac75 |
| Root/ubuntu cron |stable hashes obtained; zero literal exact-path mentions |
| Deployment floors /restore admission |false /false |

The daily failure deliberately combines unavailable and unsafe-file cases; it
does not prove absence/corruption. No wider search, permission repair, diagnostic
read or retry followed. Zero literal schedule matches do not prove no active
backup/upload schedule. Script token mentions, including `age`, are not encryption
or coverage proof. No decoding, source row/role/file oracle, Docker backing store
or full backup consistency was verified.

The retained new ledger is terminal and consumed, with these exact invocation
and task IDs. Its private execution flag was disabled after completion; the
ledger is retained and cannot auto-resubmit even after success or elapsed time.
No old report ledger or approval was reused. No backup payload, business data
or credential value was printed/copied/transferred. No container/database,
deployment, migration, rollback, new key/storage or CI activation occurred.

[Focused JUnit](focused-tests.xml):345 passed,83 subtests, no skips;10 SDK
deprecation warnings. The original218 restore/deploy/coverage tests already
passed in the prior preparation. Actual checks used the accepted TLS/CA route,
no redirects/netrc, no HTTP/SDK invocation retries, bounded responses/output and
process deadline. [Qualification](qualification.json) records the outstanding
daily-file, decoded archive, full budget, image/startup, controller-loss cleanup
and complete recovery-coverage barriers. The deployment floors remain unchanged
and are separate from a future independently accepted small-restore budget.
