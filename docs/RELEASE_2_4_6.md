# CostFlow 2.4.6 open-editor navigation repair

The owner reproduced S0002 profile edits reverting in the already distributed
2.4.5 desktop. Read-only production inspection found profile revision 3 and no
new edit mutations for that project. This was not explained by an old client.
The incomplete GitHub 2.4.5 finalization was held at draft release 399001741;
already distributed signed files and the server were not overwritten.

The earlier regression called `GridModel.setData` directly. A real keyboard
regression now proves that Return saved correctly, while clicking the sidebar
with an open QLineEdit discarded the typed value, sent no mutation and showed
the old value after navigation. Both Cost Summary and Project Info failed.
The navigation probe observed the editor still in `EditingState` at entry.

The shared grid now commits its active editor through the ordinary delegate
and cell-edit signal before navigation changes view or project-scope metadata.
Sidebar, scoped navigation and direct view changes use that same operation.
The existing permission, validation, OCC, idempotency, accurate-amount and
publication contracts remain in force. Escape cancels without saving; no new
local business authority or retry bypass is introduced.

Focused evidence is under
`C:/Users/thuai/AppData/Local/Temp/CostFlow-profile-reopen-20260929`.
The original failures and navigation probe are retained. `editor-fixed.xml`
passed all six original/model/keyboard/sidebar scenarios; `editor-extra.xml`
passed six keyboard/Escape/direct-view/scoped-entry scenarios. Together these
cover ten unique cases, three reported fields in both views, persisted values,
revisits, independent clients, stale/OCC rejection, forbidden scope and replay.
The dedicated loopback PostgreSQL container and roles were prepared locally;
no production business values were changed for diagnosis or testing.
`related-gate.xml` additionally passed 283 related grid, navigation, read-only,
PostgreSQL and release-tool checks. Together with the ten unique edit scenarios
this is 293 passed focused checks; initial environment and reproduction failures
remain separately recorded, rather than relabelled as passing runs.

This is a desktop-only successor to 2.4.5. The compatible API image
`sha256:5583bf034e379bb7c4edca3eda4f15d36ea64307167d366ca441ec156ea25763`,
migration 086, eager publication and minimum client 2.4.0 are retained. Related
Gate only is authorized; no full product Gate or V2 performance acceptance is
claimed. Signed packaging, public promotion and a real installed 2.4.5-to-2.4.6
update still require their final evidence before this release is complete.
