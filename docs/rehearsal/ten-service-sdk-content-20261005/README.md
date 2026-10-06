# Preserved-root SDK content preparation — 2026-10-05

Implemented in the existing cloud controller and manual workflow on
`prep/cloud-ten-android-content-20261005`, based on
`a54d6267a13bb0fdedb1a6195faea3dee2063159`. **Zero Actions runs, actual SDK
access, production calls, Docker mutations, package installations or new grants
occurred during this preparation.** The only deletion was newly owned synthetic
SDK content. The previous [whole-root proposal](../ten-service-android-root-proposal-20261005/README.md)
is retained as historical evidence; this candidate keeps both roots and needs
no SDK privilege escalation.

The frozen runtime remains `ff1d62e24aefba6628045578da85ff3fa3c32a06`, tree
`1ea7207212b1ebe3fd1a9e4b6695d3b59e11239a`. The existing
[full resource ledger](../ten-service-resource-ledger-20261005/README.md), exact
image identities, migrations and runtime executor are unchanged. This is an
environment-preparation candidate for integration-owner review, not an activated
workflow or production/full-ten-service qualification.

## Permissions and the smallest operational change

The [fixed official installer](https://github.com/actions/runner-images/blob/1275e33f5019b02660b81ecc5622fe196211fa89/images/ubuntu/scripts/build/install-android-sdk.sh)
sets the SDK under `/usr/local/lib/android/sdk` and makes the SDK subtree
writable with `chmod -R a+rwx ${ANDROID_SDK_ROOT}`. It does not make the parent
`/usr/local/lib` writable. The retained
[source seals](../ten-service-android-root-proposal-20261005/official-source.json)
distinguish the reviewed image release `20260927.320.1` from floating-main
package drift. Source permission intent does not prove a future VM's effective
permissions or allocated SDK size.

Removing the **contents** needs write/search permission on SDK and its internal
directories; write permission on Android's parent is unnecessary when Android
and SDK root inodes are retained. Every candidate directory is checked with
effective-ID access before any mutation. A missing permission produces
`sdk_directory_not_writable`; an actual OS denial records `PermissionError` and
its errno. There is no chmod/chown, ACL change, sudo, root rename/removal,
security/daemon change or error callback that repairs permissions in SDK code.
The workflow's pre-existing `sudo install` for the two private `/srv` task
directories is unchanged and separate from SDK preparation.

The fixed SDK path has no cleanup-target argument. Hosted/manual/repository/job,
attempt, immutable source/construction and fresh included-spend guards remain.
The SDK helper is reached only when post-bootstrap root free space is deficient
and the job reports an official Ubuntu24 image identity. A different runner,
package version, ownership, mount, payload or permission can block the job;
none is bypassed.

## Workflow and capacity gates

The existing manual workflow now finishes canonical Python3.13.7 and the same
binary-only dependency bootstrap first. Only successful bootstrap writes
`CF_BOOTSTRAP_COMPLETED=true`. The controller also checks that marker and exact
Python version before any Docker or SDK preparation. It measures root free
space **after** bootstrap, so remaining bootstrap growth is zero and no future
bootstrap reservation is counted twice.

Require freshly measured free space plus conservatively reclaimable SDK blocks
to reach **20GiB + 64MiB = 21,541,945,344 bytes** before deletion; require actual
root free space to reach that target afterward. If already sufficient, do not
open, scan or modify SDK. The construction controller adds a stricter
**20GiB** check before PG acquisition. The frozen 13GiB serial, 9GiB runtime,
8GiB reserve and separate 5/5/1/1GiB phase guards remain unchanged, as do
4,544MiB memory, complete CPU-hierarchy admission and 1,170s remaining-time
requirements. This is conditional budget arithmetic, not a quota or a runtime
success promise; see the existing ledger for the complete chain.

Read-only Docker CLI entry still finishes before the inherited hard256MiB
controller address-space limit. SDK inventory, capture and deletion share a
maximum60s budget and an actual `SIGALRM` timer; the prior handler/timer state is
restored. The timer is refused if already active. Each child operation retains
the8GiB floor; absolute remaining-time admission reserves the unchanged1,170s.
There is no added runner, supervisor, cache, registry mirror or download route.

## Bounded cleanup in the existing controller

The inventory-only `storage_lifecycle_audit.py` stays byte-for-byte unchanged.
Its no-follow ancestor dirfds, same-device/mount rejection and default30,000
entry bound are reused for each direct SDK child. A larger subtree blocks before
any mutation. The closed child list is `ndk`, `cmdline-tools`, `build-tools`,
`cmake`, `platforms`, `platform-tools`, `extras`, `licenses`, `.temp` and
`.knownPackages`; only present, verified entries are selected. `.temp` must be
empty. NDK revisions are the three reviewed27/28/29 versions; command tools,
platform/build/cmake packages and the three reviewed extras require matching
source/package markers. Unknown children/packages, changed identities,
cross-device content, same-device bind mounts, foreign UID/GID, sticky
directories, hard-linked regular files and non-writable directories are refused.
Symlink leaves are inventoried without following their targets.

All package checks and bounded inventories finish before the first deletion.
Only aggregate allocated blocks, entry counts, top-child identity and inventory
hash are persisted. Directory-root blocks are not credited as reclaim.
The old per-leaf SDK plan/log/gzip framework and artifact are removed; public
evidence remains a small typed summary, normally below48KiB and never above64KiB.

Hold the SDK root fd and preserve every ancestor's dev/inode/UID/GID/mode.
Create one runner-owned0700 capture directory **inside SDK**; rename only a
verified direct child into that private directory using source/destination
dirfds. Recheck ancestor/capture identities and the captured child inventory.
Delete verified directories with Python's existing
[`shutil.rmtree(..., dir_fd=...)`](https://docs.python.org/3.13/library/shutil.html#shutil.rmtree),
requiring `avoids_symlink_attacks`; unlink the one verified metadata-file kind
through that fd. Remove only the emptied task-created capture directory.
Android and SDK root directories are never renamed or removed.

A replacement, timeout, interruption or deletion error stops the chain. Any
captured pending payload is left in place; there is no SDK resume/restore or
permission repair. The always-running capacity finalizer only reads metadata,
records pending children and root preservation, and refreshes free space. The
terminal workflow gate requires completed bootstrap, actual capacity, zero
pending children and, when reclamation occurred, preserved roots and an emptied
capture. Runtime recovery remains the existing owned-resource recovery path.

## Verification and its limits

- [Focused JUnit](focused-junit.xml): **241 passed, 40 deselected**, including
  existing CPU hierarchy, frozen planner, inventory and controller cleanup
  contracts. Docker/runtime admission and capacity are models except the two
  retained actual read-only Docker CLI/address-space checks. No images or
  containers were created.
- [Final workflow JUnit](workflow-junit.xml): **2 passed, 77 deselected** after
  terminal-summary assertions changed. Embedded workflow Python compiles; the
  workflow remains single-job/manual-only, contents-read,25min, pinned actions,
  one-day summary-only artifact. Normal prep pushes match no push triggers.
- [Final native readback](native-readback.json): actual Linux UID1000,
  Python3.13.7, owned Android parent effectively **not writable**, SDK writable,
  all root/ancestor identities retained,4 top children removed, external
  symlink target preserved and **536,576 actual bytes** released. The fixture
  uses modeled free-space/hosted admission, not real20GiB qualification.
- Native negative cases cover inner-directory EACCES-style access refusal,
  symlink ancestors, hard links, unknown packages, ordinary replacements and
  changed captured payload. Foreign UID/GID and same-device bind-mount cases
  explicitly use metadata models. A real alarm interrupts a modeled slow
  `rmtree`; pending content remains and timer/handler state is restored.
- Ruff, diff whitespace, Python3.12 AST compatibility and frozen-source/hash
  checks pass; [validation](validation.json) seals artifacts and changed files.
  Saved e7a82530 checkout stays clean and saved Python remains3.13.7.

Initial runs exposed7 controller-fixture and2 CPU-fixture expectations still
using13/14GiB admission. Only their synthetic entry capacities were raised to
exercise the existing time/memory/CPU failures behind the new20GiB check.
Below13GiB rejection is retained and20GiB-minus-one refusal is added. The
post-PG modeled growth case now violates the same retained5GiB sampler while
starting above20GiB; assertions still require failure, no runtime promotion,
owned PG cleanup and preservation of the baseline.

## Remaining barriers and handoff

No actual hosted SDK inventory, effective permissions, full allocation/entry
counts, cleanup duration or20GiB capacity readback has been obtained. Official
installer intent and a small UID1000 fixture do not qualify root-owned hosted
SDK contents. A future image outside the closed reviewed package set, a subtree
over30,000 entries, a permission denial, insufficient conservative reclaim or
deadline exhaustion must block without privileges or alternate cleanup.

The owner must review/integrate the construction candidate and, separately,
authorize any future one-shot manual trial with fresh private included-spend
evidence. No trial is dispatched here. Exact-image acquisition, full ten-service
runtime, migration/restore and rollback/resource readbacks still need the
retained live proof. The earlier ordinary-PG synthetic fresh restore does not
qualify Supabase/full-ten-service or production recovery. Tencent remains out of
scope: no server invocation, credentials, business data, production dump,
external destination selection/grant or paid resource was used.

The existing worktree is reused; total active worktrees stay5. New owned test
fixtures/output expire2026-10-12 and need a separate literal lifecycle cleanup;
no broad cleanup ran. The branch and synthetic evidence are published for the
integration owner. No main/integration ref or historical evidence is changed.
