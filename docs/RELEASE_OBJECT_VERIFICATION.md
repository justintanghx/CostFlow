# Release object verification without repeated package downloads

The COS adapter retains local signed-build SHA256 checks, immutable create-only
uploads, the exclusive channel lock, fresh feed checks and feed-last publication.
This change does not authorize a release or change any account, permission,
bucket configuration, retention rule or billing setting. Existing version locks
remain in force. It does not change how the client verifies update packages.

## Default path

- `inspect` uses no-cache HEAD for immutable assets. It requires a verified local
  asset or an explicitly selected trusted object receipt; it never discovers a
  SHA256 by automatically downloading an existing large object.
- A local asset is hashed with SHA256 and COS-compatible CRC64. Provider HEAD
  length and server CRC64 must match. New uploads also require a successful PUT
  response with matching server CRC64 and ETag, followed by fresh HEAD checks.
  CRC64 checks transmission errors; it is not a cryptographic replacement for
  SHA256 or Authenticode. User-written SHA256 metadata is never accepted as a
  server-computed content hash, and ETag is used only as an object validator.
- Public readback verifies status, no redirects, cache policy and the same
  ETag, CRC64, length, Last-Modified and optional version ID using public HEAD.
  A skipped upload uses the same inexpensive verification under the existing
  lock, rather than a full GET.
- Feed and lock documents retain bounded full-body checks (at most 2 MiB).
  Declared HEAD/GET lengths are rejected before consuming the body. Streams
  remain bounded to the limit plus one detection byte even when headers lie.
  The previous full-package baseline uses its already verified local descriptor
  plus HEAD checks, rather than downloading/capturing the package body again.
- Missing CRC64, missing trusted/local evidence or changed identity stops the
  operation. Failed verification does not trigger an automatic full GET or
  repeat an uncertain PUT. Lock failure/uncertainty is not auto-unlocked.

## Reusable evidence

Immutable payloads of 128 MiB and above use sequential 16 MiB parts under the
existing channel lock. A transport interruption can retry the same bytes and
part number in that upload. The publisher rechecks the signed SHA-256 and lock
ownership before completing the object with overwrite protection. An uncertain
completion requires reconciliation. Feed and lock writes remain one-shot.

`--verification-receipt <path>` may be supplied to baseline/promotion commands.
Only explicitly selected, trusted local receipts are loaded. New promotion
receipts preserve per-object verification details, so future runs can recheck
the same destination, key, release, hash and complete object identity.
The README publisher consumes the same receipt and performs only public HEAD;
it does not need COS credentials or another full-package download.

Evidence distinguishes `local_sha256_cos_crc64`, `upload_crc64_local_sha256`,
`trusted_receipt_head` and `public_full_body_sha256`. It records the SHA256
source, actual body bytes downloaded and whether this operation truly verified
a full remote body. A reused result records the trusted receipt's SHA256.
The ordinary `sha256` field remains the bound asset descriptor; it must not be
interpreted as a newly computed remote-body SHA256 without checking the method.

Historical receipts such as the 2.4.19 promotion record omit ETag/CRC64 object
identity and cannot alone establish safe metadata-only reuse. Use a matching
signed local file and server CRC64, or prepare one explicit verification below.
Different objects, releases or changed content never share verification evidence.

## Explicit one-time full verification

Only when separately authorized, `verify-object` prepares a reusable receipt:

```text
python scripts/release_226_cos.py verify-object
  --phase9-env <existing-env-file> --target <staging-or-prod>
  --remote-key <exact-object-key> --release-version <asset-version>
  --expected-sha256 <trusted-asset-sha256> --expected-bytes <trusted-size>
  --confirm "VERIFY ONE FULL COS OBJECT" --json-out <new-object-receipt.json>
```

The example is an argument outline, not a production authorization. This path
performs one public GET, checks its SHA256/size and unchanged provider identity,
and refuses an existing output or a second attempt in the same adapter instance.
It sends If-Match and checks GET identity/length against the authorized HEAD
before reading. The stream is bounded to the independently authorized size plus
one detection byte, even if the object changes or its headers lie.
Failures never save a success receipt or automatically retry. Reuse a successful
receipt through HEAD instead of rerunning the full verification. This path still
requires server CRC64/identity so that its evidence can be safely reused.

## Boundaries and validation

Only tiny synthetic objects and injected transports qualify this local change.
No live COS upload/download, provider failure rehearsal, actual installer signing,
real update canary or full application Gate is implied. The application candidate
and its existing Gate remain separate. Public URLs are not classified as public
or internal routes by hostname alone; no infrastructure is introduced and no
claim of zero request charges is made. GitHub's separate release-asset full-byte
verification remains unchanged by this COS-focused improvement.

Normal users see one Full Setup installation entry. Bare Setup remains a Full
Setup build input; Portable usage is not established by repository evidence and
must be reviewed before any generation/distribution policy changes. Full/delta,
feed and required rollback/baseline assets remain intact.

CRC64 response semantics and the known vector are documented by Tencent:
https://cloud.tencent.com/document/practice/436/40334

## 2.4.27 candidate preparation boundary

The next application candidate is 2.4.27; its published rollback baseline is
2.4.26 at `36f55ef607eb120d8b7337203f5581efa480f212`. This source preparation
does not select or modify an executable publication operator. A separate
2.4.27/2.4.26 profile must be prepared and reviewed against actual baseline
assets and receipts before any authorized build or release. Existing 2.4.26/2.4.25
operators and the historical 2.4.20/2.4.19 example below are not that profile.
The shared `scripts/release_226_*` modules retain their historical 2.4.6/2.4.5
contract; never repin those shared modules or import an unrelated operator branch.

