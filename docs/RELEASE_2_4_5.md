# CostFlow 2.4.5 project profile editing repair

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
