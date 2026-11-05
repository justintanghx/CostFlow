"""下载完成回填 downloads_index(owner 决策 A, 2026-06-17): AI 分析此行/打开文件夹永远取**最新一次**下载。

多地址也对: 同一 (record_id, link_hash) 覆盖成最新路径+时间, ``first_existing_path`` 取最新仍存在的那份。
"""

import os
import types

from costflow.db import DownloadsIndexDAO
from costflow.services.right_click_actions import SelectionContext, SelectionRow
from costflow.text_utils import build_task_dir


def _put(folder, name="invoice.pdf"):
    os.makedirs(folder, exist_ok=True)
    p = os.path.join(folder, name)
    with open(p, "w", encoding="utf-8") as f:
        f.write("x")
    return p


def _record_with_request_no(window):
    recs = list(getattr(window, "_costflow_records", []) or [])
    return next((r for r in recs if r.get("request_no")), None)


def _task(window, rec):
    legacy = window._record_to_legacy_dict(rec)
    try:
        legacy["save_mode"] = window.cmb_save_mode.currentData()
    except Exception:  # noqa: BLE001
        pass
    return legacy


def test_download_finish_records_into_index(loaded_window, tmp_path):
    window = loaded_window
    rec = _record_with_request_no(window)
    assert rec is not None, "fixture 应至少有一条带 request_no 的记录"
    base = str(tmp_path / "A")
    task = _task(window, rec)
    expected = _put(build_task_dir(base, task))
    window.worker = types.SimpleNamespace(task_data=[task], save_base_dir=base)
    window._v2_record_downloaded_files()
    window.worker = None
    assert DownloadsIndexDAO(window._costflow_db).first_existing_path(rec.record_id) == expected


def test_relocate_returns_latest_copy(loaded_window, tmp_path):
    """同一流程先下到 A、再下到 B(不同目录)→ 索引取最新的 B。"""
    window = loaded_window
    rec = _record_with_request_no(window)
    assert rec is not None
    di = DownloadsIndexDAO(window._costflow_db)

    base_a = str(tmp_path / "A")
    task_a = _task(window, rec)
    path_a = _put(build_task_dir(base_a, task_a))
    window.worker = types.SimpleNamespace(task_data=[task_a], save_base_dir=base_a)
    window._v2_record_downloaded_files()

    base_b = str(tmp_path / "B")
    task_b = _task(window, rec)
    path_b = _put(build_task_dir(base_b, task_b))
    window.worker = types.SimpleNamespace(task_data=[task_b], save_base_dir=base_b)
    window._v2_record_downloaded_files()
    window.worker = None

    assert os.path.isfile(path_a) and os.path.isfile(path_b)  # 两份都在
    assert di.first_existing_path(rec.record_id) == path_b  # 但取最新那份


def test_no_worker_is_noop(loaded_window):
    window = loaded_window
    window.worker = None
    window._v2_record_downloaded_files()  # 不崩即可


def test_cloud_selection_download_uses_only_verified_row_links(
    loaded_window,
    qapp,
    tmp_path,
    monkeypatch,
):
    import costflow.app.controllers.download_controller as controller
    from costflow.views.grid_columns import GridRow
    from tests.test_cloud_download_controls import prepare

    grid, _, _, _ = prepare(loaded_window, qapp, monkeypatch, tmp_path)

    class _Signal:
        def __init__(self):
            self.callbacks = []

        def connect(self, callback):
            self.callbacks.append(callback)

        def emit(self, *args):
            for callback in tuple(self.callbacks):
                callback(*args)

    class _Worker:
        def __init__(self, task_data, save_base_dir, show_browser=False):
            self.task_data = task_data
            self.save_base_dir = save_base_dir
            self.show_browser = show_browser
            self.require_login_signal = _Signal()
            self.log_msg = _Signal()
            self.finished = _Signal()
            for name in ("task_status", "file_count", "actual_count", "validation", "task_progress", "global_stats"):
                setattr(self, "update_" + name, _Signal())
            self.failed_tasks = 0
            self.started = False
            self.stopped = False

        def start(self):
            self.started = True

        def stop(self):
            self.stopped = True

        def isRunning(self):
            return self.started and not self.stopped

    monkeypatch.setattr(controller, "DownloadWorker", _Worker)
    monkeypatch.setattr(
        loaded_window,
        "_v2_record_downloaded_files",
        lambda: (_ for _ in ()).throw(
            AssertionError("cloud download must not write downloads_index")
        ),
    )
    messages = []
    monkeypatch.setattr(
        controller.QMessageBox,
        "information",
        staticmethod(lambda *_args: messages.append(str(_args[-1]))),
    )
    monkeypatch.setattr(
        controller.QMessageBox,
        "warning",
        staticmethod(lambda *_args: messages.append(str(_args[-1]))),
    )
    loaded_window.save_dir = str(tmp_path)
    loaded_window.download_active = False
    loaded_window.worker = None
    row = SelectionRow(
        row_id="cloud-ramp-1",
        record_id=-1,
        record_key="ramp:txn:one:line:one:occ:1",
        source_key="ramp",
        request_no="20260720",
        flow_url="https://app.ramp.com/details/receipt/one",
        attachment_count="2",
        values={"merchant_name": "Vendor", "cost_code": "01-100"},
    )
    duplicate_link = SelectionRow(
        row_id="cloud-ramp-2",
        record_id=-1,
        record_key="ramp:txn:one:line:two:occ:1",
        source_key="ramp",
        request_no="20260720",
        flow_url=row.flow_url,
        attachment_count="2",
        values={"merchant_name": "Vendor"},
    )
    context = SelectionContext(
        view_key="flow",
        cells=(),
        rows=(row, duplicate_link),
    )
    grid.set_rows([GridRow(row_id=item.row_id, record_id=item.record_id, level=0,
        record_key=item.record_key, source_key=item.source_key,
        cells={"flow_url": item.flow_url}, raw_cells={"row_kind": "detail"})
        for item in context.rows])
    loaded_window._v2_bind_download_scope(grid, loaded_window._v2_cloud_snapshot, complete=True)

    loaded_window._v2_download_authoritative_selection(context)

    worker = loaded_window.worker
    assert isinstance(worker, _Worker)
    assert worker.started is True
    assert worker.save_base_dir == str(tmp_path)
    assert len(worker.task_data) == 1
    assert worker.task_data[0]["record_key"] == row.record_key
    assert worker.task_data[0]["source_type"] == "Ramp"
    assert worker.task_data[0]["link"] == row.flow_url

    worker.task_data[0]["_download_complete"] = True
    worker.stopped = True
    worker.finished.emit()

    assert loaded_window.worker is None
    assert loaded_window.download_active is False
    from costflow.services.i18n import t

    assert t("ui.controller.download_controller.v2_on_authoritative_download_finished.message") in messages
