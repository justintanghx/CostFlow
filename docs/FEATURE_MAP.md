# CostFlow Feature Map

This map records the primary entry point for features that affect sync and future
cloud migration.  It is intentionally service-oriented: controllers may call a
feature, DAOs may persist it, but business write decisions should live in one
use-case service.

| Feature | Primary UI / caller | Use-case service | Persistence / cloud table | Sync rule | Tests |
| --- | --- | --- | --- | --- | --- |
| Mirror-table business edits | Existing controllers and edit dialogs | Existing domain services plus `SyncEngine` outbox drain | Local `cloud_*` mirrors / matching Supabase tables | Real user writes enqueue `sync_queue`; pull uses cloud-authoritative display and conflict drafts | `tests/test_sync_engine.py`, `tests/test_occ_multimachine_drill.py`, `tests/test_multimachine_sync_drill.py` |
| Project profile and pending-cost edits | Cost summary / project info editing paths | `ProjectProfileService` plus `BusinessEditService` | `cloud_project_profile`, `cloud_project_cost_overrides`, `sync_queue` | User edits still write local mirror tables first, but queue payloads now include `ChangeEnvelope` metadata with actor, action, primary key, patch and base revision | `tests/test_project_views.py`, `tests/test_sync_engine.py` |
| Cell overrides | Grid editing actions | `CellStateDAO` and sync conflict handling | `cell_state` / Lane A or optional mirror | `is_user_modified` is business meaning; `sync_dirty` is sync state | `tests/test_cell_state_mirror.py`, `tests/test_cell_state_mirror_drill.py` |
| Source import / refresh | `analysis.py`, `refresh.py`, source ingestion workers | `SourceChangeService` after `source_ingestion.ingest_source_artifact` | `flow_transactions` cache plus `cloud_source_rows` delta mirror | Only explicit user import/refresh can stage source deltas; idle local cache differences never publish | `tests/test_source_change_service.py`, `tests/test_source_sync.py`, `tests/test_sync_entity_flow.py` |
| Legacy source batch pull | Background `SyncEngine.pull()` | `SourceSyncService.pull()` | `cloud_source_batches` / `flow_transactions` cache | Pull-only compatibility lane; `SyncEngine.push()` does not call whole-source publish | `tests/test_source_sync.py`, `tests/test_sync_entity_flow.py` |
| Conflict handling | Conflict inbox dialog | `ConflictResolutionService` / `sync_engine` OCC handling | `conflict_log` | Cloud is displayed by default; local draft is retained until explicit overwrite | `tests/test_conflict_inbox.py`, `tests/test_occ_multimachine_drill.py` |
