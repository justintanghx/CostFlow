# Fixed signing compressed result correction (review pending)

Local stopped before dispatch: the installed v1 template applied the 240 MiB
upload budget to uncompressed staging. The original payload has **3106 files,
421692477 bytes** (402.16 MiB), so it could not pass that check. Windows runs remain
zero for this batch, and this source correction neither installs nor dispatches.

## Result and cost boundaries

`cloud_fixed_signing_runtime.py pack-result --runner-temp RUNNER_TEMP` reads the
existing signed payload and the same 13 public receipts. It validates the exact
readback inventory, compresses directly into a single new ZIP, and hashes each
source again while streaming. It makes no raw staging copy, executes no payload,
and changes no native signing, key, Root or cleanup predicate. Failure removes
only its new archive and preserves signing inputs/output and existing evidence.

The actual compressed file, including ZIP headers and central directory, has a
**250478592-byte** cap. The unchanged total **251658240-byte (240 MiB)** budget
reserves **1048576 bytes** for the upload action's level-0 outer ZIP and **131072
bytes** for a later duplicate/failure diagnostic. The action uploads only this
archive, with compression level 0 and one-day retention. The wrapper adds no
second compression pass. The fixed name has no variable directory/member count
in the outer ZIP. The controller checks actual API `size_in_bytes` for **all**
artifacts, summed across first and duplicate, against the original 240 MiB cap;
each downloaded archive also matches the API length and SHA-256.

The controller reads the one inner archive in place and streams files directly
to the final verified tree. It creates no second on-disk archive/raw copy. Its
unpacked aggregate cap stays **1073741824 bytes**, independently of the upload
budget. Before extraction it checks declared bytes plus **67108864 bytes** free
disk. Before packing, reserve room for the maximum compressed file plus that
same disk margin. Path/type/case/parent collisions, encryption, CRC, member
counts, hashes and failure cleanup remain enforced. The frozen native validators
still determine whether the bytes and native cleanup qualify for acceptance.

The production-scale regression uses 3106 files and exactly 421692477 raw bytes
with explicitly **synthetic** content. It exercises real deflate, level-0 Actions
ZIP wrapping, streaming extraction and every output SHA. This demonstrates that
the observed scale can pass; it does not verify original payload bytes or claim
native/production qualification. Original-artifact and Windows evidence must be
reported separately. No new producer artifact or CI run is required by this fix.

## Minimal installed-entry update plan for parent review

The owner-reported installed commit is
`5d2967db2e70b2f89f5381554409a691b757a5e5`; workflow ID is `374600393`.
An exact read-only owner baseline must confirm this before an update. This task
does not read/write Signing, grants, secrets or server settings.

The concrete five-file proposal is available directly in this preparation
branch; local can fetch it with the existing owner `gh` login, with no Library
download or new helper. Both files retain their original review-package bytes:

- [proposed-installed-v2-overlay.patch](signing-owner-approval/fixed-result-v2-update-20261004/proposed-installed-v2-overlay.patch):
  12490 bytes, SHA-256
  `ae21993d834969c7472c96592d692bbf9354d040dbf1e49ed07f5165813cbdf9`.
- [proposed-overlay-manifest.json](signing-owner-approval/fixed-result-v2-update-20261004/proposed-overlay-manifest.json):
  3548 bytes, SHA-256
  `7ef473089ed4d2b1ba38de8666934ea8b901e956f151935abdde225e9b2cbc72`.

Fetch both by the exact published preparation commit, decode the Contents API's
base64 bytes, and verify these SHA-256 values. The behavioral source is commit
`9fd638aebc3da41396ec0c4c1be753df12c720b4`; its Recovery controller is
`scripts/cloud_fixed_signing_controller.py` (47927 bytes, SHA-256
`5f3fe250fb97aa8d606ffa604a7fe5513103c588aa86a8339aa8be9c7eca3b52`).
The patch baseline is the saved enabled 37-file candidate with archive SHA-256
`81f6013e4a08ec4d77c4aaaf8aa06fed3e45f54c85c0f6ac40a09abe202414ec`.
The manifest lists all five before/after Git blob IDs, SHA-256 values and final
lengths. Verify the **actual** Signing baseline's five blobs before applying
the patch in a fresh offline planning directory; stop on a mismatch. The offline
apply/Check already passed, preserving the other 32 members and unrelated files.
Use the same updated `cloud_fixed_signing.py` REF for Recovery's controller.
This provides the minimal read-only plan input; it does not update installed refs
or variables. Do not rerun the initial installer to bypass its existing-entry stop.

1. Preserve the current v1 commit/tree and immutable
   `refs/tags/costflow-signing-fixed-v1`. **Never move that tag.** Stage a new
   immutable version, proposed `costflow-signing-fixed-v2`, with a reviewed
   normal fast-forward from the actual Signing default-branch head. Keep its
   workflow filename/registration and all unrelated tree entries. No second
   active workflow, push/PR trigger, forced ref, release or producer activation.
