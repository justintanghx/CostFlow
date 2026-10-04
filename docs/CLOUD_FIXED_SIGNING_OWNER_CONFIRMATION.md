# One owner confirmation: fixed entry setup, custody and conditional acceptance

This single checklist is a proposal for the parent to combine with C's next real
batch. It is not current authorization. Recovery prepared source only; Signing
was not accessed. Checked-in workflow/policy/authority remain disabled.

## Known state to carry into the confirmation

- C diagnostic code 04618b7ea79dd23f7d7e8602a3bd9e17c3187325, tree
  6abc194937b65be8def157292f5686665e6c8a33, carrier
  8f8a07acc62dd9bf2192a7a51b7b498b6d7c202e is reused byte-for-byte for the
  prepared signer and safe diagnostic module. Its reported code tests/review
  do not qualify native signing.
- Real run 37183301604 attempt 1 failed at private-validation in 157 seconds,
  zero artifacts; exact rejection unknown. No password diagnosis is inferred.
- Closeout tool-confirmed deletion/absence of COSTFLOW_SIGNING_LEAF_PFX_B64,
  COSTFLOW_SIGNING_LEAF_PFX_PASSWORD and COSTFLOW_BUILD_READ_TOKEN. Owner reported
  CostFlow-Signing-Read revoked at 2026-10-04 07:10 UTC. Recovery did not query
  Signing to reverify. Old token and deleted secrets are not reusable setup.
- Artifact 11285802911 is consumed and statically retired. First acceptance needs
  exactly two named fresh artifacts and approved producer/source snapshots.

## Exact owner decisions, once

| Decision | Scope and custody to approve |
| --- | --- |
| Install/protect reviewed entry | Exact final published CostFlow source commit/tree and minimal closure; fixed workflow discoverable on Signing default branch; protected immutable refs/tags/costflow-signing-fixed-v1 at reviewed installation commit; no rewrite of existing refs/tags/receipts |
| New controller PAT | Fine-grained, Signing only, Actions:write + automatic Metadata:read; Recovery Network secret restricted to api.github.com; 90 days from creation, owner rotation/revocation; no Contents/Secrets/Variables/Administration write |
| New source reader PAT | Fine-grained, CostFlow only, Contents:read + Actions:read + automatic Metadata:read; Signing secret COSTFLOW_FIXED_SOURCE_READ_TOKEN; 90 days; fixed code checkouts and producer/artifact reads/downloads; never stored in Recovery |
| Reprovision owner-held leaf PFX/password | Signing secrets COSTFLOW_SIGNING_LEAF_PFX_B64 and COSTFLOW_SIGNING_LEAF_PFX_PASSWORD; explicitly approve persistent internal-use custody until owner revocation/replacement and expiry/rotation review; original 4540-byte PFX SHA-256 1aba17552ac6b47c8e141e95ca2f07f2038ef426804b1bd2df70aaa6b0aa9f69; private values only through owner trusted secure path |
| Public authority, resources and conditional advancement | Initial acceptance-only packet for exactly two fresh artifact IDs; eight explicit permissions/owner-client attestations; hosted native plan below; one windows-2025 job/attempt, 30 min/60 weighted min, current free capacity and aggregate frequency, USD 0/Stop controls; advance public packet to standing only after all reviewed criteria pass on unchanged entry |

