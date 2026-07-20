# Implementation Phases

> **HISTORICAL DESIGN RECORD — DO NOT EXECUTE FOR COSTFLOW 2.2.2**
>
> The numbered phases below predate the final full-cloud release program and
> retain useful design history only. They prescribe obsolete local SQLite
> authority, mirror/sync and per-phase release-gate work. The sole executable
> 2.2.2 plan is
> [`docs/plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md`](../plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md),
> whose Phase 0–9 ordering, stop conditions and evidence budgets take
> precedence.

## Current 2.2.2 Execution Rule

- PostgreSQL is the only shared-business authority; local shared-business
  SQLite, fallback, `SyncEngine` and `sync_queue` are prohibited.
- The Oracle is composite: 2.1.27 only for project/address, vendor and
  cost-code recognition; mature 2.2.0 P1 for other calculations/features;
  approved 2.2.2 changes apply last.
- Ramp uses two complete-form adapters, one unified collection, identity v2,
  persistent duplicate occurrence and protected manual overlays.
- Assignable roles are exactly `super_admin`, `editor` and `guest`; legacy
  `admin`/`special_editor` values canonicalize to the first two. Every active
  user reads all non-hidden business data, while project scope restricts edits
  only.
- Phase 2 uses focused/static/documentation checks only. It must not stage or
  commit.
- One exact H and one source archive are created only after real Ramp focused
  staging is GREEN in current Phase 3. `clean parity candidate`,
  `parity candidate` and `release-final` remain statuses of that same commit.
- `scripts/check.ps1` runs once only on the release-final H in current Phase 8,
  after parity terminals and formal performance are GREEN. It is not a
  per-phase definition of done.
- One no-cache build invocation then emits the entire immutable signed asset
  set, including required Full Setup and its independent fresh-install,
  startup and login acceptance.

Everything below this line describes the superseded redesign sequence and must
not be used as a release checklist.

---

This historical document turned the UI redesign plan into reviewable
implementation phases. Each phase was intended to be small enough to test and
roll back.

## Phase 0: Design Freeze

Deliverables:

- `DATA_DICTIONARY.md`
- `SUPABASE_SCHEMA.md`
- `UI_ARCHITECTURE.md`
- `FORMULAS_AND_LINEAGE.md`
- `REPORTS.md`
- `PERMISSIONS.md`
- `SPECIAL_MODULES.md`
- `SOURCE_VERSIONING.md`
- `HEADLESS_BROWSER_REFRESH.md`

Acceptance:

- Field keys are frozen.
- Formula definitions are frozen.
- Role names are frozen.
- No code depends on unreviewed field names.

## Phase 1: Local Data Foundation

Code scope:

- SQLite migrations.
- Local mirror tables.
- `flow_transactions` recognized project/vendor columns.
- Sync queue DAO.
- Audit/conflict DAO.

Tests:

- Migration from old DB.
- Recognized columns exist.
- Sync queue writes.
- Audit append-only behavior.

## Phase 2: Shared Field Catalog

Code scope:

- New field catalog module.
- View/column definitions reference field catalog.
- Existing grid columns gradually mapped to catalog keys.

Tests:

- Field catalog contains required keys.
- No duplicate field keys.
- Scope and flow cost-code keys are distinct.

## Phase 3: Project and Vendor Master Sync

Code scope:

- Import Master Data Project/Vendor into local/cloud tables.
- Project recognition service.
- Vendor recognition service.
- Write recognized cache columns.

Tests:

- Project ID exact match.
- Project name match.
- Door/core/fuzzy match.
- Vendor match.
- Manual mapping override writes cache columns.

## Phase 4: Cost Summary Read-Only Presenter

Code scope:

- New project cost summary service.
- Confirmed project section.
- Bottom unconfirmed section.
- Project-level formulas.
- Formula lineage object.

Tests:

- All Project master rows appear.
- Unmatched tokens appear at bottom.
- Incurred cost uses signed contract amount plus leaf uncontracted split amount.
- Paid amount uses leaf split amount.
- No parent split double counting.

## Phase 5: Cost Summary Editing

Code scope:

- Project type, owner, progress edits.
- Area type edits.
- Pending cost override.
- Pending cost note.
- Project mapping editor.
- Column visibility and personal views.
- Cost summary custom columns.

Tests:

- Edits write audit log.
- Mapping editor add/remove token updates dependent rows.
- Hidden columns persist per user.
- Fixed columns cannot be deleted.
- Custom columns are soft-deleted.

## Phase 6: Project Info View

Code scope:

