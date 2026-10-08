# Owned Qt UIA capability preparation

This branch implements only the credential-free capability prerequisite. It
does not consume a Signing campaign, old intent, expired signed asset or prior
background-observation run authorization. Preparation is not execution approval.

The reviewed upstream source is `6b04d69de340f57473b4175c8938b91d6d175ee5`,
tree `801e5566e7b74fd3468d4c733a7dae08c975c09d`, from
`cloud/windows-uia-capability-preparation-20261007`. This integration takes only
the capability source/tests/fixture and two necessary existing interface deltas,
retaining product `2.4.7-rc.1` and the full recovery contracts from `aea48842`.
The earlier standalone Qt entry was `.github/workflows/native-windows-capability.yml`
on `prep/windows-uia-integration-20261007`. That same preparation-only workflow
is now wired exclusively to the independent TaskDialog mode on
`cloud/windows-owned-product-acceptance-20261007`, as described below; it remains
unregistered on main. The legacy Qt mode retains its reviewed behavior and qualification meaning;
later narrow guards and the separate TaskDialog mode are preparation and do not
extend the frozen native result. This new filename is not registered on main.
The existing `.github/workflows/native-minimum-diagnostic.yml` remains the
original Windows PostgreSQL cleanup entry, byte-identical to `aea48842`.
Linux controls use `.github/workflows/native-linux-helper-controls.yml`; their
execution body and historical source/entry guards are unchanged. These entries
coexist rather than replacing each other. Existing fixed refs and receipts retain
their original filenames/source hashes in history.

The earlier Qt entry required the selected preparation's complete `source_commit`
and `source_tree`, with an empty default confirmation and separately approved
`RUN ONE OWNED QT UIA CAPABILITY CHECK`. The current TaskDialog entry uses its
different confirmation below and does not reuse that approval. Commit must equal the workflow
commit; tree and clean checkout are read back. Hosted Windows 2025 and attempt1
remain required. No run approval, registration, dispatch or token/Windows probe
is performed by this integration. Moving source requires new review. Sparse
checkout excludes old campaign data, fixture assets and product application files.

Python 3.13.7, PyQt6 6.11.0, Qt 6.11.2, sip 13.12.0 and psutil 7.2.2 reuse the
existing hash locks, extracting only those four runtime distributions. Winapp
v0.7.0 reuses setup action SHA `07e45eaf0aaadc0334d061257805477991612ce6`.
The executable's observed SHA-256 is bound before/after each UIA call; it is an
observed runtime hash, not a previously acquired release-binary hash assertion.
The captured `--version` output accepts the exact 0.7.0 version, optionally
following only the fixed official v0.7.0 redirected-console first-run banner
and privacy notice (source commit `2fdd020c5b7db093e8b3e317b22bdd8135a47e89`).
Unknown prefixes, extra output and conflicting versions fail; no arbitrary
version substring search or alternate tool-path fallback is used. This fixes
a source-proven first-run format incompatibility. It does not identify the
actual rejection in run 37613727989 without its existing log evidence.
The v2 safe report includes only four `tool_diagnostic` fields:
`resolved_expected_exe` and `version_matches` are exact booleans;
`stdout_shape` is `bare`, `fixed-welcome`, `other`, or null before output is obtained;
`returncode` is null unless available, otherwise an integer in [-2^31, 2^32).
Resolution records the existing PATH/.exe predicate, not official binary provenance.
`bare` means one line of the supported version syntax; `version_matches` records
whether the bounded final version line equals the allowed 0.7.0 contract, even if
the prefix or process exit rejects. Nonzero exit retains its original failure.
No raw stdout, path or exception is included. Before a Qt child is launched,
`cleanup_passed=false` means cleanup was not executed and does not replace the
tool failure. The older v1 reports remain bound to their original source.

The frozen script launches one direct base-Python child with the locked venv
site path, avoiding the Windows venv redirector. Retained process handle,
creation time, image hash, exact argv/script bytes, parent binding and HWND-PID
checks protect the target. Each UIA query uses `-w HWND` and actual runtime
selectors. One explicit `--action invoke` must return InvokePattern and the
same element/HWND. The readonly counter must expose Value/IsReadOnly and read
`0` then `1`; CLI exit zero alone is insufficient. There is no retry invoke,
focus, click, global input, title selection or fallback launch.

