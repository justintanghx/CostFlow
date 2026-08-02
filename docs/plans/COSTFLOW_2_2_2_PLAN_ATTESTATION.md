# CostFlow 2.2.2 Plan Attestation

## Authority

- Plan: `docs/plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md`
- Plan SHA-256: `CB1AB9B41246E02A5715E58EEC45CAEBFBF1EE295A4D06D52D2893080D5DEAD5`
- User approval: explicit `PLEASE IMPLEMENT THIS PLAN` on 2026-07-19.
- Phase 7S approval: explicit `PHASE 7S — RELEASE GATE AND CERTIFICATION STABILIZATION` on 2026-08-02.
- Remaining-release supersession approval: explicit S0-only authorization on
  2026-08-02 for
  `C:\Users\thuai\.codex\attachments\ef965fb5-3117-4f03-b816-7e3808a5bc3b\pasted-text.txt`,
  bytes `37752`, SHA-256
  `312E5BEA2E2F5D728D12FFF2453CD773B889402247DC35BF6F4FACE2CA6F2A24`.
- R1 execution-order supersession approval: explicit `PLEASE IMPLEMENT THIS
  PLAN` on 2026-08-02, limited to the control-only landing window defined by
  `R1E12.A`; it does not authorize R1 executability recovery or qualification.
- R1 continuous-execution authority: explicit user approval on 2026-08-02 to
  supersede checkpoint-0018's readiness-attempt ceiling and stop action, land
  one separate control-only direct-successor commit, and then continue the
  existing R1 dirty tooling patch in this same sole-writer TASK through one R1
  terminal. Focused GREEN, canary GREEN, either commit, T freeze and R0 GREEN
  are not pause points. This authority does not authorize R2.
- Authorized S0 workspace: `C:\tmp\CostFlow-parity-53377312`.
- Authorized detached HEAD: `2c2d1d4143ce4afa35a1938da4e049e542764159`.
- Authorized tree: `58c96cdb9e0cce3406b304092e15a25c311a26e0`.
- Authorized HEAD ahead of local main: `501` commits. This explicit authority
  forbids refresh, checkout, merge, reset or reconstruction from local main.
- Stabilization intake HEAD: `aeb06a37e026b982473b822e19fbe518bae5aa58`
- Stabilization intake tree: `ee612fbdcdcb7c44758a63f6650f2a1e2ad3d762`
- Current state: `CERTIFICATION_TOOL_BLOCKED`
- P/T identity: both manifests are mandatory for every Phase 7S evidence item;
  evaluator-only files in `business_api/` and non-shipping `velopack_poc/`
  files belong to T and are excluded from P by the canonical path-level policy.
- Immutable predecessor checkpoint:
  `C:\tmp\costflow-phase7s-stabilization-aeb06a37-20260802-01\CURRENT_EXECUTION_CHECKPOINT.json`.
- The immutable recovery checkpoint is
  `C:\tmp\costflow-remaining-release-supersession-2c2d1d41-01\checkpoint-0018.json`,
  bytes `6054`, SHA-256
  `F8F03CEAC5ACAA6F16D9959267D11833CE0113236232A0CBD24B6C6114E64F4B`.
  Its terminal receipt is
  `C:\tmp\costflow-r1-executability-recovery-2d2f807c-20260802-01\CERTIFICATION_TOOL_BLOCKED.json`,
  bytes `13539`, SHA-256
  `E42C20247D2AF7C75BA118346C10AD95EF941378B4CECC93BAFC3B9FC0A3EDF4`.
- The checkpoint-0018 recovery patch is exactly the three existing dirty paths
  `scripts/phase9_staging_client_performance.py`,
  `tests/test_phase9_staging_client_performance.py`, and
  `tests/test_phase9_staging_client_transport_timeout.py`; its exact
  `git diff --binary --no-ext-diff` is `68516` bytes, SHA-256
  `87F675A158F848D03368F866645DC68FADAB697B4F3DD56D936A036C05D6C5A6`.
- Parity-candidate/release-final status: not yet reached.

The plan hash is the canonical UTF-8 logical-text SHA-256 used by the release
tooling: remove an optional BOM and normalize only CRLF/CR line endings to LF.
All other characters, whitespace, ordering and content remain binding.

This attestation records the approved outcomes and the current state machine.
Technical corrections that close an evidence bypass or make an already
approved fail-closed rule mechanically enforceable do not create a second plan.
Any change to business identity, overwrite/retirement semantics, Oracle
precedence, cloud-authority boundary, release hard gates, production endpoints
or release ordering requires renewed user approval.

## Locked semantics

