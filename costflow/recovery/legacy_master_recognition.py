"""Legacy master-data recognition for explicitly disabled cloud read models.

Normal cloud runtime must never import this module. It is retained only so an
explicit local recovery session can repair legacy desktop state.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication


def rerecognize_after_master_change(window) -> None:
    """Run the legacy local rerecognition path for an explicit recovery session."""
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
            changed_pids = engine.rerecognize_unmatched()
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
                        method="auto",
                        score=1.0,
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