2. The installed behavioral diff is only `cloud_fixed_signing_runtime.py` and
   the workflow's result packing/upload block. The Recovery controller must be
   updated at the same time to read the inner result archive. The disabled
   CostFlow workflow and its carrier hash are source safety/data changes only;
   37-file runtime membership remains the same. Frozen native/17 shared files,
   source-map, signer/intake pins, private values and certificates are unchanged.
3. A new version additionally requires consistent public ref bindings in
   `cloud_fixed_signing.py` (`REF`), the enabled workflow's ref guard,
   `Get-CostFlowFixedSigningMetadata.ps1`'s expected ref, and outer policy `ref`.
   Recovery must use the same new REF; do not reuse a v1 controller against v2.
   These version-only substitutions are **planned, not applied** in this source
   fix. Initial installer `TAG`/carrier ref checks cannot be used to bypass its
   existing-registration refusal. A separately reviewed update overlay must
   compute exact Git blobs/tree/commit before the first installed write.
4. Rebind public authority to that exact new Signing commit/tree and corrected
   policy SHA; rebind the native permission document's implementation and its
   SHA in authority. Update `COSTFLOW_FIXED_WORKFLOW_SHA`,
   `COSTFLOW_FIXED_AUTHORITY_JSON` and `COSTFLOW_FIXED_AUTHORITY_SHA256` together.
   Retain the existing approved, unconsumed `COSTFLOW_FIXED_AUTHORIZATION_BATCH`
   if parent confirms its approval covers this correction; no invented batch.
   Keep acceptance-only scope/artifact11285802911, standing/native acceptance
   flags false, 30+5-minute/70-weighted-minute budget, 240 MiB/one-day limits and
   all secret/grant names/values unchanged. No new grant or permission request.
5. Parent independently reviews the exact overlay, new commit/tree, authority,
   control variable diffs and unused batch history. Owner then applies only an
   explicitly authorized update, preserving the current v1 reference. Read back
   exact new commit/tree/tag, all changed blobs, policy/authority hashes, four
   variables and the existing active workflow registration. Stop on uncertainty;
   no blind retry. Dispatch is a separate subsequent authorized action and is
   outside this source-fix task.

This fix keeps source REF at v1 so it cannot silently select a different installed
entry. It is **not** an install-ready v2 packet or an upgrade of installed Signing.

## Six-field request delivery

For the original artifact, local independently reconstructed all seven original
metadata members via official Range reads and recomputed the normalized manifest
and payload inventory. Its 3106 rows match the old native inventory and official
directory. That local recomputation did **not** reverify the whole outer ZIP or
every payload SHA; the actual runner must still perform the complete checks.

```json
{
  "build_run_id": "37156911118",
  "artifact_id": "11285802911",
  "source_commit": "550d14fbfb4d90867b66c639fff75237c456020d",
  "artifact_sha256": "05a78616430b876c7d94528705d18a95a352dce34d5e7d2142845aa9657775d0",
  "manifest_sha256": "5ca3e1b8258f26d84eba90874357388a3b61845095440060095d6852c1c13eaf",
  "inventory_sha256": "bc4f03f17f74a4c34139088652bb62ef193c8277aec305044a3a9a434be07c3b"
}
```

The request SHA is generated from exact `fixed.encoded` bytes (sorted keys,
compact separators, UTF-8, `ensure_ascii=False`, no newline). The normalized
manifest schema is `costflow.fixed_signing_inventory.v1`; source tree is
`836b8ae9d03b987b198cbaef4976bde835dd3bcf`. The shared installed
`normalized_inventory` hashes actual inner ZIP members, sorts paths and forms
`files` plus `transport_metadata`. Rows are exactly `path`, `bytes`, `sha256`.
Payload paths strip `payload/`; metadata retains its original name. Hash the
entire canonical manifest for `manifest_sha256`, and canonical `files` alone
for `inventory_sha256`. Do not substitute the older consumer's JSON serializer
or its old inventory hash. Do not reserialize original member JSON/XML/text.

All seven original metadata members are required:
`evidence/identity.json`, `evidence/self-test.txt`,
`evidence/unsigned-build.json`, `experiment.json`,
`package-metadata/[Content_Types].xml`, `policy.json`, `source.zip`.
`experiment.json` is the original producer's full pre-transport result, not its
later summary; `policy.json` is the original build policy, not installation
Check's policy. Do not omit them or recreate them from guessed values.

Deliver `request.json` and its derivation/provenance before controller Check;
preserve an already available `normalized-input.json` for review. The controller
requires only the request; the runner independently reconstructs the complete
normalized manifest from authenticated original bytes. Keep IDs as strings and exactly six request
keys. Re-read original API artifact identity, digest, availability/expiry and
approved source/producer/CI metadata before Run. The observed expiry is
2026-10-04T22:06:48Z; a saved receipt does not establish present availability.
The source commit is the product source550, not producer workflow09d or Signing5d.
