# Disabled public delivery ordering repair

This packet contains a two-file owner repair against Signing owner source
`9f38929145fdcb9d34c912cb65be464428908ea3` and a one-file QA workflow repair
against `acb47697e228c584bf10aed25e4f4f127e578ed6`. Both disabled workflows now
prepare public files before input delivery through the identical supplier and
fixed layout. These are separate patches against their exact preparation
sources, not a claim that a combined Signing commit or fixed tag exists.

The owner workflow previously supplied public files late in `validate`, after
profile delivery and approval checks. The supplier also required operational
tool qualification before copying public bytes, and assumed that
`C:\CostFlowPublicTools` already existed. The candidate puts public byte supply
before profile delivery and creates that single container level when absent.
Its parent must already exist; existing links, reparse points, source checkout
locations, an existing tool root and extra archive members are refused.

The shared fixed layout is
`C:\CostFlowPublicTools\inno-6.4.0-666bbba8`, with `compiler`,
`extractor\innoextract.exe` and `ca\costflow_ca.cer`. The raw SHA-bound profile
must already name these exact paths. The helper parses the input to obtain public
destinations; it does not change its bytes or approve its authority flags. The
existing original disabled profile remains byte-for-byte unchanged and will
reject its unconfigured paths. No runnable profile is supplied.

Public delivery checks the two unchanged controller lock hashes, the exact ZIP
inventory and member identities, the extractor descriptor and the public CA.
The original `ready`, `enabled` and extractor `windows_qualified` requirements
remain in `validate` through `operational_tools`. The controller's own checks,
all 25 implementation pins, the native supervisor, custody gate, resource
admission engine, 22-minute job limit, 1200-second execution envelope and existing
upload/cleanup conditions remain unchanged. Both the job and custody wiring are
still false; frozen material metadata is still blank.

The cleanup condition covers success, failure or cancellation of public supply, even
when profile delivery has not run. A manifest is written before public copies;
cleanup independently derives its exact file list from the same raw profile and
locks, verifies all existing file identities, and removes only those files and
their empty directories. It never recursively deletes. The empty
`C:\CostFlowPublicTools` container is deliberately outside the deletion list;
pre-existing contents or changed files prevent successful cleanup. Profile bytes
and historical evidence are preserved.

## Exact source and remaining QA work

The owner's two before files match the accepted 9f publication receipt (workflow
19,005 bytes, helper 17,608 bytes). `sourcehash.json` records before and candidate
identities. The patch was checked, applied and read back against those exact
before bytes in an isolated local directory.
The 25 profile implementation pins were checked against the fixed `71a3d52c`
Git objects. The preparation branch is not substituted for that checkout;
its unrelated `cloud_release_assets.py` and `cloud_windows_acceptance.py` differ
from those implementation objects and are not included in this patch.

The coordinator supplied QA source identity
`acb47697e228c584bf10aed25e4f4f127e578ed6` and reported that
`scripts/qa/exact-run/input_delivery.py` calls `owner.check_policy(profile)` at
line 65. Its exact 9,566-byte source was subsequently supplied as text, saved as
`qa-input-source.py`, and verified against SHA-256
`2f176309a09d7afcbcf37ecc0c0454102e99d56724578cc6c4ecf86191ac83f3`.
The first QA workflow text message was truncated inside its bridge Base64.
The coordinator then delivered seven gzip+Base64 parts. They were concatenated,
decoded and decompressed without executing the source; the exact 83,090 bytes
matched SHA-256
`9d0d29b8edc69a79093c9dd8fb6d5f2dd979371d3f39d31a17d8066ad004924a`.
`qa-workflow-source-acb.yml` preserves that verified baseline. Earlier, two
supported Library materializations failed and an authorized native read-only
GitHub exact-commit request returned HTTP 404. Those failures remain recorded.
No Signing GitHub connector was used; no access or credential setting changed.

The QA workflow adds four steps: preparing the same SHA-bound public helper
outside the controller, downloading the same frozen bundle, materializing the
fixed layout before the existing bridge/input steps, and exact-list cleanup
after completed QA. Its original 16 steps remain unchanged except for adding
cleanup-success requirements to the final public report and summary upload.
The original challenge and approval clocks are unchanged. The input helper and
approval bridge retain their exact bytes and policy checks. No QA helper edit is
needed. QA maps the original profile input and independently frozen profile SHA
to the supplier's aliases; it never rewrites or regenerates profile bytes.

QA uses the CA in its already verified fixed CostFlow source checkout; its 1,382
bytes and SHA match the unchanged Signing public CA and profile signer root.
This permits the same supplier without adding a Signing checkout or changing
the QA job's existing `actions: read` permission. The read token remains only
at the existing checkout/download action inputs and original later private-read
steps. All new public steps are free of private environment values.

The accepted 104-file bundle is reused unchanged: Library
`libfile_556f0dba1b18819187bcca19384d2583`, 17,983,993 bytes, SHA-256
`5c8e195119d0a98004d392ecd2e88bce22a71528b057ea2fba1f4354c24ed662`.
It contains compiler and extractor distributions. The CA comes from unchanged
Signing public source. The bundle does not supply Python, PowerShell or Windows
SDK runtimes; their exact existing absolute paths, sizes and hashes still require
the independently reviewed shared profile and a qualified Windows host. Missing
verifiers must fail, and copying a single runtime executable is not supported.
No new native qualification, compiler/extractor execution or extraction was run.

## Evidence and boundaries

`verification.json` and `junit.xml` retain 25 passing focused checks; two additional
checks cover cancellation and the exact QA helper's call to the real unchanged
controller after public files exist. The closed profile still rejects with
`DERIVED_DISABLED` before input writes. Nine new QA checks cover exact source
and bridge bytes, workflow ordering, unchanged controls, cancellation, restricted
report upload, public-only helper delivery, replay and unsafe paths. The final
focused batch contains 36 checks. Ruff, compile/import, new PowerShell parsing
and both exact patch readbacks also passed. The
unchanged actual controller still returns `DERIVED_DISABLED` for the unchanged
original profile without creating derived output. Tests use inert byte fixtures;
they do not qualify Windows, fixed tags, real CI, custody or production.

This work does not implement or activate an accepted installer-wrapper signing
delivery and does not establish a complete signing chain. No credentials, PFX,
passwords, permissions, official tags, PRs, Actions, signing or publication were
created. The candidate is local review preparation; remote installation remains
pending review and separate authorization. The original profile, controller
qualification, Windows verifier identities, material run/artifact metadata,
resource admission, fixed tags, real CI and custody remain unapproved or pending.
