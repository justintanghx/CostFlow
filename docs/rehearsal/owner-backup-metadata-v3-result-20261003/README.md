# Owner-forwarded V3 observation, 2026-10-03

The parent forwarded owner event `Sentinel_6752a60c89b88191bb1a48f990db5565`,
observed **13:33:13 UTC** and received at **13:34 UTC**. The
[sanitized normalization](owner-forwarded-receipt.json) records only forwarded
facts and explicit limitations. This workstream did not invoke the server or
obtain an independent console/cloud transcript. The configured instance ID in
the probe is an intended target, not an observed cloud identity.

The reported probe SHA256 `1beb99571918d13d5e7f1c717c03f5e802857533eabe6f68596f53f1608d56ec`
matches the frozen 42,429-byte [V3 source](../../../scripts/ops_backup_metadata_v3.py)
and [prepared scope](../../ops_backup_metadata_owner_v3.scope.json) at
`9bff9acbd7f72ecd2319ddaaf7612fbe744312a2`. The prepared owner package is
64,448 bytes, SHA256 `58c4a486accc65fa2b9af7f91780e342fe272437044119e0f8bdff88f9bbc48e`.
That package hash is a local preparation binding; it was not separately reported
as an execution observation. Original V1/V2/V3 approved program, launcher,
instructions and scope files remain unchanged. This receipt consumes the one
V3 execution approval and grants no retry or remote execution.

The reported `partial_observation` had no errors and no detail truncation.
It established useful bounded local observations: three script hashes,
the declared `onedrive:CostFlowBackups` route, a root:1000/0600 existing config
with alias/type `onedrive`, stat-only user-cron permissions, and four backup
filename/size/mtime observations across three directories. It scanned nine
entries and read 4,105 text bytes. Matching sidecars were absent. The home
artifact was mode 0664 and explicitly untrusted for content access.

All artifact observations remain untrusted stats, not atomic snapshots.
No dump or sidecar contents were read, no artifact SHA256 or capture completion
was established, and the filenames/mtime do not establish backup freshness.
System/user cron contents remain unread, so an installed default declaration
does not prove the effective scheduled route. Rclone version/hash, drive ID,
region, overrides, account validity, remote quota, privacy and recovery remain
unknown. The bounded config read discards credential fields without decoding or
authenticating with them; do not describe it as never reading credential-bearing
bytes. The probe performs no writes, while its delivery wrapper did create and
remove root-private staging. Cleanup is owner-reported, not independently checked.

The next [existing OneDrive metadata proposal](../onedrive-existing-metadata-proposal-20261003/README.md)
uses this declared route as an explicit selection for review. It neither accepts
a destination nor starts remote access, transfer, cleanup, deployment or restore.