1. PostgreSQL is the only shared-business authority. Shipping runtime has zero
   shared-business SQLite reads, writes, fallback, `SyncEngine`, `sync_queue`,
   dead queue, conflict inbox or client-side authoritative calculation.
   The only assignable roles are `super_admin`, `editor` and `guest`. Legacy
   `admin` and `special_editor` values canonicalize to `super_admin` and
   `editor`; they are not separate assignable roles. Every active user reads all
   non-hidden business data. Project and operation scope restrict editing only.
   Guests are read-only by default, but an explicit per-user rule may grant a
   normal business operation. PRODUCT determines exact hide/disable/server
   rejection behavior, and a denial is never a silent no-op.
2. Before Phase 9, Tencent Cloud is read-only and only when an existing
   source-binding failure makes an approved raw export necessary. All fixtures,
   mutations, jobs, recovery and performance work use disposable local Docker
   PostgreSQL.
3. The business Oracle is composite:

   - project-name/address, vendor-name and Cost Code recognition use exact
     2.1.27 commit `08a6e0c0662752ee8797a8a0af288ae02d3932a2`, tree
     `4edf410f21026441a88e772648a331e3187629db`;
   - all other mature calculation and user behavior default to exact 2.2.0 P1,
     tag `v2.2.0-phase9`, commit
     `265c93fef12035a72bce302b5893c74e7985a879`, tree
     `bf7be04e6233a6638cdacbd2206dafef0a1e9759`;
   - traceable approved 2.2.2 overrides apply last.

   The immutable 2.1.27 reference evidence is
   `old-reference-observations-r2.json`, SHA-256
   `EB534309F72E65D6AD203A62BAABAE5FB8E7467FA979913D0D3BA75BBC2B5627`.
   The old client is not rerun, modified, rebuilt or measured.

   Each rule carries an audit-only `reason` selected from exactly
   `RECOGNITION_BASELINE_2_1_27`,
   `CALCULATION_BASELINE_2_2_0_P1`,
   `APPROVED_2_2_2_OVERRIDE` or `CURRENT_CLOUD_ARCHITECTURE`.
   This value is unrelated to source payment/process/remark fields and does not
   participate in recognition, source identity, fingerprints, content hashes,
   amounts or business revisions. Code mechanically derives the rule's actual
   base→override order from the global Oracle order; callers cannot supply it.
   Git profiles carry exact version/commit/tree, non-Git profiles carry explicit
   nulls, and every approved override requires a concrete approval reference.
   A missing or blank `approval_reference` is fail-closed and makes the evidence RED.
   Top-level evidence still binds the current candidate H/tree.
4. Names and addresses are business authority. Project/vendor numbers are
   display-only. Stable UUIDs remain internal identities.
5. The mature P1 financial facts are evaluated per project and Cost Code:

   - contracted incurred is
     `max(contract commitment, attributed eligible payments)`;
   - uncontracted incurred is eligible payments, including refunds;
   - pending is `max(budget - incurred, 0)` per Cost Code before aggregation;
   - a proved project-level manual pending override has priority;
   - dynamic cost is `incurred + pending`;
   - remaining unpaid is `max(dynamic cost - paid, 0)`;
   - overrun/surplus use the same Cost Code-level lineage;
   - rows excluded from dynamic cost and all their payment children remain
     queryable but contribute to none of those financial/report totals.

   At most one current budget version is allowed; multiple versions are
   ambiguous and fail closed. A missing version uses active legacy budget rows,
   then zero, under the 2.2.0 P1 contract. A single current workbook total
   without recognized cost-code rows remains project-level authority; no
   synthetic allocation is permitted.
6. Users upload complete Ramp forms. The cloud recognizes exact existing,
   new, changed, retired and reactivated rows; users are never required to
   upload only an increment.
7. The two Ramp forms are one logical Ramp collection. `form_key` selects the
   header adapter and records provenance/retirement scope; it is not a separate
   business source or record-key namespace. The fixed focused inputs are:

   - `download1.csv`, `other_ramp`, 3,100 data rows,
     SHA-256
     `05F88BBC9A394442F4B34A0528CFC8FAE74C7628BFE5694E5BCF657DB565C3B6`;
   - `download2.csv`, `construction_ramp`, 520 data rows,
     SHA-256
     `E0C16E200573AE6EAA5E371607C3B90E5184DE5EE90C68BB3738ED58C4E095AA`.

   The fixed legacy Ramp snapshot contains 3,076 rows: exactly 3,075
   mechanically match `other_ramp`, `download1.csv` contributes 25 new rows,
   one legacy row remains unmatched with no manual modification, and
   `construction_ramp` has zero Link/identity/content cross-match. Before any
   Phase 3 confirmation, the runner revalidates the complete old-snapshot and
   two-file hashes, these `3,075/25/1/0` counts and the manual-state binding;
   any mismatch fails closed.

