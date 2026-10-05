# Complete early-capacity candidate for independent review

Branch `prep/cloud-ten-admission-diagnostics-20261005`; diagnostic parent
`2fd6cf518de17dfeef7768c519cef1a502de4596` is preserved. Immutable runtime source remains
`ff1d62e24aefba6628045578da85ff3fa3c32a06`, tree
`1ea7207212b1ebe3fd1a9e4b6695d3b59e11239a`. Final construction SHA/tree are
reported after publication. This complete candidate includes the manual
workflow change, controller, canonical read-only inventory extension, tests
and [operating runbook](../../../deployment/server-reference/TEN_SERVICE_MANUAL_WORKFLOW.md).
Prep publication does not dispatch or change main/integration/product PR refs.
All new dispatch is paused pending the integration owner's independent review.

The [actual run diagnosis](../ten-service-admission-diagnostics-20261005/observed-run-summary.json)
is unchanged: run37307320026 / artifact11344641124 stopped before acquisition.
The888byte ZIP hash is
`2c427fc072e175c1c401b30214caa2d2e724cbfef31e36aebcfd6710b9da3081`.
Cleanup measured13,146,099,712root-free bytes,812,544,000below13GiB; no exact
old entry seconds/bytes were recorded. Disk independently justifies refusal;
zero images were removed, runtime was absent and cleanup completed.

The new early entry runs after the two immutable checkouts and before Python
setup/pip. It uses stdlib and the adjacent reviewed canonical inventory module.
It verifies source HEAD/tree/cleanliness, construction HEAD/path, hosted/manual
authority and fresh allowance, COW, required same-device paths, root bytes,
host CPU/memory upper bounds and remaining time. Full effective-memory/CPU
hierarchy and all retained image/runtime gates stay mandatory before pulls.
It records an existing `/mnt` separately without summing it with root or moving
Docker/PG/source/evidence. No mount or daemon configuration changes exist.

The deletion allowlist contains only these official unused NDK package roots
on the current once-only GitHub-hosted VM:

- `/usr/local/lib/android/sdk/ndk/27.3.13750724`
- `/usr/local/lib/android/sdk/ndk/28.2.13676358`
- `/usr/local/lib/android/sdk/ndk/29.0.14206865`

[The official matching image inventory](https://github.com/actions/runner-images/blob/ubuntu24/20260927.320/images/ubuntu/Ubuntu2404-Readme.md#android)
and [installation script](https://github.com/actions/runner-images/blob/ubuntu24/20260927.320/images/ubuntu/scripts/build/install-android-sdk.sh)
establish the package identities/path and SDK directory-access provision.
They do not establish current allocated bytes or UID. Each present package
must pass exact `source.properties`, same-device and consistent root/current
runner ownership checks. Regular hardlinks and required Python, Docker, PG,
source or evidence overlap are refused. All actual allocated blocks, inode,
type, UID/GID/mode/mtime and literal filenames are read before deletion.

Select the smallest allocated-byte package subset sufficient for18.5GiB free
(13GiB post-PG +5GiB PG ceiling +512MiB setup margin), plus64MiB for bounded
private plan/journal/proof writes. The original13/8GiB gates are unchanged.
The target requires6,718,124,032additional bytes relative to the real cleanup
sample; the selector's metadata allowance adds67,108,864bytes. No inferred
SDK size is used for admission. Revalidate every ancestor/leaf through
no-follow FDs, delete only listed files/links then empty directories, check
8GiB reserve/time before each entry, and re-read free bytes after each package.
Stop once sufficient. No recursive root delete, glob, prune, chmod/chown,
sudo, new key/grant/resource or production/user-computer path is involved.

The operation has a60s internal deadline,256MiB address-space ceiling,30000
entries/package and bounded private/public records. It shares the24minute
absolute job budget and leaves180s for native dependency bootstrap. A failure
before image acquisition remains visible and blocks pip/runtime. The code
does not retry SDK cleanup, invent space, relax a guard or dispatch a job.

The exact SDK plan is stored before deletion. Pending/confirmed events are
flushed around each literal action. Always finalization is read-only and
publishes the exact plan/events gzip<=512KiB alongside the summary<=64KiB,
with its SHA/counts in the summary. Worst complete evidence size is checked
before deletion; retention is1day. The two explicit paths fit the existing
2MiB allowance. They contain only SDK filename/stat metadata, no file content,
production dump, credential, environment or raw logs. Interrupted actions
remain pending; terminal success requires all three workflow stages successful
and no pending SDK actions. No resumed deletion or qualification promotion.

| Startup/behavior difference | Offline evidence / honest limit |
| --- | --- |
| Early Python before installed dependencies | Real `/usr/bin/python3`3.13.5 import under `-I -S -B`; no httpx/psycopg/psutil/Qt loaded;3.12 syntax parsed. Actual hosted3.12 execution remains live readback. |
| Adjacent canonical inventory import | The first isolated CLI test found a missing import under `-I`; corrected to absolute adjacent-source loading. Three real saved3.13.7 CLI modes reject missing hosted authority visibly. |
| Source/tree/path binding | Actual tiny Git fixture passes clean exact identity; wrong SHA, dirty source and symlink path refuse. No source rewrite or generated docs change. |
| Normal-user SDK permission | Actual owned-file deletion and unwritable-directory refusal; no privilege change. Real hosted UID/access is checked before work and remains unmeasured here. |
| Ownership/revision/external reference | Wrong revision, foreign owner and hardlink refuse before deletion; actual external symlink target is preserved. |
| Identity/path/mount changes | Actual replacement inode and parent symlink refuse without deleting the protected leaf; same-device bind mount metadata also blocks inventory. |
| Minimum selection / headroom | Smallest sufficient subset and insufficient-capacity cases; root/Docker/free-space inputs in whole-prep fixtures are explicit models, not hosted capacity proof. |
| Interruption/evidence | Pending action plus trailing partial journal stays unconfirmed; exact safe gzip hash/events retained; finalizer never deletes. |
| Existing native cleanup/CPU/runtime contracts | Retained focused cases pass; no provider/full-ten or tiny Docker replay. |

[Focused JUnit](focused-junit.xml) covers205passed/40deselected:46cloud cases,
38cleanup,27CPU hierarchy,88retained ten-service and6canonical storage audit.
Ruff, compile, embedded workflow Python, workflow structure and whitespace pass.
The [actual owned-file fixture summary](synthetic-host-model-owned-files-summary.json)
and [exact deletion manifest](synthetic-host-model-owned-files-manifest.json.gz)
show35confirmed entries from32synthetic payload files plus metadata/directories,
with no pending action. **Docker, source identity and reported free-byte inputs
for that fixture are models.** Filesystem inventory/unlink/rmdir and ordinary
user permissions are real; this is not a GitHub-hosted or native-ten pass.

No production call, SDK inventory/deletion on a hosted VM, new Actions run,
registry acquisition, actual Docker mutation, deployment, grant or paid
resource occurred. Saved e7a82530/native3.13.7 remain unchanged. Local synthetic
output expires2026-10-12. Final candidate publication is for review only.
The existing default branch already registers this manual workflow; after
review the integration owner can select this exact prep ref plus the delivered
construction SHA and the frozen source/tree for one separately approved run,
with fresh included allowance/no-overage evidence. No SDK-measurement-only run
or automatic retry is proposed. Actual SDK allocation/permissions/reclaim
timing, full native ten-service startup/SQL/TLS/worker oracles and production
backup/recovery remain unqualified.
