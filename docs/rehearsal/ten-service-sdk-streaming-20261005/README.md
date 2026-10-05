# SDK preparation after actual descriptor-bound failure

Ordinary preparation branch prep/cloud-ten-sdk-streaming-20261005, based on
packet e401b727cf0d38a30fe25b03c6c63eb825735884 and construction
d80b6f773447a98d17853aad02b76583b7bb653c. Parent explicitly authorized this
offline repair after [actual run37350993621](../ten-service-run37350993621-readback-20261005/README.md)
refused while scanning platforms with256 pending sibling-directory FDs.
No new cloud run is dispatched and no limit is raised to retry the old traversal.

## Implementation and scope

The existing sdk_tree_metadata function uses mature os.fwalk with dir_fd,
follow_symlinks=False and explicit generator closing. It aggregates count,
allocated blocks and maximum depth without retaining a per-leaf identity map,
row inventory or hash. Standard-library fwalk and the existing symlink-resistant
shutil.rmtree retain directory FDs by active depth. Deletion still uses the
original private0700 capture and dir_fd-bound rmtree/literal unlink.

The scan checks metadata for owner/GID, same device, allowed type, single-link
regular/symlink leaves, sticky directory and effective write/search permission.
Metadata stat is necessary for those checks and capacity accounting; SDK file
contents and symlink targets are never read. Preflight covers all recorded direct
children before any capture/deletion. Capture then rechecks the candidate root,
those same safety checks and short capacity/depth aggregates, followed by a final
identity rebind immediately before deletion. Existing ancestor/capture root
identity guards remain, and mount exclusion is repeated at capture rebind.

The short snapshot binds the fixed SDK root/ancestors and each literal direct
candidate's device/inode/owner/group/mode/type. Scope is all unused contents of
that SDK under the existing frozen-source proof; family labels classify only.
The capacity counters support admission and do not claim per-leaf content
identity. The canonical inventory-only storage_lifecycle_audit.py remains
byte-identical with its own30k/256 limits; SDK no longer calls its whole-tree
inventory.

SDK retains256MiB hard address space,60s alarm,64 direct children,16KiB metadata
with2KiB reserve,8GiB root floor,20GiB+64MiB target and actual post-delete readback.
A128-level guard bounds active directory depth before entering a deeper branch.
The obsolete SDK30k per-tree row-count limit is removed with the row inventory;
actual memory/time/depth limits bound the streaming work. This is not a larger
pending-FD allowance. Worst-case post-capture metadata fields are included in the
pre-mutation serialization forecast.

Reported seconds_remaining now measures the whole-chain absolute deadline,
comparable to required1170; sdk_preparation_budget_seconds records the separate
at-most60s SDK window. Admission predicates/deadlines are unchanged.

No SDK chmod/chown/ACL/sudo, new grant/key/storage, paid resource, production
credential/data/server call, broad cleanup or main/integration change is added.
The existing workflow's two literal /srv sudo-install operations remain unchanged.
Workflow/actions/eight inputs, frozen runtime/source, images, helper bytes,
migrations, retained CPU/cleanup/planner gates and inventory tool are unchanged.

## Risks checked before the next owner trial

| Risk from actual11-child snapshot | Front-loaded handling and evidence |
|---|---|
| platforms has >256 sibling-directory topology | fwalk/rmtree hold active-depth FDs; native wide fixture uses1024 siblings |
| Unknown platforms entry count and permissions | streaming complete stat-only preflight; native11-child fixture totals99,482entries |
| packages-list.txt or other unfamiliar SDK names | literal authorized SDK scope; labels remain classification only |
| Root UID/GID0 and0777 SDK, nonwritable parent | natural effective permissions and unchanged owner identity checks; real UID1000 owned fixtures preserve0555 parent and SDK root |
| Nested hardlink/owner/GID/device/mount/type risk | preflight and captured recheck refuse; zero-deletion boundary tests retained |
| Candidate/capture/ancestor replacement | fixed identities rebound before mutation; captured-root replacement refuses |
| Nested symlink replacement during deletion | stdlib FD-safe rmtree unlinks link, preserves external original/target |
| Count/FD/memory/time growth | hard256MiB/256FD/60s fixture limits,128-depth success and129-depth zero-deletion refusal |
| Estimated capacity differs from actual free space | conservative credit before capture,8GiB reserve throughout, actual target readback required |
| Failure after capture | pending status retained, finalizer never resumes deletion; existing alarm/partial-cleanup evidence tests |

The native UID1000 fixture proves owned test trees, not the UID0 installed SDK.
Its root-capacity admission is explicitly modeled; fixture content/counts use the
actual11 names and exact58,008-entry observed prefix, with a larger synthetic
platforms layout. Production/platforms permissions and actual reclaimed bytes
remain unqualified until the owner's future trial.

## Validation and remaining barriers

Final controller-focused suite:290passed,40deselected,0skipped. Seven additional
post-capture owner/GID/device/hardlink/permission/sticky/mount checks then passed
(128deselected,0skipped), with controller bytes unchanged. Ruff/whitespace pass.
[capture-boundary-test-result.json](capture-boundary-test-result.json) records
that supplementary command and observed output; no extra full rerun was needed.
[focused-junit.xml](focused-junit.xml) includes real fixture evidence;
[native-scale.json](native-scale.json) extracts the four native results.
All native fixtures use the saved Python3.13.7, UID1000, kernel address-space/FD
limits and60s alarm, without real SDK or Docker mutation. Root/ancestor identities,
outside targets and the baseline FD count are preserved.

| Owned native shape | Entries | Peak FD | Peak RSS | Cleanup time | Result |
|---|---:|---:|---:|---:|---|
|wide|2050|10|19357696B|0.072s|all owned contents removed|
|actual_eleven_large|99482|10|23007232B|1.371s|all owned contents removed|
|depth128|130|137|19017728B|0.015s|all owned contents removed|
|depth129|unfinished|136|18894848B|0.005s|zero-deletion sdk_scan_depth_bound|

The wide and11-child cases have no dependence on a guessed Android version or
family list. The11-child case reclaims its entire owned synthetic contents; it
does not claim real hosted20GiB admission or a ten-service oracle.

The new SDK diff requires its own integration review; base4a2a and d80 diagnostic
reviews are historical evidence, not approval of this new implementation.
Parent owns any subsequent single trial and fresh unified budget; the previous
17:18 evidence's full25-minute job-entry deadline17:53 has passed. No further
dispatch is requested or performed here. Full hosted ten-service/SQL/TLS/restore/
cleanup and production recovery remain unqualified.

[validation.json](validation.json) binds tested bytes, frozen unchanged files,
actual failure evidence and native limits. Saved e7a82530/Python3.13.7 and the five
worktrees are preserved. New ordinary temp/test outputs expire2026-10-12 under
the existing lifecycle; no broad cleanup authority is implied.
