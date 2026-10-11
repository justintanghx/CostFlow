# Disabled public delivery ordering repair

This is a concrete two-file owner repair against Signing owner source
`9f38929145fdcb9d34c912cb65be464428908ea3`. **The QA repair is pending exact QA
source bytes. This packet does not claim that owner and QA are integrated.**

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

The cleanup step now runs after success, failure or cancellation of public supply, even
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
The 83,090-byte QA workflow text message was truncated inside its bridge Base64;
its full source bytes and SHA verification are still unavailable. Earlier, two
supported Library materializations failed, and an authorized native read-only
GitHub exact-commit request returned HTTP 404. No Signing GitHub connector was
used; no access or credential setting was changed. The QA workflow is not
reconstructed from partial text.

Once the exact workflow is provided, the minimum QA integration must download
the same frozen public bundle and use the identical `public` helper and layout
**before** `input_delivery.py` reaches its existing policy check; its failure
cleanup must use the same exact-list cleanup mode. The profile input and SHA must
be the same original bytes as the owner. Its existing policy checks must stay in
place. Whether `input_delivery.py` itself needs a change remains pending that
source inspection. The QA workflow patch is not yet delivered or tested.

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
`DERIVED_DISABLED` before input writes. Ruff, compile/import, eight parsed
PowerShell blocks and exact patch readback also passed. The
unchanged actual controller still returns `DERIVED_DISABLED` for the unchanged
original profile without creating derived output. Tests use inert byte fixtures;
they do not qualify Windows, fixed tags, real CI, custody or production.

This work does not implement or activate an accepted installer-wrapper signing
delivery and does not establish a complete signing chain. No credentials, PFX,
passwords, permissions, official tags, PRs, Actions, signing or publication were
created. The candidate is local review preparation; remote installation remains
pending review and separate authorization.
