# Disabled completed-package combined source preparation

This new preparation branch integrates only the two accepted exact sources:

- Consumer `4d1ad027d65cf55f1bd6703a79212e9d0bc41ab3`, tree
  `42dbb3db626e93ed64b15b7bfc0cf63ec2e923c2`.
- Author `f80d96ca7662b8d1f349db620cb58ffca1785c9e`, tree
  `d3bf839f38b98165b58743d59612ff0154e0371e`.

Their common ancestor is `4a0de91c9a716a8fbb27c0698cf9794deed32545`.
There was no text conflict; the only changed-file overlap was the disabled
FullSetup checkpoint. The live-owner FullSetup template had a stale installer
code pin. The merged installer is byte-for-byte the accepted consumer installer,
SHA-256 `4313c1a5680fe6c28a736734321c0efab175f3bf92131cc9f1cbae54cdef8d6d`;
that template pin was reconciled without changing its false authority fields.

## Integration defect and narrow repair

The actual producer's pack readback has `fixture_files` for the original
application, without its generated ExecutionStub. The isolated consumer API
double had incorrectly included that stub in `fixture_files`; the first real
module combination therefore failed before outer handoff with a missing stub.
Completed mode now obtains the stub identity from the actual authenticated
package manifest entry `evidence/stub/signed/CostFlow_ExecutionStub.exe`, checks
the retained ordinary file's bytes/hash and its `generated_stub_sha256` cross-pin,
and rechecks that file before every completed-package manifest/native use.
It neither edits the producer graph nor repacks/patches package bytes. Existing
legacy-mode behavior remains unchanged. The disabled outer approval code pin
was refreshed for this exact consumer code.

## Portable verification and its limits

`tests/test_cloud_completed_package_integration.py` calls the actual producer
graph, `cloud_signed_package_intake.consume_signed_package`, independent QA
approval/trust envelope, original 13-receipt consumer, completed readback and
`cloud_windows_outer_acceptance.run_outer_functional`. The network transport,
compiler/signature/extractor and Windows process/store/UI boundaries are explicit
inert API/native doubles. No substitute intake module is installed by this test.
The old `test_cloud_windows_completed_package.py` remains labeled as an isolated
API-double test and is not presented as actual intake authentication evidence.

The combined cases cover absent/preexisting QA roots, zero QA pack/controller
calls, all 14 verifier process receipts, the original monotonic deadline with
a 30-second QA trust cleanup reserve, actual QA cleanup before outer baseline,
delete/close/process cleanup failure, work expiry with reserved cleanup, root
replay, trust/stub/package drift before outer baseline, both outer cleanup
failure paths and cancellation after successful intake. Actual Python approvals,
graph/inventory/cross-hash checks, trust cleanup logic and bounded durable
negative receipts run; only their external APIs are simulated.

The retained gate additionally exercises the existing native-flow simulations
and author/live-owner regressions. Linux PowerShell parser/parameter/checker
checks use an isolated portable tool, outside the pinned application/runtime;
they do not qualify Windows native calls. Evidence records both the initial
missing-PS7 failures and the resolved tool hash/version. No tests are skipped or
deleted to hide this prerequisite.

## Disabled operational boundary

This merge supplies reviewable source only. All committed activation, signing,
custody, temporary Root, installer/machine trust and qualification flags remain
false. Runtime image pins, implementation/source/tag/approval fields that are
pending remain pending. The derived workflow job retains its literal false
condition and no credential provisioning. No external approval/profile was
created or copied into operational runner paths.

`.github/workflows/ci.yml` is unchanged, SHA-256
`b1a8ce43ebf6f1b482089e58fa2fbf39aefea49a66b33b9092a4af217e38bbf0`.
Other jobs and the existing 270-test/55 MiB/one-day bounds are unchanged.
Publication uses only a new non-force preparation ref; accepted historical
preparation refs, main, PR4 and tags are preserved. There is no Actions dispatch,
Signing installation, credential/Secrets read, production access or Windows
acceptance claim.

Real Windows verification remains required for native signing/tool qualification,
physical process/key/root cleanup and cancellation, original completed package
authentication on fixed operational inputs, CurrentUser/LocalMachine trust
restoration, installation/UI/shipping/recovery/UAC behavior and the jointly
approved chain. The accepted installer's synchronous WMI query still lacks an
intrinsic timeout and its by-name taskkill remains machine-wide and racy. This
source integration does not resolve or qualify those product boundaries.
