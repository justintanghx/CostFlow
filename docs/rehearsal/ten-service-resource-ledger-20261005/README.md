# Ten-service resource ledger and bounded cleanup proposal — 2026-10-05

**Review status: proposal and local evidence only; no further cloud trial is justified yet.**
The `ab9aabca235dfc81076d83d00bc00d9a207a418f` entry-capacity no-op avoids unnecessary
SDK planning when measured free root space is already 13GiB. It does not establish
enough space to finish a cold exact-Supabase acquisition followed by the complete
ten-service chain. This report leaves that preparation branch, the operational
controller, the frozen executor, all image pins, and all workflows unchanged.

The evidence base is the existing repository and historical synthetic readbacks.
This work performed no Actions dispatch/retry, registry download, actual SDK
access or deletion, Docker mutation, production call, permission change, daemon
change, new machine, storage creation, deployment, or integration-ref mutation.
The one destructive example below uses a newly created, task-owned small fixture.
It is not a hosted-runner or ten-service qualification.

Construction base is `ab9aabca235dfc81076d83d00bc00d9a207a418f`, tree
`b0a484bc0abb5b0f5f618a71ceac3d5e8141c866`. Frozen runtime/source remains
`ff1d62e24aefba6628045578da85ff3fa3c32a06`, tree
`1ea7207212b1ebe3fd1a9e4b6695d3b59e11239a`. The preserved recovery checkout is
`e7a82530ea6c2cbd1a886192da50636cb5bc23d9`; the saved interpreter is Python 3.13.7.
Integration owner `01a1012e-82c7-7237-9fc5-085cac23f01f` retains merge authority.

**Phase ledger and what each guard proves**

All GiB/MiB values below use powers of two. Root free space is measured on the
root filesystem; `/mnt` on the observed runner is the same device and provides
no separate capacity credit. Initial root space already includes both checkouts.

| Phase | Root requirement / admitted additional growth | Retained or released state | Resource and evidence limit |
|---|---|---|---|
| Early capacity check | 13GiB measured entry gate; SDK work only if below it | Existing checkouts are already charged; any hypothetical reclaim needs fresh free-space readback | Cheap host memory upper bound only; full effective memory/CPU admission comes later. Existing 60s SDK deadline, 30,000 entries/package, 256MiB controller AS and metadata/output limits remain unchanged. |
| Python 3.13.7 + minimal dependencies | `B`, additional root use, **unknown** | Installed Python/dependencies remain for the chain; download/unpack scratch may overlap | `PIP_NO_CACHE_DIR=1` removes pip's persistent cache, not download/unpack peak. No same-run before/after observation establishes `B`. Three-minute workflow step cap is a time limit. |
| Exact Supabase PG acquisition | Entry at least 13GiB; live added-growth ceiling 5GiB; root floor 8GiB | The PG image remains for runtime; only transient pull state may be released | 180s pull command cap, entry at least 1,170s remaining, complete effective memory at least 4,544MiB and CPU at least 2,000 millicores; COW driver required. Exact cache hit returns without pull. |
| Remaining images and serial application builds | A **new** post-PG 13GiB gate; separate 5GiB added-growth ceiling; root floor 8GiB | Four vendor images, two Python bases, three application images and tracked source/context files remain until teardown | 210s phase deadline; classic builds each 1CPU/1GiB, equal memory-swap, no parallel builds. Each first application image must inspect at no more than 512MiB after build. This does not bound earlier pip/unpack/build peak. |
| Ten-service runtime and its retained core cleanup | Fresh runtime gate at least 9GiB; 1GiB added-root ceiling; floor 8GiB | PGDATA/WAL/temp data live in tmpfs; runtime containers/network are later released; acquired images remain for outer cleanup | 600s work plus cleanup within the shared 90s allowance. Ten container memory limits total 3,264MiB / CPU 2,000 millicores; full admission adds 1GiB system + 256MiB helper reserve. |
| Outer owner cleanup/readback | Another monitor allows at most 1GiB additional root growth from cleanup entry; floor 8GiB | Exact run-owned image DAG and literal files are removed; baseline/shared objects are preserved | Shares the bounded 90s cleanup deadline. No broad prune, retry pull or daemon reset. Unknown partial-pull ownership blocks a complete-cleanup claim. |

