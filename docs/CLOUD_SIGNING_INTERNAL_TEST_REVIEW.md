# Internal certificate test policy — parent review required

This is a review proposal. The checked-in signer and root scope still require
strict online revocation; this document does not authorize a change or run.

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

The protected prepared signer is owned by the parallel Windows workstream, so
this workstream has not changed its chain checks. Parent review must coordinate
one shared implementation and approval/readback schema, including truthful
publisher and TSA revocation fields, rather than introduce a second signer.
The current root adapter's strict mode also needs an explicit reviewed policy
extension if this proposal is accepted. The full public leaf DN must be read
from the existing public certificate before correcting the short subject/issuer
strings; hash identity cannot be inferred from those strings.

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
