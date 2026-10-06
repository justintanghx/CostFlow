# Native ten-service synthetic qualification and cleanup history

## Accepted native ten-service run — 2026-10-06

The [single latest qualification entry](../../CLOUD_FULL_PLAN_STATUS.md#latest-qualification-native-ten-service-synthetic-chain)
points here. [Run37412719979, attempt1](https://github.com/justintanghx/CostFlow/actions/runs/37412719979)
completed **successfully** after the reviewed bounded cleanup repair. Job112104521163
ran04:14:19–04:19:55UTC,336seconds; main step04:15:03–04:19:50UTC,287seconds.
Main, evidence preservation, upload, terminal gate and all actual post-steps
succeeded. All seven persisted workflow outcomes and all eight actual gate
inputs match the accepted source-bound budget packet. D only observed/downloaded
this run: no dispatch, retry, cancellation, billing-ledger write or server call.

| Immutable identity | Exact value |
| --- | --- |
| Source S | `53044c1bd3c1dcb22df6f367e06d5e6de28e6fe2` |
| Source tree T | `30918ba1fef008d296b4b1c761b3034cabc52230` |
| Construction K / tree | `b636370569fe572a29279fad7b61880199124396` / `9e1ba090e75415b5fbeaf240bde940a1cb189b2f` |
| Immutable construction ref | `prep/cloud-ten-cleanup-wait-code-20261006`; K's parent is S and its only code difference binds `SDK_UNUSED_SOURCE` to S/T |
| Artifact | `ten-service-cloud-summary-37412719979`, ID11389733758, ZIP5279bytes, expires2026-10-07T04:19:51Z |
| Downloaded ZIP SHA256 | `ecc4efffbeac41c8150df8e29145067ea3093a74ee03a8979e97e424250dc2b1` |
| Original summary | [run-37412719979-summary.json](run-37412719979-summary.json),25542bytes, SHA256 `c0188b036cfcaf52b6fe87b4b3d379354f61ce8711f5e4846e8368cf52854893` |
| Read-only safety audit | [run-37412719979-readonly-audit.json](run-37412719979-readonly-audit.json),14774bytes, SHA256 `acbf0c2ba0f4b58352a54cd5ba90ddc964b968b0a6c04fe8650cc79f55a2d4e6` |
| Safe API/clock/input observation | [run-37412719979-api-observation.json](run-37412719979-api-observation.json),27939bytes, SHA256 `a32914bbd0079fe4b9b1e5aee78140c5d5d19aa183e25ccd1b8073eca422d5e5` |
| Archive readback | [run-37412719979-archive-readback.json](run-37412719979-archive-readback.json),222bytes, SHA256 `672097b195f8e374779d4a70b33ffac51fa78a0368b395cfe56e857a53296cc1` |

The public summary is preserved byte-for-byte from the ZIP's sole regular
nonsymlink `summary.json` member. It reports `status:passed`,
`native_ten_service_qualified:true`, runtime qualification/cleanup true and
`production_recovery_qualified:false`, with zero production calls and$0 maximum
incremental spend. The138-check audit is a readback of existing bytes and frozen
source, not138 tests or another native execution. Independent review's70 tests
are separate; the repair had98 distinct focused cases and101 case executions.

Direct public readback verifies all32 oracle fields: PG150008,69 auth migrations,
74 business ledger entries, UUID session shape, pooler tenant/metadata, all15
session cases, seed/ACL/revocation, TLS1.2/1.3, Admin negative boundaries and
workflow/MFA, two AI workers, four bootstrap/five import jobs, matching SQL/provider
total50.00, unchanged protected state and retention's old/current/audit counts.
Two snapshots25.765901seconds apart retain the same ten running container/image/
start identities and exact nonroot/resource limits, no OOM and restart0.

The runtime lasted62.113733seconds. Its125 resource samples have maximum gap
0.628588seconds, minimum root free17,156,124,672bytes and minimum memory available
5,847,310,336bytes. First outer cleanup completed in42.682463seconds within the
unchanged90second phase cap:55 owned images removed,6 baseline images preserved,
zero protected shared images and no errors. Native and SDK cleanup flags are
complete. There is no prior failure or recovery promotion in this successful
run. VM teardown was not observed. Frozen acceptance enforces the private
proof-file byte hashes and container/network/relay/process/file/baseline absence
before passing; the audit independently checked the public safe reader and
frozen guards, not the full private proof contents. Those private files and
credentials/business identities were neither uploaded nor downloaded.

No more ten-service rerun is planned. The earlier failed run and repair evidence
below remain immutable historical evidence. Actual production recovery needs
the [existing owner inputs and bounded execution path](../../../deployment/server-reference/OWNER_RECOVERY_SETUP.md#read-only-recovery-inventory--2026-10-06);
synthetic qualification does not fill those inputs.

This documentation handoff passes17 focused static review checks, including all36
new local links/anchors, byte-exact originals, unchanged scripts/SQL/workflows,
the sole inert-reference hash update, private-output exclusions, all16 push branch
filters, the saved clean e7 checkout, Python3.13.7 and the five-worktree limit.
The [safe production recovery gap audit](production-recovery-gap-audit.json)
contains that review plus the three actual fixed API reads and the successful
network-free112-artifact recovery audit. No product tests, old synthetic lane or
native ten-service runtime were repeated for this handoff. No costflow/ code
changed, so generated product documentation was not rerun.

## Earlier failed run and reviewed repair

Run [37409829347](https://github.com/justintanghx/CostFlow/actions/runs/37409829347) finished **failed**, attempt1, on frozen construction fa50699e0ab06f03dfe846b0d2e537a167ba30d2 / source a52d9a58a1aaabda60d3baecd1ee683e9a98545b. Job112095536182 ran03:37:11–03:43:07UTC,356seconds. Main execution failed at owned_cleanup with owned_cleanup_incomplete; the two cleanup errors were baseline_inventory_changed and cleanup_command_timeout. Always recovery completed successfully, but the terminal gate correctly retained the run failure. The original API observation, final summary and read-only audit are preserved byte-for-byte here.

Frozen source order establishes that the internal native ten-service execution returned passed/ten_service_qualified:true before this outer cleanup failure: Acquisition.execute rejects any other result, and run assigns owned_cleanup_incomplete only after execution returns without an earlier failure. Native final acceptance and proof readbacks therefore returned, including the session/seed/ACL, TLS/MFA/Admin, worker/import and retention assertions. This is **an inference from the directly observed failure and frozen control flow**, not separately retained SQL telemetry. The final artifact has runtime_evidence:{}; neither its full private runtime receipt nor standalone oracle values/snapshots were uploaded. Consequently, internal runtime qualification is supported by that control-flow inference; **final run qualification remains false**. Real production recovery is unqualified.

The final recovery directly verifies52 images removed,6 baseline images preserved, all10 containers absent, network absent, six relays closed, no owned processes and completed SDK namespace closure. Its cleanup monitor observed33.271166seconds. The first cleanup monitor observed18.570seconds, below the existing90second phase budget. More than18minutes remained on the global absolute deadline at main completion. The workflow sets that deadline once at gate entry to24minutes, within its25minute job ceiling; main and evidence steps retain20minute and2minute ceilings. Each cleanup invocation gets up to90seconds, capped by the same original absolute deadline; core and outer owners share that invocation's budget. Each command also reserves four seconds for finalization. Those budgets were not exhausted by the observed first cleanup duration.

The narrowly tighter limit was `image rm --no-prune` at five seconds, versus Acquisition.docker's existing30second default. The original artifact does not identify the timed-out image, its precise delete latency or the first attempt's removal count. Recovery's52 removed images is directly observed; it does not establish the initial plan size or prove that zero images were removed first. Captured111/116byte nonzero command metadata may include expected absence inspections and cannot establish a daemon error. No automatic retry, rerun or dispatch was performed to fill these gaps.

The repair permits each planned owned image deletion to use the existing30second command budget. The90second shared cleanup budget, original absolute cap, four-second finalization reserve, nonforce/no-prune command, child-first plan, literal reference/owner recheck, baseline preservation, final whole-inventory equality and residual assertions are unchanged. Nonzero conflict results are not retried. This permits slower authorized deletion within existing budgets; it does not guarantee that arbitrary image deletion delays fit them.

Recovery previously applied the failure-only diagnostic reducer to prior successful runtime_evidence, losing its status, safe oracles, snapshots and resource sampling. Recovery now reads the already existing bounded, nonsymlink private runtime receipt through Acquisition.runtime_metadata before cleanup, preserving its reviewed safe fields. It does not upload the private receipt. Malformed metadata receives the existing sanitized diagnostic while cleanup continues. Recovery still writes top-level status:failed/native_ten_service_qualified:false, even when retained internal runtime status is passed and recovery cleanup is complete. Prior failure/stage/cleanup errors remain evidence.

The old five-second bound was reproduced using the existing cleanup_images→docker→command path and an actual owned Python child with a six-second delay. The corrected old-bound control failed at5.015728seconds, reaped its owned child and preserved the modeled image. The same six-second fixture passed in6.114563seconds with the new30second allowance. It uses modeled image metadata and no Docker daemon, network or production calls. A forced old five-second bound and a shorter absolute budget both still reject and reap the child. Shared references, reference drift and nonzero command results still retain the image. A preceding test harness argv mismatch was corrected to the actual interpreter argv; product process ownership checks were not relaxed. Only the valid corrected old-bound observation is published.

Three passing JUnit files contain **98 distinct focused cases**, zero failures/errors/skips:14 repair cases,42 retained privacy/admission/workflow/controller cases and42 whole-controller cleanup cases. The original recovery evidence loss was separately reproduced as two KeyError(runtime_evidence) failures before the patch; the repaired passed/failed/malformed receipt cases and foreign-path refusal all pass. Existing complete controller tests retain final inventory equality, residual and failed-runtime nonpromotion assertions, plus real owned child timeout/kill/reap checks. Ruff and diff checks pass. These are command-child and model/controller checks, not a new full native ten-service run. No full326-case/native/large SDK fixture rerun was required for this narrow patch.

scope-audit.json verifies that only Acquisition.cleanup_images and recover changed in product code; normalizing the30second argument and removing the one metadata-read block restores the previous AST exactly. All119 tracked SQL files, the retained123 archive inputs, runtime helper, owners, workflow, inventory tool, pinned image inputs and shipping recipes remain unchanged. No costflow/ code changed, so generated product documentation was not rerun. Python3.13.7, the saved clean e7a82530 checkout and the five-worktree limit are preserved. Scratch test evidence expires after seven days; published evidence follows repository lifecycle policy.

Source S is53044c1bd3c1dcb22df6f367e06d5e6de28e6fe2, tree T30918ba1fef008d296b4b1c761b3034cabc52230. Construction K isb636370569fe572a29279fad7b61880199124396, tree9e1ba090e75415b5fbeaf240bde940a1cb189b2f. K's parent is S; its only source difference is SDK_UNUSED_SOURCE bound to S/T. The immutable code ref [prep/cloud-ten-cleanup-wait-code-20261006](https://github.com/justintanghx/CostFlow/tree/prep/cloud-ten-cleanup-wait-code-20261006) was pushed and read back exactly at K. The normal evidence branch is prep/cloud-ten-cleanup-wait-20261006. Three existing source-binding/manual-workflow/embedded-Python checks were repeated on sealed K and passed in0.400seconds; those identities overlap the98 cases above, giving101 passing executions and98 distinct cases. The unchanged large SDK fixture gate was not repeated. Every push branch filter was checked; neither preparation branch matches one.

The sealed tuple and exact test/evidence bindings are recorded in construction-bindings.json and review-handoff.json. Any future hosted execution requires independent review of the new tuple plus the integration owner's current source-bound zero-spend budget/execution decision. The previous session-scope review and budget packet remain historical evidence for their own tuple. No production access, server invocation, credentials/data access, new grants/keys/storage/resources, deployment, integration/main mutation or billing-ledger mutation occurred. Production backup destination/access/secure transfer and real restore/deploy qualification remain separate owner decisions.
