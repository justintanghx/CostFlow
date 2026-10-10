# Disabled Windows chain prerequisite preparation

This preparation closes the existing QA-to-packer checkpoint wiring gap. It
does not run Actions, install a producer or Signing revision, change an authority
variable, create a tag, sign bytes, import a certificate, or qualify installation.
The producer workflow remains byte-identical. The disabled wrapper/FullSetup
plans now bind the final control and tool-lock hashes; their source, input,
result and authority placeholders remain empty or false.

The accepted unsigned build is [run 38016567437](https://github.com/justintanghx/CostFlow/actions/runs/38016567437),
source `e1753a97b95ced195fe2ccb958d3cdc44ae0fe9d` / tree
`8ecb5d37db7643e8ae795536a4a84cde1944d805`. Its build, frozen self-test, package
readback and cleanup passed. The full original artifact was retained by the
coordinating task in Library `libfile_959982384bf88191809dd98d3c4071c3`.
[The immutable integration record](https://github.com/justintanghx/CostFlow/blob/166f2f0f805f845ede4499058e49d4c356053b1a/docs/unsigned-product-approval/retained-run-38016567437/README.md)
records the authenticated metadata and parent task's actual byte verification.
This task independently read the run, jobs, artifact and Library metadata; its
one supported small-receipt download failed. It does not claim a local reread of
the original 209,733,641-byte artifact.

## Concrete code changes

- `prepare_retained_payload` can inspect a retained outer archive with an
  independently supplied source/run/SHA, copy the original EXE and `_internal`
  bytes, and emit the existing inventory data format. It excludes generated
  wrappers and leaves all intake, execution and qualification flags false.
  This is a data preview, not an accepted producer, upload or Signing adapter.
- `run_payload_functional` now forwards wrapper and FullSetup checkpoints to
  `pack_verified_payload`. Current-source execution requires both checkpoints,
  their exact hashes and a post-pack completion selector or an independently
  hash-bound completion file. Source substitutions, historical-mode checkpoint
  inputs and incomplete current-source execution block before packing.
- The live Python selector is the existing packer interface: it receives a
  detached seal after the one pack finishes. It must return the actual owner's
  completion descriptor. The existing FullSetup controller independently checks
  the invocation, native result, nested payload, signatures and cleanup. This
  preparation never creates an accepted completion or signs a target. A static
  CLI file cannot predeclare a future invocation; an old receipt still fails.
- The packer's protected wrapper invocation uses the caller's original work
  deadline. FullSetup inherits that invocation; the 20-minute QA budget remains
  1,170 seconds of work plus the existing 30-second cleanup/report reserve.
- Independently reviewed tool-lock preparation `126f515be15961131b1a76b154ef927291012eba`
  was selectively integrated: 93 compiler members (15,548,807 bytes) and 11
  extractor members (2,420,918 bytes), plus explicit enabled-gate refusal checks.
  The inventories preserve the prior native diagnostic's scoped byte evidence.
  Both operational locks still have `ready=false`, `enabled=false`, signing and
  installer execution false; extractor `windows_qualified=false`. This was no
  new tool download, native rerun or FullSetup qualification. The old blank-lock
  diagnostic's source hashes cannot qualify this changed consumer.
- Current-source QA refuses absent, stale or failed wrapper/FullSetup readback
  before installation. Candidate Setup and execution stub use the owner signer
  and public-certificate checks. The locked vendor `Squirrel.exe` retains its
  existing unsigned vendor-byte rule. No signature or native-trust gate is
  relaxed. Small metadata records the separate signature imports.

FullSetup contains a LocalMachine certificate installation step. The existing
functional QA flow executes the inner Velopack Setup and prohibits trust-store
changes. It therefore still reports `full_setup_installer_executed=false` and
`complete_installer_chain_qualified=false`, including when inner functional
checks pass. Wiring and FullSetup signature/readback do not qualify the outer
installer, UAC, trust import/removal or recovery.

## Finite dependency order before another Windows batch

| Gate | Cloud evidence | Remaining boundary |
| --- | --- | --- |
| Retained archive/data preparation | Inert full-coverage, hash, alias, version, bounds and drift tests | Actual retained bytes locally unavailable; existing Signing intake remains ineligible |
| Eligible producer and product source | Existing producer/CI refusal contracts and fixed V7 text reference inspected | Install an owner-reviewed immutable generic producer revision and corresponding Signing revision; current installed producer pin remains blank in the disabled V8 proposal |
| Exact same-source CI | CI bytes stay `b1a8ce43ebf6f1b482089e58fa2fbf39aefea49a66b33b9092a4af217e38bbf0` | Latest authenticated same-source/attempt-one success of windows-a/b/c and postgres-server/publication/coverage, through the existing main/owner-product-PR route |
| Sole application signing | Existing input, receipt, byte-drift and cleanup contracts pass portable fixtures | Current owner custody/authorization, fixed Signing directory, immutable tag/batch and actual EXE signing/timestamp/native cleanup |
| Current-source QA input | Exact source/version and all 13 authenticated receipt schemas remain required | Fresh Signing QA job, independently authenticated artifact transport and unexpired original artifact |
| Signed wrappers and FullSetup | Actual QA forwarding, one-pack controller, stale result, cleanup and shared-budget regressions | Live owner wrapper/full target signing results; current control hashes and public-tool pins; actual native signature/compiler/extractor qualification |
| Inner installation and shipping upgrade | Inert process/GUI/ownership/timeout/cleanup fixtures | Native desktop, ordinary cold install, original 2.4.6 upgrade, shipping action, automatic restart, profile preservation and teardown |
| Outer installer and recovery | Current flow explicitly refuses a completion claim | Separately bounded owner-approved certificate lifecycle/UAC/outer installation and recovery path; no existing inner-Setup test can substitute |

The original unsigned diagnostic artifact is **not eligible** under the existing
fixed Signing producer contract: path, ref, code/workflow identity, artifact
identity and transport differ. Adding CI afterwards cannot legalize it. The
disabled V8 proposal only rebinds producer/CI pins; it does not admit retained
diagnostic transport. Reusing these frozen bytes for Signing would require a
separately reviewed producer/handoff contract. This task does not broaden the
producer or CI source route. Without that change, use the existing legitimate
generic producer path after installation and source admission; do not treat the
preview as a Signing request.

The actual current Signing repository read returned 404 (access scope unknown).
Only the already retained fixed V7 text reference was available: Library
`libfile_7bf9c8a9be4c8191981833c45e44cd25`, 710,990 bytes, SHA-256
`68b42a2c7aaf5257b0b830bce76b01fc1381a59c19f72d698ef607ddcfe9c780`.
Its 39 text bodies were checked against byte count, SHA-256 and Git blob identity.
This historical snapshot is not proof of current installation or authority.
No alternative credentials, Secrets, certificate bytes or access workaround was
used. The former 39-test V8 result remains historical, not a fresh rerun here.

The only current upgrade baseline is the original v2.4.6 pair:

| Asset | Bytes | SHA-256 |
| --- | ---: | --- |
| `598034903`, `CostFlow-win-Setup-2.4.6.exe` | 184105920 | `dce2316f36870ea002a5e7bd7c7b375ca763c6c2d08f88c91df766a58f58a001` |
| `598034912`, `CostFlow-2.4.6-1666f93cd34c-full.nupkg` | 179636019 | `1666f93cd34c6aa7de09b2015dfc7625070e8f20791faa0d96bbfe4c65f9b814` |

These published metadata identities were read without downloading baseline
binaries. `setup-245` and `staged-244-245` remain historical diagnostics and
cannot stand in for current 2.4.7 installation/upgrade acceptance.

The cloud startup was `verified_existing`, strict preflight exit 0, helper
`status: passed`, doctor passed. This proves task-local verification only.
Portable tests use inert native boundaries and controlled Linux subprocesses;
they do not establish Windows, PostgreSQL, product, release or production
acceptance. [readiness.json](readiness.json) records unchanged gates and exact
code hashes. The combined final portable regression passed **1,648 tests, no
skips**, with JUnit and exit 0. Focused Ruff and generated documentation checks
passed. Changed Python and the 13 Python bodies in the historical Signing text
snapshot compiled without execution. All workflow bytes, the parallel task's
native-prerequisite files and the frozen transformer remained unchanged.
The final external evidence archive carries JUnit, exit codes,
incremental Ruff and source readback. No extra Actions batch was requested.
