# 2.4.7 write-path incident matrix (2026-10-21)

This is the incident scope, not a claim that every operation has been retested. The frozen deployed source is `970eceacf689a8aeb6b4dfbcaff3b85273e333b8`; this worktree is an unpublished hotfix candidate. User-visible edits on two 2.4.7 computers remain broken in production.

## Shared path and observed breaks

Grid/delegate/action → `cloud_authority.py` cell/action batch → personal pending edit/history → `/mutations` or `/mutations/batch` → `PostgresBusinessRepository`/worker → projection → verified snapshot/readback. The server's typed mutation registry (`MUTATION_HANDLERS`) contains 65 operation/entity pairs across 27 entity types; `authority_mutation_scenarios.py` asserts that its fixture registry covers exactly those 65 pairs. This is a **static coverage inventory**, not 65 passing live tests.

| Boundary | Status | Evidence / next acceptance |
| --- | --- | --- |
| 2.4.7 desktop identity | Verified for development PC; user confirmed second PC | Local 2.4.7 boot at 11:43:58 UTC; user directly reports both affected. |
| Editor / action emits request | Failing for at least some attempts | UI can display an unsent new value. Permission refresh can repaint and clear selected contract; blank metadata revision can clear the grid and return success with zero HTTP. Candidate has targeted real Qt regression tests. |
| Personal pending gate | Suspected cascading blocker, not yet request-ID-correlated | Local encrypted pending history updated at 11:46:24. A 500 is not cleared; subsequent edits can be stopped before HTTP. Do not decrypt, clear or replay a user's pending item without verified server outcome. |
| HTTP and database transaction | Confirmed production failure | 11:46:26 UTC `/mutations` returned 500: runtime role denied `cloud_cost_code_overrides` during `SELECT ... FOR UPDATE` before commit. Only this table lacked routine INSERT/UPDATE among 28 surveyed write tables; isolated real-role PostgreSQL red/green test passed with staged migration 089. Production migration not applied. |
| Worker, projection and independent client readback | Passed for representative cost code and split amount; exact pending cost still incomplete | Isolated `test_cloud_edit_responsiveness_postgres.py` ran two real Qt windows over loopback HTTP/SSE and PostgreSQL, verified code and amount from the other runtime and successful worker projection. It does not exercise the subject pending-cost cell, contract deletion, all fields or cold restart. |

## Entry groups requiring representative end-to-end coverage

| Entry / typed entities | Shared path or separate path | Current evidence |
| --- | --- | --- |
| Main grid and project/subject/flow grid cells: amounts, pending cost, recognized cost code, recognized supplier, descriptive fields, project and vendor names | Shared cell delegate, typed commands, personal history; `flow_amount_override`, `project_cost_override`, `cost_code_override`, `vendor_resolution_override`, `project_profile`, `project_master`, `vendor_master`, `cell_state`, `custom_cell_value` | Production examples fail. Pending cost real-role PG test passed; two-desktop loopback client→HTTP→PG→worker→SSE→other-client read passed for recognized cost code and split amount. Exact subject pending cost, supplier, all writable conversions and cold restart remain untested end to end. |
| Contract register: header and line edit, assignment, vendor resolution, insert/delete/restore | Action/batch path; `contract_ledger`, `contract_ledger_line`, `contract_row_override`, `contract_vendor_resolution_override` | Contract delete selected header/line identity and revision targeted Qt tests passed; no full persisted delete/readback yet. Never test by deleting a real user contract. |
| Split row, off-process costs/payments, cost report, financial ledger, budget version | Typed single/batch commit; `split_row`, `off_process_cost`, `off_process_payment`, `cost_report_snapshot`, `financial_ledger`, `project_budget_version` | Static registry covered; incident end-to-end untested. Need one each independent transform/transaction and revision/readback, plus field mapping cases. |
| Master and configuration actions: project/vendor master, project mapping, cost-code dictionary, custom column, column preference, knowledge, reconciliation, AI result, source version | Typed mutation path, some independent permissions; corresponding entities in 65-key registry | Static coverage only for this hotfix. Need representative insert/update/delete/restore and permission denial without silently dropping changes. |
| Undo/redo and retry of pending edits | Personal history plus typed restore/replay/compensation | Focused pending-history tests passed previously; no new real HTTP→DB→readback proof. Must not accidentally replay existing encrypted user pending item. |
| Source delta and file import/confirm/cancel | Distinct `/source/delta*` and `/imports/files*` paths | Not exercised in hotfix. Separate idempotency, worker and projection test needed; ordinary cell tests do not cover import. |
| Session/auth and permission renew | Cross-cutting precondition for every write | Real Qt selection loss repro fixed in candidate; Lark one-hour fixed TTL and indeterminate group pagination denial found, fixes under regression test. Explicit revocation must remain denied. |

Acceptance means a request with a recorded client mutation ID reaches the API, commits under the actual runtime role, its job/published projection succeeds, and the same value survives view switch and a fresh client read. The user-provided examples are required cases, not the whole matrix. No production test data is changed for this matrix.
