"""#18(owner 2026-06-18): 项目信息视角增加 预算/动态/已发生/待发生 4 列(成本汇总同口径)。"""

from __future__ import annotations

from costflow.db import open_db
from costflow.views.grid_columns import ViewMode, visible_columns
from costflow.views.presenter import _fmt_amount, build_project_info_rows

_COST_KEYS = {
    "project_info_budget_amount",
    "project_info_incurred_cost",
    "project_info_unincurred_cost",
    "project_info_dynamic_cost",
}


def _seed_project(db, pid="P1", name="Proj One"):
    db.execute(
        "INSERT INTO cloud_project_master(org_id, project_id, project_name, created_at, updated_at) "
        "VALUES('local', ?, ?, '1', '1')",
        (pid, name),
    )


def test_cost_columns_registered_in_project_info():
    keys = {getattr(c, "key", "") for c in visible_columns(ViewMode.PROJECT_INFO)}
    assert _COST_KEYS <= keys


def test_build_project_info_rows_populates_cost_from_param(tmp_path):
    # 复刻 899 数字: 预算 284606 / 已发生 174052 / 待发生 110554 / 动态 284606。
    db = open_db(str(tmp_path / "t.db"))
    _seed_project(db)
    cbp = {
        "P1": {
            "budget": 284606.0,
            "incurred": 174052.0,
            "unincurred": 110554.0,
            "dynamic": 284606.0,
        }
    }
    rows = build_project_info_rows(db, cost_by_project=cbp)
    r = next(r for r in rows if r.raw_cells.get("project_id") == "P1")
    assert r.cells["project_info_budget_amount"] == _fmt_amount(284606.0)
    assert r.cells["project_info_incurred_cost"] == _fmt_amount(174052.0)
    assert r.cells["project_info_unincurred_cost"] == _fmt_amount(110554.0)
    assert r.cells["project_info_dynamic_cost"] == _fmt_amount(284606.0)
    db.close()


def test_build_project_info_rows_self_computes_cost_totals(tmp_path):
    # 不传 cost_by_project → 自行按成本汇总口径算(无预算/无流程 → 0)。验证自算路径不崩、4 列就位。
    db = open_db(str(tmp_path / "t.db"))
    _seed_project(db)
    rows = build_project_info_rows(db)
    r = next(r for r in rows if r.raw_cells.get("project_id") == "P1")
    for key in _COST_KEYS:
        assert key in r.cells  # 4 列都已填(无数据 → 0/空, 但单元格存在)
    db.close()
