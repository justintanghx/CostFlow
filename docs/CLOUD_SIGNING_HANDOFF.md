# CostFlow cloud signing preparation — zero added spend

Status: **disabled preparation; no current-source signed artifact or release qualification**.
The inspected source is development integration
`d9098f39bfea8bb916124c33cff1c2b5cf06080a`, tree
`6568c90afd373315abcfa48ede656534a3696234`, version `2.4.6`.
Work is isolated on `prep/cloud-signing-zero-spend`; the saved e7a82530 checkout,
Python `3.13.7`, and seven dependency input/lock hashes remain unchanged.
Repository `.agents/skills` is absent and mounted `/workspace/.agents` was empty;
`AGENTS.md` and the existing cloud/release contracts were inspected instead.

Integration subsequently advanced to `1f566bdc519cc83c8baaf4dc5a617d3b9395ea47`,
tree `c0ed7c05cb0852ad83c633a94ccddc0c31d02e39`. This signing branch retains
its requested d9098f39 base; it does not rebase or move integration. Its policy
must be repinned to the final reviewed source before any future qualification.

**Next owner handoff:** the owner has identified the local store key and an
existing PFX path. The preferred later local action is a fresh leaf-only encrypted
Windows UI export to the exact new path below; original file and store key stay
intact. Do not submit secrets yet. The team prepares the workflow guards and exact
custody approval; the owner approves the exposure and enters the two values locally.
No technical field design, key/password in chat, or CA private key is required.

## Existing identity and the remaining blockers

Reuse the existing leaf key only after the owner arranges a secure handoff.
The supplied historical 2.4.6 ordinary Setup/full-package signature evidence
identifies CN `CostFlow Code Signing`, issuer `CostFlow Internal CA`, thumbprint
`91BBE2E6D18AB05DBF80BC02DDE18C358D58E896`, leaf DER SHA-256
`7b250c5ba84981a81d2077fb3a5392be0d6610903c3e7bf6557e34e426b3e19e`,
validity 2026–2036, and public root SHA-256
`5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9`.
These facts are inherited verified evidence, not checks rerun in this task.
The owner's later read-only local Codex result reports this exact thumbprint in
`Cert:\CurrentUser\My`, absent from LocalMachine, `HasPrivateKey=True`, provider
policy `AllowExport`, and existing `C:\CostFlowSigningCerts\code-signing.pfx`.
This is **owner-supplied metadata**, not our execution or cryptographic proof.
AllowExport is permission, not a successful export test. File encryption, contained
certificate/private-key identity and cloud custody are still unverified. A public
certificate cannot recover its private key. The CA private key is unnecessary;
do not export it or invoke `gen_signing_cert.ps1`.

Native Windows SignedCms/DPAPI tests previously passed, but native trust was
false (`0x800b010a`). CMS verification does not qualify PE image integrity,
system trust, revocation, or timestamps. Full Setup statically imports the root
into LocalMachine Root and TrustedPublisher: never execute it in this environment.
An approved managed-trust target is a separate prerequisite to native acceptance;
the existing diagnostic/installation workers own that work. No trust fallback is
authorized. Public-root distribution, trust-store changes, and installation need
their own exact target approval.

The [historical release record](RELEASE_2_4_6.md) names source
`095e488d85ac9c5540d8383992054922af42d2c0`, not this integration. Raw baseline
2.4.5 Setup is unavailable; 2.4.4/2.4.6 assets
exist. A staged 2.4.4→2.4.5 reconstruction is diagnostic evidence, not recovery of
the original 2.4.5 Setup or a direct 2.4.5 installation qualification. Never invent
that asset. Published v2.4.6 assets cannot be overwritten, relabelled, or used as a
same-version update of changed source. A future promotion needs a separately
approved greater version and a newly frozen commit/tree; the present policy pins
2.4.6 for preparation only.

## What is prepared

[`scripts/cloud_signing_policy.json`](../scripts/cloud_signing_policy.json) is
outside `.github/workflows`. It has no trigger or secret references and pins the
source/version, Python, lock manifest, unsigned recipe, publisher/root and RFC3161
SHA-256 policy. All execution/custody/promotion flags are false. The verifier
rejects an enabled policy; flipping a flag cannot activate signing.

[`scripts/release_signing_preflight.py`](../scripts/release_signing_preflight.py)
reads only explicitly supplied preparation files. It does not read environment
variables or credentials, use a network or certificate store, execute an artifact,
or write output files. It checks independently selected manifest SHA-256 values, complete
bounded artifact inventories, exact source/recipe/build metadata, source-archive
bytes and exact PE signing targets. Extra/missing/tampered files, link aliases,
case collisions, private-key filename extensions and mutable/PR build identities
are rejected. Filename checks cannot discover a renamed key: producer review and
an explicit upload allowlist remain necessary.

Readback reloads the approved unsigned manifest, requires identical path coverage
and unchanged non-target files, and binds native signature/timestamp receipts to
exactly the approved signing targets and resulting file hashes. It compares the
full pinned signer identity and requires Valid native trust, code-signing EKU,
SignTool exit 0, and a verified RFC3161 SHA-256 timestamp with a UTC date-time.
This is **byte and receipt consistency**, not authenticated build provenance or a
native verification implementation. Every success still reports
`signing_allowed=false`, `promotion_allowed=false`, `release_qualified=false`,
and `native_verification_performed=false`. Fabricated receipts cannot authorize
anything. It deliberately covers the frozen application tree; final installer,
package, portable, feed and installed-image gates remain the existing controllers.

The input contract `costflow.cloud_signing_input.v1` contains `source` and
`recipe_sha256` exactly as pinned in policy; `build` has repository, owner actor,
manual event, immutable workflow commit, numeric run ID, attempt 1, Windows
platform, and measured Python/PyInstaller versions; packaging versions are
required only when those tools were used. `source_archive`
has bytes/SHA-256. `files` lists every regular file as `{path, bytes, sha256}`;
`sign_targets` lists only approved owned `.exe`/`.dll` paths, including
`CostFlow.exe`. Manifests stay outside the artifact directory. The existing
`cloud_dev.py` unsigned manifest binds only one executable and is insufficient
as this complete input inventory; a future approved build must produce the
expanded manifest. No production manifest or artifact is fabricated here.

