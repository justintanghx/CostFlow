"""② 识别供应商名称可编辑 + 显示规则 (主库名 / 原名 / 空收款单位)。"""

from __future__ import annotations


def _select(window, projects):
    window._v2_project_filter.set_confirmed_names(projects, emit=False)
    window._v2_apply_filters(immediate=True)


def _row(window, row_id):
    for r in window._v2_dyn_grid.grid_model().rows():
        if r.row_id == row_id:
            return r
    return None


def test_recognized_vendor_edit_resolves_or_keeps_literal(loaded_window, sample_projects):
    from costflow.project_map import Vendor, VendorIndex

    window = loaded_window
    window._costflow_vendors = VendorIndex([Vendor(vendor_id="V1", name="Acme Co")])
    _select(window, sample_projects)
    target = next(
        r for r in window._v2_dyn_grid.grid_model().rows() if getattr(r, "record_id", -1) >= 0
    )
    rec = window._record_by_id(target.record_id)

    # 改成标准供应商 → 冻结 id + 主库名, state=user。
    window._v2_on_cell_edited(target.row_id, "recognized_vendor_name", "", "Acme Co")
    derived = rec.derived or {}
    assert derived.get("recognized_vendor_id") == "V1"
    assert derived.get("recognized_vendor_name") == "Acme Co"
    assert derived.get("recognized_vendor_state") == "user"
    main = _row(window, target.row_id)
    assert main is not None and main.cells.get("recognized_vendor_name") == "Acme Co"

    # 改成标准库里没有的名字 → 存字面名(id 空), 仍 state=user。
    window._v2_on_cell_edited(target.row_id, "recognized_vendor_name", "Acme Co", "Random LLC")
    derived = rec.derived or {}
    assert derived.get("recognized_vendor_id") == ""
    assert derived.get("recognized_vendor_name") == "Random LLC"
    assert _row(window, target.row_id).cells.get("recognized_vendor_name") == "Random LLC"


def test_recognized_vendor_empty_shows_label(loaded_window, sample_projects):
    from costflow.constants import EMPTY_VENDOR_BUCKET_ID
    from costflow.services.i18n import t

    window = loaded_window
    _select(window, sample_projects)
    target = next(
        r for r in window._v2_dyn_grid.grid_model().rows() if getattr(r, "record_id", -1) >= 0
    )
    rec = window._record_by_id(target.record_id)
    # 收款单位为空 + 无识别 → 显示「空收款单位」。
    rec.effective["payee"] = ""
    rec.derived = {}
    # 本测试直接改内存 rec(绕过会 bump data_gen 的编辑/识别路径)→ 显式清 C1 每视角缓存,
    # 模拟真实改动后的重建(真实路径靠 data_gen/内容指纹自动失效, 见 test_grid_rows_cache)。
    window._v2_grid_rows_cache = {}
    window._v2_refresh_all_views()
    main = _row(window, target.row_id)
    assert main is not None
    assert main.cells.get("recognized_vendor_name") == t("bucket.vendor.empty")
    assert main.raw_cells.get("recognized_vendor_bucket_id") == EMPTY_VENDOR_BUCKET_ID


def test_recognized_vendor_unmatched_shows_original_payee(loaded_window, sample_projects):
    window = loaded_window
    _select(window, sample_projects)
    target = next(
        r for r in window._v2_dyn_grid.grid_model().rows() if getattr(r, "record_id", -1) >= 0
    )
    rec = window._record_by_id(target.record_id)
    rec.effective["payee"] = "Some Raw Payee"
    rec.derived = {}  # 无识别结果(未匹配)
    window._v2_grid_rows_cache = {}  # 直接改内存 rec → 显式清 C1 缓存模拟真实改动后的重建(同上)
    window._v2_refresh_all_views()
    # 找不到标准供应商 → 显示原收款单位名。
    assert _row(window, target.row_id).cells.get("recognized_vendor_name") == "Some Raw Payee"
