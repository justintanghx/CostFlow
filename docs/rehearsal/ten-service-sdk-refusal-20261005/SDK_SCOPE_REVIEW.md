# SDK scope review and one-candidate convergence plan

**Review/proposal only. No code, deletion allowlist, runtime/image/migration,
workflow or cloud activation is changed by this document. No retry is permitted
for run37341060200.** The parent's current authority covers the fixed official
temporary hosted VM's unused rebuildable SDK **contents**, while keeping Android
and SDK root identities. An exact full child-set contract cannot be invented
from a partial list of recognizable package families.

## What the vendor evidence establishes

[Google's SDK layout](https://developer.android.com/tools) identifies packages
under the SDK directory, including `cmdline-tools`, `build-tools`,
`platform-tools`, `emulator` and the older `tools` family. The last two are absent
from ca202e's ten-child set. These are examples of vendor SDK directory taxonomy,
**not a claim that emulator/tools caused this actual refusal**.

[Google's package manager documentation](https://developer.android.com/tools/sdkmanager)
supports multiple command-line-tools versions and SDK-style package/version
paths; it does not define an exhaustive direct-child filesystem set. The
[fixed runner installer](https://github.com/actions/runner-images/blob/1275e33f5019b02660b81ecc5622fe196211fa89/images/ubuntu/scripts/build/install-android-sdk.sh)
places downloads in `/usr/local/lib/android/sdk`, chooses platform/build-tool
components from the available package catalog, and installs them through the
vendor manager. The
[matching published inventory](https://github.com/actions/runner-images/blob/1275e33f5019b02660b81ecc5622fe196211fa89/images/ubuntu/Ubuntu2404-Readme.md#android)
lists the three NDK versions, two CMake versions and platform/build families,
but provides neither an exact root `readdir` nor all SDK metadata/cache names.
It does not list emulator and cannot establish emulator is installed.

Thus the ten-name set is **an additional implementation restriction**, not a
vendor-defined complete SDK boundary. Under the parent's whole-unused-SDK
content scope, exact child-family names, an exact NDK version subset, a single
`cmdline-tools/latest` directory, a three-part CMake pattern and package XML
content are unnecessary deletion-authorization gates. They may be retained as
optional read-only classification information, not silently treated as an
exhaustive list. The actual unknown name and type remain unobserved; no specific
name is added here and no vendor identity is fabricated.

The fixed installation root, trusted temporary hosted image, exact reviewed
source's SDK-unused proof and complete literal metadata/inode validation must
provide the authorization boundary. That is narrower than a general cleanup
tool and broader than a guessed package list. If those facts cannot be proved,
refuse; a name that merely looks like a vendor family cannot waive a bad mount,
owner, inode, type, permission or protected-resource overlap.

## Core boundaries that remain mandatory

- One literal `/usr/local/lib/android/sdk` only; no cleanup path argument,
  parent/root rename/removal, other installation root or production machine.
  Keep every verified ancestor's dev/inode/UID/GID/mode and actual SDK root.
- Existing hosted/manual/repository/job/first-attempt authority, current official
  image identity, exact construction/source/tree/clean checkouts, source SDK
  unusedness and required Python/Docker/source/private/public paths outside
  Android. A different source does not inherit ff1d62e's unused-SDK proof.
- Anchored no-follow directory FDs, same root device, no target/descendant mount
  including same-device bind mounts, homogeneous permitted UID/GID, no sticky
  directories, effective write/search checks and no permission repair.
- Every direct child is a literal `readdir` entry captured in the verified
  snapshot; reject reserved pending CostFlow capture state and all special
  file kinds. Directory deletion uses only fd-safe `rmtree`; regular-file and
  symlink deletion, if included in the reviewed whole-content candidate, uses
  literal fd-relative `unlink`. Never follow a symlink target or invoke
  `rmtree` on a symlink. Regular hardlinks remain refused. This explicit
  type-specific rule must be tested; dropping name gates is not dropping type
  checks.
- Complete metadata/inventories before the first mutation, original30,000
  entries per direct directory and256 pending-descriptor bounds, bounded
  memory/time/output, live8GiB floor and no generalized audit/delete mode.
- Root/ancestor/capture rebinding, captured-child identity and snapshot recheck
  before deletion, private0700 child capture inside SDK, no auto-resume or
  permission callback, pending payload retained on mismatch/timeout/error.
- Actual20GiB+64MiB final capacity and20GiB PG-entry gates; all frozen
  memory/CPU/time/image/resource/startup/SQL/worker/TLS/restore/cleanup checks
  remain unchanged. Failure stays unqualified.

## One candidate, complete read-only diagnosis before mutation

Use the existing controller, capacity summary and always-finalizer; no new
runner, wrapper, framework, grant, key or measurement-only cloud workflow.

1. **Persist identity and child metadata first.** Once the fixed root's fd is
   obtained, record its actual dev/inode/UID/GID/mode, ancestor map, effective
   access result and an fd-relative direct-child snapshot **before any child
   rejection**. Include exact JSON-escaped basenames, explicit type, UID/GID,
   octal mode, inode/device, allocated blocks/size/link count. Do not read file
   contents, symlink targets, environment or tokens for this diagnostic.
2. **Make diagnostic bounds explicit.** Reserve a small fixed metadata budget
   inside the existing48KiB receipt/64KiB public cap. Bounded snapshots include
   total/recorded counts, truncation flags and a full-snapshot metadata hash;
   never confuse a truncated display name with the literal deletion name.
   If the complete direct-child identity snapshot cannot fit its reviewed
   bound, refuse before mutation with `sdk_metadata_bound`, retaining the
   bounded observations. Distinguish `sdk_empty` from a type/owner/mount failure
   and report the exact relative candidate/stage that failed. Filename controls
   are JSON-escaped. No per-leaf log or file content is emitted.
3. **Align the name policy with the authorized scope.** Replace the guessed
   family/version/marker deletion gates with the complete literal child
   snapshot plus mandatory core checks above. A recognizable family remains
   annotation only. Only explicitly tested directory/regular-file/symlink
   operations may be eligible; unsupported kinds and reserved pending captures
   still block. Do not repair permissions, broaden the root or infer reclaim
   from apparent size. No `sdkmanager --list` or new download is needed.
4. **Expose all bounded pre-mutation outcomes together.** Record aggregate
   allocated/conservatively credited bytes and scan progress per direct child,
   permission/type/owner issues and the active candidate on inventory failure,
   all before capture. Preflight must not delete an earlier child while a later
   child is still unverified. Keep the existing scanner limits and publish the
   cause, current count and group if a limit is reached. The final free-space
   readback is independent of the predicted reclaim.
5. **Verify once offline and in owned native fixtures.** Cover non-allowlisted
   vendor-shaped directories together, multiple tool/version directories,
   vendor metadata files, a literal SDK symlink with preserved external target,
   empty root, bounded/truncated/control-character diagnostics, metadata cap,
   foreign owner/device, hardlink, special file, bind mount, inner permissions,
   stale ancestor/child/capture, pending-capture refusal and real alarm
   interruption. Reuse current controller/cleanup/CPU/frozen-planner tests;
   no weakened assertions, real SDK access or full unrelated suite. Have the
   integration reviewer inspect the complete candidate/core-boundary diff.
6. **Deliver one reviewed immutable packet afterward.** Keep ff1d62e/tree,
   exact external image IDs, workflow schema,25min job/2MiB reserve and ordinary
   prep publication. Any later owner trial needs new explicit authority and a
   fresh unified budget. It must run the same complete chain, not one cloud
   attempt per unknown name. No retry/dispatch is authorized by this plan.

The point of convergence is to remove the known artificial name veto and make
**any remaining refusal actionable in one bounded preflight**. It cannot promise
that unknown live filesystem/resource/image/runtime facts will pass. A genuine
core-boundary or capacity failure remains a useful final result, not grounds for
blindly relaxing a guard or launching another trial.

## All remaining preconditions and live risks

| Area | Current evidence / still unknown | Convergence or retained stop rule |
|---|---|---|
| Child-set diagnostic | Actual original summary lacks names/root snapshot; empty vs outside-set unknown | Persist complete bounded root/child metadata before any child gate; no name guessing |
| Scope/name/version gates | Official taxonomy is broader; no complete installed root inventory exists | Whole-unused-SDK authority plus literal/type/inode core boundary; vendor names are classification |
| SDK content types/owners | SDK root's preceding checks returned normally; actual root numeric identity and inner metadata unrecorded | Record root plus every child's type/owner/mode/device; refuse foreign/hardlink/special/pending data; explicit safe symlink behavior |
| Inner permissions/mounts | Root effective access and mount guard were reached; no inner scan ran | Read-only preflight all groups, no chmod/sudo/ACL; same-device bind mounts still reject |
| Source/protected paths | Exact ff1d62e/tree and Python bootstrap passed; SDK-unused proof is source-specific | Bind unusedness to this source; keep Python/Docker/source/evidence physical paths outside the candidate |
| Allocation and actual reclaim | Free13,145,153,536B; need8,396,791,808B; full SDK allocated/conservative size unknown | Require measured prediction before delete and actual20GiB+64MiB after; do not credit `/mnt` or apparent size |
| Inventory/time/memory limits | No whole-SDK scan or native removal occurred | Keep30,000/group,256 pending FDs,256MiB AS and real60s alarm; publish exact bounded failure without increasing limits |
| Metadata/output budget | Actual summary2,076B and ZIP1,067B; richer future snapshot untested | Test worst complete receipt before mutation;48KiB writer/64KiB final, summary-only1day artifact,2MiB included reserve |
| Concurrent replacement/interruption | Small fixtures previously cover replacements/alarm; actual hosted full path not exercised | Rebind ancestors/capture/inventory before each operation; preserve pending payload, no resume, no qualification on mismatch |
| Effective host resources | Cheap host upper memory7,279,808,512B; real cgroup memory/full CPU hierarchy not admitted | Before PG require4,544MiB effective memory, complete2,000millicore hierarchy, same filesystem/COW and actual20GiB |
| Remaining wall clock/freshness | Bootstrap succeeded; actual entry window59s; full chain never started | Keep1,170s PG-entry requirement and24/25min clocks; every report/recovery CLI requires fresh budget; queued time is not predictable |
| Exact image acquisition/builds | Seven refs/config IDs pinned; no PG/vendor/base pull or app build in this run | Live pull/inspect IDs, serial bounded source-backed builds, dependency/argv/size identities and original5/5GiB phase growth guards |
| Ten-service native behavior | No common running window, SQL, auth/projection/retention/admin/gateway/worker/TLS/restore/migration proof | Keep immutable executor, per-container limits, stage deadlines and all actual oracles; no source/migration redesign to evade failures |
| Cleanup and rollback/readback | `cleanup.complete` covers no image/container mutation; full owner teardown untested | Positive current-run ownership/image graph/ports/process/file closure, baseline preservation, original1/1GiB cleanup growth/floor guards; no broad prune |
| Unified budget and privileges | Parent's388/16:22:09 evidence ref was used; exact provider consumption not read; `/srv sudo install` unchanged | Integration alone reconciles actual usage/reservations and scope; no paid overage, new storage/key/grant or SDK privilege; do not reinterpret no-sudo as whole-workflow compliance |
| Qualification scope | Ordinary-PG synthetic fresh restore and small SDK fixture pass earlier; current full Supabase/ten-service and production remain unqualified | Report exact native proof only; no Tencent load/access, business data, production dumps/deploy/rollback or inference from synthetic proofs |

No live barrier is erased by C's earlier small-fixture approval or bootstrap
success. The next review must cover the whole content-scope correction and
complete diagnostic bounds together, then preserve all core stop conditions.
