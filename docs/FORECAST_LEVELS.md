# Pending cost and budget variances by Cost Code level

The user's 2026-10-22 rule applies to every acquisition channel and current
desktop/server/report path: pending cost, budget overrun and budget surplus are
calculated and displayed only at levels 1 and 2. Level 3 carries `null` (blank),
including when an old level-3 pending override exists. A hidden level-3 amount
must not affect an ancestor, project total or dynamic-cost calculation.

`three_cols_by_level` enforces the rule in the shared calculation. Incurred,
source budgets, contract amounts and attribution keep their existing rules.
Level-2 pending locks propagate their delta to an unlocked level 1; a locked
level 1 remains independent. Project/footer pending and variances take level 1
once, because level 2 describes an overlapping scope.

## Editing and retained history

Local override service, SQLite/PostgreSQL typed writes, desktop editor and
runtime edit descriptors accept pending writes only at levels 1 and 2.
Clearing either valid level still persists an explicit zero lock. Remarks and
the separate manual-incurred field retain their existing capabilities.

Existing level-3 override rows and audit/history exports are retained. Legacy
settings migration preserves those rows but current effective reads omit them.
No deletion, destructive migration or production rewrite is part of this patch.

Current financial fact schema is `costflow.project_cost_code_financial_fact.v16`
(v14 introduced this level rule; v15/v16 fix project-footer recognition).
Current report snapshots use schema 7; old snapshots 4/5/6 remain frozen, and
pre-4 normalization retains its former formula and display policy. Historical
snapshots are evidence of their capture time, not current calculation inputs.
The old third-level calculation option is confined to pre-4 normalization.

## Verification and release boundary

Focused checks cover shared calculation, source amount preservation, server
override replay, inactive level-3 history, active level-1/2 SQLite persistence,
PostgreSQL typed rejection, current desktop Payment/Excel blanks, level-2
variances, editor capabilities and non-duplicated totals. A synthetic real
PostgreSQL check commits level-1/2 writes and clears, rejects level 3, retains
its stored history and verifies the committed result using another connection.

This is an independent forward-port increment after d232. It does not enable
API/nightly production operation. The integration/release owner must include
the shared server and desktop changes together, rebuild current financial
projections under the new schema, and run the retained release gate. No SQL
migration is added. This evidence does not complete original API milestone M2.
