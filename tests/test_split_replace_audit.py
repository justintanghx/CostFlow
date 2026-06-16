"""审计补全(owner 2026-06-16): AI「编辑拆分弹窗→应用(替换)」记成可读的一笔(删哪几行→换成哪几行),
而非糊成不可读的 "ai_reconcile_split" 单元格改动。谁点谁负责(记登录用户)。"""

from __future__ import annotations

from types import SimpleNamespace

from costflow.db import ChangeLogDAO


def test_split_replace_logged_readably(main_window):
    mw = main_window
    deleted = [
        SimpleNamespace(
            project_name="项目A", cost_code="01-00-0000", split_amount=100.0, is_user_modified=True
        ),
        SimpleNamespace(
            project_name="项目A", cost_code="02-00-0000", split_amount=50.0, is_user_modified=False
        ),
    ]
    new_rows = [("pidA", "项目A", "01-00-0000", 150.0)]
    mw._v2_log_split_replace(7, deleted, new_rows)

    data = ChangeLogDAO(mw._costflow_db).list_global(kind="data")
    repl = [r for r in data if r["entity_type"] == "split_row" and r["field_key"] == "替换拆分"]
    assert len(repl) == 1
    e = repl[0]
    # 删的具体行(逐行 + 手动改过的标 ⚠), 换成的行。
    assert "01-00-0000" in e["old_value"]
    assert "⚠手动" in e["old_value"]
    assert "02-00-0000" in e["old_value"]
    assert "150" in e["new_value"]
    assert e["created_by"]  # 谁点谁负责


def test_ai_reconcile_split_action_not_mirrored_as_cell(main_window):
    """ai_reconcile_split 已进结构性 denylist → _v2_log_adjustment 不再糊成单元格审计记录。"""
    mw = main_window
    mw._v2_log_adjustment(
        record_id=7,
        row_id="7-L1",
        column_key="ai_reconcile_split",
        original_value="",
        old_value="3行",
        new_value="2行",
        action="ai_reconcile_split",
    )
    data = ChangeLogDAO(mw._costflow_db).list_global(kind="data")
    assert not [
        r for r in data if r["entity_type"] == "cell" and r["field_key"] == "ai_reconcile_split"
    ]
