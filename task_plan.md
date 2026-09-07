# CostFlow 2.3.0 user-reported bug repair

Baseline main/release ecee239e45fccb8d5aac7f53d0b3d313297501c3, tree f74c99ade83929d116fd9560c509b7cb51dc7fd5. Work branch codex/230-user-bugfixes in the existing clean release worktree (no additional worktree).

## Scope and current authority

Current user approval (after checkpoint 1b3749c4): implement the complete cloud-facts/client-display and project-isolation proposal, and finish every originally reported symptom. This is active implementation authority, not a proposal awaiting approval. Continue on the existing task branch. It does not authorize production database cleanup/deployment, signing or release changes. The original source code checkpoint is 76d13cc1; the latest clean starting commit is 1b3749c4ea61cba40e5f838b4d916adef2bfc362, tree704642d74d1ab8eb478c134678fe0fe76c7f9663.

User requests concrete fixes for the following 13 symptoms. Implement and validate from the original user path. Current task is bug repair, not a new release. Production reads are permitted; production writes/restarts/version-floor changes need explicit current authority. Preserve main, all existing user files, release assets and evidence. Prior complete-gate waiver applied to the 2.3.0 release; focused checks during this repair, final candidate gate once unless subsequently waived. Do not run repeated full gates.

Latest product requirement: after successful authenticated access, when cloud freshness/communication temporarily fails, show the last complete verified cache for the same user/org/authorized project/view as visibly stale and read-only. No cross-account reuse, no new edits/imports/download mutations from stale authority, no local business recalculation. Explicit permission/session revocation still blocks access. Raw flow fields retain source values and must never receive recognition warnings.

## Issue inventory

| ID | User symptom / required terminal | Status |
|---|---|---|
| B01 | Cost summary detail uses numeric code + English description; total row includes area-based indicators calculated from totals | actual PG/HTTP/Qt/export verified |
| B02 | Top Download opens the download controls directly; Tools has no duplicate download entry | actual Qt entry verified |
| B03 | 16970 Cypress project COST_CODE budget shows actual quantity/unit-price detail, not amount only | protected S0043 replay and PG/HTTP/Qt verified |
| B04 | Raw process cost code stays source-faithful, recognition color/tooltip applies only to recognized code | actual PG/HTTP/Qt verified |
| B05 | Contract attribution renders meaningful contract names, dropdown linked to current project's applicable contract subcode | actual API/PG/worker/Qt and per-split undo verified |
| B06 | Unsupported older client can enter a real update path before authentication is blocked | pre-auth/426/TLS paths verified; historical clients without this entry still need Full Setup |
| B07 | Login dialog displays installed application version | actual Qt entry verified |
| B08 | Startup/project data load delay reproduced/measured and repaired | local cache/facts/concurrency verified; production performance unmeasured |
| B09 | Closing a detached view closes that view only, no global session termination | actual Qt lifecycle verified |
| B10 | Source update completion, server computation/publication and client refresh delays/failures reproduced and repaired | actual PG/API/worker publication, failure and cancellation verified |
| B11 | Previously authenticated and authorized complete cached view remains visible read-only during transient cloud failures | actual Qt cache, identity, edit fences and child-window paths verified |
| B12 | Closing while loading cannot leave an invisible process blocking relaunch | isolated real process close/relaunch verified |

| B13 | Explain and reduce the measured source-to-derived database amplification without changing financial data or deleting production data | compact facts and shared metadata implemented; local migration rollback verified; no production compaction |

All rows remain subject to the final integrated candidate gate and future deployment. Local validation is not a claim that the installed production application has changed.

## Historical checkpoint phases (76d13cc1)

1. Baseline / evidence / symptom-specific reproduction — complete for the bounded repairs; production end-to-end latency remains unverified.
2. Narrow shared-root fixes and focused regressions — complete; final integration review in progress.
3. Original user-entry verification — local actual Qt/API/PostgreSQL paths and protected S0043 source replay complete; installed production client and concurrent load acceptance remain outstanding.
4. Integrate and commit/push the verified repair checkpoint — in_progress. The full gate remains deferred: newly confirmed cross-project locking, API CPU work and global generation retries mean the performance repair is not yet a final candidate. Execute the full gate once the remaining concurrency implementation scope and source are stable.

## Approved implementation continuation

