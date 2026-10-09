# Disabled V7 CI-binding preparation

This preparation proposes `costflow-unsigned-generic-v7`. It creates no tag,
registration, authority, dispatch, artifact, signing request or additional budget.
It is not release-ready or native qualification.

The immutable V6 reference remains commit
`363b7da6395b3bcd162b4ceb7cb2f4c8b4516454`, tree
`bcfd336f3e174ffddf4e4bb20ef295329bfb53d5`, tag
`costflow-unsigned-generic-v6`. Its policy and producer source are retained as exact
offline fixtures. The V6 accepted product CI fixture is the original policy-pinned
blob from `b882265acc430ed379bfb044cc3cc3f8bac5f5e0:.github/workflows/ci.yml`, SHA-256
`9e9f0fd4775fcb516d3559c6f0b18255aba0672974de49a720c4255bcd85ceac`.
The V6 control checkout's own CI and its older test fixture have different bytes;
neither substitutes for that accepted product CI pin.

The proposed binding uses the reviewed CI from
`a4ed8173b7170ee7659a60656acb0e40e51a2b6a:.github/workflows/ci.yml`:
46,225 bytes, SHA-256
`b1a8ce43ebf6f1b482089e58fa2fbf39aefea49a66b33b9092a4af217e38bbf0`.
Only the producer's `REF` and `CI_RULE.workflow_sha256` constants change. Every
function and class remains unchanged. The public candidate policy uses the
existing disabled template: `enabled=false`, all four authorizations false,
the proposed ref/hash and updated producer code hash. Its other fourteen code
hashes, limits, repository, scope and acceptance predicates remain unchanged.

The registered `.github/workflows/cloud-unsigned-generic.yml` is retained byte
for byte as V6. `registration-v7.prepared.yml` is outside the workflow directory
and changes only its two V6 ref literals; it is a future review template.

The latest same-source CI run must still be one successful attempt 1 where
all six required jobs succeed: `windows-a`, `windows-b`, `windows-c`, `postgres-server`,
`postgres-publication`, `postgres-coverage`. A skipped required job, older green run,
diagnostic run, cross-run stitching or different source cannot qualify. Source,
tree, locks and artifact identity remain bound by the original contract.

## Separate activation review still required

1. Freeze and review the final product source commit/tree after all product
   work is complete. This preparation leaves both final identities unspecified;
   the original producer continues to derive them from authenticated input.
2. Review actual latest same-source CI evidence with the exact new CI bytes and
   all six successful jobs in one attempt-1 run. Offline fixtures provide no
   real GitHub or native acceptance.
3. Separately review immutable V7 installation, its final code hash policy,
   registration template, and exact authority and resource batch before any
   enabling policy, tag or registered workflow change. This disabled candidate
   supplies no such authorization.
4. Retain the existing single-run, original-artifact and fixed handoff identity
   checks. Real build, signing, payload download and delivery remain outside
   this task.

The accompanying offline tests import the original V6 and candidate V7 functions
without invoking producer `main`, authenticate inert metadata and Git blobs, and
compare preserved rejection codes. They do not execute product recipes.

The retained V6 Ruff gate was also run from the fixed `095e488d` base. It reports
11 diagnostics in the unchanged archived `daily-diagnostic.standalone.py` and
therefore exits 1. Those exact 20,323 bytes match the already reviewed immutable
archive exemption (`0df2519d02b9ee7c0072174ad2b9617d29c4058e31734c780715c93596a26a53`)
from the reviewed CI candidate. No other touched source has a diagnostic.
This preparation preserves the original failed gate result and changes neither
the old gate nor its exemptions. The newer gate requires three further archive
paths absent from V6; they are not fabricated here. The historical gate mismatch
remains an activation blocker requiring separate review.
