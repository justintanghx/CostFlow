# CostFlow 2.4.5 project profile and import preview repair

**Reopened after the owner's 2026-09-29 report:** S0002 still reverted on the
2.4.5 business terminal. GitHub finalization was stopped during asset upload;
release `399001741` remains a draft and no 2.4.5 final `terminal.json` exists.
The prior focused results below did not close this reproduction: they called
the model directly and missed navigation with an open editor. Read-only
production inspection found S0002 profile revision 3 and no recent mutation.
[The 2.4.6 successor](RELEASE_2_4_6.md) commits the real editor before navigation,
adds the missing keyboard/sidebar regression, and has passed the actual
installed 2.4.5-to-2.4.6 update. COS now serves 2.4.6; the compatible 2.4.5 API
image is retained. Historical checkpoints below are not current release status.

## Published candidate and qualification

The released product source is `336b9983e44f358c4497cf3879104ee278a688bf`,
tree `4e96e7b2867d015f283a9ebbd4b4a13536eca807`. The release archive SHA-256 is
`3cae0ebf78edb6b35863085f021a5a7893edc34c6dcbca3345355a64df836c5e`.
The task branch is `codex/costflow-data-path-repair-v2`. Subsequent commits
`502f0ab715e95f2788355e434ddf6a2d7530d454` and
`4f4a5df80a614120afc006869bb1765d24c3df0f` correct test cancellation injection
and immutable 2.4.4 canary fixture hashes respectively; neither changes product
bytes. Signed assets were built once from the frozen product source.

The user's decision not to confirm an inadequate preview was correct. Absence
of a production submission did not explain or disprove the preview bug. Lark
previews previously reported transport inventory counts without calculating
business additions and updates, and missing UI counts could appear as zero.
Both Lark sources now run the actual reconciliation rules in a read-only
transaction before confirmation. The preview hash binds counts, source,
revision, inventory, changed content, removals, conflicts and mappings; commit
rechecks that binding under its existing locks. Unknown counts are explicitly
unverified, never silently zero. Ramp retains its existing raw-file identity
preview and receives the same missing-count protection. Cancel does not import.
The previous server rejects the preview-only marker, preventing a preview from
becoming a write during rollback.

Project profile repair binds editable cells to profile OCC revisions rather
than financial publication revisions, rejects explicit conflicts correctly,
and prevents navigation from reusing invalidated snapshots. Cost Summary's
four profile fields and Project Info's seven fields are covered. Financial
amounts, permissions, idempotency, raw-source values and project isolation
remain protected.

Evidence root:
`C:/Users/thuai/AppData/Local/Temp/CostFlow-245-preview-release-20260929`.

- `final-focused-qualification.json`: 794 unique passed focused checks and no
  unresolved final failures/skips. The owner explicitly authorized related Gate
  only; this is not a full product Gate or V2 performance acceptance.
- Real Qt, HTTP and PostgreSQL original-source checks: Speed Lark's available
  older file contained 24,078 preview inputs, with 24,076 new records and two
  protected conflicts; reimport had zero new and 24,076 unchanged. Payment Lark
  added 4,347 and its repeat added zero. Ramp Construction (2,196) and Other
  (3,116) exercised the real import entry. Persistence, raw amounts, authority
  publication and independent-client convergence were checked. The user's
  exact 25,288-row file was unavailable and was not imported or declared tested.
- Original failures remain in their receipts: concurrent database job-claim
  checks passed when isolated; Ramp's missing fixture was corrected; the
  30,000-row COPY cancellation test now injects cancellation at the intended
  row instead of timing out during preparation. The 1,251/30,000-row rollback,
  pool, source-amount and retry assertions remain intact and pass. Product
  timeouts and correctness checks were not weakened.
- Actual immutable Linux API image, PostgreSQL, authority jobs, profile edits,
  permission/OCC/idempotency rejections, read-only previews, compressed large
  requests and 2.4.4 rollback compatibility passed. Generated architecture docs
  were updated after the final product shape; later changes are tests/tools/docs.

## Deployment and update evidence

