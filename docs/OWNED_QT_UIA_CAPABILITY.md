# Owned Qt UIA capability preparation

This branch implements only the credential-free capability prerequisite. It
does not consume a Signing campaign, old intent, expired signed asset or prior
background-observation run authorization. Preparation is not execution approval.

The reviewed upstream source is `6b04d69de340f57473b4175c8938b91d6d175ee5`,
tree `801e5566e7b74fd3468d4c733a7dae08c975c09d`, from
`cloud/windows-uia-capability-preparation-20261007`. This integration takes only
the capability source/tests/fixture and two necessary existing interface deltas,
retaining product `2.4.7-rc.1` and the full recovery contracts from `aea48842`.
The standalone entry is `.github/workflows/native-windows-capability.yml` on
`prep/windows-uia-integration-20261007`; its branch identity and existing test
path contract are adapted together. The capability execution code otherwise
retains the exact reviewed source. This new filename is not registered on main.
The existing `.github/workflows/native-minimum-diagnostic.yml` remains the
original Windows PostgreSQL cleanup entry, byte-identical to `aea48842`.
Linux controls use `.github/workflows/native-linux-helper-controls.yml`; their
execution body and historical source/entry guards are unchanged. These entries
coexist rather than replacing each other. Existing fixed refs and receipts retain
their original filenames/source hashes in history.

Supply the selected preparation's complete `source_commit` and `source_tree`.
`confirmation` defaults to empty. Only after separate resource/run approval
supply `RUN ONE OWNED QT UIA CAPABILITY CHECK`. Commit must equal the workflow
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
