# CostFlow business API phase 1

This phase starts the full-cloud migration without touching the desktop UI or
i18n files that are being handled in another worktree.

## Boundary

`business_api` is the future authority for business writes, revision checks,
impact calculation, diagnostics IDs and compute scheduling. It deliberately
does not manage GoTrue users (`admin_service`) and does not broker paid AI
providers (`ai_gateway`).

## Contract now in code

- Every protected request must include `X-CostFlow-Client-Version`.
- Old clients receive HTTP 426 before any business operation runs.
- Every response carries `X-CostFlow-Operation-Id` and
  `X-CostFlow-Diagnostics-Id`.
- Offline desktop behavior remains read-only by contract.
- Mutation dry-runs require `base_revision` and `client_mutation_id`.
- Mutation commits reject stale `base_revision` values with HTTP 409.
- Known mutations create deterministic compute queue entries from the impact graph.
- Redacted client diagnostics can be uploaded with operation/diagnostic IDs.
- Compute queue status exposes queued/running/failed/done counts plus server
  worker limits.
- Persisted compute jobs can now also be listed and inspected through
  `GET /jobs` / `GET /jobs/{id}`.
- The first impact graph maps mutation categories to affected tables, read
  models, compute jobs and cache scopes.
- When `BUSINESS_READ_DB_PATH` is configured without `BUSINESS_DB_DSN`, the
  service now uses a SQLite bridge repository instead of the old in-memory
  store. That bridge persists revisions, queued jobs, diagnostics, report
  snapshots, and the first staged master-data plus `project_profile` /
  `project_cost_override` / `custom_cell_value` / `custom_column` mutations
  against the same bridge DB used for read-model bootstrapping.
- `/jobs` is currently admin-only because queue rows do not yet carry enough
  project scope to enforce per-project visibility safely.
- `BUSINESS_DB_DSN` switches the service from the offline in-memory repository
  to the Postgres repository backed by `business_api/sql/001_phase1_schema.sql`.

## Next implementation slices

1. Add read endpoints that return revisioned snapshots for desktop rendering.
2. Add one-time migration tooling from the selected authoritative local DB.
3. Add bounded worker execution for project/read-model recalculation.