5. Compact authoritative project facts and financial summaries; client five-view generation; one shared terminal-coverage record and current+rollback retention — implemented; real PG/HTTP/client Qt and storage migration rollback verified.
6. Project/dependency-scoped mutation, computation and publication; bounded two-lane work, short global publication lock, project financial identity, scoped FLOW cursor and batched read barriers — implemented; pure-note no-financial-compute verified through actual API/worker/client and undo.
7. Financial-ledger CPU off the API loop; separate read/compute/validated commit, protected positive/absent matches, Ramp closures, manual overrides, undo and scoped notifications — implemented; actual PG/API regressions verified.
8. Original user-entry audit — B01–B05 reverified through new facts/Qt chain; B06/B07 login update+diagnostic verified; B09/B11/B12 retained lifecycle/cache checks. Final integrated gate pending; installed production application remains unchanged.
9. Actual isolated PostgreSQL/API/worker five-account/five-project and three-batch workload, 409/403/cancel no-drift, 40k SplitEngine and 10003-leaf concurrent fact reads — verified within documented local measurement boundaries. No production performance claim.
10. First integrated candidate ed544e1f was pushed; its full gate failed35 cases (19A/1B/15C). Corrective source and fixture changes have focused terminal evidence; the original failed receipt is retained. Standards/Spec hard findings, including independent notification-scope validation, are closed. Corrected candidate freeze, push and complete retained gate remain; generated costflow structure is unchanged since the one generation pass.
11. Corrected candidate c663834a was pushed. The second gate found five A failures and was stopped during B after the final audit confirmed a ledger mixed-generation input gap. Its failed receipt is retained; B/C are not claimed complete. Shared ledger readiness and coherent supplier aliases are now repaired; all11 new cases and affected PostgreSQL/Qt paths have focused passing evidence. Budget encoding is isolated and replay/lease fixtures have105 passing checks. Freeze/push the final corrected candidate and finish the retained full gate.
12. Candidate2820e1ab completed the retained gate: A5473 tests/26 subtests passed with one existing opt-in skip; B715 checks passed; required C257 passed and2 failed with zero skips. Both actual business paths are repaired: project history24 passed, concurrent ledger/window4 passed and final ledger/source/background25 passed. Independent review also found and closed double-project vendor publication mutual blocking: affected PG12 passed, final code/amount two-project2 passed, related unit115 passed. Candidate-query resource amplification and master classification findings are closed; global vendor retag cost remains disclosed. Source is frozen for commit/push and the complete retained candidate gate. Completion remains conditional on that gate.
13. Candidate96088057b3128e84e57895471d7dcfc492e29542 (tree466e105383485f867ad9e7cadb1f1dbf18e51a9f) passed the complete retained gate, exit0: A5478 tests+26 subtests, one existing opt-in oracle skip; B715 and required C268 all passed with no skips. Receipt134f838b7eba and all artifact hashes verified; temporary local login removed. Final scale properties nevertheless showed10003-leaf publication62.573s and first local cost-code materialization6.856s. Functional GREEN did not close performance; subsequent work used focused profiling rather than repeating the full gate.
14. Server checkpoint d1e58523194870394b4f290c0cd0dc3cca19172f (treefa3233cdac426f9cb9728b6eeb66f8bfed50411e) is committed/pushed. Same-transaction query comparisons prove coverage27.836s→0.936s and cost-scope15.136s→0.768s, with all10002/10003 result rows and fields hash-identical. Existing indexes now receive exact record predicates; no index/migration/statistics shortcut. Encoder4.308s→3.158s keeps byte-identical decoded JSON with bounded buffers. Encoder14, coverage/ledger14, analysis62 and actual PG/HTTP/Qt2 focused checks pass. Desktop derived-cache150 focused checks pass, but full worker/GUI measurement exposed repeated validation and5.52s synchronous grid preparation. Continue the authorized narrow private-validation reuse and background grid preparation before freezing the final desktop candidate; the prior full gate does not cover these new hunks.
15. Final desktop performance slice is implemented and frozen. A private fully validated cache template retains per-read scope/session/epoch/preferences and original row validation; background preparation uses a plain GUI-captured context and generation/cancellation guards. Same cached-to-fresh data installs only once; changed source/preferences/context rebuilds. Final focused coverage passed165 distinct cases (runtime144, real MainWindow4, readonly cache8, editing4, process/window lifecycle5). Standards and Spec independent reviews passed after closing cache-after-close and non-fact lock findings. Fixed10007-row synthetic GUI installation improved5.547s→0.361s; whole warm worker9.575s and maximum worker-period heartbeat1.003s remain explicit local limits. Generate documentation, commit/push this stable shape and run its retained final integrated gate; previous gate evidence remains bound to96088057.

Original user numbering had two issue4 entries; the actual twelve symptom groups map to B01–B12 above. B13 tracks the subsequently requested storage/performance explanation and repair, not an extra substitute for a user symptom.

Ownership: ui_display_repairs owns compact payment/widget and proposed local facts assembler; audit_original18 owns compute/flow/project job orchestration; budget_contract_repairs owns ledger accounting CPU/concurrency. Root owns project-analysis publication/input dependency contract, runtime storage normalization and integration. Agree shared contracts before overlapping edits.

## Errors and limits

- Initial root compatibility hunk referenced nonexistent GridRow.is_header; focused Qt tests caught it and it was corrected to source row_kind before proceeding.
- Two diagnostic SQL probes used incorrect JSON type helpers (object instead of array); read-only transactions aborted, no data changed. Budget export probe initially compared integer flags with Boolean; corrected to integer flags, no data changed.
- Main primary checkout has five protected untracked files; this branch uses the already-clean former release worktree.
- Continuation discovery tried a nonexistent runtime_projection_store.py and a literal wildcard path; no files changed. Use rg --files before selecting runtime store modules.

## Historical architecture findings before the approved continuation

See docs/CLOUD_FACTS_CLIENT_VIEWS_PROPOSAL.md. The user asked whether server facts plus client display calculations can support desktop/Web and avoid waiting during imports. This is a design discussion alongside the active bug repairs. No complete architecture rewrite is claimed. Remaining current-code limits include dense payment_widget payloads, repeated terminal-job coverage metadata, and global publication/input-generation retry coupling. The proposed next-stage design must separate ordinary reads from jobs, use delta work and coherent project generations, and keep old complete data available read-only during updates.

The added five-user / three-batch scenario exposed specific current-code limits: financial ledger accounting locks five shared business tables; its CPU comparison runs directly in the API request process; publication compares global inputs and can retry due to unrelated projects. These are confirmed code paths, not a completed load test. The checkpoint must not be described as a release-ready performance cure or a passed concurrency acceptance.