The companion `costflow.cloud_signing_readback.v1` contains the same `source`,
`unsigned_manifest_sha256`, complete signed-tree `files`, and `signatures`.
Each signature record has path/SHA-256, the complete policy `signer`,
`code_signing_eku`, `authenticode`, `native_trust`, `signtool_exit_code`, and
`timestamp` (`protocol`, `digest`, `verified`, `authority_certificate_sha256`,
UTC `utc`). Trusted Windows tooling must produce these records after separate
approval. The CLI refuses missing inputs and returns 2 with sanitized diagnostics.

Review-only invocation, after real inputs exist; placeholders are not artifacts:

```text
python scripts/release_signing_preflight.py input --policy scripts/cloud_signing_policy.json --policy-sha256 <OWNER_POLICY_SHA256> --manifest <PRIVATE_UNSIGNED_MANIFEST> --manifest-sha256 <OWNER_UNSIGNED_MANIFEST_SHA256> --artifact-root <PRIVATE_UNSIGNED_DIRECTORY> --source-archive <FROZEN_SOURCE_ARCHIVE>
python scripts/release_signing_preflight.py readback --policy scripts/cloud_signing_policy.json --policy-sha256 <OWNER_POLICY_SHA256> --manifest <PRIVATE_NATIVE_READBACK> --manifest-sha256 <OWNER_READBACK_SHA256> --artifact-root <PRIVATE_SIGNED_DIRECTORY> --unsigned-manifest <PRIVATE_UNSIGNED_MANIFEST> --unsigned-manifest-sha256 <OWNER_UNSIGNED_MANIFEST_SHA256>
```

## Bounded future path and owner approvals

### Minimal owner-driven secure handoff (prepared, not executed)

The concrete proposed destination is **GitHub Actions repository secrets in
`justintanghx/CostFlow`**, not a new repository/vault. Persistent custody is not
approved by this document. The owner must accept the writer/app exposure below;
if isolation from those principals is required, stop this path and obtain a
separate reviewed access/setup plan. Never request a password/key in chat, search
secret stores, or touch unrelated CodexRecovery Tencent secrets.

