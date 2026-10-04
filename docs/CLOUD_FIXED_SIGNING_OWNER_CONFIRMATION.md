# Approved owner scope: fixed entry setup, custody and conditional acceptance

The owner approved this complete scope in the latest parent-thread confirmation,
with both PATs changed from the proposed 90 days to **No expiration**. Approval
covers fixed-entry installation, persistent PFX/password custody and the bounded
acceptance batch; it does not qualify native signing or supply private values.
Owner creates and enters all private values in secure interfaces. Recovery has
prepared source only and has not accessed Signing or changed app scope.
Checked-in workflow/policy/authority remain disabled pending installation/bindings.

## Known state to carry into the confirmation

- C repaired core 9aaa38c36c8f8d01fb904815fc9856820a92df85, tree
  48498dd37d1693705ce98e926f1f1a910ac89066, carrier
  d84d883fdd4c042e2df57294b48ec950c60a4f6b supplies fixed native signing logic and byte-identical safe diagnostics;
  the prepared helper changes only its literal derived-policy path bootstrap. Its reported code tests/review
  do not qualify native signing.
- Real run 37183301604 attempt 1 failed at private-validation in 157 seconds,
  zero artifacts; exact rejection unknown. No password diagnosis is inferred.
- Closeout tool-confirmed deletion/absence of COSTFLOW_SIGNING_LEAF_PFX_B64,
  COSTFLOW_SIGNING_LEAF_PFX_PASSWORD and COSTFLOW_BUILD_READ_TOKEN. Owner reported
  CostFlow-Signing-Read revoked at 2026-10-04 07:10 UTC. Recovery did not query
  Signing to reverify. Old token and deleted secrets are not reusable setup.
- Old run37183301604 stays preserved and is not rerun. A newly approved owner
  batch may reuse valid original artifact11285802911; first acceptance needs one
  package real signing plus same-batch duplicate rejection, not two fresh builds.

## Approved settings, once

