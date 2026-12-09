"""Legacy master-data recognition for explicitly disabled cloud read models.

Normal cloud runtime must never import this module. It is retained only so an
explicit local recovery session can repair legacy desktop state.
"""

from __future__ import annotations


def restore_project_rows(engine, records):
    """Replay original records through the import splitter, retaining explicit leaf edits."""
    import json
    from copy import copy
    from dataclasses import replace

    from costflow.services.contract_manual_migration import manual_allocation_protection
    from costflow.services.source_flow_details import (
        source_project_captions,
        source_reference_captions,
    )
    from costflow.services.split_cache import split_row_to_persist_dict

    def sources():
        return (record.derived.get("original_source") or record.raw for record in records)

    index = engine.project_index
    index.observe_reference_captions(source_reference_captions(sources()))
    index.observe_original_names(source_project_captions(sources()),
                                 door_evidence_names=source_project_captions(sources(), declared_only=True))
    engine.set_source_project_index(index)
    engine.set_contract_index(engine.contract_index)
    replay = copy(engine)
    replay.all_rows, replay.rows_by_record = {}, {}
    changed = []
    for record in records:
        old = engine.rows_by_record.get(record.record_id)
        if not old or any(row.is_off_process for row in old):
            continue
        source = replace(record, derived=dict(record.derived))
        source.derived.pop("source_flow_result", None)
        source.derived.pop("contract_manual_locks", None)
        fresh = replay.auto_split(source)
        protected = []
        for row in old:
            values = {"leaf_overrides_json": getattr(row, "leaf_overrides_json", {}),
                      "is_user_modified": row.is_user_modified,
                      "recognized_project_state": row.recognized_project_state,
                      "recognized_cost_code_state": row.recognized_cost_code_state}
            guard = manual_allocation_protection(values)
            if guard.protected_fields or guard.amount_locked or guard.legacy_amount_unknown or row.recognized_project_state == "ignored":
                protected.append((row, guard))
        if protected:
            fresh = _restore_protected_rows(old, fresh, protected)
        # SQLite JSON turns source tuples into lists. Compare only persisted
        # fields so re-opening a restored workbook cannot requeue the same edit.
        def persisted(rows):
            return json.dumps([split_row_to_persist_dict(r) for r in rows], sort_keys=True)

        if fresh != old and persisted(fresh) != persisted(old):
            engine._install(record.record_id, fresh)
            changed.append(record.record_id)
        replay.rows_by_record.clear()
        replay.all_rows.clear()
    return changed


def _restore_protected_rows(old, fresh, protected):
    from collections import defaultdict
    from copy import copy
    from dataclasses import replace

    by_item = defaultdict(list)
    by_id = {row.row_id: row for row in fresh}
    for row in fresh:
        item = row.contract_allocation.get("source_item_id")
        if item and row.level in (0, 3):
            by_item[item].append(row)

    def counterpart(row):
        item = row.contract_allocation.get("source_item_id")
        match = by_id.get(row.row_id)
        if match and match.level in (0, 3) and (not item or match.contract_allocation.get("source_item_id") == item):
            return match
        if row.row_id not in by_id and len(by_item[item]) == 1:
            return by_item[item][0]
        return None

    guards = {r.row_id: guard for r, guard in protected}
    pairs = [(r, counterpart(r)) for r, _ in protected]
    if all(target for _, target in pairs) and len({target.row_id for _, target in pairs}) == len(pairs):
        retained = {target.row_id: original for original, target in pairs}
        result = [_overlay_leaf(row, retained[row.row_id], guards[retained[row.row_id].row_id])
                  if row.row_id in retained else row for row in fresh]
    else:
        # A protected legacy split without original-item lineage keeps its topology.
        # Refresh uniquely bound siblings without spending the same source amount twice.
        result = []
        bindings = [(row, counterpart(row)) for row in old if row.level in (0, 3)]
        counts = defaultdict(int)
        for _, target in bindings:
            if target:
                counts[target.row_id] += 1
        for row in old:
            target = counterpart(row) if row.level in (0, 3) else None
            if target and counts[target.row_id] == 1:
                restored = _overlay_leaf(target, row, guards.get(row.row_id))
                restored.level, restored.parent_row_id, restored.sort_order = row.level, row.parent_row_id, row.sort_order
                # Preserve the old distribution while any other monetary branch lacks lineage.
                restored.split_amount, restored.split_basis = row.split_amount, row.split_basis
                if restored.contract_allocation:
                    restored.contract_allocation["amount_minor"] = round(row.split_amount * 100)
                result.append(restored)
            elif row.level in (0, 3):
                result.append(replace(row, warning_flags=list(dict.fromkeys((*row.warning_flags, "manual_source_item_mapping_required")))))
            else:
                result.append(copy(row))
    if len(result) > 1 and result[0].level == 1:
        result[0].split_amount = round(sum(row.split_amount for row in result if row.level == 3), 2)
    return result


