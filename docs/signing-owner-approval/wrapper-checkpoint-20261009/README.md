# Disabled wrapper checkpoint preparation

The locked Velopack 1.2.0 implementation already provides the required checkpoint:
its `signTemplate` runs after the execution stub is generated and before either
full or portable packaging. The Setup callback runs after the full nupkg has been
embedded. This preparation adds an optional, default-disabled consumer of those
official callbacks to `pack_verified_payload`; it does not create a packer or signer.

Base: `2352652a2508212828f8cc04d5442bcde03649ba`, tree
`8cd85ff520b6683c86426f159fb11173d48e14db`.
Branch: `prep/wrapper-signing-checkpoint-20261009`.
The fixed Start protocol verified existing dedicated state, helper status passed,
doctor passed, exit 0. No reinstall or substitute environment was used.

## Locked source evidence

Public upstream commit `f2edcbcafb81da5b3c884aaea330e225ad91d8b6`, tree
`f9058689705070dfe3c2c57e5bbad3c35f49ef35`, was independently fetched and read.
It is the source commit named by the existing project tool lock. The NuGet archive
remains fixed at SHA256 `c3a2d80cef556dcd0dbd27b3c0363c642d79842be6b6955de116d30bfe2f399f`.
[source-audit.json](source-audit.json) records exact source-file bytes/hashes/blob IDs.
This is source inspection, not binary reproducibility or native execution evidence.

- [PackageBuilder.cs](https://github.com/velopack/velopack/blob/f2edcbcafb81da5b3c884aaea330e225ad91d8b6/src/vpk/Velopack.Packaging/PackageBuilder.cs#L109-L191):
  preprocessing → awaited CodeSign → portable/full → Setup/delta → await both
  portable and Setup → asset move and release feed. Portable/Setup tasks can overlap
  other work; both depend on the already completed pre-package callback.
- [WindowsPackCommandRunner.cs](https://github.com/velopack/velopack/blob/f2edcbcafb81da5b3c884aaea330e225ad91d8b6/src/vpk/Velopack.Packaging.Windows/Commands/WindowsPackCommandRunner.cs#L21-L95):
  copies the app, generates sq.version/Squirrel/stub, then filters PE signing paths
  using SignExclude. Lines 185–243 build Setup around full, then invoke SignFilesImpl;
  Setup uses that same template without applying the application SignExclude filter.
- [CodeSign.cs](https://github.com/velopack/velopack/blob/f2edcbcafb81da5b3c884aaea330e225ad91d8b6/src/vpk/Velopack.Packaging.Windows/CodeSign.cs#L48-L142):
  `{{file}}` forces one file per synchronous callback, and nonzero callback exit
  aborts the build. Already trusted files can skip callbacks; our final gate requires
  both completion events and never infers success from the tool's skip decision.
  The template is executed through cmd.exe; literal paths containing expansion or
  shell metacharacters are rejected. No caller-defined signing command is accepted.

## Implemented boundary

`checkpoint.disabled.json` has every execution/import/signing/promotion switch false.
All unknown source, version, original artifact, tool and stage pins are pending empty
values, not synthetic successful production evidence. No workflow or tag is installed.
Existing callers omit the two new keyword arguments and retain the unsigned-wrapper
behavior and qualification flags. No Windows input-adapter file or V7/V8 target
allowlist is changed.

The opt-in path requires a hash-selected plan and original signed-app handoff through
the existing `verify_prepared_handoff`. It still relies on the caller's authenticated
producer/latest/same-source/attempt1/six-job-CI/original-artifact checks; it does not
grant a wrapper producer or CI authority or authenticate receipt JSON by itself.
It only imports an explicitly hash-bound, already signed public stage artifact:

1. Stub: exact unsigned hash/size and complete preprocessed inventory; locked updater;
   exact signed hash/size and successful cleanup result/codes; live strict native
   verification before and after copying. Only checksum/security-directory edits
   and an appended certificate area may differ from the original PE. Every other
   byte, including resources/sections/overlays, must match. Extra paths are rejected.
2. Setup: requires the stub completion event from the same vpk temporary root, exact
   final full hash/size, all-member full content and the embedded full byte range.
   The signed Setup must preserve that full; native verification and cleanup apply.
3. Pack readback: requires both events, all-member signed-stub equality in full and
   portable, exact signed Setup, and the fresh single Full feed row. It binds the
   actual full/portable/Setup/feed bytes and both events. Changed plans, stale events,
   packages/feed and bypassed callbacks fail closed. It grants no publication.

The fixed native verification script is read-only: pinned Signtool verify /pa /all /tw,
Authenticode Valid, exact leaf DER/thumbprint/EKU/constraints, exact native leaf/root
chain, strict online revocation, one CMS signer, and RFC3161 SHA256 signature/imprint,
TSA EKU/chain/time checks. It uses existing system trust and adds no certificate.
PowerShell/Signtool and verification code must themselves have exact byte pins.
The old diagnostic cache-only/NoCheck path is not an acceptance fallback.

`full_setup_inputs` requires a fresh finalized pack readback before checking all three
independently extracted Inno payload members against the final signed Setup/CA/helper.
It rejects an unsigned or old embedded Setup and a stale pack receipt. It deliberately
returns `full_setup_signature_verified=false`; Full Setup signing/build/extractor
authentication are not implemented by this checkpoint patch.

The owned vpk scratch directory uses only VELOPACK_TEMP, a fresh child of the already
approved pack output. TEMP/TMP/HOME and credentials are not forwarded or redefined.
No cleanup function, native signing call, key import, permission change or upload is
added. Pack count, byte caps, original payload readback and deadline checks remain.

## Verification and remaining work

The test gate reuses the existing synthetic ZIP/feed/embedded-Setup checks. Its native
verifier and app-handoff producer are explicit test doubles; inert test PEs and fake
CMS are not signed binaries or certificates. The entry integration exercises one
simulated official pack, with no external tool invocation. Negative cases cover
disabled/changed source/code/extra target, invalid native result/cleanup, PE content
replacement, replay, omitted callback, stale full/portable/feed/Setup/event, and
Setup/Full Setup order. See `validation.json` and retained JUnit.

Windows evidence still required before activation:

- Confirm actual locked vpk invokes the two callbacks at the audited boundaries,
  cmd quoting/scratch paths and real unsigned PE layouts pass conservative checks,
  and resources copied to the generated stub are correct.
- Freeze real unsigned stub/Setup artifacts and independently produced signed
  outputs with authenticated source/run/artifact/history and cleanup evidence.
  Resource-edit/ZIP nondeterminism must be measured: mismatching regenerated bytes
  are rejected, never assigned a guessed matching hash or repaired by another pack.
- Parse/run the new verifier with pinned PowerShell/Signtool; exercise real PE/SIP,
  leaf/root/RFC3161/strict revocation and bad-signature/timeout paths. No pwsh exists
  in this Linux environment, so no PowerShell/native verification is claimed.
- Authenticate the Inno compiler/extractor, compile around the final signed Setup,
  sign/read back Full Setup, and perform explicitly approved installation, upgrade,
  delta reconstruction, rollback and cleanup checks on disposable Windows hosts.
- Real signing credentials, fixed implementation/workflow pins, wrapper producer,
  runtime authority and real CI are still pending. Activation/Actions/signing/trust
  mutation/installation/publication need separate explicit user approval. Preserve
  the original signing contract and its history/replay and all six CI gates.

No product/domain source changed; no PostgreSQL or GUI integration was exercised.
Linux contract results do not qualify the full product/release gate. No documentation
generation is needed because costflow/ code and public product behavior are unchanged.
