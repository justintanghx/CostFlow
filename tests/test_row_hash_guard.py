"""H0 哈希统一地基 守卫 —— 业务列**代码派生**快照 + row_hash 规范哈希性质。

① 结构守卫(D2): 每张镜像表的 business_cols(机器派生)== 冻结快照。**新列冒出 → 本测红 → 人必须
   有意识地把它分类为「业务」(更新快照)或「元数据」(加进 mirror_write._NON_BUSINESS_*)** —— 机器枚举、
   人只维护小排除集, 杜绝"人穷举漏列"。
② row_hash 性质: 同内容同哈希(确定性·跨机一致) / 改任一列哈希变(绝不漏判→不静默丢) / 真数值 6200==6200.0
   (消类型差) / 数值型文本 '00'≠'0'(不强转判等) / None≠"" / 与 _val_eq 同类型语义对齐(H1 行为等价的基础)。
"""

from __future__ import annotations

import itertools

from costflow.db import open_db
from costflow.services import mirror_write
from costflow.services.sync_engine import MIRROR_ENTITIES

# 冻结快照: 各镜像表代码派生的业务列(排序)。新增/删除列会改变它 → 测试红 → 人工分类后更新此快照。
EXPECTED_BUSINESS_COLS = {
    "cloud_project_profile": [
        "adu_balcony_deck_area",
        "adu_exterior_wall_area",
        "adu_garage_area",
        "adu_living_area",
        "adu_porch_area",
        "adu_roof_area",
        "area_type",
        "construction_type",
        "cost_owner",
        "floor_count",
        "house_type",
        "is_deleted",
        "latest_progress",
        "main_balcony_deck_area",
        "main_exterior_wall_area",
        "main_floor_1_area",
        "main_floor_2_area",
        "main_floor_3_area",
        "main_garage_area",
        "main_living_area",
        "main_porch_area",
        "main_roof_area",
        "occupancy_group",
        "plot_area",
        "project_type",
        "raw_json",
        "show_in_cost_summary",
        "zone",
    ],
    "cloud_project_cost_overrides": [
        "default_value_at_edit",
        "is_deleted",
        "override_value",
        "raw_json",
        "reason",
    ],
    "cloud_cost_code_overrides": [
        "default_value_at_edit",
        "is_deleted",
        "override_value",
        "raw_json",
        "reason",
    ],
    "cloud_project_mapping": [
        "confidence",
        "flow_count",
        "is_deleted",
        "mapping_method",
        "mapping_state",
        "project_id",
        "raw_json",
        "split_amount_total",
    ],
    "cloud_project_master": [
        "is_deleted",
        "project_name",
        "project_number",
        "raw_json",
        "source",
    ],
    "cloud_vendor_master": [
        "is_deleted",
        "normalized_vendor_name",
        "raw_json",
        "scope_of_work",
        "source",
        "vendor_name",
        "vendor_number",
    ],
    "cloud_vendor_mapping": [
        "confidence",
        "is_deleted",
        "mapping_method",
        "mapping_state",
        "raw_json",
        "vendor_id",
        "vendor_name",
    ],
    "cloud_cost_code_dict": [
        "desc_zh",
        "description",
        "is_deleted",
        "level",
        "raw_json",
        "scope_en",
        "scope_zh",
        "sort_index",
        "source",
    ],
    "cloud_custom_cell_values": ["is_deleted", "raw_json", "value"],
    "cloud_contract_ledger": [
        "attachment_url",
        "award_status",
        "contract_amount",
        "contract_kind",
        "contract_name",
        "contract_no",
        "contract_plan_name",
        "contract_plan_no",
        "contract_status",
        "contract_type",
        "contracting_method",
        "download_url",
        "is_deleted",
        "payment_terms",
        "preview_url",
        "project_id",
        "raw_json",
        "remark",
        "signed_date",
        "vendor_id",
        "vendor_name",
    ],
    "cloud_contract_ledger_lines": [
        "contract_id",
        "is_deleted",
        "project_id",
        "raw_json",
        "scope_cost_code",
        "split_amount",
    ],

    "cloud_off_process_cost": [
        "amount",
        "cost_code",
        "cost_desc",
        "cost_item",
        "include_in_dynamic",
        "is_deleted",
        "pay_date",
        "payee",
        "project_id",
        "project_name",
        "raw_json",
        "vendor_id",
    ],
    "ai_cost_analysis": [
        "advice",
        "created_by",
        "is_deleted",
        "project_id",
        "raw_json",
        "record_id",
        "reported_total",
        "rows_json",
        "status",
        "warnings_json",
    ],
    "cloud_permission_rules": [
        "action",
        "effect",
        "is_deleted",
        "raw_json",
        "scope_type",
        "scope_value",
        "subject_id",
        "subject_type",
    ],
    "cloud_project_budget_versions": [
        "budget_amount",
        "column_label_map_json",
        "header_row_number",
        "imported_by",
        "is_current",
        "is_deleted",
        "original_columns_json",
        "raw_json",
        "recognized_json",
        "snapshot_json",
        "source_file_name",
        "source_sheet_name",
        "summary_row_index",
        "summary_row_manual",
    ],
    "cloud_project_budget_tabs": ["is_deleted", "tab_alias", "tab_order"],
    "cloud_budget_import_batches": [
        "column_match_json",
        "file_hash",
        "file_name",
        "header_row_number",
        "imported_by",
        "is_deleted",
        "project_match_json",
        "raw_json",
    ],
    "cloud_budget_rows": [
        "budget_amount",
        "description",
        "is_deleted",
        "item",
        "project_id",
        "quantity",
        "raw_json",
        "remark",
        "scope_cost_code",
        "unit",
        "unit_price",
    ],
    "cloud_cost_snapshots": [
        "author",
        "budget_version_id",
        "is_deleted",
        "label",
        "project_id",
        "raw_json",
        "snapshot_json",
        "total_budget",
        "total_dynamic",
    ],
    "cloud_report_versions": [
        "generated_at",
        "generated_by",
        "is_deleted",
        "period_key",
        "raw_json",
        "report_type",
        "scope_key",
        "scope_type",
    ],
    "cloud_contract_row_overrides": ["contract_ids_json", "is_deleted", "raw_json"],
    "cloud_custom_columns": [
        "created_by",
        "is_deleted",
        "is_fixed",
        "label",
        "order_index",
        "raw_json",
        "value_type",
    ],
    "cloud_user_column_preferences": ["is_deleted", "preferences_json", "raw_json"],
    "cloud_filter_synonyms": ["en", "is_deleted", "raw_json", "source", "weight", "zh"],
    "cloud_user_project_permissions": [
        "can_edit_contracts",
        "can_edit_mapping",
        "can_edit_profile",
        "can_generate_reports",
        "can_import_budget",
        "can_view",
        "is_deleted",
        "raw_json",
    ],
    "cloud_rescue_requests": [
        "is_deleted",
        "payload_json",
        "project_id",
        "project_name",
        "raw_json",
        "requested_at",
        "requester_label",
        "requester_user_id",
        "reviewed_at",
        "reviewed_by",
        "status",
        "summary_json",
    ],
    "split_rows": [
        "contract_allocation",
        "cost_code",
        "is_deleted",
        "level",
        "project_name",
        "recognized_cost_code",
        "recognized_cost_code_desc",
        "recognized_cost_code_state",
        "recognized_project_id",
        "recognized_project_name",
        "recognized_project_state",
        "sort_order",
        "split_amount",
        "split_basis",
        "warning_flags",
    ],
}


