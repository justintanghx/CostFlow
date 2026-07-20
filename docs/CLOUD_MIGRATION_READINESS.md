# Cloud Migration Readiness — Historical Inventory Only

> **DO NOT EXECUTE THIS DOCUMENT AS A COSTFLOW 2.2.2 CUTOVER PLAN.**
>
> This document now preserves the intent of the earlier local-to-cloud
> inventory tooling. The unique executable release authority is
> [`docs/plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md`](plans/COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md).
> Its Phase 0–9 ordering, evidence bindings and production stop conditions take
> precedence.

## Current 2.2.2 Authority

- PostgreSQL is the sole shared-business authority.
- Shipping shared-business SQLite read/write/fallback, `SyncEngine`,
  `sync_queue`, dead queue and conflict inbox are zero.
- Project/address, vendor-name and cost-code recognition use the frozen 2.1.27
  profile. Other default calculation/feature semantics use mature 2.2.0 P1,
  followed by approved 2.2.2 changes.
- Source rows, manual overlays, splits, budgets, contracts, revisions, audits,
  reports and recovery history are PostgreSQL authority.
- Ramp is `complete_form` with two adapters, one unified collection, identity
  v2, persistent occurrence and form-scoped tombstones.

No current release step may import local SQLite as “newer truth”, repair
PostgreSQL from local values, or restore a former fallback path.

## What the Historical Readiness Report Is For

The read-only service/script:

- `costflow/services/cloud_migration_readiness.py`
- `scripts/cloud_migration_readiness.py`

may inventory legacy local tables during migration analysis. Its row counts,
duplicate/orphan/tombstone/sync/conflict findings are diagnostic evidence only.
They do not prove final authority, authorize production mutation or replace the
same-H BUSINESS/PRODUCT/FULL-CLOUD terminals.

Historical classifications mean:

| Classification | Historical meaning in the inventory |
| --- | --- |
| `cloud_authoritative_now` | The row family was already modeled as cloud-owned. |
| `future_cloud_authoritative` | Migration work remained when the report was designed; for 2.2.2 it must now be PostgreSQL authority or the terminal is RED. |
| `local_cache_rebuildable` | Never migrate as business truth. |
| `local_runtime_private` | Candidate for the explicit local field/table allowlist only. |
| `migration_required_user_data` | Must already be preserved in PostgreSQL with count/hash/audit proof before release. |
| `do_not_migrate` | Historical/local artifact, never shared-business truth. |

## Legacy User Data That Required Preservation

Before final cutover evidence can pass, authoritative PostgreSQL history must
preserve:

- user edits and manual recognition overrides;
- manual split rows and adjustments;
- project/vendor mapping and master/profile state;
- budget versions/rows and current-version identity;
- contract ledger/lines and attributed payments;
- off-process cost parents/payment children;
- report definitions, revisions and snapshots;
- source artifacts/batches/transactions;
- audit/change events and recoverable tombstones.

Legacy `sync_queue`, dead queue, conflict inbox/rescue rows and local cache
contents are not migrated as active authority. If a historical row contains
user-authored business state, it requires an explicit audited migration into
the corresponding PostgreSQL entity—not queue replay or local-wins overwrite.

## Local Persistence Allowlist

Local storage is limited to:

- device settings, language and window layout;
- credential references and encrypted verification metadata;
- redacted diagnostics and updater metadata; and
- explicit user downloads/exports.

`translation_cache` and `downloads_index` are allowed only after field-level
proof that they contain no shared-business content. `presenter_cache`,
`split_cache_meta`, `flow_transactions`, local split/recognition/financial
tables and OCR/AI caches are not accepted as shared authority.

## Current Source Targets

Authoritative PostgreSQL source lineage includes:

- `source_artifacts`;
- `source_import_batches`;
- `source_transactions`;
- source attachment references;
- revision/idempotency/audit evidence; and
- server-generated recognition, split and projection outputs.

Migration 042 adds Ramp `source_form_key`, `identity_version`,
`transaction_parent_hash`, `canonical_fingerprint`, persisted
`occurrence_ordinal`, `raw_row_hash`, `canonical_content_hash` and
`retirement_reason`, plus import receipt/multiset fields and identity/retirement
indexes. It is additive/idempotent and does not physically delete source or
manual history.

## Final Readiness Proof

Readiness for release comes only from the current plan’s same-identity evidence:

- 30,685-row canonical snapshot and source archive;
- migration ledger through 042;
- BUSINESS, PRODUCT and FULL-CLOUD GREEN;
- application-level restore;
- formal performance GREEN;
- release-final full quality gate;
- signed assets and actual launched-image GUI acceptance; and
- Phase 9 production/readback/feed/tag/GitHub Release terminal binding.

A legacy readiness report can help locate a migration defect, but cannot waive
or substitute any of these gates.
