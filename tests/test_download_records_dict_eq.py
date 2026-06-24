"""修 #3 (卡顿根治·2026-06-24): `_v2_download_records_from_grid` 的 dict 查表 vs 线性扫描裁判测试。

owner 真库实测 check_ready 每筛选 2800ms (40k grid rows × 25k filtered_records 线性扫 = O(N²))。
改成 `_download_records_by_id.get(rid)` 后 ~30ms。**必须证明新旧两路径返回完全等价的 list**, 否则
就是引入回归 bug。

这测试用 monkeypatch 关掉/开启 `COSTFLOW_DOWNLOAD_DICT_LOOKUP` flag, 对比新旧两路径输出。
"""

from __future__ import annotations

import types

import pytest


def _stub_grid_with_record_ids(rids):
    """造一个最小 fake grid 暴露 grid_model().rows(), 每行只有 record_id + is_group=False。"""

    grid_rows = [
        types.SimpleNamespace(record_id=int(r), is_group=False) for r in rids
    ]

    class _Model:
        def rows(self):
            return list(grid_rows)

    class _Grid:
        def grid_model(self):
            return _Model()

    return _Grid()


@pytest.fixture()
def stub_window(loaded_window):
    """复用 loaded_window 但替换其 filtered_records + _v2_dyn_grid 用我们造的小数据集。

    返回 (window, total_records_size, expected_rids)。
    """
    window = loaded_window
    # 造 1000 个 records: id=0..999
    fake_records = [{"record_id": i, "amount": float(i)} for i in range(1000)]
    window.filtered_records = fake_records
    # 失效 dict 让 lazy-rebuild
    window._download_records_by_id = None
    # 网格行命中 record_id 中前 100 个 + 后 50 个 (一些不在 filtered_records 也得照常 fall-through)
    grid_rids = list(range(100)) + list(range(2000, 2050))  # 后 50 个 (>=1000) 在 filtered_records 里没有
    window._v2_dyn_grid = _stub_grid_with_record_ids(grid_rids)
    return window


def test_dict_vs_linear_same_output(stub_window, monkeypatch):
    """新路径 (dict.get) 和老路径 (next/linear) 对同一输入返回完全相等的 list (含顺序)。"""
    window = stub_window

    # 老路径: flag=0
    monkeypatch.setenv("COSTFLOW_DOWNLOAD_DICT_LOOKUP", "0")
    window._download_records_by_id = None  # 防止残留 dict 影响
    old_out = window._v2_download_records_from_grid()

    # 新路径: flag=1 (默认)
    monkeypatch.setenv("COSTFLOW_DOWNLOAD_DICT_LOOKUP", "1")
    window._download_records_by_id = None
    new_out = window._v2_download_records_from_grid()

    # 必须完全相等 (含顺序)
    assert len(old_out) == len(new_out), (
        f"old={len(old_out)} vs new={len(new_out)} — count mismatch"
    )
    for i, (a, b) in enumerate(zip(old_out, new_out)):
        # 比 record_id 即可 (record 对象本身在两条路径中都从同一 source 取)
        old_rid = a.get("record_id") if isinstance(a, dict) else getattr(a, "record_id", None)
        new_rid = b.get("record_id") if isinstance(b, dict) else getattr(b, "record_id", None)
        assert old_rid == new_rid, (
            f"row {i}: old rid={old_rid} vs new rid={new_rid}"
        )


def test_dict_lazy_rebuild_after_invalidation(stub_window, monkeypatch):
    """`_download_records_by_id` 被 apply_filters 失效后, 下次调用应 lazy 重建。"""
    monkeypatch.setenv("COSTFLOW_DOWNLOAD_DICT_LOOKUP", "1")
    window = stub_window

    # 第一次调用 → lazy 建 dict
    window._download_records_by_id = None
    _ = window._v2_download_records_from_grid()
    assert window._download_records_by_id is not None
    first_dict = window._download_records_by_id

    # 改 filtered_records + 显式失效 dict (模拟 apply_filters 路径)
    window.filtered_records = [{"record_id": 42, "amount": 4.2}]
    window._download_records_by_id = None
    _ = window._v2_download_records_from_grid()
    # 新 dict 必须有 record_id=42, 跟旧 dict 不是同一对象
    assert window._download_records_by_id is not first_dict
    assert 42 in window._download_records_by_id


def test_flag_off_uses_linear_scan(stub_window, monkeypatch):
    """flag=0 时应跑老路径 (next 线性扫), 不触碰 _download_records_by_id。"""
    monkeypatch.setenv("COSTFLOW_DOWNLOAD_DICT_LOOKUP", "0")
    window = stub_window
    window._download_records_by_id = None
    out = window._v2_download_records_from_grid()
    # 老路径不建 dict
    assert window._download_records_by_id is None
    # 仍能返回结果
    assert len(out) == 100  # grid 前 100 个 record_id 在 filtered_records 里命中
