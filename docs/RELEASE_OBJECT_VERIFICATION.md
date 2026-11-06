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
  The previous full-package baseline uses its already verified local descriptor
  plus HEAD checks, rather than downloading/capturing the package body again.
- Missing CRC64, missing trusted/local evidence or changed identity stops the
  operation. Failed verification does not trigger an automatic full GET or
  repeat an uncertain PUT. Lock failure/uncertainty is not auto-unlocked.

## Reusable evidence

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