Action guards require the active Default input desktop/session. At each check
boundary visible security processes, extra owned roots, disabled/modal target
or foreign target-linked popup block. Target-local root UIA properties are read
in an existing timeout-bounded worker; no incomplete/unknown modal value passes.
That worker uses the independent `costflow.owned_qt_uia_root.v1` receipt and
`root` child role, with exact source and PID/HWND/native-creation request binding.
The worker verifies the retained native creation time before measuring facts;
all nine facts must be true. A valid all-false refusal envelope is not a pass.
The original `probe` role remains exclusively the historical DPAPI contract.
Private binding identifiers are excluded from the public safe summary/stdout.
These point-in-time checks do not prove absence of transient prompts between
observations. Other desktop windows receive no UIA-body scan or static equality
requirement. No publisher exemption is introduced. Normal success requires
natural exit 0 after exact owned WM_CLOSE; retained-handle failure termination
never converts an incomplete action into success. Secrets are excluded from
children and signing/download credential configuration is rejected.

One Windows job is capped at 10 minutes (20 weighted free units using the prior
Windows factor 2), with a three-minute probe step, 100-second internal action
budget, per-command <=12 seconds and <=5-second retained cleanup waits. The
source checks use a probe-local Git launcher with the same exact commit/tree/clean
predicates, no lazy fetch or credentials, and the remaining internal deadline.
Source-after and final cleanup cannot report passed after the 100-second budget.
Qt child has an independent 120-second exit timer. No workflow cache or binary
upload is configured. Exactly one strictly projected <=16 KiB JSON report is
uploaded for one day, leaving ample room within the <=1 MiB report-artifact cap.
The final transport byte count and real usage remain measured run facts.

`passed` proves this measured hosted session can discover the unique owned
Qt control, execute one native InvokePattern, read its effect and clean up.
It does not prove installation, upgrades, DPAPI, authentication, consumer UAC,
SmartScreen or public signature trust. Native trust, product acceptance and
public release qualification stay false. Linux QtTest and simulated refusal
tests are only offline evidence, never a native pass.

The later four product matrix paths may reuse the target/action/cleanup facts:
first installation adds Setup exit and candidate inventory; 2.4.6 setup upgrade
adds version replacement and synthetic configuration/DPAPI preservation; app
Update Now adds verified updater ancestry, exit/replacement and automatic
restart; cold startup adds a fresh owned process and preserved configuration.
Those paths require separate implementation and real acceptance authorization.

## Integration verification boundary

This preparation's three capability modules passed164 offline cases; the existing
Linux wrapper/path contracts passed54, and24 directed existing UIA/environment
regressions passed. Seven affected Python files compile and Ruff passes. These
are Linux QtTest, strict report projection and modeled/subprocess boundary tests,
not a hosted Windows InvokePattern receipt. One unchanged cleanup static contract
passed;19 additional old cleanup cases were blocked by this sandbox: five socket
cases raised `PermissionError: [Errno 1] Operation not permitted`, and14 required
PowerShell unavailable here. The original failed JUnit is retained; those cases
are not silently skipped or reclassified as passed.

No native Windows run, token probe, Actions dispatch, artifact upload, main
registration, permission change, full CI or Linux12 run occurred. Current product,
86 SQL files, eleven BUSINESS identities and complete recovery contracts remain
unchanged. The old61713a Linux qualification remains attached only to its original
source/package; the new recovery packet retains its known incompatible old
runtime reference and remains unqualified for actual recovery. shipping-observation
remains historical and cannot supply product or capability acceptance.

## Product matrix adapter preparation

The separately reported native capability run 37702304196 used frozen source
`6b04d69de340f57473b4175c8938b91d6d175ee5`: eleven checks and nine root facts
passed, one InvokePattern changed the owned Qt counter from 0 to 1, cleanup was
true and global input false. Its 158-second job proves the basic hosted UIA
capability. It supplies no product installation, upgrade or native trust result.
This preparation does not repeat that run.

The product candidate remains 2.4.7-rc.1, commit
`5f606e251ed632c461765f373eba3c4a9e6e751a`, tree
`d8c62fcf44705b3d30a96523cadcf9564bc87e96`. This source rebind is
offline preparation only. Relative to the earlier `90d14165` candidate, only
the manual `native-windows-capability.yml` differs; application version, seven
dependency inputs/locks and CI bytes are unchanged. Historical receipts retain
their original source, baseline and Signing run identities. No current artifact
binding or final controls/workflow S/W is frozen, and no native run is repeated.
The existing
`functional_native_flow` and the normal `cloud_windows_acceptance.py --profile
payload-247 --payload-scope owned-product` CLI route this explicit scope. The
historical `full` and `shipping-observation` entrypoints retain their contracts.
Preparation does not execute a product; `--apply` additionally requires the
original confirmation, one hosted Windows attempt and unchanged batch clock.