1. **Local preparation approval, then one owner UI export.** Because the old PFX
   has unknown contents/encryption/password status, the simplest unambiguous route
   is `certmgr.msc` → Personal → Certificates → exact thumbprint
   `91BBE2E6D18AB05DBF80BC02DDE18C358D58E896` → All Tasks → Export. The owner
   checks Details/Thumbprint (SHA-1; DER SHA-256 is checked in step 2), selects **Yes,
   export the private key**, PKCS#12/PFX, **Password**, and **AES256-SHA256**.
   Leave “include all certificates in the certification path”, “export all
   extended properties” and “delete the private key if export is successful”
   unchecked. Choose the new exact path
   `C:\CostFlowSigningCerts\code-signing-cloud-handoff-91BBE2E6.pfx`; if it exists,
   stop rather than overwrite. Keep the password only in the owner's existing
   approved local password manager. If export or AES selection is unavailable,
   stop; do not silently choose another identity/algorithm or create a CA key.
   The equivalent reviewed export policy is `EndEntityCertOnly`,
   `AES256_SHA256`, `NoProperties`, `NoClobber`; no export command is run here.
   [Microsoft PFX export options](https://learn.microsoft.com/en-us/powershell/module/pki/export-pfxcertificate?view=windowsserver2025-ps).
2. **Owner-only local check, no transfer.** Confirm wizard completion and locally
   reopen certificate metadata using `Get-PfxData` with a password entered through
   `Read-Host -AsSecureString`, never a literal argument/history/environment value.
   Require exactly the intended end-entity leaf, the exact thumbprint and DER
   SHA-256 above. The following prepared check runs only on the owner's local
   Windows host after that local approval; no remote agent, screen-share, transcript, object dump, or certificate-store
   import is involved. Return only match/pass flags and PFX-file hash/size.
   `Get-PfxData` confirms password opening/certificate content, not shrouded-key
   encryption or private-key usability by itself. The fresh wizard encryption
   selection/export result is separate evidence; private-key possession/actual
   export qualification remains a later native check. Original-backup inspection
   is optional and separate: matching its leaf cannot establish its unknown
   encryption/private-key contents. Default to the new leaf-only export for
   transfer. [Microsoft Get-PfxData](https://learn.microsoft.com/en-us/powershell/module/pki/get-pfxdata?view=windowsserver2025-ps).
   Keep this owner file quiescent during the check; before/after hash and size
   comparison detects ordinary drift but is not an atomic file-lock guarantee.

   ```powershell
   # OWNER ONLY; local metadata check, NOT RUN HERE. No store import or export.
   $handoffPath = 'C:\CostFlowSigningCerts\code-signing-cloud-handoff-91BBE2E6.pfx'
   $handoffPassword = Read-Host 'PFX password (local only)' -AsSecureString
   $handoffInfo = $null
   $handoffLeaves = @()
   $handoffOthers = @()
   try {
       $handoffBeforeHash = (Get-FileHash -LiteralPath $handoffPath -Algorithm SHA256 -ErrorAction Stop).Hash
       $handoffBeforeBytes = (Get-Item -LiteralPath $handoffPath -ErrorAction Stop).Length
       $handoffInfo = Get-PfxData -FilePath $handoffPath -Password $handoffPassword -ErrorAction Stop
       $handoffLeaves = @($handoffInfo.EndEntityCertificates)
       $handoffOthers = @($handoffInfo.OtherCertificates | Where-Object { $null -ne $_ })
       if ($handoffLeaves.Count -ne 1 -or $handoffOthers.Count -ne 0 -or $handoffLeaves[0].Thumbprint -ne '91BBE2E6D18AB05DBF80BC02DDE18C358D58E896') { throw 'Unexpected certificate set' }
       $handoffHasher = [Security.Cryptography.SHA256]::Create()
       try { $handoffLeafHash = [BitConverter]::ToString($handoffHasher.ComputeHash($handoffLeaves[0].RawData)).Replace('-', '').ToLowerInvariant() }
       finally { $handoffHasher.Dispose() }
       if ($handoffLeafHash -ne '7b250c5ba84981a81d2077fb3a5392be0d6610903c3e7bf6557e34e426b3e19e') { throw 'Unexpected leaf DER' }
       $handoffAfterHash = (Get-FileHash -LiteralPath $handoffPath -Algorithm SHA256 -ErrorAction Stop).Hash
       $handoffAfterBytes = (Get-Item -LiteralPath $handoffPath -ErrorAction Stop).Length
       if ($handoffBeforeHash -ne $handoffAfterHash -or $handoffBeforeBytes -ne $handoffAfterBytes) { throw 'PFX changed during metadata check' }
       [pscustomobject]@{ LeafIdentityMatch = $true; PrivateKeyUseProved = $false; EncryptionIndependentlyProved = $false; PfxFileSha256 = $handoffAfterHash; FileBytes = $handoffAfterBytes }
   } catch { Write-Output 'LOCAL_PFX_CHECK_FAILED; do not transfer' }
   finally {
       foreach ($handoffCertificate in @($handoffLeaves) + @($handoffOthers)) { if ($null -ne $handoffCertificate) { $handoffCertificate.Dispose() } }
       if ($null -ne $handoffPassword) { $handoffPassword.Dispose() }
       $handoffInfo = $null; $handoffLeaves = @(); $handoffOthers = @(); $handoffPassword = $null
   }
   # Close this owner terminal afterwards; no claim of cryptographic memory erasure.
   ```
3. **Team readiness, then exact persistent-custody approval.** Before owner secret
   entry, the team supplies an immutable reviewed signing implementation with the
   guards/cleanup below and confirms both intended secret names are absent using
   name-only metadata through an authorized path. No values are read; unexpected
   existing names stop the proposed submission. GitHub secret set is an upsert,
   so these checks cannot promise atomic no-overwrite. Require a serialized owner
   submission window and accept the remaining race with other authorized writers.
   The repository now has a **literally disabled prepared-byte signing workflow**,
   disabled approval record and disabled unsigned payload upload extension.
   Preparation alone does not make this step ready: native rehearsal, final source
   pins, zero-spend evidence and exact action-time approvals are still missing.
   Present one concrete approval record:
   owner-only upload of the newly verified leaf PFX as
   `COSTFLOW_SIGNING_LEAF_PFX_B64` and its password as
   `COSTFLOW_SIGNING_LEAF_PFX_PASSWORD`, **Actions app / repository scope**, exact
   repository above, approved file hash/size, accepted writer/Codex exposure,
   immutable consumer code, retention, paired removal/recovery and no overwrite.
   This approval covers storing two persistent secrets only; no workflow run,
   trust import, signing, release or production mutation is included.
4. **Owner enters and submits locally, after that approval.** Use the owner's
   existing authenticated GitHub CLI in a private local terminal, outside Codex
   automation and without recording. The first value goes directly to stdin;
   the second is entered only at the CLI's masked interactive secret prompt
   (stop if the installed CLI does not provide a hidden prompt).
   No clipboard, base64 file, `--body`, password in script/arguments, or chat is
   needed. Team fills the exact approved SHA-256/length in the code at action time;
   owner does not invent those fields. Load once, check the approved hash/length,
   and submit that same buffer; changed bytes stop transfer. Recheck name absence
   immediately before each submission. Confirm the local base64 payload fits GitHub's 48 KB secret limit;
   oversized payload stops this path. The final submissions are exactly:

   ```powershell
   # OWNER ONLY, after exact paired persistent-custody approval; NOT RUN HERE.
   $handoffApprovedSha256 = 'TEAM_FILLS_FROM_APPROVED_RECORD'
   $handoffApprovedBytes = 0 # Team replaces with approved integer; sample stops.
   if ($handoffApprovedSha256 -cnotmatch '^[0-9a-f]{64}$' -or $handoffApprovedBytes -le 0 -or $handoffApprovedBytes -gt 36864) { throw 'Approved PFX hash/length unavailable' }
   $handoffPayload = $null
   $handoffBase64 = $null
   try {
       $handoffPayload = [IO.File]::ReadAllBytes('C:\CostFlowSigningCerts\code-signing-cloud-handoff-91BBE2E6.pfx')
       $handoffHasher = [Security.Cryptography.SHA256]::Create()
       try { $handoffActualSha256 = [BitConverter]::ToString($handoffHasher.ComputeHash($handoffPayload)).Replace('-', '').ToLowerInvariant() }
       finally { $handoffHasher.Dispose() }
       if ($handoffPayload.Length -ne $handoffApprovedBytes -or $handoffActualSha256 -cne $handoffApprovedSha256) { throw 'Approved PFX bytes changed; stop' }
       $handoffBase64 = [Convert]::ToBase64String($handoffPayload)
       $handoffNames = @(gh secret list --repo justintanghx/CostFlow --app actions --json name --jq '.[].name')
       if ($LASTEXITCODE -ne 0 -or $handoffNames -contains 'COSTFLOW_SIGNING_LEAF_PFX_B64' -or $handoffNames -contains 'COSTFLOW_SIGNING_LEAF_PFX_PASSWORD') { throw 'Secret absence unavailable; stop' }
       $handoffBase64 | gh secret set COSTFLOW_SIGNING_LEAF_PFX_B64 --repo justintanghx/CostFlow --app actions
       if ($LASTEXITCODE -ne 0) { throw 'PFX secret submission failed; paired readback/recovery required' }
       $handoffNames = @(gh secret list --repo justintanghx/CostFlow --app actions --json name --jq '.[].name')
       if ($LASTEXITCODE -ne 0 -or $handoffNames -contains 'COSTFLOW_SIGNING_LEAF_PFX_PASSWORD' -or $handoffNames -notcontains 'COSTFLOW_SIGNING_LEAF_PFX_B64') { throw 'Paired secret metadata changed; owner cleanup required' }
       gh secret set COSTFLOW_SIGNING_LEAF_PFX_PASSWORD --repo justintanghx/CostFlow --app actions
       if ($LASTEXITCODE -ne 0) { throw 'Password secret submission failed; paired readback/recovery required' }
   } finally { $handoffBase64 = $null; $handoffPayload = $null; $handoffNames = @() }
   # Close this owner terminal; clearing references does not prove memory erasure.
   ```

   The CLI encrypts values locally before transmission. Do not install/connect a
   new CLI account inside this preparation. If the already authenticated local CLI
   is unavailable, pause for a separately prepared owner-browser entry route.
   The owner reports only completion/name metadata, not terminal output containing
   values. On any uncertain submission response, stop and read back names first;
   no run is allowed. Approved recovery removes only the pair newly created in
   this serialized owner window, after metadata readback, before retry; no
   unrelated/pre-existing secret is deleted. PFX contents and
   password become extractable together through authorized workflow use; neither
   stdin nor GitHub encryption removes that custody risk.
   [GitHub CLI secret submission](https://cli.github.com/manual/gh_secret_set).

No operation above has occurred here. Exact local verification/export approval
and later paired persistent-custody approval are distinct. If the existing leaf
cannot be exported into approved existing capacity, signing stays blocked; no
paid service, replacement certificate or MSIX distribution change is introduced.
The owner PowerShell snippets received static review during the earlier document
update, when `pwsh` was unavailable. This continuation downloaded a hash-verified
portable parser only for the new runner/release AST and embedded-C# checks. No
owner snippet or native operation was executed. Saved Python/locks and the
e7a82530 checkout remain unchanged.

### Later build, signing and promotion approvals

1. **Custody approval:** name the exact leaf/root identity, source/destination,
   operator, transfer method, retention, access scope, and recovery/deletion path.
   Owner-controlled proof of private-key possession belongs to that later approved
   action. No trust certificate import is implied by a key handoff.
2. **Unsigned build approval:** pin the final source commit/tree/archive and new
   version, recipe/tool/action hashes, complete lock identity and a clean Windows
   builder. No signing secret is supplied to the build job. Run self-test and all
   required qualification before key availability. Record the exact complete tree,
   targets, workflow commit/run/attempt, logs reviewed for omissions, and manifest
   SHA-256. Owner approves this exact artifact set, never a moving branch/latest run.
3. **Signing execution approval:** bind that manifest SHA-256, immutable signing
   workflow/script commit, operator, key destination, transient cleanup targets,
   timestamp endpoint allowlist, trust target and maximum attempts. Verify the
   transferred bytes again immediately before key exposure. Validate the public
   leaf DER/root SHA-256, code-signing EKU and validity before import; after the
   approved transient leaf availability, check the exact CurrentUser identity and
   private-key possession before signing any artifact. Do not rebuild source,
   install dependencies, self-test/run candidate code, or read PR-controlled input
   while the key is available. Packaging tools are trusted code executing with key
   access and must also be pinned/reviewed. The new `release.ps1 -ReleasePhase
   SignPrepared` signs only a verified application tree and exits before Build.
   Existing Build still builds/packages/signs together and its `-DryRun` still
   signs. Do not invoke Build with cloud keys or claim SignPrepared is a complete
   Setup/full-package/delta production release.
4. **Signature/readback approval:** recheck the signer/chain on actual signed
   bytes. Use `/fd sha256 /tr <approved RFC3161 endpoint> /td sha256`.
   Existing endpoint fallback is capped at three attempts and recorded; never
   accept an untimestamped fallback. Require native `signtool verify /pa /all /tw`
   exit 0, actual timestamp validation and publisher/chain readback on every owned
   signed PE. `/tw` warns on missing timestamps and exit 2 must fail. Existing Full
   Setup verification lacks `/tw`; repair/rehearse that check before activation.
   No timestamp or signing retry may be claimed to reproduce identical bytes.
5. **Cleanup then output:** use a fresh bounded Windows task directory and only
   the leaf key, never a CA key. No password on a command line. If a store-backed
   signing process is approved, remove only its newly imported leaf certificate
   and underlying private-key container, with an explicit literal owned-target
   list and finally/always readback; certificate removal alone does not prove key
   deletion. Remove the specific task PFX and clear process secrets. On failure or
   cancellation, block artifact publication until cleanup is verified. Runner
   destruction is an additional control, not proof of cryptographic erasure. No
   cache, debug shell, arbitrary log/directory upload, or persistent runner reuse.
6. **Final assets:** retain the existing `costflow.product_recovery_signed_build.v1`
   manifest and existing package/portable executable equality checks. Bind them to
   the unsigned approval and native receipts; read back Setup, Full Setup, full
   package, delta/baseline, portable and feed hashes. Require the same signed main
   executable in the package/portable/installed image, approved dependencies and
   installer payloads, exact source archive, full Gate and real Windows installation,
   upgrade and rollback evidence. The new tree verifier does not replace these.
7. **Promotion approval:** a distinct action binds signed manifest/asset hashes,
   destination/channel, current feed snapshot/hash and rollback readiness. Retain
   the master order: build → sign → hash/readback → backup/rollback readiness →
   deploy smoke → payload upload → feed last → update canary → version floor →
   main/tag/release readback. Reuse `release_226_tail.py`/COS exclusive-lock and
   existing no-cache readbacks after a separately reviewed version adaptation;
   these controllers currently target historical 2.4.6. Do not create another
   uploader or rebuild/resign assets during promotion.

Rollback metadata must name the verified previous installer/full package and
signer/hash, previous feed exact bytes/hash and storage location, client/server
source/image identities, schema/migration compatibility, accepted backup and
isolated restore evidence, target/channel/lock, tested recovery steps, canary
failure stop condition and operator approval. A feed revert alone does not undo
a client update, database migration, or older-writer incompatibility. Missing
2.4.5 Setup and unproved mixed-version safety remain explicit blockers, not empty
fields that may be marked ready. Missing 2.4.5 Setup blocks the specific direct
2.4.5-baseline profile; a future greater-version release can separately approve
its actual baseline (for example, verified historical 2.4.6), with its own full
installation/upgrade/rollback evidence and controller adaptation.

## GitHub Free/private repository and spend controls

Repository Actions Secrets are a possible existing facility, with significant
key leakage risk. Their present contents/custody were **not inspected**.
The exact proposed secret names and owner submission are fixed above. The new
disabled workflow references them only in its bounded signing step; no values
were inspected or configured. The password-encrypted PFX and base64 are not an HSM: workflow
code and repository writers can extract the key/password. Job `if` checks and
owner dispatch are process controls that writers can edit, not access isolation.
GitHub also warns that transformed secrets may evade log redaction. The team
prepares the repository write-access assessment and concrete custody plan;
the owner accepts the stated exposure risk at setup time.
[GitHub secure use](https://docs.github.com/en/actions/reference/security/secure-use).

No environment-secrets/reviewer gate is assumed: GitHub Free/private does not
provide it. No plan upgrade or paid protection feature is required by this
preparation. [GitHub environment availability](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments).
An owner-only private signing repository could reduce ordinary collaborator
exposure, but **does not establish isolation from Codex under the owner-reported
“All repositories” installation**. Repository selection and granted app permissions
both matter. All-repository scope covers that additional repo; permitted
workflow/code changes or run capabilities can create an extraction path. This
does not mean GitHub's secret API returns plaintext values. No installation
permission audit or change occurred here, so no app-isolation claim is justified.
For actual separation, a separately approved owner-created repository would need
explicit verified exclusion from applicable Codex installation/authorization and
other writer/app/token access, plus fresh-runner separation. “Only selected
repositories” requires explicit readback; repositories created by an app can be
automatically accessible to that app. Owner creates any such repo through GitHub
UI, never through Codex, only after exact setup approval. No repo, installation
scope, GitHub setting, or token change is authorized by this handoff.
[GitHub App access and permissions](https://docs.github.com/en/apps/using-github-apps/reviewing-and-modifying-installed-github-apps).

For a future custody decision, prefer the **proposal** `justintanghx/CostFlow-signing`,
owner-created private and owner-only, with the Codex installation changed to
**Only selected repositories**, retaining its currently intended repositories
and explicitly excluding this signing repo. Verify exclusion and other writer,
app and token access before any secret submission. This is a recommendation,
not authorization to create the repo or change app/settings access; exact setup
actions need owner approval. A new private repo shares the same account quota.
It is not an HSM. If it must fetch private CostFlow artifacts, separately approve
one expiring fine-grained token scoped only to `justintanghx/CostFlow`,
**Actions: read**, through the owner's secure UI (never chat); the signing repo's
`GITHUB_TOKEN` cannot read another private repo. That token/setup is not prepared
or created here. [Artifact download permissions](https://docs.github.com/en/rest/actions/artifacts#download-an-artifact).

Current inspected guards remain disabled:
`cloud_signing_policy.json` has `enabled=false`, `workflow_enabled=false`,
`key_handoff_approved=false` and `persistent_secrets_approved=false`;
`cloud-windows-acceptance.yml` starts its job condition with literal `false`, has
same-repository/ref/new-branch/before/attempt-1 checks, blank frozen identities,
`contents: read`/`actions: read`, concurrency, a 45-minute cap, immutable action
pins and checkout `persist-credentials: false`. Historical diagnostics also have
literal `false`. Neither consumes these signing secrets, and the acceptance job
does not provide a signing-owner actor gate. No secret custody/cleanup is supplied
by these guards. Do not repurpose their push activation as signing authorization.

The new `cloud-signing-prepared.yml` is manual-only, starts with literal `false`,
has blank frozen pins, and requires an approved immutable workflow SHA/ref, same
repository, `github.actor` and `github.triggering_actor` both
`justintanghx`, attempt 1, serialized, with fresh runner and
`contents: read`, `actions: read` only. No `environment`, OIDC/write token, PR,
`pull_request_target`, `workflow_run`, push, tag, scheduled or reusable caller
trigger may expose the key. Owner identity/ref checks occur before secret use;
candidate bytes are parsed but never executed. Keep unsigned build, signing, and
promotion as separate authorities. Pass expressions through validated environment
inputs rather than interpolating shell code; no candidate checkout can supply a
signing script. All actions must use verified full commit SHAs. Existing inspected
pins are checkout `d23441a48e516b6c34aea4fa41551a30e30af803`, setup-python
`ece7cb06caefa5fff74198d8649806c4678c61a1`, upload-artifact
`b7c566a772e6b6bfb58ed0dc250532a479d7789f`; existing download-artifact pin is
`018cc2cf5baa6db3ef3c5f8a56943fffe632ef53`. Any repin/added action needs review.
Before secret exposure require the exact signing workflow SHA/ref, approved
unsigned manifest SHA and source/tree; inject the two secrets only into the
bounded signing step after all other setup/verification. Mutable guard edits by
writers remain a bypass risk, even with owner actor checks. Upload only reviewed public manifests/receipts and exact
signed application files after cleanup. No workflow was dispatched; secret
references are preparation only and grant no custody or execution authority.

### Concrete disabled execution path and pre-activation record

[`cloud_signing_approval.json`](../scripts/cloud_signing_approval.json) is the
team-filled, owner-reviewed execution record. It is checked in with
`enabled=false`, custody/signing approvals false, empty hashes and no artifacts.
No field is evidence of an approval merely because it is filled. Keep
`cloud_signing_policy.json` as the disabled source/identity preparation contract;
its flags cannot activate a run. Only a separately approved activation change,
exact record hash and owner dispatch can authorize the new phase.

1. **Freeze current source and original qualification.** Repin policy to the
   final current candidate commit/tree/version/recipe/lock identity; preserve
   original retained BUSINESS and current-candidate reports plus full Gate,
   raw zero-skip PostgreSQL lane-C summary and touched-source Ruff evidence.
   Original report hashes and current-source/archive bindings must pass. The
   verifier reuses the retained BUSINESS GREEN predicate and checks those
   retained report formats; it authenticates neither a producer nor a report.
   Full retained release validators and post-sign BUSINESS/signed-GUI,
   installation, upgrade, rollback and release-tail gates remain authoritative.
2. **Build without signing secrets.** Existing `cloud_dev.py build-unsigned`
   performs the clean frozen build/self-test. Its ordinary smoke upload still
   contains only tiny receipts. The new literal-false extension in the existing
   `cloud-foundation.yml` adds the missing full payload upload only after a
   separate owner build/quota approval. It selects a pinned manifest helper and
   exact existing qualification run/artifact, archives the approved commit, and
   expands the original builder receipt using `release_signing_preflight.py
   prepare`. The resulting artifact layout is `unsigned.json`, `source.zip`,
   `payload/` and `evidence/{BUSINESS,candidate,full_gate,pytest_summary,
   touched_source_ruff}.json`. PyInstaller/Python versions are measured; unused
   vpk/Inno versions are omitted for this application-only build. The narrow
   public `_internal/certifi/cacert.pem` exception decodes certificates in a new
   process-local SSL context; other private suffixes/key envelopes remain refused.
   No such current Actions artifact was produced here. Never reuse the old
   receipts-only or historical diagnostic artifact as a signing input.
3. **Owner approves one unsigned artifact.** Team fills the approval's exact
   manifest/policy hashes, source, build workflow SHA/run ID/artifact ID,
   implementation SHA/tree and five original evidence descriptors. GitHub API
   readback must confirm owner manual dispatch, successful attempt 1, same
   repository/head repository, workflow path/SHA and exact non-expired artifact.
   The manifest hashes then bind every file and owned PE target. Only the current
   candidate's `CostFlow.exe` is selected by this initial builder extension;
   future owned DLL targets need an explicit reviewed manifest change. Historical
   signatures cannot satisfy this current-source record.
4. **Separate custody and native execution approvals.** Custody destination is
   exactly `justintanghx/CostFlow`, Actions app, repository scope, the two names
   above, approved encrypted PFX hash/length (at most 36,864 bytes), existing leaf
   only. Execution approval names an immutable implementation, reviewed native
   rehearsal hash, zero-spend record hash, exact SDK SignTool path/hash,
   RFC3161 endpoint/three-attempt limit, operator `justintanghx` and activation
   ref `refs/heads/cloud/signing-owner-activation`. Record acceptance of repository
   writer and all-repositories app exposure; changing guards does not isolate
   those actors. No paid reviewers, environment secrets, new repository or
   credential/certificate identity are assumed.
5. **Bound the transient key action explicitly.** Future authorized native code
   first removes secret environment values before launching subprocesses, checks
   exact PFX bytes, one leaf, DER/thumbprint/EKU/validity, native trusted chain and
   RSA possession using an ephemeral PFX import. It temporarily encodes the same
   key as PKCS8 **in RAM** and imports it into an absent GUID-named user CNG
   container with no-overwrite semantics and export policy None. This RAM
   encoding/provider storage is a sensitive private-key action requiring exact
   approval; it creates no replacement identity or script-written blob file.
   Destinations are that newly named Microsoft Software KSP container and
   `Cert:\CurrentUser\My\91BBE2E6D18AB05DBF80BC02DDE18C358D58E896`, refusing an
   existing store leaf. No CA key or Root/TrustedPublisher import occurs.
   `Invoke-PreparedSigning.ps1` copies only approved files into the new literal
   `RUNNER_TEMP/costflow-prepared-signing/payload` directory; each retry rechecks
   the original target length/hash immediately before SignTool, resets to the
   unsigned bytes, and never appends another signature.
6. **Readback, cleanup, then limited output.** SignTool `/pa /all /tw` must exit
   zero, native Authenticode and pinned publisher/root must pass, and .NET
   RFC3161 token verification binds SHA256 timestamp to the exact signer
   signature, TSA certificate/chain and UTC time. The existing PE CMS parser is
   reused. Full-tree readback preserves non-target bytes. An owner allocated
   before mutation records ownership only after a successful native return with
   a nonzero creation handle. Key import has no overwrite flag; certificate add
   uses `CERT_STORE_ADD_NEW`, so an intervening same-identity collision fails.
   Finally deletes only the retained CNG handle and returned added store context;
   it never reopens by key name or removes by thumbprint. Managed borrowed key
   views are disposed before deletion. Name/thumbprint absence checks can block
   publication but never authorize another deletion. It clears owned buffers
   and releases secret references. A failed or unknown
   cleanup blocks upload. Provider-backed key storage is private material even
   though no PFX/PKCS8 file is written by the script. Memory clearing is not proof
   of erasure; abrupt cancellation/runner destruction cannot guarantee finally.
   Only the exact signed application payload, `readback.json` and sanitized
   `result.json` may be uploaded (one-day retention), after repeated hash/readback
   and cleanup consistency checks. Failures leave a fixed stage/cleanup record
   for review; missing receipt means unverified. No native stderr/key names/raw
   logs or broad directory are uploaded. Output-directory creation must return
   native success for a new directory; JSON writes use atomic `CreateNew` and
   never overwrite an existing file. Cleanup deletes no output files/directories,
   including incomplete output. The version-2 result additionally requires
   positive key/store creation, verified leaf/provider/container association,
   successful exact-handle deletions and known mutation outcomes before upload.
   Version-1 results are rejected. Unknown partial native failure deliberately
   leaves uncertain state for owner investigation rather than guessing ownership;
   no success, retry deletion or publication follows from it.

Implementation checkout is pinned separately from the activation workflow.
The first checkout retrieves only the approval file at `github.workflow_sha`;
the second retrieves trusted signing implementation at its fixed earlier SHA.
Dispatch supplies the externally approved activation SHA, avoiding a self-hash
cycle. No current-candidate/PR checkout, build, dependency installation or
candidate execution occurs in the signing job. The approval's signing tool is
fixed at `C:/Program Files (x86)/Windows Kits/10/bin/10.0.26100.0/x64/signtool.exe`;
its real hash must be measured/reviewed on the intended Windows image before
activation, never invented from this Linux preparation.
GitHub manual dispatch also requires the workflow file on the default branch.
This preparation publishes neither that registration nor an activation branch.
Normal reviewed integration of the still-disabled workflow, then exact owner
activation approval, is required; a preparation-branch push alone cannot make
it runnable. [GitHub manual workflow requirements](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow).

**Native pre-activation blockers:** Windows provider import/no-overwrite/export
policy and exact-handle cleanup/managed borrowing; partial import/store errors, timestamp
fallback, injected cleanup errors and actual cancellation; PE byte binding,
timestamp-imprint/TSA trust and log exposure; actual frozen artifact/qualification
acquisition and $0 quota/storage proof. Stock native trust was false
`0x800b010a`; the selected hosted Windows image is not proven to trust this
internal CA. This runner refuses that state and never imports trust. A separately
approved and verified native-trust target/path is required before enabling it;
key handoff alone cannot resolve that gate. No native result or artifact exists
yet. Final Setup/Full Setup/package/delta/portable assembly and promotion remain
the existing release controllers' separately qualified authority, not outputs
of this application-tree signing phase.

The added-spend ceiling is **$0**, not the earlier cloud testing $2 envelope.
Do not start hosted CI on the assumption it is free. Before any future build or
signing run, the team must obtain current included-usage/remaining-quota and
overage hard-stop evidence through an authorized read-only path, covering Windows minutes, storage/retention and
transfer; select only already-included capacity with no incremental charge.
Missing evidence or a possible overage blocks execution. Do not change billing
or GitHub settings here. [GitHub Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions).

## Distinct acceptance outcomes

| Outcome | Required evidence | Current state |
| --- | --- | --- |
| Functional installation/update | Actual signed installer, GUI/DPAPI/data preservation, upgrade and rollback on the approved Windows target | Current-source signed bytes missing; direct 2.4.5-baseline profile also lacks original Setup |
| Internal CA managed trust | Separately approved root distribution and native Authenticode/chain/timestamp/revocation on those managed devices | Stock native trust false; no import authorized |
| Public SmartScreen reputation | Independent public download/certificate/file reputation observation | Not established or promised by this internal CA |

SmartScreen considers file/certificate reputation separately from a successful
signature or installer run; managed root installation does not establish public
reputation. [Microsoft SmartScreen](https://learn.microsoft.com/en-us/windows/security/operating-system-security/virus-and-threat-protection/microsoft-defender-smartscreen/).
Timestamp and warning handling follows [Microsoft SignTool](https://learn.microsoft.com/en-us/windows/win32/seccrypto/signtool).

## Local validation and handoff

### 待审批包：仅合成原生资格测试，未启用

冻结测试源码：`005cd9854ba60a2eabb271c9827b0c85f5002e0e`，tree
`82e5da4a791f1041935fb6a6272a10504d9cc51a`。以下普通文档附件保存于
`prep/signing-native-rehearsal`，该分支的实际配置保持禁用；另一个普通
准备分支仅保存同字节的完整启用候选，不是获准执行的 ref。

| 冻结提案附件 | 文件字节 SHA-256 |
| --- | --- |
| [拟启用工作流](signing-native-approval/workflow.proposed.yml.txt) | `000c3eeec947c9726a5c44f47bd9b99a94c892fd6c2437cc813ec32e3b908fd0` |
| [拟审批 JSON](signing-native-approval/approval.proposed.json) | `2bb9908d05204f1af3b66682f0737441ff2c630ace05317b9681533d736d6f17` |
| [父任务核验的账单观察记录](signing-native-approval/billing-evidence.json) | `053ec15d234d205c313c5f941ac1142bca540ddecae8b0a1d1304ce1b200276e` |
| [仅注册用的禁用工作流](https://github.com/justintanghx/CostFlow/blob/005cd9854ba60a2eabb271c9827b0c85f5002e0e/.github/workflows/cloud-signing-native-rehearsal.yml) | `7b024e6656be9448df036600418a3877dd4ad41b10d9fff9b2c22537410b418c` |

精确启用候选提交：
[`9af8c1a0dad19d72788fd81b5b22f6b2e0235c0c`](https://github.com/justintanghx/CostFlow/commit/9af8c1a0dad19d72788fd81b5b22f6b2e0235c0c)，
tree `f255b49fffbe3ca94a98c5c6931c6c2f7f3693fc`，普通准备分支
`prep/signing-native-activation-packet`。该提交的实际工作流/审批路径与上表
附件逐字节一致；工作流唯一允许的 ref 是 `cloud/signing-native-ownership-activation`，
因此准备分支不满足分配 runner 的条件。没有创建这个允许执行的 ref。

**拟授权范围：**仅一次标准 GitHub 托管的临时 `windows-2025` 作业
`native_ownership_rehearsal`，最长 **15 分钟**；先运行现有 33 项模拟测试，
再测试进程内句柄和指定的持久化测试对象。生成一个无名称的临时 RSA 2048
密钥，并自签两个有效期一小时的合成测试叶证书。仅使用 Microsoft Software
Key Storage Provider、CurrentUser/My；同时最多两个命名密钥、两个 My 叶证书。

| 临时命名密钥 | 临时叶证书主题 |
| --- | --- |
| `CostFlowPrepared-Native-Owned-7f5708ba` | `CN=CostFlow Native Owned TEST ONLY` |
| `CostFlowPrepared-Native-Collision-7f5708ba` | `CN=CostFlow Native Collision TEST ONLY` |

名称、主题或计划证书已存在则停止，绝不删除已有对象。只通过成功创建时
保留的句柄清理，并核验删除返回值、对象消失及原有 My 公开证书集合未改变。
私钥 blob 只在内存中；正常退出时清零。创建、删除、回读或停止状态不确定
即不通过。仅验证可确认终止的 PowerShell Stop；进程被强杀、作业超时或
runner 突然消失不能证明清理。停止未确认时不并发清零、释放共享输入或删键，
记录清理未验证。结果不能作为真实签名私钥托管、CA 信任、时间戳、安装、
SmartScreen 或发布晋级的资格证明。本范围不含真实私钥、机器键、Root/
TrustedPublisher、私钥文件、产品签名、凭据或持久访问变更。

**零新增费用门槛：**上限是 **$0**。父任务于 `2026-10-03T04:14:02Z`
从登录后的 GitHub UI 核验：分钟使用 `270.7/2000`，账单显示存储
`0/0.5 GB`，Actions billable `$0`，账户 Actions 预算 `$0`、spent `$0`、
`stop_usage=true`。附件保存原始 JSON 和末尾换行，哈希与父任务给定值一致。
这是观察记录，报表可能滞后，不是费用保证；离线校验器只验证哈希绑定，
不认证 GitHub UI。执行时核对该观察仍适用，禁止额外/更大 runner、重跑、
缓存和 artifact 上传；账户 $0 停付须保持有效。额度不足或停付条件不满足
即停止，不修改账单设置。GitHub 的共享额度和预算规则见
[Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
及 [Budgets](https://docs.github.com/en/billing/concepts/budgets-and-alerts)。

**一次性行动审批范围：**批准上表精确字节和下述完整候选提交仅用于上述
合成作业；在批准前只保存于普通准备分支。批准后，将候选提交绑定到唯一
`cloud/signing-native-ownership-activation` ref（若已存在先停止，不强制覆盖），以候选完整 SHA 作为
`approved_workflow_sha`，由 `justintanghx` 手动 dispatch 一次、attempt 1。
若默认分支尚未注册手动工作流，只注册上表精确禁用文件，提交须含 `[skip ci]`，
不更改其他文件或触发其他 CI；集成方负责该操作的权限与精确提交回读。无需新 secrets、
凭据、仓库、app 权限或收费服务。完整候选字节已准备，无需再补费用字段或
改启用位；真正的 ref/注册/dispatch 操作仍待 owner 行动时批准。任何字节、
候选 SHA、运行次数、环境或费用条件变化须重新审阅；不自动重试或放宽范围。
此包尚未创建激活 ref、注册或触发 CI。真实私钥交接、Secrets、专用签名仓库
和 app 排除属于后续独立托管范围，本次合成资格测试不需要它们。
最终包已独立核验：原始账单字节、两个候选文件和四个测试源码哈希一致，
候选普通分支 ref 在分配 runner 前被拒绝。纯读审批一致性通过仍明确返回
执行、原生验证、签名和发布资格为 false；本轮没有运行原生密码学或 CI。

The next bounded proposal starts from integration `7f5708ba9e7c5372083f36593ae9f047f0272492`,
tree `ce813c4d76e6f1023913b7bbc4cb1d90c396601c`. The unchanged production
ownership C# is extracted by `Invoke-SigningNativeRehearsal.ps1`; the existing
33-case fake suite remains separate. `cloud-signing-native-rehearsal.yml` adds
one **disabled** manual job, `native_ownership_rehearsal`, on standard ephemeral
GitHub-hosted `windows-2025`, capped at **15 minutes**. Approval JSON is disabled,
all pins blank, no secrets, uploads or local-PC route. A future activation commit
must bind the frozen probe commit/tree, four executable source SHA-256s, approval
file SHA-256 and separately approved workflow SHA. Owner approval also requires
current $0 quota/hard-stop evidence; its hash reference is not authenticated by
the offline checker. Preparation/merge alone authorizes no run.

Exact future object scope is already chosen: Microsoft Software Key Storage
Provider, CurrentUser/My, RSA 2048, containers
`CostFlowPrepared-Native-Owned-7f5708ba` and
`CostFlowPrepared-Native-Collision-7f5708ba`, leaves
`CN=CostFlow Native Owned TEST ONLY` and
`CN=CostFlow Native Collision TEST ONLY`, one-hour validity, at most two named
keys/two My leaves at once. Approval explicitly includes generating one unnamed
process-local ephemeral key and self-signing those two synthetic leaves, then
the memory-store phase and bounded persisted import/collision/policy/finalize/
graceful PowerShell Stop cases. No real key, machine key, Root/TrustedPublisher,
private-blob file, artifact signing, installation or public release is included.
Preexisting names or subjects block the probe without removal; planned public
thumbprints are checked before persisted mutation. Cleanup uses successful
creation handles only, never lookup deletion; readback confirms exact provider,
key/leaf association, successful consuming deletes, absence and preservation of
preexisting public My entries. Unknown creation, stop, deletion or readback
fails acceptance. Abrupt runner loss/timeout cleanup remains unproved. A native
pass would qualify only this synthetic ownership rehearsal, not real custody,
native CA trust, signing/timestamps, installation, SmartScreen or promotion.
CurrentUser/My must already be available; an absent store fails without extending
the approved object scope. If pipeline termination is unconfirmed, shared
native inputs/store are left untouched and cleanup is explicitly unverified.
Offline validation passed **503 tests**, with four native Windows skips and the
same known pre-existing quality-lane assertion deselection described below;
JUnit is `/tmp/costflow-signing-native-final.xml`. This includes the retained
33 fake ownership cases, six executions of the actual cleanup blocks against
PowerShell doubles, strict approval/source-hash/context tests and parser/C#
compiler-only checks. Python 3.13.7, Ruff, generated-doc consistency, all seven
lock hashes and both primary/saved-checkout cleanliness were verified. No
native constructor/method, key/certificate creation, signing or CI ran here.

Tests use clearly labelled synthetic bytes, not release artifacts or native
signatures. Saved Python 3.13.7 ran the preflight, existing unsigned-packaging and
cloud-dev contract suites: **132 passed, 1 skipped** (real Windows DPAPI on Linux).
The independent reviewer reran the **61 initial preflight tests**, all passed, and
reviewed the handoff. This continuation adds synthetic approval/provenance,
current-source/pass/raw-Gate, timestamp-attempt and cleanup/publication tests;
the independent focused rerun passed **227 tests**. Broader focused validation
passed **340 tests**, with four native Windows-only skips and one deselection:
`test_quality_lane_contract_is_shared_by_local_and_ci` has a pre-existing
assertion mismatch with `gate_* and not performance_experiment`; the lane
implementation is byte-identical to d9098f39 and this work did not alter that
behavior or assertion. Final JUnit is `/tmp/costflow-prepared-signing-final.xml`.
PowerShell 7.5.4 parser-only checks covered the two scripts and fourteen public
workflow blocks; independent embedded-C# compilation also passed on Linux;
no helper/native method was invoked. The public portable parser archive matched
Microsoft's release SHA256 `1fd7983fe56ca9e6233f126925edb24bf6b6b33e356b69996d925c4db94e2fef`.
Neither parsing nor compilation proves Windows provider/timestamp behavior.
Ruff, compilation, generated documentation consistency,
and seven input/lock byte hashes passed; saved e7a82530 remains clean. Local JUnit
and portable parser output are ordinary evidence with seven-day retention under
the existing lifecycle rules. The completion response records
the immutable preparation commit/tree and remote readback. No full product/native Windows Gate was
run here; zero-spend CI, real key cleanup, native signing/timestamps/trust, final
packaging and promotion rehearsals remain blocked until the exact approvals above.

Only the ordinary preparation branch may be published, after checking current
push filters. Do not create a PR (it triggers CI), move main/integration, create a
tag/release or dispatch a workflow. Preserve worktree evidence; archive/retire the
task worktree after the handoff is accepted under the existing lifecycle contract.

The cleanup-ownership repair starts from integration commit
`8c296aa699e68384e45be5f5a99565cf4d70fe4e`, tree
`b1a4141c4af525e80518a174f305d9cee585b6ec`, following its status finding at
`docs/CLOUD_FULL_PLAN_STATUS.md:1196`. Offline tests compile and execute the
production C# owner against injected fake APIs. They cover collision/error
outputs, uncertain partial mutation, export-policy/finalize failure, store-add
failure, identity/readback failure, deletion errors, repeated cleanup, abrupt
termination without cleanup, actual PowerShell pipeline Stop after import/add,
and existing-file preservation. No native API, private material, certificate or
signing tool is invoked by these tests. Independent focused validation passed
**267 tests**, including **33 ownership/file cases**. Broader offline validation
passed **443 tests**, with the same four Windows-only skips and the known
pre-existing quality-lane assertion deselection above; JUnit is
`/tmp/costflow-signing-cleanup-final.xml` (ordinary seven-day evidence).
Ruff, Python syntax, PowerShell AST/C# compilation, generated-doc consistency,
all seven locked input hashes and saved-checkout cleanliness passed. The native pre-activation blocker remains
until the owner separately authorizes and accepts Windows rehearsal on the exact
repaired implementation; Linux fake-API checks cannot qualify real CNG/store
behavior, secure custody or trust. Both workflow gates and all approval/policy
activation flags remain disabled. Integration/status owners must use the final
repair commit/tree and validation readback, not the earlier implementation SHA.
The API contracts are documented by Microsoft:
[no-overwrite key import](https://learn.microsoft.com/en-us/windows/win32/api/ncrypt/nf-ncrypt-ncryptimportkey),
[key-handle deletion](https://learn.microsoft.com/en-us/windows/win32/api/ncrypt/nf-ncrypt-ncryptdeletekey),
[new-only certificate add](https://learn.microsoft.com/en-us/windows/win32/api/wincrypt/nf-wincrypt-certaddcertificatecontexttostore),
and [consuming certificate-context deletion](https://learn.microsoft.com/en-us/windows/win32/api/wincrypt/nf-wincrypt-certdeletecertificatefromstore).
