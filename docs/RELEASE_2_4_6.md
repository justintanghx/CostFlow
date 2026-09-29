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
claimed.

## Signed candidate and installed update

Frozen product source is `095e488d85ac9c5540d8383992054922af42d2c0`, tree
`e7efa735282a5598063b797b9fc00ce9c0868eb9`, on
`codex/costflow-data-path-repair-v2`. Source archive SHA-256 is
`b057b8ec79ccb10913f699d41bf9c0ab3e7f9eac806b4a30baf870301c2ba80a`.
Subsequent release closeout documentation does not change those immutable bytes.

Evidence root:
`C:/Users/thuai/AppData/Local/Temp/CostFlow-246-release-20260929`.
The signed build and packaged SELFTEST_OK passed. Signer thumbprint is
`91BBE2E6D18AB05DBF80BC02DDE18C358D58E896`; installed CostFlow.exe SHA-256 is
`8931a9420e9c20abfade8d635f937377970491a1f43f32232cbc3834c4197b95`.
Public COS assets were uploaded once, read back by hash, and the feed promoted
last. Feed SHA-256 is
`54040f6e3eccb5427d4d1eb88867bbdd29df39c18e8c98ab0977be0b49d7dafb`.
The previous signed 2.4.5 feed, full package and Setup remain rollback inputs.

`canary.json` passed at 2026-09-29T11:14:08Z. In Windows Sandbox, the actual
signed 2.4.5 Setup installed the baseline; clicking the shipping application's
Update Now button downloaded the public 1,227,352-byte delta, reconstructed the
package, applied it and automatically restarted 2.4.6. Package content,
installed executable hash/signature, SELFTEST_OK and second-launch foreground
behavior passed. No manual Update.exe apply or candidate-file replacement
substituted for the GUI update. The test's processes and Sandbox were closed.

Earlier failed attempts remain evidence: the first correctly rejected an
updater input from an older baseline; the second lost its guest connection,
needed a guarded bootstrap of the unchanged runner, and reached the unchanged
20-minute host limit before completing. The final run used the exact updater
installed by signed 2.4.5, capped the guest at 3 GiB and disabled virtual GPU.
Its original runner started normally; no correctness assertion or timeout was
relaxed. Diagnostic logs showed delta download completed in three seconds;
subsequent time was local package reconstruction, not continuing network download.

`floor-retained.json` independently read back the existing image and minimum
client 2.4.0 after the canary, without production writes or restart. The initial
floor receipt selected the image-deployment mode instead of retained-server
mode and was rejected before Git/GitHub mutations; it is preserved separately.
GitHub publication and final main/tag/asset readback passed. Release
[`v2.4.6`](https://github.com/justintanghx/CostFlow/releases/tag/v2.4.6)
(`399073136`) is public and not a prerelease. All five assets were downloaded
in full and matched the signed local SHA-256 values. Initial GitHub range
downloads failed; recovery used fresh download links, retained only verified
previously downloaded byte ranges and preserved the failed attempt. No remote
asset was replaced. `terminal.json` reports `terminal_status: passed` and binds
the source, assets, feed, installed update, retained server/floor, main and tag.
The annotated tag object is `1b03f1173239b27f833b4521fbe532b53a722fec`, targeting
the frozen product commit above. The task branch and main receive the final
documentation commit separately; the tag and signed assets remain frozen.

| Public asset | Bytes | SHA-256 |
| --- | ---: | --- |
| CostFlow-win-Setup-2.4.6.exe | 184105920 | `dce2316f36870ea002a5e7bd7c7b375ca763c6c2d08f88c91df766a58f58a001` |
| CostFlow-win-Portable-2.4.6.zip | 179634808 | `0c0546e55d5383864c2207b3abeae8d330fd96cc20371af096687b9084ccc3b4` |
| CostFlow-Full-Setup-2.4.6.exe | 181145936 | `f56518ae523b162c1bb784ffa77ea2662eee5a7a5d4dfa4ffb2fc8652ed45dce` |
| CostFlow-2.4.6-1666f93cd34c-full.nupkg | 179636019 | `1666f93cd34c6aa7de09b2015dfc7625070e8f20791faa0d96bbfe4c65f9b814` |
| CostFlow-2.4.6-8dec65e1c8a7-delta.nupkg | 1227352 | `8dec65e1c8a7d0dba67d710794010c2b0f1e0ff4a3139d0aeac34c2a401f4e04` |

## Qualification boundaries and resource closeout

GitHub Actions run `36561153774` is red because the `postgres-linux` and
`windows-checks` jobs were not started: GitHub reported failed account payments
or a spending-limit restriction. Their annotations were read directly. This is
not a CI pass and no billing or spending settings were changed. The local
293-check focused qualification and real Windows update evidence stand
separately; no full product Gate was requested or claimed.

The local PostgreSQL test container `costflow-bugfix-release-pg-20260911` was
stopped after tests with its data retained. Owned Sandbox processes were closed;
the primary checkout, `.codex/`, `.costflow-release/`, prior release evidence and
source inputs were preserved. No new Git worktree, paid capacity, production
business-data write, server deployment, database migration or broad cleanup ran.
Build/test evidence remains under the existing retention policy; no user files
were removed. DEVELOPMENT and generated SYMBOLS were refreshed after the final
product edit; this closeout is documentation only.

This closes the reproduced open-editor navigation defect, not all V2
performance work. The user's exact 25,288-row Speed Lark file was not provided
for this reproduction; its final import result is not claimed by this release.