# ---- ① 结构守卫: business_cols 代码派生 == 冻结快照 -----------------------------
def test_business_cols_snapshot(tmp_path):
    """新列冒出/删列 → 本测红 → 人必须分类(更新快照或加进 _NON_BUSINESS_*)。机器枚举、人不穷举。"""
    db = open_db(str(tmp_path / "t.db"))
    mismatches = []
    for _et, m in MIRROR_ENTITIES.items():
        got = mirror_write.business_cols(db, m.table, m.key_cols)
        exp = EXPECTED_BUSINESS_COLS.get(m.table)
        if got != exp:
            mismatches.append(f"\n  {m.table}: 派生={got}\n            快照={exp}")
    db.close()
    assert not mismatches, (
        "镜像表业务列与冻结快照不一致(可能新增/删了列)。请把新列分类: 业务→更新本快照; "
        "元数据/控制标志→加进 mirror_write._NON_BUSINESS_COMMON 或 _NON_BUSINESS_PER_TABLE。"
        + "".join(mismatches)
    )


def test_business_cols_never_includes_metadata(tmp_path):
    """业务列绝不含同步元数据/分区键/导入凭证(否则同步元数据变也会被判内容变)。"""
    db = open_db(str(tmp_path / "t.db"))
    forbidden = set(mirror_write.META_COLS) | {"org_id", "source_file_hash", "import_batch_id"}
    for _et, m in MIRROR_ENTITIES.items():
        bc = set(mirror_write.business_cols(db, m.table, m.key_cols))
        assert not (bc & forbidden), f"{m.table} 业务列含禁列: {bc & forbidden}"
        assert not (bc & set(m.key_cols)), f"{m.table} 业务列不该含主键: {bc & set(m.key_cols)}"
    db.close()


