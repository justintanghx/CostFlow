from __future__ import annotations

import time

from PyQt6.QtCore import QEventLoop, QThread, QTimer
from PyQt6.QtWidgets import QWidget

from costflow.app.controllers.grid_interaction import GridInteractionMixin
from costflow.app.controllers.source_data import SourceDataMixin
from costflow.views.grid import GridRow
from costflow.views.source_data_dialog import ProjectSourceDataDialog, SourceRowDataDialog
from costflow.workers.source_data_read_worker import SourceDataReadWorker


class _Model:
    def __init__(self, rows):
        self._rows = rows

    def rows(self):
        return self._rows


class _Grid:
    def __init__(self, rows):
        self._model = _Model(rows)

    def grid_model(self):
        return self._model


class _Window(SourceDataMixin):
    def __init__(self) -> None:
        self.all_records = []
        self._costflow_split_engine = None


class _MenuWindow(GridInteractionMixin, SourceDataMixin):
    def __init__(self) -> None:
        self.opened = []

    def _v2_open_source_row_data(self, identity):
        self.opened.append(("row", identity.source_key, identity.record_key))

    def _v2_open_project_source_data(self, project_id):
        self.opened.append(("project", project_id))


def test_controller_builds_read_only_actions_from_cloud_row_identity() -> None:
    row = GridRow(
        row_id="flow-projection-speed-rk",
        record_id=1,
        level=0,
        cells={"request_no": "CF-1"},
        raw_cells={
            "source_key": "speed_lark",
            "record_key": "speed_lark:request:cf-1",
            "recognized_project_id": "p-1",
        },
    )
    window = _Window()

    actions = window._v2_source_data_menu_actions(_Grid([row]), row.row_id)

    assert [action.action_id for action in actions] == ["source_data.row", "source_data.project"]
    assert actions[0].enabled is True
    assert actions[1].enabled is True
    assert actions[0].identity.source_key == "speed_lark"
    assert actions[0].identity.record_key == "speed_lark:request:cf-1"
    assert actions[1].project_id == "p-1"


def test_controller_disables_project_action_when_row_has_no_exact_project(request) -> None:
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))


    row = GridRow(
        row_id="flow-projection-speed-rk",
        record_id=1,
        level=0,
        cells={},
        raw_cells={"source_key": "speed_lark", "record_key": "speed_lark:request:cf-1"},
    )

    try:
        set_language("en")
        actions = _Window()._v2_source_data_menu_actions(_Grid([row]), row.row_id)

        assert actions[0].enabled is True
        assert actions[1].enabled is False
        assert "project id" in actions[1].disabled_reason.casefold()

        set_language("zh")
        zh_actions = _Window()._v2_source_data_menu_actions(_Grid([row]), row.row_id)
        assert "项目 id" in zh_actions[1].disabled_reason.casefold()
    finally:
        set_language(previous_language)


def test_controller_never_recovers_missing_cloud_identity_from_local_runtime() -> None:
    row = GridRow(row_id="row-1", record_id=7, level=0, cells={}, raw_cells={})
    window = _Window()
    window.all_records = [type("Legacy", (), {"record_id": 7, "record_key": "ramp:legacy-local"})()]
    window._costflow_split_engine = type(
        "LegacySplit",
        (),
        {"all_rows": {"row-1": type("Split", (), {"recognized_project_id": "p-local"})()}},
    )()

    actions = window._v2_source_data_menu_actions(_Grid([row]), row.row_id)

    assert actions[0].enabled is False
    assert actions[1].enabled is False


def test_grid_context_menu_entries_open_the_exact_authoritative_row_and_project(request) -> None:
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("zh")

    row = GridRow(
        row_id="flow-projection-payment-rk",
        record_id=8,
        level=0,
        cells={},
        raw_cells={
            "source_key": "payment_lark",
            "record_key": "payment_lark:request:pay-8",
            "recognized_project_id": "project-8",
        },
    )
    window = _MenuWindow()

    actions = window._v2_source_data_context_actions(_Grid([row]), row.row_id)

    assert [label for label, _callback, _enabled, _action_id in actions] == [
        "查看该行源数据",
        "查看该项目源数据",
    ]
    assert [enabled for _label, _callback, enabled, _action_id in actions] == [True, True]
    actions[0][1]()
    actions[1][1]()
    assert window.opened == [
        ("row", "payment_lark", "payment_lark:request:pay-8"),
        ("project", "project-8"),
    ]


def test_grid_context_menu_disables_project_entry_without_exact_project_id() -> None:
    row = GridRow(
        row_id="flow-projection-ramp-rk",
        record_id=9,
        level=0,
        cells={},
        raw_cells={"source_key": "ramp", "record_key": "ramp:line:rk:occ:1"},
    )

    actions = _MenuWindow()._v2_source_data_context_actions(_Grid([row]), row.row_id)

    assert actions[0][2] is True
    assert actions[1][2] is False


