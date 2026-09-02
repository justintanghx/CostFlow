"""Phase 1A — flow-source columns are renamed to the 流程*/识别* model so the
source-derived columns are visually distinct from the user-editable recognized
columns. Guard the renamed labels against regressions."""

from costflow.views.grid_columns import (
    COLUMNS,
    ViewMode,
    column_title_for_language,
    visible_columns,
)

LABEL_BY_KEY = {c.key: c.label for c in COLUMNS}


def test_flow_source_columns_use_new_labels():
    assert LABEL_BY_KEY["sw_cost_code"] == "流程Cost Code"
    assert LABEL_BY_KEY["payer"] == "流程付款单位"
    assert LABEL_BY_KEY["payee"] == "流程收款单位"
    assert LABEL_BY_KEY["project_name"] == "流程项目名称"
    assert LABEL_BY_KEY["split_amount"] == "识别拆分金额"


def test_old_flow_labels_are_gone():
    flow_labels = {
        LABEL_BY_KEY[k] for k in ("sw_cost_code", "payer", "payee", "project_name", "split_amount")
    }
    # These were the pre-rename labels on the flow payment columns.
    assert "动态成本Cost Code" not in flow_labels
    assert "项目名称" not in flow_labels


def test_contract_ledger_uses_supplier_terminology_for_recognized_name() -> None:
    assert LABEL_BY_KEY["led_recognized_vendor"] == "识别供应商名称"
    assert (
        column_title_for_language(
            "led_recognized_vendor",
            LABEL_BY_KEY["led_recognized_vendor"],
            "en",
        )
        == "Recognized Supplier Name"
    )
    from costflow.views.grid_columns import COLUMN_BY_KEY

    recognized = COLUMN_BY_KEY["led_recognized_vendor"]
    assert recognized.editable is True
    assert recognized.dropdown == "vendors"


def test_recognized_supplier_terminology_is_uniform_in_visible_ui() -> None:
    from costflow.services.i18n import t_for_language
    from costflow.views.ai_cost_batch_dialog import AICostBatchSelectDialog

    assert LABEL_BY_KEY["recognized_vendor_name"] == "识别供应商名称"
    assert (
        column_title_for_language(
            "recognized_vendor_name",
            LABEL_BY_KEY["recognized_vendor_name"],
            "en",
        )
        == "Recognized Supplier Name"
    )
    assert AICostBatchSelectDialog._HEADERS[3] == "识别供应商名称"
    assert "识别供应商名称" in t_for_language(
        "dlg.ai_cost.flow.recognized_payee", "zh", ""
    )
    assert "Recognized Supplier Name" in t_for_language(
        "dlg.ai_cost.flow.recognized_payee", "en", ""
    )
    assert "识别供应商名称" in t_for_language(
        "grid.tooltip.vendor.empty", "zh", ""
    )


def test_cost_code_dictionary_system_headers_render_in_both_languages() -> None:
    columns = visible_columns(ViewMode.COST_CODE_DICT)

    assert [column_title_for_language(column.key, column.label, "zh") for column in columns] == [
        "科目代码",
        "英文描述",
        "中文描述",
        "英文范围说明",
        "范围",
    ]
    assert [column_title_for_language(column.key, column.label, "en") for column in columns] == [
        "Cost Code",
        "Description",
        "Description (CN)",
        "Explanation of Scope",
        "Scope",
    ]


def test_legacy_record_table_system_headers_have_explicit_bilingual_keys(qapp) -> None:
    from PyQt6.QtCore import Qt

    from costflow.services.i18n import (
        current_language,
        set_language,
        t_for_language,
    )
    from costflow.views.app_widgets import RecordTableModel

    for key, chinese_label in RecordTableModel.COLUMNS:
        translation_key = f"record_table.column.{key}"
        assert t_for_language(translation_key, "zh", chinese_label) == chinese_label
        english_label = t_for_language(translation_key, "en", chinese_label)
        assert not any("\u4e00" <= char <= "\u9fff" for char in english_label), (
            key,
            english_label,
        )

    model = RecordTableModel()
    model.set_records([{"display_type": "公司业务值"}])
    original = current_language()
    try:
        set_language("zh")
        chinese_header = model.headerData(
            0,
            Qt.Orientation.Horizontal,
            Qt.ItemDataRole.DisplayRole,
        )
        set_language("en")
        model.retranslate()
        english_header = model.headerData(
            0,
            Qt.Orientation.Horizontal,
            Qt.ItemDataRole.DisplayRole,
        )
        business_value = model.data(model.index(0, 0), Qt.ItemDataRole.DisplayRole)
    finally:
        set_language(original)

    assert chinese_header == "类型"
    assert english_header == "Type"
    assert business_value == "公司业务值"


def test_semantic_grid_tooltip_rerenders_without_rebuilding_rows(qapp) -> None:
    from PyQt6.QtCore import Qt

    from costflow.services.i18n import current_language, set_language
    from costflow.views.grid import GridModel
    from costflow.views.grid_columns import GridRow

    row = GridRow(row_id="draft", record_id=-1, level=0)
    row.tooltips["project_info_project_id"] = {
        "message_key": "grid.tooltip.project_info.create",
        "params": {},
    }
    model = GridModel()
    model.set_state(rows=[row], mode=ViewMode.PROJECT_INFO)
    column = next(
        index
        for index, item in enumerate(model.columns())
        if item.key == "project_info_project_id"
    )
    index = model.index(0, column)

    original = current_language()
    try:
        set_language("zh")
        chinese = model.data(index, Qt.ItemDataRole.ToolTipRole)
        set_language("en")
        english = model.data(index, Qt.ItemDataRole.ToolTipRole)
    finally:
        set_language(original)

    assert "项目编号" in chinese
    assert "project number" in english
    assert chinese != english
