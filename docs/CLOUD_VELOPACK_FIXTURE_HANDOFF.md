# One key-free native Velopack fixture — prepared, disabled

Three separately approved first-ref attempts are archived below. **The third
passed** both unsigned packs, every full/portable/embedded-Setup readback and the
official native delta patch with final rereads. This checked-in preparation
workflow remains disabled. The one v3 allocation is consumed; no retry or
additional activation is authorized.
This is synthetic packaging-mechanics preparation, with no CostFlow product build, signing key,
certificate generation/import, trust change, installer execution, users or data.

## Accepted v3 native mechanics outcome

[Run 37128292232](https://github.com/justintanghx/CostFlow/actions/runs/37128292232),
attempt **1**, completed successfully in **73 seconds**, with exactly one standard
Windows job and one artifact. Activation commit
`85e2d93e5c3de3a820b749ff91f7f2fa5782de37`, tree
`fdbe68a7a5a50745d2076e8f4a1f6bda52ddafdb`, used frozen implementation
`76a89550be4761b9cb5c75f0d3582420544f3b30`, tree
`52ef89d4d15444a0c0997b7f9a182b9fa12740a8`.

Two tiny compilations and two unsigned `vpk pack` calls exited zero. Both fixture
versions passed strict NuSpec/RID/content-type/relationship checks, all **10 full
members**, all **8 portable members**, and exact embedded Setup nupkg bytes.
One official native `Update.exe patch` exited zero. Its separate reconstructed
ZIP SHA-256 `917739aedf85965016bbdd85bc7cb1ce7c285c7b2e6d6b4ff13634958d4fea21`
differs from target `bec2fee894276d25ce01d6fe12d2de375687c73f1ea843ab984f3461b28270e5`;
both have the same every-member content digest
`54925d1273995169e90f612a1d8eb2ae71c103525bc8069e38371256c1890c12`,
**10 files / 6360478 unpacked bytes**. Final input/wrapper/source/tool/archive/
delta/feed/reconstructed rereads passed. This is actual patch evidence; neither
the target nor its source was copied as a stand-in. Native mechanics are qualified
only for this frozen synthetic implementation, tool package and observed host.

The sole public receipt is **10113 bytes**, SHA-256
`6d6d1001d819e77286638db9f2173b23cae7f8538176faa7a2e2a6e6a437f211`.
Private one-day artifact **11276370145** is **2881 bytes**, ZIP SHA-256
`7bce9ce4347fd7ba72764c7821a17db60fa963904d5091d2dfda0f9821db6f83`;
its API digest matched the acquired ZIP. Public outcome summary SHA-256 is
`dcc67044fe2d710ca685617736740ce9960cf31367e4a71e7aa115a0e03b0e91`.
All signing/key/trust, installer/fixture launch, product and release flags remain
false. Real signatures, public trust/SmartScreen, Inno FullSetup extraction,
installation, GUI upgrade/fallback and user-state rollback are not qualified.
Do not merge any activation branch or delete/recreate its consumed ref.
After recording this outcome, the separate disabled signing approval was extended
to v3 for the owner's credential-custody attestation. Its final scoped offline gate
passed **1073 tests / 32 native skips**, with Ruff, compile, generated-document and
whitespace checks. This does not rerun or expand the native qualification above;
future signing packets must measure fresh implementation/source hashes.

## Actual attempt and offline startup repair

One normal first-ref push activated commit
`877034df7fa3238a1201567301f863b33820f441`, tree
`4c5c630a8fd6e3888f1e9a7bf39f96df5ca576e9`, with source
`87a6a910129ec7352fdce7f431f7d78ba0a28f51` / tree
`f8da1799f47944446f2b57881a549691dfbad0eb`.
[Run 37122314784](https://github.com/justintanghx/CostFlow/actions/runs/37122314784),
attempt 1, had one standard Windows job lasting **111 seconds**. Read-only
source/approval preflight passed. It failed at generic `tools` before any native
invocation: zero completed packs, no patch, no mechanics qualification. The sole
public receipt was **1206 bytes**, SHA-256
`56d69605ceaa59717d5b7f385110c117c414111ab797d42a0f5d78c77cd184a8`;
the private artifact ZIP was **679 bytes**, ID `11274425487`, one-day retention.
The activation branch is evidence only and must not be merged into development.

The old handler discarded the exact exception. Existing logs cannot distinguish
anonymous acquisition, extraction or host-file readback. Missing runtime or vpk
arguments could not have caused that observed pre-invocation failure. No finer
cause is asserted retroactively. That activation was not retried.

Offline repair now reports fixed stages for download, extraction, dotnet path and
readback, compiler readback, runtime observation, vpk command contract, compilation
and pack. Fixed predicates identify HTTP/origin/declared or actual length/hash,
DNS/TLS/timeouts, NuSpec version/source, required net8 dependency layout, extraction
caps/member hashes, missing or linked host paths, absent .NET 8 and command exit.
Receipts include only public counters, known member names, hashes and numeric
status/exit values; exception messages, arbitrary tool text and environment values
are never serialized. Failed-command logs remain disposable and unuploaded.

The Windows compiler was previously measured with the owned-file validator,
which rejects every hardlink. Host binaries now use separate read-only observation
that records hardlink count and stable file identity; owned input/key/output link
guards are unchanged. This fixes a legitimate system-file rejection risk, but the
failed run did not retain its host link count, so it is not a proven root cause.
Also corrected `--packTitle` to **Fixture**: the locked vpk source chooses portable
root launcher name from title, so the earlier descriptive title would have
violated the exact `Fixture.exe` layout after a successful pack.

The captured image was `windows-2025-vs2026`, **20260925.250.1**. Its
[immutable inventory](https://github.com/actions/runner-images/blob/win25-vs2026/20260925.250/images/windows/Windows2025-VS2026-Readme.md)
lists Microsoft.NETCore.App 8.0.6/8.0.22/8.0.31 and Framework 4.8/4.8.1. The
official archive contains net8 DLL/config/deps, requires Microsoft.NETCore.App
8.0.0 and identifies vpk 1.2.0/source f2edcbca. No runtime installation or
unsupported `--version` call is introduced; locked archive metadata proves tool
version and the retained `pack -H` call verifies actual supported options.

### Repaired startup attempt and offline x64 correction

After a separate parent review of current quota/scope, one first-ref push activated
`aec4738b5a7ae5f782ac54b83b0a4169e31a7433`, tree
`144e2023b7559107d5f43028d13b0fe1b02e1f8b`, with source
`4e3ea6302bf1183aa9511a1f1685e95ae2e372bc`, tree
`7a1a67989f7f19ea3dc48e7da5cb0cc152daefc9`.
[Run 37125855260](https://github.com/justintanghx/CostFlow/actions/runs/37125855260),
attempt 1, had exactly one standard Windows job lasting **75 seconds**. Source
approval, exact 130524468-byte download/hash, 45856122-byte extraction, .NET 8
observation, command contract, first compilation and first pack all passed.
The compiler actually had **two hardlinks**, observed without changing owned-file
guards. Pack 0.0.1 exited zero; the run then failed at `fixture-payload-readback`
with `FIXTURE_PREDICATE_REJECTED`. No second pack or patch occurred; full/portable/
Setup readback and native mechanics remain **unqualified**. Real-key, signing,
trust, installer/fixture launch and product-release flags were all false.

The sole public JSON receipt is **3033 bytes**, SHA-256
`c5a94ce8d371ec1ba46035e454869a364e064e629c911b1331292e11534311bf`.
Private Actions artifact **11274911192** is **1382 bytes**, ZIP SHA-256
`33a69e37f6c43937c69bbd83388d4b47356f239dd949a3072c3dd5acaf2a5902`,
with one-day retention. The public outcome summary SHA-256 is
`adf06c4c149ba56cb26cfe4b66fb3e1f4b0e385a64175181e3e3baf6912b4b6b`.
Parent authenticated billing at 12:29 UTC: 325.7/2000 included minutes, $0 billable,
0/0.5 GB storage and $0 Actions budget with Stop enabled. The runner does not
authenticate billing, and no post-run charge observation is asserted here.
Both activation branches are immutable evidence and must not be merged.

The receipt retains the failed stage, but its generic predicate code cannot prove
which readback assertion failed. Offline source review found a deterministic
contract mismatch: v1.2.0 writes `sq.version` while the default RID is `win`,
then infers x64, then writes the outer NuSpec including `win-x64` and
`machineArchitecture`. Their required byte equality therefore needs an explicit
RID. The preparation now supplies **`--runtime win-x64`** before preprocessing,
checks actual help support and requires matching OS/RID/architecture/main-exe
metadata. It keeps exact inner/outer bytes and every-member checks strict.
[Locked preprocessing order](https://github.com/velopack/velopack/blob/f2edcbcafb81da5b3c884aaea330e225ad91d8b6/src/vpk/Velopack.Packaging.Windows/Commands/WindowsPackCommandRunner.cs),
[NuSpec generation](https://github.com/velopack/velopack/blob/f2edcbcafb81da5b3c884aaea330e225ad91d8b6/src/vpk/Velopack.Packaging/PackageBuilder.cs),
[runtime option](https://github.com/velopack/velopack/blob/f2edcbcafb81da5b3c884aaea330e225ad91d8b6/src/vpk/Velopack.Vpk/Commands/PlatformCommand.cs).
This is a source-proven correction, not a recovered predicate or passing rerun.
Specific fixed codes now distinguish full coverage, malformed/incorrect NuSpec,
inner/outer bytes, locked updater bytes, package member coverage/length/hash and
Setup header/range/hash failures without serializing arbitrary paths/tool text.
The x64 correction's final scoped offline gate passed **1022 tests**, with
**32 Windows/PowerShell skips**, including **83 fixture cases**. It covers the
pre-inference metadata mismatch, wrong OS/RID/architecture/main executable,
same-length dependency tampering and fixed package/Setup failure codes. Ruff,
compile, generated-document consistency and whitespace checks passed. Native
command control flow remains mocked; this does not qualify Windows mechanics.

### Comprehensive diagnostics review before v3

The parent authenticated fresh billing at **13:38 UTC**: **339/2000** included
minutes used, **1661 minutes** headroom, **0/0.5 GB** storage, **$0 billable** and
**$0 Actions budget with Stop enabled**. One separately reviewed unsigned v3
first-ref run is approved after freezing source and verifying ref absence, with
the same 10-minute Windows job, two packs, one patch and byte/artifact caps.
This preparation branch remains disabled; only the reviewed activation candidate
may consume that allocation. No real signing/key/trust/product authority is added.

Every reachable fixture, inventory, packaged-tree, Setup and feed predicate now
has an explicit fixed code accepted by the receipt's closed whitelist. Shared ZIP
safety errors preserve their own path/link/collision/encryption/count/size codes.
NuSpec identity fields, content-type XML/root/descriptors/extensions/values,
manifest relationship XML/root/target, inventory sizes/hashes, packaged member
sizes/hashes, every Setup offset/length/bounds/hash branch, feed size/SHA-1/SHA-256,
source binding and final reconstructed/delta/feed/tool hashes are distinguished.
The receipt retains a fixed readback checkpoint/version, numeric member index,
lengths and hashes; it never emits arbitrary member names, XML values, exception
text, URLs, tool output or environment values. Unexpected exception categories
remain fixed and separate from known predicate codes. An AST audit fails if a
reachable retained assertion loses its explicit code or whitelist binding.

The reviewed final offline gate passed **1065 tests**, with **32 native skips**,
including **83 fixture cases** and **43 diagnostics cases**. Ruff, compile,
generated-document and whitespace checks passed. Seven exact public source files
from locked Velopack commit `f2edcbcafb81da5b3c884aaea330e225ad91d8b6`
were freshly acquired read-only; their manifest SHA-256 is
`870e0debe9fbf07195522564ef86bc899d7109ef728946cf4296ee34253b15f3`.
Review confirms explicit RID before inner metadata, full/portable mappings,
content types/relationship generation, Setup offset/length/header layout, feed
enumeration of only nupkgs and `Update.exe patch --old --delta --output` dispatch.
Native patch uses disposable temporary files, independent of installation/apply.
No executable was launched locally. This source review and mocked gate do not
qualify actual native mechanics; inspect the new terminal receipt first.
[Locked feed generation](https://github.com/velopack/velopack/blob/f2edcbcafb81da5b3c884aaea330e225ad91d8b6/src/vpk/Velopack.Packaging/ReleaseEntryHelper.cs),
[locked patch command](https://github.com/velopack/velopack/blob/f2edcbcafb81da5b3c884aaea330e225ad91d8b6/src/bins/src/update.rs).

## Exact proposed run

| Boundary | Fixed scope |
|---|---|
| Activation | Consumed one parent-approved first non-force creation push to `cloud/velopack-fixture-activation-v3`; owner `justintanghx`; run 37128292232, attempt 1; no retry/ref recreation/default-branch change |
| Job | One standard `windows-2025`, **10-minute** timeout; workflow job remains literal `false` |
| Spend | **$0 added**; parent authenticated current included quota/storage at 13:38 UTC; freeze that public cost evidence before activation; a JSON attestation alone cannot authenticate billing |
| Native actions | Two unsigned `vpk pack` calls, two tiny fixture compilations, one official `Update.exe patch`; no install/apply/uninstall or fixture launch |
| Fixture | `CostFlowPackagingFixture`, `Fixture.exe`, **win-x64**, **0.0.1 → 0.0.2**, 2 MiB synthetic blob plus changed/added/removed files; app check explicitly skipped |
| Tool acquisition | One anonymous HTTPS download from exact NuGet URL; no redirects; ≤128 MiB download, ≤64 MiB Windows/.NET 8 extraction; no global tool installation/cache/signing vendor extraction |
| Scratch/output | New runner-temp directory; ≤128 MiB generated fixture output; 120-second command timeouts; failures retained on disposable runner |
| Artifact | One fixed public `result.json`, ≤128 KiB, one-day retention; no binaries, tool archives, arbitrary logs or credentials |

The repository's measured CLI notes record **1.2.0**. Earlier 0.0.1298 fields
were synthetic receipt-fixture values, not evidence of the actual installed tool.
The selected official NuGet package is **130524468 bytes**, SHA-256
`c3a2d80cef556dcd0dbd27b3c0363c642d79842be6b6955de116d30bfe2f399f`,
with source commit `f2edcbcafb81da5b3c884aaea330e225ad91d8b6` from its Nuspec.
[Official package](https://www.nuget.org/packages/vpk/1.2.0).
[Tool lock](../scripts/cloud_velopack_tool_lock.json) also pins the net8 DLL/config
and vendor Setup/Update/stub/zstd bytes. The runner requires preinstalled .NET 8
and the Windows Framework compiler, and records host/compiler/runtime identities;
those hosted-image components are observed, not claimed to be hermetically pinned.
Local archive/hash/member extraction passed; **no executable was launched locally**.
The startup candidate's scoped offline gate passed **1012 tests**, with
**32 Windows/PowerShell skips**; fixture contracts accounted for 73 passing cases. Ruff, compile,
generated-document consistency and whitespace checks passed. These checks include
the actual clean-source return shape and late source/tool/archive/reconstruction
drift; all native command-control-flow fixtures are mocks. They do not replace a
real Windows run or the full product/native gate.

The [disabled workflow](../.github/workflows/cloud-velopack-fixture.yml) uses
the retained new-branch activation pattern, pinned checkout/Python/upload actions,
read-only repository permission and no secret references. Public approval
[template](../scripts/cloud_velopack_fixture_approval.json) remains disabled with
empty source/file pins and unapproved spend evidence. The parent filled and reviewed
these only in the immutable v3 activation candidate; this document grants no activation.
The v3 ref is consumed and must not be reused. Event guards
cannot independently prevent an account owner from deleting/recreating a ref.

## What an actual passing run would establish

The runner retains both wrapper versions before vpk's second pack overwrites its
unversioned names. Shared validators compare every source/generated file in full
and portable packages, NuGet ID/version and `sq.version`, exact feed size/SHA-1/
SHA-256 rows, and exact embedded Setup nupkg bytes. Native patch output must match
the target's all-member content digest. ZIP recompression may change archive hash.
It rereads originals and reconstructed bytes at the end, preserving the parent's
stale-success fix. Mock command-control-flow tests are explicitly offline evidence.

Official v1.2.0 adds `Squirrel.exe`, an execution stub and `sq.version` to full
payloads; portable moves updater/stub to root `Update.exe`/`Fixture.exe`. The
shared `velopack_portable` layout now binds those moves instead of omitting the
generated executables. Product use still requires their inclusion in an approved
signed inventory; an observed generated file cannot become approved metadata.
No private key is needed for this fixture. Existing vendor binaries may retain
publisher signatures; this run performs no signing or trust verification.

## Independent installer payload review

Velopack Setup uses a 32-byte marker preceded by little-endian offset/length and
appends the complete full nupkg. `verify_velopack_setup_bound` checks one marker,
bounds and exact range hash against the selected full, before/after file identity,
and permits a signature trailer. It never launches Setup. This parser follows
the locked [SetupBundle source](https://github.com/velopack/velopack/blob/f2edcbcafb81da5b3c884aaea330e225ad91d8b6/src/vpk/Velopack.Packaging.Windows/SetupBundle.cs)
and [native consumer](https://github.com/velopack/velopack/blob/f2edcbcafb81da5b3c884aaea330e225ad91d8b6/src/bins/src/setup.rs).
It proves embedded byte identity; native signer/trust/installation remain separate.

**Inno FullSetup is not covered by that header.** The actual recipe embeds three
files: `CostFlow-Setup.exe`, `costflow_ca.cer`, `InstallCert.ps1`; it also contains
CA installation, legacy uninstall, process-stop and ACL actions. Do not execute
it merely to extract payloads. Reviewed staging hashes/ISCC success/wrapper hash
alone do not prove the compressed embedded files. A later packet must freeze
exact ISCC/recipe/wrapper bytes and qualify a compatible read-only extractor on
a benign fixture; then read back exactly those three embedded files, bind the
Setup to its full nupkg and the public CA DER to the approved root. Copying staged
files or searching compressed bytes is insufficient. No unreviewed extractor or
extra dependency is introduced here. Inno's documented Setup arguments do not
provide an extraction-only switch that bypasses its installation behavior.
[Official Setup command line](https://jrsoftware.org/ishelp/topic_setupcmdline.htm).

Real product signing, internal-CA trust/revocation, timestamping, generated stub
signing, FullSetup extraction/native behavior, installation, GUI update/fallback,
user-state rollback and release qualification remain open. Native fixture receipts
can qualify only `native_velopack_mechanics_verified`, never product release.

## Short owner approval wording for the parent

“Signing bootstrap and Codex exclusion are complete. Approve reviewing other
writer apps/tokens and, once the exact build artifact and complete reviewed
workflow exist, one source-read token restricted to **CostFlow**,
**Contents: read**, **Actions: read**, maximum seven days and revoked after the
batch. The owner enters it directly in Signing outside chat. This approval does
not move a private key or start signing CI.”

“Before a separate private-key handoff, choose the exact disposable Windows trust
target/CA scope. Later approve the final hash-bound $0 native packet; the owner
alone makes a fresh encrypted leaf-only export and enters the two leaf secrets
directly in Signing, outside chat. Existing backups/store keys stay intact; no
CA private key, paid certificate or public SmartScreen reputation is promised.”

[Owner custody proposal](CLOUD_SIGNING_OWNER_SETUP.md) contains the precise UI path,
secret names and trust boundary. The owner completed the inert bootstrap through
their browser; this workstream made no security/persistent-access changes.
