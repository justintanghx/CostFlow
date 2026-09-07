# CostFlow 2.3.0 user-reported bug repair

Baseline main/release ecee239e45fccb8d5aac7f53d0b3d313297501c3, tree f74c99ade83929d116fd9560c509b7cb51dc7fd5. Work branch codex/230-user-bugfixes in the existing clean release worktree (no additional worktree).

## Scope and current authority

User requests concrete fixes for the following 13 symptoms. Implement and validate from the original user path. Current task is bug repair, not a new release. Production reads are permitted; production writes/restarts/version-floor changes need explicit current authority. Preserve main, all existing user files, release assets and evidence. Prior complete-gate waiver applied to the 2.3.0 release; focused checks during this repair, final candidate gate once unless subsequently waived. Do not run repeated full gates.

Latest product requirement: after successful authenticated access, when cloud freshness/communication temporarily fails, show the last complete verified cache for the same user/org/authorized project/view as visibly stale and read-only. No cross-account reuse, no new edits/imports/download mutations from stale authority, no local business recalculation. Explicit permission/session revocation still blocks access. Raw flow fields retain source values and must never receive recognition warnings.

## Issue inventory

| ID | User symptom / required terminal | Status |
|---|---|---|
| B01 | Cost summary detail uses numeric code + English description; total row includes area-based indicators calculated from totals | focused_verified; integration_pending |
| B02 | Top Download opens the download controls directly; Tools has no duplicate download entry | focused_verified; integration_pending |
| B03 | 16970 Cypress project COST_CODE budget shows actual quantity/unit-price detail, not amount only | focused_verified; integration_pending |
| B04 | Raw process cost code stays source-faithful, recognition color/tooltip applies only to recognized code | focused_verified; integration_pending |
| B05 | Contract attribution renders meaningful contract names, dropdown linked to current project's applicable contract subcode | focused_verified; integration_pending |
| B06 | Unsupported older client can enter a real update path before authentication is blocked | focused_verified; integration_pending |
| B07 | Login dialog displays installed application version | focused_verified; integration_pending |
| B08 | Startup/project data load delay reproduced/measured and repaired | cache/proxy/sparse-path focused_verified; end-to-end performance_pending |
| B09 | Closing a detached view closes that view only, no global session termination | focused_verified; integration_pending |
| B10 | Source update completion, server computation/publication and client refresh delays/failures reproduced and repaired | redundant payment publication fixed; candidate/server validation_pending |
| B11 | Previously authenticated and authorized complete cached view remains visible read-only during transient cloud failures | focused_verified; integration_pending |
| B12 | Closing while loading cannot leave an invisible process blocking relaunch | focused_verified; integration_pending |

| B13 | Explain and reduce the measured source-to-derived database amplification without changing financial data or deleting production data | flat payment amplification fixed; metadata sharing/physical compaction proposed separately |

## Execution phases

1. Baseline / evidence / symptom-specific reproduction — complete for the bounded repairs; production end-to-end latency remains unverified.
2. Narrow shared-root fixes and focused regressions — complete; final integration review in progress.
3. Original user-entry verification — local actual Qt/API/PostgreSQL paths and protected S0043 source replay complete; installed production client and concurrent load acceptance remain outstanding.
4. Integrate and commit/push the verified repair checkpoint — in_progress. The full gate remains deferred: newly confirmed cross-project locking, API CPU work and global generation retries mean the performance repair is not yet a final candidate. Execute the full gate once the remaining concurrency implementation scope and source are stable.

## Errors and limits

- Initial root compatibility hunk referenced nonexistent GridRow.is_header; focused Qt tests caught it and it was corrected to source row_kind before proceeding.
- Two diagnostic SQL probes used incorrect JSON type helpers (object instead of array); read-only transactions aborted, no data changed. Budget export probe initially compared integer flags with Boolean; corrected to integer flags, no data changed.
- Main primary checkout has five protected untracked files; this branch uses the already-clean former release worktree.

## Architecture discussion added during repair

See docs/CLOUD_FACTS_CLIENT_VIEWS_PROPOSAL.md. The user asked whether server facts plus client display calculations can support desktop/Web and avoid waiting during imports. This is a design discussion alongside the active bug repairs. No complete architecture rewrite is claimed. Remaining current-code limits include dense payment_widget payloads, repeated terminal-job coverage metadata, and global publication/input-generation retry coupling. The proposed next-stage design must separate ordinary reads from jobs, use delta work and coherent project generations, and keep old complete data available read-only during updates.

The added five-user / three-batch scenario exposed specific current-code limits: financial ledger accounting locks five shared business tables; its CPU comparison runs directly in the API request process; publication compares global inputs and can retry due to unrelated projects. These are confirmed code paths, not a completed load test. The checkpoint must not be described as a release-ready performance cure or a passed concurrency acceptance.