The growth guards are live samplers with exit readbacks, **not filesystem hard
quotas**. A brief transient between samples is not ruled out. The source contract
requires complete coverage and no excessive sample gap; violating any guard
blocks the terminal. Memory/page-cache pressure from daemon pull/build extraction
has no separately validated peak beyond these live resource floors. Cleanup
usually frees space, but its additional-growth allowance cannot be silently
treated as zero when promising a complete terminal.

The two 13GiB readings mean `8GiB reserve + 5GiB next-phase allowance`. They do
not reserve 26GiB concurrently. However, their baselines differ: the serial phase
begins **after** PG acquisition, with that PG image still present. The original
serial-image budget explicitly charges cached-PG acquisition as zero. Subtracting
the observed PG cost from the serial 5GiB allowance would therefore remove a
different phase's budget. A future `8GiB + validated remaining peak` gate would
require a supported remaining-peak bound and a reviewed executor/sampler contract;
this proposal changes neither frozen gate nor allowance.

Let `F0` be initial free root space, `N` actual reclaimed free space, `B` bootstrap
growth, `Gpeak/Gnet` PG peak/retained growth, and `Speak/Snet` serial peak/retained
growth. A useful complete-path check must include:

```text
F0 + N - B                    >= 8GiB + Gpeak, and >= 13GiB before PG
F0 + N - B - Gnet             >= 8GiB + Speak, and >= 13GiB after PG
F0 + N - B - Gnet - Snet      >= 9GiB before runtime
cleanup-entry free space     >= 8GiB + cleanup's admitted additional peak
```

For conservative planning under the **current admitted phase ceilings**, with
no credit for unmeasured releases, the cold-PG path needs 18GiB + `B` to promise
the next 13GiB gate, 19GiB + `B` to promise the runtime 9GiB gate after both 5GiB
phases, and **20GiB + `B`** to cover both 5GiB phases, 1GiB runtime, 1GiB outer
cleanup and the 8GiB floor. These are sufficient-budget calculations conditional
on the sampled ceilings holding; they are not measured minimums or a hard-quota
proof. With PG already cached, conservative full remaining allowance is 15GiB
at serial entry, not merely its 13GiB admission threshold.

**Fixed image and source ledger**

The exact reference/config identities are already sealed in
[image-metadata.json](../ten-service-runner-admission-20261005/image-metadata.json).
No floating tag, ordinary PostgreSQL substitute or re-resolved image enters this
proposal. The data below reuses those existing manifest/inspect observations.

| Image/component | Recorded bytes | Meaning and remaining uncertainty |
|---|---:|---|
| Exact Supabase PG, 48 layer descriptors | 680,776,146 compressed | Expected reference is `supabase/postgres@sha256:af083ef64d0408c8f098ee6f5c364a59b26f36fbc0f3a334a62c5c1d57362e9b`; expected config is `8613ba8eab946dff6674a2db6aab75b80aa101da39035fe20f62b0c7591ab35d`. Expanded inspect `Size` is not recorded. Compressed descriptors do not bound disk allocation or extraction peak. |
| GoTrue | 53,580,907 prior logical / 26,259,857 compressed | Prior inspect is not a current COW runner's physical allocation. |
| Kong | 359,784,126 prior logical / 109,433,538 compressed | Same scope. |
| PostgREST | 21,045,456 prior logical / 6,301,482 compressed | Same scope. |
| Supavisor | 1,056,589,100 prior logical / 327,072,637 compressed | Largest remaining compressed image; descriptor sum is not a proven maximum scratch allocation. |
| Two exact Python bases | 126,455,078 + 127,582,225 prior logical | Compressed descriptors are absent from the existing receipt. No new registry read performed. |
| Four vendors + two bases | 1,745,036,892 prior logical; vendor compressed total 469,067,514 | Shared layers may make this sum conservative; containerd may retain compressed content plus expanded snapshots. Neither fact establishes the physical peak on the selected runner. |
| Three application images | 3 × 512MiB = 1,610,612,736 cap | Business image is reused by projection/retention, so there are three built image identities, not five. Python base layers overlap the prior sum. Post-build `Size` caps do not cap build scratch. |
| Frozen complete source tar | 49,100,800 exact stream bytes | Read-only `git archive` measurement; SHA-256 recorded in `calculations.json`. No persisted tar or file contents published. |
| Three context tars | 12,144,640 + 174,080 + 61,440 exact bytes | Business includes `business_api` + `costflow`. Context extraction duplicates these tracked bytes during acquisition. Existing aggregate tracked-file check is 128MiB at context checks; subsequent bounded journals add overhead. |

