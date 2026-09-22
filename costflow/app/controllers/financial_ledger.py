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

    def _v2_reset_financial_ledger(self):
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
            if cancelled():
                raise InterruptedError("ledger analysis cancelled")
            draft = {
                "project_id": identity[2], "phase": "local", "mode": mode,
                "rule_version": RULE_VERSION, "file_name": parsed.file_name,
                "file_sha256": parsed.file_sha256,
                "mappings": [asdict(item) for item in mappings],
                "lines": [asdict(line) for line in parsed.lines], "blank_rows": parsed.blank_rows,
                "previous_lines": old.get("published_lines", []),
                "base_ledger_revision": old.get("published_revision", 0),
                "published_lines": old.get("published_lines", []),
                "published_revision": old.get("published_revision", 0),
                "decisions": {}, "prior_links": {},
            }
            return self._v2_read_ledger_candidates(client, identity, draft, cancelled)

        self._v2_run_ledger_worker(identity, analyze, self._v2_ledger_local_loaded)

    def _v2_reopen_financial_ledger(self):
        identity = self._v2_financial_ledger_project()
        if identity is None:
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
                context = published["import_context"]
                draft = {"project_id": identity[2], "phase": "committed", "mode": "complete", "rule_version": RULE_VERSION,
                    "lines": published["lines"], "previous_lines": [], "published_lines": published["lines"],
                    "published_revision": published["revision"], "published_event_sequence": 0,
                    "published_decisions": context.get("match_decisions", []), "decision_history": context.get("match_decisions", []),
                    "match_decisions": context.get("match_decisions", []), "base_ledger_revision": published["revision"],
                    "currency": "USD", "currency_confirmed": False, "decisions": {}, "prior_links": {},
                    "file_name": context.get("file_name", ""), "file_sha256": context.get("file_sha256", ""),
                    "mappings": context.get("mappings", []), "blank_rows": 0}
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
        self._v2_retain_cloud_worker(worker)
        progress.show()
        worker.start()

    def _v2_ledger_worker_finished(self, worker):
        if self.__dict__.get("_v2_financial_ledger_worker") is worker:
            self._v2_financial_ledger_worker = None

    def _v2_ledger_local_loaded(self, identity, draft):
        worker = self.__dict__.get("_v2_financial_ledger_worker")
        if (identity != self._v2_financial_ledger_identity()
                or worker is not None and worker.cancelled.is_set()):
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
        )}
        from costflow.services.i18n import current_language

        payload["language"] = current_language()
        if draft.get("match_decisions"):
            payload.update(decision_protocol="ledger_decisions.v1", match_decisions=draft["match_decisions"],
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
        saved = {**draft, "phase": "committed",
                 "published_lines": authoritative.get("ledger_lines", []),
                 "published_revision": result.get("revision", 0),
                 "published_event_sequence": result.get("event_sequence", 0),
                 "published_decisions": (authoritative.get("import_context") or {}).get("match_decisions", [])}
        saved.pop("accounting_command", None)
        saved.pop("accounting_mutation_id", None)
        self._v2_save_ledger_draft(identity, saved)
        dialog = self.__dict__.get("_v2_financial_ledger_dialog")
        if dialog is not None:
            dialog.draft = saved
            dialog.phase.setText(t("ledger.committed_syncing"))
        self._v2_discard_authoritative_candidate(ViewMode.COST_CODE)
        self._v2_request_authoritative_view(ViewMode.COST_CODE, preserve_verified_surface=True)

    def _v2_ledger_authority_displayed(self, snapshot):
        """Called only after the verified matching-scope grid is installed."""
        identity = self._v2_financial_ledger_identity()
        scope = getattr(snapshot, "scope", None)
        if (getattr(scope, "view_key", None) != "cost_code" or getattr(scope, "project_id", None) != identity[2]
                or getattr(scope, "org_id", None) != identity[0] or getattr(scope, "account_id", None) != identity[1]
                or getattr(snapshot, "state", None) not in {"ready", "verified_empty"}):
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
