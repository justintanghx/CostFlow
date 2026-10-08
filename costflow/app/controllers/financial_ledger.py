"""Project ledger entry, private local drafts and explicit cloud accounting."""

from __future__ import annotations

import uuid
from dataclasses import asdict

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog, QFileDialog, QMessageBox, QProgressDialog

from costflow.services.financial_ledger import RULE_VERSION
from costflow.services.financial_ledger_draft import LedgerDraftStore
from costflow.services.i18n import t
from costflow.views.grid_columns import ViewMode


class FinancialLedgerMixin:
    def _v2_invalidate_financial_ledger_candidates(self):
        worker = self.__dict__.get("_v2_financial_ledger_worker")
        if worker is not None and not self.__dict__.get("_v2_financial_ledger_worker_cloud"):
            worker.candidate_invalidated = True
            worker.cancel()
        dialog = self.__dict__.get("_v2_financial_ledger_dialog")
        if dialog is not None and dialog.draft.get("candidate_revision") and not dialog.draft.get("accounting_command"):
            dialog.draft["complete"] = False
            dialog._recalculate()

    def _v2_ledger_flow_return_identity_matches(self, returning):
        identity = self._v2_financial_ledger_identity()
        return bool(returning
            and (returning.get("org"), returning.get("user")) == identity[:2]
            and returning.get("session_id") and returning["session_id"] == self._v2_scoped_cloud_session_id()
            and tuple(returning.get("authorized_projects") or ()) == identity[4]
            and {returning.get("origin_project"), returning.get("project")} <= set(identity[4])
            and identity[2] in {returning.get("origin_project"), returning.get("project")}
            and self.__dict__.get("_v2_view_mode") in {ViewMode.FLOW, ViewMode.COST_CODE}
            and not self.__dict__.get("_v2_close_requested")
            and not self.__dict__.get("_v2_cloud_session_loss_applied"))

    @staticmethod
    def _v2_ledger_flow_return_permissions_match(returning, revision):
        original = tuple(returning.get("permission_revision") or ())
        required = {"", returning.get("origin_project"), returning.get("project")}
        return bool(original and required <= {key for key, _value in original}
                    and set(original) <= set(revision or ()))

    def _v2_reset_financial_ledger(self, *, preserve_flow_return=False):
        # A return-to-ledger location is not candidate/edit authority. It may
        # survive revalidation, but cannot run until the same receipt is fresh.
        returning = self.__dict__.get("_v2_ledger_flow_return")
        if not preserve_flow_return or not self._v2_ledger_flow_return_identity_matches(returning):
            self.__dict__.pop("_v2_ledger_flow_return", None)
        worker = self.__dict__.get("_v2_financial_ledger_worker")
        if worker is not None:
            worker.cancel()
        dialog = self.__dict__.pop("_v2_financial_ledger_dialog", None)
        if dialog is not None:
            dialog.close()
            dialog.deleteLater()

    @staticmethod
    def _v2_read_ledger_candidates(client, identity, draft, cancelled):
        from costflow.services.financial_ledger_candidates import (
            candidate_request,
            verify_candidates,
        )

        if cancelled():
            raise InterruptedError("ledger analysis cancelled")
        request = candidate_request(draft)
        value = client.read_financial_ledger_candidates(request)
        verify_candidates(value, request, org_id=identity[0], user_id=identity[1], project_id=identity[2])
        if cancelled():
            raise InterruptedError("ledger analysis cancelled")
        from costflow.services.financial_ledger_decisions import refresh_candidates

        return refresh_candidates(draft, value, permission_revision=identity[5])

    def _v2_financial_ledger_client(self):
        from costflow.services.business_api_client import build_business_api_client_from_cloud

        return build_business_api_client_from_cloud(self._costflow_db, self.__dict__.get("_costflow_cloud"))

    def _v2_update_financial_ledger_buttons(self):
        toolbar = getattr(self, "_v2_top_toolbar", None)
        identity = self._v2_financial_ledger_identity()
        visible = bool(all(identity[:3]) and identity[2] != "__org__"
                       and self.__dict__.get("_v2_view_mode") == ViewMode.COST_CODE)
        for attr in ("btn_ledger_import", "btn_ledger_reopen", "btn_supplier_recode"):
            button = getattr(toolbar, attr, None)
            if button is not None:
                button.setVisible(visible)

    def _v2_financial_ledger_identity(self):
        return (
            str(self.__dict__.get("_v2_cloud_org_id") or ""),
            str(self.__dict__.get("_v2_cloud_account_id") or ""),
            str(self.__dict__.get("_v2_cloud_project_id") or ""),
            int(self.__dict__.get("_v2_cloud_transport_epoch") or 0),
            tuple(sorted(self.__dict__.get("_v2_cloud_authorized_project_ids") or ())),
            (self.__dict__.get("_v2_permission_snapshot_binding") or {}).get("permission_revision"),
        )

    def _v2_financial_ledger_project(self):
        identity = self._v2_financial_ledger_identity()
        if (not all(identity[:3]) or identity[2] == "__org__"
                or self.__dict__.get("_v2_view_mode") != ViewMode.COST_CODE):
            QMessageBox.information(self, t("ledger.title"), t("ledger.project_required"))
            return None
        return identity

    def _v2_financial_ledger_store(self):
        return LedgerDraftStore(root=self.script_dir())

    @staticmethod
    def _v2_ledger_draft_from_published(published, project_id):
        context = published["import_context"]
        originals = context.get("original_lines", published["lines"])
        return {"project_id": project_id, "phase": "committed", "mode": "complete", "rule_version": RULE_VERSION,
            "lines": originals, "previous_lines": originals, "published_lines": published["lines"],
            "published_original_lines": originals, "published_adjustments": context.get("payment_adjustments", {}),
            "authoritative_adjustments": context.get("payment_adjustments", {}),
            "adjustment_log": context.get("adjustment_log", []), "payment_changes": [], "payment_edit_protocol": 1,
            "published_revision": published["revision"], "published_event_sequence": 0,
            "published_decisions": context.get("match_decisions", []), "decision_history": context.get("match_decisions", []),
            "decision_protocol": context.get("decision_protocol"),
            "match_decisions": context.get("match_decisions", []), "base_ledger_revision": published["revision"],
            "currency": "USD", "currency_confirmed": False, "decisions": {},
            "prior_links": {line["line_id"]: line["line_id"] for line in originals},
            "file_name": context.get("file_name", ""), "file_sha256": context.get("file_sha256", ""),
            "mappings": context.get("mappings", []), "blank_rows": 0}

    def _v2_import_financial_ledger(self):
        identity = self._v2_financial_ledger_project()
        if identity is None:
            return
        try:
            old = self._v2_financial_ledger_store().load(
                org_id=identity[0], user_id=identity[1], project_id=identity[2],
            ) or {}
        except Exception as error:
            self._v2_ledger_failed(identity, error)
            return
        if old.get("accounting_command"):
            QMessageBox.information(self, t("ledger.title"), t("ledger.retry_pending"))
            self._v2_reopen_financial_ledger()
            return
        path, _ = QFileDialog.getOpenFileName(
            self, t("ledger.import"), "", "Excel (*.xlsx *.xlsm)",
        )
        if not path:
            return
        from costflow.views.financial_ledger_dialog import LedgerMappingDialog

        try:
            mapping = LedgerMappingDialog(path, self)
            if mapping.exec() != QDialog.DialogCode.Accepted:
                mapping.deleteLater()
                return
            mappings, mode = tuple(mapping.mappings), str(mapping.mode.currentData())
            mapping.deleteLater()
        except Exception as error:
            self._v2_ledger_failed(identity, error)
            return
        try:
            client = self._v2_financial_ledger_client()
        except Exception as error:
            self._v2_ledger_failed(identity, error)
            return
        store = self._v2_financial_ledger_store()

        def analyze(cancelled):
            from costflow.services.financial_ledger_import import parse_ledger_file

            parsed = parse_ledger_file(path, mappings, cancelled=cancelled)
            old = store.load(org_id=identity[0], user_id=identity[1], project_id=identity[2]) or {}
            if not old:
                published = client.read_published_financial_ledger(identity[2])
                if published.get("org_id") != identity[0]:
                    raise ValueError("Published ledger organization changed")
                if published.get("revision"):
                    old = self._v2_ledger_draft_from_published(published, identity[2])
            if cancelled():
                raise InterruptedError("ledger analysis cancelled")
            from costflow.services.financial_ledger_adjustments import (
                review_payments,
                stage_private_review,
            )

            private = stage_private_review(old) if old.get("lines") is not None else None
            previous_review = review_payments(old) if private else None
            draft = {
                "project_id": identity[2], "phase": "local", "mode": mode,
                "rule_version": RULE_VERSION, "file_name": parsed.file_name,
                "file_sha256": parsed.file_sha256,
                "mappings": [asdict(item) for item in mappings],
                "lines": [asdict(line) for line in parsed.lines], "blank_rows": parsed.blank_rows,
                "previous_lines": private["lines"] if private else old.get("published_original_lines", old.get("published_lines", [])),
                "base_ledger_revision": old.get("published_revision", 0),
                "published_lines": old.get("published_lines", []),
                "published_revision": old.get("published_revision", 0),
                "published_original_lines": old.get("published_original_lines", old.get("published_lines", [])),
                "published_adjustments": previous_review.adjustments if previous_review else old.get("published_adjustments", {}),
                "authoritative_adjustments": old.get("authoritative_adjustments", old.get("published_adjustments", {})),
                "published_decisions": old.get("published_decisions", []),
                "decision_protocol": old.get("decision_protocol"),
                "match_decisions": old.get("match_decisions", old.get("published_decisions", [])),
                "decision_history": old.get("decision_history", []), "adjustment_log": old.get("adjustment_log", []),
                "payment_changes": [], "payment_edit_protocol": 1, "reimport_review": True,
                "decisions": old.get("decisions", {}), "prior_links": {},
            }
            if private:
                draft["private_base"] = private
            return self._v2_read_ledger_candidates(client, identity, draft, cancelled)

        self._v2_run_ledger_worker(identity, analyze, self._v2_ledger_local_loaded)

    def _v2_reopen_financial_ledger(self):
        if self.__dict__.get("_v2_close_requested") or self.__dict__.get("_v2_cloud_session_loss_applied"):
            return
        identity = self._v2_financial_ledger_project()
        if identity is None:
            return
        permission_state = self.__dict__.get("_v2_permission_snapshot_state")
        request = self.__dict__.get("_v2_permission_snapshot_request") or ()
        if permission_state is not None and (permission_state != "ready" or len(request) != 4
                or identity[2] not in request[1]
                or not self._v2_permission_snapshot_is_current(self.__dict__.get("_v2_permission_snapshot"),
                    user_id=identity[1], project_uids=request[1])):
            # Renew before building a client or reading candidates. The delivery
            # fence remains strict if the renewed lease expires during the read.
            binding = self._v2_edit_intent_binding()
            self._v2_prefetch_business_permissions((identity[2],), force=permission_state != "loading")
            worker = self.__dict__.get("_v2_permission_snapshot_worker")
            if self.__dict__.get("_v2_permission_snapshot_state") != "loading" or worker is None:
                self._v2_ledger_failed(self._v2_financial_ledger_identity(),
                    ValueError("Ledger permissions unavailable; reopen and review"))
                return
            intent = (worker, binding, identity)
            if self.__dict__.get("_v2_pending_ledger_reopen") == intent:
                return
            self._v2_pending_ledger_reopen = intent
            def resume():
                if self.__dict__.get("_v2_pending_ledger_reopen") != intent:
                    return
                self.__dict__.pop("_v2_pending_ledger_reopen", None)
                if self.__dict__.get("_v2_close_requested") or self.__dict__.get("_v2_view_mode") != ViewMode.COST_CODE:
                    return
                current = self._v2_financial_ledger_identity()
                if (binding != self._v2_edit_intent_binding() or current[:5] != identity[:5]
                        or self.__dict__.get("_v2_permission_snapshot_worker") is not worker or not worker._may_publish()
                        or self.__dict__.get("_v2_cloud_session_loss_applied")):
                    self._v2_publish_permission_status(t("status.cloud.snapshot_edit_rejected"), error=True)
                    return
                loaded_request = self.__dict__.get("_v2_permission_snapshot_request") or ()
                if (self.__dict__.get("_v2_permission_snapshot_state") != "ready" or len(loaded_request) != 4
                        or identity[2] not in loaded_request[1]
                        or not self._v2_permission_snapshot_is_current(self.__dict__.get("_v2_permission_snapshot"),
                            user_id=identity[1], project_uids=loaded_request[1])
                        or identity[5] and not set(identity[5]) <= set(current[5] or ())):
                    self._v2_ledger_failed(current, ValueError("Ledger permissions changed; reopen and review"))
                    return
                self._v2_reopen_financial_ledger()
            worker.finished.connect(resume)
            if worker.isFinished():
                from PyQt6.QtCore import QTimer
                QTimer.singleShot(0, resume)  # Idempotent if native finish raced signal attachment.
            return
        store = self._v2_financial_ledger_store()
        try:
            client = self._v2_financial_ledger_client()
        except Exception as error:
            self._v2_ledger_failed(identity, error)
            return

        def reopen(cancelled):
            draft = store.load(org_id=identity[0], user_id=identity[1], project_id=identity[2])
            if not draft:
                published = client.read_published_financial_ledger(identity[2])
                if published.get("org_id") != identity[0]:
                    raise ValueError("Published ledger organization changed")
                if not published.get("revision"):
                    return None
                draft = self._v2_ledger_draft_from_published(published, identity[2])
            # Revalidate display scope even when an uncertain explicit commit
            # retains its separate, exact idempotent retry command.
            return self._v2_read_ledger_candidates(client, identity, draft, cancelled) if draft else None

        self._v2_run_ledger_worker(
            identity, reopen, self._v2_ledger_local_loaded,
        )

    def _v2_run_ledger_worker(self, identity, operation, completed, *, cloud=False):
        from costflow.workers.financial_ledger_worker import FinancialLedgerWorker

        current = self.__dict__.get("_v2_financial_ledger_worker")
        if current is not None and current.isRunning():
            QMessageBox.information(self, t("ledger.title"), t("ledger.processing"))
            return
        worker = FinancialLedgerWorker(identity=identity, operation=operation, parent=self)
        progress = QProgressDialog(
            t("ledger.cloud_processing" if cloud else "ledger.processing"),
            t("ledger.cancel_wait" if cloud else "common.cancel"), 0, 0, self,
        )
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setAutoClose(False)
        progress.canceled.connect(worker.cancel)
        self._v2_financial_ledger_worker = worker
        self._v2_financial_ledger_worker_cloud = cloud
        # Closing a finished QProgressDialog can emit canceled. Disconnect the
        # user's cancel action before normal completion closes the dialog.
        worker.finished.connect(lambda: progress.canceled.disconnect(worker.cancel))
        worker.finished.connect(progress.close)
        worker.finished.connect(progress.deleteLater)
        worker.finished.connect(lambda: self._v2_ledger_worker_finished(worker))
        def deliver():
            if identity != self._v2_financial_ledger_identity():
                return
            if getattr(worker, "candidate_invalidated", False):
                self._v2_ledger_failed(identity, ValueError("Ledger candidates changed; reopen and review"))
                return
            if worker.cancelled.is_set():
                return
            if worker.error is not None:
                self._v2_ledger_failed(identity, worker.error)
            else:
                completed(identity, worker.result)
        worker.finished.connect(deliver)
        def resume_flow_return():
            returning = self.__dict__.get("_v2_ledger_flow_return")
            snapshot = self.__dict__.get("_v2_cloud_snapshot")
            if (returning and returning.get("phase") == "returning" and snapshot is not None
                    and self.__dict__.get("_v2_financial_ledger_worker") is None
                    and not self.__dict__.get("_v2_close_requested")):
                self._v2_ledger_authority_displayed(snapshot)
        # Resume after the old completion callback; it must not retire or
        # invalidate a newly started candidate read.
        worker.finished.connect(resume_flow_return)
        self._v2_retain_cloud_worker(worker)
        progress.show()
        worker.start()

    def _v2_ledger_worker_finished(self, worker):
        if self.__dict__.get("_v2_financial_ledger_worker") is worker:
            self._v2_financial_ledger_worker = None

    def _v2_ledger_local_loaded(self, identity, draft):
        worker = self.__dict__.get("_v2_financial_ledger_worker")
        if (identity != self._v2_financial_ledger_identity()
                or worker is not None and worker.cancelled.is_set()
                or self.__dict__.get("_v2_close_requested")
                or self.__dict__.get("_v2_view_mode") not in {None, ViewMode.COST_CODE}):
            return
        permission_state = self.__dict__.get("_v2_permission_snapshot_state")
        if permission_state is not None:
            request = self.__dict__.get("_v2_permission_snapshot_request") or ()
            if (permission_state != "ready" or len(request) != 4 or identity[2] not in request[1]
                    or not self._v2_permission_snapshot_is_current(self.__dict__.get("_v2_permission_snapshot"),
                        user_id=identity[1], project_uids=request[1])):
                self._v2_ledger_failed(identity, ValueError("Ledger permissions changed; reopen and review"))
                if permission_state == "ready":
                    self._v2_prefetch_business_permissions((identity[2],), force=True)
                return
        if not draft:
            QMessageBox.information(self, t("ledger.title"), t("ledger.no_draft"))
            return
        if not self._v2_save_ledger_draft(identity, draft):
            return
        from costflow.views.financial_ledger_dialog import LedgerAnalysisDialog

        previous = self.__dict__.get("_v2_financial_ledger_dialog")
        if previous is not None:
            previous.close()
        dialog = LedgerAnalysisDialog(draft, self)
        dialog.draftChanged.connect(lambda value: self._v2_save_ledger_draft(identity, value))
        dialog.refreshRequested.connect(self._v2_reopen_financial_ledger)
        dialog.accountingRequested.connect(lambda value: self._v2_account_financial_ledger(identity, value))
        dialog.flowActionRequested.connect(lambda leaf, action: self._v2_ledger_flow_action(identity, leaf, action))
        self._v2_financial_ledger_dialog = dialog
        dialog.show()
        dialog.raise_()
        if (draft.get("phase") == "committed" and self.__dict__.get("_v2_cloud_runtime") is not None
                and self.__dict__.get("_v2_view_mode") == ViewMode.COST_CODE):
            self._v2_request_authoritative_view(ViewMode.COST_CODE, preserve_verified_surface=True)

    def _v2_save_ledger_draft(self, identity, draft):
        if identity != self._v2_financial_ledger_identity():
            return False
        try:
            self._v2_financial_ledger_store().save(
                org_id=identity[0], user_id=identity[1], project_id=identity[2], draft=draft,
            )
            return True
        except Exception as error:
            self._v2_ledger_failed(identity, error)
            return False

    def _v2_ledger_flow_action(self, identity, leaf, action):
        """Navigate by stable identity, then use the ordinary verified grid."""
        if identity != self._v2_financial_ledger_identity() or action not in {"edit", "delete"}:
            return
        dialog = self.__dict__.get("_v2_financial_ledger_dialog")
        if dialog is None or not dialog.draft.get("complete") or dialog.draft.get("accounting_command"):
            return
        request = self.__dict__.get("_v2_permission_snapshot_request") or ()
        if (self.__dict__.get("_v2_permission_snapshot_state") != "ready" or len(request) != 4
                or identity[2] not in request[1]
                or not self._v2_permission_snapshot_is_current(self.__dict__.get("_v2_permission_snapshot"),
                    user_id=identity[1], project_uids=request[1])):
            QMessageBox.warning(self, t("ledger.title"), t("ledger.flow_unavailable"))
            return
        row = next((r for r in dialog.draft.get("candidate_rows", []) if r["row_id"] == leaf), None)
        history = self.__dict__.get("_v2_undo_stack")
        if not row or not row.get("recognized_project_id") or history is None or history.identity != history._scope():
            QMessageBox.warning(self, t("ledger.title"), t("ledger.flow_unavailable"))
            return
        project = row["recognized_project_id"]
        context = {"org": identity[0], "user": identity[1], "origin_project": identity[2], "project": project,
                   "session_id": self._v2_scoped_cloud_session_id(), "authorized_projects": identity[4]}
        original_scopes = {"", identity[2]}
        original_receipt = {key: value for key, value in (identity[5] or ()) if key in original_scopes}
        if set(original_receipt) != original_scopes:
            QMessageBox.warning(self, t("ledger.title"), t("ledger.flow_unavailable"))
            return
        self.__dict__.pop("_v2_ledger_flow_return", None)
        def open_action():
            if self.__dict__.get("_v2_close_requested"):
                return
            if (not self._v2_ledger_flow_return_identity_matches(context)
                    or self.__dict__.get("_v2_view_mode") != ViewMode.FLOW
                    or self._v2_financial_ledger_identity()[3] != identity[3]):
                QMessageBox.warning(self, t("ledger.title"), t("ledger.flow_unavailable"))
                return
            # The locator proves the target FLOW snapshot, not its permission
            # lease. Reuse the normal pending-edit path until both scopes are live.
            self._v2_prefetch_business_permissions((identity[2], project))
            if not self._v2_guard_edit(t("ledger.title"), scope={"project_id": project}, on_allowed=open_action):
                return
            current = self._v2_financial_ledger_identity()
            request = self.__dict__.get("_v2_permission_snapshot_request") or ()
            snapshot = self.__dict__.get("_v2_cloud_snapshot")
            scope = getattr(snapshot, "scope", None)
            if (not self._v2_ledger_flow_return_identity_matches(context) or current[3] != identity[3]
                    or len(request) != 4 or not {identity[2], project} <= set(request[1])
                    or not self._v2_permission_snapshot_is_current(self.__dict__.get("_v2_permission_snapshot"),
                        user_id=identity[1], project_uids=request[1])
                    or any(dict(current[5] or ()).get(key) != value for key, value in original_receipt.items())
                    or getattr(snapshot, "state", None) not in {"ready", "verified_empty"}
                    or (getattr(scope, "org_id", None), getattr(scope, "account_id", None),
                        getattr(scope, "project_id", None), getattr(scope, "view_key", None))
                    != (identity[0], identity[1], project, "flow")):
                QMessageBox.warning(self, t("ledger.title"), t("ledger.flow_unavailable"))
                return
            metadata = (self.__dict__.get("_v2_cloud_row_metadata") or {}).get(leaf) or {}
            descriptor = (metadata.get("field_mutations") or {}).get("split_amount") or {}
            if (self.__dict__.get("_v2_cloud_project_id") != project
                    or descriptor.get("entity_id") != leaf or descriptor.get("entity_type") != "split_row"):
                QMessageBox.warning(self, t("ledger.title"), t("ledger.flow_unavailable"))
                return
            grid = self._v2_dyn_grid
            index = grid.currentIndex()
            if action == "edit" and (not index.isValid() or not grid.model().flags(index) & Qt.ItemFlag.ItemIsEditable):
                QMessageBox.warning(self, t("ledger.title"), t("ledger.flow_unavailable"))
                return
            self._v2_ledger_flow_return = {**context, "leaf": leaf, "action": action, "phase": "editing",
                "permission_revision": current[5],
                "amount": self._v2_cloud_row_payload(leaf).get("split_amount"),
                "event_sequence": getattr(snapshot, "event_sequence", 0)}
            if action == "delete":
                self._v2_delete_split_row(leaf)
            else:
                grid.edit(index)
        dialog.hide()
        history.locator.locate({"project_ids": [project], "location": {
            "project_id": project, "view_key": "flow", "entity_type": "split_row", "entity_id": leaf,
            "row_id": leaf, "field_key": "split_amount", "column_key": "split_amount"}}, on_located=open_action)

    def _v2_ledger_failed(self, identity, error):
        if identity != self._v2_financial_ledger_identity():
            return
        if getattr(error, "code", "") in {"ledger_candidates_changed", "ledger_projection_pending", "ledger_candidates_unavailable", "ledger_decisions_stale"}:
            self._v2_invalidate_financial_ledger_candidates()
        if getattr(error, "code", "") in {
            "ledger_preview_stale", "ledger_version_stale", "ledger_requires_review",
            "ledger_rules_changed", "revision_conflict", "invalid_mutation_request",
            "ledger_capacity_exceeded", "request_body_too_large", "ledger_candidates_changed",
            "ledger_decisions_stale", "ledger_decisions_invalid", "ledger_decisions_not_supported",
            "ledger_payment_review_required",
        }:
            store = self._v2_financial_ledger_store()
            draft = store.load(org_id=identity[0], user_id=identity[1], project_id=identity[2]) or {}
            if draft.get("accounting_command"):
                draft.pop("accounting_command", None)
                draft.pop("accounting_mutation_id", None)
                if getattr(error, "code", "") in {"ledger_candidates_changed", "ledger_decisions_stale"}:
                    draft["complete"] = False
                store.save(org_id=identity[0], user_id=identity[1], project_id=identity[2], draft=draft)
                dialog = self.__dict__.get("_v2_financial_ledger_dialog")
                if dialog is not None:
                    dialog.draft = draft
                    dialog._recalculate()
        from costflow.services.error_guard import safe_error_message

        QMessageBox.warning(self, t("ledger.title"), safe_error_message(
            "ledger.capacity" if getattr(error, "code", "") in {"ledger_capacity_exceeded", "request_body_too_large"}
            else "ledger.operation_failed", error, context="financial_ledger",
        ))

    def _v2_account_financial_ledger(self, identity, draft):
        if identity != self._v2_financial_ledger_identity():
            return
        if draft.get("currency") != "USD" or draft.get("currency_confirmed") is not True:
            QMessageBox.warning(self, t("ledger.title"), t("ledger.confirm_usd"))
            return
        from costflow.services.financial_ledger_decisions import accounting_unavailable

        if accounting_unavailable(draft):
            QMessageBox.warning(self, t("ledger.title"), t("ledger.decision_accounting_unavailable"))
            return
        client = self._v2_financial_ledger_client()
        previous_command = draft.get("accounting_command")
        if previous_command:
            self._v2_run_ledger_worker(
                identity, lambda _cancelled: client.commit_mutation(previous_command),
                lambda scope, result: self._v2_ledger_accounted(scope, draft, result),
                cloud=True,
            )
            return
        payload = {key: draft.get(key) for key in (
            "project_id", "mode", "rule_version", "file_name", "file_sha256", "mappings",
            "lines", "base_ledger_revision", "decisions", "prior_links",
            "flow_revision", "flow_content_hash", "candidate_revision", "previous_lines",
            "currency", "currency_confirmed",
            "payment_changes", "payment_edit_protocol", "published_adjustments",
            "private_base", "reimport_review",
        )}
        from costflow.services.i18n import current_language

        payload["language"] = current_language()
        if draft.get("match_decisions") or draft.get("published_decisions") or draft.get("decision_protocol"):
            payload.update(decision_protocol="ledger_decisions.v1", match_decisions=draft.get("match_decisions", []),
                           candidate_permission_revision=draft.get("candidate_permission_revision"))
        self._v2_run_ledger_worker(
            identity, lambda _cancelled: client.preview_financial_ledger(payload),
            lambda scope, preview: self._v2_ledger_accounting_preview(scope, draft, preview, client),
            cloud=True,
        )

    def _v2_ledger_accounting_preview(self, identity, draft, preview, client):
        if identity != self._v2_financial_ledger_identity():
            return
        self._v2_confirm_ledger_accounting(identity, draft, preview, client)

    def _v2_confirm_ledger_accounting(self, identity, draft, preview, client):
        if identity != self._v2_financial_ledger_identity():
            return
        from costflow.views.source_import_preview_dialog import SourceImportPreviewDialog

        text = str(preview.get("summary") or t("ledger.authority_required"))
        if preview.get("blocked"):
            changed = preview.get("flow_content_hash") != draft.get("flow_content_hash")
            fresh = {**draft, "groups": preview.get("groups", []), "complete": True,
                     "aliases": preview.get("aliases", {}),
                     "previous_lines": preview.get("previous_lines", []),
                     "base_ledger_revision": preview["revision"],
                     "flow_content_hash": preview["flow_content_hash"],
                     "decisions": draft.get("decisions", {})}
            if changed and draft.get("decisions"):
                from costflow.services.financial_ledger_decisions import retire_legacy_decisions

                fresh.update(retire_legacy_decisions(draft))
            self._v2_ledger_local_loaded(identity, fresh)
            SourceImportPreviewDialog.warning(self, t("ledger.title"), text)
            return
        if SourceImportPreviewDialog.question(self, t("ledger.next"), text) != QMessageBox.StandardButton.Yes:
            return
        mutation_id = draft.get("accounting_mutation_id") or uuid.uuid4().hex
        draft = {**draft, "accounting_mutation_id": mutation_id}
        payload = {**preview["request"], "preview_hash": preview["preview_hash"]}
        command = {
            "operation": "upsert", "entity_type": "financial_ledger",
            "entity_id": identity[2], "project_id": identity[2],
            "revision_scope": "row", "base_revision": preview["revision"],
            "client_mutation_id": mutation_id, "idempotency_key": mutation_id,
            "payload": payload,
        }
        draft = {**draft, "accounting_command": command}
        if not self._v2_save_ledger_draft(identity, draft):
            return
        dialog = self.__dict__.get("_v2_financial_ledger_dialog")
        if dialog is not None:
            dialog.draft.update(draft)
        self._v2_run_ledger_worker(
            identity, lambda _cancelled: client.commit_mutation(command),
            lambda scope, result: self._v2_ledger_accounted(scope, draft, result),
            cloud=True,
        )

    def _v2_ledger_accounted(self, identity, draft, result):
        if identity != self._v2_financial_ledger_identity():
            return
        authoritative = result.get("authoritative") or {}
        context = authoritative.get("import_context") or {}
        originals = context.get("original_lines", authoritative.get("ledger_lines", []))
        saved = {**draft, "phase": "committed",
                 "complete": False, "decision_protocol": context.get("decision_protocol"),
                 "published_lines": authoritative.get("ledger_lines", []),
                 "published_revision": result.get("revision", 0),
                 "published_event_sequence": result.get("event_sequence", 0),
                 "published_decisions": context.get("match_decisions", []),
                 "lines": originals, "previous_lines": originals, "mode": "complete",
                 "prior_links": {line["line_id"]: line["line_id"] for line in originals},
                 "published_original_lines": originals, "published_adjustments": context.get("payment_adjustments", {}),
                 "authoritative_adjustments": context.get("payment_adjustments", {}),
                 "adjustment_log": context.get("adjustment_log", []), "payment_changes": [], "payment_edit_protocol": 1,
                 "base_ledger_revision": result.get("revision", 0)}
        saved.pop("accounting_command", None)
        saved.pop("accounting_mutation_id", None)
        saved.pop("private_base", None)
        saved.pop("reimport_review", None)
        self._v2_save_ledger_draft(identity, saved)
        dialog = self.__dict__.get("_v2_financial_ledger_dialog")
        if dialog is not None:
            dialog.draft = saved
            from costflow.services.financial_ledger import PaymentLine

            dialog.lines = tuple(PaymentLine(**line) for line in saved["lines"])
            dialog.previous = tuple(PaymentLine(**line) for line in saved["previous_lines"])
            dialog.prior_links = dict(saved["prior_links"])
            dialog.match_decisions = list(saved["published_decisions"])
            dialog._recalculate()
            dialog.phase.setText(t("ledger.committed_syncing"))
        self._v2_discard_authoritative_candidate(ViewMode.COST_CODE)
        self._v2_request_authoritative_view(ViewMode.COST_CODE, preserve_verified_surface=True)

    def _v2_ledger_authority_displayed(self, snapshot):
        """Called only after the verified matching-scope grid is installed."""
        identity = self._v2_financial_ledger_identity()
        scope = getattr(snapshot, "scope", None)
        returning = self.__dict__.get("_v2_ledger_flow_return")
        if returning:
            if not self._v2_ledger_flow_return_identity_matches(returning):
                self.__dict__.pop("_v2_ledger_flow_return", None)
            else:
                request = self.__dict__.get("_v2_permission_snapshot_request") or ()
                if (self.__dict__.get("_v2_permission_snapshot_state") != "ready" or len(request) != 4
                        or not self._v2_permission_snapshot_is_current(self.__dict__.get("_v2_permission_snapshot"),
                            user_id=identity[1], project_uids=request[1])):
                    if self.__dict__.get("_v2_permission_snapshot_state") == "ready":
                        self._v2_prefetch_business_permissions((returning["origin_project"], returning["project"]), force=True)
                    return
                if not self._v2_ledger_flow_return_permissions_match(returning, identity[5]):
                    self.__dict__.pop("_v2_ledger_flow_return", None)
                    return
            if self.__dict__.get("_v2_ledger_flow_return") and getattr(snapshot, "state", None) in {"ready", "verified_empty"}:
                if (getattr(scope, "org_id", None) != returning["org"]
                        or getattr(scope, "account_id", None) != returning["user"]):
                    return
                if (returning["phase"] == "editing" and scope.view_key == "flow" and scope.project_id == returning["project"]
                        and snapshot.event_sequence > returning["event_sequence"]):
                    payload = self._v2_cloud_row_payload(returning["leaf"])
                    changed = not payload if returning["action"] == "delete" else payload.get("split_amount") != returning["amount"]
                    if changed:
                        from costflow.services.scoped_views import Scope

                        returning["event_sequence"] = snapshot.event_sequence
                        returning["phase"] = "returning"
                        self._nav_apply_scoped(Scope("project_id", returning["origin_project"]), "cost_code")
                        return
                elif (returning["phase"] == "returning" and scope.view_key == "cost_code"
                      and scope.project_id == returning["origin_project"]
                      and snapshot.event_sequence >= returning["event_sequence"]):
                    if self.__dict__.get("_v2_financial_ledger_worker") is not None:
                        return
                    self.__dict__.pop("_v2_ledger_flow_return", None)
                    self._v2_reopen_financial_ledger()
        if (getattr(scope, "view_key", None) != "cost_code" or getattr(scope, "project_id", None) != identity[2]
                or getattr(scope, "org_id", None) != identity[0] or getattr(scope, "account_id", None) != identity[1]
                or getattr(snapshot, "state", None) not in {"ready", "verified_empty"}):
            return
        permission_state = self.__dict__.get("_v2_permission_snapshot_state")
        if permission_state is not None:
            request = self.__dict__.get("_v2_permission_snapshot_request") or ()
            if (permission_state != "ready" or len(request) != 4
                    or not self._v2_permission_snapshot_is_current(
                        self.__dict__.get("_v2_permission_snapshot"),
                        user_id=identity[1], project_uids=request[1])):
                if permission_state == "ready":
                    # A displayed result cannot complete on an expired lease.
                    # The normal permission callback repaints and rechecks it.
                    self._v2_prefetch_business_permissions((identity[2],))
                return
        draft = self._v2_financial_ledger_store().load(org_id=identity[0], user_id=identity[1], project_id=identity[2])
        if not draft or draft.get("phase") != "committed":
            return
        versions = ((getattr(snapshot, "presentation", {}) or {}).get("metadata") or {}).get("component_revisions") or {}
        if (versions.get("financial_ledger") != draft.get("published_revision")
                or getattr(snapshot, "event_sequence", 0) < draft.get("published_event_sequence", 0)
                or not getattr(snapshot, "content_hash", "")):
            return
        saved = {**draft, "phase": "saved", "displayed_content_hash": snapshot.content_hash,
                 "displayed_revision": snapshot.revision, "displayed_event_sequence": snapshot.event_sequence}
        if self._v2_save_ledger_draft(identity, saved):
            dialog = self.__dict__.get("_v2_financial_ledger_dialog")
            if dialog is not None:
                dialog.draft = saved
                dialog.phase.setText(t("ledger.saved"))
