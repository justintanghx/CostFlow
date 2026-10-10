# Disabled FullSetup installation and recovery preparation

The accepted `4a0de91c9a716a8fbb27c0698cf9794deed32545` preparation stays frozen.
The accepted review repairs at `b62941193fcacb1e372a141c0b68a3c4390ab829`
also stay frozen; the source termination correction is a successor diff.
Its independent branch is `prep/windows-taskkill-presence-20261010`; the prior
outer preparation branch remains at b629411.
The accepted taskkill preparation `da9ec78c79bb01488dd89ef9039ad726191de13f`
and its branch also remain frozen. The install-failure lifecycle successor is
on `prep/windows-install-failure-20261010`; no native result or authority is added.
This independent preparation implements the missing outer installation path;
it performs no installation, certificate operation, merge, tag, authority update
or GitHub Actions run. The live-owner post-pack selector belongs to a separate
task and is not fabricated here. Every actual execution/authority switch in
`scripts/cloud_windows_outer_approval.disabled.json` remains false.

The separate live-owner preparation is now delivered as
`5704a60cfd72b464b52ce6638eb4e640a6208bc7`, tree
`1cc84ff0d79021ff67efeceaafe717c30dab02aa`, branch
`prep/wrapper-live-owner-20261010`, also based on the accepted 4a0de91c source.
It has not been merged here. Subsequent architecture review found that pausing
QA inside packing cannot satisfy the completed-producer V7 contract. The signing
author is preparing a separate disabled packaging-and-wrapper-owner stage;
secret-free QA will consume its completed authenticated signed package without
repacking. That stage interface is still under review. This branch's installer
validation changes are confined to the native flow and its helper, and do not
change vpk, `run_payload_functional` or signer wiring. The callable continuation
and disabled lifecycle are implemented; entry integration awaits that reviewed
interface. None of these code-preparation statements is Windows qualification.

## Implemented path

`cloud_windows_outer_acceptance.run_outer_functional` is an in-process
continuation for the existing authenticated current-source input and live pack.
It requires the 13-receipt current-source binding, exact controller and product
source, owner approval, public CA, code and runtime-image pins, fresh output,
original job clock and the existing Signing-hosted one-attempt QA boundary.
There is no receipt restoration CLI or additional workflow/job.

The existing `functional_native_flow` keeps its default inner-Setup path. An
explicit outer continuation chooses the exact signed
`pack/full-setup/signed/CostFlow-Full-Setup-<version>.exe`. It reuses that flow's
held process objects, exact byte/signature checks, parent lifetimes, GUI target
guards, local shipping feed, synthetic profile, restart checks and cleanup gate.
Candidate cold installation and ordinary upgrade run the outer installer with
`/VERYSILENT /NORESTART /DIR=<owned-root> /LOG=<owned-log>`. The baseline remains the
original 2.4.6 Setup/full pair (asset IDs 598034903/598034912). A fourth owned
root verifies original-2.4.6 reinstall, GUI and preserved synthetic profile after
the candidate; this is fresh-root recovery, not in-place downgrade.

Normal Windows elevation remains in force. There is no runas retry, consent
input, message-box suppression, trust/revocation bypass or machine protection
change. An owner-elevated disposable controller is required; missing elevation
or ERROR_ELEVATION_REQUIRED becomes an explicit owner handoff/failure. Hosted
administrator execution does not qualify consumer UAC. A future owner-controlled
interactive desktop must separately observe normal UAC and relevant warnings;
cloud fixtures and a successful hosted flow cannot supply that evidence.

The signed ISS's postinstall `[Run]` launches `<owned-install>/CostFlow.exe`.
Only that root stub in the `first` or `ordinary` root, with no extra arguments,
is admitted. Its bytes must match both the signed full-package
`CostFlow_ExecutionStub.exe` template (already checked against the public owner
certificate) and the authenticated pack inventory. Its parent must be the held
signed outer installer or the exact approved Inno runtime in this run's new temp
directory. The existing held parent lifetime, process identity and cleanup gate
apply to runtime → root stub → current GUI. Discovery is independent of snapshot
order, with an eight-generation bound; unrelated root EXEs remain rejected.

