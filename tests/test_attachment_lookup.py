"""_v2_attachment_path_for: AI 分析行取附件路径 —— 修 owner 报「明明下载了却说没下载」。

根因: 旧代码把 v2 ``Record`` 直接喂 ``build_task_dir``(它读 ``process_id``, 而 Record 只有
``request_no``)→ 文件夹名变 "Unknown … ID" 对不上 → 永远扫不到。修后用下载器**同款**
``record_to_legacy_dict``(process_id=request_no)复算同一文件夹, 再加按单号宽松兜底。
"""

import os

from costflow.text_utils import build_task_dir


def _put_file(folder, name="invoice.pdf"):
    os.makedirs(folder, exist_ok=True)
    p = os.path.join(folder, name)
    with open(p, "w", encoding="utf-8") as f:
        f.write("x")
    return p


def _a_record_with_request_no(window):
    recs = list(getattr(window, "_costflow_records", []) or [])
    return next((r for r in recs if r.get("request_no")), None)


def test_finds_attachment_via_legacy_folder(loaded_window, tmp_path):
    """文件放在下载器实际会用的文件夹 → 修复后能找到(旧代码因 process_id 缺失会 None)。"""
    window = loaded_window
    rec = _a_record_with_request_no(window)
    assert rec is not None, "fixture 应至少有一条带 request_no 的记录"
    save_dir = str(tmp_path / "downloads")
    os.makedirs(save_dir)
    window.save_dir = save_dir
    legacy = window._record_to_legacy_dict(rec)
    try:
        legacy["save_mode"] = window.cmb_save_mode.currentData()
    except Exception:  # noqa: BLE001
        pass
    expected = _put_file(build_task_dir(save_dir, legacy))
    assert window._v2_attachment_path_for(rec, None) == expected


def test_broad_fallback_matches_request_no_in_subfolder(loaded_window, tmp_path):
    """子文件夹命名有出入但含单号 → 宽松兜底仍能命中。"""
    window = loaded_window
    rec = _a_record_with_request_no(window)
    assert rec is not None
    save_dir = str(tmp_path / "dl2")
    os.makedirs(save_dir)
    window.save_dir = save_dir
    token = str(rec.get("request_no"))
    expected = _put_file(os.path.join(save_dir, f"prefix-{token}-suffix"), "receipt.png")
    assert window._v2_attachment_path_for(rec, None) == expected


def test_none_when_no_save_dir(loaded_window):
    window = loaded_window
    window.save_dir = ""
    rec = _a_record_with_request_no(window) or next(
        iter(getattr(window, "_costflow_records", []) or []), None
    )
    if rec is not None:
        assert window._v2_attachment_path_for(rec, None) is None


def test_open_row_folder_opens_attachment_dir(loaded_window, tmp_path, monkeypatch):
    """「打开下载文件夹」修复: v2 record_id 是哈希不是 all_records 下标(旧码恒静默 return → 点了没反应)。
    修后按 id 取记录 + 复用找附件逻辑 → 打开文件所在目录。"""
    import subprocess

    window = loaded_window
    rec = _a_record_with_request_no(window)
    assert rec is not None
    base = str(tmp_path / "dl")
    os.makedirs(base)
    window.save_dir = base
    legacy = window._record_to_legacy_dict(rec)
    try:
        legacy["save_mode"] = window.cmb_save_mode.currentData()
    except Exception:  # noqa: BLE001
        pass
    folder = build_task_dir(base, legacy)
    _put_file(folder)
    opened = []
    monkeypatch.setattr(os, "startfile", lambda p: opened.append(p), raising=False)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: opened.append(a[0]), raising=False)
    window._v2_open_row_folder(rec.record_id)
    assert opened, "应调用系统命令打开文件夹"
    # Windows 走 os.startfile(folder) → 捕获到的是字符串; Linux/macOS 走
    # subprocess.Popen(["xdg-open", folder]) → 捕获到的是参数列表, 末位才是文件夹。
    captured = opened[0]
    actual = captured[-1] if isinstance(captured, (list, tuple)) else captured
    assert actual == folder
