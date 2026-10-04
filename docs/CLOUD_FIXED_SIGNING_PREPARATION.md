# Fixed internal signing entry: disabled source preparation

This preparation implements owner-batch duplicate prevention and dynamic product
source data. Workflow, policy and authority remain disabled. No Signing repository
was accessed, no permission/credential was created, and no native signing was run.
Main, saved e7 checkout/runtime, integration refs and canonical documents are preserved.

## Fixed execution and variable product data

The six dispatch strings are build_run_id, artifact_id, source_commit,
artifact_sha256, manifest_sha256 and inventory_sha256. IDs are canonical positive
signed64 decimal; source is lowercase40hex; hashes lowercase64hex. They cannot
select signing code, workflow/ref, repository, URL, command, target or private key.
The signer reference remains C source9aaa38c36c8f8d01fb904815fc9856820a92df85 /
48498dd37d1693705ce98e926f1f1a910ac89066; intake reference remains
d32fc2f3047186a798e19dd55917cd991d84b211 /
5fab76fd24a9e5c7946c7515a20f1f27735dfb8a. Only root CostFlow.exe is signed.

The fixed source reader fetches immutable source Git commit/tree and five files
(.python-version, costflow/__init__.py, requirements/cloud-locks.json,
CostFlow.spec, scripts/cloud_dev.py), producer workflow bytes, and required CI
runs/jobs. Closed projected Git records validate size, canonical base64 and Git
blob SHA1. Producer and CI definitions must match owner-reviewed SHA256 of their
actual decoded bytes, allowed branch/event/actor and non-fork source repository.
Producer head and required CI head must equal source_commit; completed first
attempts and each required successful job are mandatory. The reader uses the
latest workflow run at that source, never an older success in place of a newer
failure. CI jobs are read completely, with stable bounded totals. A proof is
bounded to4MiB; source file sizes and all archive sizes are also bounded.

Only source commit/tree/version/Python/lock and recipe hashes are derived from
these authenticated data. The per-request native profile changes only its source
and recipe_sha256 sections; all native signing, target, trust and cleanup fields
come from the immutable base profile. The fixed literal runner path is
costflow-fixed-api/request-policy.json, rederived and checked before native input,
approval, readback and publication. Publication re-fetches source/producer/CI
proof and history. Archive identity, full inventory, source ZIP comment, recipes,
lock and version must match that derived profile. Candidate scripts, application,
installer and recipes are never executed by the signer.

A future product commit with the same trusted producer/CI definitions does not
need a new signing implementation or per-commit allowlist. Changing those trusted
definitions, signing code or native authority requires review and owner setup.
The disabled policy now recommends byte pins from actual successful producer
37156911118 and CI 34635169952, with the three existing CI jobs. See
[source defaults](CLOUD_FIXED_SIGNING_SOURCE_DEFAULTS.md). The pinned v5 producer
is the original artifact basis; a generic producer is still a separate preparation
item. These public recommendations grant no execution authority. This branch
does not install a producer or enable CI; the v5 one-time producer stays unchanged.

## Owner batch and first native acceptance

Owner-managed authority.authorization_batch and
COSTFLOW_FIXED_AUTHORIZATION_BATCH are the same canonical64hex opaque batch ID.
It is not a dispatch input. The run title binds batch plus artifact. Complete
retained fixed-workflow history must contain precisely the current first attempt
for that pair; prior success, failure or cancellation consumes that pair. Hash
changes and rerun attempts cannot bypass it. A separately approved owner batch
may reuse the same unexpired artifact. Old run37183301604 is preserved and never
rerun. There is no permanent retired-artifact list and no two-fresh-build rule.

First acceptance-only authority lists exactly one approved artifact and no
claimed accepted receipt. Native acceptance is one real package signing with
positive signature/readback/key/certificate/Root cleanup plus same-batch duplicate
rejection before PFX/Root mutation. Standing authority then requires an accepted
receipt for the unchanged installed implementation. A new owner authorization
batch is a real renewed approval, not an automatic retry after uncertainty.

Original artifact11285802911 can be explicitly approved for acceptance reuse
while valid. Its exact build37156911118, raw SHA256
05a78616430b876c7d94528705d18a95a352dce34d5e7d2142845aa9657775d0,
source550d14fbfb4d90867b66c639fff75237c456020d /
836b8ae9d03b987b198cbaef4976bde835dd3bcf and producer09d0102fc618858f22056721b1a2ae3ac2055b41
are separately pinned. Original producer definition SHA256 is
afbd27d27164aa5ad8db72907009301f6cc533f0c17b480eab8787fb944426a7.
Source550 has zero historical source CI runs; this explicit one-package owner
acceptance exception checks original Git/source/native pins and reports
legacy-original-acceptance. It never claims CI success and cannot authorize
standing or other source requests. Future generic requests always require CI.

## Native preservation, custody and limits

C's safe private diagnostics are byte-identical. The prepared signer has only
one policy-path bootstrap change; Root wrapper uses the same derived profile.
Private signing, owned key/certificate handles, Root DER/ownership, targeted Yes,
Windows protection, timestamp and positive cleanup logic remain fixed. The base
native profile is still byte-identical to C. Core readiness remains native-pending
with all three actual native flags false. Existing native run37183301604 failed
private-validation in157seconds with zero artifacts and unknown exact cause.
Code tests and synthetic observations do not qualify native signing.

PFX/password would enter only one future native step; inherited private env is
cleared before Python/observer children. Source and history credentials are
separate read-only readers, cleared before pure checks. Full raw ZIP and payload
path/type/collision/CRC/hash/unsigned PE/SDK checks precede private use. Publication
requires unchanged non-target bytes, actual signed PE/CMS/RFC3161 verification,
clean allowlisted private diagnostic, positive native/Root receipt and stopped
importer/observer supervisor. Failure/uncertain cleanup blocks signed upload.
Failure evidence is an allowlisted32KiB ZIP, never raw private errors.

Limits remain one windows-2025 job/attempt,30minutes/60weighted minutes,
249561088raw bytes,1GiB/10007unpacked members, bounded240MiB signed upload with
receipt headroom,1day retention and incrementalUSD0. Complete retained history
fails closed above1000runs. Actions:write permits deletion/rerun/cancellation and
other workflows; retained history is not a deletion-resistant ledger. Global
concurrency has cancel-in-progress:false; it does not prove provider queue order
or abrupt termination cleanup. No broker/server/database/release/deploy is added.

Deleted prior Signing secrets and owner-reported revoked old reader PAT cannot
provide ongoing custody. Exact setup and permission decisions are in
[CLOUD_FIXED_SIGNING_OWNER_CONFIRMATION.md](CLOUD_FIXED_SIGNING_OWNER_CONFIRMATION.md).
Independent review and evidence scope are in
[CLOUD_FIXED_SIGNING_REVIEW.md](CLOUD_FIXED_SIGNING_REVIEW.md).
Two future source samples and two archived Git byte samples prove the offline
data path; their synthetic producer/CI observations do not assert real CI/native
passes. Actual installation/custody, producer policy configuration and Windows
native acceptance remain pending. This is source preparation, not full-chain
qualification.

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
