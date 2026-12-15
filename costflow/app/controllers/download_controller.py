"""Download workflow and row bridge for the main window.

Extracted verbatim from ``CostFlow.py`` as a behavior-preserving mixin (an
intermediate step toward a composed controller). ``MainWindow`` mixes
``DownloadMixin`` in, so every ``self`` reference resolves through the normal MRO
and runtime behavior is unchanged.

Drives the Playwright ``DownloadWorker`` (in ``costflow.integrations``), manages
pause/resume/cancel/retry and per-row status, and adapts cloud source rows to
the dict shape that the downloader still consumes.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QFileDialog, QMessageBox

from costflow.constants import (
    SAVE_MODE_DIRECT,
    SOURCE_PAYMENT_LARK,
    SOURCE_SPEED_LARK,
)
from costflow.integrations import DownloadWorker
from costflow.services.error_guard import record_error_diagnostic
from costflow.services.error_guard import (
    safe_error_message as _ui_error_message,
)
from costflow.services.i18n import t as _ui_t
from costflow.text_utils import build_task_dir, clean_text, parse_int


def _record_value(record, *keys: str):
    for key in keys:
        if isinstance(record, dict):
            value = record.get(key)
        elif hasattr(record, "get"):
            value = record.get(key)
            if not clean_text(value):
                value = getattr(record, key, "")
        else:
            value = getattr(record, key, "")
        if clean_text(value):
            return value
    return ""


def _apply_resolved_link(record, url: str, count: str = "") -> None:
    if isinstance(record, dict):
        record["link"] = url
        record["url"] = url
        record["has_attachment"] = "Yes"
        if count:
            record["attachment_count"] = parse_int(count)
            record["attachment_count_text"] = count
        return
    effective = getattr(record, "effective", None)
    if isinstance(effective, dict):
        effective["url"] = url
        effective["has_attachment"] = "Yes"
        if count:
            effective["attachment_count"] = count


def _download_event_text(event: object) -> str:
    """Render a language-neutral worker event without exposing a private cause."""

    if not isinstance(event, dict):
        diagnostics_id = record_error_diagnostic(
            RuntimeError(str(event or "legacy download event")),
            context="download_controller.legacy_event",
        )
        event = {
            "message_key": "download.event.unavailable",
            "params": {},
            "diagnostics_id": diagnostics_id,
        }
    message_key = str(event.get("message_key") or "download.event.unavailable")
    params = dict(event.get("params") or {})
    try:
        message = _ui_t(message_key).format(**params)
    except (KeyError, ValueError):
        message = _ui_t("download.event.unavailable")
    diagnostics_id = str(event.get("diagnostics_id") or "")
    if not diagnostics_id:
        return message
    diagnostics = _ui_t("error.detail.diagnostics_reference").format(
        diagnostics_id=diagnostics_id
    )
    return _ui_t("error.message.with_diagnostics").format(
        message=message,
        diagnostics=diagnostics,
    )


class DownloadMixin:
    def _v2_open_download_panel(self):
        """Open the visible download controls from the permanent top menu."""
        self._v2_show_command_panel(getattr(self, "download_tab", None))
        return self._v2_enter_download_mode()

    def _v2_enter_download_mode(self, *, grid=None):
        from costflow.views.grid_columns import ViewMode

        grid = grid or getattr(self, "_v2_dyn_grid", None)
        if grid is None or grid.grid_model()._mode not in {ViewMode.FLOW, ViewMode.COST_CODE}:
            self.statusBar().showMessage(_ui_t("download.selection.views"), 5000)
            return None
        self._v2_download_grid = grid
        if not grid.grid_model().download_selection.enabled:
            grid.set_download_mode(True)
        if getattr(grid, "_download_controls_owner", None) is not self:
            from PyQt6.QtCore import Qt

            grid.downloadSelectionChanged.connect(self.check_ready, Qt.ConnectionType.QueuedConnection)
            grid._download_controls_owner = self
        self.check_ready()
        return grid

    def _v2_exit_download_mode(self):
        grid = getattr(self, "_v2_download_grid", None)
        if grid is not None:
            grid.set_download_mode(False)
        self._v2_download_grid = None
        self.check_ready()

    def _v2_invert_download_selection(self):
        grid = self._v2_enter_download_mode()
        if grid is not None:
            if self._v2_cloud_authority_active() and not getattr(grid, "_download_scope_complete", False):
                self._v2_show_download_problem(_ui_t("download.selection.incomplete"))
                return
            grid.invert_download_selection()
            self.check_ready()

    def _v2_select_all_download_rows(self):
        grid = self._v2_enter_download_mode()
        if grid is not None:
            if self._v2_cloud_authority_active() and not getattr(grid, "_download_scope_complete", False):
                self._v2_show_download_problem(_ui_t("download.selection.incomplete"))
                return
            grid.select_all_download_rows(True)
            self.check_ready()

    def _v2_clear_download_selection(self):
        grid = self._v2_enter_download_mode()
        if grid is not None:
            grid.select_all_download_rows(False)
            self.check_ready()

    def _v2_start_checked_download(self):
        grid = self._v2_enter_download_mode()
        if grid is None:
            return
        context, reason = self._v2_checked_download_context(grid)
        if reason:
            self._v2_show_download_problem(reason)
            return
        self._v2_download_authoritative_selection(context, grid=grid)

    def _v2_checked_download_context(self, grid):
        from costflow.services.right_click_actions import SelectionResolver

        rows = grid.checked_download_rows()
        selection = grid.grid_model().download_selection
        if selection.needs_reselection:
            return None, _ui_t("download.selection.changed")
        if not rows:
            return None, _ui_t("download.selection.empty")
        if (self._v2_cloud_authority_active() and not getattr(grid, "_download_scope_complete", False)
                and not selection.checked.issubset(selection.explicit_checked)):
            return None, _ui_t("download.selection.incomplete")
        payloads = []
        for row in rows:
            values = {**row.raw_cells, **row.cells}
            values.update(row_id=row.row_id, record_id=row.record_id,
                          record_key=row.record_key or values.get("record_key", ""),
                          source_key=row.source_key or values.get("source_key", ""))
            payloads.append({
                "row_id": row.row_id, "record_id": row.record_id,
                "record_key": values["record_key"], "source_key": values["source_key"],
                "values": values,
            })
        context = SelectionResolver().resolve(
            view_key=grid.grid_model()._mode.value, rows=payloads,
            selected_cells=[(row.row_id, "flow_url") for row in rows],
        )
        return context, self._v2_download_context_error(context, grid=grid)

    def _v2_show_download_problem(self, message: str) -> None:
        self.lbl_download_hint.setText(message)
        self.statusBar().showMessage(message, 8000)

    def _v2_download_binding(self, grid) -> tuple:
        from costflow.services.download_selection import download_session_identity

        return (download_session_identity(self), getattr(grid, "_download_authority_token", None),
                getattr(grid, "_download_query_token", None))

    def _v2_download_context_error(self, context, *, grid=None) -> str:
        """Admit already-visible authority without a second permission lease."""
        from costflow.services.download_selection import (
            download_session_identity,
            visible_download_rows,
        )
        from costflow.services.link_opening import normalize_authoritative_url

        grid = grid or getattr(self, "_v2_dyn_grid", None)
        if grid is None or not getattr(context, "rows", ()):
            return _ui_t("download.selection.empty")
        if self._v2_cloud_authority_active():
            if (not self.__dict__.get("_v2_cloud_account_id")
                    or self.__dict__.get("_v2_cloud_session_loss_applied")
                    or self.__dict__.get("_v2_cloud_fail_closed_reason")
                    or self.__dict__.get("_v2_cloud_showing_last_known")
                    or self.__dict__.get("_v2_cloud_snapshot") is None
                    or getattr(grid, "_download_snapshot", None) is not self.__dict__.get("_v2_cloud_snapshot")
                    or getattr(grid, "_download_session_identity", None) != download_session_identity(self)):
                return _ui_t("download.selection.changed")
        current = {row.row_id: row for row in visible_download_rows(grid.grid_model().rows(), grid.isRowHidden)}
        for selected in context.rows:
            row = current.get(selected.row_id)
            if row is None:
                return _ui_t("download.selection.changed")
            values = {**row.raw_cells, **row.cells}
            if (str(row.record_key or values.get("record_key", "")) != str(selected.record_key)
                    or str(row.source_key or values.get("source_key", "")) != str(selected.source_key)
                    or normalize_authoritative_url(values.get("flow_url", "")) != normalize_authoritative_url(selected.flow_url)):
                return _ui_t("download.selection.changed")
        return ""

    def _v2_retry_download_copies(self):
        self._v2_retry_authoritative_download(copies=True)

    """Attachment download orchestration and legacy-table row bridging."""

    def _v2_download_state(self) -> dict:
        state = getattr(self, "_v2_download_dashboard_state", None)
        if state is None:
            state = {
                "phase": "idle",
                "total_tasks": 0,
                "downloaded_tasks": 0,
                "remaining_tasks": 0,
                "succeeded_tasks": 0,
                "failed_tasks": 0,
                "skipped_tasks": 0,
                "succeeded_files": 0,
                "estimated_total_seconds": 0.0,
                "elapsed_seconds": 0.0,
                "remaining_seconds": 0.0,
                "retry_attempt": 0,
                "retry_max": int(getattr(self, "MAX_AUTO_RETRIES", 0) or 0),
                "retry_delay_seconds": 0,
            }
            self._v2_download_dashboard_state = state
        return state

    def _v2_render_download_dashboard(self) -> None:
        """Render download counters from semantic state in the active language."""
        state = self._v2_download_state()
        task_text = _ui_t("ui.controller.download_controller.update_global_dash.text").format(
            total=int(state["total_tasks"]),
            downloaded=int(state["downloaded_tasks"]),
            remaining=int(state["remaining_tasks"]),
            succeeded=int(state["succeeded_tasks"]),
            failed=int(state["failed_tasks"]),
            skipped=int(state["skipped_tasks"]),
        )
        phase = str(state.get("phase") or "idle")
        if phase == "paused":
            phase_text = _ui_t("download.state.paused")
        elif phase == "auto_retry_wait":
            phase_text = _ui_t("download.state.auto_retry_wait").format(
                attempt=int(state["retry_attempt"]),
                maximum=int(state["retry_max"]),
                delay=int(state["retry_delay_seconds"]),
            )
        elif phase == "cancelled":
            phase_text = _ui_t("download.state.cancelled")
        elif phase == "finished":
            phase_text = _ui_t("download.state.finished")
        elif phase == "failed":
            phase_text = _ui_t("download.state.failed")
        else:
            phase_text = ""
        if phase_text:
            task_text = _ui_t("download.stats.with_state").format(
                stats=task_text,
                state=phase_text,
            )
        self.lbl_task_stats.setText(task_text)
        self.lbl_file_stats.setText(
            _ui_t("ui.controller.download_controller.update_global_dash.text_2").format(
                succeeded=int(state["succeeded_files"])
            )
        )
        self.lbl_time_stats.setText(
            _ui_t("ui.controller.download_controller.update_global_dash.text_3").format(
                estimated_total=self.format_seconds(float(state["estimated_total_seconds"])),
                elapsed=self.format_seconds(float(state["elapsed_seconds"])),
                remaining=self.format_seconds(float(state["remaining_seconds"])),
            )
        )

    def _v2_retranslate_download_ui(self) -> None:
        """Retranslate persistent download controls without changing business state."""
        for attr, key in (
            ("btn_select_dir", "download.destination.choose"),
            ("chk_show_browser", "download.browser.show"),
            ("btn_start", "download.filtered.start"),
            ("btn_pause", "download.pause"),
            ("btn_resume", "download.resume"),
            ("btn_cancel", "download.cancel"),
            ("btn_retry_failed", "download.failed.retry"),
            ("btn_retry_copies", "download.copy.retry"),
            ("btn_download_all", "download.selection.all"),
            ("btn_download_clear", "download.selection.clear"),
            ("btn_download_invert", "download.selection.invert"),
            ("btn_download_exit", "download.selection.exit"),
            ("lbl_download_hint", "download.usage.hint"),
            ("_v2_download_layout_label", "download.layout.label"),
            ("_v2_download_toolbar_label", "download.toolbar.title"),
        ):
            widget = getattr(self, attr, None)
            if widget is not None:
                widget.setText(_ui_t(key))
        combo = getattr(self, "cmb_save_mode", None)
        if combo is not None:
            for index, key in enumerate(
                (
                    "download.layout.by_lark_flow",
                    "download.layout.by_cost_code_then_lark_flow",
                    "download.layout.flat",
                    "download.layout.by_supplier",
                )
            ):
                if index < combo.count():
                    combo.setItemText(index, _ui_t(key))
        directory = str(getattr(self, "save_dir", "") or "")
        if getattr(self, "lbl_dir_status", None) is not None:
            self.lbl_dir_status.setText(
                _ui_t("ui.controller.download_controller.select_directory.text").format(
                    path=directory
                )
                if directory
                else _ui_t("ui.chrome.save_path_not_selected_yet")
            )
        self._v2_render_download_dashboard()
        self._v2_retranslate_download_rows()
        if self.__dict__.get("_v2_last_download_context"):
            self._v2_paint_local_download_rows()
        self.check_ready()

    def _v2_retranslate_download_rows(self) -> None:
        """Repaint semantic row events in the newly selected UI language."""
        active = getattr(self, "active_tasks_by_row", {}) or {}
        statuses = getattr(self, "_v2_download_status_by_record", {}) or {}
        records = getattr(self, "filtered_records", ()) or ()
        for row, record in enumerate(records):
            task = active.get(row)
            rid = (task or record).get("record_id")
            status = statuses.get(rid)
            if not status:
                status = record.get("_download_status_state") or {
                    "scan_pending": True,
                    "status_event": {"message_key": "download.task.waiting"},
                    "validation_event": {
                        "message_key": "download.validation.waiting"
                    },
                    "actual": 0,
                    "expected": None,
                    "progress_downloaded": 0,
                    "progress_total": 0,
                }
            record["_download_status_state"] = dict(status)
            rendered = self._v2_render_download_row_state(status)
            rendered["_download_status_state"] = dict(status)
            if task is not None:
                task.update(rendered)
            record.update(rendered)
            model = getattr(self, "table_model", None)
            if model is not None:
                model.update_record(row, rendered)
        self._v2_refresh_download_cells()

    @staticmethod
    def _v2_render_download_row_state(status: dict) -> dict[str, str]:
        expected = status.get("expected", "?")
        actual = int(status.get("actual", 0) or 0)
        total = status.get("progress_total", expected)
        downloaded = int(status.get("progress_downloaded", actual) or 0)
        progress = (
            _ui_t("download.progress.files").format(
                downloaded=downloaded,
                total=total,
            )
            if total not in (None, "", 0, "?")
            else "0%"
        )
        return {
            "task_status_text": _download_event_text(
                status.get("status_event")
                or {"message_key": "download.task.waiting"}
            ),
            "web_count_text": (
                _ui_t("download.scan.waiting")
                if status.get("scan_pending")
                else _ui_t("download.count.files").format(count=expected)
            ),
            "actual_count_text": str(actual),
            "validation_text": _download_event_text(
                status.get("validation_event")
                or {"message_key": "download.validation.waiting"}
            ),
            "progress_text": progress,
        }

    def _record_to_legacy_dict(self, rec):
        """Map a costflow ``Record`` to the legacy dict shape expected by
        ``DownloadWorker`` / ``RecordTableModel`` / the legacy filters.
        """
        from costflow.app.legacy_adapter import record_to_legacy_dict

        return record_to_legacy_dict(rec)

    def _v2_can_resolve_record_link(self, record) -> bool:
        from costflow.services.link_opening import normalize_authoritative_url

        return bool(normalize_authoritative_url(_record_value(record, "flow_url", "url", "link")))

    def _v2_record_link_lookup_fields(self, record) -> tuple[str, str, str, str, str]:
        source_key = clean_text(_record_value(record, "source_key"))
        artifact_path = clean_text(_record_value(record, "source_artifact_path"))
        request_no = clean_text(_record_value(record, "request_no", "process_id"))
        db_url = ""
        db_count = ""
        if source_key and artifact_path and request_no:
            return source_key, artifact_path, request_no, db_url, db_count
        return source_key, artifact_path, request_no, db_url, db_count

    def _v2_resolve_record_link(self, record) -> str:
        """Legacy batch-download resolver; never called by the link-opening entry."""

        url = clean_text(_record_value(record, "url", "link"))
        if url:
            return url
        source_key, artifact_path, request_no, db_url, db_count = (
            self._v2_record_link_lookup_fields(record)
        )
        if db_url:
            _apply_resolved_link(record, db_url, db_count)
            return db_url
        if (
            source_key not in {SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK}
            or not artifact_path
            or not request_no
        ):
            return ""
        cache_key = (source_key, artifact_path, request_no)
        cache = getattr(self, "_v2_lark_attachment_link_cache", None)
        if cache is None:
            cache = {}
            self._v2_lark_attachment_link_cache = cache
        if cache_key not in cache:
            try:
                from costflow.integrations.source_ingestion import (
                    resolve_lark_attachment_for_request,
                )

                cache[cache_key] = resolve_lark_attachment_for_request(
                    source_key, artifact_path, request_no
                )
            except Exception as exc:  # noqa: BLE001
                print(f"resolve lark attachment link failed request={request_no}: {exc}")
                cache[cache_key] = {}
        attachment = cache.get(cache_key) or {}
        url = clean_text(attachment.get("url"))
        if not url:
            return ""
        count = clean_text(attachment.get("attachment_count"))
        _apply_resolved_link(record, url, count)
        self._v2_persist_resolved_record_link(record, url, count)
        return url

    def _v2_authoritative_record_link(self, record) -> str:
        from costflow.services.link_opening import normalize_authoritative_url

        return normalize_authoritative_url(_record_value(record, "flow_url", "url", "link"))

    def _v2_open_authoritative_record_link(self, record) -> bool:
        from costflow.services.i18n import t
        from costflow.services.link_opening import (
            dispatch_authoritative_links,
            link_dispatch_message_key,
        )

        url = self._v2_authoritative_record_link(record)
        try:
            self.statusBar().showMessage(t("link.opening"), 1500)
        except (AttributeError, RuntimeError):
            pass
        result = dispatch_authoritative_links([url])
        if result.ok:
            return True
        QMessageBox.information(
            self,
            t("link.title"),
            t(link_dispatch_message_key(result.error_code)),
        )
        return False

    def _v2_download_authoritative_selection(self, context, *, grid=None) -> None:
        """Download the displayed links locally; no CostFlow server request."""
        grid = grid or getattr(self, "_v2_dyn_grid", None)
        reason = self._v2_download_context_error(context, grid=grid)
        if reason:
            self._v2_show_download_problem(reason)
            return
        binding = self._v2_download_binding(grid)
        if self.download_active:
            QMessageBox.information(
                self,
                _ui_t("ui.chrome.downloading"),
                _ui_t("ui.controller.download_controller.v2_download_authoritative_selection.message"),
            )
            return

        target_dir = str(getattr(self, "save_dir", "") or "").strip()
        if not target_dir or not Path(target_dir).is_dir() or not os.access(target_dir, os.W_OK):
            self._v2_show_command_panel(self.download_tab)
            self._v2_show_download_problem(_ui_t("download.destination.invalid"))
            self.btn_select_dir.setFocus()
            return

        try:
            save_mode = self.cmb_save_mode.currentData()
        except (AttributeError, RuntimeError):
            save_mode = SAVE_MODE_DIRECT
        try:
            show_browser = bool(self.chk_show_browser.isChecked())
        except (AttributeError, RuntimeError):
            show_browser = False

        from costflow.services.download_selection import build_download_tasks

        try:
            worker_data, rejected_rows = build_download_tasks(
                tuple(getattr(context, "rows", ()) or ()), save_mode, target_dir,
            )
        except (OSError, ValueError) as exc:
            self._v2_show_download_problem(_download_event_text({
                "message_key": "download.start_failed.message",
                "diagnostics_id": record_error_diagnostic(exc, context="download.local_plan")}))
            return
        rejected = len(rejected_rows)
        if not worker_data:
            QMessageBox.information(
                self,
                _ui_t("ui.chrome.unable_to_download"),
                _ui_t("ui.controller.download_controller.v2_download_authoritative_selection.message_2"),
            )
            return
        if rejected:
            QMessageBox.warning(
                self,
                _ui_t("ui.controller.download_controller.v2_download_authoritative_selection.title_2"),
                _ui_t("ui.controller.download_controller.v2_download_authoritative_selection.message_3").format(rejected_count=rejected)
                + "\n" + ", ".join(" ".join(value.split())[:100] for value in rejected_rows[:10]),
            )

        self._v2_start_local_download_tasks(worker_data, target_dir, show_browser,
                                          grid=grid, context=context, binding=binding)

    def _v2_set_local_download_controls(self, running: bool) -> None:
        self.btn_start.setEnabled(False)
        self.btn_pause.setEnabled(running)
        self.btn_resume.setEnabled(False)
        self.btn_cancel.setEnabled(running)
        self.btn_retry_failed.setEnabled(not running and bool(getattr(self, "failed_task_list", ())))
        for widget in (self.btn_select_dir, self.cmb_save_mode, self.chk_show_browser):
            widget.setEnabled(not running)
        copies = getattr(self, "btn_retry_copies", None)
        if copies is not None:
            copies.setEnabled(not running and any(t.get("_copy_failures") for t in
                                                   getattr(self, "_v2_last_download_tasks", ())))

    def _v2_start_local_download_tasks(self, tasks, directory, show_browser, *, grid, context, binding,
                                       retry=False):
        if self.download_active:
            self._v2_show_download_problem(_ui_t("ui.chrome.downloading"))
            return
        reason = self._v2_download_context_error(context, grid=grid)
        if reason or binding != self._v2_download_binding(grid):
            self._v2_show_download_problem(reason or _ui_t("download.selection.changed"))
            return
        if not Path(directory).is_dir() or not os.access(directory, os.W_OK):
            self._v2_show_download_problem(_ui_t("download.destination.invalid"))
            return
        # Own the startup before constructing a worker, including reentrant clicks.
        self.download_active = True
        worker = None
        try:
            worker = DownloadWorker(tasks, directory, show_browser)
            self._bind_native_downloads(worker, tasks)
            self.worker = self._v2_authoritative_download_worker = worker
            self._v2_local_download_cancelled = False
            if not retry:
                self._v2_last_download_tasks = tasks
            self._v2_last_download_directory = directory
            self._v2_last_download_options = show_browser
            self._v2_last_download_context = (grid, context, binding)
            if not retry:
                self.failed_task_list = []
            self.active_tasks_by_row = {task["row_idx"]: task for task in tasks}
            if not retry:
                self._v2_local_download_row_states = {}
            self._v2_download_dashboard_state = None
            self._v2_download_state().update(phase="running", total_tasks=len(tasks),
                                             remaining_tasks=len(tasks))
            self._v2_set_local_download_controls(True)
            self._v2_render_download_dashboard()
            for name in ("task_status", "file_count", "actual_count", "validation", "task_progress", "global_stats"):
                getattr(worker, "update_" + name).connect(
                    lambda *args, kind=name, active=worker: self._v2_on_local_download_event(active, kind, *args))
            worker.require_login_signal.connect(lambda active=worker:
                self._v2_show_authoritative_download_login_warning()
                if self.__dict__.get("_v2_authoritative_download_worker") is active else None)
            worker.log_msg.connect(lambda event, active=worker:
                self._v2_show_authoritative_download_status(event)
                if self.__dict__.get("_v2_authoritative_download_worker") is active else None)
            worker.finished.connect(lambda active=worker: self._v2_on_authoritative_download_finished(active))
            worker.start()
            self._v2_show_download_problem(_ui_t("download.selection.started").format(
                rows=len(context.rows), tasks=len(tasks)))
        except Exception as exc:
            message = _download_event_text({"message_key": "download.start_failed.message",
                "diagnostics_id": record_error_diagnostic(exc, context="download.start_local")})
            self._v2_show_download_problem(message)
            if worker is not None and worker.isRunning():
                self._v2_local_download_cancelled = True
                worker.stop()
                return
            self.worker = self._v2_authoritative_download_worker = None
            self.download_active = False
            self._v2_download_state()["phase"] = "failed"
            self._v2_render_download_dashboard()
            self._v2_set_local_download_controls(False)
            self.check_ready()
            if worker is not None:
                worker.deleteLater()

    def _v2_on_local_download_event(self, worker, kind, *args) -> None:
        if self.__dict__.get("_v2_authoritative_download_worker") is not worker:
            return
        if kind == "global_stats":
            self.update_global_dash(*args)
            return
        task = self.active_tasks_by_row.get(args[0])
        if task is None:
            return
        updates = {}
        if kind in {"task_status", "validation"}:
            updates["status_event" if kind == "task_status" else "validation_event"] = args[1]
        elif kind == "file_count":
            updates.update(expected=args[1], scan_pending=False)
        elif kind == "actual_count":
            updates["actual"] = args[1]
        elif kind == "task_progress":
            updates.update(actual=args[1], expected=args[2], progress_downloaded=args[1], progress_total=args[2])
        for row_id in task["selected_row_ids"]:
            self._v2_local_download_row_states.setdefault(row_id, {}).update(updates)
        self._v2_paint_local_download_rows()

    def _v2_paint_local_download_rows(self) -> None:
        captured = self.__dict__.get("_v2_last_download_context")
        if not captured:
            return
        grid, context, binding = captured
        if binding != self._v2_download_binding(grid) or self._v2_download_context_error(context, grid=grid):
            return
        model = grid.grid_model()
        column = next((i for i, c in enumerate(model.columns()) if c.key == "download_info"), -1)
        for index, row in enumerate(model.rows()):
            state = self._v2_local_download_row_states.get(row.row_id)
            if state is None:
                continue
            text = self._v2_render_download_row_state(state)
            row.cells["download_info"] = (
                f"{state.get('actual', 0)}/{state.get('expected', '?')} "
                f"{text['progress_text']} {text['task_status_text']} {text['validation_text']}")
            if column >= 0:
                model.dataChanged.emit(model.index(index, column), model.index(index, column))

    def _v2_retry_authoritative_download(self, *, copies: bool = False) -> None:
        if self.download_active:
            return
        if copies:
            tasks = [task for task in self.__dict__.get("_v2_last_download_tasks", ())
                     if task.get("_download_complete") and task.get("_copy_failures")]
        else:
            tasks = list(getattr(self, "failed_task_list", ()))
        captured = self.__dict__.get("_v2_last_download_context")
        if not tasks or not captured:
            self._v2_show_download_problem(_ui_t("download.copy.none" if copies else "dlg.dead_queue.status.none"))
            return
        grid, context, binding = captured
        self._v2_start_local_download_tasks(tasks, self._v2_last_download_directory,
            self._v2_last_download_options, grid=grid, context=context, binding=binding, retry=True)

    def _v2_show_authoritative_download_login_warning(self) -> None:
        QMessageBox.information(
            self,
            _ui_t("ui.chrome.authorization_required"),
            _ui_t("ui.controller.download_controller.v2_show_authoritative_download_login_warning.message"),
        )

    def _v2_show_authoritative_download_status(self, event: object) -> None:
        try:
            self.statusBar().showMessage(_download_event_text(event), 5000)
        except (AttributeError, RuntimeError):
            pass

    def _v2_on_authoritative_download_finished(self, worker) -> None:
        if self.__dict__.get("_v2_authoritative_download_worker") is not worker:
            return
        self._v2_authoritative_download_worker = None
        if self.__dict__.get("worker") is worker:
            self.worker = None
        self.download_active = False
        cancelled = bool(self.__dict__.get("_v2_local_download_cancelled"))
        batch_tasks = self.__dict__.get("_v2_last_download_tasks", worker.task_data)
        self.failed_task_list = [] if cancelled else [task for task in batch_tasks
                                                     if not task.get("_download_complete")]
        failed = max(int(getattr(worker, "failed_tasks", 0) or 0),
                     len(self.failed_task_list) + sum(bool(task.get("_copy_failures")) for task in batch_tasks))
        self._v2_download_state()["phase"] = "cancelled" if cancelled else "failed" if failed else "finished"
        self._v2_render_download_dashboard()
        self._v2_set_local_download_controls(False)
        self.check_ready()
        if cancelled:
            self._v2_show_download_problem(_ui_t("download.state.cancelled"))
            return
        if failed:
            QMessageBox.warning(
                self,
                _ui_t("ui.chrome.some_tasks_incomplete"),
                _ui_t("ui.controller.download_controller.v2_on_authoritative_download_finished.message_2").format(failed_count=failed),
            )
            return
        QMessageBox.information(self, _ui_t("ui.chrome.completed"), _ui_t("ui.controller.download_controller.v2_on_authoritative_download_finished.message"))

    def _v2_persist_resolved_record_link(self, record, url: str, count: str = "") -> None:
        return

    def _v2_download_single_row(self, record_id: int) -> None:
        """Right-click "下载此行附件" — delegate to the legacy single-row downloader.

        条 6 修复: v2 的 ``record_id`` 是 record_key 的 63-bit 哈希(大整数), 不是 ``all_records``
        的位置下标。旧代码 ``record_id >= len(self.all_records)`` 恒为真 → 静默 return, 导致点击
        「下载此行附件」毫无反应。改为按 id 取真实 Record, 转成下载器需要的 legacy dict 再下载。
        """
        rec = self._record_by_id(record_id) if hasattr(self, "_record_by_id") else None
        if rec is None:
            QMessageBox.information(self, _ui_t("ui.chrome.download"), _ui_t("ui.chrome.record_not_found_unable_to_download"))
            return
        try:
            legacy = self._record_to_legacy_dict(rec)
            self.download_single_record(record_id, legacy)
        except Exception as e:
            QMessageBox.warning(self, _ui_t("ui.chrome.download"), _ui_error_message('download.start_failed.message', e, context='download_controller._v2_download_single_row'))

    def _v2_open_row_folder(self, record_id: int) -> None:
        """右键「打开下载文件夹」—— 打开该行附件所在的文件夹。

        旧 bug(同「下载此行附件 / AI 分析此行」一族, 早先只修了下载没修这里): v2 的 ``record_id`` 是
        record_key 的 63-bit 哈希、**不是 all_records 的下标** → ``record_id >= len(self.all_records)``
        恒真 → 静默 return → **点了没反应**。修: 按 id 取真实 Record; 复用「AI 分析此行」同一套找附件
        逻辑(先查 downloads_index 取最新、再扫下载文件夹), 打开文件所在目录; 没扫到具体文件再用下载器
        同款 dict 复算该行下载目录兜底。"""
        rec = self._record_by_id(record_id) if hasattr(self, "_record_by_id") else None
        if rec is None:
            QMessageBox.information(self, _ui_t("ui.chrome.open_folder"), _ui_t("ui.chrome.record_not_found"))
            return
        try:
            import subprocess

            di = None
            if getattr(self, "_costflow_db", None) is not None:
                from costflow.db import DownloadsIndexDAO

                di = DownloadsIndexDAO(self._costflow_db)
            # 先用与「AI 分析此行」同一套逻辑找到附件文件, 取其所在目录(最可靠, 且跟着最新一次下载)。
            path = self._v2_attachment_path_for(rec, di)
            folder = os.path.dirname(path) if path else None
            # 兜底: 没扫到文件, 也试着用下载器同款 dict 复算该行下载目录(可能是空文件夹)。
            if not folder:
                base = getattr(self, "save_dir", "") or ""
                if base:
                    legacy = self._record_to_legacy_dict(rec)
                    try:
                        legacy["save_mode"] = self.cmb_save_mode.currentData()
                    except Exception:  # noqa: BLE001
                        pass
                    cand = build_task_dir(base, legacy)
                    if cand and os.path.isdir(cand):
                        folder = cand
            if not folder or not os.path.isdir(folder):
                if not getattr(self, "save_dir", ""):
                    QMessageBox.information(self, _ui_t("ui.chrome.open_folder"), _ui_t("ui.chrome.please_select_the_main_directory_for_saving_files_first"))
                else:
                    QMessageBox.information(
                        self, _ui_t("ui.chrome.open_folder"), _ui_t("ui.chrome.the_download_folder_for_this_workflow_does_not_exist_or_has_not_been_downloaded_yet")
                    )
                return
            if os.name == "nt":
                os.startfile(folder)
            else:
                subprocess.Popen(["xdg-open", folder])
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, _ui_t("ui.chrome.open_folder"), _ui_error_message('download.open_folder_failed.message', e, context='download_controller._v2_open_row_folder'))

    def select_directory(self):
        dir_path = QFileDialog.getExistingDirectory(self, _ui_t("ui.controller.download_controller.select_directory.title"))
        if dir_path:
            self.save_dir = dir_path
            self.lbl_dir_status.setText(_ui_t("ui.controller.download_controller.select_directory.text").format(path=self.save_dir))
            self.lbl_dir_status.setStyleSheet("color: #188038; font-weight: bold;")
            self.check_ready()

    def check_ready(self):
        grid = getattr(self, "_v2_download_grid", None)
        if self._v2_cloud_authority_active() or (grid is not None and grid.grid_model().download_selection.enabled):
            context, reason = (self._v2_checked_download_context(grid) if grid is not None
                               else (None, _ui_t("download.selection.empty")))
            if not reason and not any(row.flow_url for row in context.rows):
                reason = _ui_t("ui.chrome.unable_to_download")
            directory = str(getattr(self, "save_dir", "") or "").strip()
            if not reason and (not directory or not Path(directory).is_dir() or not os.access(directory, os.W_OK)):
                reason = _ui_t("download.destination.invalid")
            ready = not reason and not self.download_active
            self.btn_start.setEnabled(ready)
            self.btn_start.setToolTip(reason)
            count = getattr(self, "lbl_download_selection", None)
            if count is not None:
                count.setText(_ui_t("download.selection.count").format(count=len(context.rows) if context else 0))
            return
        records = self._download_source_records()
        downloadable = any(record.get("link") for record in records)
        ready = bool(
            self.save_dir
            and downloadable
            and not self.download_active
            and not self.refresh_active()
        )
        self.btn_start.setEnabled(ready)
        self.btn_start.setStyleSheet(
            "background-color: #1a73e8; color: white; font-weight: bold;" if ready else ""
        )

    def _download_source_records(self):
        if self._v2_dyn_grid is not None:
            return self._v2_download_records_from_grid()
        return list(self.filtered_records)

    def _v2_download_records_from_grid(self):
        # 卡顿根治 修#3 (owner 2026-06-24): 原 next((r for r in self.filtered_records ...)) 在
        # 40k 网格行 × 25k records 时跑 ~2800ms (实测 ready_ms=2831), 改为预建 dict.get() 后 ~30ms。
        # filtered_records 来自 apply_filters 的 filtered.append(record), 每 record 至多一次 →
        # "首个匹配" ≡ "唯一匹配" ≡ "dict 取值", 行为完全等价。dict 在 filtering.py:1054
        # filtered_records=filtered 后立即重建。flag: COSTFLOW_DOWNLOAD_DICT_LOOKUP=0 退回老路。
        try:
            rows = self._v2_dyn_grid.grid_model().rows()
        except Exception:
            rows = []
        seen = set()
        out = []
        use_dict = os.environ.get("COSTFLOW_DOWNLOAD_DICT_LOOKUP", "1") != "0"
        by_id = getattr(self, "_download_records_by_id", None) if use_dict else None
        if use_dict and by_id is None:
            # 首次/失效后 lazy 重建 (apply_filters 应已重建; 这里兜底防 None)
            by_id = {r.get("record_id"): r for r in self.filtered_records}
            self._download_records_by_id = by_id
        for grow in rows:
            if getattr(grow, "is_group", False) or getattr(grow, "record_id", -1) < 0:
                continue
            rid = grow.record_id
            if rid in seen:
                continue
            seen.add(rid)
            if use_dict:
                rec = by_id.get(rid)
            else:
                rec = next((r for r in self.filtered_records if r.get("record_id") == rid), None)
            if rec is None:
                source = self._record_by_id(rid)
                rec = self._record_to_legacy_dict(source) if source is not None else None
            if rec is not None:
                out.append(rec)
        return out

    def build_worker_data(self, source_records):
        worker_data = []
        save_mode = self.cmb_save_mode.currentData()
        for row, record in enumerate(source_records):
            if not clean_text(record.get("link")):
                self._v2_resolve_record_link(record)
            if not clean_text(record.get("link")):
                continue
            task = record.copy()
            task["row_idx"] = row
            task["save_mode"] = save_mode
            worker_data.append(task)
        return worker_data

    def _bind_native_downloads(self, worker, tasks):
        from costflow.integrations.native_attachments import APPROVAL_LINK

        if any(str(task.get("link", "")).startswith(APPROVAL_LINK) for task in tasks):
            worker.resolve_approval_files = self._v2_source_data_read_service().read_attachments

    def connect_download_worker(self):
        self._bind_native_downloads(self.worker, getattr(self.worker, "task_data", ()))
        self.worker.update_task_status.connect(self.update_row_status)
        self.worker.update_file_count.connect(self.update_row_file_count)
        self.worker.update_actual_count.connect(self.update_row_actual_count)
        self.worker.update_validation.connect(self.update_row_validation)
        self.worker.update_task_progress.connect(self.update_row_progress)
        self.worker.update_global_stats.connect(self.update_global_dash)
        self.worker.require_login_signal.connect(self.show_login_warning)
        self.worker.finished_signal.connect(self.on_download_finished)

    def prepare_download_ui(self, worker_data):
        self.download_active = True
        self.download_start_time = time.time()
        self.btn_start.setEnabled(False)
        self.btn_pause.setEnabled(True)
        self.btn_resume.setEnabled(False)
        self.btn_cancel.setEnabled(True)
        self.btn_retry_failed.setEnabled(False)
        self.btn_refresh_lark_data.setEnabled(False)
        self.btn_select_dir.setEnabled(False)
        self.cmb_save_mode.setEnabled(False)
        self.set_table_sorting_enabled(False)
        self.failed_task_list = []
        self.task_list = [task.copy() for task in worker_data]
        self.active_tasks_by_row = {task["row_idx"]: task.copy() for task in worker_data}
        self._v2_download_status_by_record = {}
        for task in worker_data:
            rid = task.get("record_id")
            if rid is None:
                continue
            self._v2_download_status_by_record[rid] = {
                "scan_pending": False,
                "actual": 0,
                "expected": parse_int(task.get("attachment_count", 0)) or "?",
                "status_event": {"message_key": "download.task.waiting"},
                "validation_event": {
                    "message_key": "download.validation.waiting"
                },
                "progress_downloaded": 0,
                "progress_total": 0,
            }
        state = self._v2_download_state()
        state.update(
            {
                "phase": "running",
                "total_tasks": len(worker_data),
                "downloaded_tasks": 0,
                "remaining_tasks": len(worker_data),
                "succeeded_tasks": 0,
                "failed_tasks": 0,
                "skipped_tasks": 0,
                "succeeded_files": 0,
                "estimated_total_seconds": 0.0,
                "elapsed_seconds": 0.0,
                "remaining_seconds": 0.0,
                "retry_attempt": 0,
                "retry_delay_seconds": 0,
            }
        )
        self._v2_render_download_dashboard()
        self._v2_refresh_download_cells()

    def start_download_initial(self):
        grid = getattr(self, "_v2_download_grid", None)
        if self._v2_cloud_authority_active() or (grid is not None and grid.grid_model().download_selection.enabled):
            self._v2_start_checked_download()
            return
        self.auto_retries_current = 0
        self.start_download()

    def start_download(self):
        if self.refresh_active():
            QMessageBox.information(
                self, _ui_t("ui.chrome.updating"), _ui_t("ui.chrome.currently_updating_lark_ramp_data_sources_please_wait_for_completion_before_downloading")
            )
            return
        worker_data = self.build_worker_data(self._download_source_records())
        if not worker_data:
            QMessageBox.information(self, _ui_t("ui.chrome.no_download_tasks_available"), _ui_t("ui.chrome.the_current_filter_results_have_no_downloadable_links"))
            return
        self.prepare_download_ui(worker_data)
        self.worker = DownloadWorker(worker_data, self.save_dir, self.chk_show_browser.isChecked())
        self.connect_download_worker()
        self.worker.emit_global_stats()
        self.worker.start()

    def download_single_record(self, row, record):
        # Item 18 fix: support single-row right-click downloads correctly.
        # Previously this always prompted for a folder + used SAVE_MODE_FLAT
        # which dumped files directly into the chosen dir with no per-task
        # subfolder, so the download_index couldn't distinguish multiple
        # single-row downloads. We now reuse the configured save_dir +
        # save_mode by default and only prompt as a last resort.
        if self.download_active:
            QMessageBox.information(
                self, _ui_t("ui.chrome.downloading"), _ui_t("ui.chrome.a_download_task_is_currently_running_please_complete_or_cancel_it_before_performing_individual_downloads")
            )
            return
        if not record.get("link"):
            QMessageBox.information(self, _ui_t("ui.chrome.unable_to_download"), _ui_t("ui.chrome.this_workflow_has_no_downloadable_links"))
            return
        target_dir = self.save_dir
        save_mode = self.cmb_save_mode.currentData() if self.save_dir else None
        if not target_dir:
            target_dir = QFileDialog.getExistingDirectory(self, _ui_t("ui.controller.download_controller.download_single_record.title"))
            if not target_dir:
                return
            save_mode = SAVE_MODE_DIRECT  # always create a named sub-folder
        task = record.copy()
        # row_idx must reference the *active* filtered_records list so the
        # worker callbacks land on the right row even after subsequent
        # filtering. Resolve via record_id to be safe.
        rid = record.get("record_id")
        try:
            actual_row = next(
                i for i, r in enumerate(self.filtered_records) if r.get("record_id") == rid
            )
        except StopIteration:
            actual_row = row
        task["row_idx"] = actual_row
        task["save_mode"] = save_mode or SAVE_MODE_DIRECT
        worker_data = [task]
        self.prepare_download_ui(worker_data)
        self.worker = DownloadWorker(worker_data, target_dir, self.chk_show_browser.isChecked())
        self.connect_download_worker()
        self.worker.emit_global_stats()
        self.worker.start()

    def pause_download(self):
        if self.worker:
            self.worker.pause()
            self.btn_pause.setEnabled(False)
            self.btn_resume.setEnabled(True)
            self._v2_download_state()["phase"] = "paused"
            self._v2_render_download_dashboard()

    def resume_download(self):
        if self.worker:
            self.worker.resume()
            self.btn_pause.setEnabled(True)
            self.btn_resume.setEnabled(False)
            self._v2_download_state()["phase"] = "running"
            self._v2_render_download_dashboard()

    def cancel_download(self, silent=False):
        authoritative_worker = self.__dict__.get("_v2_authoritative_download_worker")
        if authoritative_worker is not None and self.__dict__.get("worker") is authoritative_worker:
            self._v2_local_download_cancelled = True
            authoritative_worker.stop()
            self.btn_pause.setEnabled(False)
            self.btn_resume.setEnabled(False)
            self.btn_cancel.setEnabled(False)
            self._v2_download_state()["phase"] = "cancelled"
            self._v2_render_download_dashboard()
            self.statusBar().showMessage(_ui_t("ui.chrome.download_task_cancellation_requested_browser_actions_in_progress_will_stop_as_soon_as_possible"), 5000)
            return
        if self.worker:
            self.worker.stop()
        if self.__dict__.get("worker") is authoritative_worker:
            self.worker = None
        self.download_active = False
        self.btn_pause.setEnabled(False)
        self.btn_resume.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        self.btn_refresh_lark_data.setEnabled(True)
        self.btn_select_dir.setEnabled(True)
        self.cmb_save_mode.setEnabled(True)
        self.set_table_sorting_enabled(True)
        self._v2_download_state()["phase"] = "cancelled"
        self._v2_render_download_dashboard()
        self.check_ready()
        if not silent:
            QMessageBox.information(
                self, _ui_t("ui.chrome.cancelled"), _ui_t("ui.chrome.download_task_cancellation_requested_browser_actions_in_progress_will_stop_as_soon_as_possible")
            )

    def confirm_cancel_for_refilter(self):
        if self.__dict__.get("_v2_authoritative_download_worker") is not None:
            # The local task owns its links/destinations. A new table filter
            # changes only where progress can be painted, never the download.
            return True
        reply = QMessageBox.question(
            self,
            _ui_t("ui.chrome.downloading"),
            _ui_t("ui.chrome.currently_downloading_if_you_re_filter_the_download_will_be_automatically_cancelled_cancel_download_and_continue_filtering"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.cancel_download(silent=True)
            return True
        return False

    def show_login_warning(self):
        QMessageBox.information(
            self,
            _ui_t("ui.chrome.authorization_required"),
            _ui_t("ui.chrome.the_system_detected_that_you_have_not_logged_in_to_feishu_please_complete_login_in_the_browser_window_that_just_appeared_the_application_will_automatically_recognize_it_and_continue_with_the_download_tasks"),
        )

    def _v2_record_downloaded_files(self) -> None:
        """下载完成后, 把每个任务**实际存到的**附件回填进 ``downloads_index`` 表。

        owner 决策(A, 2026-06-17): 让「AI 分析此行 / 打开下载文件夹」永远取到**最新一次**下载的文件,
        哪怕同一流程先后下到不同保存目录也对 —— 按主键 ``(record_id, link_hash)`` 覆盖成最新路径+时间,
        ``DownloadsIndexDAO.first_existing_path`` 按时间倒序取最新仍存在的那份。用任务自己的 dict 复算
        文件夹(与下载存盘**同一个** ``build_task_dir``), 扫到文件即记。整段吞异常: 记账失败绝不影响下载。"""
        worker = getattr(self, "worker", None)
        if worker is None or getattr(self, "_costflow_db", None) is None:
            return
        try:
            from costflow.db import DownloadsIndexDAO
            from costflow.services.right_click_actions import _link_hash

            di = DownloadsIndexDAO(self._costflow_db)
            base = getattr(worker, "save_base_dir", "") or ""
            for task in getattr(worker, "task_data", []) or []:
                try:
                    rid = task.get("record_id")
                    if rid is None:
                        continue
                    folder = build_task_dir(base, task)
                    if not folder or not os.path.isdir(folder):
                        continue
                    newest, newest_m = None, -1.0
                    for n in os.listdir(folder):
                        fp = os.path.join(folder, n)
                        if os.path.isfile(fp):
                            m = os.path.getmtime(fp)
                            if m > newest_m:
                                newest, newest_m = fp, m
                    if newest:
                        di.mark_downloaded(int(rid), _link_hash(task.get("link") or ""), newest)
                except Exception:  # noqa: BLE001 — 单条记账失败不影响其它任务/下载流程
                    continue
        except Exception as e:  # noqa: BLE001
            print(f"record downloaded files warning: {e}")

    def on_download_finished(self):
        self.download_active = False
        # owner(A): 下载成功 → 回填 downloads_index, AI 分析此行/打开文件夹永远取最新那份(多地址也对)。
        self._v2_record_downloaded_files()
        if self.failed_task_list and self.auto_retries_current < self.MAX_AUTO_RETRIES:
            # Item 16: exponential back-off (5s / 15s / 60s / 300s).
            delay_idx = min(self.auto_retries_current, len(self.AUTO_RETRY_DELAYS_MS) - 1)
            delay = self.AUTO_RETRY_DELAYS_MS[delay_idx]
            self.auto_retries_current += 1
            self._v2_download_state().update(
                {
                    "phase": "auto_retry_wait",
                    "retry_attempt": self.auto_retries_current,
                    "retry_max": self.MAX_AUTO_RETRIES,
                    "retry_delay_seconds": delay // 1000,
                }
            )
            self._v2_render_download_dashboard()
            QTimer.singleShot(delay, self.auto_execute_retry)
            return
        self.btn_refresh_lark_data.setEnabled(True)
        self.btn_select_dir.setEnabled(True)
        self.cmb_save_mode.setEnabled(True)
        self.set_table_sorting_enabled(True)
        self.btn_pause.setEnabled(False)
        self.btn_resume.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        self.check_ready()
        self.btn_retry_failed.setEnabled(len(self.failed_task_list) > 0)
        self._v2_download_state()["phase"] = "finished"
        self._v2_render_download_dashboard()
        if self.failed_task_list:
            QMessageBox.warning(
                self,
                _ui_t("ui.chrome.some_tasks_incomplete"),
                _ui_t('download.retry_exhausted.message').format(retry_count=self.auto_retries_current, failed_count=len(self.failed_task_list)),
            )
        else:
            QMessageBox.information(self, _ui_t("ui.chrome.completed"), _ui_t("ui.chrome.the_filtered_attachments_have_been_processed_according_to_the_quantity_validation_rules"))

    def auto_execute_retry(self):
        # Auto-retry: do NOT touch the filter view; just re-enqueue the
        # currently-failed tasks (item 16).
        if not self.failed_task_list:
            return
        # Use the same retry path as the manual button.
        self.retry_failed_tasks()

    def retry_failed_tasks(self):
        if self.__dict__.get("_v2_last_download_context"):
            self._v2_retry_authoritative_download()
            return
        # Item 16 fix: previously this replaced filtered_records with just the
        # failed ones, which destroyed the user's current filter view. Now we
        # keep the display intact, paint the failed rows yellow, and enqueue
        # only the failed tasks for re-download.
        if not self.failed_task_list:
            QMessageBox.information(self, _ui_t("ui.chrome.tip"), _ui_t("dlg.dead_queue.status.none"))
            return
        failed_ids = {item.get("record_id") for item in self.failed_task_list}
        # Highlight failed rows yellow (will be cleared as they succeed).
        if hasattr(self.table_model, "set_retry_highlight"):
            try:
                self.table_model.set_retry_highlight(failed_ids)
            except Exception:
                pass
        # Phase 13.2 — also highlight failed L1 rows in the v2 grid.
        if self._v2_dyn_grid is not None:
            try:
                # v2 grid keys rows by composite row_id (e.g. "42-L1"); map
                # failed record_ids to all of their split rows so children
                # are highlighted too.
                row_ids = set()
                eng = self._costflow_split_engine
                if eng is not None:
                    for rid in failed_ids:
                        for r in eng.rows_by_record.get(rid, []):
                            row_ids.add(r.row_id)
                if row_ids:
                    self._v2_dyn_grid.mark_retry(row_ids)
            except Exception as e:
                print(f"v2 mark_retry warning: {e}")
        # Build worker data from the failed tasks without changing filter view.
        worker_data = []
        for item in self.failed_task_list:
            task = item.copy()
            rid = task.get("record_id")
            try:
                task["row_idx"] = next(
                    i for i, r in enumerate(self.filtered_records) if r.get("record_id") == rid
                )
            except StopIteration:
                pass
            worker_data.append(task)
        self.failed_task_list = []
        self.btn_retry_failed.setEnabled(False)
        if not worker_data:
            return
        self.prepare_download_ui(worker_data)
        self.worker = DownloadWorker(worker_data, self.save_dir, self.chk_show_browser.isChecked())
        self.connect_download_worker()
        self.worker.emit_global_stats()
        self.worker.start()

    def open_link(self, row):
        record = self.record_at_model_row(row)
        if not record:
            return
        self._v2_open_authoritative_record_link(record)

    def open_task_folder(self, row):
        record = self.record_at_model_row(row)
        if not record:
            return
        if not self.save_dir:
            QMessageBox.information(self, _ui_t("ui.chrome.tip"), _ui_t("ui.chrome.please_select_a_save_location_first"))
            return
        record = record.copy()
        record["save_mode"] = self.cmb_save_mode.currentData()
        folder_path = build_task_dir(self.save_dir, record)
        if not os.path.isdir(folder_path):
            QMessageBox.information(self, _ui_t("ui.chrome.tip"), _ui_t("ui.controller.download_controller.open_task_folder.message").format(path=folder_path))
            return
        os.startfile(folder_path)

    def update_row_status(self, row, event):
        text = _download_event_text(event)
        status_state = self._update_v2_download_status(row, status_event=event)
        updates = {"task_status_text": text}
        if status_state is not None:
            updates["_download_status_state"] = status_state
        if row < len(self.filtered_records):
            self.filtered_records[row].update(updates)
        self.table_model.update_record(row, updates)
        if row in self.active_tasks_by_row:
            task_copy = self.active_tasks_by_row[row].copy()
            task_copy["task_status_text"] = text
            if not isinstance(event, dict) or str(event.get("severity") or "") == "error":
                if not any(
                    item.get("record_id") == task_copy.get("record_id")
                    for item in self.failed_task_list
                ):
                    self.failed_task_list.append(task_copy)
                    self.btn_retry_failed.setEnabled(True)

    def update_row_file_count(self, row, count):
        value = _ui_t("download.count.files").format(count=count)
        self._update_v2_download_status(row, expected=count, scan_pending=False)
        if row < len(self.filtered_records):
            self.filtered_records[row]["web_count_text"] = value
        self.table_model.update_record(row, {"web_count_text": value})

    def update_row_actual_count(self, row, count):
        value = f"{count}"
        self._update_v2_download_status(row, actual=count)
        if row < len(self.filtered_records):
            self.filtered_records[row]["actual_count_text"] = value
        self.table_model.update_record(row, {"actual_count_text": value})

    def update_row_validation(self, row, event):
        text = _download_event_text(event)
        status_state = self._update_v2_download_status(row, validation_event=event)
        updates = {"validation_text": text}
        if status_state is not None:
            updates["_download_status_state"] = status_state
        if row < len(self.filtered_records):
            self.filtered_records[row].update(updates)
        self.table_model.update_record(row, updates)

    def update_row_progress(self, row, downloaded, total):
        text = (
            _ui_t("download.progress.files").format(
                downloaded=downloaded,
                total=total,
            )
            if total
            else "0%"
        )
        self._update_v2_download_status(
            row,
            actual=downloaded,
            expected=total,
            progress_downloaded=downloaded,
            progress_total=total,
        )
        if row < len(self.filtered_records):
            self.filtered_records[row]["progress_text"] = text
        self.table_model.update_record(row, {"progress_text": text})

    def _update_v2_download_status(self, row, **updates):
        task = (getattr(self, "active_tasks_by_row", {}) or {}).get(row)
        if not task:
            return None
        rid = task.get("record_id")
        if rid is None:
            return None
        status = self._v2_download_status_by_record.setdefault(rid, {})
        status.update({k: v for k, v in updates.items() if v is not None})
        status_state = dict(status)
        task["_download_status_state"] = status_state
        task.update(self._v2_render_download_row_state(status))
        self.active_tasks_by_row[row] = task
        self._v2_refresh_download_cells(record_id=rid)
        return status_state

    def _v2_refresh_download_cells(self, record_id=None):
        if self._v2_dyn_grid is None:
            return
        try:
            model = self._v2_dyn_grid.grid_model()
            rows = model._rows
            cols = model._cols
            col_idx = next((i for i, c in enumerate(cols) if c.key == "download_info"), -1)
            changed_rows = []
            for idx, grow in enumerate(rows):
                if record_id is not None and grow.record_id != record_id:
                    continue
                st = self._v2_download_status_by_record.get(grow.record_id)
                if not st:
                    continue
                actual = st.get("actual", 0)
                expected = st.get("expected", "?")
                rendered = self._v2_render_download_row_state(st)
                status = rendered["task_status_text"]
                progress = rendered["progress_text"]
                validation = rendered["validation_text"]
                grow.cells["download_info"] = (
                    f"{actual}/{expected} {progress} {status} {validation}".strip()
                )
                changed_rows.append(idx)
            if changed_rows and col_idx >= 0:
                for idx in changed_rows:
                    model.dataChanged.emit(model.index(idx, col_idx), model.index(idx, col_idx))
            self._v2_update_grid_summary_bar()
        except Exception as e:
            print(f"_v2_refresh_download_cells warning: {e}")

    def update_global_dash(
        self,
        total_success,
        completed_tasks,
        failed_tasks,
        skipped_tasks,
        remaining_tasks,
        elapsed_sec,
    ):
        total_tasks = completed_tasks + failed_tasks + skipped_tasks + remaining_tasks
        done = completed_tasks + failed_tasks + skipped_tasks
        avg = elapsed_sec / done if done else 0
        estimated_total = avg * total_tasks if done else 0
        remaining_sec = max(estimated_total - elapsed_sec, 0)
        self._v2_download_state().update(
            {
                "total_tasks": total_tasks,
                "downloaded_tasks": done,
                "remaining_tasks": remaining_tasks,
                "succeeded_tasks": completed_tasks,
                "failed_tasks": failed_tasks,
                "skipped_tasks": skipped_tasks,
                "succeeded_files": total_success,
                "estimated_total_seconds": estimated_total,
                "elapsed_seconds": elapsed_sec,
                "remaining_seconds": remaining_sec,
            }
        )
        self._v2_render_download_dashboard()

    def format_seconds(self, seconds):
        m, s = divmod(int(seconds), 60)
        h, m = divmod(m, 60)
        return f"{h:02d}:{m:02d}:{s:02d}"