def _overlay_leaf(fresh, prior, guard):
    from dataclasses import replace

    row = replace(fresh, row_id=prior.row_id, is_user_modified=prior.is_user_modified,
                  contract_allocation=dict(fresh.contract_allocation))
    row.leaf_overrides_json = getattr(prior, "leaf_overrides_json", {})
    if guard is None:
        return row
    fields = guard.protected_fields
    if {"recognized_project_id", "recognized_project_name"} & fields or prior.recognized_project_state == "ignored":
        row.project_name = prior.project_name
        row.recognized_project_id = prior.recognized_project_id
        row.recognized_project_name = prior.recognized_project_name
        row.recognized_project_state = prior.recognized_project_state
    if "recognized_cost_code" in fields or "attributed_contract" in fields:
        row.recognized_cost_code = prior.recognized_cost_code
        row.recognized_cost_code_desc = prior.recognized_cost_code_desc
        row.recognized_cost_code_state = prior.recognized_cost_code_state
    if guard.amount_locked or guard.legacy_amount_unknown:
        row.split_amount, row.split_basis = prior.split_amount, prior.split_basis
    if "attributed_contract" in fields:
        row.contract_allocation = dict(prior.contract_allocation)
    elif (row.recognized_project_id, row.recognized_project_name, row.recognized_cost_code) != (
            fresh.recognized_project_id, fresh.recognized_project_name, fresh.recognized_cost_code):
        # Retain original-item lineage for later recovery; an automatic link
        # against a different project or code cannot authorize a deduction.
        row.contract_allocation = {key: value for key, value in row.contract_allocation.items()
                                   if key in {"source_item_id", "source_work", "project_evidence", "supplier_key"}}
    if row.contract_allocation:
        row.contract_allocation["amount_minor"] = round(row.split_amount * 100)
    return row


def rerecognize_after_master_change(window) -> None:
    """Run the legacy local rerecognition path for an explicit recovery session."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication

    db = getattr(window, "_costflow_db", None)
    if db is None:
        return

    QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
    try:
        from costflow.db import FlowTransactionDAO
        from costflow.master_data_sync import rerecognize_unmatched_vendors

        window._v2_reload_master_indexes()
        new_vendors = window._costflow_vendors

        engine = getattr(window, "_costflow_split_engine", None)
        changed_pids = []
        if engine is not None:
            changed_pids = restore_project_rows(engine, window._costflow_records)
            if changed_pids:
                window._v2_persist_split_records(changed_pids)

        valid_vids = {
            str(vendor.vendor_id)
            for vendor in getattr(new_vendors, "all", [])
            if vendor.vendor_id
        }
        changed_recs = rerecognize_unmatched_vendors(
            getattr(window, "_costflow_records", None),
            window._v2_vendor_resolver(),
            valid_vendor_ids=valid_vids,
        )
        if changed_recs:
            dao = FlowTransactionDAO(db)
            with db.transaction():
                for record in changed_recs:
                    record_key = getattr(record, "record_key", "") or ""
                    derived = getattr(record, "derived", None) or {}
                    if not record_key:
                        continue
                    dao.update_vendor_recognition(
                        record_key,
                        vendor_id=derived.get("recognized_vendor_id", ""),
                        vendor_name=derived.get("recognized_vendor_name", ""),
                        state=derived.get("recognized_vendor_state", ""),
                        method=derived.get("recognized_vendor_method", ""),
                        score=derived.get("recognized_vendor_score", 0.0),
                    )

        if hasattr(window, "_refresh_project_filter_candidates"):
            window._refresh_project_filter_candidates()
        if hasattr(window, "_v2_apply_filters"):
            window._v2_apply_filters(immediate=True)
        print(
            f"Legacy recovery rerecognition: projects={len(changed_pids)} "
            f"vendors={len(changed_recs)}"
        )
    except Exception as exc:  # noqa: BLE001 - recovery must not block master save
        print(f"legacy master recognition warning: {exc}")
    finally:
        QApplication.restoreOverrideCursor()
