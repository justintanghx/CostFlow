# Owner proposal: CostFlow signing custody at zero added spend

## Current boundary — October 3 owner storage complete

The owner reported successful `StoreDisabled` at 17:24:17 UTC, message
`Sentinel_525d6c0595f081918dde924e89e0cb36`. The [public receipt](signing-owner-approval/owner-storage-20261003.json)
pins the new encrypted PFX to SHA-256 `1aba17552ac6b47c8e141e95ca2f07f2038ef426804b1bd2df70aaa6b0aa9f69`,
4,540 bytes; both PFX secret names exist and the five-file disabled bootstrap
is unchanged. The source-read secret name was checked before storage; its
actual permission scope, usable access and expiration have not been read.
No signing job ran and no private value was returned to the team. Owner
approval already covers persistent custody for this batch, the source-only
seven-day read token, trusted normal clients and temporary CurrentUser Root
on one disposable runner. These decisions need no repeated permission request.

The [internal certificate test proposal](CLOUD_SIGNING_INTERNAL_TEST_REVIEW.md)
distinguishes the later framework Online requirement from actual Windows policy,
and identifies Full Setup's additional LocalMachine trust boundary for parent review.
The leaf has no CDP or AIA. The prepared signer retains strict online
revocation, so adding its internal root does not qualify the real signing
chain. The existing short subject/issuer policy strings also require exact
comparison with the real public leaf before consumer activation; the known
public root subject includes O=CostFlow and C=CN. No revocation exception,
replacement certificate, LocalMachine trust or public SmartScreen claim is
approved by this preparation. The public CA is recovered from an immutable
existing public fixture, with [source evidence](../scripts/public/costflow_ca.provenance.json);
it is neither an owner key export nor a trust installation.

The new root adapter preserves preexisting roots, owns only a successful
new exact native certificate context, removes that context once, and compares
the complete Root baseline after cleanup. Unknown mutation blocks upload.
The real core signer still owns the private-key import and cleanup. Signed
output uses the existing bounded ZIP/member/source readback after both
key and root cleanup. The source root rehearsal and signing workflows stay
literal-disabled; Linux tests do not qualify native trust or real keys.

The execution entry remains owner-local `gh` using the already controlled
GitHub CLI credential. The team must supply one public, hash-bound upload
and dispatch bundle for parent review, preserving Codex/Supabase exclusion.
It will register reviewed static signer code, pin a separate owner activation
ref and dispatch exactly that approved candidate; no new long-lived Actions
write token is proposed. Source-read credentials cannot perform this upload.
Build/product execution belongs in jobs without PFX secrets, with immutable
intake and output readback between stages. Source artifacts cannot replace
the trusted signing implementation. This upload/dispatch has not occurred.

After the accepted batch, the owner must remove all three Actions secrets and
revoke the source token. The actual expiration date must be read from the
owner account; the local October 4 creation date is not an expiry proof.
The historical proposal text below describes earlier states and is superseded
by this current boundary. Release, deployment, real-key use and installed
product acceptance remain unqualified.

The owner-browser bootstrap completed **2026-10-03 12:43 UTC**, as reported by
the parent: private owner-only `justintanghx/CostFlow-Signing`, commit
`6896550fc696b6c18fe79f9dafa8c51c4a973396`. All five public bootstrap files were
downloaded through the owner's session and matched the approved byte/SHA-256
manifest. Codex App was rechecked with only CostFlow selected; Signing is excluded.
Actions had zero runs; no secrets, tokens or collaborators were added. The parent
owner-browser audit at **13:38 UTC** found **Supabase installation 135227551**
with **All repositories**, read code/metadata and read/write Actions/checks/PRs/
workflows. At that time, Signing remained reachable by another workflow writer despite
Codex exclusion; `other_writer_app_token_access_reviewed` was **false**.
After explicit owner approval at **13:54:15 UTC**, the parent verified the
persisted Supabase setting at **13:56 UTC**: **Only select repositories**, exactly
**CostFlow**, excluding Signing. Both visible installed apps, Codex and Supabase,
now exclude Signing. The parent performed that setting change through the owner
browser; this workstream did not access Signing or change app settings.

