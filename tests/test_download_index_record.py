"""下载完成回填 downloads_index(owner 决策 A, 2026-06-17): AI 分析此行/打开文件夹永远取**最新一次**下载。

多地址也对: 同一 (record_id, link_hash) 覆盖成最新路径+时间, ``first_existing_path`` 取最新仍存在的那份。
"""

import os
import types

from costflow.db import DownloadsIndexDAO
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
