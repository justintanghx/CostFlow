# Fixed SDK content scope — 2026-10-05

Implemented the approved [scope convergence plan](../ten-service-sdk-refusal-20261005/SDK_SCOPE_REVIEW.md)
in the existing capacity controller. Base is `4fab7f970205702d53005a33f4746f0ace5f0358`,
tree `35bfb46784469c8c8747eb9cc1c9aa558be87a23`; preparation branch is
`prep/cloud-ten-sdk-scope-20261005`. This candidate was tested offline and in
newly owned fixtures. No Actions dispatch/retry, actual installed SDK access,
production call, privilege change, dependency installation or integration merge
occurred. Integration must review the published candidate independently.

The earlier [run37341060200 readback](../ten-service-sdk-refusal-20261005/README.md)
established `sdk_unknown_child_rejected`, zero removed children, and a skipped
ten-service executor. It did not retain the SDK names, types or numeric root
identities. That run cannot establish whether the root was empty or which name
caused rejection; emulator/tools are coverage examples, not observed offenders.

## Concrete change

The single literal `/usr/local/lib/android/sdk` subtree provides the authorized
cleanup boundary. Family names classify observations only. Removed gates are
the guessed ten-family subset, NDK version subset, single `cmdline-tools/latest`,
version regexes, package-property/XML reads, empty `.temp`, and sole-SDK-child
requirement on the outside Android parent. Ordinary directories, regular files
and literal symlinks inside SDK use the same complete preflight. Outside SDK
siblings and all symlink targets remain untouched. The reserved CostFlow
pending-capture prefix still refuses; no interrupted cleanup resumes.

The deficit path now explicitly requires source commit
`ff1d62e24aefba6628045578da85ff3fa3c32a06` and tree
`1ea7207212b1ebe3fd1a9e4b6695d3b59e11239a`, whose unused-SDK assessment was
reviewed previously. A different source cannot inherit that proof. Sufficient
entry capacity bypasses SDK entirely. Python3.13.7, successful bootstrap,
hosted/manual/repository/job/first-attempt authority, clean source/construction,
official image identity and protected input paths remain required.

Once the no-follow root FD is acquired, checkpoint its dev/inode/UID/GID/mode,
effective write/search and complete ancestor identity map. Before any child
rejection, checkpoint and print a bounded JSON-escaped direct-child stat
snapshot: exact basename, annotated family, typed identity columns, octal mode,
size, allocated entry blocks and links. The hash covers the recorded immutable
direct-child metadata, excluding mutable status; `snapshot_complete`, count,
exact-count flag and recorded count distinguish complete and partial snapshots.
The metadata hash is reproducible from that initial snapshot. No SDK file
contents, package metadata contents or symlink targets are read.

Snapshot enumeration reads at most65 names:64 allowed plus one overflow signal.
The capacity section has a16KiB metadata bound, including a2KiB reservation for
failure/final fields and projected verified-candidate fields before deletion.
An incomplete snapshot refuses with `sdk_metadata_bound`; no literal deletion
name is truncated. Active candidate and, when available, one bounded failing
entry identify an inventory/permission/ownership failure without a leaf log.
Empty roots report `sdk_empty`; complete safe inventories whose conservative
credit is inadequate report `unused_sdk_capacity_insufficient`.

The unchanged inventory-only module supplies its default30,000 entries per
direct directory,256 pending-FD ceiling, mount checks and no-follow traversal.
Owner/device/type/single-link checks, nonsticky writable/searchable directories,
every ancestor identity and protected-resource overlap remain gates. Reopened
directory identities are now bound to the inventory, including mode/UID/GID.
All children finish preflight before any capture. Directory root blocks and
capture scratch receive no reclaim credit.

Removal still uses mature FD-safe `shutil.rmtree(..., dir_fd=capture_fd)` for a
directory and literal FD-relative `unlink` for regular files/symlinks. A private
0700 capture child inside SDK holds the exact renamed child; captured identity
and full stat inventory digest must match. Capture rebinding now checks the
full dev/inode/UID/GID/mode before rename and deletion. Roots are never renamed
or removed. A replacement, permission change, timeout or error retains pending
payload and stays unqualified; there is no permission repair or leaf-by-leaf
deletion framework.

## Verification and fixed gates