Actions:write is repository-wide: it also allows other Actions operations such as
rerun, cancel, delete and enable/disable workflows. It cannot be scoped to one
workflow. Host restriction does not narrow endpoint powers. Owner reviews other
Signing workflows, writers/trusted clients and accepts cancellation/history-loss
risk; this is owner-trusted-client custody, not proven owner-exclusive/HSM custody.
[Actions permissions](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event),
[run operations](https://docs.github.com/en/rest/actions/workflow-runs).
The ephemeral Signing job token remains Contents:read + Actions:read.

Owner's separate installation client/UI needs Contents:write + Workflows:write
for Git/workflow installation, Secrets:write, Variables:write and appropriate
owner/ruleset administration for tag protection. Controller never receives these
powers. [Workflow file writes](https://docs.github.com/en/rest/repos/contents#create-or-update-file-contents),
[Git refs](https://docs.github.com/en/rest/git/refs#create-a-reference),
[secrets](https://docs.github.com/en/rest/actions/secrets#create-or-update-a-repository-secret),
[variables](https://docs.github.com/en/rest/actions/variables#create-a-repository-variable).
Do not run the old Publish-CostFlowSigningLaunch.ps1 as the controller: it writes
main and activation refs. No private values belong in chat/Git/logs/artifacts.

Minimal closure: new scripts/cloud_fixed_signing* data/code, metadata reader,
scripts/fixed_signing_runtime/, shared scripts/release_signing_preflight.py,
cloud_signing_trust.py, cloud_windows_signature.py, three public Root C# helpers,
public/costflow_ca.cer, costflow/__init__.py, costflow/services/__init__.py and
costflow/services/package_content.py plus required LF attributes and fixed
workflow. The local isolated closure import check resolves actual imports.
Install only under this separately approved setup operation; source stays disabled.
CODE is literal C046; INTAKE is literal d32fc2f3047186a798e19dd55917cd991d84b211.
Workflow/code/ref/URL/commands are never input fields. New product/producer
allowlists outside a frozen version require another reviewed immutable version.

Owner variables COSTFLOW_FIXED_WORKFLOW_SHA, COSTFLOW_FIXED_AUTHORITY_JSON and
COSTFLOW_FIXED_AUTHORITY_SHA256 bind the public packet outside the commit it
identifies. Initial execution_scope is acceptance-only, exactly two distinct
artifact IDs, empty accepted receipt/implementation. The
native_rehearsal_authorization_sha256 identifies bounded permission, not a pass.
Actual native readiness remains false. After reviewed acceptance, owner may
advance only the packet to standing, artifacts=[], acceptance-summary SHA-256
and the same frozen entry commit/tree. No automatic advancement/tag rewrite.

## First native acceptance, bundled with C's approved batch

1. Negative requests stop before PFX: malformed IDs/hashes, bad code/ref/actor/
   attempt/fork/provenance, retired/used artifacts, bad archive/source/SDK/authority.
2. First fresh artifact signs only root CostFlow.exe; complete non-target
   inventory unchanged; native Authenticode/CMS/PE and RFC3161 signature/imprint/
   time/TSA-online checks pass with exact leaf/public CA. Require native codes,
   owned key/certificate/Root deletion, absence/baseline/store close and stopped
   importer/observer with positive supervisor. No candidate app/script/installer.
3. Second distinct artifact uses the same unchanged entry. Repeated artifact,
   changed hash, rerun and failed/cancelled artifact stop before private mutation.
4. Fixed first rejection, independent cleanup failures and Root receipt before
   override remain visible through the <=32 KiB allowlisted diagnostic ZIP.
   No private/raw errors/candidate bytes; failure/unknown cleanup blocks signed
   upload and replay. Forced termination is not assumed clean.
5. Exact API 2026-03-10 response run ID, final status and downloaded payload hashes
   bind delivery to the request. Uncertain POST response requires readback, no retry.

Complete retained history is checked before download, Root mutation and upload,
fails closed at 1000 runs and cannot resist an Actions writer deleting records.
One global concurrency group does not guarantee provider queue order. Raw input
cap 249561088 bytes, unpacked 1 GiB/10007 members, signed upload <=240 MiB with
receipt headroom, one-day retention; these limits do not prove account-wide
budget. No broker/database/ledger or paid continuation is added.

Publisher revocation remains not-checked; TSA remains online. Native route
qualification, public release/SmartScreen, product acceptance, abrupt cleanup,
installation/upgrade, host/server/backup/deploy remain pending/separate. This
confirmation adds no authority to modify current main/activation refs, grants,
releases or servers outside the separately named future setup operation.
