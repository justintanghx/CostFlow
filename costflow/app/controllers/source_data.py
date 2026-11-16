"""Controller seam for read-only cloud source-data inspection."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from PyQt6.QtWidgets import QMessageBox

from costflow.services.i18n import t as _ui_t
from costflow.services.source_data_read import (
    SourceDataReadService,
    validate_flow_record_snapshot,
)
from costflow.views.grid_columns import ViewMode
from costflow.views.parent_full_row_dialog import ParentFullRowDialog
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
                label=_ui_t("menu.source_data.row"),
                enabled=identity is not None,
                identity=identity,
                disabled_reason=_ui_t("source_data.row.identity_missing")
                if identity is None
                else "",
            ),
            SourceDataAction(
                action_id="source_data.project",
                label=_ui_t("menu.source_data.project"),
                enabled=bool(project_id),
                project_id=project_id,
                disabled_reason=_ui_t("source_data.project.identity_missing")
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

        if not source_key and record_key:
            source_key = record_key.split(":", 1)[0]
        identity = (
            SourceRowIdentity(source_key=source_key, record_key=record_key)
            if source_key in {"speed_lark", "payment_lark", "ramp"} and record_key
            else None
        )
        return identity, project_id

    def _v2_parent_full_row_identity(
        self,
        grid,
        row_id: str,
    ) -> SourceRowIdentity | None:
        """Resolve only a real cloud split leaf, never an aggregate presentation row."""

        try:
            grid_row = next(
                (row for row in grid.grid_model().rows() if str(row.row_id) == str(row_id)),
                None,
            )
        except Exception:
            grid_row = None
        if grid_row is None or bool(getattr(grid_row, "is_group", False)):
            return None
        raw = dict(getattr(grid_row, "raw_cells", {}) or {})
        if (
            raw.get("__cloud_authoritative") is not True
            or str(raw.get("row_kind") or "").casefold() == "group"
            or raw.get("is_leaf") is False
        ):
            return None
        source_row_id = str(
            getattr(grid_row, "source_row_id", "") or raw.get("row_id") or ""
        ).strip()
        source_key = str(
            getattr(grid_row, "source_key", "") or raw.get("source_key") or ""
        ).strip()
        record_key = str(
            getattr(grid_row, "record_key", "") or raw.get("record_key") or ""
        ).strip()
        if (
            not source_row_id
            or int(getattr(grid_row, "record_id", -1) or -1) <= 0
            or source_key not in {"speed_lark", "payment_lark", "ramp"}
            or not record_key
        ):
            return None
        return SourceRowIdentity(source_key=source_key, record_key=record_key)

    def _v2_open_parent_full_row_data(
        self,
        row_id: str,
        *,
        grid=None,
    ) -> ParentFullRowDialog | None:
        target_grid = grid if grid is not None else getattr(self, "_v2_dyn_grid", None)
        identity = self._v2_parent_full_row_identity(target_grid, row_id)
        if identity is None:
            QMessageBox.information(
                self,
                _ui_t("ui.chrome.parent_row_content"),
                _ui_t("ui.chrome.no_parent_row_available_for_current_row"),
            )
            return None
        dialog = ParentFullRowDialog(
            # Exact-record snapshots carry their own cloud dropdown contract.
            # Never fall back to device-local master data in this authority view.
            dropdown_provider=lambda _key, _row: [],
            on_cell_edited=lambda *args: self._v2_submit_scoped_authoritative_cell_edit(
                dialog,
                *args,
            ),
            on_context_request=lambda rid, key, pos: self._v2_parent_full_row_context_menu(
                dialog,
                rid,
                key,
                pos,
            ),
            on_authority_refresh=lambda: self._v2_load_parent_full_row(
                dialog,
                identity,
            ),
            parent=self,
        )
        dialog.finished.connect(
            lambda _result: self._v2_cancel_parent_full_row(dialog)
        )
        dialog.grid.cellsEdited.connect(lambda changes: self._v2_submit_authoritative_cell_edits(changes, dialog=dialog))
        dialog.show()
        self._v2_retain_source_data_objects(dialog)
        self._v2_load_parent_full_row(dialog, identity)
        return dialog

    def _v2_load_parent_full_row(
        self,
        dialog: ParentFullRowDialog,
        identity: SourceRowIdentity,
    ) -> None:
        prior = getattr(dialog, "_source_data_worker", None)
        if prior is not None and prior.isRunning():
            prior.cancel()
        generation = int(getattr(dialog, "_source_data_generation", 0)) + 1
        dialog._source_data_generation = generation
        request_identity = self._v2_parent_full_row_request_identity(dialog, identity)
        dialog._source_data_request_identity = request_identity
        try:
            service = self._v2_source_data_read_service()
        except Exception as exc:  # noqa: BLE001 - visible fail-closed authority state
            dialog.set_authority_unavailable(exc)
            return
        worker = SourceDataReadWorker(
            load=lambda: service.read_flow_record(
                source_key=identity.source_key,
                record_key=identity.record_key,
            ),
            parent=self,
        )
        dialog._source_data_worker = worker
        worker.loaded.connect(
            lambda payload: self._v2_accept_parent_full_row_payload(
                dialog,
                identity,
                payload,
                generation=generation,
                request_identity=request_identity,
            )
        )
        worker.failed.connect(
            lambda error: dialog.set_authority_unavailable(error)
            if int(getattr(dialog, "_source_data_generation", 0)) == generation
            else None
        )
        self._v2_retain_source_data_objects(worker)
        retain_cloud_worker = getattr(self, "_v2_retain_cloud_worker", None)
        if callable(retain_cloud_worker):
            retain_cloud_worker(worker)
        worker.start()

    def _v2_accept_parent_full_row_payload(
        self,
        dialog: ParentFullRowDialog,
        identity: SourceRowIdentity,
        payload: Mapping[str, object],
        *,
        generation: int,
        request_identity: tuple[object, ...],
    ) -> None:
        if (
            int(getattr(dialog, "_source_data_generation", 0)) != int(generation)
            or tuple(getattr(dialog, "_source_data_request_identity", ()) or ())
            != tuple(request_identity)
            or self._v2_parent_full_row_request_identity(dialog, identity)
            != tuple(request_identity)
        ):
            return
        try:
            snapshot = validate_flow_record_snapshot(
                payload,
                account_id=str(self.__dict__.get("_v2_cloud_account_id") or ""),
                org_id=str(self.__dict__.get("_v2_cloud_org_id") or ""),
            )
            if (
                str(payload.get("source_key") or "") != identity.source_key
                or str(payload.get("record_key") or "") != identity.record_key
            ):
                raise RuntimeError("flow-record identity changed before publication")
            rows, _flat_layout, metadata = self._v2_cloud_grid_rows_with_metadata(
                snapshot,
                ViewMode.FLOW,
                hidden_keys=set(),
            )
            dialog.set_authoritative_record(
                source=dict(payload.get("source") or {}),
                snapshot=snapshot,
                rows=rows,
                row_metadata=metadata,
            )
            overlay = getattr(self, "_v2_overlay_queued_edit_values", None)
            if callable(overlay):
                overlay(dialog=dialog)
        except Exception as exc:  # noqa: BLE001 - visible fail-closed authority state
            dialog.set_authority_unavailable(exc)

    def _v2_parent_full_row_context_menu(
        self,
        dialog: ParentFullRowDialog,
        row_id: str,
        col_key: str,
        global_pos,
    ) -> None:
        extra = self._v2_build_grid_context_extra_sections(
            row_id,
            col_key,
            grid=dialog.grid,
        )
        self._v2_show_standard_grid_context_menu(
            dialog.grid,
            row_id,
            col_key,
            global_pos,
            view_mode=ViewMode.FLOW,
            extra_sections=extra,
        )

    @staticmethod
    def _v2_cancel_parent_full_row(dialog: ParentFullRowDialog) -> None:
        dialog._source_data_generation = int(
            getattr(dialog, "_source_data_generation", 0)
        ) + 1
        dialog._source_data_request_identity = ()
        worker = getattr(dialog, "_source_data_worker", None)
        if worker is not None and worker.isRunning():
            worker.cancel()

    def _v2_parent_full_row_request_identity(
        self,
        dialog: ParentFullRowDialog,
        identity: SourceRowIdentity,
    ) -> tuple[object, ...]:
        current_user = getattr(self, "_current_user_id", None)
        current_user_id = str(current_user() or "") if callable(current_user) else ""
        session_reader = getattr(self, "_v2_scoped_cloud_session_id", None)
        session_id = str(session_reader() or "") if callable(session_reader) else ""
        return (
            id(dialog),
            current_user_id,
            str(self.__dict__.get("_v2_cloud_account_id") or ""),
            str(self.__dict__.get("_v2_cloud_org_id") or ""),
            identity.source_key,
            identity.record_key,
            int(self.__dict__.get("_v2_cloud_transport_epoch") or 0),
            session_id,
        )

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
                _ui_t('project_source_data.title'),
                _ui_t('project_source_data.missing_project_id.message'),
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
