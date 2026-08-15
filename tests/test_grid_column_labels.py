"""Phase 1A — flow-source columns are renamed to the 流程*/识别* model so the
source-derived columns are visually distinct from the user-editable recognized
columns. Guard the renamed labels against regressions."""

from costflow.services.i18n import label_for_language
from costflow.views.grid_columns import COLUMNS, ViewMode, visible_columns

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


def test_cost_code_dictionary_system_headers_render_in_both_languages() -> None:
    labels = [column.label for column in visible_columns(ViewMode.COST_CODE_DICT)]

    assert [label_for_language(value, "zh") for value in labels] == [
        "科目代码",
        "英文描述",
        "中文描述",
        "英文范围说明",
        "范围",
    ]
    assert [label_for_language(value, "en") for value in labels] == [
        "Cost Code",
        "Description",
        "Description (CN)",
        "Explanation of Scope",
        "Scope",
    ]
