# Whole Android root preparation proposal — 2026-10-05

**Proposal only. No real SDK deletion, sudo invocation or Actions run occurred.**
The parent widened the proposed scope from one NDK version to the single official
GitHub-hosted temporary Linux VM directory **`/usr/local/lib/android`**. This is
rebuildable SDK content unused by the ten-service Linux rehearsal. The change
does not apply to Tencent, a user computer, a persistent runner, or another path.
This branch changes documents and local evidence only; operational implementation
and a future one-shot hosted execution remain for owner review.

Base commit is `02c5298a0758ec6fb2a45050a28d8069bfb3f0b1`; frozen source remains
`ff1d62e24aefba6628045578da85ff3fa3c32a06`, tree
`1ea7207212b1ebe3fd1a9e4b6695d3b59e11239a`. The complete
[phase ledger](../ten-service-resource-ledger-20261005/README.md) and ab9 branch
remain unchanged. No image pin, migration, runtime assertion, phase allowance,
SDK scan ceiling, cleanup limit, workflow or product test was changed.

**Minimal practical sequence**

Finish canonical Python3.13.7 and the existing binary-only native rehearsal
dependencies **before** the whole-Android capacity preparation. Record same-VM
root free space after both bootstrap steps succeed. At this point remaining
bootstrap disk consumption is **zero**: the installed Python/dependencies and
any unreleased scratch are already charged in the measured free space. This
removes the need to guess `B` or infer it from two different historical runners.

The proposed ordering in the existing workflow is:

```text
fresh $0 allowance + immutable checkouts + cheap read-only host/source check
canonical Python3.13.7 + existing binary-only dependency bootstrap
read-only whole Android identity/permission/mount/capacity preflight
one reviewed top-directory capture + fd-safe stdlib removal + free-space readback
unchanged exact PG acquisition -> serial images/builds -> ten services -> cleanup
```

The cheap early resource/source check must remain read-only; it must not invoke
the old NDK selector before bootstrap. Initial measured 13GiB admission can still
block bootstrap entry. Bootstrap failure stops SDK preparation and image work.
The original included-minutes allowance, 25-minute job ceiling, absolute deadline,
source identities and exact-image guards remain. After bootstrap and SDK work,
the unchanged controller must still have **at least 1,170s** at entry. Moving
the capacity work must account for the existing early helper's 180s reservation
for *future* bootstrap: after bootstrap it must not reserve that completed step a
second time. This requires a reviewed preparation-order change, not a reduction
of the frozen controller/runtime time requirements.

Actual current binary-only `pip --dry-run --ignore-installed` on saved Python3.13.7
resolved **40 wheels**, including all 13 explicitly requested versions, and
installed **zero packages**. [Dry-run evidence](bootstrap-dryrun.json) records
filenames/hashes and the frozen requirements hash. It is not a future resolver
lock, installed-size/peak bound or compatibility qualification. It confirms the
existing preparation path can resolve binary packages; its normal bootstrap
must finish before the capacity readback used below. No new dependency or
requirement-file edit is proposed.

**Capacity acceptance that covers the entire remaining chain**

Let `Fboot` be freshly measured root free space after successful bootstrap and
`N` the candidate's conservatively checked reclaim. Before deletion require
`Fboot + N >= 20GiB + 64MiB`. If root free space already meets that target, do no
SDK work. After removal require actual root free space at least **20GiB + 64MiB**;
before PG admission require at least **20GiB**. The existing 64MiB metadata
allowance is planning headroom, not extra reclaim to assert without readback.

| Worst admitted remaining phase | Minimum root free space after it, starting at 20GiB | Existing next gate |
|---|---:|---:|
| Exact PG, at most 5GiB added growth | 15GiB | 13GiB serial admission |
| Serial images/builds, another 5GiB | 10GiB | 9GiB runtime admission |
| Runtime/core cleanup, another 1GiB | 9GiB | 8GiB floor plus 1GiB outer-cleanup allowance |
| Outer cleanup, another 1GiB | 8GiB | 8GiB reserve |