Serial CLI pulls do not force Docker's layer downloads/extractions to be serial.
Classic build removes intermediate containers with `--rm --force-rm`; intermediate
or shared layers can remain until owner cleanup. The label-only final build
shares existing COW layers. Neither provides a measured peak for pip extraction,
Docker content-store/snapshotter coexistence, metadata, command captures or logs.
No vfs clone forecast is transferred into a COW budget.

The older [budget.json](../ten-service-runner-admission-20261005/budget.json) sums
5,092,008,409B, leaving only 276,700,711B below 5GiB. It is explicitly an estimate:
its 512MiB build transient, 327,072,637B download scratch, 64MiB logs/evidence and
128MiB filesystem-metadata rows have no measured hard ceiling. Its 512MiB
`synthetic_pgdata_and_runtime` row combines unlike resources: PGDATA is tmpfs,
so its RAM capacity must not be presented as root allocation. Excluding that
whole combined row as a classification sensitivity yields 4,555,137,497B, but
any actual root-backed runtime growth still needs its own allowance. That figure
is not a corrected measured budget and does not validate a smaller serial root
peak. The old receipt is preserved unchanged.

**PGDATA, WAL, temporary data and RAM**

The exact ten-service executor gives DB a 512MiB cgroup memory cap and a 256MiB
PGDATA tmpfs. DB configuration tmpfs is 16MiB, socket tmpfs 8MiB, every container
has `/tmp` at 32MiB, and Kong adds 64MiB. These are mount capacities within
container memory accounting, not additional root-disk reservations or allocations
to add outside the 3,264MiB container total. Data, indexes, WAL and PostgreSQL temp
files under PGDATA share its 256MiB capacity.

