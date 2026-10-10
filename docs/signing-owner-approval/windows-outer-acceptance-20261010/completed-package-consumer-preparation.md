# Completed-package consumer preparation

The isolated history below is now superseded for source preparation by the
[combined module checkpoint](completed-package-combined-preparation.md): accepted
consumer `4d1ad027d65cf55f1bd6703a79212e9d0bc41ab3` and accepted author
`f80d96ca7662b8d1f349db620cb58ffca1785c9e` are integrated in a new preparation
branch. Operational approvals and Windows qualifications remain disabled.

This patch starts at accepted consumer `a9d0cf3b10c86f466676bbe721cb0afcd4f15289`
(tree `0b5fe2843dda5935b7c4a24ec7ab90e5b6e84356`). It reads the API published in
author checkpoint `2d2e85ab4c64e2e9f31e9ecee16fbd5a458b0c8f`, tree
`e01d641dc38cfce612422ebbd4ae33c4025e8b5b`, without merging that checkpoint or
changing any of its 17 files. The intake module is deliberately absent here.
All local completed-package tests use an explicitly marked API test double.

## Consumer boundary

`cloud_windows_acceptance.py --profile current-source` keeps the separately
hash-bound signed-directory input and original 13 signing receipts. Completed
mode additionally requires all five `--completed-package-*` policy/run/artifact
inputs and three `--outer-*` approval/confirmation inputs. It accepts only full
scope, and rejects mixing these inputs with old live checkpoint/completion
inputs. A plan performs no acquisition or installation and reports
`execution_ready=false`. Existing modes retain their packing path.

The published call is:

```python
consume_signed_package(policy_path, policy_sha256, owner_run_id,
                       artifact_id, artifact_sha256, destination, *, deadline)
```

The caller creates a fresh identity-bound `completed-package` parent under its
fresh literal runner root. The API's `intake` destination must be absent, as
required by the published interface. Returned paths must be `Path` instances at
the exact verified layout; the original root run/artifact/request, source,
version and complete signed payload must match the original signed-directory
intake. The original producer pack readback is consumed as authenticated data,
with no restored Invocation or signing controller. Its producer `pack_calls=1`
remains unchanged; the separate QA receipt reports `qa_pack_calls=0`.

The consumer bounds receipt sizes before reading/hashing them, verifies their
retained identities, and checks all five completed package files before native
use. The existing wrapper, FullSetup, signature, packaged stub, baseline,
upgrade, shipping, recovery, process ownership and machine-public-store checks
remain required. Native installation uses the completed FullSetup path directly.
For a completed package the signed generated stub comes from the authenticated
manifest's retained `evidence/stub/signed/CostFlow_ExecutionStub.exe`; the producer
`fixture_files` field contains only the original application files. Its exact
bytes/hash and `generated_stub_sha256` must agree. Its retained identity is
rechecked with the package and trust evidence before outer baselining/use.

## Failure and retention

A durable negative receipt precedes intake. Signing/PFX configuration is refused
before it; acquisition tokens are removed in `finally` before native signature
or installation QA. Intake rejection never enters the outer continuation.
Failure cleanup checks the fresh parent's original identity and reuses the
existing `cloud_unsigned_product.diagnostic_cleanup` literal bounded inventory.
Only files in that owned parent are eligible. Links, foreign/replaced identity,
timeouts or deletion failure preserve remaining state, retain a negative cleanup
receipt, and prevent success. No recursive deletion command or arbitrary root
cleanup was added. Cancellation retains the negative receipt too.

The entire owned pre-handoff block catches `BaseException`, including after
successful intake and during preparation, signature checks or package readback.
It records bounded owned-parent cleanup before re-raising the same cancellation
object (`KeyboardInterrupt` or `SystemExit`). Cleanup failure or a second
cancellation keeps the cleanup receipt negative and does not consume the original
termination. It never enters the installer continuation on these paths. Legacy
mode cancellation still propagates immediately.

The original monotonic clock is shared: work/intake ends by 1170 seconds,
process or failed-intake cleanup by 1190, trust cleanup by 1195, within the
1200-second batch. No per-phase clock restarts or larger upload/retention limits
are introduced. The completed QA summary uses the existing fsynced 64 KiB
writer and one-day retention requirement. It reports the actual outer execution,
completion count, process cleanup and trust cleanup returned by the existing
outer continuation. If that continuation returns no terminal, execution/count
remain `null` (unknown), `outer_terminal_received=false`, and success stays
false. It does not reuse the old inner-only summary's constant trust/outer
execution flags. All release/product/trust/consumer qualification flags remain
false.

## Independent review and native boundary

At the isolated checkpoint, author candidate `05d94f36a4aed8065e03086320783f7d83c54f5b` (tree
`91a2236af63292b0c4d9be22964dc8f0063adc2d`) delivered the deadline, bounded-read,
latest-producer and separate temporary CurrentUser Root fixes. It is still under
independent review and was not combined. This consumer defines or enables none
of that approval schema. The real intake must
finish that envelope and prove its cleanup/baseline restoration before returning
success. Only after that success may the existing outer continuation take its
machine-store baseline. Owner-stage temporary-root authority must never be reused
as QA authority. Signing credentials stay absent.

The unchanged Path-returning API now writes `destination/qa-trust-readback.json`,
bound by `intake-readback.json.qa_trust = {bytes, sha256}`. Before handing off to
the outer continuation, the consumer requires the exact ten-field success shape:
`confirmed`, `baseline_preserved`, `introduced_absent`, `store_closed`,
`deleted_contexts`, `preexisting`, `approval`, `account_sid`, `qa_run_id`, and
`verifier_processes`. The first four must be Boolean true. The deletion count is
an integer 0 or 1, consistent with the Boolean preexisting state; the verifier
count is an integer 1–32. The account and run match the independently pinned
approval's `qa_context`, and the run must be this QA job's run, never the owner
stage's run.

The approval descriptor must name the existing literal
`RUNNER_TEMP/costflow-derived-qa-approval/approval.json` and match its exact bytes
and `COSTFLOW_QA_TRUST_APPROVAL_SHA256`. The consumer only reads this evidence;
the real intake owns approval validation and native account verification. It
does not create, approve, copy or import an authority. The approval and trust
readback identities are retained and rechecked by the existing package manifest
guard before `MachinePublicStores` can take a baseline. File, approval-pin or QA
run drift blocks that entry. The bounded public summary carries only the trust
readback byte/hash identity, not account SID or approval contents.

The new local fixtures use `local.api_test_double.not_authority`, deliberately
invalid as a real approval. Negative and drift tests prove the consumer boundary
with inert files and native adapters; they do not approve or rehearse trust.

The combined checkpoint reconciles source/code pins and tests the actual Python
intake graph and consumer together using explicit GitHub/native doubles.
Operational execution still requires explicit independent owner approvals and
accepted fixed inputs. The isolated API-double tests establish consumer wiring,
zero QA packing, failure ownership and terminal propagation only. They do not
establish Windows, Authenticode, UAC, certificate-store, installation, upgrade,
shipping or recovery acceptance.

The accepted installer's synchronous WMI query still has no intrinsic timeout;
the external QA clock does not prove a product-side bound. Its existing
machine-wide by-name taskkill still lacks owned-root/PID scoping and can race.
No product claim or new authority resolves those limits. CI, workflows,
main/PR4/tags and all disabled permission/runtime decisions stay unchanged.
