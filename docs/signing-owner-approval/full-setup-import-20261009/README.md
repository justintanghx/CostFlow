# Full Setup assembly and signed-byte import preparation — disabled

Base: `a23d39834f7002f24c76428bd51e5a2164114a5e`, tree
`785f48e7f2815da08c366081d6db89c29a337668`. Separate branch:
`prep/full-setup-signing-import-20261009`. This change prepares code and offline
contracts. It grants no build/signing/installation/release execution authority.
The five switches in `checkpoint.disabled.json` remain false. Both new Windows
tool locks have `ready: false`; incomplete identities block before any tool or
output operation. No workflow, main, tag, credential, installed Signing policy,
historical signing contract or first-stage EXE target list was changed.

## Reused implementation and new connection

- `build_full_setup.py` already stages the three public inputs and compiles the
  shipping Inno script. The shared `stage_public_inputs` and
  `compiler_arguments` retain that layout/version mapping for its legacy CLI;
  the new path calls those functions directly and never invokes its CA helper,
  automatic ISCC discovery, PFX/thumbprint options or signing branch.
- `read_inno_payload.extract_known` retains the complete listing, bounded
  inventory, unknown-version refusal, CRC extraction and final byte readback.
  The Linux lock is unchanged. Its new Windows route requires the separate
  repository lock and an owned process runner; there is no platform relabel,
  arbitrary version fallback or Windows CLI execution fallback.
- `cloud_wrapper_checkpoint.finish/full_setup_inputs`, `verify_result`,
  `verify_signed_image`, and `verify_signature` remain the inner-pack,
  three-file/nested-package, native-result and immutable-PE gates. Full Setup
  verification additionally checks native numeric/text product/file version.
  The new calls use the existing process-tree owner for PowerShell/Signtool as
  well as ISCC/extraction; the public JSON stdin transport has no key material.
- `cloud_velopack_fixture.pack_verified_payload` has optional keyword
  parameters `full_setup_checkpoint`, `full_setup_checkpoint_sha256`, and
  `full_setup_completion`. They default to `None`. When supplied, a signed inner wrapper checkpoint is
  mandatory and static Full Setup preflight runs before tool discovery/download.
  After the one inner pack completes, the completion selector receives a detached
  copy of its newly verified public seal and returns an exact public completion
  file descriptor. The live protected context, actual seal, fixed policy SHA and
  separately selected completion SHA reach `cloud_full_setup.complete_full_setup`.
  No public receipt can reconstruct this context. No CLI or Actions entry is
  enabled, and no second pack or application build is introduced.

## Exact dependency and acceptance path

The reviewed future plan must pin all eleven code/script/lock inputs, the fixed
public root, repository `InstallCert.ps1` and shipping `.iss`, complete compiler
and extractor distributions, and the same native verifier tools as the inner
checkpoint. The fixed v2 policy pins that existing inner checkpoint, source,
version and expected unsigned/signed Full Setup bytes; it contains no future UUID
or event hash. After the current pack completes, a separate completion must pin
that unchanged policy SHA and equal the current full execution seal, including
invocation, events, full package, signed Setup, portable and feed.
`dependency(plan, sealed_pack, policy_sha256)` computes the public canonical JSON
identity of the fixed policy SHA, actual seal and expected unsigned Full Setup.
The completion's native result must bind that
identity, source, the single `full_setup` role and both byte identities, with
all retained native cleanup assertions. JSON assertions alone never verify a
signature.

Order: reverify signed inner Setup → copy the fixed three files and `.iss` →
rebind inputs → compile with the exact full/RC text and numeric version → match
the preselected unsigned outer SHA/size → independently extract all three files
and prove the embedded Setup contains the same full `.nupkg` → verify the outer
candidate's result, immutable PE bytes and native signature/version → independently
extract that candidate → rebind the plan, pack, tools and inputs → copy the exact
candidate once to the fixed versioned Full Setup filename → native verify and
extract/read back the final bytes again. Only checksum/security-directory edits
and one appended signature may differ from the unsigned PE. Extra files/targets,
old or other-source nested Setup, stale seals, mutated input/tools, substituted
versions, cleanup failures and replay reject. This is import of a single already
signed public artifact; it provides no arbitrary signing facility.