Overrides include 32MB shared buffers, 60 connections, 1MB work memory, 32MB
maintenance work memory, `max_wal_size=128MB`, `min_wal_size=32MB`,
`temp_file_limit=16384` and no logging collector. PostgreSQL documents
[`max_wal_size` as a soft limit](https://www.postgresql.org/docs/15/runtime-config-wal.html),
and [`temp_file_limit` as a per-process limit that excludes explicit temporary tables](https://www.postgresql.org/docs/15/runtime-config-resource.html).
They cannot be summed as a database-wide hard bound. The exact Supabase schema,
Auth, Supavisor and business/job/AI runtime's live RAM, WAL and temporary-data peak
is still unqualified under DB512MiB/PGDATA256MiB. Ordinary PG/vfs evidence cannot
close that gap. Production's 4GiB host and swap readback are not trial capacity.

**Historical observations and candidate capacity**

| Observation | What is actually supported | What is not supported |
|---|---|---|
| Exact Supabase run37146137477 | Initial root 14,345,584,640B; latest root 12,008,001,536B; whole-job decrease **2,337,583,104B**. Exact PG cold pull passed the historical 4GiB observed-growth guard; synthetic DB used 768MiB, PGDATA256MiB, 37 rows. [Receipt](../same-host-native-path-attempt-20261003/receipt.json). | The whole-job delta includes private fixture/OS activity; it is not PG inspect `Size`, isolated PG retained allocation or maximum transient. It did not run ten services. Its 4GiB historical ceiling does not replace the current 5GiB guard. |
| Qualified fresh restore run37082582776 | Preserved 15 sessions / 17 fresh restores + TLS evidence uses **ordinary PG15.8** with Auth/Kong/PostgREST. [Archived CI receipt](../../qualification/archive/2026-10-03-fresh-cluster-qualified/records/ci-receipt.json). | It did not acquire the fixed Supabase PG image or run the complete ten-container stack, and supplies no exact-Supabase peak. |
| Partial managed staging | vfs, failed Supabase pull for no space; ordinary PG fixture used 79,444,228B PGDATA, and broader vfs image cloning exceeded the earlier forecast. [Readback](../synthetic-staging-startup-20261005/startup.evidence.json). | vfs disk consumption is not the allowed COW driver's bound; Admin startup and the complete chain did not pass. |
| run37324072993 early capacity | Entry root **14,267,363,328B** (about 13.29GiB), no deletion; inventory of three NDK versions; `sdk_plan_bound` before any SDK mutation. [Readback](../ten-service-plan-bound-readback-20261005/README.md). | Full effective CPU/memory admission, Python bootstrap, PG pull, runtime and cleanup of admitted runtime objects were not reached. Which private/public planning sublimit failed is unknown. |

The observed entry exceeds 13GiB by only **308,719,616B**. Earlier
run37307320026 reported 13,146,099,712B after bootstrap; its 1,121,263,616B
difference from the newer entry belongs to a different runner and is **not a
measurement of `B`**. The 512MiB bootstrap value below is a scenario, not a bound.

Observed NDK inventory below uses allocated blocks; actual released bytes may be
less, especially with shared/open storage. No deletion or new inventory occurred.
All three roots were UID0. The largest candidate is the one exact proposed path
`/usr/local/lib/android/sdk/ndk/29.0.14206865`; only fresh capability, identity,
mount, unusedness and free-space readbacks could admit it on a later reviewed host.

| Fixed version | Observed allocated bytes / entries | Best-case free root after this one reclaim | Max PG retained growth before post-PG13GiB with `B=0` | Margin versus historical whole-job delta, with 512MiB bootstrap scenario |
|---|---:|---:|---:|---:|
| 27.3.13750724 | 2,076,151,808 / 9,278 | 16,343,515,136 | 2,384,871,424 | −489,582,592 |
| 28.2.13676358 | 2,315,948,032 / 8,997 | 16,583,311,360 | 2,624,667,648 | −249,786,368 |
| 29.0.14206865 | 2,519,814,144 / 10,306 | 16,787,177,472 | 2,828,533,760 | **−45,920,256** |

Without bootstrap, the largest version's margin over the historical whole-job
delta is only 490,950,656B. Even its best-case reclaim cannot cover the current
5GiB PG allowance and still guarantee the next 13GiB gate. A single version is
therefore only conditional on validated `B + Gnet <= 2,828,533,760B`, actual
reclaim, PG transient reserve and all later phase inequalities. It is not a
complete-path solution merely because historical PG once fit.

For scale only, all three observed allocations total 6,911,913,984B and produce
best-case free root 21,179,277,312B. That is **832,430,080B short** of the current
20GiB + 512MiB scenario. A proposed *stricter* PG peak of 4GiB would make the
full-cap scenario 19GiB + `B`; all three with `B=512MiB` would leave only
241,311,744B. This is not an implemented change, validates neither bootstrap nor
physical reclaim, and is not permission to delete additional versions. It shows
why both disk phases, bootstrap and cleanup must be accounted for before retry.

Read-only inspection of the **existing local vfs daemon** found six baseline
images, no containers, and all seven required immutable vendor/Python references
and expected config IDs absent. [Cache readback](image-cache.json) made zero
registry requests and zero mutations. It supplies no usable exact cache, and is
not a readback of a future hosted COW runner. Historical hosted jobs are finished;
their successful pulls are not persistent cache available to another job.

**Standard-library deletion proposal and actual small example**

Python's documented [`shutil.rmtree`](https://docs.python.org/3.12/library/shutil.html#shutil.rmtree)
uses its fd-based symlink-resistant implementation when available; the
`avoids_symlink_attacks` flag exposes that capability. `dir_fd` is supported from
3.11 and `onexc` from 3.12. The saved local Python3.13.7 reports the capability
true. [Python3.13 documentation](https://docs.python.org/3.13/library/shutil.html#shutil.rmtree)
also describes its error behavior. Actual hosted early Python3.12.3 has not been
executed in this task: a future proposal must require its version and capability
readback, rather than treating these docs as a hosted result.

The mature primitive handles internal symlink races; it does not enforce SDK
unusedness, UID boundaries, mount boundaries, hardlink policy, a deadline or an
expected top inode saved by our caller. A caller's pre-call `stat` followed by
`rmtree` alone leaves an ordinary-directory replacement gap. Keep the current
bounded read-only inventory, anchored ancestor FDs, expected revision/root
identity, same-device/no-mount/ownership checks and refusal limits. Require
existing effective delete/capture permission; any denial blocks. No chmod/chown,
sudo workaround, ignored errors, enlarged scan ceiling or broad scope is proposed.

A lean candidate sequence for **one fixed reviewed unused version** is:

1. Capture root/ancestor identity and allocated bytes with the existing bounded
   inventory, under the current deadline and one-package entry limit. Persist a
   small top-level intent containing the exact selected path/version/identity.
2. Atomically move that literal version into an already task-owned, private 0700
   directory on the same filesystem, using `os.rename` with anchored source and
   destination directory FDs. Verify the captured dev/inode/UID/GID/mode against
   the expected root before any recursive delete. Rename is metadata work and
   does not duplicate the subtree.
3. For that verified private child only, require `shutil.rmtree.avoids_symlink_attacks`
   and call `shutil.rmtree(literal_child, dir_fd=private_fd)` with errors propagated.
   Record absence, fresh root free space, elapsed time and error class/errno.
4. Identity mismatch, permission denial, timeout or deletion error blocks runtime.
   Retain a mismatched captured payload; do not automatically restore over a
   possible replacement or claim complete cleanup. The intended top receipt is
   version/path/identity/allocated bytes/count/before-after capacity/status/errors,
   not a per-leaf JSON deletion journal.

This sequence assumes the private directory has an exclusive task writer and
the fixed unused SDK tree is not concurrently being changed by SDK tasks. It
does not prove immunity to a concurrent adversary with the same UID, newly
inserted foreign objects or changing mounts. It needs a reviewed scope and the
existing checks; it is not a general recursive-deletion framework. Neither this
sequence nor any operational cleanup change was implemented in this branch.

The actual task-owned local example used the same sequence, existing anchored-FD
read-only helper and saved Python3.13.7. [Example readback](stdlib-example.json)
records the following actual results:

- Eleven entries, sparse data and an external symlink: apparent regular bytes
  21,139,184; allocated bytes **4,399,104**. The verified captured directory was
  removed, external sibling target preserved, and observed free root increased
  by exactly **4,399,104B**. No per-leaf deletion log was produced.
- An ordinary-directory replacement failed expected-root identity comparison;
  `rmtree` was not called. Both original and replacement payloads remain in the
  owned fixture. The failed capture was retained without overwrite/auto-restore.
- Direct standard-library deletion of a top symlink raised `OSError`; its target
  was preserved. Exact errno was not persisted, so no specific errno is asserted.

This is three small filesystem cases, not SDK permission/mount qualification.
The fixture `/workspace/costflow-resource-ledger-owned-example-jep24t15` retains
the preservation cases until **2026-10-12**. Cleanup requires a separately reviewed
literal list under the storage runbook; it is not added to an automatic deletion
mode. The stdlib source hash and top object identity are in the readback.

**Remaining review decisions and evidence boundaries**

A future retry needs a complete resource case for the actual already-operated
COW runner: same-run bootstrap growth, exact PG retained/transient allocation,
remaining-image/build transient bounds, measured reclaim or genuinely present
exact cache, cleanup capacity and effective memory/CPU/time. One NDK proposal
may be reviewed only when those bounds fit its actual capacity. Current evidence
does not justify extending deletion to other SDK versions or replacing immutable
images. No new machine, grant, cache service, paid quota, broad prune or daemon
change is needed to write this proposal, and none was performed.

The production consistent-backup definition, approved private off-host destination,
server read/transfer authority and real-data recovery remain separate gates.
Neither the qualified ordinary-PG synthetic fresh restore nor this resource
audit qualifies real production data or the complete exact ten-container stack.
No production dump, credentials, config content or business data is in this report.

`calculations.json` preserves arithmetic and source hashes; `image-cache.json`
and `stdlib-example.json` preserve the two actual local observations.
`validation.json` records focused document/evidence checks and unchanged code.
The prior ab9 code fixture result remains **230 passed / 40 deselected**; it was
not rerun for this documentation-only change. No full suite, native ten-service
chain or cloud rerun is claimed. Publishing this normal preparation branch is
authorized; activation and integration remain with the owner after review.