- Production API, projection executor and retention service use image
  `sha256:5583bf034e379bb7c4edca3eda4f15d36ea64307167d366ca441ec156ea25763`.
  Migration 086, eager publication and minimum client 2.4.0 remain unchanged.
  The verified 2.4.4 rollback image is
  `sha256:9ffbb3dc3598016b496567317431a7beb31570b17e9c6925242b12cd61b3b275`.
- Fresh accepted hourly/daily backups and exact target identities were checked.
  Normal 15 GiB free-space qualification was not met. The owner explicitly
  approved this release's 13 GiB before / 1 GiB reserve / 12 GiB projected after
  exception with at most 65% usage. A failed 66% preflight caused no deploy;
  only the hash-verified task transfer archive was removed after image load.
  A fresh preflight then passed at 13.625 GiB. No expansion or paid capacity
  was introduced; local archive and rollback remain available.
- `smoke-public.json`: 36 checks passed against `https://api.costflowx.com`.
  The first smoke used an obsolete protected-environment route and its failure
  is retained. No TLS check was relaxed. Production source rows remained
  34,411; no production business import was performed for these tests.
- COS assets were uploaded and read back before the feed was promoted last.
  Signed Setup SHA-256:
  `93668959de068b78ea93143ae84fec8eecd05a8b8162fd7438e892dbbbd1d200`.
  Feed SHA-256:
  `7f7e92c865c5ce823cbed2b2b040b6fae731737fcfadfa442bc4d20e8f47785f`.
  Signer: `91BBE2E6D18AB05DBF80BC02DDE18C358D58E896`.
- `canary-03.json`: the signed installed 2.4.4 GUI downloaded the public delta,
  applied it, exited and automatically restarted into signed 2.4.5. Package
  contents, installed image, SELFTEST and second-launch activation passed;
  task processes were terminated. Previous canary timeout/startup failures are
  retained. The final attempt ran the unchanged retained guest script once
  after Sandbox's logon bootstrap did not start it. No manual updater apply or
  candidate-file copy replaced the GUI path. Its delta download took about
  three seconds; local package reconstruction took longer while the UI still
  said downloading. This is an observed updater status limitation, not a
  performance acceptance result.
- `floor.json` confirms the unchanged 2.4.0 floor after the canary, without
  configuration writes. GitHub finalization and full asset readback remain
  incomplete following the reopened report above.
- GitHub Actions run `36550403102` for the frozen product commit did not start
  either Windows or PostgreSQL jobs: the provider reported failed account
  payments or a spending limit. CI is not green. Local related checks and the
  real release rehearsal above are the qualification evidence; no payment,
  spending-limit increase or full-Gate substitute was attempted.

The isolated local PostgreSQL container
`costflow-bugfix-release-pg-20260911` was stopped after its tests and zero active
client connections were verified, to release memory for Sandbox. Its data is
preserved. No new worktree was created. Existing `.codex/`, `.costflow-release/`,
source files and earlier receipts remain intact. Ordinary task outputs retain
the seven-day lifecycle and release evidence the successor/30-day lifecycle;
no broad cleanup was performed. V2 performance goals and unrelated backlog
remain outside this bugfix release.

## Historical preparation checkpoint (not the final release state)

The first signed candidate below was withheld after the user clarified that the
import concern was the confirmation preview itself. Its files remain immutable
and were not promoted. The revised candidate also supplies read-only Lark
business-difference previews and fixes missing-count rendering for all sources.

This candidate fixes project profile edits reverting after navigation. It is
not published merely by building or pushing this document.

Cost Summary now binds editable profile cells to the profile revision, rather
than the financial publication revision. A differing displayed profile is
rejected as pending before an editable snapshot can be issued. Navigation only
reuses UI snapshots still current in the runtime. Explicit revision conflicts
are rejected operations instead of remaining in the uncertain-edit slot.

The repair covers project type, cost owner, latest progress and area type in
Cost Summary, plus house type, floor count and living area in Project Info.
Financial publications, permissions, OCC, idempotency and project isolation are
preserved. Production requires the corresponding API image as well as the
desktop update; installing only the desktop cannot repair the server revision.