All steps use the completed inner invocation's remaining deadline; the budget is
never renewed. Output is the fresh literal `full-setup` child of that invocation.
Logs, unsigned build evidence and sanitized `diagnostics.json` remain on failure.
An exact `cleanup-manifest.json` rebinds owned temporary files before deletion.
A failed pipeline cancels the live invocation and removes its failed signed copy.
Unexpected files or links stop deletion, preserve diagnostics and report cleanup
incomplete. Successful import still reports signing/private-key/installation/
trust/release/promotion and Full Setup qualification as false. Consumers must
require successful diagnostics and cleanup; merely finding a signed file is not
acceptance.

## Tool evidence and remaining boundaries

There was no fixed ISCC distribution lock in the base; `find_iscc` searched local
installations. The shipping `.iss` includes `compiler:Default.isl`, and ISCC loads
compiler/preprocessor dependencies, so an EXE-only pin is insufficient. The
[official 6.4.0 release](https://github.com/jrsoftware/issrc/releases/tag/is-6_4_0)
resolves to commit `eb3d2680dec55206f62f3c414669e2b76905d8d7`, tree
`bd9f5bb2f6d0597360069b26347db5dd82d2edc8`. Its public
`innosetup-6.4.0.exe` asset was downloaded read-only: 6,225,328 bytes, SHA-256
`a360db165cfb1d42d195b020700181e7eaf5db45c1249a24edb51c3c33e9d659`, matching
official API metadata. It was never run, installed or trusted. At the original
preparation source, the complete compiler distribution inventory was null/pending.
The later [tool byte audit](tool-byte-locks-20261009/README.md) fills all 93 actual
compiler-directory descriptors through Linux read-only CRC extraction; native
unsigned Windows compilation and readiness remain pending. The new path supplies only
the retained compiler defines, no SignTool command; the fixed script has no
SignTool/SignedUninstaller directive. The fixed 6.4 source was checked rather
than assuming today's newer command-line options apply.

The retained extractor source is `dscharrer/innoextract` commit
`6e9e34ed0876014fdb46e684103ef8c3605e382e`; the official Git API independently
returned tree `ee08c5426b737a31eb7fe9e4511a0650fee6fbfa`. The existing Linux
binary accepts only `6.4.0.1 (unicode)`. The [official published release
list](https://github.com/dscharrer/innoextract/releases) provides 1.9 Windows
assets, but does not establish a Windows binary from that locked commit or
successful 6.4 readback. No release binary/hash or accepted format was guessed.
The new Windows binary, dependency inventory and qualified format list therefore
remain null/absent/empty, with readiness and qualification false.

Pending real boundaries: reviewed compiler distribution and Windows extractor
identities; native unsigned compile and complete extraction; real RC/version
metadata; hosted Windows Job containment/cleanup and public-request transport;
actual strict PE/SIP/CMS/RFC3161 signer/TSA/online-chain verification; exact
unsigned/signed/result artifacts, fixed source/tag/current CI bindings and
separate reviewed import approval. The existing signed stub/Setup preparation
itself still needs its native qualification. Real wrapper signature production
and custody are neither implemented nor activated here, and the installed
EXE-only Signing V7/V8 permission boundary remains unchanged. This preparation
does not establish the complete signing or full cloud acceptance chain.

## Verification

The [phase-order repair](phase-order-repair-20261009/README.md) is the current
evidence for the two-stage public API. The root packet below remains evidence
for earlier candidate `c7ee07dc…`, whose entry test missed the phase-order defect.
See `validation.json`, `focused-gate.xml`, `focused-gate.log`, `sourcehash.json`
and `implementation.patch` (zero-context Git diff; use `git apply --unidiff-zero`).
Tests use inert PE/ZIP/public-root bytes and explicit
compiler/extractor/native doubles. Only public JSON stdin transport and timeout
cleanup use real Linux Python subprocesses. No ISCC/extractor/native Windows,
Setup, CA installation, key, secret, signing, Actions or publishing operation ran.
Relevant existing builder/extractor/process-owner/pack interfaces are checked;
old complete suites are not rerun. Scripts/tests-only work needs no `gen_docs`
or unrelated product/PostgreSQL/GUI suite. Linux results do not qualify Windows.