def test_source_row_dialog_repaints_authoritative_payload(qapp, request) -> None:
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))


    set_language("zh")
    dialog = SourceRowDataDialog()
    dialog.set_payload(
        {
            "source_type": "ramp",
            "record_key": "ramp:line:a:occ:1",
            "raw_fields": {"Merchant Name": "A & B"},
            "canonical_fields": {"payee": "A & B", "amount": "9.50"},
            "provenance": {"source_batch_id": "batch-1", "logical_row": 2},
            "recognition": [{"project_id": "p-1", "cost_code": "03-100"}],
            "url": "https://example.test/a?x=1&y=2",
            "revision": 7,
            "content_hash": "a" * 64,
        }
    )

    rendered = [
        dialog.tree.topLevelItem(i).text(0) + dialog.tree.topLevelItem(i).text(1)
        for i in range(dialog.tree.topLevelItemCount())
    ]
    assert any("ramp" in value for value in rendered)
    assert dialog.tree.topLevelItemCount() >= 6
    assert dialog.status_label.text() == "已加载最新源数据"
    assert not any("revision" in value.casefold() or "content_hash" in value for value in rendered)
    try:
        set_language("en")
        dialog.retranslate()
        assert dialog.windowTitle() == "Source Row"
        assert dialog.status_label.text() == "Loaded current source row"
        assert dialog.tree.headerItem().text(0) == "Field"
        assert any(
            child.text(1) == "A & B"
            for index in range(dialog.tree.topLevelItemCount())
            for child in (
                dialog.tree.topLevelItem(index).child(child_index)
                for child_index in range(dialog.tree.topLevelItem(index).childCount())
            )
        )
    finally:
        set_language(previous_language)
        dialog.close()


def test_project_dialog_filters_sources_and_emits_keyset_page_request(qapp, request) -> None:
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))


    set_language("zh")
    dialog = ProjectSourceDataDialog(project_id="p-1")
    requests = []
    dialog.page_requested.connect(lambda cursor, sources: requests.append((cursor, sources)))
    dialog.source_filter.setCurrentIndex(3)  # Ramp
    dialog.request_first_page()
    dialog.set_page(
        {
            "rows": [
                {
                    "source_type": "ramp",
                    "record_key": "ramp:line:a:occ:1",
                    "canonical_fields": {"amount": "9.50", "payee": "Vendor"},
                    "url": "https://example.test/1",
                    "revision": 2,
                    "content_hash": "b" * 64,
                }
            ],
            "has_more": True,
            "next_cursor": "cursor-2",
            "projection_revision": 41,
        }
    )

    assert requests[-1] == ("", ("ramp",))
    assert dialog.table.rowCount() == 1
    assert dialog.table.columnCount() == 7
    assert "revision" not in dialog.status_label.text().casefold()
    assert dialog.next_button.isEnabled() is True
    dialog.next_button.click()
    assert requests[-1] == ("cursor-2", ("ramp",))
    try:
        set_language("en")
        dialog.retranslate()
        assert dialog.windowTitle() == "Project Source Data — p-1"
        assert dialog.status_label.text() == "Loading current project source data…"
        assert dialog.source_filter.currentData() == ("ramp",)
        assert dialog.source_filter.currentText() == "Ramp"
        assert dialog.table.horizontalHeaderItem(4).text() == "Payee"
        assert dialog.table.item(0, 4).text() == "Vendor"
    finally:
        set_language(previous_language)
        dialog.close()


def test_source_data_worker_is_cancellable_and_never_runs_on_ui_thread(qapp) -> None:
    called = []
    ui_thread = QThread.currentThread()
    worker = SourceDataReadWorker(
        load=lambda: called.append(QThread.currentThread()) or {"ok": True}
    )
    results = []
    worker.loaded.connect(results.append)
    loop = QEventLoop()
    worker.finished.connect(loop.quit)
    worker.start()
    QTimer.singleShot(3000, loop.quit)
    loop.exec()
    assert worker.wait(3000)
    deadline = time.monotonic() + 3
    while not results and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.005)

    assert len(called) == 1
    assert called[0] is not ui_thread
    assert results == [{"ok": True}]

    cancelled = SourceDataReadWorker(load=lambda: {"should": "not publish"})
    cancelled.cancel()
    cancelled_results = []
    cancelled.loaded.connect(cancelled_results.append)
    cancelled.start()
    cancelled.wait(3000)
    assert cancelled_results == []


def test_row_entry_opens_immediately_then_repaints_from_worker(qapp, request) -> None:
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("zh")

    payload = {
        "source_type": "speed_lark",
        "record_key": "speed_lark:request:cf-1",
        "raw_fields": {"Request No": "CF-1"},
        "canonical_fields": {"request_no": "CF-1"},
        "provenance": {"source_batch_id": "batch-1"},
        "recognition": [],
        "url": "",
        "revision": 1,
        "content_hash": "c" * 64,
    }

    class _Service:
        def read_row(self, **kwargs):
            assert kwargs == {
                "source_key": "speed_lark",
                "record_key": "speed_lark:request:cf-1",
            }
            return payload

    class _WidgetWindow(SourceDataMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.all_records = []
            self._costflow_split_engine = None

    window = _WidgetWindow()
    window._v2_source_data_read_service = lambda: _Service()
    dialog = window._v2_open_source_row_data(
        window._v2_source_data_menu_actions(
            _Grid(
                [
                    GridRow(
                        row_id="row-1",
                        record_id=1,
                        level=0,
                        cells={},
                        raw_cells={
                            "source_key": "speed_lark",
                            "record_key": "speed_lark:request:cf-1",
                        },
                    )
                ]
            ),
            "row-1",
        )[0].identity
    )
    assert dialog.isVisible() is True
    loop = QEventLoop()
    worker = window._v2_source_data_objects[-1]
    worker.finished.connect(loop.quit)
    QTimer.singleShot(3000, loop.quit)
    loop.exec()
    qapp.processEvents()

    assert dialog.status_label.text() == "已加载最新源数据"
    assert dialog.tree.topLevelItemCount() >= 6
    dialog.close()
