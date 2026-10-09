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

The current product candidate awaiting acceptance is commit
`6544023f6ffcd6eb42182856f437b5bd10f9aae1`, tree
`c09c1616b26d812f4a5e34a62239e31a29c9c580`, on
`prep/cloud-chain-integration-20261009`. Its CI remains the exact 46,225-byte
definition and SHA-256 above. Independent final review is in progress; published
source/tree identities do not establish CI or native acceptance. This record
grants no tag, installation, registration, Actions run or enabling authority.

## Separate activation review still required

1. Complete independent final review of the current product candidate before
   treating its source commit/tree as accepted. The original producer continues
   to derive and validate product identities from authenticated input; the
   candidate identities above are preparation metadata, not execution pins.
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

An additional repository review for this preparation ran the retained V6 Ruff
gate from the fixed `095e488d` base. It reports 11 diagnostics in
`docs/rehearsal/daily-file-diagnostic-preparation-20261003/daily-diagnostic.standalone.py`
and exits 1. The unchanged archive is 20,323 bytes, SHA-256
`0df2519d02b9ee7c0072174ad2b9617d29c4058e31734c780715c93596a26a53`.
The other 108 touched source paths have no diagnostics. The original exit-1
reports and diagnoses are retained as a known historical repository-check
failure. Producer startup and registration neither invoke this fixed-base scan
nor consume its report; it is not an independent activation requirement.

The reviewed new product CI runs Ruff in Windows A: `python -m ruff check tests`
and `scripts/check_touched_ruff.py --base $base --head HEAD`. Its base is selected
with `git describe --tags --abbrev=0 --match 'v[0-9]*' HEAD^`, and the gate code
comes from the product source. The gate reviewed at
`a4ed8173b7170ee7659a60656acb0e40e51a2b6a` has SHA-256
`7fe62a39b16222de6817058476209652ee24190e6fc75a1c1a64d73c0209e539`.
It validates the four existing fixed archive paths, sizes and SHA-256 hashes in
the selected commit and worktree, rejects deletion or byte drift, and separates
those exact archives from maintained-source Ruff. Maintained-source incremental
checks and test Ruff remain intact. This preparation changes no gate, exemption
or archive and does not fabricate the three later archive paths absent from V6.
Actual final same-source CI must still satisfy the existing latest-run,
attempt-1 and all-six-required-jobs-success contract; this historical local
failure neither replaces nor adds to that qualification requirement.