8. `Receipts Link` is required Ramp payment-parent evidence. Different Links
   never auto-match; the same Link may contain many fee rows. Optional
   `Transaction Link`, when present, must equal `Receipts Link`. Link text is
   never parsed for a UUID and never appears in clear text in `record_key`.
9. Ramp line identity is receipt-Link parent hash + approved nine-field
   canonical fingerprint + persistent global occurrence ordinal. Amount,
   External ID, Link, filename, row number, column position and unknown columns
   are not fingerprint identity. Three hashes remain separate:

   - `raw_row_hash`: complete ordered original header/value audit bytes;
   - `canonical_content_hash`: versioned business content for revision,
     idempotency and parity;
   - `canonical_fingerprint`: stable matching group only.

   Re-uploading an identical complete form may create an audit receipt but no
   business revision, source row, projection or job.
10. Source import never overwrites or physically deletes a manual overlay,
    split, recognition correction, revision, audit or restore history.
    Retirement makes overlay history inactive. Amount-only proportional rebase
    requires strict one-to-one identity, nonzero old amount, conserved manual
    leaves, no duplicate ambiguity and a previewed user confirmation.
    Resolution of an ambiguity first creates a refreshed preview with a new
    token/plan hash and explicit per-leaf result; it cannot write on the first
    unresolved preview.
    One confirmation of a complete preview authorizes every listed same-form
    retirement and `manual_overlay_impacts` entry. There is no second
    retire-only confirmation UI; an incomplete preview is implementation RED.
11. The frozen authoritative source snapshot is:

    ```text
    Speed    24,295
    Payment   2,770
    Ramp      3,620
    Total    30,685
    ```

    Existing split count and hash are runtime-derived, never hard-coded.
12. BUSINESS evidence must compare the composite Oracle with the actual
    shipping 14-view runtime surface. Producer-synthesized views are diagnostic
    only. Gate/evidence validation reconstructs canonical surfaces from raw
    rows, presentation/widget payloads, financial contract and manifest.
    Missing correctness fields, duplicate/missing identities, widget/row drift
    or any declared/recomputed hash mismatch is technical RED. The single
    `runtime_presentation.v1` contract preserves source/entity identity,
    hierarchy, merge/span and footer ownership from provider through Qt/Gate;
    structural drift fails closed. A bounded derived-row cache may reuse only
    the same exact organization/view/projection-revision/scope identity after
    metadata revalidation and can never authorize an old revision.
13. `payment` and `metrics` bind their distinct native runtime rows;
    `project_budget` and `cost_report` bind their distinct widget payloads.
    None may clone `cost_summary`, and missing identity/structure or required
    row/widget reconciliation is technical RED. Cloud manifest/snapshot and
    both clients must have identical revision/hash bindings; Legacy and Cloud
    revision numbers need not be numerically equal when their canonical
    business surfaces are equal.
14. All formal evidence binds one commit, tree, source archive, migration
    ledger, 30,685 snapshot, fixture/runtime manifest, Oracle profile and
    database fingerprint. Linux collectors rehash scenario and Gate and validate
    their embedded producer descriptors. Windows host acceptance independently
    reopens and rehashes every producer input. No evidence-root/path-remap
    manifest is introduced.
15. BUSINESS, PRODUCT behavior and FULL-CLOUD must all be GREEN on the same
    Phase 3 exact H and snapshot. FULL-CLOUD proves 63/63 mutations, 10/10 jobs,
    11/11 Qt imports, 14/14 views and zero local shared authority. The same real
    Qt chain records shared-business SQLite read/write/fallback counters as zero
    and proves the authority guard rejects an attempted shared-business access.
16. Application restore and the complete formal performance fan-in run before
    that same exact H receives release-final status. `clean parity candidate`,
    `parity candidate` and `release-final` are validation states of one commit,
    not intermediate commits, archives or packages. AMBER does not freeze or
    release. Any tracked performance repair creates one replacement H only
    after the complete available root-cause fan-in, and invalidates all
    previous same-H terminal/recovery/performance evidence.
    Application restore dynamically generates and re-hashes the complete
    expected CostFlow business-table set from migration 042 and the expected
    manifest; no fixed table count is accepted.
17. The unique complete quality gate and unique no-cache signed build run only
    after performance GREEN on the exact H in release-final state. No
    intermediate 2.2.2 installer is built. The single build invocation emits
    the complete immutable asset set, including required Full Setup. Signed GUI acceptance launches
    and hashes the actual signed process image. The signed process itself runs
    the Qt/QTest actions and returns a random challenge; an outer witness
    independently verifies PID, image path/hash, Authenticode, challenge and
    action receipt. A neighboring descriptor or source harness cannot
    substitute for it.
