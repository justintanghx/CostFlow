QA input delivery — disabled local review, 2026-10-10
===================================================

The accepted exact-run bridge delivered only qa-approval.json and
outer-approval.json. Frozen controller 71a3d52c required current-input.json before
acquire and the original owner profile.json before continuation. This patch
closes that supply gap without changing the controller or owner/issuer workflows.

Source and scope
----------------

Runtime controller: commit 71a3d52c83fd0a7b42e6476c72949b80859b972e,
tree 26914ff1c82be4893ae3a3f84feacd29c1faea7e; clean and unchanged.
Signing QA parent reported and independently read back by the coordinator:
c0aebb578bf0e28e9a96e332322b232eeee61980. This task does not claim its own live
Signing readback. The patch is checked against the accepted QA workflow bytes
9eaf61760c088d700b802c06bfff56825907e09f930406db1e59901de7157c88.

Signing delta consists of two files:
* .github/workflows/cloud-signing-prepared.yml
* scripts/qa/exact-run/input_delivery.py (new, QA-specific)

The included exact_run_delivery.py is an unchanged dependency/reference,
SHA256 df9b790588ea32c33bf2695471e143d1cbc3a7143ff1df0618eb43f4068c6c8a.
Do not replace its version or edit the issuer/owner workflows when applying this
QA-only patch. Existing signer/tag gates, all workflow execution switches,
permissions, 20-minute QA budget, original 60/1170-second clocks, artifact
retention, admission ledger and aggregate 270/55 MiB limits stay unchanged.

Supply contract
---------------

Two dispatch selectors carry BASE64 OF ORIGINAL EXTERNAL BYTES:
current_input_base64 and derived_profile_base64. Expressions enter step env
only, never executable shell text. Independently installed CURRENT_INPUT_SHA256
and DERIVED_PROFILE_SHA256 select the decoded bytes. They are not inferred from
the dispatch bodies. The bodies are non-secret inputs; no PFX/private keys,
credentials, environment dumps or sensitive arguments belong here.

The prepare helper writes only these fixed input targets:
RUNNER_TEMP/costflow-completed-qa-approval/current-input.json
RUNNER_TEMP/costflow-derived-approval/profile.json

Both destinations and both decoded selections are checked before writing.
Existing bridge JSON checks enforce 64 KiB per body, duplicate/nonfinite/object
rejection, and its exclusive writes reject replay. Frozen literal/ordinary path
checks reject symlinks, junctions and non-ordinary files. Input bytes retain
their original encoding and whitespace. Both files are read back and validated
by the frozen current_source_payload_input and owner policy functions before
the step publishes delivered=true. A failure can leave partial evidence; it
never produces success or resumes/overwrites that evidence. A new independently
authorized run requires fresh RUNNER_TEMP state.

The current input must remain enabled=false and carry the complete original
receipt index, immutable signing transport and explicit application source.
No accepted receipt, artifact ID, approval boolean or missing identity is
manufactured. Its binding.source must equal the original owner's profile.source
in full, and the independently selected application commit/tree/version.
The profile implementation commit/tree and code hashes must match the frozen
controller. Its root signing commit/tree/tag must match the current input.
Its original stage must match all four independently installed selectors:
DERIVED_OWNER_STAGE_SHA, DERIVED_OWNER_STAGE_TREE, DERIVED_OWNER_STAGE_REF,
DERIVED_OWNER_WORKFLOW_SHA256, with the exact existing owner workflow path.
Existing DERIVED_OWNER_RUN_ID/DERIVED_ARTIFACT_ID/DERIVED_ARTIFACT_SHA256 are
required and remain external selectors; original intake still authenticates
their official run/artifact provenance. Local source validation is not that
authentication.

Original profile tools retain their absolute paths, bytes and SHA256. Existing
owner checks read those identities before the challenge; this helper never
rewrites profile paths to fit the QA host. A mismatch rejects preparation.
External profile authority must already satisfy the original owner policy;
this QA helper neither creates that consent nor sets its flags.

Ordering and failure fences
---------------------------

Bridge/script preparation and both input deliveries precede the retained
challenge clock, original challenge creation and upload. The original approval
bridge and issuer packet stay unchanged. After successful exact-run delivery,
the verify helper independently rereads both inputs and the delivered QA
approval. It requires approval.profile_sha256 == DERIVED_PROFILE_SHA256 and the
same source/implementation, then reuses the original QA host/run/account/scope
check. This remains read-only and occurs before acquire/native trust. It must
finish inside the retained 60-second challenge and original batch budget.
No step starts a fresh approval clock.

Acquire, continuation, report selection and report upload all require successful
input preparation, exact-run delivery and profile cross-check, including their
explicit outputs. Leftover files or outputs after a failed/cancelled/skipped
step cannot admit a consumer. Original acquire/run/report and cleanup bodies
remain unchanged. CLI defaults disabled; sanitized stage/fixed error codes omit
input bodies, tool paths, identities and environment values.

Verification and remaining boundaries
------------------------------------

76 new focused checks passed, zero skipped, exit 0. They use actual frozen
JSON/path/current-input/owner-policy/QA-host validators with explicit synthetic
tools and account/platform doubles. A separate -I/-B CLI subprocess checks the
real clean frozen controller and original bridge hash. Ruff passed for the new
helper and two test files. Python AST checks passed. The existing PowerShell
7.5.4 parser accepted all ten workflow blocks. Its default cache initially hit
a read-only /home/agent path; the unchanged parser then used task-only /tmp XDG
cache/config/data paths with HOME unchanged. That is Linux syntax verification.
The two-file patch was applied and both target bytes independently read back.
The already accepted 114 bridge/21 integration/full product suites were not
rerun; all new checks concern this changed input path and wiring.

No external profile/current-input/approval was supplied or created here. All
unknown installation hashes, application/owner/ref identities remain blank.
No Actions, signing, native trust, real Windows/PG/Docker/production execution,
secrets download, dispatch, push, PR, tag or main update occurred. This is a local
review artifact, not Windows acceptance or operational authorization. Before a
future separately authorized Windows run, independently install and read back
the exact new QA workflow identity/pins, complete external input/profile/owner
stage identities, and matching original tool configuration; keep the existing
admission and native cleanup/intake gates. Windows path/native account/tool
behavior and real bounded approval handoff remain native verification duties.

See VALIDATION.json, the focused JUnit/exit and Ruff outputs for exact hashes and
results. QA-INPUT-DELIVERY.patch applies only the two Signing target files above.
