# Disabled wrapper signing implementation

This CostFlow preparation adds a concrete wrapper intake checker, an optional
`-WrapperMode` in the existing prepared-signing engine, and an output adapter for
`costflow.wrapper_signed_result.v1`. No installed Signing repository, fixed V7
policy, EXE-only target contract, credential, permission, tag or workflow
activation was changed. The original operational candidate remains
`556c04b66895762975905e9d90f5737cf6294ba1` (tree
`4033864ab71113a98e5fdcd9d77ef9532dfa7837`).

The wrapper branch includes the independently committed CLI path correction.
Its original delivery is `prep/inno-cli-path-binding-20261009`, commit
`f265ca2218d93dac79b3895cfd88476e8c82b3e7`, tree
`a813a26c4084d00df81333d52f2cb8960249ac68`; the equivalent cherry-pick on this
branch is `53ef0a528a5ccf991dac96cb51dd1f6de98e4372`. It binds caller-relative
paths before Windows commands change cwd, retaining lexical components and
no-follow checks. Wrapper-only patches are based on that cherry-pick.

## Actual implementation

`scripts/cloud_wrapper_signing.py` implements `input`, `approval`, `readback`,
public `cms`, and `export` commands. Each admission accepts exactly one role:

| Role | Exact target | Dependency bytes selected by the owner |
| --- | --- | --- |
| stub | `CostFlow_ExecutionStub.exe` | authenticated original application handoff |
| setup | `CostFlow-win-Setup.exe` | frozen full package containing the accepted signed stub |
| full_setup | `CostFlow-Full-Setup-{release_version}.exe` | accepted signed Setup from the same source/version |

For the explicit offline fixture version `2.4.7-rc.1`, the third name is
`CostFlow-Full-Setup-2.4.7-rc.1.exe`. No source/version is inferred from a name.
Policy source commit/tree/version and the new fixed producer identity remain
empty/pending in the checked-in policy. The checker rejects those blanks even
if someone changes only the enable flags. These are not existing or installed
tag claims.

An unsigned intake contains only `unsigned.json`, `source.zip`, `dependency`,
`payload/` and `evidence/`. Payload inventory and sign_targets are the exact
single filename for its role. The owner-selected approval binds the immutable
manifest, original artifact ZIP, source archive, dependency, current CI bytes,
fixed producer, six CI jobs, latest same-source producer/CI selection, attempt1,
owner/event, complete history, native tools, implementation bytes, and context.
The ZIP is compared by member bytes with the intake without extracting it.
The source archive's Git comment and current CI workflow bytes are checked.
The current CI file was independently read locally and hashes to
`b1a8ce43ebf6f1b482089e58fa2fbf39aefea49a66b33b9092a4af217e38bbf0`.

`evidence/` has five owner hash-selected normalized API snapshots: producer
`run.json`, `artifact.json`, `ci.json`, `jobs.json`, and complete `history.json`.
Their exact field sets are implemented in `verify_provenance`; the six job
names match the current CI requirement. These are consistency checks. Producing
and authenticating real snapshots through a reviewed future intake is still a
prerequisite; this module does not claim JSON itself authenticates GitHub, a tag,
source tree, dependency semantics, or complete history. The final packaging
controller still checks its real dependency and embedded payload.

Admission and terminal export use separate exclusive public replay claims in
an owner-selected existing ordinary directory. Neither claim is deleted on
failure. Existing artifacts and old receipts cannot restore acceptance.

`Invoke-PreparedSigning.ps1 -WrapperMode` selects only the new checker and
policy. Checked-in enabled/signing/key-handoff flags are all false. The default
guard stops before reading the approval, private environment or creating output.
Future approved mode checks source/code/tool/context/input/CI/replay predicates
before its private capture. Public verifier children receive a whitelist of
ordinary environment variables. The C# native ownership block and private
validation/key creation/signing loop are byte-for-byte unchanged from 556c04.
They retain exclusive creation, non-exportable persisted CNG key, leaf-only
identity, bounded SHA256 RFC3161 attempts, exact-handle deletion and observed
cleanup codes. No second key lifecycle or arbitrary target list was added.

Only after cleanup does `export` verify the native result, observed cleanup and
TSA records, actual signed PE, unchanged unsigned content, pinned read-only
Windows verifier and owned-process cleanup. It rechecks source/tool/receipt
bytes and rejects new files after verification. It copies observed cleanup and
native codes into an exclusive, atomically published wrapper result. The existing
importer consumes that result. Asserted successful JSON cannot replace native
verification; no successful real signing receipt was generated in this task.

The shared Python signature-record checker was extracted without changing the
product input scope or checks. Two disabled native-diagnostic byte pins were
refreshed for that helper. This candidate is not Windows qualified by the older
4f4aec62 diagnostic run.

## Verification and boundaries

Offline tests use inert PE headers, a visibly fake CMS and explicit test-only
native-verifier monkeypatches. Three-role positives reach the retained importer.
Negatives cover wrong source/version/name, altered unsigned or signed bytes,
extra target/file, dependency/original-transport drift, old/cross-source CI,
missing/failed jobs, attempt2, wrong tag/actor, incomplete/stale history, replay,
code/tool drift, certificate/TSA mismatch, cleanup/native-code failure, native
denial and changes during verification. Default-disabled and unfilled-pin
rejection are separately exercised. Tests contain no private key or real leaf.

`offline-validation.json` records actual results and preserved initial failures.
The current environment has no PowerShell 7 or dotnet: 53 retained native-owner
cases skip, and PowerShell syntax/native execution remains pending. No real
Windows signing, installer execution, Actions dispatch, publication or product
acceptance was performed. Product/runtime/full PostgreSQL gates are outside
this explicitly offline preparation; no product code changed.

The prepared implementation is not an activated installer signing chain.
Future work still needs owner approval, fixed-tag readback, immutable real
source/version/dependencies, authenticated latest same-source CI/producer/artifact
snapshots, native PS7/key-owner rehearsal with existing custody, actual three-role
signing, full payload/version/native verification, and the completed cloud-chain
acceptance. Current Signing V7 remains EXE-only. No authority to perform those
operations is supplied by this packet.

Git and the separate non-secret Library ZIP retain this delivery. Keep this
ordinary evidence for seven days; retire the worktree within 24 hours after
archival. Replay claims are execution history and must never be cleaned to make
a failed admission succeed. No broad deletion or new worktree was used.