The parent's **14:01 UTC** owner-browser audit then found Signing with **zero
collaborators, zero deploy keys and no repository-installed GitHub Apps**.
The account had **zero fine-grained PATs** and one classic repo-scoped PAT,
expired August 24 and marked Never used. OAuth grants for **GitHub CLI, Git
Credential Manager, GitHub iOS and VS Code** include full private-repository
control and workflow updates; VS Code was marked Never used. Supabase OAuth had
email-read scope only. No token values or secrets were read and no normal clients
were revoked. These public access facts were reviewed; credential/device custody
for the four writer clients remains unverified. Review does not establish absent
writers or exclusive owner credentials. The locally derived tree
`a5aa14fac6c33df49e72800cef618ad8a3eddd7b` is not an authoritative GitHub tree.
The team has not accessed the excluded destination through Codex or its App.

The immutable bootstrap pins source
`87a6a910129ec7352fdce7f431f7d78ba0a28f51`, tree
`f8da1799f47944446f2b57881a549691dfbad0eb`; its external five-file manifest SHA-256
is `01cd472e099cbfef0eb081b31fd9d94d7d0a4e74322f88b51c26f90fcfa6ca67`.
Its manual workflow is literal-disabled, has empty permissions and no signing
commands or secret references; its only step refuses execution. Both JSON
authority flags remain false. Bootstrap registration does not approve signing.

No credential, key or trust change has been made by this workstream. The team handles code, source
hashes, public manifests and commands. The owner handles account settings and
private values outside chat. Existing synthetic ownership qualification does not
qualify the real key. The remaining steps below are proposals, not current authority.

## 1. Credential-custody attestation and source-read credential — separate approval

Repository creation, Codex selection and disabled-file upload are complete.
Preserve those facts without repeating setup. The visible app gap and public
grant inventory review are complete. Before any real-key handoff, the owner still
needs to approve the **credential-custody boundary**. The team prepares a public
attestation packet naming the reviewed grants/devices and exact scope, containing
no credential values. The owner can explicitly retain their trusted normal clients
(including GitHub iOS) if they attest their credential/device custody; removing an
unused client such as VS Code is an optional, separately approved alternative.
Do not demand blanket client revocation or claim the existing clients are trusted
without that owner attestation.

The current disabled approval uses **v3** and separates
`other_writer_app_token_access_reviewed` from `credential_custody.mode`,
`other_writers_absent` and an owner-selected public `owner_attestation_sha256`.
`owner-trusted-clients` records writer absence **false**; an
`exclusive-owner-credentials` claim requires absence **true** and its own evidence.
Both routes need owner attestation. No mode or attestation has been selected now,
all authority flags remain false, and older v2 approvals cannot bypass this check.
The installed inert bootstrap stays frozen at its existing bytes/source; a future
complete signing workflow and new approval require a new owner-reviewed upload.
The minimum proposed next source-read credential is:

- One **expiring fine-grained token**, restricted to **justintanghx/CostFlow only**,
  **Contents: read** and **Actions: read**; Metadata is implicit. No write,
  workflow, administration, organization or all-repository grant.
- Proposed maximum lifetime **7 days**, revoked after the approved batch if sooner.
  Owner enters it directly as `COSTFLOW_BUILD_READ_TOKEN` in Signing Actions
  secrets, outside chat and outside Codex. No token is authorized or created now.
- It becomes necessary only when a complete reviewed signing workflow and exact
  source run/artifact exist: source checkout and artifact/provenance reads cross
  repository boundaries. The inert bootstrap requires no token.

Keep source artifact/run IDs and manifest hashes absent until those real artifacts
exist. Do not create a broad PAT, grant Signing to Codex, or use a read token to
introduce an unreviewed full workflow. Historical setup details follow for audit:

