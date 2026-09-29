# CostFlow 2.4.4 source delta patch release

Status: published on 2026-09-29. Production image replacement, signed asset
readback, feed-last promotion, actual shipping upgrade and GitHub finalization
passed. Capacity used the explicit one-time exception recorded below.
The user requested repair, minimum related Gate and release, and explicitly
included Speed Lark, Payment Lark and Ramp. No full Gate or broad V2 performance
implementation is resumed. No paid capacity or migration is planned.

The affected 2.4.3 desktop logged `source delta request exceeds 8 MiB` for
diagnostics ID `1d612163ca1e4b618b5cb7099f0df713`. The public inventory succeeded,
but the desktop encoder rejected the commit before transport. The preceding
2.4.3 ingress patch fixed the separate Nginx 1 MiB rejection and did not qualify
the user's complete large-delta path.

Read-only production inspection found 25,227 active Speed Lark and 4,411 Payment
Lark rows with no content-fingerprint cache entries. The old comparator requested
all uncached bodies. The candidate compares stored content without writes when
that cache is missing/stale, retaining authoritative hash/version/scope checks.
This alone cannot cover genuine large differences: old rows also lack newly
required Lark source identity/timestamp metadata. Those differences are preserved.

Two available original older exports reproduced the size problem independently:
Construction Cost Request, 24,078 rows, 52,343,995 JSON bytes; Payment Request,
4,347 rows, 10,329,428 JSON bytes. They are not the new file from the affected PC.
The candidate lossless envelopes are 5,939,716 and 1,309,284 bytes; complete decoded
payload equality passed. Both remain below the unchanged 8 MiB wire limit.

The inventory advertises compression support. Large commits use bounded
gzip/base64 only after that negotiation. Import authorization precedes server
expansion, capped at 128 MiB; corrupt, trailing and truncated streams fail closed.
Decoded requests use the existing validated model and single atomic transaction.
No row truncation, partial commits, raw-value rewriting or retry workaround occurs.
Ramp retains its dedicated raw-file preview/confirmation and reconciliation path.

Evidence lives in `.codex/source-413-20260929/`, including failed-before-fix
reproductions, original-file size/roundtrip probes, focused JUnit and private
original-file rehearsals. No original artifact or earlier receipt is overwritten.
Production deployment and feed promotion require completed candidate validation,
fresh capacity/backup/rollback preflight and signed immutable assets.

Focused verification: **375 passed**. This includes the bounded encoder/API and
real PostgreSQL regressions, three 40,000-row cold-cache comparisons with exactly
200 changed rows, preserved Lark identity/manual-edit/concurrency rules, both
original Ramp forms through Qt/HTTP/PostgreSQL and an independent complete client,
real Nginx boundaries, and the updated release tooling. Ruff, diff checks and
generated-document consistency passed. The full Gate remains explicitly waived.

Original older Lark files passed the desktop worker/API/PostgreSQL path and all
five authority jobs, followed by two independent complete FLOW readers with
matching rows, presentation, revision, content root and event sequence. Speed
saved 24,076 rows and preserved two source conflicts; Payment saved all 4,347 rows.
Their actual delta requests were 5,939,736 and 1,309,420 bytes. This is isolated
correctness evidence, not production import, real-network GUI performance or
V2 latency qualification. Neither production source data nor its fingerprints
were modified during diagnosis.

Before release approval, read-only production capacity was 14,698,754,048 available bytes
(about 13.69 GiB), 64% root usage, and 608,556,590 backup-directory bytes.
`scripts/production_deploy_gate.py` requires 15 GiB free before an application
deployment and 12 GiB projected free afterward. No deployment, paid expansion,
data deletion or silent capacity-threshold exception had been performed at that
checkpoint; the subsequently approved exception and execution are recorded below.

The immutable signed build and packaged self-test are ready. Source commit:
`fe1c1d3d5046abc653b5dee7af5b77a6c87ea2bc`; tree:
`bf21dd5f6c2266842475aa13d7b6993f6c1b27af`. Source archive SHA-256:
`8611af7148126c0a2a497aa12cf3524d2b894107e4a40ef981084e72f4bdbcf2`.
Artifacts and proposal are under
`C:/Users/thuai/AppData/Local/Temp/CostFlow-244-release-20260929`.
All signed-manifest assets were rehashed; Authenticode is Valid with signer
`91BBE2E6D18AB05DBF80BC02DDE18C358D58E896`. The packaged executable contains the
new transport module, exits 0 with SELFTEST_OK, and has SHA-256
`fd8c43faeabda042d7db96a059f4a893cf4d2da19a358da07062d72ef37c8f4a`.

An additional immutable Linux image test passed actual compressed API/psycopg
commit, idempotent replay and all five authority jobs. The preceding production
image then read the same source bytes successfully; the candidate read them again.
Total focused checks: **376 passed**. Its first rehearsal correctly rejected an
incomplete empty project/supplier baseline; the test was corrected to seed the
project and contract authority through retained routines, with no product or
assertion change. Earlier failure evidence is retained.

