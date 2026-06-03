"""Phase 1A — flow-source columns are renamed to the 流程*/识别* model so the
source-derived columns are visually distinct from the user-editable recognized
columns. Guard the renamed labels against regressions."""

from costflow.views.grid_columns import COLUMNS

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
