"""Controller seam for read-only cloud source-data inspection."""

from __future__ import annotations

from dataclasses import dataclass

from PyQt6.QtWidgets import QMessageBox

from costflow.services.source_data_read import SourceDataReadService
from costflow.views.source_data_dialog import ProjectSourceDataDialog, SourceRowDataDialog
from costflow.workers.source_data_read_worker import SourceDataReadWorker


@dataclass(frozen=True)
class SourceRowIdentity:
    source_key: str
    record_key: str


@dataclass(frozen=True)
class SourceDataAction:
    action_id: str
    label: str
    enabled: bool
    identity: SourceRowIdentity | None = None
    project_id: str = ""
    disabled_reason: str = ""


class SourceDataMixin:
    """Open authenticated source-data pages without any local-data fallback."""

    def _v2_source_data_menu_actions(self, grid, row_id: str) -> tuple[SourceDataAction, ...]:
        identity, project_id = self._v2_source_data_context(grid, row_id)
        return (
            SourceDataAction(
                action_id="source_data.row",
                label="查看该行源数据",
                enabled=identity is not None,
                identity=identity,
                disabled_reason="The selected row has no authoritative source identity."
                if identity is None
                else "",
            ),
            SourceDataAction(
                action_id="source_data.project",
                label="查看该项目源数据",
                enabled=bool(project_id),
                project_id=project_id,
                disabled_reason="The selected row has no exact recognized project ID."
                if not project_id
                else "",
            ),
        )

    def _v2_source_data_context(
        self, grid, row_id: str
    ) -> tuple[SourceRowIdentity | None, str]:
        grid_row = None
        try:
            grid_row = next(
                (row for row in grid.grid_model().rows() if str(row.row_id) == str(row_id)),
                None,
            )
        except Exception:
            grid_row = None
        raw = dict(getattr(grid_row, "raw_cells", {}) or {})
        record_key = str(raw.get("record_key") or "").strip()
        source_key = str(raw.get("source_key") or "").strip()
        project_id = str(raw.get("recognized_project_id") or raw.get("project_id") or "").strip()

        record_id = int(getattr(grid_row, "record_id", -1) or -1)
        if not record_key and record_id >= 0:
            record = next(
                (
                    item
                    for item in getattr(self, "all_records", ()) or ()
                    if int(getattr(item, "record_id", -2)) == record_id
                ),
                None,
            )
            record_key = str(getattr(record, "record_key", "") or "").strip()
        if not source_key and record_key:
            source_key = record_key.split(":", 1)[0]
        if not project_id:
            engine = getattr(self, "_costflow_split_engine", None)
            split_row = getattr(engine, "all_rows", {}).get(str(row_id)) if engine else None
            project_id = str(getattr(split_row, "recognized_project_id", "") or "").strip()
        identity = (
            SourceRowIdentity(source_key=source_key, record_key=record_key)
            if source_key in {"speed_lark", "payment_lark", "ramp"} and record_key
            else None
        )
        return identity, project_id

    def _v2_open_source_row_data(self, identity: SourceRowIdentity) -> SourceRowDataDialog:
        dialog = SourceRowDataDialog(parent=self)
        dialog.show()
        service = self._v2_source_data_read_service()
        worker = SourceDataReadWorker(
            load=lambda: service.read_row(
                source_key=identity.source_key,
                record_key=identity.record_key,
            ),
            parent=self,
        )
        dialog.cancel_requested.connect(worker.cancel)
        dialog.finished.connect(lambda _result: worker.cancel())
        worker.loaded.connect(dialog.set_payload)
        worker.failed.connect(dialog.set_error)
        worker.failed.connect(
            lambda error: print(
                "source_data_read row failed "
                f"source_key={identity.source_key} record_key={identity.record_key} error={error}"
            )
        )
        self._v2_retain_source_data_objects(dialog, worker)
        worker.start()
        return dialog

    def _v2_open_project_source_data(self, project_id: str) -> ProjectSourceDataDialog | None:
        clean_project = str(project_id or "").strip()
        if not clean_project:
            QMessageBox.information(
                self,
                "Project Source Data",
                "The selected row has no exact recognized project ID.",
            )
            return None
        dialog = ProjectSourceDataDialog(project_id=clean_project, parent=self)
        dialog.page_requested.connect(
            lambda cursor, sources: self._v2_load_project_source_data_page(
                dialog,
                project_id=clean_project,
                cursor=str(cursor or ""),
                source_keys=tuple(sources or ()),
            )
        )
        dialog.finished.connect(lambda _result: self._v2_cancel_project_source_data(dialog))
        dialog.show()
        self._v2_retain_source_data_objects(dialog)
        dialog.request_first_page()
        return dialog

    def _v2_load_project_source_data_page(
        self,
        dialog: ProjectSourceDataDialog,
        *,
        project_id: str,
        cursor: str,
        source_keys: tuple[str, ...],
    ) -> None:
        prior = getattr(dialog, "_source_data_worker", None)
        if prior is not None and prior.isRunning():
            prior.cancel()
        generation = int(getattr(dialog, "_source_data_generation", 0)) + 1
        dialog._source_data_generation = generation
        service = self._v2_source_data_read_service()
        worker = SourceDataReadWorker(
            load=lambda: service.read_project_page(
                project_id=project_id,
                source_keys=source_keys,
                cursor=cursor,
                limit=200,
            ),
            parent=self,
        )
        dialog._source_data_worker = worker
        dialog.cancel_requested.connect(worker.cancel)
        worker.loaded.connect(
            lambda payload: dialog.set_page(payload)
            if int(getattr(dialog, "_source_data_generation", 0)) == generation
            else None
        )
        worker.failed.connect(
            lambda error: dialog.set_error(error)
            if int(getattr(dialog, "_source_data_generation", 0)) == generation
            else None
        )
        worker.failed.connect(
            lambda error: print(
                "source_data_read project failed "
                f"project_id={project_id} source_keys={source_keys} cursor={cursor!r} error={error}"
            )
        )
        self._v2_retain_source_data_objects(worker)
        worker.start()

    @staticmethod
    def _v2_cancel_project_source_data(dialog: ProjectSourceDataDialog) -> None:
        worker = getattr(dialog, "_source_data_worker", None)
        if worker is not None and worker.isRunning():
            worker.cancel()

    def _v2_source_data_read_service(self) -> SourceDataReadService:
        client_factory = getattr(self, "_v2_project_mapping_business_api_client", None)
        client = client_factory() if callable(client_factory) else None
        if client is None or not client.is_available():
            raise RuntimeError("Business API source-data reader is unavailable")
        return SourceDataReadService(client)

    def _v2_retain_source_data_objects(self, *objects) -> None:
        retained = list(getattr(self, "_v2_source_data_objects", ()) or ())
        retained.extend(objects)
        self._v2_source_data_objects = retained[-20:]
