"""One personal cloud history across projects and views, with a local draft stack."""

from __future__ import annotations

import uuid
from copy import deepcopy

from PyQt6 import sip
from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from PyQt6.QtGui import QUndoStack
from PyQt6.QtWidgets import QApplication, QLineEdit, QMessageBox, QPlainTextEdit, QTextEdit

from costflow.services.cloud_runtime import CloudRuntimeAuthError
from costflow.services.edit_history_pending import PendingHistoryStore
from costflow.services.i18n import current_language, t
from costflow.services.pending_edit import FORWARD_EDIT_KINDS, pending_edit_request
from costflow.workers.edit_history_worker import EditHistoryWorker


class PersonalEditHistory(QObject):
    canUndoChanged = pyqtSignal(bool)
    canRedoChanged = pyqtSignal(bool)
    indexChanged = pyqtSignal(int)
    changed = pyqtSignal()

    def __init__(self, window, *, store=None):
        super().__init__(window)
        self.window = window
        self.local = QUndoStack(self)
        self.store = store or PendingHistoryStore(window.script_dir())
        self.history = {"revision": 0, "undo": [], "redo": []}
        self.identity = None
        self.pending = None
        self.worker = None
        self.refresh_again = False
        self.receipt_retry_ms = 1000
        self.drafts_available = False
        self.block_reason = None
        self.retry_after_read = None
        self.worker_moving = False
        from costflow.app.controllers.edit_history_location import EditHistoryLocator

        self.locator = EditHistoryLocator(self)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.refresh)
        self.local.canUndoChanged.connect(self._notify)
        self.local.canRedoChanged.connect(self._notify)
        self.local.indexChanged.connect(self._local_index)

    def _scope(self):
        state = self.window.__dict__
        if state.get("_v2_cloud_runtime") is None:
            return None
        return (str(state.get("_v2_cloud_org_id") or ""), str(state.get("_v2_cloud_account_id") or ""),
                int(state.get("_v2_cloud_transport_epoch") or 0))

    def _available(self):
        state = self.window.__dict__
        return (self.identity is not None and self.identity == self._scope()
                and not state.get("_v2_cloud_session_loss_applied") and self.worker is None
                and not state.get("_v2_cloud_mutation_worker")
                and (self.pending is not None or not state.get("_v2_cloud_mutation_queue")))

    def reset(self):
        self.locator.cancel()
        self.timer.stop()
        if self.worker is not None:
            self.worker.cancel()
        self.identity = None
        self.history = {"revision": 0, "undo": [], "redo": []}
        self.pending = None
        self.local.clear()
        self.drafts_available = False
        self.block_reason = None
        self.retry_after_read = None
        self.refresh_again = False
        self.receipt_retry_ms = 1000
        self._notify()

    def request_refresh(self):
        if self.worker is not None:
            self.refresh_again = True
        elif not self.timer.isActive() or self.timer.remainingTime() > 100:
            self.timer.start(100)

    def _ensure_pending_refresh(self):
        """Passive editability checks cannot restart or duplicate recovery work."""
        if self.worker is None and not self.timer.isActive():
            self.timer.start(self.receipt_retry_ms)

    def blocks_new_edits(self):
        return self.blocks_command(None)

    def blocks_project_scope(self, project_ids, *, independent_project_ids=()):
        """Keep old requests intact while a verified canonical scope accepts new edits."""
        return self.blocks_command(None, project_ids=frozenset(project_ids),
                                   independent_project_ids=frozenset(independent_project_ids), navigation=True)

    def blocks_command(self, command, *, project_ids=None, independent_project_ids=(), navigation=False):
        """Keep history moves ordered without making old forward uncertainty a global edit lock."""
        self.block_reason = None
        scope = self._scope()
        if scope is None:
            return False
        if not all(scope[:2]):
            self.block_reason = {"message_key": "status.cloud.snapshot_edit_rejected", "code": "history_identity_not_ready"}
            return True
        try:
            requests = self.store.read_all(scope[:2])
        except Exception:
            self._hint(t("undo_history.load_failed"))
            self.block_reason = {"message_key": "undo_history.load_failed", "code": "pending_store_unavailable"}
            return True
        pending = tuple(request for request in requests if not self._owns_active_forward_edit(request))
        from costflow.services.pending_edit import edit_commands

        def request_projects(request):
            try:
                commands = edit_commands(request)
            except (TypeError, ValueError):
                return None
            projects = set()
            for item in commands:
                if item.entity_type not in {"cost_code_override", "project_profile", "split_row"}:
                    return None
                project = item.payload.get("project_id")
                if not project and item.entity_type == "project_profile":
                    project = item.entity_id
                if not isinstance(project, str) or not project:
                    return None
                projects.add(project)
            return projects

        if project_ids:
            pending = tuple(request for request in pending
                            if request_projects(request) is None or request_projects(request) & project_ids)
        if pending:
            self.pending = pending[0]
            self._ensure_pending_refresh()
            if navigation and all(request_projects(request) for request in pending):
                # Reading a freshly verified scope cannot replay the original write.
                # Actual submissions still pass target conflict and server OCC checks.
                return False
            if independent_project_ids and all(
                (projects := request_projects(request)) is not None and projects <= independent_project_ids
                for request in pending
            ):
                # Only the new verified view advances. The durable original,
                # its idempotency key and OCC tokens are never changed/replayed.
                return False
            if command is not None:
                from costflow.services.pending_edit import pending_requests_conflict

                commands = tuple(command) if isinstance(command, (tuple, list)) else (command,)
                if all(request.get("kind") in FORWARD_EDIT_KINDS for request in pending):
                    incoming = pending_edit_request(commands)
                    if not any(pending_requests_conflict(request, incoming, project_aliases=
                            self.window.__dict__.get("_v2_cloud_project_owner_aliases")) for request in pending):
                        return False
            self._hint(t("undo_history.resolve_pending"))
            self.block_reason = {"message_key": "undo_history.resolve_pending", "code": "pending_request"}
            return True
        self.pending = None
        return False

    def _owns_active_forward_edit(self, pending):
        """Only this window may queue behind its own still-running request."""
        state = self.window.__dict__
        active = state.get("_v2_cloud_active_mutation") or {}
        command = active.get("command")
        if command is None or state.get("_v2_cloud_mutation_worker") is None:
            return False
        commands = tuple(command) if isinstance(command, (tuple, list)) else (command,)
        return pending == pending_edit_request(commands)

    def refresh(self):
        scope = self._scope()
        if scope is None or not all(scope[:2]) or self.window.__dict__.get("_v2_cloud_session_loss_applied"):
            self.reset()
            return
        if self.worker is not None:
            self.refresh_again = True
            return
        runtime = self.window.__dict__["_v2_cloud_runtime"]
        if not callable(getattr(runtime, "get_edit_history", None)):
            return
        active = None
        window_state = self.window.__dict__
        in_flight = (window_state.get("_v2_cloud_mutation_worker") is not None
                     and (window_state.get("_v2_cloud_active_mutation") or {}).get("command") is not None)
        if self.identity != scope or not self.pending or in_flight:
            # Preserve initial/active preflight. A settled idle receipt wait
            # has no owned submission to exempt; its journal is still read
            # by the worker before any exact receipt can retire an entry.
            try:
                active = next(
                    (request for request in self.store.read_all(scope[:2])
                     if self._owns_active_forward_edit(request)), None)
            except Exception:
                self.identity = None
                self._hint(t("undo_history.load_failed"))
                self._notify()
                return

        def load():
            from costflow.services.pending_edit import reconcile_pending_edits

            commands, results, checked = reconcile_pending_edits(runtime, self.store, scope[:2], active=active)
            try:
                loaded, error = runtime.get_edit_history(expected_user_id=scope[1]), None
            except Exception as exc:
                if not commands:
                    raise
                loaded, error = None, exc
            return {"history": loaded, "history_error": error, "pending": self.store.read(scope[:2]),
                    "confirmed_commands": commands, "confirmed_results": results, "receipt_checked": checked,
                    "drafts_available": bool(self.store.drafts(scope[:2]))}

        self._run(scope, load)

    def _run(self, scope, operation, *, moving=False):
        worker = EditHistoryWorker(operation, self.window)
        self.worker = worker
        self.worker_moving = moving
        self.window._v2_edit_history_worker = worker
        self._notify()

        def finished():
            # A queued Python closure can survive QObject parent destruction,
            # even when the thread has already exited during window shutdown.
            window_alive = not sip.isdeleted(self.window)
            if window_alive and self.window.__dict__.get("_v2_edit_history_worker") is worker:
                self.window._v2_edit_history_worker = None
            if sip.isdeleted(self) or not window_alive:
                if not sip.isdeleted(worker):
                    worker.deleteLater()
                return
            if self.worker is worker:
                self.worker = None
            if sip.isdeleted(worker):
                self._notify()
                if self.refresh_again:
                    self.refresh_again = False
                    self.request_refresh()
                return
            valid = scope == self._scope() and not worker.isInterruptionRequested()
            if valid and worker.error is None and worker.result is not None:
                self.identity = scope if worker.result.get("history") is not None else None
                if worker.result.get("history") is not None:
                    self.history = worker.result["history"]
                self.pending = worker.result.get("pending")
                if "drafts_available" in worker.result:
                    self.drafts_available = worker.result["drafts_available"]
                if self.pending and self._owns_active_forward_edit(self.pending):
                    self.pending = None
                if self.pending:
                    self._hint(t("undo_history.history_pending"))
                if (moving or worker.result.get("confirmed_commands")) and worker.result.get("applied", True):
                    confirmed = worker.result.get("confirmed_commands")
                    if confirmed:
                        recovered = self.window.__dict__.get("_v2_cloud_pending_retry_entry") or {}
                        prior = recovered.get("command") or ()
                        prior = tuple(prior) if isinstance(prior, (tuple, list)) else (prior,)
                        if tuple(command.idempotency_key for command in prior) != tuple(command.idempotency_key for command in confirmed):
                            recovered = {"command": confirmed, "context": {}}
                        else:
                            self.window.__dict__.pop("_v2_cloud_pending_retry_entry", None)
                        save_draft = getattr(self.window, "_v2_save_edit_draft", None)
                        if callable(save_draft):
                            save_draft(recovered, "accepted", remove=True)
                        rebase = getattr(self.window, "_v2_rebase_queued_entity_mutations", None)
                        if callable(rebase):
                            rebase(recovered, worker.result["confirmed_results"])
                        refresh_dialog = getattr(self.window, "_v2_refresh_scoped_dialog_after_mutation", None)
                        if callable(refresh_dialog):
                            refresh_dialog(recovered)
                        notify_dialog = getattr(self.window, "_v2_notify_mutation_dialog", None)
                        if callable(notify_dialog):
                            notify_dialog(recovered, "completed")
                    self._hint(t("undo_history.saved_refreshing"))
                    history_error = worker.result.get("history_error")
                    if history_error is not None:
                        if getattr(history_error, "status_code", None) == 401:
                            self._show_error(history_error)
                            self._notify()
                            worker.deleteLater()
                            return
                        self.request_refresh()
                    self.window._v2_request_authoritative_view(preserve_verified_surface=True)
                    resume = getattr(self.window, "_v2_start_next_authoritative_mutation", None)
                    if callable(resume):
                        resume()
                elif moving:
                    self._hint(t("undo_history.resolve_pending"))
                elif not self.pending:
                    # Another window may have resolved the shared request.
                    # Keep original OCC tokens: unknown intervening edits must
                    # conflict visibly, never be rebased as our own work.
                    recovered = self.window.__dict__.pop("_v2_cloud_pending_retry_entry", None)
                    if recovered is not None:
                        notify_dialog = getattr(self.window, "_v2_notify_mutation_dialog", None)
                        if callable(notify_dialog):
                            notify_dialog(recovered, "resolved_elsewhere")
                        self.window._v2_request_authoritative_view(preserve_verified_surface=True)
                    if self.window.__dict__.get("_v2_cloud_mutation_queue"):
                        resume = getattr(self.window, "_v2_start_next_authoritative_mutation", None)
                        if callable(resume):
                            resume()
            elif valid and worker.error is not None:
                if moving:
                    # Definitive rejection leaves the cursor untouched. A lost
                    # response retains the original request for an exact retry.
                    self._show_error(worker.error)
                    if (self.pending and self.pending.get("kind") in FORWARD_EDIT_KINDS
                            and getattr(worker.error, "status_code", None) in {400, 403, 404, 405, 409, 410, 413, 422}):
                        recovered = self.window.__dict__.pop("_v2_cloud_pending_retry_entry", None)
                        notify_dialog = getattr(self.window, "_v2_notify_mutation_dialog", None)
                        if recovered is not None and callable(notify_dialog):
                            conflict = getattr(worker.error, "status_code", None) == 409
                            notify_dialog(recovered, "conflict" if conflict else "failed",
                                          t("dlg.off_process_payment.conflict" if conflict else "undo_history.edit_rejected"))
                        resume = getattr(self.window, "_v2_start_next_authoritative_mutation", None)
                        if callable(resume):
                            resume()
                else:
                    self.identity = None
                    self._hint(t("undo_history.load_failed"))
                    if isinstance(worker.error, CloudRuntimeAuthError) or getattr(worker.error, "status_code", None) == 401:
                        handler = getattr(self.window, "_v2_handle_cloud_auth_failure", None)
                        if callable(handler):
                            handler(worker.error)
            self._notify()
            worker.deleteLater()
            retry = self.retry_after_read
            self.retry_after_read = None
            if (retry is not None and valid and not moving and worker.error is None
                    and retry == (self._scope(), self.pending) and self._available()):
                # Continue only the exact retry explicitly selected by the user
                # while this read was busy. A confirmed/changed request, account
                # switch, failed read, or reset cancels that selection.
                self.setIndex(-1)
                return
            if self.refresh_again:
                self.refresh_again = False
                self.request_refresh()
            elif (valid and self.pending
                    and not isinstance(worker.error, CloudRuntimeAuthError)
                    and (worker.error is None or getattr(worker.error, "status_code", None) in {None, 0, 408, 429}
                         or getattr(worker.error, "status_code", 0) >= 500)
                    and self.pending.get("kind") in FORWARD_EDIT_KINDS
                    and callable(getattr(self.window.__dict__.get("_v2_cloud_runtime"), "get_mutation_receipt", None))):
                self.timer.start(self.receipt_retry_ms)
                self.receipt_retry_ms = min(30000, self.receipt_retry_ms * 2)
            elif not self.pending:
                self.receipt_retry_ms = 1000

        worker.finished.connect(finished)
        worker.start()

    def _hint(self, message):
        hint = getattr(self.window, "lbl_table_hint", None)
        if hint is not None:
            hint.setText(message)

    def _show_error(self, error):
        code = str(getattr(error, "code", "") or "")
        status = getattr(error, "status_code", None)
        if status == 401:
            handler = getattr(self.window, "_v2_handle_cloud_auth_failure", None)
            if callable(handler):
                handler(error)
                return
        message = t("undo_history.unavailable" if status in {404, 410} else
                    "undo_history.conflict" if code.startswith("edit_history_") or code == "revision_conflict"
                    or status in {400, 403, 405, 409, 413, 422}
                    else "undo_history.retry_required")
        if self.pending and self.pending.get("kind") in FORWARD_EDIT_KINDS and status in {400, 403, 404, 405, 409, 410, 413, 422}:
            message = t("undo_history.edit_rejected")
        if code == "edit_history_feature_retired":
            message = t("undo_history.feature_retired")
        if code == "edit_history_capacity":
            message = t("undo_history.capacity")
        self._hint(message)
        QMessageBox.warning(self.window, t("undo_history.title"), message)
        self.request_refresh()

    def _notify(self, *_args):
        self.canUndoChanged.emit(self.canUndo())
        self.canRedoChanged.emit(self.canRedo())
        self.changed.emit()

    def _local_index(self, index):
        if self._scope() is None:
            self.indexChanged.emit(index)

    def setUndoLimit(self, count):
        self.local.setUndoLimit(count)

    def clear(self):
        # Navigating or replacing a view must never clear personal cloud history.
        self.local.clear()

    def push(self, command):
        if self._scope() is not None:
            raise RuntimeError("cloud edits must use an authoritative business command")
        self.local.push(command)

    def command(self, index):
        return None if self._scope() is not None else self.local.command(index)

    def index(self):
        return len(self.history["undo"]) if self._scope() is not None else self.local.index()

    def count(self):
        return self.index() + len(self.history["redo"]) if self._scope() is not None else self.local.count()

    def text(self, index):
        if self._scope() is None:
            return self.local.text(index)
        actions = [*reversed(self.history["undo"]), *self.history["redo"]]
        return actions[index]["description"].get(current_language(), "")

    def canUndo(self):
        if self._scope() is None:
            return self.local.canUndo()
        if self.drafts_available and not self.window.__dict__.get("_v2_cloud_session_loss_applied"):
            return True
        if self.identity != self._scope():
            return bool(self.worker is None and not self.window.__dict__.get("_v2_cloud_session_loss_applied"))
        return bool(self._available() and (self.pending and self.pending.get("direction", "undo") == "undo"
                                          or not self.pending and self.history["undo"]))

    def canRedo(self):
        if self._scope() is None:
            return self.local.canRedo()
        return bool(self._available() and (self.pending and self.pending.get("direction", "undo") == "redo"
                                          or not self.pending and self.history["redo"]))

    def history_items(self, direction):
        if self._scope() is None:
            return None
        if self.pending:
            label = "undo_history.retry_edit" if self.pending.get("kind") in FORWARD_EDIT_KINDS else "undo_history.retry"
            return [(t(label), -1)] if self.pending.get("direction", "undo") == direction else []
        if self.identity != self._scope():
            return [(t("undo_history.load"), -2)] if direction == "undo" else []
        index = self.index()
        return [(item["description"].get(current_language(), t("undo_history.fallback_edit")),
                 index - offset - 1 if direction == "undo" else index + offset + 1)
                for offset, item in enumerate(self.history[direction])]

    def locate_action(self, action_id):
        if not self._available() or self.pending:
            self._hint(t("undo_history.wait"))
            return
        action = next((item for item in (*self.history["undo"], *self.history["redo"])
                       if item["action_id"] == action_id), None)
        if action is not None:
            self.locator.locate(action)

    def _text_edit(self, direction):
        editor = QApplication.focusWidget()
        if isinstance(editor, (QLineEdit, QPlainTextEdit, QTextEdit)) and not editor.isReadOnly():
            getattr(editor, direction)()
            return True
        return False

    def undo(self):
        if not self._text_edit("undo"):
            queue = self.window.__dict__.get("_v2_cloud_mutation_queue") or ()
            if queue:
                from costflow.services.queued_edits import draft_record

                if not self.window._v2_cancel_queued_edit(draft_record(queue[-1], "queued")["id"]):
                    self.show_drafts()
                self._notify()
                return
            if self.drafts_available and not self.history["undo"] and not self.pending:
                self.show_drafts()
                return
            self.setIndex(self.index() - 1)

    def show_drafts(self):
        if self._scope() is None or self.window.__dict__.get("_v2_cloud_session_loss_applied"):
            return
        from costflow.views.queued_edits_dialog import QueuedEditsDialog

        QueuedEditsDialog(self).exec()

    def redo(self):
        if not self._text_edit("redo"):
            self.setIndex(self.index() + 1)

    def setIndex(self, target):
        if self._scope() is None:
            self.local.setIndex(target)
            return
        if self.identity != self._scope():
            self.request_refresh()
            return
        if not self._available():
            if self.worker is not None and not self.worker_moving and self.pending:
                self.retry_after_read = (self._scope(), deepcopy(self.pending))
            self._hint(t("undo_history.wait"))
            return
        if self.pending:
            request = dict(self.pending)
        else:
            index = self.index()
            if target == index or target < 0 or target > self.count():
                return
            direction = "undo" if target < index else "redo"
            offset = index - target - 1 if direction == "undo" else target - index - 1
            request = {"direction": direction, "target_action_id": self.history[direction][offset]["action_id"],
                       "expected_revision": self.history["revision"], "idempotency_key": uuid.uuid4().hex}
        self.pending = request
        scope, runtime = self.identity, self.window.__dict__["_v2_cloud_runtime"]

        def move():
            if request.get("kind") in FORWARD_EDIT_KINDS:
                from costflow.services.pending_edit import edit_commands, submit_pending_edit

                results = submit_pending_edit(runtime, request, self.store, scope[:2])
                # A separate menu read cannot turn a confirmed business commit
                # back into an unknown edit or strand later queued commands.
                try:
                    loaded, error = runtime.get_edit_history(expected_user_id=scope[1]), None
                except Exception as exc:
                    loaded, error = None, exc
                return {"history": loaded, "history_error": error, "pending": self.store.read(scope[:2]),
                        "confirmed_commands": edit_commands(request), "confirmed_results": results}
            claimed = self.store.claim(scope[:2], request)
            if claimed != request:
                return {"history": runtime.get_edit_history(expected_user_id=scope[1]), "pending": claimed, "applied": False}
            try:
                result = runtime.move_edit_history(request, expected_user_id=scope[1])
            except Exception as error:
                if getattr(error, "status_code", None) in {400, 403, 404, 405, 409, 410, 413, 422}:
                    self.store.clear(scope[:2], request)
                raise
            self.store.clear(scope[:2], request)
            return {"history": result["history"], "pending": self.store.read(scope[:2])}

        self._run(scope, move, moving=True)