This keeps all current phase guards and adds a stricter preparation target. It
is sufficient-budget arithmetic conditional on the live ceilings holding, not
a filesystem-quota guarantee or a promise that the ten-service proof will pass.
It covers the disk allowances without subtracting unknown intermediate releases.
Memory, complete CPU hierarchy, COW driver, identity, ownership, time and business
terminal checks still block independently.

For scale, earlier after-bootstrap free root was 13,146,099,712B. At that value
the candidate must provide **8,395,845,632B** to reach 20GiB + 64MiB. That is
1,483,931,648B more than all three previously inventoried NDK allocations. An
entire Android root of **9GiB** would leave 22,809,776,128B and 1,267,830,784B
margin above the preparation target. **9GiB is a scenario, not an observed SDK
size.** Only the same allocated VM's preflight and final free-space readback can
accept it. The official inventory confirms SDK components beyond NDK; it does
not publish their allocated size.

If the owner keeps cleanup before bootstrap instead, it must independently
establish and enforce the full bootstrap upper bound and require `20GiB + Bmax`
plus metadata headroom. This branch does not relabel 512MiB or 2GiB as such a
bound. The recommended post-bootstrap sequence avoids that unsupported premise.

**Official identity and exact permission need**

The official [Android installer](https://github.com/actions/runner-images/blob/1275e33f5019b02660b81ecc5622fe196211fa89/images/ubuntu/scripts/build/install-android-sdk.sh)
sets Android root to `/usr/local/lib/android` and SDK root to its `sdk` child.
It grants broad existing permissions to the **SDK child**, not `/usr/local/lib`.
The corresponding [Ubuntu24 inventory](https://github.com/actions/runner-images/blob/1275e33f5019b02660b81ecc5622fe196211fa89/images/ubuntu/Ubuntu2404-Readme.md)
and [toolset](https://github.com/actions/runner-images/blob/1275e33f5019b02660b81ecc5622fe196211fa89/images/ubuntu/toolsets/toolset-2404.json)
belong to release `ubuntu24/20260927.320`, commit
`1275e33f5019b02660b81ecc5622fe196211fa89`, image `20260927.320.1`.

The floating main toolset already differs (NDK27/29/30) from this installed release
(NDK27/28/29). [Official readback](official-source.json) seals both and their
hashes. A future VM must record `ImageOS`/`ImageVersion` and bind SDK package
markers to its corresponding reviewed release; do not treat floating main as
its installed-package identity.

Removing the SDK's top entry or atomically capturing **`android`** requires
write/search permission on **`/usr/local/lib`**. UID0 ownership of SDK contents
and writable `sdk` descendants do not confer that parent permission. Read the
actual parent's UID/GID/mode, effective IDs/access and root/ancestor identities.
If `/usr/local/lib` is root-owned and not writable to the runner, **one narrowly
scoped root invocation is required** for capture/removal of the fixed Android
top entry. This is the exact privilege gap; it was not bypassed here.

GitHub documents [passwordless sudo on hosted Linux VMs](https://docs.github.com/en/actions/reference/runners/github-hosted-runners#administrative-privileges).
Availability is not execution approval. After review, the proposed use is only
the fixed SDK operation, using the system `/usr/bin/python3 -I -B` and an external
root-owned timeout supervisor. Keep Docker, Python installation, repository,
evidence and all runtime work under the normal runner identity. No grant, ACL,
chmod/chown of existing paths, security setting, daemon change or generic root
controller is proposed. The exact reviewed code/command and root capture location
must be bound in the construction before activation; this document is not that
activation.

**Read-only preflight and the mature removal primitive**

Use existing `storage_lifecycle_audit.py` no-follow ancestor-FD and mount checks;
the audit module stays inventory-only. The proposed preflight must:

- Verify the current once-only official `ubuntu-24.04` GitHub-hosted VM, repository,
  attempt1, fresh included allowance, immutable inputs and remaining deadline.
- Open literal `/usr/local/lib/android` from `/` with `O_DIRECTORY|O_NOFOLLOW`,
  record all parent identities and root dev/inode/UID/GID/mode, and require same
  root filesystem with no target/descendant mount (including same-device bind
  mounts). Require expected official root ownership and no alternate path.
- Require the top Android root's sole known SDK child and the reviewed release's
  SDK package markers. Reject unknown top/package directories, foreign ownership,
  special objects, unexpected hardlinks or uncertain identity. Never execute
  `sdkmanager` for this read-only check. Runtime/build input search found no SDK
  dependency; the existing CI controller/tests reference SDK only for cleanup.
- Obtain allocated bytes using bounded native no-follow, one-filesystem metadata
  measurement (`du`/metadata checks through the held root FD). Do not retain or
  compress a leaf deletion journal. Reject measurement errors, insufficient
  capacity, changed identities or missing effective permission. Keep finite
  time/memory/output limits; no broad-root scanner or larger old manifest ceiling
  is added by this proposal. Shared/open storage means allocation alone is not
  proof of released capacity; require the final actual free-space reading.

For one identity-verified literal root, the removal core is the existing anchored
capture pattern followed by Python's mature
[`shutil.rmtree(..., dir_fd=...)`](https://docs.python.org/3.12/library/shutil.html#shutil.rmtree).
Require `rmtree.avoids_symlink_attacks` true on the actual system interpreter.
Capture the top entry by `os.rename` using held source/destination parent FDs into
an exclusive task-owned 0700 directory on the same filesystem. Compare the
captured top identity with the expected opened root **before** `rmtree`. This
closes the caller's ordinary top-directory replacement gap that a pre-call stat
alone leaves. Propagate errors; no `ignore_errors` or permission-fixing callback.

The destination must be a reviewed literal child of the existing private task
area, inaccessible to unrelated writers. A privileged implementation needs to
verify or create its own exclusive capture child and preserve its identity.
On mismatch or interruption, retain the captured payload and report incomplete;
do not restore over a possible replacement. A root-owned timeout supervisor must
be able to stop a privileged child within the existing capacity time budget.
SDK/package mutation during verification/removal invalidates the unusedness and
identity assumptions. This is one fixed VM preparation operation, not a general
delete API or a defense against concurrent hostile writers with equal privilege.

Record only the selected root, image version, identities, measured allocation,
root free space before/after, capability, elapsed time, status and error
class/errno. A small top receipt replaces the leaf-manifest concern. A failed
readback blocks image admission; it does not trigger deletion of any other path.

**Actual small safety evidence**

[Owned example](owned-example.json) used saved Python3.13.7, the existing anchored
FD helper, and a new fixture shaped like `usr/local/lib/android/sdk` containing
three synthetic NDKs, command-line markers, sparse data and an external symlink.
No actual `/usr/local/lib/android` was inspected or modified.

| Case | Actual result |
|---|---|
| Verified whole top directory | Stdlib `rmtree` removed only its captured root; **729,088B** allocated and exactly 729,088B observed root free-space increase; external target preserved. |
| Ordinary directory replacement | Captured identity mismatched; no `rmtree`; original and replacement retained. |
| Unknown top child | Preflight rejected; all owned fixture payloads retained. |
| Symlink parent | Existing no-follow helper rejected with `NotADirectoryError`, errno20; target retained. |
| Nonwritable capture parent | Real nonroot `os.rename` returned **PermissionError, errno13**; source retained; no sudo or permission modification. |
| Insufficient capacity | Explicit **model** of 12GiB free + 7GiB reclaim versus 20GiB rejected before deletion; actual fixture retained. |

The first five cases are actual filesystem outcomes. The sixth proves the small
arithmetic refusal only. They do not validate hosted root permissions, mounted
boundaries, the actual SDK size or the complete ten-service runtime. Fixtures
remain at the path in the record until **2026-10-12**, with cleanup requiring a
separate reviewed literal list. No automatic cleanup mode was added.

The concrete remaining execution gaps are access to the *future allocated*
official VM's read-only stat/mount/package/allocation readback, approval of the
minimal ordering and fixed privileged SDK operation if required, and fresh
included-cost/time admission. No current tool can read stat/du on an unallocated
hosted VM without starting a job, and this work has no Actions-start authority.
Once those are supplied, the acceptance decision is direct: measured post-cleanup
20GiB + 64MiB and PG-entry20GiB, or blocked. Runtime qualification still depends
on the unchanged full chain's actual outcome.