- Project info presenter.
- Editable area fields.
- Area formulas.
- Cost summary area metric refresh.

Tests:

- Building/living/garage formulas.
- Cost summary uses selected area type.
- Zero area returns blank metrics.

## Phase 7: Budget Import Redesign

Code scope:

- Multi-sheet project matching.
- Single-project file import.
- Dynamic header-row detection.
- Column mapping confirmation.
- Project-level budget rows.

Tests:

- Header row on row 1.
- Header row on row 2.
- Header row on row 6.
- Manual header override.
- Missing scope cost code rejects import.
- Project match confirmation required.

## Phase 8: Analysis Views Unification

Code scope:

- Flow view grouping.
- Cost-code view using scope cost code.
- Contract planning view.
- Supplier view.
- Fee category view.
- Cost metrics view.
- Shared filters/sorts.

Tests:

- Group by cost owner.
- Group by project type.
- Group by project ID.
- Flow cost code unmatched to scope cost code goes to exception section.
- Formula totals match cost summary where expected.

## Phase 9: Reports

Code scope:

- Report definitions.
- Manual report generation.
- Snapshot storage.
- Time versions and revision versions.
- Project weekly report double-click entry.
- Report browser.

Tests:

- Generate weekly report.
- Generate monthly report.
- Open project weekly report from cost summary.
- Revision versions do not overwrite old versions.
- Snapshot remains stable after source data changes.

## Phase 10: Supabase Auth and Permissions

Code scope:

- Supabase auth integration.
- Account request and approval.
- Roles.
- Project permissions.
- Permission-aware UI.
- RLS SQL scripts.

Tests:

- Guest cannot access before approval.
- Editor sees only authorized projects.
- Special editor edits all business data but cannot manage users.
- Admin cannot remove super admin.

## Phase 11: Source Versioning and Background Download

Code scope:

- Source version record service.
- Row fingerprint service.
- Incremental import.
- Manual edit overwrite prompt.
- Rollback.
- Hidden/headless browser download flow.

Tests:

- New rows only.
- Changed rows only.
- Missing rows are not deleted.
- User-edited cell prompts before overwrite.
- B client detects A client version metadata.
- Headless failure degrades safely.

## Phase 12: Special Modules

Code scope:

- Labor recognition service.
- Labor confirmation UI.
- Worker maintenance.
- Contract ledger manual entry.
- Contract ledger flexible import.
- Supplier maintenance.

Tests:

- Labor sample texts parse into pending/confirmed entries.
- Payee-based worker recognition.
- Contract import column mapping.
- Supplier mapping updates recognized vendor cache.

## Phase 13: Independent Scoped Windows

Code scope:

- Cost-owner window.
- Project-type window.
- Single-project window.
- Scope-aware presenters.
- Scope-aware permissions.

Tests:

- Cost-owner window contains only owned projects.
- Project-type window contains only that project type.
- Single-project window contains one project.
- Edits appear in main window after refresh.

## Phase 14: Unified Right-Click Actions

Code scope:

- Translation selection handling.
- Download selection handling.
- AI analysis selection handling.
- Modify details for manual/formula/override fields.

Tests:

- Single cell translation.
- Multi-cell translation.
- Multi-row download.
- AI input includes trace fields.
- Formula lineage dialog shows input records.

## Phase 15: Performance, Migration and Release

Code scope:

- Large dataset performance profiling.
- DB migration hardening.
- Backward compatibility from existing SQLite.
- Documentation update.
- Full quality gate.

Tests:

- Full test suite.
- Large synthetic source dataset.
- Cold startup.
- Sync conflict scenario.
- Report snapshot scenario.

## Pull Request Split Recommendation

1. Docs and field catalog.
2. SQLite migrations and DAOs.
3. Supabase schema scripts and permission service.
4. Recognition cache columns and services.
5. Cost summary read-only.
6. Cost summary editing and mapping editor.
7. Project info and budget import.
8. Analysis view unification.
9. Reports.
10. Source versioning and headless refresh.
11. Special modules.
12. Scoped windows and right-click actions.
13. Performance and release hardening.

## Definition of Done Per Phase

Historical only; this checklist is superseded by the current Phase 0–9 master
plan. In particular, do not run a full gate for every legacy phase.

- Code is placed according to `AGENTS.md`.
- Tests are added or updated.
- `docs/DEVELOPMENT.md` is updated.
- Focused checks appropriate to the historical slice pass.
- No changes to `legacy_lark_ramp_transformer.py`.
- No feature logic is added to `CostFlow.py`.