18. Production access is forbidden until all Phase 8 gates are GREEN. Phase 9
    requires production DB, service source/image, environment, Compose, Kong,
    feed and firewall backup receipts whose identity, size, hash, reference and
    readback are verified before the first production write. It deploys the
    exact release-final H, applies migration 042 and reads back the migration
    ledger and schema identity, verifies the four public entries, executes the bound
    close→verify→reopen→verify→close→verify 8443 sequence, uploads version
    assets and `releases.win.json` last, and completes no-cache size/hash
    readback before raising and reading back `MIN_CLIENT_VERSION=2.2.2`. It then
    performs post-promote smoke, fast-forwards `main`, creates annotated
    `v2.2.2`, creates/readbacks the GitHub Release and only then emits
    `terminal.ready=true`. Public 8443 is closed at completion.
    If asset upload, tag push, GitHub Release creation or release-asset upload
    is interrupted, execution first performs read-only same-identity readback
    and resumes only missing steps when commit, annotation, size and SHA all
    match. It never recreates or overwrites existing objects; any mismatch
    fails closed.

## Current phase binding

Phase 2–6 are frozen historical outcomes. Phase 7, Phase 7R, Phase 7S and the
old exact-H campaign are closed. Their receipts and terminal verdicts remain
immutable and cannot be rerun, rewritten or treated as GREEN by a successor.
The current authority is the appended
`REMAINING RELEASE PATH SUPERSESSION — REVISED`, including its
`FINAL EXECUTION ERRATA`, `R1 EXECUTION ORDER ERRATA`, and
`R1 CONTINUOUS EXECUTION AUTHORITY`, at the canonical plan SHA above.

The present authorization first requires a control-only direct-successor commit
containing only the canonical plan and this attestation while preserving the
three checkpoint-0018 recovery paths byte-for-byte and unstaged. After its
immutable successor checkpoint is written, the same TASK must continue the
existing R1E3 tooling patch through focused verification, two consecutive
same-candidate real four-operation canary GREEN runs, final tooling commit and
T freeze, one R0 revalidation, one formal R1 and one R1 terminal. It does not
authorize R2, formal composite, source-archive generation, package, deployment
or production operations.

This continuous execution starts only from exact dirty detached HEAD
`2d2f807cbff63a76bbcab6446ab218d67734d388`, tree
`867c0511db0b4d74f7b5a1e92173019a35940373`, P
`63571feecc46eb21e7fd4aa94e862a49e74b99d6bb738097537369cc18f4b1c1`,
working T `51c4ecc0d8320f184aebb2a8d8173a408415120d38aec04a1018384bad31af07`
and immutable checkpoint-0018 above. Local main is not a candidate baseline.
Existing global P/T policy `costflow.phase7s.pt.v3` remains authoritative; both
the control and tooling commits must preserve P exactly. While
`formal_R1_started=false`, preflight failures, failures before the matrix and
`primary_operations=0` remain tooling engineering and do not consume a fixed
formal budget. Execution stops only at the R1 terminal or an explicitly listed
continuous-execution hard stop, and never enters R2 under this authority.

## Release binding rule

This tracked attestation does not attempt to contain the SHA-1 of the future
commit that contains itself. Release identity is recorded in immutable
release-time artifacts, avoiding an impossible Git self-reference.

Every formal evidence item carries and cross-validates:

```text
release_version
commit
tree
source_archive_path
source_archive_sha256
migration_ledger_hash
canonical_snapshot_sha256
fixture_manifest_sha256
runtime_manifest_sha256
oracle_profile_hash
database_fingerprint
```

The fixed release sequence is:

1. one exact H and one source archive after Phase 3 GREEN;
2. one same-H BUSINESS → PRODUCT → FULL-CLOUD chain;
3. one same-H application restore, candidate audit and complete performance
   fan-in;
4. performance GREEN marks that same exact H release-final;
5. one complete quality gate;
6. one no-cache build invocation producing one immutable signed asset set,
   including Full Setup, and actual signed-image GUI acceptance;
7. one production deployment/public-ingress/feed-last/post-promote chain;
8. `main` ff-only, annotated tag, GitHub Release/readback, with same-identity
   read-only resume after an interruption;
9. immutable terminal manifest with `ready=true`.

A real RED is first collected as one complete root-cause batch. If tracked code
changes, the old H and every BUSINESS, PRODUCT, FULL-CLOUD, restore,
performance, quality, build and signed evidence item are superseded; identities
may never be edited or pasted onto a new H.

Until the annotated tag and immutable terminal manifest bind every required
artifact to one release-final H, the product is not the final CostFlow 2.2.2
release.

The two external terminal anchors are the annotated `v2.2.2` tag and the
immutable promotion manifest. Release tooling must prove that source commit,
tree, archive, migrations, signed assets, deployed source, promoted feed,
`main`, tag and GitHub Release all resolve to the same final commit.