The small `cloud_windows_owned_product.py` adapter reuses the fixed winapp 0.7.0
CLI and held-process machinery. Every read/action identifies an already bound
PID/HWND and unique runtime control, with image/tool hashes and native creation
time reread. A separate `costflow.bound_product_target.v1` child receipt binds
the exact source, target and `login`, `splash` or read-only `updater-progress` role. A known login may be its
source-defined dialog; unknown root properties, extra owned roots and foreign
target-linked windows still refuse. Splash roots must satisfy the existing
shipping-splash class and nonmodal facts. There is no fixture-root or DPAPI
receipt substitution, background UIA-body scan, desktop geometry/count equality,
publisher exemption, global keyboard/mouse input or elevation.

At action boundaries scalar HWND ownership and root/owner/parent PID links,
held process identity, active Default desktop/session and security-process
checks remain mandatory. An unresolved relation, UAC/SmartScreen process,
unknown target popup, source/image/control drift, absent InvokePattern or
expired deadline refuses. Tool hashes are checked after CLI execution as well
as before it. Target observer children have integer timeouts of 1..15 seconds,
bounded by the caller and the existing product batch deadline; less than one
remaining second starts no child. The existing product batch budget is retained,
independently of the basic capability probe's 100-second budget.

| Matrix path | Required terminal facts |
| --- | --- |
| Candidate first install | Setup naturally exits 0, exact candidate inventory and owned remembered-login control, ordinary close 0. |
| 2.4.6 setup upgrade | Exact baseline then candidate inventory, ordinary Setup exit 0, unchanged synthetic profile and same-user DPAPI readback. |
| Application Update Now | Exactly one scoped InvokePattern, original GUI natural exit 0, verified updater ancestry/lifetime and exit 0, installed replacement, automatic restart descended from that updater. |
| Cold startup | A fresh owned process, exact installed image and login control, natural close 0, unchanged synthetic profile/DPAPI readback. |

A new v3 safe summary can assert `functional_passed=true` only after all fourteen
existing matrix stages pass and owned cleanup completes naturally with no
cleanup failure or forced stop. Formal trust and public release qualification
remain false. A CLI receipt without application effect, reused PID, ambiguous
control, missing restart or forced cleanup cannot satisfy that contract.
Owned execution now retains the first fixed refusal code and its actual stage
in both normal stdout and the strict safe-summary projection/validator. Only
the existing input, capability and packing code enums are admitted; unknown
exceptions become `operation-failed`, without exception text or private values.
Cleanup cannot overwrite the first refusal. Historical v1/v2 summaries and the
historical scopes retain their original meanings.

The minimal compatible intake reuses the reviewed immutable binding metadata,
existing thirteen Signing receipt schemas and existing PE signature verifier.
It adds no detached JSON CMS, signing service or certificate purpose. The old
binding remains unchanged and unusable: it identifies a different product source
and assets expired at 2026-10-07 10:28:57 UTC.

The required trusted input is the fixed job configuration in the registered
`.github/workflows/native-windows-capability.yml`, read as raw local Git bytes at
`GITHUB_WORKFLOW_SHA`. The hosted repository, exact preparation branch, manual
owner/triggering actor, first attempt, workflow ref and SHA relationship must
match. The job must contain literal `FROZEN_SOURCE_SHA`, `FROZEN_SOURCE_TREE`,
`FROZEN_OWNED_BINDING_BYTES`, `FROZEN_OWNED_BINDING_SHA256` and
`FROZEN_OWNED_UPDATER_PROOF_SHA256`. These must be independently reviewed and
frozen configuration, never dispatch inputs or CLI claims. The current workflow
has no such configuration and still runs only the independent capability entry;
it is not a configured product execution workflow. The product interpreter must
be prepared with the existing `cloud_dev.py setup`
application lock from clean controls S, including original hashes for
`pyyaml==6.0.3`; Linux service locks are not substitutes. The normal owned CLI
now performs read-only module/distribution version checks and isolated `pip check`
with a shared <=12-second deadline before input-binding intake. Missing PyYAML
refuses `runtime-required`; version or dependency inconsistency refuses
`runtime-rejected`; timeout refuses `timed-out`. It never installs automatically.
The capability prepare-lock still does not supply PyYAML; the current TaskDialog
workflow is not a product-intake entry. No lock or service dependency changes.
Workflow W must freeze earlier clean controls S; `GITHUB_SHA` and
`GITHUB_WORKFLOW_SHA` equal W, local HEAD/tree equal S, and W's immutable Git object
must be made available by a separately reviewed checkout, without lazy fetch.