| Setting | Approved scope and custody |
| --- | --- |
| Install/protect reviewed entry | Exact final published CostFlow source commit/tree and generated minimal closure; fixed workflow discoverable on Signing default branch; owner-only code-write boundary and immutable refs/tags/costflow-signing-fixed-v1 at reviewed installation commit, without a new paid plan; no rewrite of existing refs/tags/receipts |
| New controller PAT | Fine-grained, Signing only, Actions:write + automatic Metadata:read; Recovery Network secret COSTFLOW_FIXED_SIGNING_ACTIONS_TOKEN restricted to api.github.com; No expiration, owner revocation/replacement retained; no Contents/Secrets/Variables/Administration write |
| New source reader PAT | Fine-grained, CostFlow only, Contents:read + Actions:read + automatic Metadata:read; Signing secret COSTFLOW_FIXED_SOURCE_READ_TOKEN; No expiration, owner revocation/replacement retained; fixed code checkouts and producer/artifact reads/downloads; never stored in Recovery |
| Reprovision owner-held leaf PFX/password | Signing secrets COSTFLOW_SIGNING_LEAF_PFX_B64 and COSTFLOW_SIGNING_LEAF_PFX_PASSWORD; approved persistent internal-use custody until owner revocation/replacement; original 4540-byte PFX SHA-256 1aba17552ac6b47c8e141e95ca2f07f2038ef426804b1bd2df70aaa6b0aa9f69; private values only through owner trusted secure path |
| Public authority, resources and conditional advancement | Initial acceptance-only packet for one approved artifact ID and a canonical64hex owner authorization batch; eight explicit permissions/owner-client attestations; total 35 standard Windows minutes for one signing plus duplicate rejection: one signing job/attempt <=30 min, duplicate probe <=5 min; current free capacity and aggregate frequency, USD 0/Stop controls; advance public packet to standing only after all reviewed criteria pass on unchanged entry |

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
owner configuration permissions. Existing owner-only code-write controls are
the baseline; private-repository paid rulesets are not required or purchased.
Controller never receives these powers.
[Workflow file writes](https://docs.github.com/en/rest/repos/contents#create-or-update-file-contents),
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
The received approval covers the named setup operation; this source stays disabled.
CODE is literal C9aaa; INTAKE is literal d32fc2f3047186a798e19dd55917cd991d84b211.
Workflow/code/ref/URL/commands are never input fields. New product sources use producer/required-CI policy and derived source data;
producer/CI definition changes and signing code changes require review/setup.
Before enabling, verify and read back the frozen recommendations under the
received approval, using the actual successful
producer/required-CI workflow byte hashes, branches/events/actors and three
required job names in [source defaults](CLOUD_FIXED_SIGNING_SOURCE_DEFAULTS.md).
The original v5 producer is not a generic producer installation; recommendations
stay disabled and grant nothing. The deterministic offline generator and exact
manual settings are in [owner setup](CLOUD_FIXED_SIGNING_INSTALLATION.md).

Owner variables COSTFLOW_FIXED_WORKFLOW_SHA, COSTFLOW_FIXED_AUTHORITY_JSON and
COSTFLOW_FIXED_AUTHORITY_SHA256 and COSTFLOW_FIXED_AUTHORIZATION_BATCH bind the public packet outside the commit it
identifies. Initial execution_scope is acceptance-only, exactly one
approved artifact ID, empty accepted receipt/implementation. The
native_rehearsal_authorization_sha256 identifies bounded permission, not a pass.
Actual native readiness remains false. After reviewed acceptance, owner may
advance only the packet to standing, artifacts=[], acceptance-summary SHA-256
and the same frozen entry commit/tree. No automatic advancement/tag rewrite.

## First native acceptance, bundled with C's approved batch

The 35-minute total includes one <=30-minute signing run and a <=5-minute duplicate
probe. The current workflow alone only enforces 30 minutes per run. Before any
future dispatch, the approved controller must enforce the total and
duplicate deadline with cancellation/readback; the offline package cannot enforce
them. Cancellation is not positive native cleanup and cannot qualify standing.

1. Negative requests stop before PFX: malformed IDs/hashes, bad code/ref/actor/
   attempt/fork/provenance, same-batch used artifacts, bad archive/source/SDK/authority.
2. The approved package signs only root CostFlow.exe; complete non-target
   inventory unchanged; native Authenticode/CMS/PE and RFC3161 signature/imprint/
   time/TSA-online checks pass with exact leaf/public CA. Require native codes,
   owned key/certificate/Root deletion, absence/baseline/store close and stopped
   importer/observer with positive supervisor. No candidate app/script/installer.
3. Same batch plus artifact rejects another dispatch, changed hash or rerun before
   private mutation. Earlier failure/cancellation consumes that pair; a newly
   approved batch can reuse the same valid package without rerunning old runs.
4. Fixed first rejection, independent cleanup failures and Root receipt before
   override remain visible through the <=32 KiB allowlisted diagnostic ZIP.
   No private/raw errors/candidate bytes; failure/unknown cleanup blocks signed
   upload and replay. Forced termination is not assumed clean.
5. Exact API 2026-03-10 response run ID, final status and downloaded payload hashes
   bind delivery to the request. Uncertain POST response requires readback, no retry.

The original package exception is bounded to the exact original artifact/build/raw
hash/source/tree/producer and original workflow byte hash in source_contract.py.
It has no historical source CI and is only explicit one-package owner acceptance.
It never qualifies standing or other source; future sources require actual CI.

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

The trusted core now includes C source9aaa38c36c8f8d01fb904815fc9856820a92df85,
tree48498dd37d1693705ce98e926f1f1a910ac89066, closeoutd84d883fdd4c042e2df57294b48ec950c60a4f6b.
It corrects the pinned leaf's absent BasicConstraints with the reviewed non-CA
DigitalSignature/no-KeyCertSign checks; identity/EKU/chain/root and private
ownership/cleanup remain fixed. This deterministic conflict does not establish
the previous run's first rejection or prove the real password. The same-format
RAM-only six-positive profile matrix runs as a secret-free preflight in the same
future signing job, before source reader/PFX secrets are loaded. Its public DER
and format parser are pinned fixtures; no real PFX, store mutation, named key,
PE signing or network request occurs in that preflight. Linux synthetic evidence
does not qualify Windows RSACng or real native signing. No extra CI job is added.