| Evidence | Observed result |
|---|---|
| [Final focused JUnit](focused-junit.xml) | **255 passed,40 deselected**; controller, cleanup, CPU hierarchy, frozen planner/executor models and inventory contracts |
| [Initial tmpfs JUnit](initial-tmpfs-junit.xml) |254 passed,1 failure: existing executor model correctly refused its `/tmp` target on another device; final run used a newly owned `/workspace` basetemp, with the gate unchanged |
| [Owned native readback](native-readback.json) |UID1000, Android parent0555 before/after,9 direct children removed, all ancestor/root inodes and modes retained; SDK empty, outside sibling and other-device symlink target preserved |
| Native resource readback |Actual hard256MiB address limit and60s alarm;18,706,432B peak RSS,0.0159s fixture cleanup; capacity metadata at most4,381B; actual root free delta +1,708,032B |
| Static checks |Ruff, whitespace, Python3.12 AST compatibility, workflow embedded code, frozen bytes and preparation branch exclusions passed; seals in [validation.json](validation.json) |

The initial JUnit commit copy normalizes one generated trailing-space-only
traceback line. Its original remains `/tmp/costflow-sdk-scope-initial-junit-original.xml`
for the7-day review window; failure identity/count and XML structure are preserved.

Native host-capacity values around the20GiB+64MiB target, hosted identities and
SDK location are explicit fixture models. Actual native deletion, permissions,
identities, signal/resource bounds, targets and physical free-space reads are
real. The native exercise does not qualify actual hosted capacity or the
ten-service runtime. The final suite also exercises a real other-device root
refusal and the existing real read-only Docker CLI/address-space boundary;
foreign descendant device/UID/GID and same-device bind mounts are metadata
models without creating mounts or grants.

Cases cover emulator/tools/other directories, multiple tool versions/four-part
CMake, malformed/unknown package contents without reading them, nonempty temp,
ordinary files, literal top/inner symlinks, escaped basenames/hash, empty root,
count/serialized metadata limits, FIFO, hardlinks, foreign owner/GID/device,
root/inner permissions, sticky root, ancestor aliases/replacements, replaced
child/payload/capture inode/mode/symlink, pending capture, deadlines, real alarm
interruption, inadequate predicted credit and inadequate final capacity.

Reproduce using the existing saved Python and a fresh task-owned root-device
basetemp (never reuse a path containing prior output):

```bash
/workspace/CostFlow-Recovery-venv/bin/python -B -m pytest -q \
  tests/test_ten_service_cloud_ci.py tests/test_ten_service_cloud_cleanup.py \
  tests/test_ten_service_cpu_hierarchy.py tests/test_phase9_synthetic_api_rehearsal.py \
  tests/test_storage_lifecycle_audit.py -k 'ten or cloud or storage_lifecycle' \
  --basetemp=/workspace/costflow-sdk-scope-review-UNIQUE
```

The workflow, runtime source/executor/recovery owner, images, migrations,
business code, retained cleanup/CPU tests and resource ledger are unchanged.
Preparation still requires actual20GiB+64MiB; PG entry20GiB, initial1,170s,
effective4,544MiB and full2,000millicore hierarchy, live8GiB floor, serial
acquisition/build phase budgets and full startup/SQL/auth/worker/TLS/restore/
cleanup gates stay intact. SDK work remains unprivileged; the workflow's
pre-existing two `/srv` `sudo install` operations remain unchanged. Whole-workflow
zero-sudo was not claimed. The job remains manual-only25min, existing pinned
actions,8 inputs, summary-only one-day artifact,48KiB writer/64KiB final cap,
2MiB included artifact allowance. No additional public artifact is introduced.

## Remaining boundaries

Actual hosted SDK names, allocation, tree counts, permissions, mounts and scan/
removal timing remain unobserved. Last entry deficit was8,396,791,808B; fixture
reclaim does not satisfy it. A future trial can still legitimately refuse on
core metadata/resource limits or real final free-space readback. If a direct
directory exceeds30,000 entries, bound/permission/mount checks refuse rather
than relaxing limits. FD-safe stdlib deletion protects against symlink escapes;
the inventory and signal limits do not constitute a proof against every
concurrent same-UID writer changing files during a syscall.

Cold exact-image acquisition, full effective CPU/memory/COW/time admission,
all ten services, common running window, SQL/projection/workers, protocol/TLS,
migration/restore and final full cleanup remain unqualified on the actual
hosted runner. Production data recovery is also unqualified. Any future cloud
trial needs owner's separate authorization, independent candidate review and
fresh unified minutes/storage evidence; do not reuse the expired16:22:09 review
or retry run37341060200. No Tencent invocation, production dump/transfer,
destination selection, key/grant or added-cost resource is authorized here.

The saved e7a82530 checkout and Python3.13.7 remain unchanged and clean. Existing
five worktrees are retained; no worktree was added. Newly owned fixture/test
outputs expire2026-10-12 under the existing7-day lifecycle. Native fixtures
retain empty SDK roots and preserved external targets for review; their paths
and identities are in the native record. The two controller/test files are the
entire implementation diff; the new evidence directory is the documentation
impact. No product documentation generation is required for this scripts/tests
change. Published SHA/tree and clean/remote readback are returned to integration.
