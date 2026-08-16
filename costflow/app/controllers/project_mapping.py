"""Project-mapping editor orchestration with all authority reads off the Qt thread."""

from __future__ import annotations

from types import MappingProxyType

from PyQt6.QtWidgets import QMessageBox

from costflow.services.error_guard import (
    record_error_diagnostic,
)
from costflow.services.error_guard import (
    safe_error_message as _ui_error_message,
)
from costflow.services.i18n import t as _ui_t


class ProjectMappingMixin:
    """Open the mapping editor only after a complete verified snapshot arrives."""

    def _v2_project_mapping_handle_auth_failure(self, error: object) -> None:
        """Route auth failures without requiring this mixin's standalone harnesses."""

        handler = getattr(self, "_v2_handle_cloud_auth_failure", None)
        if callable(handler):
            handler(error)
            return
        fallback = getattr(self, "_v2_on_cloud_session_lost", None)
        if callable(fallback):
            fallback(error)

    def _v2_get_cost_summary_token_overrides(self) -> dict:
        if self._v2_business_api_mode():
            # The authoritative cloud projection already contains the committed
            # mapping.  A device-local preference must never reroute shared
            # business rows or survive as a cloud fallback.
            return {}
        try:
            cache = getattr(self, "_costflow_cache", None)
            if cache is None:
                return {}
            data = cache.get_user_pref("cost_summary_token_overrides", {})
            if isinstance(data, dict):
                return {
                    str(key).strip().casefold(): str(value or "")
                    for key, value in data.items()
                    if str(key).strip()
                }
        except Exception as exc:
            print(f"_v2_get_cost_summary_token_overrides warning: {exc}")
        return {}

    def _v2_set_cost_summary_token_overrides(self, mapping: dict) -> None:
        if self._v2_business_api_mode():
            # Cloud mapping changes are published only after the server mutation
            # and the subsequent authoritative snapshot refresh.
            return
        try:
            cache = getattr(self, "_costflow_cache", None)
            if cache is None:
                return
            cleaned = {
                str(key).strip().casefold(): str(value or "")
                for key, value in (mapping or {}).items()
                if str(key).strip()
            }
            cache.set_user_pref("cost_summary_token_overrides", cleaned)
        except Exception as exc:
            print(f"_v2_set_cost_summary_token_overrides warning: {exc}")

    def _v2_commit_project_mapping_service_changes(
        self,
        target_key: str,
        key_to_token: dict,
        old_overrides: dict,
        new_overrides: dict,
    ) -> list[dict[str, str]]:
        if self._costflow_db is None:
            return []
        try:
            service = self._v2_project_mapping_service()
        except Exception as exc:
            if self._v2_project_mapping_auth_failure(exc):
                raise
            return [
                {
                    "token": "",
                    "diagnostics_id": record_error_diagnostic(
                        exc,
                        context="project_mapping.service_unavailable",
                    ),
                }
            ]
        warnings: list[dict[str, str]] = []
        target_key = str(target_key or "")
        for key in sorted(set(old_overrides or {}) | set(new_overrides or {})):
            old_target = str((old_overrides or {}).get(key, "__default__"))
            new_target = str((new_overrides or {}).get(key, "__default__"))
            if old_target == new_target:
                continue
            token = str((key_to_token or {}).get(key) or key).strip()
            if not token:
                continue
            try:
                if (
                    new_target == target_key
                    and target_key
                    and not target_key.startswith("raw:")
                ):
                    service.add_token_to_project(
                        token,
                        target_key,
                        user_id=self._current_user_id(),
                    )
                elif new_target == "":
                    service.remove_token_from_project(
                        token,
                        user_id=self._current_user_id(),
                    )
                elif old_target == target_key:
                    service.restore_automatic_recognition(
                        token,
                        user_id=self._current_user_id(),
                    )
            except Exception as exc:
                if self._v2_project_mapping_auth_failure(exc):
                    raise
                warnings.append(
                    {
                        "token": token,
                        "diagnostics_id": record_error_diagnostic(
                            exc,
                            context=f"project_mapping.commit token={token}",
                        ),
                    }
                )
        return warnings

    @staticmethod
    def _v2_project_mapping_failure_text(failure: object) -> str:
        if isinstance(failure, dict):
            reason_code = str(failure.get("reason_code") or "mutation_failed")
            diagnostics_id = str(failure.get("diagnostics_id") or "")
            if reason_code == "session_lost":
                return _ui_t("project_mapping.session_lost")
            message = _ui_t("project_mapping.mutation_failed")
            if diagnostics_id:
                diagnostics = _ui_t("error.detail.diagnostics_reference").format(
                    diagnostics_id=diagnostics_id
                )
                return _ui_t("error.message.with_diagnostics").format(
                    message=message,
                    diagnostics=diagnostics,
                )
            return message
        return _ui_t("project_mapping.mutation_failed")

    @staticmethod
    def _v2_project_mapping_warning_text(warning: object) -> str:
        values = dict(warning) if isinstance(warning, dict) else {}
        diagnostics = _ui_t("error.detail.diagnostics_reference").format(
            diagnostics_id=str(values.get("diagnostics_id") or "-")
        )
        token = str(values.get("token") or "")
        if token:
            return _ui_t("project_mapping.partial_failure.line").format(
                token=token,
                diagnostics=diagnostics,
            )
        return diagnostics

    @staticmethod
    def _v2_project_mapping_state_text(value: object) -> str:
        state = str(value or "").strip().casefold()
        key = {
            "confirmed": "project_mapping.state.confirmed",
            "manual_override": "project_mapping.state.manual_override",
            "unmatched": "project_mapping.state.unmatched",
            "ambiguous": "project_mapping.state.ambiguous",
        }.get(state, "project_mapping.state.unknown")
        return _ui_t(key)

    @staticmethod
    def _v2_project_mapping_method_text(value: object) -> str:
        method = str(value or "").strip().casefold()
        key = {
            "manual": "project_mapping.method.manual",
            "system": "project_mapping.method.system",
            "automatic": "project_mapping.method.system",
        }.get(method, "project_mapping.method.unknown")
        return _ui_t(key)

    def _v2_start_project_mapping_mutation(
        self,
        operation,
        *,
        pending_message: str,
        completed,
        failed,
        aborted=None,
    ) -> bool:
        """Run one mapping mutation batch without blocking the Qt event loop."""
        active = self.__dict__.get("_v2_project_mapping_mutation_worker")
        if active is not None:
            is_running = getattr(active, "isRunning", None)
            if not callable(is_running) or is_running():
                self._v2_publish_project_mapping_status(
                    _ui_t("ui.controller.project_mapping.v2_start_project_mapping_mutation.text"),
                    error=True,
                )
                return False

        from costflow.workers.business_api_read_worker import (
            ProjectMappingMutationWorker,
            ReadGenerationGuard,
        )

        guard = self.__dict__.get("_v2_project_mapping_mutation_guard")
        if guard is None:
            guard = ReadGenerationGuard()
            self._v2_project_mapping_mutation_guard = guard
        generation = guard.begin()
        worker = ProjectMappingMutationWorker(
            generation=generation,
            guard=guard,
            operation=operation,
            parent=self,
        )
        self._v2_project_mapping_mutation_context = {
            "generation": generation,
            "worker": worker,
            "completed": completed,
            "failed": failed,
            "aborted": aborted or failed,
        }
        worker.completed.connect(self._v2_on_project_mapping_mutation_completed)
        worker.failed.connect(self._v2_on_project_mapping_mutation_failed)
        self._v2_retain_cloud_worker(worker)
        self._v2_project_mapping_mutation_worker = worker
        self._v2_publish_project_mapping_status(pending_message, error=False)
        worker.start()
        return True

    def _v2_on_project_mapping_mutation_completed(
        self,
        generation: int,
        result,
    ) -> None:
        context = self.__dict__.get("_v2_project_mapping_mutation_context") or {}
        guard = self.__dict__.get("_v2_project_mapping_mutation_guard")
        worker = self.__dict__.get("_v2_project_mapping_mutation_worker")
        if (
            guard is None
            or not guard.is_current(generation)
            or int(context.get("generation") or 0) != int(generation)
            or context.get("worker") is not worker
        ):
            return
        self._v2_project_mapping_mutation_worker = None
        self._v2_project_mapping_mutation_context = None
        context["completed"](result)

    def _v2_on_project_mapping_mutation_failed(
        self,
        generation: int,
        error,
    ) -> None:
        context = self.__dict__.get("_v2_project_mapping_mutation_context") or {}
        guard = self.__dict__.get("_v2_project_mapping_mutation_guard")
        worker = self.__dict__.get("_v2_project_mapping_mutation_worker")
        if (
            guard is None
            or not guard.is_current(generation)
            or int(context.get("generation") or 0) != int(generation)
            or context.get("worker") is not worker
        ):
            return
        self._v2_project_mapping_mutation_worker = None
        self._v2_project_mapping_mutation_context = None
        if self._v2_project_mapping_auth_failure(error):
            context["aborted"]({"reason_code": "session_lost", "diagnostics_id": ""})
            self._v2_project_mapping_handle_auth_failure(error)
            return
        context["failed"](
            {
                "reason_code": "mutation_failed",
                "diagnostics_id": record_error_diagnostic(
                    error,
                    context="project_mapping.mutation_failed",
                ),
            }
        )

    def _v2_publish_project_mapping_status(self, text: object, *, error: bool) -> None:
        label = self.__dict__.get("lbl_table_hint")
        if label is None:
            return
        rendered = (
            self._v2_project_mapping_failure_text(text)
            if isinstance(text, dict)
            else str(text or "")
        )
        label.setText(rendered)
        label.setToolTip(rendered)
        self._v2_project_mapping_status_active = True
        label.setStyleSheet(
            "color: #d93025; font-weight: bold;"
            if error
            else "color: #b06000; font-weight: bold;"
        )

    def _v2_clear_project_mapping_workers(
        self,
        *,
        reason: object = None,
        notify: bool = True,
    ) -> None:
        """Invalidate mapping generations and cancel publication after session loss."""
        mutation_context = (
            self.__dict__.get("_v2_project_mapping_mutation_context") or {}
        )
        callback = mutation_context.get("aborted")
        reason_state = reason or {"reason_code": "session_lost", "diagnostics_id": ""}
        if callable(callback):
            callback(reason_state)
        if notify:
            self._v2_publish_project_mapping_status(
                reason_state,
                error=True,
            )
        for dialog in tuple(
            self.__dict__.get("_v2_project_mapping_dialogs") or ()
        ):
            try:
                dialog.setEnabled(False)
                dialog.reject()
            except RuntimeError:
                continue
        for guard_name in (
            "_v2_project_mapping_read_guard",
            "_v2_project_mapping_mutation_guard",
        ):
            guard = self.__dict__.get(guard_name)
            if guard is not None:
                guard.begin()
        for worker_name in (
            "_v2_project_mapping_read_worker",
            "_v2_project_mapping_mutation_worker",
        ):
            worker = self.__dict__.get(worker_name)
            cancel = getattr(worker, "cancel", None)
            if callable(cancel):
                cancel()
        self._v2_project_mapping_read_worker = None
        self._v2_project_mapping_mutation_worker = None
        self._v2_project_mapping_mutation_context = None
        self._v2_project_mapping_read_request = None

    def _v2_refresh_after_project_mapping_mutation(self) -> None:
        if self._v2_business_api_mode():
            request = getattr(self, "_v2_request_authoritative_view", None)
            if callable(request):
                request()
                return
        refresh = getattr(self, "_v2_refresh_grid", None)
        if callable(refresh):
            refresh()

    def _v2_project_mapping_service(self):
        if self._costflow_db is None:
            raise RuntimeError("数据库未初始化。")
        from costflow.services.project_views import ProjectMappingService

        business_api_client = self._v2_project_mapping_business_api_client()
        recognition_service = None
        try:
            if (
                business_api_client is None
                and self._costflow_projects is not None
                and self._costflow_vendors is not None
            ):
                from costflow.master_data_sync import FlowRecognitionService

                recognition_service = FlowRecognitionService.from_indexes(
                    self._costflow_projects,
                    self._costflow_vendors,
                    project_aliases=self._v2_project_aliases(),
                    project_ignores=self._v2_project_alias_ignores(),
                    vendor_aliases=self._v2_vendor_aliases(),
                )
        except Exception as exc:
            print(f"_v2_project_mapping_service recognition warning: {exc}")
        return ProjectMappingService(
            self._costflow_db,
            recognition_service=recognition_service,
            business_api_client=business_api_client,
        )

    def _v2_project_mapping_item_text(
        self,
        token: str,
        *,
        bucket_label: str = "",
        metadata_snapshot=None,
    ) -> str:
        from costflow.services.i18n import t as _t

        if metadata_snapshot is None:
            raise RuntimeError("project mapping item requires one verified snapshot")
        metadata = metadata_snapshot.get(str(token or "").strip().casefold(), {})
        state = str(metadata.get("mapping_state") or "unmatched")
        method = str(metadata.get("mapping_method") or "system")
        confidence = metadata.get("confidence")
        flow_count = metadata.get("flow_count") or 0
        amount = metadata.get("split_amount_total") or 0
        bucket_text = (
            _t("dlg.project_mapping.bucket_prefix").format(bucket=bucket_label)
            if bucket_label
            else ""
        )
        try:
            confidence_text = (
                f"{float(confidence):.2f}" if confidence is not None else ""
            )
        except (TypeError, ValueError):
            confidence_text = str(confidence or "")
        try:
            amount_text = f"{float(amount):,.2f}"
        except (TypeError, ValueError):
            amount_text = str(amount or "")
        return _t("dlg.project_mapping.item").format(
            token=f"{token}",
            bucket=bucket_text,
            state=self._v2_project_mapping_state_text(state),
            method=self._v2_project_mapping_method_text(method),
            confidence=confidence_text,
            flow_count=flow_count,
            amount=amount_text,
        )

    def _v2_open_mapping_editor(self, row_id: str) -> None:

        context = self._v2_project_mapping_editor_context(row_id)
        if context is None:
            return
        target_key, requested_tokens = context
        if not self._v2_cost_summary_mapping_allowed(target_key):
            return
        from costflow.workers.business_api_read_worker import (
            ProjectMappingReadWorker,
            ReadGenerationGuard,
        )

        guard = self.__dict__.get("_v2_project_mapping_read_guard")
        if guard is None:
            guard = ReadGenerationGuard()
            self._v2_project_mapping_read_guard = guard
        previous = self.__dict__.get("_v2_project_mapping_read_worker")
        if previous is not None:
            cancel = getattr(previous, "cancel", None)
            if callable(cancel):
                cancel()
        generation = guard.begin()
        request_identity = (
            str(row_id or ""),
            target_key,
            requested_tokens,
            self._current_user_id(),
            str(self.__dict__.get("_v2_cloud_account_id") or ""),
            str(self.__dict__.get("_v2_cloud_org_id") or ""),
            str(self.__dict__.get("_v2_cloud_project_id") or ""),
            id(self.__dict__.get("_v2_cloud_runtime")),
            int(self.__dict__.get("_v2_cloud_transport_epoch") or 0),
            self._v2_project_mapping_session_id(),
        )
        self._v2_project_mapping_read_request = (
            request_identity
        )
        label = self.__dict__.get("lbl_table_hint")
        if label is not None:
            label.setText(_ui_t("ui.chrome.the_authoritative_project_mapping_snapshot_is_being_verified_the_editor_is_not_open_yet"))
            label.setStyleSheet("color: #b06000; font-weight: bold;")
        worker = ProjectMappingReadWorker(
            generation=generation,
            guard=guard,
            load=lambda: self._v2_load_project_mapping_snapshot(requested_tokens),
            parent=self,
        )
        worker.loaded.connect(self._v2_on_project_mapping_snapshot_loaded)
        worker.failed.connect(self._v2_on_project_mapping_snapshot_failed)
        self._v2_retain_cloud_worker(worker)
        self._v2_project_mapping_read_worker = worker
        worker.start()

    def _v2_cost_summary_mapping_allowed(self, project_id: str) -> bool:
        if self._costflow_db is None:
            return False
        try:
            from costflow.services.permission_contract import ACTION_EDIT_MAPPING

            decision = self._v2_permission_decision(
                ACTION_EDIT_MAPPING,
                scope={"project_id": str(project_id or "")},
            )
            if decision.allowed:
                return True
            QMessageBox.warning(
                self,
                _ui_t("ui.chrome.project_mapping"),
                _ui_t("permission.denied"),
            )
            return False
        except Exception as exc:
            QMessageBox.warning(
                self,
                _ui_t("ui.chrome.project_mapping"),
                _ui_error_message('dlg.project_mapping.permission_failed', exc, context='project_mapping._v2_cost_summary_mapping_allowed'),
            )
            return False

    def _v2_project_mapping_editor_context(
        self,
        row_id: str,
    ) -> tuple[str, tuple[str, ...]] | None:
        row = self._v2_grid_row_by_id(row_id)
        if row is None:
            return None
        target_key = str(
            row.raw_cells.get("project_key")
            or row.raw_cells.get("project_id")
            or row.raw_cells.get("summary_project_id")
            or ""
        )
        if not target_key:
            return None
        model = (
            self._v2_dyn_grid.grid_model()
            if self.__dict__.get("_v2_dyn_grid") is not None
            else None
        )
        all_rows = list(model.rows()) if model is not None else []
        tokens: list[str] = []
        seen: set[str] = set()
        for item in all_rows:
            item_project_id = str(
                item.raw_cells.get("project_key")
                or item.raw_cells.get("project_id")
                or item.raw_cells.get("summary_project_id")
                or ""
            ).strip()
            if not item_project_id:
                continue
            for token in list(
                item.raw_cells.get("summary_source_project_tokens")
                or item.raw_cells.get("filter_names")
                or item.raw_cells.get("raw_tokens")
                or []
            ):
                clean_token = str(token or "").strip()
                folded = clean_token.casefold()
                if clean_token and folded not in seen:
                    seen.add(folded)
                    tokens.append(clean_token)
        if not tokens:
            return None
        return target_key, tuple(tokens)

    def _v2_load_project_mapping_snapshot(self, source_project_tokens: tuple[str, ...]):
        if self._v2_business_api_mode():
            from costflow.services.business_api_read_models import (
                load_project_mapping_snapshot_for_desktop,
            )

            result = load_project_mapping_snapshot_for_desktop(
                self._costflow_db,
                getattr(self, "_costflow_cloud", None),
                source_project_tokens=source_project_tokens,
            )
            if result.source != "api_live":
                raise RuntimeError(
                    result.diagnostic or "project mapping snapshot is unavailable"
                )
            return result
        if self._costflow_db is None:
            return MappingProxyType({})
        rows = self._costflow_db.fetchall(
            """
            SELECT source_project_token, project_id, mapping_state, mapping_method,
                   confidence, flow_count, split_amount_total
            FROM cloud_project_mapping
            WHERE org_id='local' AND is_deleted=0
            """
        )
        return MappingProxyType(
            {
                str(row["source_project_token"] or "").strip().casefold():
                MappingProxyType({key: row[key] for key in row.keys()})
                for row in rows
                if str(row["source_project_token"] or "").strip()
            }
        )

    def _v2_on_project_mapping_snapshot_loaded(self, generation: int, result) -> None:
        guard = self.__dict__.get("_v2_project_mapping_read_guard")
        if guard is None or not guard.is_current(generation):
            return
        request = self.__dict__.get("_v2_project_mapping_read_request")
        if not request:
            return
        (
            row_id,
            target_key,
            requested_tokens,
            user_id,
            account_id,
            org_id,
            cloud_project_id,
            runtime_identity,
            transport_epoch,
            session_id,
        ) = request
        current_context = self._v2_project_mapping_editor_context(row_id)
        current_request_identity = (
            str(row_id or ""),
            current_context[0] if current_context is not None else "",
            current_context[1] if current_context is not None else (),
            self._current_user_id(),
            str(self.__dict__.get("_v2_cloud_account_id") or ""),
            str(self.__dict__.get("_v2_cloud_org_id") or ""),
            str(self.__dict__.get("_v2_cloud_project_id") or ""),
            id(self.__dict__.get("_v2_cloud_runtime")),
            int(self.__dict__.get("_v2_cloud_transport_epoch") or 0),
            self._v2_project_mapping_session_id(),
        )
        if (
            current_context is None
            or current_request_identity
            != (
                str(row_id or ""),
                target_key,
                tuple(requested_tokens),
                user_id,
                account_id,
                org_id,
                cloud_project_id,
                runtime_identity,
                transport_epoch,
                session_id,
            )
        ):
            self._v2_on_project_mapping_snapshot_failed(
                generation,
                "project mapping editor authority identity changed while validation was running",
            )
            return
        if not self._v2_cost_summary_mapping_allowed(target_key):
            self._v2_clear_project_mapping_pending_status()
            return
        metadata = getattr(result, "metadata", result)
        expected = tuple(token.casefold() for token in requested_tokens)
        if (
            not isinstance(metadata, MappingProxyType)
            or tuple(metadata.keys()) != expected
        ):
            # Local recovery metadata may not contain unmatched rows.  Cloud mode
            # is exact and complete; only that mode enforces identity equality.
            if self._v2_business_api_mode():
                self._v2_on_project_mapping_snapshot_failed(
                    generation,
                    "project mapping snapshot identities are incomplete",
                )
                return
        self._v2_clear_project_mapping_pending_status()
        self._v2_show_mapping_editor_from_snapshot(row_id, metadata)

    def _v2_on_project_mapping_snapshot_failed(
        self,
        generation: int,
        error,
    ) -> None:
        guard = self.__dict__.get("_v2_project_mapping_read_guard")
        if guard is None or not guard.is_current(generation):
            return
        if self._v2_project_mapping_auth_failure(error):
            self._v2_project_mapping_handle_auth_failure(error)
            return

        self._v2_clear_project_mapping_pending_status()
        QMessageBox.warning(
            self,
            _ui_t("ui.chrome.project_mapping_unavailable"),
            _ui_error_message(
                "project_mapping.snapshot_failed",
                error,
                context="project_mapping._v2_on_project_mapping_snapshot_failed",
            ),
        )

    def _v2_project_mapping_session_id(self) -> str:
        cloud = getattr(self, "_costflow_cloud", None)
        provider = getattr(cloud, "session_id", None)
        if not callable(provider):
            return ""
        try:
            return str(provider() or "")
        except Exception:
            return ""

    @staticmethod
    def _v2_project_mapping_auth_failure(error) -> bool:
        from costflow.services.business_api_client import BusinessApiAuthError
        from costflow.services.cloud_runtime import CloudRuntimeAuthError

        return isinstance(error, (BusinessApiAuthError, CloudRuntimeAuthError))

    def _v2_clear_project_mapping_pending_status(self) -> None:
        label = self.__dict__.get("lbl_table_hint")
        if label is not None and bool(
            self.__dict__.pop("_v2_project_mapping_status_active", False)
        ):
            label.setText("")
            label.setToolTip("")
            label.setStyleSheet("")

    def _v2_show_mapping_editor_from_snapshot(
        self,
        row_id: str,
        mapping_metadata,
    ) -> None:
        """Build and wire the mapping editor from one verified authority snapshot."""
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import (
            QDialog,
            QHBoxLayout,
            QLabel,
            QLineEdit,
            QListWidget,
            QListWidgetItem,
            QPushButton,
            QVBoxLayout,
        )

        from costflow.services.i18n import t as _t

        row = self._v2_grid_row_by_id(row_id)
        if row is None:
            return
        target_key = str(
            row.raw_cells.get("project_key")
            or row.raw_cells.get("project_id")
            or row.raw_cells.get("summary_project_id")
            or ""
        )
        if not target_key:
            return
        target_name = str(
            row.cells.get("summary_project_name")
            or row.raw_cells.get("project_name")
            or target_key
        )
        model = (
            self._v2_dyn_grid.grid_model()
            if self.__dict__.get("_v2_dyn_grid") is not None
            else None
        )
        all_rows = list(model.rows()) if model is not None else []
        token_to_bucket: dict = {}
        own_tokens: list = []
        for grid_row in all_rows:
            bucket_key = str(
                grid_row.raw_cells.get("project_key")
                or grid_row.raw_cells.get("project_id")
                or grid_row.raw_cells.get("summary_project_id")
                or ""
            ).strip()
            if not bucket_key:
                continue
            bucket_label = str(
                grid_row.cells.get("summary_project_name")
                or grid_row.raw_cells.get("project_name")
                or bucket_key
            )
            tokens = list(
                grid_row.raw_cells.get("summary_source_project_tokens")
                or grid_row.raw_cells.get("filter_names")
                or grid_row.raw_cells.get("raw_tokens")
                or []
            )
            for token in tokens:
                if not token:
                    continue
                key = str(token).strip().casefold()
                if key not in token_to_bucket:
                    token_to_bucket[key] = (
                        str(token).strip(),
                        bucket_key,
                        bucket_label,
                    )
                if bucket_key == target_key:
                    own_tokens.append((str(token).strip(), key))
        overrides = dict(self._v2_get_cost_summary_token_overrides())
        key_to_token = {key: value[0] for key, value in token_to_bucket.items()}

        dialog = QDialog(self)
        dialog.setWindowTitle(
            _t("dlg.project_mapping.title").format(project=target_name)
        )
        dialog.resize(640, 500)
        layout = QVBoxLayout(dialog)
        layout.addWidget(
            QLabel(
                _t("dlg.project_mapping.summary").format(
                    project=target_name,
                    count=len(own_tokens),
                ),
            )
        )
        search = QLineEdit(dialog)
        search.setPlaceholderText(_ui_t("ui.chrome.search_token_supports_chinese_and_english_fragments"))
        layout.addWidget(search)

        layout.addWidget(
            QLabel(_ui_t("ui.chrome.tokens_currently_in_this_project_uncheck_remove_from_project"))
        )
        own_list = QListWidget(dialog)
        for token, key in sorted(
            set(own_tokens),
            key=lambda item: item[0].casefold(),
        ):
            item = QListWidgetItem(
                self._v2_project_mapping_item_text(
                    token,
                    metadata_snapshot=mapping_metadata,
                )
            )
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            override = overrides.get(key)
            checked = override is None or override == target_key
            item.setCheckState(
                Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            )
            item.setData(Qt.ItemDataRole.UserRole, key)
            own_list.addItem(item)
        layout.addWidget(own_list, 2)

        layout.addWidget(QLabel(_ui_t("ui.chrome.tokens_in_other_projects_check_reroute_to_this_project")))
        other_list = QListWidget(dialog)
        own_keys = {key for _, key in own_tokens}
        other_tokens = [
            (token, key, label)
            for key, (token, bucket_key, label) in token_to_bucket.items()
            if key not in own_keys and bucket_key != target_key
        ]
        for token, key, label in sorted(
            other_tokens,
            key=lambda item: item[0].casefold(),
        ):
            item = QListWidgetItem(
                self._v2_project_mapping_item_text(
                    token,
                    bucket_label=label,
                    metadata_snapshot=mapping_metadata,
                )
            )
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            override = overrides.get(key)
            checked = override == target_key
            item.setCheckState(
                Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            )
            item.setData(Qt.ItemDataRole.UserRole, key)
            other_list.addItem(item)
        layout.addWidget(other_list, 3)

        def _do_search(query: str) -> None:
            query = (query or "").strip().casefold()
            for widget in (own_list, other_list):
                for index in range(widget.count()):
                    item = widget.item(index)
                    text = item.text().casefold()
                    item.setHidden(bool(query) and query not in text)

        search.textChanged.connect(_do_search)

        button_row = QHBoxLayout()
        unmatched_button = QPushButton(_ui_t("ui.chrome.show_unmatched_tokens_only"), dialog)
        low_confidence_button = QPushButton(_ui_t("ui.chrome.show_low_confidence_tokens_only"), dialog)
        affected_button = QPushButton(_ui_t("ui.chrome.view_affected_flow_details"), dialog)
        restore_button = QPushButton(_ui_t("ui.chrome.restore_automatic_recognition"), dialog)
        button_row.addWidget(unmatched_button)
        button_row.addWidget(low_confidence_button)
        button_row.addWidget(affected_button)
        button_row.addWidget(restore_button)
        button_row.addStretch()
        cancel_button = QPushButton(_ui_t("common.cancel"), dialog)
        save_button = QPushButton(_ui_t("ui.chrome.apply_and_refresh"), dialog)
        save_button.setStyleSheet("font-weight: bold;")
        button_row.addWidget(cancel_button)
        button_row.addWidget(save_button)
        layout.addLayout(button_row)
        cancel_button.clicked.connect(dialog.reject)

        def _metadata_for_item(item):
            key = item.data(Qt.ItemDataRole.UserRole)
            token = key_to_token.get(key, key)
            return mapping_metadata.get(str(token or "").strip().casefold(), {})

        def _filter_items(kind: str) -> None:
            for widget in (own_list, other_list):
                for index in range(widget.count()):
                    item = widget.item(index)
                    metadata = _metadata_for_item(item)
                    if kind == "unmatched":
                        hidden = str(
                            metadata.get("mapping_state") or "unmatched"
                        ) not in {"unmatched", "ambiguous", ""}
                    else:
                        try:
                            hidden = (
                                float(metadata.get("confidence") or 0.0) >= 0.8
                            )
                        except (TypeError, ValueError):
                            hidden = False
                    item.setHidden(hidden)

        def _selected_mapping_tokens() -> list[str]:
            tokens = []
            for widget in (own_list, other_list):
                for item in widget.selectedItems():
                    key = item.data(Qt.ItemDataRole.UserRole)
                    tokens.append(key_to_token.get(key, key))
            return [str(token) for token in tokens if str(token).strip()]

        def _show_affected() -> None:
            tokens = _selected_mapping_tokens()
            if not tokens:
                QMessageBox.information(
                    dialog,
                    _ui_t("ui.chrome.affected_flows"),
                    _ui_t("ui.chrome.please_select_a_token_first"),
                )
                return
            rows, state = self._v2_affected_flow_preview_rows(tokens[:1])
            preview = "\n".join(
                f"{item['record_key']} | {item['request_no']} | {item['amount']}"
                for item in rows[:30]
            )
            if state in {"api_unavailable", "unavailable"}:
                preview = _ui_t("project_mapping.preview.unavailable")
            elif state == "api_cache_stale" and preview:
                preview = (
                    _ui_t("project_mapping.preview.cache_stale") + "\n\n" + preview
                )
            QMessageBox.information(
                dialog,
                _ui_t("ui.chrome.affected_flows"),
                preview or _ui_t("ui.chrome.no_affected_flows_found"),
            )

        def _restore_selected() -> None:
            tokens = _selected_mapping_tokens()
            if not tokens:
                QMessageBox.information(
                    dialog,
                    _ui_t("ui.chrome.restore_automatic_recognition"),
                    _ui_t("ui.chrome.please_select_a_token_first"),
                )
                return

            def _commit_restore() -> tuple[str, ...]:
                service = self._v2_project_mapping_service()
                warnings = []
                for token in tokens:
                    try:
                        service.restore_automatic_recognition(
                            token,
                            user_id=self._current_user_id(),
                        )
                    except Exception as exc:
                        if self._v2_project_mapping_auth_failure(exc):
                            raise
                        warnings.append(
                            {
                                "token": token,
                                "diagnostics_id": record_error_diagnostic(
                                    exc,
                                    context=f"project_mapping.restore token={token}",
                                ),
                            }
                        )
                return tuple(warnings)

            def _restore_completed(warnings) -> None:
                dialog.setEnabled(True)
                if warnings:
                    QMessageBox.warning(
                        dialog,
                        _ui_t("ui.chrome.restore_automatic_recognition"),
                        "\n".join(
                            self._v2_project_mapping_warning_text(item)
                            for item in tuple(warnings)[:8]
                        ),
                    )
                self._v2_bump_data_gen()
                self._v2_refresh_after_project_mapping_mutation()
                dialog.accept()

            def _restore_failed(error: object) -> None:
                dialog.setEnabled(True)
                self._v2_publish_project_mapping_status(error, error=True)
                QMessageBox.warning(
                    dialog,
                    _ui_t("ui.chrome.restore_automatic_recognition"),
                    self._v2_project_mapping_failure_text(error),
                )

            def _restore_aborted(error: object) -> None:
                self._v2_publish_project_mapping_status(error, error=True)
                dialog.setEnabled(False)
                dialog.reject()

            dialog.setEnabled(False)
            if not self._v2_start_project_mapping_mutation(
                _commit_restore,
                pending_message=_ui_t("project_mapping.restore_pending"),
                completed=_restore_completed,
                failed=_restore_failed,
                aborted=_restore_aborted,
            ):
                dialog.setEnabled(True)

        unmatched_button.clicked.connect(lambda: _filter_items("unmatched"))
        low_confidence_button.clicked.connect(lambda: _filter_items("low_conf"))
        affected_button.clicked.connect(_show_affected)
        restore_button.clicked.connect(_restore_selected)

        def _on_save() -> None:
            new_overrides = dict(overrides)
            for index in range(own_list.count()):
                item = own_list.item(index)
                key = item.data(Qt.ItemDataRole.UserRole)
                if item.checkState() == Qt.CheckState.Checked:
                    if new_overrides.get(key) == target_key:
                        del new_overrides[key]
                else:
                    new_overrides[key] = ""
            for index in range(other_list.count()):
                item = other_list.item(index)
                key = item.data(Qt.ItemDataRole.UserRole)
                if item.checkState() == Qt.CheckState.Checked:
                    new_overrides[key] = target_key
                elif new_overrides.get(key) == target_key:
                    del new_overrides[key]

            def _commit_changes() -> tuple[dict[str, str], ...]:
                return tuple(
                    self._v2_commit_project_mapping_service_changes(
                        target_key,
                        key_to_token,
                        overrides,
                        new_overrides,
                    )
                )

            def _save_completed(service_warnings) -> None:
                dialog.setEnabled(True)
                if not self._v2_business_api_mode() and not service_warnings:
                    self._v2_set_cost_summary_token_overrides(new_overrides)
                self._v2_bump_data_gen()
                self._v2_refresh_after_project_mapping_mutation()
                if service_warnings:
                    QMessageBox.warning(
                        self,
                        _ui_t("ui.chrome.project_mapping"),
                        _ui_t("dlg.project_mapping.partial_write_failed").format(
                            warnings="\n".join(
                                self._v2_project_mapping_warning_text(item)
                                for item in tuple(service_warnings)[:5]
                            )
                        ),
                    )
                dialog.accept()

            def _save_failed(error: object) -> None:
                dialog.setEnabled(True)
                self._v2_publish_project_mapping_status(error, error=True)
                QMessageBox.warning(
                    self,
                    _ui_t("ui.chrome.project_mapping"),
                    self._v2_project_mapping_failure_text(error),
                )

            def _save_aborted(error: object) -> None:
                self._v2_publish_project_mapping_status(error, error=True)
                dialog.setEnabled(False)
                dialog.reject()

            dialog.setEnabled(False)
            if not self._v2_start_project_mapping_mutation(
                _commit_changes,
                pending_message=_ui_t("project_mapping.save_pending"),
                completed=_save_completed,
                failed=_save_failed,
                aborted=_save_aborted,
            ):
                dialog.setEnabled(True)

        save_button.clicked.connect(_on_save)
        dialogs = self.__dict__.setdefault("_v2_project_mapping_dialogs", [])
        dialogs.append(dialog)
        try:
            dialog.exec()
        finally:
            self._v2_project_mapping_dialogs = [
                candidate
                for candidate in (
                    self.__dict__.get("_v2_project_mapping_dialogs") or ()
                )
                if candidate is not dialog
            ]

    def _v2_project_mapping_business_api_client(self):
        """Return online mapping authority; cloud mode can never fall through."""
        if not self._v2_business_api_mode():
            return None
        if self._costflow_db is None:
            raise RuntimeError("business authority is unavailable")
        from costflow.services.business_api_client import (
            build_business_api_client_from_cloud,
        )

        client = build_business_api_client_from_cloud(
            self._costflow_db,
            getattr(self, "_costflow_cloud", None),
        )
        if not client.is_available():
            raise RuntimeError(
                "business api is unavailable; local mapping authority is disabled"
            )
        return client

    def _v2_affected_flow_preview_rows(self, tokens) -> tuple[list[dict], str]:
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return [], "api_unavailable"
        from costflow.recovery.runtime_mode import (
            local_flow_recovery_explicitly_enabled,
        )

        clean_tokens = {
            str(token or "").strip().casefold()
            for token in (tokens or ())
            if str(token or "").strip()
        }
        if not clean_tokens:
            return [], ""
        if not self._v2_business_api_mode():
            if local_flow_recovery_explicitly_enabled(db):
                from costflow.recovery.legacy_flow_runtime import affected_flow_rows

                return affected_flow_rows(self, sorted(clean_tokens)[0]), "local_recovery"
            if str(
                getattr(self, "_business_api_source_runtime_state", "") or ""
            ) in {"api_unavailable", "unavailable", "api_cache_stale"}:
                self._set_business_api_source_unavailable()
            return [], "api_unavailable"
        if not self._v2_business_api_source_rows_available_for_runtime():
            return [], "api_unavailable"
        projection_rows, projection_state = (
            self._v2_cloud_projection_rows_for_runtime()
        )
        if projection_rows is None:
            return [], projection_state
        matching_sources: dict[str, object] = {}
        for record in getattr(self, "_costflow_records", ()) or ():
            getter = getattr(record, "get", None)
            if not callable(getter):
                continue
            searchable = " ".join(
                str(getter(field, "") or "").casefold()
                for field in (
                    "sw_project_addr",
                    "desc_project_addr",
                    "desc_project",
                )
            )
            if not any(token in searchable for token in clean_tokens):
                continue
            record_key = str(getattr(record, "record_key", "") or "").strip()
            if record_key:
                matching_sources[record_key] = record
        preview: list[dict] = []
        seen: set[str] = set()
        for detail in projection_rows:
            record_key = str(detail.get("record_key") or "").strip()
            source = matching_sources.get(record_key)
            if source is None or record_key in seen:
                continue
            seen.add(record_key)
            getter = source.get
            preview.append(
                {
                    "record_key": record_key,
                    "request_no": str(getter("request_no", "") or ""),
                    "amount": detail.get(
                        "amount",
                        detail.get("split_amount", ""),
                    ),
                }
            )
        return preview, projection_state
