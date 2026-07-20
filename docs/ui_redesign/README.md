# CostFlow UI Redesign Documentation

This folder contains the frozen design documents for the CostFlow interface and
data redesign.

- `DATA_DICTIONARY.md`: field keys, terminology, source columns, formulas and
  audit strategy.
- `SUPABASE_SCHEMA.md`: authoritative PostgreSQL schema, migration-only local
  inventory, audit keys and RLS principles.
- `UI_ARCHITECTURE.md`: screens, buttons, menus, view toolbars, right-click
  actions and scoped windows.
- `FORMULAS_AND_LINEAGE.md`: cost formulas, split rollups and formula lineage.
- `REPORTS.md`: weekly/monthly report templates, snapshots and versions.
- `PERMISSIONS.md`: roles, approval, audit details and conflict behavior.
- `SPECIAL_MODULES.md`: labor analysis, contract ledger, worker maintenance,
  supplier maintenance and shared right-click actions.
- `SOURCE_VERSIONING.md`: Speed Lark and Payment Lark source versioning plus
  Ramp complete-form identity, reconciliation, retirement and recovery.
- `HEADLESS_BROWSER_REFRESH.md`: login, hidden browser refresh and fallback
  behavior.
- `IMPLEMENTATION_PHASES.md`: reviewable implementation phases and acceptance
  criteria.

These documents are the implementation contract for future code changes. Do not
change field names, formulas, roles or source-version behavior in code without
updating the corresponding document.

Implementation status and code/test mapping: [`docs/DEVELOPMENT.md` §7.6](../DEVELOPMENT.md#76-redesign-phase-map).