The only manifest path is `scripts/cloud_windows_owned_product_input.json`;
its raw byte length/hash and Git blob must equal those controls. The strict
reviewed projection uses `costflow.immutable_signed_directory_payload_qa_binding.v1`
with exact source/artifact/transport/request, thirteen indexed raw receipt hashes,
full payload inventory, sole CostFlow.exe signing target and false qualification
flags. The artifact identifies repository/run/attempt/Signing source/controller/
workflow and unexpired retention. The controls reviewer must independently verify
these factual metadata and original hashes through the authorized read route.
This projection is not a new Signing producer output or a digitally signed JSON.
Normalized input alone uses the producer's exact commit/tree source projection;
readback, unsigned manifest, request policy and result retain the full source.
Both ZIP identities, exact safe membership, all receipt/cross hashes and every
extracted byte are checked before code execution. Intake derives product source,
binding SHA and expiry; the caller cannot self-assert a context or choose an
arbitrary clean controls commit/hash.

A separate required source-proof blob is fixed at
`scripts/cloud_windows_owned_updater_source.json`, with its original hash frozen
in the same controls. Its exact fields are `image`, `build`, `package_title` and
`provenance_evidence_sha256`. It must independently establish that the pinned
baseline Update.exe corresponds to the reviewed Velopack/xdialog contract; a
new vpk version or signature alone does not establish that mapping. The prepared
proof now references the independently supplied 4014-byte
[static source receipt](qualification/baseline-updater-static-source-binding-20261008.json),
SHA-256 `2455bdec572462b039c4d8daeb8566d0329c05dca277be3ad041a742a8018cb4`.
Its actual official package member hash matches the fixed lock; the static PE
Authenticode content hash matches the historical signed-image evidence. It
preserves the original baseline raw hash. Official package-declared source
metadata is not a reproducible source build, native trust or product result;
the historical release binary/full certificate layout was not reacquired.
The xdialog crate-to-commit mapping was not remeasured in that receipt and uses
the previously reviewed fixed mapping above. Future W must still explicitly
freeze and independently approve this proof's raw Git bytes/hash with S.
Both input paths enforce LF checkout and are reread against
raw Git blobs; downloaded receipts are never normalized. Missing controls,
invalid controls/input, missing/rejected updater source and timeout have fixed
public refusal codes; unclassified exceptions become `operation-failed`.

The isolated `cloud_release_assets.py --owned-product` preparation entry reads
that same 128KiB controls-authenticated manifest. Apply mode derives Signing
run/artifact URLs only from the verified binding, reauthenticates before binary
transfer and after acquisition, and retains exact hashes, metadata, safe staging
and owned cleanup. Source/child checks and every transfer share the original
batch deadline; each source command is capped at twelve seconds. Signing API
requests use JSON Accept; its allowed Azure redirect receives only octet Accept,
and baseline release binary requests use octet Accept. The legacy payload-qa
entry and its frozen assets/contract are unchanged. New acquisition requires a
separately authorized existing `COSTFLOW_SIGNING_READ_TOKEN` plus the CostFlow
`GITHUB_TOKEN`; this preparation provides neither credential nor permission.
Both are cleared before product children. No new assets or production controls
are present, and no workflow/product execution is activated by this source.

Future producer compatibility must be reviewed before spending CI/build/signing
resources. The fixed producer requires CI `run.head_sha` to equal product source;
historical successful run 37327558356 uses be96ac2128ad6cb3553d969e201a1de88d501ae5,
not the current `5f606e251ed632c461765f373eba3c4a9e6e751a` candidate.
Its ci.yml SHA-256 remains the same as the earlier `90d14165` preparation:
`9e9f0fd4775fcb516d3559c6f0b18255aba0672974de49a720c4255bcd85ceac`,
which differs from the old producer's CI workflow pin. An ancestor qualification,
different workflow checkout or new CI run alone cannot resolve that mismatch.
The current fixed producer policy and matching source/CI/authority contract
require independent review and exact-source evidence before execution. This
controller rebind supplies no CI result, Signing receipt or artifact identity.

