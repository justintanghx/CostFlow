# QA Windows file identity correction — closed review only

Only three docs candidate files change: scripts/stage_derived_owner_inputs.py,
.github/workflows/cloud-signing-prepared.yml and scripts/qa/exact-run/input_delivery.py.
The four reader sites are Git ZIP readback, both workflow reconstruction functions,
and load_bridge. They reuse the frozen owner-v2 common cross-interface fields and
same-interface ctime snapshots. Strict links, IDs, close checks, length/hash bounds,
original clocks, approval-byte handling and compile-without-reopen remain.

Nine workflow run scalars change: two public supplier chunks, two input supplier
chunks, the two reconstruction functions, and three existing public helper
length/hash checks. Every other workflow byte, input/env/ID/shell/permission/false
job gate and unchanged bridge payload remains. No actual workflow was installed.

The18 directed inert cases pair old failures with new successes for all four
readers, reject handle and closed-path drift, execute actual emitted chunks and
check immutable bodies/owner files/unrelated functions. The first fixture run
failed14 cases because of three test-harness mistakes; it is retained separately.
The fixed run passes18 with no failures/errors/skips. Ruff F passes. No socket,
subprocess, native/Actions execution or real Git download occurs in these tests.

Original JSON bodies are copied exactly under context/protected-json for review;
none were rewritten. Issuer-pin and owner grant still bind old QA workflow hash
88efb47a. Their existing checks therefore do not authorize the new workflow hash.
The parent must match this revision against real scoped approval before any run;
this correction does not construct new authorization or change runtime identity.

Owner Library version2 and all25 owner review files are frozen byte-for-byte.
A separate parent-reported local task passed the five owner-v2 Windows offline
staging/reconstruction steps with Python3.14 and paths containing spaces. Its
source task/turn and actual timestamp samples are in source-binding.json. The
helper/download was not executed and target3.13.7 was not qualified. That report
is not a QA execution result or a complete-chain acceptance.

qa-windows-identity.logic.diff is the small decoded logic diff;
qa-windows-identity.closed.patch contains the complete three-file candidate diff.
original/ and candidate/ retain exact before/after sources. Parent manifest/source
binding updates are included separately and modify derived hashes only. The new
QA packet is independent of the frozen owner Library file.

The test companion uses COSTFLOW_TEST_PUBLIC_BUNDLE for the preexisting fixed
BBC ZIP and the original preparation workspace/owner-v2 context for its final
immutability check. These are context dependencies, not new network calls.
Independent closed-source review is accepted by parent report. The reported local
Windows/Python3.14 check covers the exact subset stated in source-binding.json;
pin binding, materialize --apply, module loading, network and target3.13.7 remain
unqualified.
