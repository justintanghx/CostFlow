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

**Next owner handoff:** privately identify the existing encrypted leaf backup,
confirm exportability, and name the intended existing secure vault/destination.
No key/password is requested. The implementation team prepares the manifest,
workflow/tool pins, spend evidence, exact cleanup list and approval record;
the owner approves concrete actions and does not design technical fields.

## Existing identity and the remaining blockers

Reuse the existing leaf key only after the owner arranges a secure handoff.
The supplied historical 2.4.6 ordinary Setup/full-package signature evidence
identifies CN `CostFlow Code Signing`, issuer `CostFlow Internal CA`, thumbprint
`91BBE2E6D18AB05DBF80BC02DDE18C358D58E896`, leaf DER SHA-256
`7b250c5ba84981a81d2077fb3a5392be0d6610903c3e7bf6557e34e426b3e19e`,
validity 2026–2036, and public root SHA-256
`5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9`.
These facts are inherited verified evidence, not checks rerun in this task.
Neither a private key nor cloud custody has been proved. A public certificate
cannot recover its private key. The CA private key is unnecessary; do not export it.
Do not generate a replacement identity or invoke `gen_signing_cert.ps1`.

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
platform, and exact Python/PyInstaller/vpk/Inno Setup versions. `source_archive`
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

The smallest initial owner input is **metadata only**: the private locator of the
existing encrypted leaf-key backup, whether that existing key is exportable, and
the intended approved secure vault/destination. Record the locator through the
owner's secure channel. Do not request a password/key in chat, upload/export it
for this preparation, search secret stores, or touch unrelated CodexRecovery
Tencent secrets. If the leaf key cannot be recovered/exported into the chosen
existing cloud facility, signing stays blocked; there is no automatic paid service,
new certificate, or MSIX distribution change.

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
   access and must also be pinned/reviewed. The current `release.ps1` builds and
   signs together; it must be adapted within its existing path before cloud use,
   not invoked as though the new verifier separated it. Its `-DryRun` still signs.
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
If separately approved, proposed names are `COSTFLOW_SIGNING_LEAF_PFX_B64` and
`COSTFLOW_SIGNING_LEAF_PFX_PASSWORD`, supplied separately by the owner through
secure tools only. The password-encrypted PFX and base64 are not an HSM: workflow
code and repository writers can extract the key/password. Job `if` checks and
owner dispatch are process controls that writers can edit, not access isolation.
GitHub also warns that transformed secrets may evade log redaction. The team
prepares the repository write-access assessment and concrete custody plan;
the owner accepts the stated exposure risk at setup time.
[GitHub secure use](https://docs.github.com/en/actions/reference/security/secure-use).

No environment-secrets/reviewer gate is assumed: GitHub Free/private does not
provide it. No plan upgrade or paid protection feature is required by this
preparation. [GitHub environment availability](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments).
An owner-only dedicated private signing repository could reduce writer exposure;
it is only a proposal needing exact repository/access/setup approval, never an
instruction to create one here.

A future signing workflow must be owner-dispatched from an approved immutable
workflow/ref, same repository, attempt 1, serialized, with fresh runner and
`contents: read`, `actions: read` only. No `environment`, OIDC/write token, PR,
`pull_request_target`, `workflow_run`, push, tag, scheduled or reusable caller
trigger may expose the key. Owner identity/ref checks occur before secret use;
candidate bytes are parsed but never executed. Keep unsigned build, signing, and
promotion as separate authorities. Pass expressions through validated environment
inputs rather than interpolating shell code; no candidate checkout can supply a
signing script. All actions must use verified full commit SHAs. Existing inspected
pins are checkout `d23441a48e516b6c34aea4fa41551a30e30af803`, setup-python
`ece7cb06caefa5fff74198d8649806c4678c61a1`, upload-artifact
`b7c566a772e6b6bfb58ed0dc250532a479d7789f`; any added download/other action needs
its own verified pin. Upload only reviewed public manifests/receipts and exact
signed assets after cleanup. No secret references or live signing workflow were
added by this task.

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

Tests use clearly labelled synthetic bytes, not release artifacts or native
signatures. Saved Python 3.13.7 ran the preflight, existing unsigned-packaging and
cloud-dev contract suites: **132 passed, 1 skipped** (real Windows DPAPI on Linux).
The independent reviewer reran the **61 new preflight tests**, all passed, and
reviewed the handoff. Ruff, compilation, generated documentation consistency,
and seven input/lock byte hashes passed; saved e7a82530 remains clean. Local JUnit
is `/tmp/costflow-signing-preparation-focused.xml` (ordinary evidence, seven-day
retention under the existing lifecycle rules). The completion response records
the immutable preparation commit/tree and remote readback. No full product/native Windows Gate was
run here; zero-spend CI, real key cleanup, native signing/timestamps/trust, final
packaging and promotion rehearsals remain blocked until the exact approvals above.

Only the ordinary preparation branch may be published, after checking current
push filters. Do not create a PR (it triggers CI), move main/integration, create a
tag/release or dispatch a workflow. Preserve worktree evidence; archive/retire the
task worktree after the handoff is accepted under the existing lifecycle contract.
