# Fixed Windows Inno tool diagnostic preparation

Preparation only on `prep/inno-windows-tool-qualification-20261009`, based on
`c67b0d75d7118f27e1686b387e62c0106dfc25f9` / tree
`8fca9770cf55b1c306d4394488646ef61dd7e18a`. No dispatch, signing, certificate
installation, installer execution, production access, main/tag/PR/release or
operational lock activation occurred. The original successful diagnostic branches,
the Ubuntu synthetic recovery branch, and historical signing contracts are unchanged.

The canonical Start protocol passed with `as_found=dedicated_paths_present`,
`mode=verified_existing`, exit 0, helper `status: passed`, and doctor success.
It verified the fixed detached 95fda64d source, Python 3.13.7, all 113 active
locked requirements and pip check. This was verification only, not installation
or proof of reusable platform environment inheritance.

## Reviewable entry and fixed byte channel

The registered `.github/workflows/native-minimum-diagnostic.yml` has an independent
version only on this new dedicated preparation branch. It accepts owner dispatch
on that exact ref, attempt 1, `workflow_sha == sha`, owner and triggering owner
`justintanghx`. `confirm_native_tool_check` and zero-spend confirmation both
default to false. No workflow was dispatched during preparation.

There was no configured suitable private artifact channel for these candidate
bytes. Following the explicitly allowed alternative, this branch carries the
complete **11-file** public candidate distribution at
`.github/diagnostics/inno-tool-candidate-20261009/`, including its original nine
license/copyright files and README. The single EXE is **2241051 bytes**, SHA256
`666bbba852b5428e1d2dc502c48cc9df96cade556271dca349f3fcc6115985d3`.
The exact directory uses `.gitattributes -text`; checkout performs no newline
conversion. The workflow's fixed input manifest pins all 11 files, public probe
inputs, compiler/readback manifests and reused implementation dependencies.
Runner input contains no Library temporary URL, credential or token.

This is a fixed-byte candidate. GNU strip rewrote its COFF timestamp; a
byte-for-byte reproducible build has **not** been demonstrated. Complete response
files, raw build logs, source archive and replay materials are retained in
Library `libfile_4126bccdb638819181582fd820c5c203`, version 0,
`CostFlow-Windows-innoextract-candidate-disabled-20261009.zip`, SHA256
`ba29a9bf9db781a931b75a24d7f1f5d8d93322e4e463644b129d1cd01e372405`.
Git does not contain every build replay material and is not claimed to be a
self-contained rebuild of the tool. This task did not rebuild the candidate.

The runner downloads only the fixed public official Inno Setup 6.4.0 release
asset: **6225328 bytes**, SHA256
`a360db165cfb1d42d195b020700181e7eaf5db45c1249a24edb51c3c33e9d659`.
It is read as data, never executed. The existing 95-file expected payload and
complete 93-file `app/` compiler directory retain their reviewed hashes. No
compiler binary needs a second Git copy.

## Limited native checks, after separate approval

`.github/diagnostics/native-inno-tool-qualification.py` reuses
`read_inno_payload.known_inventory/extracted_inventory`, existing
`cloud_wrapper_checkpoint.owned_command` Windows Job ownership/cleanup,
`cloud_velopack_fixture.child_environment`, atomic JSON output, and the existing
literal cleanup-manifest pattern. It does not bypass `extract_known` or set a
tool lock ready. The controller's Windows process identity requires psutil;
the workflow obtains one public 137737-byte psutil 7.2.2 Windows x64 abi3 wheel
using its existing `cloud-dev.lock` hash, direct fixed URL, no index/dependencies/
cache, and hash-required installation. No new test or process framework is added.

The narrow diagnostic requires:

1. Complete candidate directory equality, unsigned PE identity and its actual
   version banner; native recognition of `6.4.0.1 (unicode)` is checked separately
   from the banner's stale maximum-version description.
2. Exact 95 unique listing paths/sizes and two independent fresh extraction
   directories, both CRC-tested and compared by every file hash. Both extracted
   `app/` directories must equal the complete existing 93-file compiler lock.
3. One extracted `app/ISCC.exe` compiles the fixed public ASCII
   `inno-tool-probe/probe.iss` and `payload.txt` into one unsigned micro probe.
   No CostFlow package, certificate, InstallCert, signing instruction or user
   payload is part of that probe. Its exact one-file listing, CRC extraction and
   payload hash are checked; the produced Setup is never executed.
4. Windows OS/Python identity and actual hashes of the candidate's three direct
   Windows system DLL imports are recorded. All fixed inputs and both compiler
   directories are reread; successful Job cleanup is mandatory before literal
   file deletion. Unknown files, links, hardlinks or incomplete process cleanup
   preserve the affected owned state and produce failure.

The reviewed [official ISCC source](https://github.com/jrsoftware/issrc/blob/eb3d2680dec55206f62f3c414669e2b76905d8d7/Projects/ISCC.dpr)
automatically loads IDE SignTools from its public HKCU Inno configuration.
Before starting ISCC this diagnostic requires that configuration root absent in
both registry views, without reading any values or signing definitions. If ISCC
creates empty public configuration keys, cleanup removes only literal keys proven
absent before this invocation and still empty. Existing or nonempty configuration
is preserved and rejected; no trust-store key is accessed.

## Budget and report boundary

One standard `windows-2025` job has a **10-minute hard limit**. The first budget
step sets an immutable UTC diagnostic deadline 390 seconds later; checkout,
Python setup, input verification and the one wheel acquisition consume that same
window. The helper uses at most 300 seconds of the remaining window and refuses
less than 60 seconds remaining. Each owned command, including the fixed public
download worker, has a 60-second/remaining-budget wall-clock bound. This reserves
a conservative window for cleanup and upload; a hosted-runner interruption can
still prevent the final report and never qualifies the job.

A future owner review must supply a fresh private review SHA256, UTC review at
most one hour old, **at least 20 unreserved included standard units** and at least
**2097152 included artifact bytes**, plus explicit zero incremental spend and
native diagnostic scope confirmations. A formatted SHA is the review identity,
not independent billing verification. No actual dispatch allowance was supplied
or consumed during this preparation.

Only `summary.json` is uploaded: maximum **32KiB**, reserve **64KiB** for one
compressed artifact, **retention 1 day**, no cache. Raw candidate, installer,
compiler, probe output, extracted payloads, logs and registry values are excluded.
Failure reports retain bounded public error codes and observed process/cleanup
states. No diagnostic success activates `ready`, signing, promotion or release.

## Evidence and remaining acceptance

Offline pytest validates the fixed real source inventories and rejection gates;
command and registry doubles are explicitly models, not native Windows evidence.
The final focused suite covers this diagnostic plus the retained reader/Full
Setup contracts. Static source/embedded-workflow Python, YAML/job/budget/artifact
rules, Ruff, byte manifests and the exact preparation patch are checked. There
are no product implementation changes, so generated product documentation,
Qt/PostgreSQL/full product gates are outside this limited preparation.

Pending: independent final source/input/budget approval, fresh owner allowance,
an explicitly authorized single native dispatch, actual Windows tool observations
and cleanup, then a separately reviewed operational lock decision. Even future
tool success does not accept CostFlow install/upgrade behavior. Installer-wrapper
signing remains unimplemented and unactivated; neither this tool diagnostic nor
the EXE-only Signing rebind establishes the complete signing chain.
