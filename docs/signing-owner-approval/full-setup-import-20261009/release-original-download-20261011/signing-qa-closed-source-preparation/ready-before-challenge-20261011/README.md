# Closed ready-before-challenge implementation

This dated candidate supersedes only the six protocol/supplier paths listed in
[source-binding.json](source-binding.json). The earlier seven-path independent
review and unsigned Windows verification are reused. They were not rerun.
The incremental [patch](ready-before-challenge.closed.patch) applies to the exact
prior closed candidate bytes in that binding, after the previously accepted
closed preparation patch. It is not a claim to have installed a full Signing Git
commit/tree, nor does it grant any execution permission.

The original defect was that immutable issuer dispatch inputs required final
owner authorization, while that authorization required the future original QA
challenge. Queue, checkout and Python setup therefore happened after challenge
creation and could exhaust its 60 seconds. Moving only the clock would not fix
this dependency.

The existing bridge now performs this bounded sequence:

| Stage | Observable result and authority |
| --- | --- |
| QA prepares original inputs | Existing independently selected bytes remain unchanged. |
| QA publishes readiness request | Exact QA source/ref/run/attempt/SID, original job/batch start, input hashes and batch selector; `approval:false`. |
| Same independent issuer prepares | Source/runtime/read admission completes, request is authenticated and one readiness artifact is published; `approval:false`. No authorization input exists in its dispatch schema. |
| QA authenticates live ready issuer | Exact original request archive/hash, both pins and contexts, single issuer selection and fresh readiness are checked again immediately before retaining the original challenge clock. |
| QA creates/uploads original challenge once | Existing controller challenge schema and entrypoint are unchanged. Exclusive claim and non-overwriting artifacts reject replay. |
| Owner decides after original challenge | Owner supplies exact authorization/QA/outer JSON in one bounded, unedited, same-repository issue comment. Neither workflow generates approval bodies. |
| Same issuer validates and publishes packet | Original body bytes are preserved. Authorization and delivery receipt additionally bind the readiness artifact/source/run/attempt and authenticated owner-comment identity/hash. |
| QA authenticates completed issuer | It rereads owner material and original challenge, verifies packet/body hashes and original SID, then permits the existing input verification path. |

The issuer and QA perform only GET requests through the existing bounded HTTP
transport. The deferred comment channel uses GitHub's authenticated comment
`user`, `issue_url`, timestamps and body, with exact hash readback. Official API
contract: [GitHub issue comments](https://docs.github.com/en/rest/issues/comments).
Each read is capped; 100 comments, ambiguity, edits, unauthorized authors,
missing/changed identity, stale readiness, cancellation and timeout fail closed.
This task created no issue/comment and made no API write or permission change.
The new `issues: read` entries are declarations only in inactive nested
preparation files; permission and issue selection remain independent runtime
installation prerequisites. The comment envelope is limited to 64 KiB, so
oversized owner material is rejected rather than silently truncated.

Readiness freshness is independently limited to 60 seconds and ends once the
original challenge is authenticated. It never renews the original challenge.
Its creation must follow the exact request, and the challenge must follow fresh
readiness. The original challenge's 60-second local/artifact limits and the
1170-second original local/official QA batch limits remain. Every state wait is
bounded by those original clocks. The issuer's workflow hard timeout is three
minutes (formerly one): two sequential up-to-60-second handshake/decision
windows plus a limited setup allowance. This is a fail-closed, unqualified outer
cap, **not an observed duration, reservation or additional budget**. Fresh
admission must account for the changed cap before any activation or dispatch.

The bridge's new implementation identity is the preparation commit/tree carrying
these files. `96c23eed0ecbaa5be48df5050149ab666ddecbfa` still identifies only the
unchanged controller checkout loaded by the bridge; its identity is never reused
for these changed bytes. Exact file hashes and caps are in the binding and
[static validation](static-validation.json). Issuer/QA installation commit/ref
pins remain empty in disabled templates. Both job gates and owner authorization
remain false. No active `.github/workflows` file was modified.

[Focused tests](test_ready_protocol.py) are inert: fake GitHub metadata/archives,
simulated monotonic/UTC clocks and temporary JSON files only. They cover the old
ordering exhaustion, the complete corrected packet/receiver ordering, unchanged
original body bytes/clock, identity/ref/run/attempt/SID/hash substitution,
readiness expiry, missing/duplicate issuer, replay, edited/foreign/early owner
material, batch bounds, timeout and cancellation. They do not import controller
modules, contact GitHub, dispatch Actions, execute native code, access PFX or
mutate trust. Linux tests do not qualify hosted Windows cleanup or availability.

Product source remains `e1753a97b95ced195fe2ccb958d3cdc44ae0fe9d`, tree
`8ecb5d37db7643e8ae795536a4a84cde1944d805`, 2.4.7-rc.1. Original 2.4.6 remains
the install/recovery baseline. V7 registration coordination, same-source CI,
canonical producer evidence, current runtime outputs and actual owner custody,
signing/trust/outer grants remain separate outstanding work. This patch creates
none of them and does not enable the controller's false tool qualification gates.