def test_business_cols_includes_is_deleted(tmp_path):
    """is_deleted 是业务状态(活/删), 必在业务列内 —— 否则软删/复活不会让指纹变, 删除不经同步传播。"""
    db = open_db(str(tmp_path / "t.db"))
    for _et, m in MIRROR_ENTITIES.items():
        cols = set(db._table_columns(m.table))
        if "is_deleted" in cols:
            assert "is_deleted" in mirror_write.business_cols(db, m.table, m.key_cols), m.table
    db.close()


def test_contract_allocation_changes_split_business_hash(tmp_path):
    """Contract ownership is business content, even when the amount is unchanged."""
    db = open_db(str(tmp_path / "t.db"))
    try:
        columns = mirror_write.business_cols(db, "split_rows", ("row_id",))
        assert "contract_allocation" in columns
        before = dict.fromkeys(columns)
        before.update(split_amount=100, contract_allocation='{"contract_id":"c1"}')
        after = {**before, "contract_allocation": '{"contract_id":"c2"}'}
        assert mirror_write.row_hash(before) != mirror_write.row_hash(after)
    finally:
        db.close()


# ---- ② row_hash 性质 ----------------------------------------------------------
def test_row_hash_deterministic_and_key_order_independent():
    assert mirror_write.row_hash({"a": 1, "b": "x"}) == mirror_write.row_hash({"b": "x", "a": 1})
    assert mirror_write.row_hash({"a": 1}) == mirror_write.row_hash({"a": 1})  # 跨机/跨次确定


def test_row_hash_change_any_col_changes_hash():
    h0 = mirror_write.row_hash({"a": 1, "b": "x"})
    assert mirror_write.row_hash({"a": 2, "b": "x"}) != h0  # 改 a
    assert mirror_write.row_hash({"a": 1, "b": "y"}) != h0  # 改 b
    assert mirror_write.row_hash({"a": 1}) != h0  # 少列(删了 b)


def test_row_hash_numeric_normalized_text_exact():
    # 真数值 6200 == 6200.0(消 int/float 类型差假变)
    assert mirror_write.row_hash({"amt": 6200}) == mirror_write.row_hash({"amt": 6200.0})
    assert mirror_write.row_hash({"amt": 0}) == mirror_write.row_hash({"amt": 0.0})
    # 数值型文本绝不归一(否则静默丢): '00'≠'0'、'6200'≠'6200.0'
    assert mirror_write.row_hash({"c": "00"}) != mirror_write.row_hash({"c": "0"})
    assert mirror_write.row_hash({"c": "6200"}) != mirror_write.row_hash({"c": "6200.0"})
    # 真数值 vs 数值型文本(类型不同)→ 不同(row_hash 偏严, 只多写不漏判)
    assert mirror_write.row_hash({"x": 6200.0}) != mirror_write.row_hash({"x": "6200.0"})


def test_row_hash_none_vs_empty_distinct():
    assert mirror_write.row_hash({"a": None}) != mirror_write.row_hash({"a": ""})
    assert mirror_write.row_hash({"a": None}) == mirror_write.row_hash({"a": None})


def test_row_hash_matches_val_eq_within_same_type_class():
    """row_hash 相等 ⟺ 各列 _val_eq(限同类型: 都真数值 或 都非数值)。这是 H1 行为等价的基础。"""
    vals = [None, "", "0", "00", 0, 0.0, 6200, 6200.0, "6200", "x", True, False]
    for a, b in itertools.product(vals, repeat=2):
        a_num = isinstance(a, (int, float)) and not isinstance(a, bool)
        b_num = isinstance(b, (int, float)) and not isinstance(b, bool)
        if a_num != b_num:
            continue  # 跨类型(数值 vs 文本): row_hash 偏严, 允许与 _val_eq 不同(只多写不漏)
        eq = mirror_write._val_eq(a, b)
        same = mirror_write.row_hash({"k": a}) == mirror_write.row_hash({"k": b})
        assert same == eq, f"{a!r} vs {b!r}: row_hash same={same} 但 _val_eq={eq}"