Candidate image config ID:
`sha256:9ffbb3dc3598016b496567317431a7beb31570b17e9c6925242b12cd61b3b275`;
archive 112,814,896 bytes, SHA-256
`4e9fd4a54876fb7b1f4a9ccd7716fdcf891c587af8113911e8cb46577f5d2389`.
Rollback is the unchanged production image
`sha256:9abff2effd64af7a63416e8ca6c00fc4dcc31f36ea7544b9fe1a7e5a86ffbcb8`.
Fresh hourly and daily archives passed complete checksum calculation and zstd
validation. The one-time proposed image-only capacity exception is separately
originally marked **not authorized** in `deployment-proposal.json`; that immutable
proposal is retained. The user subsequently approved it with “批准，抓紧发布”.
The one-time 2.4.4 image replacement requires 13 GiB free before, a 1 GiB reserve,
12 GiB projected free afterward, at most 65% usage, fresh readable backups and
exact configuration/current/rollback identities. It does not relax the general
15 GiB policy. No migration, paid expansion or business-data deletion is allowed.

The image-only rollout preserves the compatible 2.4.0 client floor. Release-tail
validation now binds an unchanged floor to the actual new image/deploy receipt
and post-promotion canary, rather than falsely declaring the server unchanged or
raising the floor to force existing clients out. These operating-tool changes
are separate from the frozen signed product candidate; 112 related tail/finalizer
checks passed, including 11 new successful/drift-rejection floor cases. Ten
additional preflight boundary/backup/target/configuration checks passed.

## Completed release

- Signed product/main/annotated `v2.4.4` target:
  `fe1c1d3d5046abc653b5dee7af5b77a6c87ea2bc`; tree
  `bf21dd5f6c2266842475aa13d7b6993f6c1b27af`. Tag object:
  `62872e3c911db6b11bdf40eeb04ef9e42bcb697f`.
- Production API, projection executor and diagnostic-retention services run
  image `sha256:9ffbb3dc3598016b496567317431a7beb31570b17e9c6925242b12cd61b3b275`.
  The previous image and exact original Compose chain remain the rollback.
  Four affected deployed modules match the frozen source byte hashes. Other
  services were not restarted; migration 086, source row count 34,411 and all
  existing switches were retained. Production smoke passed all 36 checks.
- Fresh deployment preflight passed the approved exception, not the original
  15 GiB requirement. Post-deployment available space was 14,611,742,720 bytes
  (13.61 GiB); hourly and daily backups passed SHA-256 and zstd readback. No paid
  expansion, database migration, production business import or data deletion ran.
- COS assets were uploaded without overwriting payloads; the feed was published
  last under its channel lock. Feed SHA-256:
  `cff45d654f63ae151b74abd2a92d081b9b5d76a16d1276aeb895f22b36ce14c6`.
- A fresh Windows Sandbox installed the immutable 2.4.3 Setup, then used its
  real GUI update button. The 1,063,576-byte delta was downloaded, reconstructed
  content matched the signed full package, the native updater applied it and
  automatically restarted 2.4.4. Signature, self-test and second launch passed.
  This was a successful delta route, without full fallback. Sandbox shut down.
- After the canary, live environment and public API both retained client floor
  2.4.0. No additional floor restart or forced floor promotion occurred.
- GitHub Release 398856699 is published and immutable:
  https://github.com/justintanghx/CostFlow/releases/tag/v2.4.4 . All five public
  attachments were fully downloaded and their sizes/SHA-256 matched the signed
  manifest. `terminal.json` reports `passed`.
- GitHub CI run 36528065726 could not start its Windows/PostgreSQL jobs because
  of account payment/spending-limit restrictions. It is **not a CI pass**. No
  billing changes were made. The explicitly authorized focused Gate remains the
  qualification basis; no new full-Gate or V2 performance acceptance is claimed.

The packaging checkout's shallow history was supplemented from the local
repository solely for ancestry verification; source files and signed assets
were unchanged. GitHub tag-based upload initially returned “release not found”
for four assets although the draft existed. Exact numeric-draft-ID HTTP/1 uploads
completed the missing assets after readback, preserving the successful portable
upload. No release/tag/asset was replaced; failed attempt logs remain in the
release directory.

Operating-tool commit `3384ecd6d93069b773eaada2bf87722e6ad5bb78` and this closeout
remain on `codex/costflow-data-path-repair-v2`, separate from the frozen product
source. No `costflow/` code changed after signing, so generated architecture docs
did not need regeneration. Pre-existing `.codex/` and `.costflow-release/` were
preserved. Only the pre-existing shadow PostgreSQL container remains running;
temporary test containers and the canary VM are closed. Release evidence stays
under the recorded release root with the runbook's successor-acceptance/30-day
retention; this task performed no broad cleanup. Broader V2 performance debt and
the original failing PC's exact newer source file remain outside this patch's
verification claims.
