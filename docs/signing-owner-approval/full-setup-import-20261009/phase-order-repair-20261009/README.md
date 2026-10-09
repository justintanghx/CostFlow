# Full Setup phase-order repair — disabled

Repair base `c7ee07dca97fd86e0c5557fc4b7a31e88704b63a`, tree
`c1d5c0efa9d706de56b643dce8e7e0279ff2ee3a`, on the same ordinary preparation
branch. The earlier reviewed code could not complete through its public pack API:
the fixed pre-pack plan SHA covered a pack seal whose UUID and event hashes only
existed after packing. Editing the plan afterward broke its SHA. The previous
entry test substituted the completion implementation and missed this contradiction.
Earlier patch/sourcehash/test evidence is retained without rewriting it.

The fixed v2 input policy now pins the existing inner checkpoint descriptor,
source/version, code/locks/public inputs/native verifier tools and exact expected
unsigned/signed Full Setup byte identities. It has no `pack` field or precreated
native result. Preflight binds that policy to the inner controller before packing.
After the one pack returns and real `wrapper.finish` verifies its live state,
`full_setup_completion(sealed_pack)` receives a detached public copy of the
actual fresh seal. It selects a separate public completion descriptor
`{path, bytes, sha256}`; it is not a signer or credential API. Callers can then
select the exact native-result artifact using those now-known execution identities
without modifying the original policy. Completion work does not renew the shared
deadline.

The completion JSON has exactly `schema: costflow.full_setup_completion.v1`,
`policy_sha256`, `pack` and `result`. Its selected SHA is checked, its policy SHA
must equal the original fixed SHA, and its complete seal must equal a newly
recomputed `wrapper.finish` from the same protected controller. The native result
must bind the canonical identity of the original policy SHA, actual full seal
(including UUID/event hashes) and expected unsigned byte identity. That dependency
is formed only after packing. The result still requires exact source/role/unsigned/
signed identity and all retained cleanup assertions; actual native signature,
immutable PE, complete three-file/nested-package and final-copy checks remain.
All later readbacks re-read both immutable policy and selected completion. A
copied old seal, old native result under a fresh seal, substituted public input,
plan edit or receipt drift rejects. No placeholders represent future identities.
Old v1 plans reject rather than being reinterpreted.

The replacement integration test calls the real public `pack_verified_payload`
and real policy/completion/Full Setup functions. It does not replace `finish`,
policy loading, completion validation or the Full Setup implementation. Only
external dotnet/vpk, compiler/extractor and native verification use explicit inert
doubles. The retained fixture also supplies synthetic first-stage handoff
authentication and a fixture-only Velopack tool lock; it proves no real producer
authorization. It pre-fixes the policy SHA, starts a genuinely new controller UUID,
completes one inner pack, selects the actual seal afterward and completes the
outer pipeline with the unchanged policy SHA. Negative runs reject the previous
seal, a previous native result under the current seal, and script replacement
after packing. The old result run preserves failure diagnostics and proves
temporary cleanup. Existing related synthetic contracts are retained and adapted
to the two-stage schema; no old complete suite was rerun.

All default authority switches remain false and both Windows tool locks remain
pending/disabled. No new tool version/hash, signing permission, key/trust access,
Actions, tag, PR or release is introduced. Actual native Windows compile,
extraction/version/signature/Job qualification and wrapper signature production
remain pending. This fix establishes the offline integration path, not real
signing or full cloud acceptance.

`repair.patch` is a zero-context exact diff from the repair base; use
`git apply --unidiff-zero`. `sourcehash.json`, `validation.json`, `focused-gate.xml`,
`focused-gate.log` and `static-check.log` bind this repair's actual source/checks.
No domain code changed, so `gen_docs` and unrelated product/DB/GUI checks do not
apply. Preparation outputs retain the existing 7-day/archival lifecycle.
