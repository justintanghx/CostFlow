# CostFlow 2.4.5 project profile editing repair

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

The reported 25,288-row Speed Lark message is an awaiting-confirmation preview,
not an inserted-row result. Read-only production inspection found no mutation
for `source_speed_lark-cd813ca5f0894a1a8ecda74fb107bc2c`. The two ambiguous Lark
workflows remain protected. The exact newer file and a completed confirmation
result are not available, so that user's final import outcome is unverified.
Speed Lark, Payment Lark and Ramp share the retained confirmation UI; both Lark
sources use the delta route and Ramp uses its raw-file lifecycle.

The current production 2.4.4 image is the rollback. Migration 086, eager
publication and client floor 2.4.0 remain unchanged. Signing, real image
rehearsal, fresh backup/capacity checks, deploy smoke, feed-last promotion and
the actual 2.4.4-to-2.4.5 update canary must complete before release closeout.
The old one-time 2.4.4 capacity exception does not amend the normal 15 GiB gate.

Local immutable evidence root:
`C:/Users/thuai/AppData/Local/Temp/CostFlow-245-release-20260929`.