The read-only progress classifier follows Velopack 1.2.0 commit
`f2edcbcafb81da5b3c884aaea330e225ad91d8b6` and xdialog 2.1.1 commit
`06a82f95bfdbee7aa9dfc05c0afbd8aa75d86539` (crate checksum
`2941029663fdd04046475aa22e0ab611c58453429e12927a8432f2a87b303b3b`).
[`apply.rs`](https://github.com/velopack/velopack/blob/f2edcbcafb81da5b3c884aaea330e225ad91d8b6/src/bins/src/commands/apply.rs)
waits for the old GUI before
[`apply_windows_impl.rs`](https://github.com/velopack/velopack/blob/f2edcbcafb81da5b3c884aaea330e225ad91d8b6/src/bins/src/commands/apply_windows_impl.rs)
shows progress, changes percentage to indeterminate, runs the obsolete/updated
hooks, requests progress close and then restarts. The close request is queued:
xdialog consumes it later on TDN_TIMER, so HWND disappearance is not synchronous.
[`xdialog taskdialog.rs`](https://github.com/velopack/xdialog/blob/06a82f95bfdbee7aa9dfc05c0afbd8aa75d86539/src/backends/win32/taskdialog.rs)
uses a separate TaskDialog thread, null parent and no custom buttons.
[Microsoft TASKDIALOGCONFIG](https://learn.microsoft.com/en-us/windows/win32/api/commctrl/ns-commctrl-taskdialogconfig)
defines the default OK button when both button sets are empty.

A visible progress root must belong to the exact held, hash-bound Update.exe,
with matching creation/ancestry/HWND and one target root, complete bounded UIA
body, one progress control and only the native default IDOK button. That button
is never invoked, clicked or closed. Text is checked only after measuring OS
locale en-US and binding packageTitle CostFlow and candidate version; CostFlow's
ui.language is not OS locale. No Windows UIA class/name is asserted from source.
Other visible locales or unknown dialogs/controls still refuse. Descendants use
the existing `read-only` operation scope, allowing a focused default IDOK without
global input. Only non-Window descendants receive the existing canonical
unsupported-property handling: None, exact unsupported predicate, zero HRESULT
and no cleanup failure. Real property failures, modal/dialog true or a Window
pattern are refused; the root Window retains strict measured facts. A measured
bound-PID depth-one TitleBar is allowed only with empty name and focus false,
without children and at most one TitleBar; this matches [Microsoft's noncontent TitleBar
contract](https://learn.microsoft.com/en-us/dotnet/framework/ui-automation/ui-automation-support-for-the-titlebar-control-type). Unknown
caption buttons are not guessed or exempted. All content and the one native IDOK
remain subject to the source text/control contract.
Percentage, marquee and geometry have no fixed-equality predicates. The old GUI
must naturally exit 0 before any observed updater child role/progress. The fixed
[`update.rs`](https://github.com/velopack/velopack/blob/f2edcbcafb81da5b3c884aaea330e225ad91d8b6/src/bins/src/update.rs)
selects HookRunMode::All;
[`windows/util.rs`](https://github.com/velopack/velopack/blob/f2edcbcafb81da5b3c884aaea330e225ad91d8b6/src/bins/src/windows/util.rs)
runs exactly
`--veloapp-obsolete 2.4.6` on the baseline image and
`--veloapp-updated 2.4.7-rc.1` on the candidate image, with a 15-second hook wait.
Observed hooks are separately held and source/hash/argv/parent/lifetime bound;
they receive a <=15-second observation budget and must naturally exit 0. They
never count as a GUI restart. The existing strict read-only `shipping-splash`
contract may observe one exact held hook root with measured TkTopLevel/nonmodal
facts and the remaining hook deadline; it is kept outside login/restart and GUI
generation accounting. A login-like, unknown, repeated or extra hook root
refuses. Candidate `.spec` enables native Splash before the Python hook fast
return, so preparation covers this possible boundary without claiming that the
actual baseline/candidate PE splash tree has been measured. That fixed-version
hook process/splash observation is also a named native gate. Missing observation
of a short-lived hook does not assert its individual success. Restart must have
the exact candidate inventory and no extra argv, descended from the held updater.
Each role must be a direct child of the held updater. No recursive hook/restart
exemption is inferred from identical image/argv; an unproved additional process
continues to refuse. Repeated roles, wrong parent/version/image,
extra owned roots and premature restart remain rejected.

For source-proven restart, exact read-only progress may remain visible while
the queued Close drains. The acceptance controller applies a <=5-second shared
drain deadline, bounded further by the updater/batch deadline; this is a stricter
acceptance cap, not a claim about Windows timer scheduling. It never clicks,
invokes or closes progress. Completion still requires that root to disappear,
updater natural exit 0, exact replacement and correct automatic restart.

The exact fixed-version native TaskDialog UIA tree remains a named observation
gate before product execution: measured root, source-defined text/progress/IDOK,
canonical unsupported fields and any OS nonclient subtree must be reviewed in
that target environment. Synthetic four-row/COM trees prove validator paths,
not that every actual TaskDialog surface detail has been measured. Unknown
nonclient descendants still refuse rather than receiving an unmeasured exception.

The locked locale reporter may use NoopProgressReporter if UI creation fails.
A transient or absent progress UI can satisfy the updater lifecycle stage only
with exact replacement inventory, updater natural exit 0 and correct automatic
restart proved. `updater_progress_ui_observed=false` and `not-observed` then
remain explicit; this does not claim progress UI was tested. An observed unknown
dialog never receives that exception. v2 summary/checker uses the exact owned
producer projection, including all fourteen stages and natural cleanup.

Offline composition retains the actual CLI, intake, packing/readback validators,
OwnedProductUIA, Python observer/CLI subprocesses, JSON consumers, InvokePattern
contract, native close logic and v2 total result. Only lower Windows/COM/PE facts,
process lifetimes and tiny synthetic transport/tool bytes stand in on Linux.
They prove code contract reachability and refusals, not official tool execution,
Windows product installation/upgrade, DPAPI, public/native trust or business
acceptance. The separate capability success retains its original scope. Real
execution still needs reviewed fresh product Signing assets, trusted controls,
actual updater source provenance, an approved product workflow setup and separate
run approval. This preparation changes no workflow and performs no asset
acquisition, Signing, Actions or product execution.

## Self-owned TaskDialog compatibility preparation

The same capability module now has a separate `run-taskdialog` entry. Its existing
manual capability workflow is connected on the preparation branch only; no main
registration or native invocation is performed, and the consumed Qt run permission
is not reused. The fixture implementation base is the
reviewed combination `835dd444cbc44d296d35b91ac57436b156449dfa`, tree
`a8eff824c3d08969f2625f9f0f6b5cf03e1b20ee`; `39e4588989dd87b1b37721148f6dd58492d380eb`
is its ancestor. Product `2.4.7-rc.1`, the service locks and historical input
bindings remain separate and unchanged by this fixture work.

`progress_root_facts()` retains the exact Update.exe source/hash, locale,
held-generation, HWND/PID and trust checks. Only its pure UIA metadata predicates
are shared as `taskdialog_metadata_contract()`. Calling that pure function grants
no process authority, trust, product input binding or product success.

The fixture uses a private, temporary activation manifest for Common Controls v6
and verifies `DllGetVersion.major == 6`. Its SDK-packed `TASKDIALOGCONFIG` has
parent NULL, SIZE_TO_CONTENT/CALLBACK_TIMER/SHOW_PROGRESS_BAR, the information
icon and zero custom/common buttons. Microsoft defines the resulting default
IDOK. Sources:
[TASKDIALOGCONFIG](https://learn.microsoft.com/en-us/windows/win32/api/commctrl/ns-commctrl-taskdialogconfig),
[TaskDialogIndirect](https://learn.microsoft.com/en-us/windows/win32/api/commctrl/nf-commctrl-taskdialogindirect),
[TDN_TIMER](https://learn.microsoft.com/en-us/windows/win32/controls/tdn-timer), and
[SDK declarations](https://github.com/microsoft/win32metadata/blob/main/generation/WinSDK/RecompiledIdlHeaders/um/CommCtrl.h).
These system API declarations do not define or prove a particular live UIA tree.

Only the fixture's UI thread sends determinate/marquee messages and consumes its
own queued close. After marquee, it creates one NOACTIVATE STATIC sentinel and
queues close behind an explicit observation barrier. The observer reads the
TaskDialog and sentinel together, then acknowledges the barrier; a later timer
consumes close. Actual HWND disappearance is independently checked, followed by
fixture-owned sentinel destruction and natural process exit zero. This deliberate
barrier proves an observable fixture overlap, not xdialog's actual timer latency.
The stdin receiver returns immediately after enqueueing `finish`; its retained
thread is joined within the same remaining fixture deadline before completed.
The observer never invokes/clicks OK, closes a window, sends input, sets focus or
forces foreground. `progress_mode_evidence=fixture-state-ack` describes the fixed
fixture's message lifecycle; it is not a UIA range-value or visual-animation test.

Private children have exact controller/fixture argv, source and image/script
hash checks. Held handles, creation times, HWND/PID, parent relationship, default
active desktop/session, UAC/SmartScreen and target-linked popup checks remain.
Unrelated windows receive no UIA body collection or static comparison. Reading
uses the actual `native_window`/COM descendant reader in a bounded child and the
shared classifier; no WinApp or Qt probe is invoked by this mode. Unknown content,
buttons, descendants or process/handle drift fail. The sentinel is separately
bound to the fixture's exact STATIC HWND and fixed text, with an empty complete
body and the existing narrow nonwindow-property policy.

The 100-second control budget starts before application-module imports/CLI
parsing. Work ends at 85 seconds, reserving 15 for retained owned cleanup. Each
phase/read is capped at 10 seconds, close drain at 5, and each source command at
12, always reduced to the remaining enclosing deadline. Final source readback,
cleanup, report fsync/readback and the final status check share that same total
budget. Forced cleanup, missing states, unknown JSON, late success or cleanup
failure cannot produce passed.

The sole public report is `safe-summary.json`, schema
`costflow.owned_taskdialog_compatibility.v3`, <=64 KiB. It contains every collected
self-owned node's hierarchy/control type, fixed name enum, ownership/handle
booleans, nullable measured properties, fixed property predicate, uint32 HRESULT
and cleanup-failure boolean. No text/path/PID/HWND/rectangle/exception/API body is
published. Unknown strings become `unknown`; an oversized report fails with
`report-limit` and explicit absent trees rather than a truncated full-tree pass.
With a safely bound root, rejected button mapping retains the already-read safe
tree and returns `classified=false`, with strict `idok_mapping` booleans and a
fixed reason enum. The candidate is the unique already-read UIA Button with the
source-defined default OK text. Its native handle must have the retained PID,
be an actual child/descendant of the retained root, have that GA_ROOT, and be
visible/enabled with identical before/after native facts. Retained root identity
is checked around the read. GetDlgItem(root, 1) is diagnostic only: logical
TaskDialog IDOK does not establish a direct-child Win32 control ID. No observer
button action occurs. Root identity drift still rejects the entire read.
The shared TaskDialog classifier permits only the existing exact canonical
Offscreen unsupported result at the root. Its production JSON receipt allowance
is limited to updater-progress; login/splash and other property failures retain
their original rejection. Product source/hash/held identity/trust gates remain.
`focused_idok_coverage` is `observed` only when IDOK focus was actually read;
otherwise it is `not-observed`. Focus is never manufactured. Private target IDs
are used only for scoped child IPC and are not report/artifact fields.

After independent main registration and run approval, the supported invocation is
exactly this argument order (the fixture checks its controller argv):

```powershell
python scripts/cloud_windows_uia_capability.py run-taskdialog --source-commit <approved-clean-commit> --source-tree <approved-tree> --output "$env:RUNNER_TEMP/costflow-taskdialog-capability" --confirm "RUN ONE OWNED TASKDIALOG COMPATIBILITY CHECK"
```

The hosted Windows manual-event/attempt1/source gates are required, with no
Secrets, Signing credentials or tokens. This command is not an execution
instruction or approval. The manual workflow now checks the exact Windows
preparation branch, owner/triggering owner, immutable source, workflow SHA and
`RUN ONE OWNED TASKDIALOG COMPATIBILITY CHECK`, whose default remains empty.
It uses a seven-minute job cap and the original fixed Python/action/WinApp pins,
hash-extracts the same four existing Qt/psutil lock blocks and performs pip check,
distribution versions and actual shared-module import preflight. TaskDialog's
runtime path needs psutil; its imported shared modules use standard-library
imports at module scope. PyYAML/cryptography and Qt GUI calls are in other paths,
which are not invoked here. WinApp v0.7.0 is installed from the reviewed action
but is not called or qualified by the TaskDialog mode.

Report collection runs `validate_taskdialog_summary` in that same venv, checks
the workflow source against the summary and accepts exactly one non-symlink
`safe-summary.json` <=64KiB. It creates one ZIP_STORED safe ZIP, caps it below
1MiB with 4KiB reserved for the pinned upload action's one-file outer ZIP, and
uploads only that safe ZIP with compression zero and one-day retention. Collection
stdout reports fixture status, each classification, observed-only IDOK focus and
cleanup separately. Collection may succeed for a rejected fixture; the original
probe exit and a separate final verdict keep the job failed. Product/release/trust
remain false even when fixture compatibility passes. Local Python archive tests
are synthetic transport evidence, not an actual downloaded GitHub artifact size.

The exact workflow was separately registered on main at
`d0b28eb3f588a16757019b27d3382e40cd2c5019` under the prior explicit registration
approval. It has only workflow_dispatch, no push/pull_request/schedule/workflow_run
trigger, and its job condition excludes main. This source correction changes no
workflow bytes, main ref, registration or execution permission.

The first authorized native run, 37721491267, used source
`6734ab74df37d9ca19fb9cef1b6adc3b0d87e98f`. It failed at determinate / properties-rejected,
after collecting a complete ten-node safe tree. Root Offscreen was the exact
canonical unsupported result; the depth-two UIA default OK Button was measured
enabled and focused, with a native handle and matching PID, while GetDlgItem(root,
1) returned zero. Its private Win32 control ID/parent chain was not recorded, so
the cause of that zero return is not established. The exact stdout safe JSON plus
LF matched the summary's 6960 bytes / SHA-256
`91b86138ccd274304984bb0200fceec8598b728cad728aeb0e7f12d32e1eae0d` and is retained at
`tests/fixtures/cloud_windows_taskdialog_37721491267/safe-summary.json`.
No artifact ZIP bytes were obtained locally. That v1 failure stays failed:
marquee/queued-close were unentered, termination was forced, and natural exit was
false. Tests using this tree supply explicitly synthetic unrecorded Win32 facts;
they do not establish that the revised native relationship checks will pass.
The v2 schema distinguishes their stronger mapping contract from that old report.

The second authorized native run, 37724933481, used
`852bd2f6abf07b5a102ea5191ca9a74f2294113a`. Determinate, marquee and queued-close
overlap were actually classified: each dialog tree had ten nodes with the button
mapping matched; the sentinel had one node and IDOK focus was observed. It still
failed at drain / ready-rejected: drained and natural_exit were false, termination
was forced, and cleanup passed. Its exact v2 stdout JSON plus LF is retained at
`tests/fixtures/cloud_windows_taskdialog_37724933481/safe-summary.json`, 19664 bytes /
SHA-256 `3c1f36c6c8009cd0c1b37c452999828eed0569a61b56eb5499b29efa4ab5f1a2`.
The parent separately verified its artifact ZIP; no ZIP download was performed in
this task. No fixture IPC, callback or HRESULT was saved in that artifact. The
failure code is an event/shape/process rejection, not evidence of drain timeout
or a particular EndDialog/HRESULT failure.

The revised fixture uses the TaskDialog-specific programmatic Cancel protocol
from [fixed Microsoft WinForms source](https://github.com/dotnet/dotnet/blob/b0f34d51fccc69fd334253924abd8d6853fad7aa/src/winforms/src/System.Windows.Forms/System/Windows/Forms/Dialogs/TaskDialog/TaskDialog.cs):
Close and ClickButton at lines 669–686 / 772–791. After the overlap barrier, only
the fixture's own UI thread sends TDM_CLICK_BUTTON(IDCANCEL) to its exact HWND.
Only its one synchronous, flagged Cancel callback is allowed; default OK, other
buttons, wrong HWND/thread and duplicate callbacks remain refusals. The observer
continues to send only private phase enums, with no window action or global input.
Constructed/created notifications may bind the same UI-thread HWND in either
order; constructed alone never publishes readiness or performs an action.
This is an alternative self-owned fixture shutdown design, not a test of
xdialog's EndDialog implementation or proof of this run's unrecorded root cause.

The v3 report adds one strict termination object: close_requested, cancel_callback,
destroyed and failed booleans, nullable uint32 HRESULT, and a fixed button enum
(unknown/unset/cancel/other). Drained admission requires the exact destruction
notification, successful HRESULT and actual Cancel result without fixture failure;
the original sentinel/held-process checks, zero natural exit and exact cleanup
remain required. Fixed return refusals survive the real child JSON boundary rather
than becoming generic ready-rejected. The failed receiver may await owned pipe EOF
for at most 250ms inside the existing deadline; success still requires its normal
finish/join. The five-second drain and 100-second total including cleanup are
unchanged. Old v1/v2 failure bytes are preserved and do not gain v3 termination
claims. The third independently verified native fixture run, 37728367123, used
`fc06a91c37e39872fe9eee591a50bab23c38ad99`: all ten checks and three phases passed,
observed IDOK focus and exact button ownership were recorded, and internal Cancel,
destruction, HRESULT zero, natural exit and cleanup passed without forced stop.
That fixture result does not qualify xdialog's shutdown or any product path and
is not repeated by this preparation.

Linux tests execute actual child CLI/JSON, reader, classifier and fixture callback
logic over synthetic lower Win32/COM/process/Git facts. They do not execute Win32.
Even a future native pass would prove only system TaskDialog/reader/classifier
compatibility on that source/environment. It would not prove the actual pinned
Update.exe, old hook process/splash, product installation/upgrade, formal trust,
DPAPI, business result or public release. Those original gates remain required.