1. Open Settings → Applications → Installed GitHub Apps → Codex → Configure.
   Change **All repositories** to **Only select repositories**, retaining the
   intended existing source repositories. Review authorized apps and other
   writer/token access too. Keep the signing repository excluded. GitHub warns
   that an app automatically gains access to repositories it creates, so the
   owner creates this repository through the website, outside Codex.
   [GitHub App access](https://docs.github.com/en/apps/using-github-apps/reviewing-and-modifying-installed-github-apps).
2. Create **private `justintanghx/CostFlow-Signing`**, owner only, no collaborators,
   and verify its exclusion again. The team supplies the frozen, disabled
   workflow and public approval files for owner upload/default-branch registration.
   Public source preparation stays in `CostFlow`; `CostFlow-Signing` holds custody.
3. Enter only the following **source-read** credential at this stage:

   | Credential | Destination | Exact scope |
   |---|---|---|
   | `COSTFLOW_BUILD_READ_TOKEN` | Signing repository Actions secret | Expiring fine-grained token: **CostFlow only**, **Contents: read**, **Actions: read**; Metadata is implicit. No write/admin/workflow scope. |
   | Automatic `GITHUB_TOKEN` | Signing workflow job | **Contents: read**, **Actions: read**, signing repository only. |

   The source token is needed because the default workflow token is limited to
   its own repository. It is used only for pinned source checkout and source
   run/artifact reads, with checkout credentials not persisted. No production,
   deployment or cloud credentials belong here.
   [Workflow token scope](https://docs.github.com/en/actions/concepts/security/github_token).

Leave execution disabled and leaf-key secrets absent. GitHub Free private
repositories do not provide environment reviewer gates; isolation, owner-only
manual dispatch, exact hashes and trusted workflow code are the proposed controls.
The owner, GitHub and authorized workflow code remain in the custody boundary;
this is not an HSM or a guarantee against private-key export.
[Environment availability](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments).

## 2. Exact trust-target decision before any private handoff

The owner first selects the **exact disposable Windows trust target**, including
whether machine Root/TrustedPublisher installation is permitted. The existing
leaf is issued by **CostFlow Internal CA**. A fresh runner needs approved public
root trust; root installation alone may not satisfy online revocation. The signer
must retain the strict native chain/revocation checks. Existing PFX encryption,
internal leaf identity, password and usable private key are still unverified.

The narrow cloud proposal is **one disposable standard Windows 2025 signing
runner**, public CA DER hash
`5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9`,
and **CurrentUser Root only** for that job, with explicit readback and removal of
only a newly introduced, exactly matched public certificate. This is a decision
proposal, not an approved trust implementation. LocalMachine Root,
TrustedPublisher and user/production machines are outside that proposed scope.
The current signing approval contract explicitly permits only
`existing-native-trusted-chain-no-import`; any CA import requires a newly reviewed
packet that records its real target/scope and cleanup rather than disguising it
as existing trust. Native chain/revocation behavior must remain strict. An
already-trusted, separately authorized disposable Windows target is another
possible choice; no target has been approved yet.

The team then supplies one final approval packet binding source/version, unsigned
artifact/run, tool hashes, trust scope, cleanup, output retention and a confirmed
**$0** run cap. Only after approval does the owner:

1. Use Windows certificate export UI to make a **fresh encrypted, leaf-only PFX**
   for thumbprint `91BBE2E6D18AB05DBF80BC02DDE18C358D58E896`, to new path
   `C:\CostFlowSigningCerts\code-signing-cloud-handoff-91BBE2E6.pfx`. Preserve
   `code-signing.pfx` and the existing store key. No CA private key or certificate
   regeneration is required. Stop if the selected leaf cannot be exported safely.
2. Use the separately reviewed owner-local submission step to enter
   `COSTFLOW_SIGNING_LEAF_PFX_B64` and `COSTFLOW_SIGNING_LEAF_PFX_PASSWORD` directly
   into the isolated repository's Actions secrets. PFX Base64 is a secret too.
   Never send either value, the PFX, or screenshots containing them to chat/Git.
3. Approve the exact one-attempt native job only after the parent cost/scope check.
   The team must qualify the real import/sign/timestamp/cleanup path, then signed
   wrapper packaging and actual installation, upgrade and rollback. Repo-secret
   removal after the approved batch is also an owner security action.

The public root DER hash is
`5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9`;
leaf DER hash is
`7b250c5ba84981a81d2077fb3a5392be0d6610903c3e7bf6557e34e426b3e19e`.
Trust changes outside the approved disposable target, production deployment and
release remain separate actions. No paid certificate or trust service is proposed,
and internal-CA signatures do not establish public SmartScreen reputation.
[Microsoft SmartScreen](https://learn.microsoft.com/en-us/windows/security/operating-system-security/virus-and-threat-protection/microsoft-defender-smartscreen/).
[Technical evidence and preparation commands](CLOUD_SIGNING_HANDOFF.md).