The prior `/SILENT` mode displays an Inno progress window and was incompatible
with the unchanged strict window guard. The compatible `/VERYSILENT` mode hides
that progress page. No `/SUPPRESSMSGBOXES`, `/SP-` or automatic consent is added.
Unexpected installer windows, prompts, UAC and security warnings still block.
This limited mode distinction follows the [official Inno command-line semantics](https://jrsoftware.org/ishelp/topic_setupcmdline.htm).

The public trust controller opens only LocalMachine Root and TrustedPublisher.
An already-present exact CA blocks installation before mutation, so the signed
installer cannot overwrite that preexisting context. After each owned install,
it holds only the newly introduced exact public contexts. Teardown waits for
positive owned-process cleanup, deletes those held native context objects,
checks the original non-target store inventory and introduced-root absence,
and closes all handles. Partial import is handled; duplicate/replaced contexts,
delete failure, unknown drift, timeout or failed process cleanup prevent success.
Repeated teardown retains its first in-memory result without another deletion.
No add/store enumeration by thumbprint-based deletion, private key access or
generic store permission is introduced.
An existing positive held-process terminal receipt allows public-context cleanup
after a forced owned stop, while that forced stop still fails acceptance. A
cleanup error, live/unbound descendant or missing terminal proof blocks deletion.

The preexisting store handle cache is never treated as persisted absence.
Each scan explicitly enables `CERT_STORE_CTRL_AUTO_RESYNC`; enumeration starts
with NULL, so persisted external certutil changes are checked before capture and
before the unique-held-context deletion guard. Unchanged caches retain their
contexts. The final baseline/absence check opens new readonly, existing-only
LocalMachine views, explicitly RESYNCs them to persisted storage and closes them
independently; these views never provide
deletion targets. Unsupported synchronization, fresh-view open/read/close error
or persisted mismatch prevents success. No COMMIT or forced stale-cache write
is used. [Documented synchronization behavior](https://learn.microsoft.com/en-us/windows/win32/api/wincrypt/nf-wincrypt-certcontrolstore).

The finite descendant adapter binds the exact Inno runtime, Windows PowerShell,
certutil, fixed cmd/taskkill/icacls and signed nested Setup images. It checks held parents, new literal
installer temp directories, public script/CA hashes and specific import/install
arguments; unknown images or arguments fail the existing cleanup gate. Runtime
image hashes are intentionally empty in the disabled approval. Their actual
derivation and byte qualification against the final signed installer, Windows
architecture and system binaries remain native prerequisites, not guessed
compiler-lock substitutes. The existing installer contains its own
ExecutionPolicy argument; this adapter only checks that fixed source-bound call
and introduces no additional bypass invocation.
Before each outer launch, a read-only bounded process check requires no running
CostFlow executable/stub; the exact historical uninstall key must be absent in
both registry hives and views. The adapter admits only the existing by-name
taskkill and owned-directory ACL argument forms, and never issues such commands
itself. Existing uninstallers, unknown subprocesses or foreign application
processes are outside this scope.

The ISS now queries only the local `root\CIMV2` provider for `ProcessId` of
`Win32_Process` instances named exactly `CostFlow.exe`, using synchronous WQL
and the completed collection's Count. A successful empty collection skips the
termination child and its sleep. COM/provider/access/query/count failure aborts;
it cannot establish absence. A present target retains exactly
`cmd /c taskkill /IM CostFlow.exe /F /T >nul 2>nul`, through the existing
`RunOrAbort`: launch failure and every nonzero exit abort. After the existing
one-second wait a fresh query must establish absence. A lost-target race that
returns nonzero still fails; there is no exit-128 or stderr exception.
This call follows the existing old-uninstaller handling in `ssInstall`, before
file extraction and CA/program installation. Inno documents that Abort exits
Setup from `ssInstall`, but not from `ssPostInstall`, where the old call lived.
The WMI query creates no new command child and requests no command line,
environment, process contents, private key, remote credential or privilege
change. Logs contain fixed branch labels and the existing numeric exit code.
All child nonzero exits, forced owned stops and unproven cleanup still fail QA.

These are source-defined semantics, not a native execution result. Microsoft
documents taskkill's flags but no exact exit-code map that proves an unambiguous
no-target result. The safe no-target path therefore avoids the command instead
of accepting an observed nonzero. WMI availability, query completion/visibility,
actual Inno compilation/Abort exit, system architecture and process races still
need the final owner-approved disposable Windows observation. In particular,
the synchronous native query has no per-call timeout; the existing bounded QA
controller remains its external deadline, and an unresponsive installer fails.
This deadline dependency is unresolved: WMI has no intrinsic query timeout here,
and the source installer used outside that QA controller has no such watchdog.
The existing `/IM CostFlow.exe /F /T` operation has machine-wide by-name scope,
including matching images outside the chosen installation directory and their
descendants, subject to the caller's existing rights. Neither the WMI precheck
nor the QA clean-host preflight makes it an owned-root/PID operation or removes
its process race. Those scope and timing limitations are documented, not solved.
[Inno Exec](https://jrsoftware.org/ishelp/topic_isxfunc_exec.htm),
[Inno Abort](https://jrsoftware.org/ishelp/topic_isxfunc_abort.htm),
[WMI query](https://learn.microsoft.com/en-us/windows/win32/wmisdk/swbemservices-execquery),
[completed Count](https://learn.microsoft.com/en-us/windows/win32/wmisdk/swbemobjectset-count),
[taskkill](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/taskkill).

The CA import and nested Velopack installation previously ran from
`ssPostInstall`, where a silent Abort interrupts the callback without itself
exiting Setup. Both actual operations now run after the termination check in
`ssInstall`. The three same embedded files are explicitly extracted in their
existing order to `{tmp}` with `ExtractTemporaryFile`; `dontcopy` prevents their
normal-stage duplicate extraction. Embedded bytes, checksum verification,
signature requirements, commands, public certificate stores and normal UAC are
unchanged. Extraction exceptions, Exec launch failure or any child nonzero exit
leave the supported `ssInstall` failure path and prevent later steps. A CA
failure cannot start the nested installer. Either install failure prevents the
later ACL/marker callback and normal postinstall `[Run]` root-stub launch.
There is no caught Abort, custom zero exit or retry that continues installation.
[Supported Abort lifecycle](https://jrsoftware.org/ishelp/topic_isxfunc_abort.htm),
[temporary extraction and cleanup](https://jrsoftware.org/ishelp/topic_isxfunc_extracttemporaryfile.htm),
[compiled-only dontcopy flag](https://jrsoftware.org/ishelp/topic_filessection.htm).

This establishes failure propagation at the source contract, not atomic rollback
of an external certificate tool or nested installer. Partial public imports or
program files may remain after an error. Inno documents removal of explicitly
extracted temporary files at exit; it does not establish external process/trust
cleanup. The existing independent QA receipt stays negative if natural child
failure, forced stop, live/unproven cleanup, store deletion or persisted readback
fails. All existing public-context ownership, signature, trust and UAC guards
remain; no broader trust removal, certificate reuse or installation success is
inferred from partial state. Actual compiler, `dontcopy` payload extraction,
native Abort exit, temporary-file removal and CA/nested failure behavior still
require the approved disposable Windows qualification.

The native-context lifecycle follows the documented ownership rules for
[enumeration](https://learn.microsoft.com/en-us/windows/win32/api/wincrypt/nf-wincrypt-certenumcertificatesinstore)
and [deletion](https://learn.microsoft.com/en-us/windows/win32/api/wincrypt/nf-wincrypt-certdeletecertificatefromstore),
with [duplicate context identity](https://learn.microsoft.com/en-us/windows/win32/api/wincrypt/nf-wincrypt-certduplicatecertificatecontext).
Cleanup never refreshes an already-held owned context to a later replacement.
The held pointer must still be the unique enumerated context before deletion.
The inert identical-replacement case remains present and fails before deletion;
actual store replacement/identity behavior still requires Windows qualification.

A bounded negative receipt is fsynced before machine-store access. The terminal
records actual launch/completion counts and separate process/trust cleanup.
Failure messages contain fixed codes, never native stderr, argv contents,
certificate inventory, credentials or environment values. The original
20-minute QA budget stays 1,170 seconds of work, cleanup before 1,195 seconds,
and final report reserve. The outer continuation limits process cleanup to
1,190 seconds, reserving the next five seconds for public-context teardown;
individual native crypt32 calls and actual timing remain Windows prerequisites.
Reports remain bounded to 64 KiB and one-day retention.
All product/release/complete-chain/consumer-UAC qualification stays false.

## Exact installation and activation handoff

[activation-checklist.json](activation-checklist.json) separates code work,
installation, read/write capabilities, native evidence and owner decisions.

1. **Producer, CostFlow repository:** prepared controls are
   `7e628f5a8d036beeee997f8f3596d487ddab11ec` / tree
   `fecfd6b37488d2ca11f9b782c9ab9e61fd7fb1d9`. Its actual workflow is still V6.
   The V7 template is `docs/generic-producer/registration-v7.prepared.yml`, SHA-256
   `54cacb7bffc81dfb701e05364e852614a0d3882e03283e194ff3b4e5f8d7b737`;
   installation targets `.github/workflows/cloud-unsigned-generic.yml`, the
   pinned `scripts/generic_producer/` controls and a new immutable
   `costflow-unsigned-generic-v7` tag. That tag was absent in the CostFlow
   read-only ref lookup. The installed producer commit is still blank. Final
   integrated control/policy hashes need review before installation, not merely
   copying the preparation branch's old registered workflow.
2. **Signer, CostFlow-Signing repository:** the disabled seven-file V8 patch is
   `docs/signing-owner-approval/fixed-producer-ci-rebind-20261009/disabled-v8-rebind.patch`.
   It targets `.github/workflows/cloud-signing-fixed.yml`,
   `scripts/cloud_fixed_signing.py`, its policy, fixed metadata reader and three
   fixed runtime contracts. Proposed tag is `costflow-signing-fixed-v8`;
   current installed identity/tag presence is unverified because the existing
   connected repository read returned 404. The V8 proposal's producer code
   commit remains blank. Bind the actual installed V7 producer identity and
   current exact CI hash; this patch does not admit retained diagnostic transport.
3. **Persistent authority:** producer variable
   `COSTFLOW_GENERIC_PRODUCER_AUTHORITY_JSON`; Signing variables
   `COSTFLOW_FIXED_WORKFLOW_SHA`, `COSTFLOW_FIXED_AUTHORIZATION_BATCH`,
   `COSTFLOW_FIXED_AUTHORITY_SHA256`, `COSTFLOW_FIXED_AUTHORITY_JSON`.
   Policy enablement, installed workflow/ref changes and these authority/batch
   values are owner decisions. Existing PFX/password and source-read secret
   custody stays in the owner-controlled Signing channel. This task neither
   reads secret values nor asks for new tokens or general repository access.
4. **Exact capabilities:** preflight needs CostFlow contents/actions/PR read,
   Signing contents/actions read through an existing authorized channel, and
   current owner billing evidence. Future approved installation needs exact
   repository content/workflow writes and new-tag creation; changing those
   variables needs Variables write. A separately approved single dispatch needs
   Actions write. Secret writes are unnecessary if the existing custody remains
   valid; cloud/Codex must not receive the PFX. Current Signing access is not
   established by CostFlow preparation-branch write access.
5. **Bundle owner decisions once:** final immutable producer/Signer/controller
   installation identities; exact owner-product source admission and CI;
   existing-key custody/signing and disposable public-trust cleanup scope;
   one explicitly bounded resource batch after fresh allowance/storage review;
   and the normal-UAC interactive outer-installer/recovery handoff. These are
   separate durable mutations/executions, all unperformed here. Main/PR4/tag
   changes require their own concrete approval; this checklist grants none.

## Observed CI budget dependency

The authenticated run 37775552862, attempt 1, source `ee3a0be...`, did not produce
a successful six-job baseline. It had three successful jobs, A cancelled,
server failed and coverage skipped. Its job metadata and current public rates
give a historical comparison, not a current runtime lower bound or account bill.

| Job | Observed elapsed | Rounded minutes | Result |
| --- | ---: | ---: | --- |
| windows-a | 30m01s | 31 | cancelled |
| windows-b | 28m30s | 29 | success |
| windows-c | 29m48s | 30 | success |
| postgres-server | 34m44s | 35 | failure |
| postgres-publication | 10m37s | 11 | success |
| postgres-coverage | not run | 0 | skipped |

GitHub's published standard rates are Windows $0.010/min and Linux $0.006/min,
with each job rounded up to a whole minute. This makes the three successful jobs
an illustrative **109.3333 Linux-price-equivalent units**, exceeding the old
98.3 snapshot by **11.0333**, even before A/server/coverage, build, signing or QA.
All five non-skipped observed jobs project to 196 units; this failed/cancelled
run is not a six-green cost estimate. [Official rate and rounding reference](https://docs.github.com/en/billing/reference/actions-runner-pricing).

B+C continuously elapsed times alone project to 97.1667 units. Their combined
non-test elapsed portion was 396 seconds; hypothetically removing all of it
would save only 11 continuous units. Setup optimization cannot justify a full
six-job chain in 98.3. The current fixed CI has no pip download cache and sets
PIP_NO_CACHE_DIR=1; cache changes would alter its fixed hash and require reviewed
rebinding, and were not implemented. Fresh account allowance and no-overage
authority are still required. Tests, the six-job/latest/same-source/attempt-one
contract and the fixed CI hash are not weakened. Linux fixtures are not CI.

The e175 retained unsigned diagnostic package remains ineligible under the
existing Signing producer/transport contract. Extra CI cannot legalize it.
Portable store/process/GUI fixtures qualify only this disabled code's refusal
and bookkeeping behavior; actual crypt32, Inno child derivation, native
signature/trust, installation, upgrade, UAC and cleanup remain unverified.

## Portable validation

The frozen b629411 repairs passed **1,738 tests, zero skipped, in 21.48s** across
18 related modules. This included 90 outer path/store/child/host/receipt cases using inert native
objects and the existing functional-flow simulation. The outer double creates
an independent installer/runtime/root-stub/current-GUI tree, including reversed
enumeration and incorrect source/parent/birth/argument cases; it no longer
translates the outer call into the inner-Setup double. Separate cached and
persisted store fixtures verify partial imports, same-DER replacements, failed
synchronization and cached-only deletion. The actual enumeration loop is also
checked against an inert API for its initial NULL context and AUTO_RESYNC call.
The source termination successor adds three ISS source-contract checks and six
inert termination-child cases to the existing QA flow: zero exit, access denied,
lost target/nonzero 128, still-running failure, forced stop and cleanup failure.
The no-child case and all prior store/receipt/qualification negatives remain.
These tests do not interpret Pascal or execute WMI, Inno or taskkill. Python
compilation is separate from still-pending native ISS compilation. The disabled
approval and FullSetup checkpoint refresh only their ISS code hash; all six
runtime pins remain empty and both checkpoints stay disabled.
The install-failure successor adds one ISS extraction/lifecycle source check
and four inert CA/nested failure cases using the actual QA controller's held
child tracking. Failed CA import skips the nested child and candidate GUI;
failed nested install retains a partial file fixture without starting the GUI.
Both include external-timeout/failed-process-cleanup cases. Partial public roots
remain unqualified and are not deleted without the existing positive process
cleanup gate. These are bookkeeping/source checks, not native execution.
The frozen preparation objects, certificate script, CI workflow, QA controller
and parallel native-prerequisite work are preserved. Prior evidence remains;
only the final hash-bound successor gate applies to the successor candidate.
