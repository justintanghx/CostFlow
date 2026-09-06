"""Project supplier-code preview and the existing atomic cloud-edit terminal."""

from PyQt6.QtWidgets import QMessageBox, QProgressDialog

from costflow.services.cloud_dropdown_candidates import READY, parse_candidate_source
from costflow.services.cloud_runtime import CloudScope
from costflow.services.error_guard import safe_error_message
from costflow.services.i18n import t
from costflow.services.supplier_recode import supplier_recode_groups
from costflow.views.grid_columns import ViewMode
from costflow.views.supplier_recode_dialog import SupplierRecodeDialog
from costflow.workers.cloud_runtime_worker import CloudScopeBundleWorker


class SupplierRecodeMixin:
    def _v2_reset_supplier_recode(self):
        worker = self.__dict__.get("_v2_supplier_recode_worker")
        if worker is not None:
            worker.cancel()
        for key in ("_v2_supplier_recode_progress", "_v2_supplier_recode_dialog"):
            widget = self.__dict__.pop(key, None)
            if widget is not None:
                widget.close()

    def _v2_open_supplier_recode(self):
        identity = self._v2_financial_ledger_project()
        runtime = self._v2_cloud_runtime_instance()
        if identity is None:
            return
        if runtime is None:
            QMessageBox.warning(self, t("supplier_recode.title"), t("supplier_recode.stale"))
            return
        previous = self.__dict__.get("_v2_supplier_recode_worker")
        if previous is not None and previous.isRunning():
            return
        self._v2_reset_supplier_recode()
        scopes = [CloudScope(identity[1], identity[0], identity[2], mode) for mode in ("cost_code", "supplier")]
        worker = CloudScopeBundleWorker(runtime=runtime, scopes=scopes, generation=1, request_identity=identity, parent=self)
        self._v2_supplier_recode_worker = worker
        progress = QProgressDialog(t("supplier_recode.loading"), t("common.cancel"), 0, 0, self)
        progress.setWindowTitle(t("supplier_recode.title"))
        self._v2_supplier_recode_progress = progress
        result = {}

        def cancel():
            result["cancelled"] = True
            worker.cancel()

        progress.canceled.connect(cancel)
        worker.loaded.connect(lambda _generation, _identity, value: result.update(bundle=value))
        worker.failed.connect(lambda _generation, _identity, error: result.update(error=error))

        def finish():
            progress.canceled.disconnect(cancel)
            progress.close()
            progress.deleteLater()
            if self.__dict__.get("_v2_supplier_recode_worker") is worker:
                self._v2_supplier_recode_worker = None
                self._v2_supplier_recode_progress = None
            if result.get("cancelled") or identity != self._v2_financial_ledger_identity():
                return
            try:
                if result.get("error"):
                    raise RuntimeError(t("supplier_recode.stale"))
                subject, suppliers = result["bundle"]["snapshots"]
                groups = supplier_recode_groups(subject, suppliers)
                source = parse_candidate_source(subject.payload.get("candidate_sources") or {}, "cost_code_dict")
                if source.state != READY:
                    raise ValueError("supplier_recode.stale")
                _rows, _flat, metadata = self._v2_cloud_grid_rows_with_metadata(subject, ViewMode.COST_CODE, hidden_keys=set())
                dialog = SupplierRecodeDialog(groups, source.options, self)
                dialog.confirmed.connect(lambda changes: self._v2_apply_supplier_recode(identity, subject, metadata, dialog, changes))
                self._v2_supplier_recode_dialog = dialog
                dialog.show()
            except Exception as error:
                message = t(str(error)) if str(error) in {"supplier_recode.stale"} else safe_error_message(
                    "error.operation_failed.message", error, context="supplier_recode.preview")
                QMessageBox.warning(self, t("supplier_recode.title"), message)

        worker.finished.connect(finish)
        self._v2_retain_cloud_worker(worker)
        progress.show()
        worker.start()

    def _v2_apply_supplier_recode(self, identity, snapshot, metadata, dialog, changes):
        if identity != self._v2_financial_ledger_identity() or self._v2_view_mode != ViewMode.COST_CODE:
            dialog.status_label.setText(t("supplier_recode.stale"))
            return
        if len(changes) > 2000:
            dialog.status_label.setText(t("supplier_recode.capacity").format(count=len(changes)))
            return
        commands = []
        for row, column, old, new in changes:
            if not self._v2_submit_authoritative_cell_edit(row, column, old, new, commands_out=commands,
                    authority_snapshot=snapshot, authority_meta=metadata.get(row), authority_mode=ViewMode.COST_CODE):
                dialog.status_label.setText(t("supplier_recode.stale"))
                return
        if not commands:
            dialog.status_label.setText(t("supplier_recode.no_changes"))
            return
        self._v2_cloud_mutation_context = {"batch_edit_count": len(commands)}
        if self._v2_dispatch_authoritative_mutation(tuple(commands)):
            dialog.accept()
        else:
            dialog.status_label.setText(t("supplier_recode.stale"))
