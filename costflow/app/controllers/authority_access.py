"""Qt-thread-safe orchestration for online permissions and scoped authority reads."""

from __future__ import annotations

import time
from functools import partial

from PyQt6.QtWidgets import QMessageBox

from costflow.services.error_guard import (
    record_error_diagnostic,
)
from costflow.services.error_guard import (
    safe_error_message as _ui_error_message,
)
from costflow.services.error_guard import (
    safe_permission_detail as _ui_permission_detail,
)
from costflow.services.i18n import t
from costflow.services.i18n import t as _ui_t


class AuthorityAccessMixin:
    """Keep permission network reads off the Qt thread and fail closed."""

    _V2_PERMISSION_SNAPSHOT_LEASE_SECONDS = 30.0
    _V2_PERMISSION_SNAPSHOT_REFRESH_SECONDS = 15.0
    _V2_PERMISSION_SNAPSHOT_TIMEOUT_SECONDS = 10.0

    def _v2_permission_request_identity(
        self,
        user_id: str,
        project_uids: tuple[str, ...],
    ) -> tuple[str, tuple[str, ...], int, str]:
        return (
            str(user_id or ""),
            tuple(project_uids),
            int(self.__dict__.get("_v2_cloud_transport_epoch") or 0),
            self._v2_scoped_cloud_session_id(),
        )

    def _v2_permission_snapshot_is_current(
        self,
        snapshot,
        *,
        user_id: str,
        project_uids: tuple[str, ...],
    ) -> bool:
        """Require exact online identity plus a short fail-closed freshness lease."""
        binding = self.__dict__.get("_v2_permission_snapshot_binding")
        if not isinstance(binding, dict):
            return False
        expected_identity = self._v2_permission_request_identity(
            user_id,
            project_uids,
        )
        versions = dict(getattr(snapshot, "snapshot_versions", {}) or {})
        expected_scopes = {"", *project_uids}
        return bool(
            snapshot is not None
            and str(getattr(snapshot, "source", "")) == "api_live"
            and str(getattr(snapshot, "user_id", "")) == str(user_id or "")
            and tuple(getattr(snapshot, "project_uids", ()) or ())
            == tuple(project_uids)
            and tuple(binding.get("request_identity") or ()) == expected_identity
            and set(versions) == expected_scopes
            and all(str(value or "").strip() for value in versions.values())
            and tuple(binding.get("permission_revision") or ())
            == tuple(sorted((str(key), str(value)) for key, value in versions.items()))
            and time.monotonic() < float(binding.get("expires_at") or 0.0)
        )

    def _v2_business_api_mode(self) -> bool:
        """Return cloud authority mode without allowing exceptions to opt into local."""
        cloud_active = False
        authority_active = getattr(self, "_v2_cloud_authority_active", None)
        if callable(authority_active):
            try:
                cloud_active = bool(authority_active())
            except Exception:
                cloud_active = True
        cloud = self.__dict__.get("_costflow_cloud")
        cloud_configured = bool(
            cloud is not None
            and (
                getattr(cloud, "is_configured", False)
                or getattr(cloud, "is_logged_in", False)
            )
        )
        if cloud_active or cloud_configured:
            return True
        db = self.__dict__.get("_costflow_db")
        if db is None:
            return False
        # No configured cloud runtime/client plus the explicit local identity is
        # the supported development/recovery seam.  A mere default setting does
        # not turn that isolated seam into an online authority session.
        if self._current_user_id() == "local":
            return False
        try:
            from costflow.services.business_api_read_models import (
                business_api_read_models_enabled,
            )

            return bool(business_api_read_models_enabled(db))
        except Exception:
            # An initialized database with an unreadable authority setting is not
            # an explicit local/recovery seam, so it remains fail-closed cloud mode.
            return True

    def _v2_prefetch_business_permissions(
        self,
        project_uids=(),
        *,
        force: bool = False,
    ) -> bool:
        """Start one complete permission-snapshot load outside the Qt thread."""
        if getattr(self.__dict__.get("_v2_cloud_runtime"), "offline_read_identity", None):
            return False
        if not self._v2_business_api_mode():
            return False
        db = self.__dict__.get("_costflow_db")
        user_id = self._current_user_id()
        if db is None or not user_id or user_id == "local":
            self._v2_set_permission_snapshot_unavailable(
                "online user identity is unavailable"
            )
            return False
        clean_projects = {
            str(project_uid or "").strip()
            for project_uid in project_uids
            if str(project_uid or "").strip()
        }
        current = self.__dict__.get("_v2_permission_snapshot")
        if current is not None and str(getattr(current, "user_id", "")) == user_id:
            clean_projects.update(tuple(getattr(current, "project_uids", ()) or ()))
        previous_request = self.__dict__.get("_v2_permission_snapshot_request")
        if (isinstance(previous_request, tuple) and len(previous_request) == 4
                and previous_request == self._v2_permission_request_identity(user_id, previous_request[1])):
            # SSE can force another refresh while the snapshot is unavailable.
            # Keep all already requested scopes until the identity is cleared.
            clean_projects.update(previous_request[1])
        requested = tuple(sorted(clean_projects))
        request_identity = self._v2_permission_request_identity(user_id, requested)
        if (
            not force
            and self._v2_permission_snapshot_is_current(
                current,
                user_id=user_id,
                project_uids=requested,
            )
        ):
            return True
        if (
            self.__dict__.get("_v2_permission_snapshot_state") == "loading"
            and self.__dict__.get("_v2_permission_snapshot_request")
            == request_identity
        ):
            return True
        if (
            not force
            and self.__dict__.get("_v2_permission_snapshot_state") == "unavailable"
            and self.__dict__.get("_v2_permission_snapshot_request")
            == request_identity
        ):
            return False

        from costflow.services.business_api_read_models import (
            load_business_permission_snapshot_for_desktop,
        )
        from costflow.workers.business_api_read_worker import (
            FlowProjectionReadWorker,
            ReadGenerationGuard,
        )

        guard = self.__dict__.get("_v2_permission_snapshot_guard")
        if guard is None:
            guard = ReadGenerationGuard()
            self._v2_permission_snapshot_guard = guard
        previous = self.__dict__.get("_v2_permission_snapshot_worker")
        if previous is not None:
            cancel = getattr(previous, "cancel", None)
            if callable(cancel):
                cancel()
        generation = guard.begin()
        cloud = self.__dict__.get("_costflow_cloud")
        retain_snapshot = self._v2_permission_snapshot_is_current(
            current,
            user_id=user_id,
            project_uids=tuple(getattr(current, "project_uids", ()) or ()),
        )
        # Retain same-session receipt identity while permissions are unavailable.
        # No action may use this binding as a lease without a valid snapshot.
        binding = self.__dict__.get("_v2_permission_snapshot_binding") or {}
        if not retain_snapshot and binding.get("request_identity") != request_identity:
            self._v2_permission_snapshot_binding = None
            reset_ledger = getattr(self, "_v2_reset_financial_ledger", None)
            if callable(reset_ledger):
                reset_ledger()
        # A refresh is not a revocation. Retain only the existing, unexpired
        # online lease; this never extends its expiry or grants a new scope.
        if not retain_snapshot:
            self._v2_permission_snapshot = None
        self._v2_permission_snapshot_state = "loading"
        self._v2_permission_snapshot_error = ""
        self._v2_permission_snapshot_request = request_identity
        if not retain_snapshot:
            self._v2_publish_permission_status(t("permission.verifying"), error=False)
        worker = FlowProjectionReadWorker(
            generation=generation,
            guard=guard,
            load=lambda: load_business_permission_snapshot_for_desktop(
                db,
                cloud,
                user_id=user_id,
                project_uids=requested,
            ),
            parent=self,
        )
        worker.loaded.connect(self._v2_on_permission_snapshot_loaded)
        worker.failed.connect(self._v2_on_permission_snapshot_failed)
        self._v2_permission_snapshot_worker = worker
        retain = getattr(self, "_v2_retain_cloud_worker", None)
        if callable(retain):
            retain(worker)
        worker.start()
        from PyQt6.QtCore import QTimer

        QTimer.singleShot(
            int(self._V2_PERMISSION_SNAPSHOT_TIMEOUT_SECONDS * 1000),
            lambda: self._v2_permission_snapshot_timeout(generation),
        )
        return True

    def _v2_permission_snapshot_timeout(self, generation: int) -> None:
        guard = self.__dict__.get("_v2_permission_snapshot_guard")
        if (
            guard is not None
            and guard.is_current(generation)
            and self.__dict__.get("_v2_permission_snapshot_state") == "loading"
        ):
            self._v2_set_permission_snapshot_unavailable("permission request timed out")

    def _v2_refresh_permission_snapshot(self, generation: int) -> None:
        guard = self.__dict__.get("_v2_permission_snapshot_guard")
        if (
            guard is not None
            and guard.is_current(generation)
            and self.__dict__.get("_v2_permission_snapshot_state") == "ready"
        ):
            self._v2_prefetch_business_permissions(force=True)

    def _v2_on_permission_snapshot_loaded(self, generation: int, result) -> None:
        guard = self.__dict__.get("_v2_permission_snapshot_guard")
        if guard is None or not guard.is_current(generation):
            return
        request = self.__dict__.get("_v2_permission_snapshot_request")
        if not isinstance(request, tuple) or len(request) != 4:
            self._v2_set_permission_snapshot_unavailable(
                "online permission snapshot request identity is invalid"
            )
            return
        user_id, project_uids, _transport_epoch, _session_id = request
        versions = dict(getattr(result, "snapshot_versions", {}) or {})
        if (
            str(getattr(result, "source", "")) != "api_live"
            or str(getattr(result, "user_id", "")) != user_id
            or self._current_user_id() != user_id
            or tuple(getattr(result, "project_uids", ()) or ()) != tuple(project_uids)
            or request
            != self._v2_permission_request_identity(user_id, tuple(project_uids))
            or set(versions) != {"", *project_uids}
            or not all(str(value or "").strip() for value in versions.values())
        ):
            self._v2_set_permission_snapshot_unavailable(
                str(getattr(result, "diagnostic", ""))
                or "online permission snapshot identity is invalid"
            )
            return
        loaded_at = time.monotonic()
        previous_binding = self.__dict__.get("_v2_permission_snapshot_binding") or {}
        previous_ledger_revision = previous_binding.get("permission_revision")
        next_ledger_revision = tuple(sorted((str(key), str(value)) for key, value in versions.items()))
        def decisions(snapshot):
            return tuple(sorted(
                (str(key), bool(getattr(value, "allowed", False)), str(getattr(value, "reason", "")))
                for key, value in (getattr(snapshot, "decisions", None) or {}).items()
            ))

        # Presentation identity is not an authorization lease. It may survive
        # lease expiry, when the usable snapshot is deliberately discarded.
        # A fresh, validated response is still required before any write.
        presentation_signature = (request, next_ledger_revision, decisions(result))
        same_authority = self.__dict__.get("_v2_permission_presentation_signature") == presentation_signature
        reset_ledger = getattr(self, "_v2_reset_financial_ledger", None)
        if previous_ledger_revision != next_ledger_revision and callable(reset_ledger):
            reset_ledger()
        self._v2_permission_snapshot = result
        self._v2_permission_snapshot_binding = {
            "request_identity": request,
            "permission_revision": tuple(
                sorted((str(key), str(value)) for key, value in versions.items())
            ),
            "loaded_at": loaded_at,
            "expires_at": loaded_at
            + float(self._V2_PERMISSION_SNAPSHOT_LEASE_SECONDS),
        }
        self._v2_permission_snapshot_state = "ready"
        self._v2_permission_snapshot_error = ""
        self._v2_publish_permission_status("", error=False)
        from PyQt6.QtCore import QTimer

        QTimer.singleShot(
            int(self._V2_PERMISSION_SNAPSHOT_REFRESH_SECONDS * 1000),
            lambda: self._v2_refresh_permission_snapshot(generation),
        )
        # A normal 15-second lease renewal changes only its expiry. Rebuilding
        # the unchanged grid here resets Qt selection and can close an active
        # dropdown before commitData, so the user's edit never reaches HTTP.
        retain_reconnect_surface = getattr(self, "_v2_retain_reconnect_permission_surface", None)
        retained_reconnect_surface = (
            callable(retain_reconnect_surface) and retain_reconnect_surface(presentation_signature)
        )
        if retained_reconnect_surface:
            self._v2_permission_presentation_signature = presentation_signature
        if not (same_authority or retained_reconnect_surface):
            self.__dict__.pop("_v2_permission_presentation_signature", None)
            self._v2_repaint_permission_view_preserving_selection()
            # Repainting can discover a new scope and start another read. Do
            # not mark that temporarily restricted presentation as up to date.
            if (self.__dict__.get("_v2_permission_snapshot") is result
                    and self.__dict__.get("_v2_permission_snapshot_state") == "ready"):
                self._v2_permission_presentation_signature = presentation_signature
        elif (self.__dict__.get("_v2_cloud_snapshot") is not None
                and not self.__dict__.get("_v2_cloud_loading_scope")
                and not self.__dict__.get("_v2_cloud_showing_last_known")
                and not self.__dict__.get("_v2_cloud_page_unavailable_reason")
                and not self.__dict__.get("_v2_cloud_publication_error")):
            # Installation may have reached the ledger terminal while this
            # lease was refreshing. Retry that guarded receipt transition
            # without resetting the unchanged grid or waiting for another SSE.
            ledger_displayed = getattr(self, "_v2_ledger_authority_displayed", None)
            snapshot = self._v2_cloud_snapshot
            if (callable(ledger_displayed)
                    and getattr(getattr(snapshot, "scope", None), "view_key", None)
                    == getattr(self.__dict__.get("_v2_view_mode"), "value", None)):
                ledger_displayed(snapshot)
        self._v2_resume_pending_edit_authorization()
        pending = self.__dict__.pop("_v2_pending_import_authorization", None)
        if not isinstance(pending, tuple) or len(pending) != 4:
            return
        pending_request, action, title, on_allowed = pending
        if pending_request != request or not callable(on_allowed):
            return

        from PyQt6.QtCore import QTimer

        def resume_import() -> None:
            decision = self._v2_permission_decision(str(action))
            if not decision.allowed:
                QMessageBox.warning(
                    self,
                    str(title),
                    _ui_permission_detail(decision.reason, context='authority_access.resume_import'),
                )
                return
            on_allowed()

        QTimer.singleShot(0, resume_import)

    def _v2_repaint_permission_view_preserving_selection(self) -> None:
        """Keep a pending user action bound to the same rows across a permission repaint."""
        from PyQt6.QtCore import QItemSelection, QItemSelectionModel, QItemSelectionRange

        grid = self.__dict__.get("_v2_dyn_grid")
        model = grid.grid_model() if grid is not None else None
        selection = grid.selectionModel() if grid is not None else None
        ranges = []
        current = None
        if model is not None and selection is not None:
            rows = model.rows()
            for item in selection.selection():
                if 0 <= item.top() <= item.bottom() < len(rows):
                    ranges.append((
                        item.top(), item.bottom(), item.left(), item.right(),
                        tuple(row.row_id for row in rows[item.top():item.bottom() + 1]),
                    ))
            index = grid.currentIndex()
            if index.isValid() and 0 <= index.row() < len(rows):
                current = (index.row(), index.column(), rows[index.row()].row_id)
        vertical = grid.verticalScrollBar().value() if grid is not None else None
        horizontal = grid.horizontalScrollBar().value() if grid is not None else None

        repaint = getattr(self, "_v2_repaint_current_authoritative_view", None)
        self._v2_permission_repaint_active = True
        try:
            repainted = bool(callable(repaint) and repaint())
            if not repainted:
                refresh = getattr(self, "_v2_refresh_grid", None)
                if callable(refresh):
                    refresh()
            if model is not None and selection is not None and grid.grid_model() is model:
                rows = model.rows()
                restored = QItemSelection()
                for top, bottom, left, right, selected_ids in ranges:
                    if (bottom < len(rows) and right < len(model.columns())
                            and tuple(row.row_id for row in rows[top:bottom + 1]) == selected_ids):
                        restored.append(QItemSelectionRange(model.index(top, left), model.index(bottom, right)))
                if current is not None:
                    row, column, row_id = current
                    if row < len(rows) and rows[row].row_id == row_id and column < len(model.columns()):
                        selection.setCurrentIndex(
                            model.index(row, column), QItemSelectionModel.SelectionFlag.NoUpdate,
                        )
                if restored:
                    selection.select(restored, QItemSelectionModel.SelectionFlag.ClearAndSelect)
                grid.verticalScrollBar().setValue(vertical)
                grid.horizontalScrollBar().setValue(horizontal)
        finally:
            self._v2_permission_repaint_active = False

    def _v2_on_permission_snapshot_failed(self, generation: int, error) -> None:
        guard = self.__dict__.get("_v2_permission_snapshot_guard")
        if guard is None or not guard.is_current(generation):
            return
        if self._v2_scoped_auth_failure(error):
            self._v2_on_cloud_session_lost(str(error))
            return
        self._v2_set_permission_snapshot_unavailable(str(error))

    def _v2_set_permission_snapshot_unavailable(self, error: str) -> None:
        self.__dict__.pop("_v2_permission_reconnect_surface", None)
        self.__dict__.pop("_v2_permission_presentation_signature", None)
        # Fence a late success after timeout/failure. A cancelled worker may
        # finish its HTTP read, but cannot restore permissions for this request.
        guard = self.__dict__.get("_v2_permission_snapshot_guard")
        retry_generation = None
        if guard is not None:
            retry_generation = guard.begin()
        worker = self.__dict__.get("_v2_permission_snapshot_worker")
        if worker is not None:
            worker.cancel()
        reset_ledger = getattr(self, "_v2_reset_financial_ledger", None)
        if callable(reset_ledger):
            reset_ledger()
        self.__dict__.pop("_v2_pending_edit_authorization", None)
        previous_state = str(
            self.__dict__.get("_v2_permission_snapshot_state") or ""
        )
        self._v2_permission_snapshot = None
        self._v2_permission_snapshot_binding = None
        self._v2_permission_snapshot_state = "unavailable"
        self._v2_permission_snapshot_error = str(
            error or "online permission snapshot is unavailable"
        )
        self._v2_publish_permission_status(
            t("permission.unavailable"),
            error=True,
        )
        refresh = getattr(self, "_v2_refresh_grid", None)
        if previous_state == "loading" and callable(refresh):
            refresh()
        pending = self.__dict__.pop("_v2_pending_import_authorization", None)
        if isinstance(pending, tuple) and len(pending) == 4:
            _request, _action, title, _on_allowed = pending
            QMessageBox.warning(
                self,
                str(title),
                _ui_t('permission.check_failed.message'),
            )

        request = self.__dict__.get("_v2_permission_snapshot_request")
        if guard is not None and isinstance(request, tuple) and len(request) == 4:
            from PyQt6.QtCore import QTimer

            def retry_permission_read() -> None:
                from PyQt6 import sip

                # A singleShot callback can outlive its Qt window wrapper.
                # Retire it before resolving identity or creating a child worker.
                if sip.isdeleted(self):
                    return
                if (
                    self.__dict__.get("_v2_close_requested")
                    or self.__dict__.get("_v2_permission_snapshot_guard") is not guard
                    or not guard.is_current(retry_generation)
                    or self.__dict__.get("_v2_permission_snapshot_state") != "unavailable"
                    or self.__dict__.get("_v2_permission_snapshot_request") != request
                    or self._current_user_id() != request[0]
                    or self._v2_permission_request_identity(request[0], request[1]) != request
                ):
                    return
                self._v2_prefetch_business_permissions(request[1], force=True)

            QTimer.singleShot(
                int(self._V2_PERMISSION_SNAPSHOT_REFRESH_SECONDS * 1000),
                retry_permission_read,
            )

    def _v2_clear_permission_snapshot(self) -> None:
        self.__dict__.pop("_v2_permission_reconnect_surface", None)
        self.__dict__.pop("_v2_permission_presentation_signature", None)
        worker = self.__dict__.get("_v2_permission_snapshot_worker")
        if worker is not None:
            cancel = getattr(worker, "cancel", None)
            if callable(cancel):
                cancel()
        guard = self.__dict__.get("_v2_permission_snapshot_guard")
        if guard is not None:
            guard.begin()
        self._v2_permission_snapshot = None
        self._v2_permission_snapshot_binding = None
        self._v2_permission_snapshot_state = "unavailable"
        self._v2_permission_snapshot_error = "online permission snapshot is unavailable"
        self._v2_permission_snapshot_request = None
        self.__dict__.pop("_v2_pending_import_authorization", None)
        self.__dict__.pop("_v2_pending_edit_authorization", None)

    def _v2_publish_permission_status(self, text: str, *, error: bool) -> None:
        label = self.__dict__.get("lbl_table_hint")
        if label is None:
            return
        if text:
            self._v2_permission_status_owned = True
            label.setText(text)
            label.setToolTip(text)
            label.setStyleSheet(
                "color: #d93025; font-weight: bold;"
                if error
                else "color: #b06000; font-weight: bold;"
            )
        elif bool(self.__dict__.pop("_v2_permission_status_owned", False)):
            label.setText("")
            label.setToolTip("")
            label.setStyleSheet("")

    def _v2_permission_decision(self, action: str, *, scope=None):
        """Resolve a permission from a validated in-memory online snapshot."""
        from costflow.services.ports import PermissionCheck

        clean_action = str(action or "").strip()
        project_uid = str((scope or {}).get("project_id") or "").strip()
        user_id = self._current_user_id()
        if self._v2_business_api_mode():
            if user_id == "local":
                return PermissionCheck(False, "online user identity is unavailable")
            snapshot = self.__dict__.get("_v2_permission_snapshot")
            state = str(self.__dict__.get("_v2_permission_snapshot_state") or "")
            request = self.__dict__.get("_v2_permission_snapshot_request")
            request_user = str(request[0]) if request else ""
            requested_projects = tuple(request[1]) if request else ()
            if (
                state in {"ready", "loading"}
                and self._v2_permission_snapshot_is_current(
                    snapshot,
                    user_id=user_id,
                    project_uids=tuple(getattr(snapshot, "project_uids", ()) or ()),
                )
            ):
                decision = getattr(snapshot, "decisions", {}).get(
                    (project_uid, clean_action)
                )
                if decision is not None:
                    return PermissionCheck(
                        bool(decision.allowed),
                        str(decision.reason or ""),
                    )
            if state == "ready":
                self._v2_prefetch_business_permissions(
                    tuple(
                        dict.fromkeys(
                            (*requested_projects, project_uid)
                        )
                    ),
                    force=True,
                )
            elif state not in {"loading", "unavailable"} or request_user != user_id:
                self._v2_prefetch_business_permissions((project_uid,))
            elif project_uid and project_uid not in set(requested_projects):
                self._v2_prefetch_business_permissions(
                    (*requested_projects, project_uid)
                )
            if self.__dict__.get("_v2_permission_snapshot_state") == "loading":
                return PermissionCheck(False, "云端权限正在验证，请稍后重试")
            return PermissionCheck(
                False,
                str(self.__dict__.get("_v2_permission_snapshot_error") or "")
                or "云端权限验证不可用",
            )

        if user_id == "local":
            return PermissionCheck(True, "explicit local development authority")
        db = self.__dict__.get("_costflow_db")
        if db is None:
            return PermissionCheck(False, "business authority is unavailable")
        from costflow.services.permissions import PermissionService

        decision = PermissionService(db).check(
            user_id,
            clean_action,
            scope={"project_id": project_uid},
        )
        return PermissionCheck(bool(decision.allowed), str(decision.reason or ""))

    def _v2_edit_intent_binding(self):
        grid = self.__dict__.get("_v2_dyn_grid")
        selection = grid.selectionModel() if grid is not None else None
        changed = getattr(selection, "selectionChanged", None)
        if changed is not None and not getattr(selection, "_v2_edit_intent_tracking_wired", False):
            selection._v2_edit_intent_tracking_wired = True
            changed.connect(self._v2_edit_selection_changed)
        cells = tuple(sorted((i.row(), i.column()) for i in selection.selectedIndexes())) if selection is not None else ()
        return (
            self._v2_permission_request_identity(self._current_user_id(), ()),
            id(self.__dict__.get("_v2_cloud_snapshot")),
            self.__dict__.get("_v2_view_mode"), id(grid), cells,
            self.__dict__.get("_v2_edit_selection_generation", 0),
        )

    def _v2_edit_selection_changed(self, *_args):
        if self.__dict__.get("_v2_permission_repaint_active"):
            return
        self._v2_edit_selection_generation = self.__dict__.get("_v2_edit_selection_generation", 0) + 1

    def _v2_resume_pending_edit_authorization(self) -> None:
        pending = self.__dict__.pop("_v2_pending_edit_authorization", None)
        if pending is None:
            return
        from PyQt6.QtCore import QTimer

        binding, title, scope, action, on_allowed = pending

        def resume():
            if binding != self._v2_edit_intent_binding():
                self._v2_publish_permission_status(t("status.cloud.snapshot_edit_rejected"), error=True)
                return
            if self._v2_guard_edit(title, scope=scope, action=action):
                on_allowed()

        QTimer.singleShot(0, resume)

    def _v2_guard_edit(self, title: str, *, scope=None, action=None, on_allowed=None) -> bool:
        ro = self.__dict__.get("_costflow_readonly_reason")
        if ro:
            QMessageBox.warning(self, title, t("permission.version_readonly"))
            return False
        session_ro = self.__dict__.get("_costflow_session_readonly_reason")
        if session_ro:
            QMessageBox.warning(self, title, t("permission.offline_readonly"))
            return False
        try:
            from costflow.services.permission_contract import ACTION_EDIT_BUSINESS

            decision = self._v2_permission_decision(
                action or ACTION_EDIT_BUSINESS,
                scope=scope or {},
            )
        except Exception as exc:
            self._v2_permission_snapshot_error = str(exc)
            QMessageBox.warning(self, title, t("permission.check_failed"))
            return False
        if not decision.allowed:
            state = str(self.__dict__.get("_v2_permission_snapshot_state") or "")
            if state == "loading" and callable(on_allowed):
                self._v2_pending_edit_authorization = (
                    self._v2_edit_intent_binding(), str(title), dict(scope or {}), action, on_allowed,
                )
                self._v2_publish_permission_status(t("permission.verifying"), error=False)
                return False
            key = (
                "permission.verifying"
                if state == "loading"
                else (
                    "permission.unavailable"
                    if state == "unavailable"
                    else "permission.denied"
                )
            )
            QMessageBox.warning(self, title, t(key))
            return False
        return True

    def _v2_guard_import(
        self,
        action: str,
        title: str = "导入",
        on_allowed=None,
    ) -> bool:
        ro = self.__dict__.get("_costflow_readonly_reason")
        if ro:
            QMessageBox.warning(
                self, title, _ui_t('import.readonly_version.message')
            )
            return False
        session_ro = self.__dict__.get("_costflow_session_readonly_reason")
        if session_ro:
            QMessageBox.warning(
                self, title, _ui_t('import.readonly_offline_session.message')
            )
            return False
        try:
            decision = self._v2_permission_decision(action)
        except Exception as exc:
            QMessageBox.warning(self, title, _ui_error_message('permission.check_failed.message', exc, context='authority_access._v2_guard_import'))
            return False
        if not decision.allowed:
            request = self.__dict__.get("_v2_permission_snapshot_request")
            if (
                callable(on_allowed)
                and self.__dict__.get("_v2_permission_snapshot_state") == "loading"
                and isinstance(request, tuple)
                and len(request) == 4
            ):
                self._v2_pending_import_authorization = (
                    request,
                    str(action),
                    str(title),
                    on_allowed,
                )
                self._v2_publish_permission_status(
                    _ui_t("ui.controller.authority_access.v2_guard_import.text"),
                    error=False,
                )
                return False
            if (
                self._v2_business_api_mode()
                and self.__dict__.get("_v2_permission_snapshot_state") == "unavailable"
            ):
                QMessageBox.warning(self, title, _ui_t("permission.check_failed.message"))
                return False
            QMessageBox.warning(self, title, _ui_permission_detail(decision.reason, context='authority_access._v2_guard_import'))
            return False
        return True

    def _v2_is_admin_user(self) -> bool:
        if self.__dict__.get("_costflow_session_readonly_reason"):
            return False
        if self._current_user_id() == "local":
            return not self._v2_business_api_mode()
        try:
            from costflow.services.permission_contract import ADMIN_ROLES

            session = self.__dict__.get("session")
            roles = {
                str(role or "").strip()
                for role in tuple(getattr(session, "roles", ()) or ())
                if str(role or "").strip()
            }
            if not roles:
                cloud = self.__dict__.get("_costflow_cloud")
                current_role = getattr(cloud, "current_role", None)
                role = str(
                    current_role() if callable(current_role) else ""
                ).strip()
                if role:
                    roles.add(role)
            return bool(roles & ADMIN_ROLES)
        except Exception:
            return False

    def _v2_apply_cost_summary_ui_permissions(self, rows) -> None:
        editable_keys = {
            "summary_project_type",
            "summary_cost_owner",
            "summary_latest_progress",
            "summary_area_type",
            "summary_pending_cost_note",
        }
        self._v2_apply_row_permission_snapshot(
            rows,
            editable_keys=editable_keys,
            project_id=lambda row: str(
                row.raw_cells.get("project_id")
                or row.raw_cells.get("summary_project_id")
                or ""
            ),
            tooltip_key="summary_project_name",
        )

    def _v2_apply_project_info_ui_permissions(self, rows) -> None:
        editable_keys = {
            "project_info_project_id",
            "project_info_project_name",
            "project_info_is_sub_row",
            "project_info_project_type",
            "project_info_cost_owner",
            "project_info_latest_progress",
            "project_info_area_type",
            "project_info_house_type",
            "project_info_floor_count",
            "project_info_plot_area",
            "project_info_main_living_area",
            "project_info_main_floor_1_area",
            "project_info_main_floor_2_area",
            "project_info_main_floor_3_area",
            "project_info_main_garage_area",
            "project_info_main_porch_area",
            "project_info_main_balcony_deck_area",
            "project_info_main_exterior_wall_area",
            "project_info_main_roof_area",
            "project_info_adu_living_area",
            "project_info_adu_garage_area",
            "project_info_adu_porch_area",
            "project_info_adu_balcony_deck_area",
            "project_info_adu_exterior_wall_area",
            "project_info_adu_roof_area",
            "project_info_show_in_cost_summary",
        }
        editable_rows = [
            row for row in rows if not row.raw_cells.get("is_project_info_draft")
        ]
        self._v2_apply_row_permission_snapshot(
            editable_rows,
            editable_keys=editable_keys,
            project_id=lambda row: str(row.raw_cells.get("project_id") or ""),
            tooltip_key="project_info_project_name",
        )

    def _v2_apply_row_permission_snapshot(
        self,
        rows,
        *,
        editable_keys: set[str],
        project_id,
        tooltip_key: str,
    ) -> None:
        from costflow.services.permission_contract import ACTION_EDIT_BUSINESS

        project_ids = {
            str(project_id(row) or "").strip()
            for row in rows
            if str(project_id(row) or "").strip()
        }
        if self._v2_business_api_mode() and project_ids:
            self._v2_prefetch_business_permissions(project_ids)
        for row in rows:
            clean_project_id = str(project_id(row) or "").strip()
            decision = self._v2_permission_decision(
                ACTION_EDIT_BUSINESS,
                scope={"project_id": clean_project_id},
            )
            if decision.allowed:
                continue
            # A view rendered while verification is pending has lost editable
            # row metadata. Even an unchanged later lease must restore it.
            self.__dict__.pop("_v2_permission_presentation_signature", None)
            row.editable_override.difference_update(editable_keys)
            row.editable_override.difference_update(
                key for key in list(row.editable_override) if key.startswith("custom_")
            )
            diagnostics_id = record_error_diagnostic(
                PermissionError(str(decision.reason or "permission denied")),
                context="authority_access.row_permission",
            )
            row.tooltips[tooltip_key] = {
                "message_key": "grid.tooltip.permission_denied",
                "params": {"diagnostics_id": diagnostics_id},
            }

    def _v2_open_scoped_project_window(self, row_id: str):
        """Open one project scope from the currently presented authoritative row."""
        values = self._v2_grid_row_values_for_context(row_id)
        project_id = str(
            values.get("summary_project_id")
            or values.get("project_info_project_id")
            or values.get("project_id")
            or ""
        ).strip()
        if not project_id and str(row_id).startswith("summary-"):
            project_id = str(row_id)[len("summary-") :].strip()
        if not project_id:
            QMessageBox.information(
                self,
                _ui_t("ui.chrome.scoped_project_window"),
                _ui_t("ui.chrome.no_available_project_id_for_current_row"),
            )
            return None
        return self._v2_open_scoped_cost_summary_window("project_id", project_id)

    def _v2_scoped_summary_rows(
        self,
        scope_type: str,
        scope_key: str,
        scope_keys=None,
    ):
        """Build local/recovery scoped rows without weakening cloud authority."""
        from costflow.services.project_views import CostSummaryFilter
        from costflow.services.scoped_views import Scope, ScopedViewService
        from costflow.views.grid import GridRow
        from costflow.views.presenter import build_cost_summary_rows
        from costflow.views.scoped_workbench_dialog import (
            _scoped_confirmed_summary_rows,
        )

        if self._costflow_db is None:
            return []
        keys = tuple(
            str(value).strip()
            for value in (scope_keys or (scope_key,))
            if str(value).strip()
        )
        scope = Scope(
            scope_type,
            keys[0] if keys else str(scope_key or ""),
            keys,
        )
        if not scope.keys():
            if scope_type == "project_id":
                return self._v2_main_grid_cost_summary_rows_for_scope(
                    scope,
                    scope_key_fallback=str(scope_key or ""),
                )
            return []
        try:
            filters = CostSummaryFilter(
                cost_owners=(
                    frozenset(scope.keys())
                    if scope.scope_type == "cost_owner"
                    else frozenset()
                ),
                project_types=(
                    frozenset(scope.keys())
                    if scope.scope_type == "project_type"
                    else frozenset()
                ),
                project_ids=(
                    frozenset(scope.keys())
                    if scope.scope_type == "project_id"
                    else frozenset()
                ),
            )
            api_view = self._v2_scoped_cost_summary_api_view(
                scope,
                filters=filters,
            )
            if api_view is not None:
                rows = _scoped_confirmed_summary_rows(
                    build_cost_summary_rows(
                        self._costflow_db,
                        filters=filters,
                        user_id=self._current_user_id(),
                        include_unconfirmed=False,
                        presented_view=api_view,
                    )
                )
                if rows:
                    return rows
        except Exception as exc:
            print(f"_v2_scoped_summary_rows api warning: {exc}")
        if self._v2_cloud_authority_active():
            return self._v2_main_grid_cost_summary_rows_for_scope(
                scope,
                scope_key_fallback=str(scope_key or ""),
            )
        view = ScopedViewService(self._costflow_db).cost_summary(scope)
        rows = []
        for row in view.rows:
            cells = {
                key: "" if value is None else str(value)
                for key, value in row.values.items()
            }
            rows.append(
                GridRow(
                    row_id=f"summary-{row.row_key}",
                    record_id=-1,
                    level=0,
                    cells=cells,
                    raw_cells=dict(row.values),
                )
            )
        if rows:
            return rows
        return self._v2_main_grid_cost_summary_rows_for_scope(
            scope,
            scope_key_fallback=str(scope_key or ""),
        )

    def _v2_scoped_cost_summary_api_view(self, scope, *, filters=None):
        if self._v2_cloud_authority_active():
            raise RuntimeError(
                "synchronous scoped Business API reads are disabled in cloud authority mode"
            )
        from costflow.services.business_api_read_models import (
            load_cost_summary_view_for_desktop,
        )
        from costflow.services.project_views import CostSummaryFilter

        if self._costflow_db is None:
            return None
        filters = filters or CostSummaryFilter(
            cost_owners=(
                frozenset(scope.keys())
                if scope.scope_type == "cost_owner"
                else frozenset()
            ),
            project_types=(
                frozenset(scope.keys())
                if scope.scope_type == "project_type"
                else frozenset()
            ),
            project_ids=(
                frozenset(scope.keys())
                if scope.scope_type == "project_id"
                else frozenset()
            ),
        )
        return load_cost_summary_view_for_desktop(
            self._costflow_db,
            getattr(self, "_costflow_cloud", None),
            filters=filters,
            user_id=self._current_user_id(),
            include_unconfirmed=False,
        ).view

    def _v2_scoped_project_ids_from_authority(self, scope) -> set[str]:
        if self._v2_cloud_authority_active():
            resolver = getattr(self, "_nav_resolve_project_ids", None)
            if not callable(resolver):
                return set()
            return {
                str(value or "").strip()
                for value in resolver(scope)
                if str(value or "").strip()
            }
        if scope.scope_type == "project_id":
            return {
                str(value or "").strip()
                for value in scope.keys()
                if str(value or "").strip()
            }
        view = self._v2_scoped_cost_summary_api_view(scope)
        if view is None:
            return set()
        return {
            str(
                row.values.get("summary_project_id")
                or row.values.get("project_id")
                or row.row_key
                or ""
            ).strip()
            for row in view.rows
            if str(
                row.values.get("summary_project_id")
                or row.values.get("project_id")
                or row.row_key
                or ""
            ).strip()
        }

    def _v2_scoped_project_info_rows(self, scope) -> list:
        from costflow.services.scoped_views import ScopedViewService
        from costflow.views.presenter import build_project_info_rows

        if self._costflow_db is None:
            return []
        cloud_mode = self._v2_cloud_authority_active()
        project_ids = (
            self._v2_scoped_project_ids_from_authority(scope)
            if cloud_mode
            else ScopedViewService(self._costflow_db).project_ids_for_scope(scope)
        )
        if not project_ids:
            return []
        try:
            from costflow.services.business_api_read_models import (
                load_project_info_view_for_desktop,
            )

            api_view = load_project_info_view_for_desktop(
                self._costflow_db,
                getattr(self, "_costflow_cloud", None),
            ).view
            rows = build_project_info_rows(
                self._costflow_db,
                presented_view=api_view,
            )
        except Exception as exc:
            print(f"_v2_scoped_project_info_rows api warning: {exc}")
            rows = [] if cloud_mode else build_project_info_rows(self._costflow_db)
        return [
            row
            for row in rows
            if str(row.raw_cells.get("project_id") or "") in project_ids
        ]

    def _v2_scoped_metrics_rows(self, scope) -> list:
        from costflow.services.analysis_views import (
            UnifiedAnalysisPresenter,
            build_cost_metrics_analysis_view,
        )
        from costflow.services.scoped_views import ScopedViewService
        from costflow.views.grid_columns import ViewMode
        from costflow.views.scoped_workbench_dialog import (
            _analysis_to_grid_row,
            _flatten_analysis_rows,
        )

        if self._costflow_db is None:
            return []
        try:
            api_view = self._v2_scoped_cost_summary_api_view(scope)
            if api_view is not None:
                view = build_cost_metrics_analysis_view(api_view)
                return [
                    _analysis_to_grid_row(row, ViewMode.METRICS)
                    for row in _flatten_analysis_rows(view.rows)
                ]
        except Exception as exc:
            print(f"_v2_scoped_metrics_rows api warning: {exc}")
        if self._v2_cloud_authority_active():
            return []
        presenter = UnifiedAnalysisPresenter(
            self._costflow_db,
            self._costflow_cost_codes,
        )
        view = ScopedViewService(self._costflow_db).analysis_view(
            scope,
            presenter,
            "build_cost_metrics_view",
        )
        return [
            _analysis_to_grid_row(row, ViewMode.METRICS)
            for row in _flatten_analysis_rows(view.rows)
        ]

    def _v2_request_scoped_workbench_bundle(self, dialog) -> bool:
        """Load every scoped tab from one server-backed, session-bound scope."""
        if not self._v2_cloud_authority_active():
            return False
        runtime = getattr(self, "_v2_cloud_runtime_instance", lambda: None)()
        if runtime is None:
            dialog.set_authority_unavailable(
                {"message_key": "dlg.scoped.authority.session_unavailable"}
            )
            return False

        project_ids = tuple(
            sorted(
                {
                    str(value or "").strip()
                    for value in (
                        getattr(dialog, "_project_ids", None)
                        or self._v2_scoped_project_ids_from_verified_catalog(dialog.scope)
                    )
                    if str(value or "").strip()
                }
            )
        )
        if not project_ids:
            catalog_ready = bool(
                str(
                    getattr(self, "_nav_cloud_project_catalog_revision", "") or ""
                ).strip()
            )
            dialog.set_authority_unavailable(
                {
                    "message_key": (
                        "dlg.scoped.authority.scope_empty"
                        if catalog_ready
                        else "dlg.scoped.authority.unavailable"
                    )
                }
            )
            return False

        from costflow.services.cloud_runtime import CloudScope
        from costflow.views.scoped_workbench_dialog import VIEW_BUTTONS
        from costflow.workers.cloud_runtime_worker import CloudScopeBundleWorker

        account_id = str(self.__dict__.get("_v2_cloud_account_id") or "")
        org_id = str(self.__dict__.get("_v2_cloud_org_id") or "")
        scope_project_id = project_ids[0] if len(project_ids) == 1 else "__org__"
        scopes = tuple(
            CloudScope(
                account_id=account_id,
                org_id=org_id,
                project_id=scope_project_id,
                view_key=mode.value,
                project_ids=project_ids if len(project_ids) > 1 else (),
            )
            for mode, _label_key in VIEW_BUTTONS
        )
        generation = int(
            self.__dict__.get("_v2_scoped_bundle_generation") or 0
        ) + 1
        self._v2_scoped_bundle_generation = generation
        dialog_id = id(dialog)
        previous = dict(
            self.__dict__.get("_v2_scoped_bundle_workers") or {}
        ).get(dialog_id)
        if previous is not None:
            cancel = getattr(previous, "cancel", None)
            if callable(cancel):
                cancel()
        identity = (
            dialog_id,
            self._current_user_id(),
            org_id,
            project_ids,
            str(dialog.scope.scope_type or ""),
            tuple(dialog.scope.keys()),
            id(runtime),
            int(self.__dict__.get("_v2_cloud_transport_epoch") or 0),
            self._v2_scoped_cloud_session_id(),
        )
        requests = self.__dict__.setdefault("_v2_scoped_bundle_requests", {})
        workers = self.__dict__.setdefault("_v2_scoped_bundle_workers", {})
        requests[dialog_id] = (generation, identity, dialog)
        if (getattr(dialog, "_business_read_identity", None) != identity[:7]
                or not dialog.retain_readable_bundle()):
            dialog.set_authority_loading({"message_key": "dlg.scoped.authority.loading"})
        worker = CloudScopeBundleWorker(
            runtime=runtime,
            scopes=scopes,
            generation=generation,
            request_identity=identity,
            preview_workbench=True,
            parent=self,
        )
        worker.last_known.connect(partial(self._v2_on_scoped_workbench_bundle_loaded, preview=True))
        worker.loaded.connect(self._v2_on_scoped_workbench_bundle_loaded)
        worker.failed.connect(self._v2_on_scoped_workbench_bundle_failed)
        workers[dialog_id] = worker
        retain = getattr(self, "_v2_retain_cloud_worker", None)
        if callable(retain):
            retain(worker)
        worker.start()
        return True

    def _v2_scoped_project_ids_from_verified_catalog(self, scope) -> tuple[str, ...]:
        """Resolve a picker scope only from the current verified project catalog."""
        catalog = dict(getattr(self, "_nav_cloud_project_catalog", {}) or {})
        revision = str(
            getattr(self, "_nav_cloud_project_catalog_revision", "") or ""
        ).strip()
        resolver = getattr(self, "_nav_resolve_project_ids", None)
        if catalog and revision and callable(resolver):
            project_ids = tuple(
                sorted(
                    {
                        str(value or "").strip()
                        for value in resolver(scope)
                        if str(value or "").strip()
                    }
                )
            )
            if project_ids and set(project_ids).issubset(catalog):
                return project_ids

        current_project_id = str(
            self.__dict__.get("_v2_cloud_project_id") or ""
        ).strip()
        requested_keys = {
            str(value or "").strip()
            for value in scope.keys()
            if str(value or "").strip()
        }
        if (
            current_project_id
            and current_project_id != "__org__"
            and str(scope.scope_type or "") == "project_id"
            and requested_keys == {current_project_id}
        ):
            snapshot = self.__dict__.get("_v2_cloud_snapshot")
            manifest = getattr(snapshot, "manifest", snapshot)
            verified_scope = getattr(manifest, "scope", None)
            if (
                str(getattr(verified_scope, "account_id", "") or "")
                == str(self.__dict__.get("_v2_cloud_account_id") or "")
                and str(getattr(verified_scope, "org_id", "") or "")
                == str(self.__dict__.get("_v2_cloud_org_id") or "")
                and str(getattr(verified_scope, "project_id", "") or "")
                == current_project_id
                and str(getattr(manifest, "revision", "") or "").strip()
                and str(getattr(manifest, "content_hash", "") or "").strip()
            ):
                return (current_project_id,)
        return ()

    def _v2_on_scoped_workbench_bundle_loaded(
        self,
        generation: int,
        identity,
        result, *, preview=False,
    ) -> None:
        request = self._v2_take_scoped_bundle_request(generation, identity, consume=not preview)
        if request is None:
            return
        dialog, project_ids = request
        current_identity = (
            id(dialog),
            self._current_user_id(),
            str(self.__dict__.get("_v2_cloud_org_id") or ""),
            project_ids,
            str(dialog.scope.scope_type or ""),
            tuple(dialog.scope.keys()),
            id(getattr(self, "_v2_cloud_runtime_instance", lambda: None)()),
            int(self.__dict__.get("_v2_cloud_transport_epoch") or 0),
            self._v2_scoped_cloud_session_id(),
        )
        if tuple(identity) != current_identity:
            dialog.set_authority_unavailable(
                {"message_key": "dlg.scoped.authority.session_scope_changed"}
            )
            return
        session_identity = tuple(dict(result or {}).get("session_identity") or ())
        if (
            len(session_identity) != 2
            or str(session_identity[0] or "") != self._current_user_id()
            or (
                current_identity[-1]
                and str(session_identity[1] or "") != current_identity[-1]
            )
        ):
            dialog.set_authority_unavailable(
                {"message_key": "dlg.scoped.authority.session_identity_changed"}
            )
            return

        from costflow.services.cloud_runtime import canonical_content_hash
        from costflow.views.grid_columns import ViewMode, visible_columns

        snapshots = tuple(dict(result or {}).get("snapshots") or ())
        expected_modes = (
            ViewMode.COST_SUMMARY,
            ViewMode.PROJECT_INFO,
            ViewMode.FLOW,
            ViewMode.COST_CODE,
            ViewMode.SUPPLIER,
            ViewMode.METRICS,
            ViewMode.FEE_CATEGORY,
        )
        if len(snapshots) != len(expected_modes):
            dialog.set_authority_unavailable(
                {"message_key": "dlg.scoped.authority.bundle_incomplete"}
            )
            return
        rows_by_mode = {}
        columns_by_mode = {}
        context_by_mode = {}
        binding = []
        try:
            for mode, snapshot in zip(expected_modes, snapshots, strict=True):
                if str(getattr(getattr(snapshot, "scope", None), "view_key", "")) != mode.value:
                    raise ValueError("scoped snapshot view identity mismatch")
                rows, flat_layout, metadata = self._v2_cloud_grid_rows_with_metadata(
                    snapshot,
                    mode,
                    hidden_keys=set(),
                )
                rows_by_mode[mode] = rows
                columns_by_mode[mode] = visible_columns(mode, set())
                context_by_mode[mode] = {
                    "snapshot": snapshot,
                    "row_metadata": metadata,
                    "flat_layout": bool(flat_layout),
                }
                binding.append(
                    {
                        "view_key": mode.value,
                        "revision": str(getattr(snapshot, "revision", "") or ""),
                        "content_hash": str(
                            getattr(snapshot, "content_hash", "") or ""
                        ),
                    }
                )
            revision = f"scoped:{canonical_content_hash({'project_ids': project_ids, 'views': binding})[:24]}"
            dialog.set_authoritative_bundle(
                rows_by_mode=rows_by_mode,
                columns_by_mode=columns_by_mode,
                context_by_mode=context_by_mode,
                project_ids=project_ids,
                revision=revision, read_only=bool(result.get("read_only")),
            )
            dialog._business_read_identity = identity[:7]
        except Exception as exc:
            diagnostics_id = record_error_diagnostic(
                exc,
                context="authority_access.scoped_bundle_validation",
            )
            dialog.set_authority_unavailable(
                {
                    "message_key": "dlg.scoped.authority.validation_failed",
                    "params": {"diagnostics_id": diagnostics_id},
                }
            )

    def _v2_on_scoped_workbench_bundle_failed(
        self,
        generation: int,
        identity,
        error,
    ) -> None:
        request = self._v2_take_scoped_bundle_request(generation, identity)
        if request is None:
            return
        dialog, _project_ids = request
        if self._v2_scoped_auth_failure(error):
            self._v2_on_cloud_session_lost(str(error))
            return
        diagnostics_id = record_error_diagnostic(
            error,
            context="authority_access.scoped_bundle_load",
        )
        if (getattr(dialog, "_business_read_identity", None) == identity[:7]
                and identity[1] == self._current_user_id() and dialog.retain_readable_bundle()):
            dialog.status_label.setToolTip(str(diagnostics_id))
            return
        dialog.set_authority_unavailable(
            {
                "message_key": "dlg.scoped.authority.load_failed",
                "params": {"diagnostics_id": diagnostics_id},
            }
        )

    def _v2_take_scoped_bundle_request(self, generation: int, identity, *, consume=True):
        dialog_id = int(tuple(identity)[0]) if tuple(identity) else 0
        requests = self.__dict__.setdefault("_v2_scoped_bundle_requests", {})
        stored = requests.get(dialog_id)
        if (
            stored is None
            or int(stored[0]) != int(generation)
            or tuple(stored[1]) != tuple(identity)
        ):
            return None
        if not consume:
            return stored[2], tuple(identity[3])
        _stored_generation, _stored_identity, dialog = requests.pop(dialog_id)
        self.__dict__.setdefault("_v2_scoped_bundle_workers", {}).pop(
            dialog_id,
            None,
        )
        return dialog, tuple(identity[3])

    def _v2_clear_scoped_workbench_authority(
        self,
        reason: object,
        *,
        clear_navigation_catalog: bool = False,
    ) -> None:
        """Cancel scoped dialogs without discarding an unrelated project catalog.

        Open scoped dialogs are revision-bound and must be revalidated after a
        data event.  The navigation project catalog, however, is session/org
        identity and must survive same-session SSE and presentation changes.
        Clearing both together made a valid selected project appear empty.
        """
        self._v2_scoped_bundle_generation = int(
            self.__dict__.get("_v2_scoped_bundle_generation") or 0
        ) + 1
        for worker in tuple(
            dict(self.__dict__.get("_v2_scoped_bundle_workers") or {}).values()
        ):
            cancel = getattr(worker, "cancel", None)
            if callable(cancel):
                cancel()
        self._v2_scoped_bundle_workers = {}
        self._v2_scoped_bundle_requests = {}
        if clear_navigation_catalog:
            self._nav_cloud_project_catalog = {}
            self._nav_cloud_project_catalog_revision = ""
        for dialog in tuple(getattr(self, "_v2_scoped_dialogs", ()) or ()):
            try:
                if clear_navigation_catalog or not dialog.retain_readable_bundle():
                    dialog.set_authority_unavailable(reason)
            except RuntimeError:
                continue

    def _v2_refresh_scoped_workbench_authority(self) -> None:
        """Revalidate every open scope after a revision or reconnect boundary."""
        for dialog in tuple(getattr(self, "_v2_scoped_dialogs", ()) or ()):
            try:
                self._v2_request_scoped_workbench_bundle(dialog)
            except RuntimeError:
                continue

    def _v2_open_scoped_cost_summary_window(
        self,
        scope_type: str,
        scope_key: str,
        scope_keys=None,
    ):
        """Construct and wire one scoped workbench through the authority controller."""
        from costflow.services.scoped_views import Scope
        from costflow.views.scoped_workbench_dialog import ScopedWorkbenchDialog

        if not self._v2_scoped_workbench_authority_available():
            return None
        keys = tuple(
            str(value).strip()
            for value in (scope_keys or (scope_key,))
            if str(value).strip()
        )
        if not keys:
            QMessageBox.information(
                self,
                _ui_t("ui.chrome.scoped_window"),
                _ui_t("ui.chrome.please_select_at_least_one_scope"),
            )
            return None
        scope = Scope(scope_type, keys[0], keys)
        cloud_mode = self._v2_cloud_authority_active()
        if not cloud_mode:
            self._v2_prepare_scoped_workbench_data(scope)

        def module_action(action_id: str) -> None:
            view_mode = {
                "modules.contract_ledger": "contract_ledger",
                "modules.labor_analysis": "flow",
                "modules.supplier_maintenance": "supplier",
            }.get(str(action_id or ""))
            if view_mode is None:
                QMessageBox.information(
                    self,
                    _ui_t("ui.chrome.scoped_window"),
                    _ui_t("ui.controller.authority_access.module_action.message").format(action_id=action_id),
                )
                return
            self._nav_apply_scoped(scope, view_mode)

        dialog_kwargs = {
            "cost_codes": self._costflow_cost_codes,
            "dropdown_provider": getattr(self, "_dropdown_options", None),
            "on_module_action": module_action,
            "parent": self,
        }
        if cloud_mode:
            project_ids = self._v2_scoped_project_ids_from_verified_catalog(scope)
            if not project_ids:
                catalog_ready = bool(
                    str(
                        getattr(self, "_nav_cloud_project_catalog_revision", "")
                        or ""
                    ).strip()
                )
                QMessageBox.warning(
                    self,
                    _ui_t('scope.cloud_unavailable.title'),
                    _ui_t(
                        'scope.verified_project_empty.message'
                        if catalog_ready
                        else 'scope.project_catalog_unavailable.message'
                    ),
                )
                return None
            dialog_kwargs.update(
                cloud_authority=True,
                authoritative_project_ids=project_ids,
            )
        else:
            dialog_kwargs.update(
                summary_rows_provider=lambda active_scope: self._v2_scoped_summary_rows(
                    active_scope.scope_type,
                    active_scope.scope_key,
                    active_scope.keys(),
                ),
                project_info_rows_provider=self._v2_scoped_project_info_rows,
                metrics_rows_provider=self._v2_scoped_metrics_rows,
                fallback_summary_rows=lambda active_scope: self._v2_scoped_summary_rows(
                    active_scope.scope_type,
                    active_scope.scope_key,
                    active_scope.keys(),
                ),
                on_cell_edited=self._v2_on_cell_edited,
            )
        dialog = ScopedWorkbenchDialog(
            self._costflow_db,
            scope,
            **dialog_kwargs,
        )
        if cloud_mode:
            dialog.grid.cellsEdited.connect(lambda changes: self._v2_submit_authoritative_cell_edits(changes, dialog=dialog)
                                           if not dialog._authority_preview else None)
            dialog._on_cell_edited = (
                lambda row_id, col_key, old, new: self._v2_submit_scoped_authoritative_cell_edit(
                    dialog,
                    row_id,
                    col_key,
                    old,
                    new,
                )
            )
            dialog._on_authority_refresh = (
                lambda: self._v2_request_scoped_workbench_bundle(dialog)
            )
            dialog._on_authority_repaint = (
                lambda: self._v2_overlay_queued_edit_values(dialog=dialog)
            )
            dialog._on_authority_project_rows = (
                lambda rows: self._v2_project_scoped_edit_rows(dialog, rows)
            )

        dialog._on_context_request = (
            lambda row_id, col_key, pos: self._v2_scoped_grid_context_stub(
                dialog,
                row_id,
                col_key,
                pos,
            )
        )
        dialog._on_header_menu_request = (
            lambda col_key, global_pos: self._v2_show_grid_header_menu(
                col_key,
                global_pos,
                grid=dialog.grid,
                state_owner=dialog,
            )
        )
        scoped_dialogs = getattr(self, "_v2_scoped_dialogs", [])
        scoped_dialogs.append(dialog)
        self._v2_scoped_dialogs = scoped_dialogs
        dialog.show()
        if cloud_mode:
            self._v2_request_scoped_workbench_bundle(dialog)
        return dialog

    def _v2_scoped_cloud_session_id(self) -> str:
        provider = getattr(
            getattr(self, "_costflow_cloud", None),
            "session_id",
            None,
        )
        if not callable(provider):
            return ""
        try:
            return str(provider() or "")
        except Exception:
            return ""

    @staticmethod
    def _v2_scoped_auth_failure(error) -> bool:
        from costflow.services.business_api_client import BusinessApiAuthError
        from costflow.services.cloud_runtime import CloudRuntimeAuthError

        return isinstance(error, (BusinessApiAuthError, CloudRuntimeAuthError))
