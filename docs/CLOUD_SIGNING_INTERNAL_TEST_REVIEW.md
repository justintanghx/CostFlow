# Internal certificate test policy — parent review required

The parent accepted this explicitly limited policy after review on October 3.
The shared trust adapter/checker now recognizes a separate
`disposable-current-user-root-internal-test-v1` mode. The parent transferred prepared-signer ownership to C; the existing core now
implements the publisher-only per-call NoCheck branch, retains TSA Online
and binds a distinct v2 readback; no real key run has been authorized by this file.
The public Root rehearsal exercises ownership/cleanup only, not leaf trust.

The existing `scripts/release.ps1` requires real `Get-AuthenticodeSignature`
Valid status and exact signer checks. Its ordinary path does not explicitly
configure an Online/ExcludeRoot X509Chain policy. The explicit policy appears
in the new prepared signer `scripts/Invoke-PreparedSigning.ps1:81` and the
new trust contract. Existing public Windows diagnostics already report
`cache-only-no-revocation` and `revocation=not-checked`. Consequently, the extra
publisher Online check is a signing-framework requirement, rather than evidence
that Windows requires an online CRL for every internal code-signing certificate.
Actual Windows Authenticode and installer behavior must still be measured.

Microsoft exposes NoCheck separately from Online in
[X509RevocationMode](https://learn.microsoft.com/en-us/dotnet/api/system.security.cryptography.x509certificates.x509revocationmode?view=net-9.0),
and an explicit no-revocation provider policy in
[WINTRUST_DATA](https://learn.microsoft.com/en-us/windows/win32/api/wintrust/ns-wintrust-wintrust_data).
This supports an explicitly limited internal test policy; it does not establish
public trust or permit suppressing Windows UAC or SmartScreen. Ordinary
[SignTool verification](https://learn.microsoft.com/en-us/windows/win32/seccrypto/signtool)
remains a separate actual native observation, including its warnings/exit code.

Owner storage receipt states CDP=false and AIA=false. For this existing private
internal leaf, propose one new, explicitly named internal-test policy with:

- Exact existing leaf thumbprint and DER SHA-256, exact root DER SHA-256,
  code-signing EKU, validity, BasicConstraints and cryptographic chain checks.
- No certificate/AIA auto-download; explicit publisher chain revocation NoCheck
  only in this reviewed internal mode, with `publisher_revocation=not-checked`
  and `publisher_revocation_qualified=false` in all receipts. Unknown or failed
  chain/signature/identity/validity checks remain fatal.
- Require real Authenticode Valid status and exact public signer for all signed
  targets, complete PE/CMS content and signature validation, SHA-256 RFC3161
  message imprint/signature, timestamp EKU and valid signing-time bindings.
  Keep timestamp-authority native chain/revocation checks online. Do not accept
  hash-only verification, ignore a TSA failure or claim an online publisher pass.
- Temporary exact CurrentUser/Root on the approved disposable runner, with
  owned-context deletion and complete baseline readback. No LocalMachine,
  TrustedPublisher, owner's PC or production trust mutation.
- Public Root ownership rehearsal first; then real-key import/sign/timestamp/
  cleanup on an exact eligible current-source artifact. Product install/upgrade/
  rollback executes in a separate job with no PFX secrets. Internal results carry
  release/promotion/public-reputation flags false; no final release is authorized.

The parent transferred `Invoke-PreparedSigning.ps1` to C; the parallel Windows
workstream retains the installation guards. There is one shared signer. The
existing subject/issuer values are now compared as CN labels using native
GetNameInfo, while exact raw leaf DER SHA256/thumbprint and the full raw issuer
DN equality with the exact pinned root still establish complete identity. No
full rendered DN is guessed or silently treated as its shortened CN. Leaf/root
BasicConstraints and timestamp EKU/leaf validity-time binding are checked.

There is an additional install boundary: the existing Full Setup invokes
`velopack_poc/InstallCert.ps1` elevated and adds the CA to LocalMachine Root and
TrustedPublisher. The current C approval covers CurrentUser Root only. Reading
and extracting that installer is allowed; executing that trust-changing helper
requires separately approved disposable machine-store targets, or a reviewed
internal test route which never executes it. Do not widen the current scope
silently or weaken Full Setup equivalence just to label installation passed.

The exact owner-local upload/dispatch entry will use the already attested cached
GitHub CLI credential, never Codex App or a new long-lived write token. The
public bundle must contain predetermined registration/activation Git trees and
commits, exact static workflow/approval/source/artifact/tool/root hashes, and one
owner invocation. The helper checks the inert bootstrap and owner/admin/private
state, creates only those public Git objects, registers the disabled workflow,
creates a new approved activation ref and dispatches its externally reviewed SHA.
No repository secret is read, replaced or deleted by that upload. This is not
ready to seal until the exact eligible source artifact and five acceptance
reports exist. The unsigned experiment is explicitly ineligible for signing.


## Shared implementation contract for Windows owner

`cloud_signing_trust.check_internal_verification` requires one exact public
native observation object named `internal-disposable-test-v1`. It pins successful
publisher chain, leaf, code-signing EKU, constraints, validity, CMS/PE content,
actual Authenticode Valid and zero SignTool exit, plus RFC3161 SHA256 imprint,
timestamp signature/EKU/chain/time binding and TSA online revocation qualified.
Publisher revocation is explicitly not-checked/false, public release/SmartScreen
false and system revocation settings changed false. No legacy receipt can be
silently upgraded to this object. The shared core emits this contract only after successful native checks and
publication rejects changed/missing fields. Signed transport binds v2 mode to
the exact internal owner approval. The named-key native ownership C# block is
unchanged; its prior native ownership result is retained at that narrow scope.
No private signing job can start without an eligible immutable artifact, five
acceptance reports, native trust/tool evidence and a reviewed owner launch packet.