Any later Build must explicitly select `-Version 2.4.27 -PreviousVersion 2.4.26`,
the verified baseline/feed inputs, and Gate evidence whose source commit/tree
exactly match the frozen candidate. Finalization still requires current `main`
to be an ancestor of that candidate and a separate clean documentation checkout.
The new editorial review is not a publication receipt. Preserve the real 2.4.26
homepage/generated metadata until a separately authorized publication verifies
new feed, tag and immutable assets; only then generate its documentation successor.

## Historical prepared local entry for 2.4.20

The standalone publication operator is pinned to **2.4.20**, with **2.4.19**
as its rollback baseline. The application's shared `scripts/release_226_*`
modules retain the historical **2.4.6/2.4.5** contract also used by phase9 server
deployment/smoke code. They contain the same low-transfer implementation, with
only the explicitly pinned versions and four canary baseline SHA/size constants
differing. Do not repin those shared server modules to publish this desktop.
Canary Setup/Full byte lengths and SHA256 values are pinned from the existing
local 2.4.19 promotion record, not inferred from filenames. Its old receipt is
still insufficient for metadata-only object reuse: it lacks ETag, CRC64 and
Last-Modified. A matching signed local baseline plus fresh server CRC64/HEAD is
required, or a separately authorized explicit full verification. No receipt is
silently upgraded and no old object is overwritten to reconcile uncertainty.

The independent local directory is `release-tools-next-local` under the task
workspace. The original 13-file change is based on `3bb1d84b`; its review base is
`0b404377`. The frozen application candidate `3af5827f` is not an operator and
has not been changed. Existing `publish_client2419.py` and `release-operator2419`
still select the old implementation and MUST NOT be used for the next release.

Run these module entry points with the working directory set to the standalone
`release-tools-next-local` operator at reviewed commit `63c90a1`, not the
application checkout's shared scripts. Use the existing Python environment and
existing authorized channel
configuration. The following are parameter outlines for a future authorized
release, not commands executed by this local review:

```text
python -m scripts.release_226_cos baseline
  --phase9-env <existing-env> --target prod --prefix <exact-channel-prefix>
  --signed-build <new-signed-build> --json-out <new-baseline-receipt>
python -m scripts.release_226_tail prepare
  --signed-build <new-signed-build> --deploy <new-deploy-receipt>
  --smoke <new-smoke-receipt> --feed-baseline <new-baseline-receipt>
  --json-out <new-prepared-manifest>
python -m scripts.release_226_cos promote
  --phase9-env <existing-env> --target prod --prefix <exact-channel-prefix>
  --prepared-manifest <new-prepared-manifest> --json-out <new-plan>
```

The last outline is a read-only remote plan; it is not an offline command.
The application `scripts/release.ps1` Build invocation must explicitly pass
`-Version 2.4.20 -PreviousVersion 2.4.19` and the exact verified baseline/feed
paths; its shared historical default must not select the baseline for this
desktop release. No build, sign or product-Gate requirement is waived here.
Only an independently authorized apply may add `--apply` and exact confirmation
`PROMOTE COSTFLOW 2.4.20 FEED LAST`, with a new output path. Before any production
write, the coordinator must retain the existing single production writer/lease
and invoke this operator inside that boundary; the COS channel lock does not
replace the production coordination lease. Do not route through the old 2.4.19
wrapper, copy its version-specific waivers, or mutate an in-flight operator.
Do not use the historical phase9 controller to raise a 2.4.20 client floor.
Where the retained-compatible-server path applies, preserve the current floor
and obtain the unchanged strict server identity/compatibility/canary evidence
validated by the standalone operator. This change does not authorize a floor
increase or server migration.
Feed restoration uses the same new module's `restore-feed` subcommand and exact
confirmation `RESTORE COSTFLOW 2.4.19 FEED`. It binds the signed local baseline
before taking the lock, then verifies its remote object without a package GET.

After new signed-build, deployment, smoke, canary and floor evidence pass their
unchanged validators, the finalization entry is:

```text
python -m scripts.release_226_finalize
  --prepared <new-prepared-manifest> --feed-readback <new-promotion-receipt>
  --canary <new-canary-receipt> --floor <new-floor-receipt>
  --checkout <frozen-application-checkout> --readme-checkout <clean-docs-checkout>
  --output-dir <new-finalization-output> --repository justintanghx/CostFlow
```

Apply and its exact confirmation still require separate authorization. The
finalizer now launches `scripts.publish_release_readme` FROM THIS OPERATOR,
passing the documentation worktree via `--checkout` and its promotion receipt
via `--verification-receipt`. It does not execute an older publisher found in
the documentation checkout. For documentation-only recovery use this same
operator's `python -m scripts.publish_release_readme --checkout <docs-checkout>
--expected-version 2.4.20 --verification-receipt <new-promotion-receipt>`; this
outline also contacts remote sources and has not been run here.

This directory and local branch are preparation only. They do not change the
active release wrappers, frozen source, release channels or the in-flight Gate.
Real COS HEAD/PUT/CRC behavior, signed assets, canary and publication remain
unverified here; missing or failed real evidence must stop the future release.
