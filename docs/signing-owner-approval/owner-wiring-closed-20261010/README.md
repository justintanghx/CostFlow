# Closed owner input wiring preparation

This is an offline successor overlay for the disabled owner workflow accepted in
Signing preparation `2d3b0f942137d69244488809a880150904aa4c2f`. That Signing identity
was supplied by the coordinating task; it was not fetched or accessed through the
GitHub connector. The patch changes only the owner workflow and adds its public
input helper. It does not install or activate either file. The installed EXE-only
signing contract, its historical policy/source, and the prepared QA files are
unchanged. EXE rebinding does not establish installer wrapper signing or a
complete signing chain; wrapper signing has not received activation authority.

The implementation source remains CostFlow
`71a3d52c83fd0a7b42e6476c72949b80859b972e`, tree
`26914ff1c82be4893ae3a3f84feacd29c1faea7e`. Its 25 controller pins and native
supervisor are untouched. The new public helper belongs to the separate Signing
entry checkout so external materialization does not dirty the immutable CostFlow
owner checkout. Its future identity is covered by the reviewed Signing workflow
commit; no future commit or fixed tag is invented here.

The candidate remains `workflow_dispatch` only, `${{ false }}`, contents/actions
read-only, Windows hosted, attempt 1 and timeout 22 minutes. The additional custody
wiring switch is literally `false`. No PFX/password environment binding is added.
Existing secret **names**, evidenced in the original nonsecret workflow, are used
only as checkout/download action inputs and in the supervisor step:
`COSTFLOW_FIXED_SOURCE_READ_TOKEN` maps to `COSTFLOW_SOURCE_READ_TOKEN`, and the
existing workflow token maps to `GITHUB_TOKEN`. No secret values were inspected.

The entry order is existing resource admission → exact Python 3.13.7 setup →
configuration guard → immutable public source checkouts and frozen public tool
delivery → original external profile copy → public validation and existing
controller preflight → remaining-time guard → isolated supervisor → literal
public cleanup → successful original package upload. Public child process
environments omit read tokens and private custody material. Supervisor success
alone is insufficient: its existing native/private/Root cleanup and the public
cleanup step must both succeed before upload.

## Shared owner/QA delivery contract

`profile_base64` contains the **original bytes** of the independently reviewed
profile, with `profile_sha256` binding those bytes. The helper writes them once to
`RUNNER_TEMP/costflow-derived-approval/profile.json` outside both checkouts; it
never parses and rewrites the output. QA must consume those same original bytes
and the same absolute tool paths. The unchanged disabled template has SHA-256
`7e142c419e6539b5526dbfb4edcb50dbed26655678e8deac3ec42c1b383c7d23`; it is
not an approved operational profile. All eight authority fields remain false.

The Python/pwsh/signtool paths, sizes and hashes come from that external profile.
They must be absolute Windows paths outside both source trees. The active Python
must be exactly 3.13.7 and the active Python and PowerShell process paths must
equal the profile paths. No runner path or executable hash is guessed. The
existing `dotnet.exe` must report Microsoft.NETCore.App 8.0; no .NET or vpk
installation is added. The existing `pack_verified_payload` remains responsible
for its own download and hash check of vpk 1.2.0.

The future public artifact must contain exactly `public-tools.zip`, whose ZIP
file inventory consists of `compiler/<locked relative path>` and
`extractor/<locked relative path>` for the complete two frozen distributions.
Its run ID, artifact name, ZIP hash/size and external absolute destination root
are frozen workflow fields, currently blank. The root parent must already exist.
The public CA is copied from the separately checked-out Signing source and must
match the profile CA/root certificate identity. No private certificate material
is involved. Reparse points, ambiguous paths, extra/duplicate files, stale roots
and changed bytes are rejected. Tool writes occur only after both real source
locks have operational qualification. The introduced-file cleanup manifest is
checked again against the raw profile and unchanged source locks; it never grants
permission to delete extra files or recursively remove a directory.

## Actual remaining prerequisites

- A newly reviewed, frozen resource policy/hash and fresh real admission ledger.
  These are blank and rejected before setup/downloads. The expired historical
  campaign and its budget are not reused. The existing admission engine is
  embedded byte-for-byte (SHA-256
  `79859ff8ad00e7f62dd2c2d939ea80f2520f95bdd3ae2e19ed4085bb16d284bd`).
  The frozen policy must bind this unchanged 22-minute timeout; a dispatch input
  cannot supply a replacement policy.
- Frozen public artifact identity and actual hosted executable identities, shared
  with QA. There is no claim that a public-tools artifact already exists.
- Compiler/extractor operational admission and real native Windows validation.
  Current source `ready`/`enabled` and extractor `windows_qualified` remain false.
  Previously recorded tool byte provenance does not authorize their execution.
- A fixed reviewed producer tag, Signing stage/tag/profile source bindings,
  genuine latest same-source six-job CI, original authenticated root artifact,
  and all existing custody, Root, receipts, time, subject, size and cleanup gates.
  The workflow SHA input is only a selector: it must equal the actual workflow
  SHA, actual source SHA and profile stage commit/ref.
- Separate custody/profile approval and native cancellation/timeout/cleanup
  rehearsal. Private credential wiring is deliberately absent. No signing,
  Actions dispatch, release, production or machine operation was performed.

The 22-minute timeout is a ceiling, not approved resource budget. Before entering
the credential scope, elapsed setup time must be at most 60 seconds, preserving
the existing 1200-second supervisor envelope (including its native cleanup) and
60 seconds for final public cleanup/upload. A slower hosted setup is rejected;
its feasibility has not been demonstrated and the timeout was not enlarged.

The focused pytest checks use the existing framework and inert fixtures. Linux
checks and PowerShell parsing qualify public wiring behavior only; they are not
Windows tool, signing, custody, cleanup or full cloud-chain acceptance. Review
the exact file hashes in `sourcehash.json`, the two-file patch, and the recorded
verification evidence. This preparation is committed locally only; no push,
formal tag, PR or remote mutation is part of this task.