Qualification follows the owner's explicit related-Gate-only authorization.
The repair commit has 300 focused checks, including real Qt editing, isolated
PostgreSQL, HTTP API, publication, navigation and independent-client convergence.
The 2.4.5 packaging change additionally exercises retained release and source
confirmation checks; no new full Gate or V2 performance acceptance is claimed.
Generated architecture documentation was checked after the final version change.

The reported 25,288-row Speed Lark message is an awaiting-confirmation preview.
The user deliberately did not confirm because the preview was insufficient to
decide whether new data existed. Its zero was an unchanged-content count, while
new/updated business counts were not calculated. No production commit was
expected, and absence of a commit is not evidence against the reported preview
problem. The revised preview now computes differences with the actual commit
rules before asking for confirmation and preserves the two ambiguous workflows.
Speed Lark, Payment Lark and Ramp share the retained confirmation UI; both Lark
sources use the delta route and Ramp uses its raw-file lifecycle.

The current production 2.4.4 image is the rollback. Migration 086, eager
publication and client floor 2.4.0 remain unchanged. Signing, real image
rehearsal, fresh backup/capacity checks, deploy smoke, feed-last promotion and
the actual 2.4.4-to-2.4.5 update canary must complete before release closeout.
The old one-time 2.4.4 capacity exception does not amend the normal 15 GiB gate.

Local immutable evidence root:
`C:/Users/thuai/AppData/Local/Temp/CostFlow-245-release-20260929`.

## First verified candidate, withheld before deployment

- Frozen signed source: `da69334ed8bdf77a62f17aea96b347dc391bccfe`, tree
  `d815f67ddd3c62e29ba5f4fadc624397fee210f6`.
- The focused qualification contains 601 unique passed checks. The initial
  source Qt/PostgreSQL check skipped without DSNs was rerun with the existing
  isolated database and passed; there are no unresolved skips in this set.
  This includes the repair's 300 checks and the related release/import checks.
- The actual immutable Linux image passed four profile edits, authority jobs,
  independent API-client content convergence, stale and forbidden rejections,
  and idempotent replay. Both the 2.4.4 rollback image and the candidate read the
  resulting PostgreSQL data successfully. The Linux rehearsal tests the API
  adapter directly; Windows DPAPI/cache and Qt navigation are covered by the
  Windows tests, not replaced by a plaintext Linux cache.
- Candidate image config ID:
  `sha256:d4490128a019b1f9e558112d2ad68b7a3c972a408173c7297159ef695a115b3c`.
  Portable image archive: 112,817,688 bytes, SHA-256
  `1f959af42142ddbfcd964f7d9290a2931ce23157bfd1a3dc15aecb7140a9f308`.
- Signed local build is ready. Signer:
  `91BBE2E6D18AB05DBF80BC02DDE18C358D58E896`. Setup SHA-256:
  `64d61468b856cc6f2719035367d74986331a4be2f7d50968f32dd0dcbd25485f`.
  The 2.4.4-to-2.4.5 delta is 1,318,326 bytes. These bytes have not been promoted.
  The first build invocation used Windows PowerShell's incompatible decoding;
  the next correctly rejected the default CA, before building. PowerShell 7
  with the previously verified CA then built and signed successfully. All
  failure logs remain; no signing checks were bypassed.
- Fresh public 2.4.4 feed and full-package readback passed. The feed remains
  SHA-256 `cff45d654f63ae151b74abd2a92d081b9b5d76a16d1276aeb895f22b36ce14c6`.
- Read-only production preflight found 13.59 GiB free, 65% usage, migration 086,
  no active jobs, and valid hourly/daily backup checksums and zstd readback.
  **Normal 15 GiB deployment preflight is blocked.** An exact 2.4.5-only proposal
  requests at least 13 GiB before, 1 GiB operation reserve and at least 12 GiB
  projected after, with the same fresh backup/identity checks and a retained
  2.4.4 rollback. No approval is inferred from the old 2.4.4 exception.

No production image, database, feed, tag or GitHub Release has been changed for
2.4.5 at this checkpoint. Deployment smoke, public promotion and the actual GUI
update canary remain pending. No new paid infrastructure or broad cleanup ran.
