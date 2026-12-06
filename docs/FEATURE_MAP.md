# CostFlow Feature Map

This document is the human-readable companion to
[`docs/architecture/feature_map.json`](architecture/feature_map.json) and the
code-level anchor registry in `costflow/feature_map.py`.

The point of the map is not to prove the architecture is already clean. The
point is to give each major feature one declared primary controller, one
primary write seam, one primary read-model seam, and an explicit list of legacy
paths that still exist.

## CostFlow 2.2.2 Shipping Contract

The JSON map is a migration/reachability inventory as well as a seam catalog.
Its `repositories`, `tables` and `duplicate_paths` fields intentionally name
legacy and test paths so audits can prove they are unreachable. Presence in
those arrays does **not** authorize a shipping fallback.

For every entry, the `shipping_authority` field is decisive:

- `postgresql_api_only`: all shared-business reads/writes run through the API
  and authoritative PostgreSQL read model/mutation/job;
- `verified_snapshot_client`: the client may filter, sort or format a
  revision/hash-verified snapshot, but may not recompute or persist
  shared-business authority;
- `local_private_allowlist`: local persistence is permitted only for
  field-proven device/private state or explicit user exports; and
- `retired_local_architecture`: the listed feature exists solely to inventory
  and block former local sync/fallback behavior.

Shipping reachability must be zero for shared-business SQLite reads/writes,
fallback, `SyncEngine`, `sync_queue`, conflict inbox and local recognition,
split or financial computation.

The semantic Oracle is also composite: 2.1.27 only supplies project/address,
vendor-name and cost-code recognition; mature 2.2.0 P1 supplies all other
default calculation/feature behavior; approved 2.2.2 cloud and product changes
apply last.

## Current invariants

- `project_id` / `vendor_id` are hidden technical UIDs.
- `project_number` / `vendor_number` are editable display fields.
- Project and vendor business identity follows names, not numbers.
- Editing display numbers must not re-recognize, re-key ownership, rebuild
  split structure, or migrate history.
- Ramp is a server `complete_form` preview/confirm import with two header
  adapters, one unified collection, identity v2, persistent duplicate
  occurrence and protected manual overlays.
- Every shipping view row crosses the single `runtime_presentation.v1`
  provider/validator/grid/evidence contract; clients do not infer missing
  identity, hierarchy, merge/span or footer ownership.

## Feature Coverage

The 2.2.0 reference inventory is augmented by traceable later features that
remain required in 2.2.2:

- authoritative source-data viewer;
- revision-conflict dialog;
- off-process-cost payment children;
- authoritative row and contract Link actions;
- merged-cell copy behavior;
- server file preview/confirm;
- 14-view atomic snapshots, validated cache and SSE refresh; and
- current import-format help.

The following former paths are intentionally retired rather than missing:
local conflict inbox/dead queue/Local Rescue, local save/manual pull/recompute,
`SyncEngine`/queue/fallback, external `scope.dynamic_cost`, six unconnected web
shortcuts, separate Vendor/Contract Scope imports, and the unconnected View
Session Cache stub.

## Feature routes

The [feature map](architecture/feature_map.json) records each feature’s controller, read and write routes, and legacy paths. The [integrity tests](../tests/test_feature_map_integrity.py) check the declared authority, path statuses and referenced tests and documents.

## Hotspots

These files still carry architecture/test/migration symbols. Their presence is
not evidence of shipping authority; the FULL-CLOUD terminal must prove the
local shared-business paths are unreachable:

| File | Why it remains hot |
| --- | --- |
| `costflow/app/controllers/analysis.py` | Too many responsibilities: custom columns, imports, reports, AI, settings, restore paths. |
| `costflow/app/controllers/editing.py` | Still mixes split edits, master edits, contract edits, overrides, audit and sync side effects. |
| `costflow/app/controllers/grid_controller.py` | Still mixes view routing, read-model assembly, cache handling and scoped helpers. |
| `costflow/app/main_window.py` | Runtime shell still owns shared orchestration and legacy DB reach-through. |
| `costflow/app/controllers/persistence.py` | Audit, sync and mutation bookkeeping still converge here. |
