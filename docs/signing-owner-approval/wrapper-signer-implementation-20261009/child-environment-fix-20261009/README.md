# Wrapper child environment correction and Linux PowerShell evidence

Base `0626596149ebaeb7a28b4821be11307c66b6560f`, tree
`8ab4935f1ec15f4c808b2e69c49d9d31ba30801a`, remains available on its original
branch. Independent CLI fix `f265ca2218d93dac79b3895cfd88476e8c82b3e7` also
remains unchanged. This successor fixes only the prepared engine's child
environment handling and adds focused non-signing regression tests.

The wrapper path intentionally waits until public approval passes before
capturing private handoff values. Three direct git queries previously ran during
that interval and inherited the parent environment. They now call
`Read-PublicGit`, which constructs a bounded ProcessStartInfo, clears its
environment and applies the existing ordinary-variable whitelist. Every git
query rejects its own nonzero exit. Python checker and tool children retain the
same whitelist. The EXE path retains early capture/clear. The C# key owner,
private validation/signing loop, and cleanup finally are unchanged.

The regression executes actual extracted ProcessStartInfo functions in Linux
PowerShell. Only external git/checker/tool boundaries use inert Python programs.
Dummy sentinel names are introduced after starting PowerShell in a secret-free
environment. All nine successful child calls lack both private variables.
Commit/tree/status, input, approval and inert-tool rejection paths each stop at
the failing child and also expose neither variable. The observer's negative
control detects explicit dummy inheritance. Actual default wrapper entry rejects
the disabled policy before touching a missing approval or native body. No OS or
Windows platform predicate is mocked. The shebang child regression is explicitly
Linux-only; its equivalent native Windows process test remains pending.

## Resolving the 53 skipped tests

The previous skip cause was missing PowerShell, not a Windows requirement.
All 53 retained cases can run on Linux without private material or native API
calls. A snapshot of the four exact Git blobs at 06265961 was tested independently
of the successor: **53 passed, zero skipped**.

| Cases | Count | Linux boundary actually exercised |
| --- | ---: | --- |
| Creation/finalization/cleanup/ownership states | 39 | Production C# owner with FakeSigningNative; no native implementation constructed |
| RSA blob layout/bounds/parameter clearing | 4 | Fixed artificial arrays and OfflineRsa; no key generation/import/signing |
| Collision guard decisions | 4 | Production TrackedNative wrapper around FakeSigningNative |
| PowerShell pipeline Stop | 2 | Actual runspace cancellation with fake native owner |
| Actual buffer-clear finally | 2 | Extracted cleanup block, public arrays and disposable double |
| Exclusive public JSON writer | 2 | Ordinary temporary files, collision/no-overwrite readback |

`borrow_failure` explicitly injects cancellation before real borrowing;
`borrow_unfinalized` rejects at its state guard before CNG. `abrupt_cancellation`
deliberately omits cleanup and proves the fixture reports live fake resources;
it does not prove cleanup after a real process kill. Collision cases validate
guard logic, without creating actual Windows collision fixtures.

The current retained owner/native-rehearsal suite passed **187 tests, no skips**.
It includes the same 53 owner cases plus public contract tests, two workflow AST
cases, six extracted-finally cases and a C# compile-only case. No workflow or
native probe body was invoked. Related wrapper/prepared-signing tests passed
345 cases; the final expanded environment suite passed 10 cases (overlap is
recorded rather than added as independent coverage).

Official Microsoft PowerShell **7.6.6** Linux x64 was downloaded from the
[official release](https://github.com/PowerShell/PowerShell/releases/tag/v7.6.6)
and hash checked before extraction. Archive: 75,876,271B, SHA256
`ddbc4a2d113bbd46d283cfedcbcd117a70caefd7673f41f2b4e0000badf103bc`.
Microsoft documents the [portable binary archive route](https://learn.microsoft.com/en-us/powershell/scripting/install/alternate-install-methods#install-from-binary-archives).
Actual runtime output reports Unix/Debian 13. Runtime lives only in this task's
existing workspace; no system package, symlink, reusable environment, Python
dependency lock or canonical Start helper was changed. Telemetry was opted out;
test launches used an explicit ordinary environment. The original startup
verified existing state with exit0, helper passed and doctor passed.

Initial regression failure was preserved: resolving git returned multiple PATH
applications; the new helper now selects the first application explicitly.
Final real child regression passed. No test was weakened or platform-spoofed.

## Actual Windows checks still required

These checks are separate from the 53 offline cases and have no execution
authorization in this packet:

1. Native Windows ProcessStartInfo/ArgumentList/environment behavior and owned
   process-tree timeout/termination, including the equivalent sentinel test.
2. Real CNG provider open/exclusive creation/import/no-export/finalization,
   borrowed handle/UniqueName/provider identity, and collisions with separately
   owned fixtures. Verify the foreign key survives each failure.
3. CurrentUser My certificate exclusive add and exact-context delete; real key
   handle deletion/provider release plus independent key/certificate absence
   readback. Unknown outcomes must remain unqualified.
4. Actual native runspace cancellation/dispose failures and process termination
   during each mutation phase. Offline Stop does not prove abrupt native cleanup.
5. Existing approved leaf custody and key-possession verification, actual SHA256
   RFC3161 signing, PE/SIP/Authenticode/CMS/strict online chain and TSA verification,
   exact native tool bytes and observed cleanup result. No new credential scope.
6. Real source/version/artifact/CI/tag/history intake and all three wrappers,
   unchanged embedded dependencies, Full Setup version/resource/payload readback,
   native importer rejection cases and completed cloud-chain acceptance.

All checked-in execution/signing/key-handoff flags remain false. No real key,
PFX, credential, trust-store mutation, signing, Actions, tag, PR, installed
Signing repository or activation was used. Product code and full product/native
PostgreSQL acceptance are outside this offline correction. Preserve Git/Library
evidence; task-local portable runtime and ordinary scratch outputs expire after
seven days. Cleanup requires a literal manifest; no broad deletion was used.
