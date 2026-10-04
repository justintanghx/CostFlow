# Independent generic producer and CI implementation

Owner C can implement this work independently of fixed-entry installation and
the 35-minute native acceptance. This is a code handoff, not activation authority.
Keep new workflows/policies disabled and preserve existing integration refs,
main, old producer runs/artifacts and all fixed native signing code.

## 1. A new producer namespace

Create a reviewed generic unsigned producer alongside the disabled v5 producer.
The current v5 workflow pins a source snapshot and requires a fresh owner-created
activation branch; merely enabling it will not support arbitrary future work.
The new producer must bind the requested **current product commit/tree** via
authenticated Git metadata and project version, `.python-version`, dependency
lock manifest and recipe files. Producer workflow commit and product source
commit are distinct identities. No constant `550d14fb` source allowlist and no
arbitrary shell/download/script/URL inputs are permitted.

Use existing qualified hash-locked build/self-test/pack/readback primitives on a
fresh Windows runner, with literal trusted tool identities and exactly one
original `costflow-unsigned-product` artifact. Bind its complete file inventory,
normalized manifest, original transport digest, provenance and source archive.
Keep transport at 249,561,088 bytes, upload at 240 MiB, one-day retention,
bounded jobs/attempts and no application/installer execution. Producer work does
not import PFX, mutate Root, sign, publish a release or deploy. Define batch and
history dedupe so a new authorized request does not retry an old failed run.

## 2. Reuse the real CI route

The reviewed existing `.github/workflows/ci.yml` raw SHA-256 is
`de16ed9d516ff863c1be60b0d30f860addd24c728428c0c917ab9763d503e2c2`.
Its required jobs are **windows-checks**, **postgres-linux**, and
**postgres-coverage**. Actual current triggers are main/master push and PR;
there is no established arbitrary `cloud/*` push CI lane. Bind generic product
source to the latest complete successful first-attempt, owner/non-fork CI run
with the same source SHA and all three required job conclusions. Implement a
reviewed branch/event policy that routes new requests through this real lane,
or a narrowly reviewed disabled CI extension. Do not invent a test/job name or
expand prefixes while claiming existing evidence covers them.

Keep product validation separate from native acceptance: the observed Windows
CI took about 77 minutes and cannot be charged to or hidden within the 35-minute
signing batch. The exact already-qualified v5 artifact can still be accepted in
a new fixed-entry batch using its closed legacy exception; that is not evidence
of generic source CI qualification.

## 3. Connect the metadata contract

Return the new producer raw workflow hash, its code commit/tree and exact
branch/event/actor policy. Preserve the fixed signing entry's six data-only
inputs. Reuse `source_contract.py` and authenticated API/Git-file proofs for
source/version/lock/recipe verification. Source-supplied scripts remain data on
the signing runner; the signer executes only installed trusted code. Include
concrete accepted/tampered source proof fixtures and failures for stale/missing
CI, fork/actor/attempt mismatch, wrong product-vs-producer SHA, archive digest,
lock/recipe drift and incomplete inventory. Include bounded history/resource
tests and a source-to-producer-to-CI contract example.

## 4. Review and installation boundary

Deliver a clean independent development commit/tree, changed-file hashes,
disabled workflow/policy bytes, focused and retained applicable test evidence,
and an independently reviewed source-contract integration diff. Coordinate the
generic outer policy before initial fixed-entry installation if possible. After
installation, `costflow-signing-fixed-v1` is immutable; a changed installed
workflow/policy requires a separately reviewed version/ref and matching native
implementation acceptance, never tag rewriting or silently changing public
variables. Installing generic code does not qualify real Windows custody,
signing/readback or positive owned cleanup. No grant/secret/app scope changes
are part of this handoff.
