"""动态成本大改造复核: 科目视角(cost_code)预算工作簿接线回归(需求4)。

复核发现主刷新路径(grid_controller._v2_refresh_grid 的通用 build_rows)漏传
project_budgets_by_code —— 原计算块被误放进 is_cost_summary 分支且门控成
`view==cost_code`(永假, 死代码), 致科目视角预算列在实际 app 里恒空。修复=抽出
_v2_project_budgets_for_records 共享助手, 主路径与 cost_summary 回退路径都接它。
本测试守住该助手的视角门控、项目集合去重/跳空、loader 接线, 防回归。
"""

from types import SimpleNamespace

from costflow.views.grid_columns import ViewMode


class _Eng:
    def __init__(self, mapping):
        self.rows_by_record = mapping


def _win(view_mode, engine, loader):
    from costflow.app.main_window import MainWindow

    w = MainWindow.__new__(MainWindow)
    w._v2_view_mode = view_mode
    w._costflow_split_engine = engine
    w._v2_load_project_budgets_by_code = loader
    return w


def test_non_cost_code_view_returns_empty_and_skips_loader():
    called = []
    eng = _Eng({1: [SimpleNamespace(recognized_project_id="P1")]})
    w = _win(ViewMode.FLOW, eng, lambda pids: called.append(pids) or {"x": 1})
    assert w._v2_project_budgets_for_records([SimpleNamespace(record_id=1)]) == {}
    assert called == []  # 非科目视角根本不取工作簿预算


def test_cost_code_view_collects_pids_and_loads():
    seen = {}

    def loader(pids):
        seen["pids"] = set(pids)
        return {"04-02-0010": [{"amount": 100}]}

    eng = _Eng(
        {
            1: [
                SimpleNamespace(recognized_project_id="P1"),
                SimpleNamespace(recognized_project_id="P2"),
            ],
            2: [
                SimpleNamespace(recognized_project_id="P1"),  # 去重
                SimpleNamespace(recognized_project_id=""),  # 跳过空
            ],
        }
    )
    w = _win(ViewMode.COST_CODE, eng, loader)
    out = w._v2_project_budgets_for_records(
        [SimpleNamespace(record_id=1), SimpleNamespace(record_id=2)]
    )
    assert seen["pids"] == {"P1", "P2"}
    assert out == {"04-02-0010": [{"amount": 100}]}


def test_cost_code_view_uses_hidden_project_uid_not_display_number():
    seen = {}

    def loader(pids):
        seen["pids"] = set(pids)
        return {"04-02-0010": [{"amount": 100}]}

    eng = _Eng(
        {
            1: [
                SimpleNamespace(
                    recognized_project_id="project-uid",
                    project_id="S0999",
                    project_number="S0999",
                )
            ]
        }
    )
    w = _win(ViewMode.COST_CODE, eng, loader)
    out = w._v2_project_budgets_for_records([SimpleNamespace(record_id=1)])
    assert seen["pids"] == {"project-uid"}
    assert "S0999" not in seen["pids"]
    assert out == {"04-02-0010": [{"amount": 100}]}


def test_fee_category_view_also_collects_pids_and_loads():
    """条19(费用类别预算空): 费用类别视角与科目视角同口径接工作簿预算 —— helper 必须**也**
    放行 fee_category(原 test 只覆盖 cost_code/flow, 漏了 fee_category → 易回归成空预算)。"""
    seen = {}

    def loader(pids):
        seen["pids"] = set(pids)
        return {"06-11-0010": [{"budget": "400"}]}

    eng = _Eng({1: [SimpleNamespace(recognized_project_id="S1")]})
    w = _win(ViewMode.FEE_CATEGORY, eng, loader)
    out = w._v2_project_budgets_for_records([SimpleNamespace(record_id=1)])
    assert seen["pids"] == {"S1"}
    assert out == {"06-11-0010": [{"budget": "400"}]}


def test_cost_code_view_no_pids_returns_empty():
    called = []
    eng = _Eng({1: [SimpleNamespace(recognized_project_id="")]})
    w = _win(ViewMode.COST_CODE, eng, lambda pids: called.append(pids) or {"x": 1})
    assert w._v2_project_budgets_for_records([SimpleNamespace(record_id=1)]) == {}
    assert called == []  # 无项目 → 不调用 loader


def test_cost_code_view_loader_failure_is_swallowed():
    def boom(pids):
        raise RuntimeError("workbook missing")

    eng = _Eng({1: [SimpleNamespace(recognized_project_id="P1")]})
    w = _win(ViewMode.COST_CODE, eng, boom)
    # loader 抛错不应中断渲染, 返回 {} 兜底。
    assert w._v2_project_budgets_for_records([SimpleNamespace(record_id=1)]) == {}


def test_cost_code_view_skips_hidden_leaves_for_pids():
    """大改造III(owner 2026-06-13, 850 预算虚高 bug): 一条流程的拆分行常跨多个项目;
    项目筛选叶子级隐藏别项目子行后, 预算项目集**只含可见(在册)叶子的项目** —— 否则别项目
    预算 bleed 进来(850/S0198 视角冒出 S0054 的 01-00-0000=22,180.90, 合计虚高近 10 倍)。"""
    seen = {}

    def loader(pids):
        seen["pids"] = set(pids)
        return {"01-00-0000": [{"budget": 12266.04}]}

    eng = _Eng(
        {
            1: [
                SimpleNamespace(row_id="r1", recognized_project_id="S0198"),  # 可见(在册)
                SimpleNamespace(row_id="r2", recognized_project_id="S0054"),  # 别项目, 已隐藏
            ]
        }
    )
    w = _win(ViewMode.COST_CODE, eng, loader)
    out = w._v2_project_budgets_for_records(
        [SimpleNamespace(record_id=1)], hide_split_row_ids={"r2"}
    )
    assert seen["pids"] == {"S0198"}  # 别项目 S0054 不再 bleed
    assert out == {"01-00-0000": [{"budget": 12266.04}]}


def test_cost_code_view_no_hide_includes_all_pids():
    """无项目筛选(hide 空)时行为不变: 该 record 全部子行的项目都进(全量视角应含全部预算)。"""
    seen = {}
    eng = _Eng(
        {
            1: [
                SimpleNamespace(row_id="r1", recognized_project_id="S0198"),
                SimpleNamespace(row_id="r2", recognized_project_id="S0054"),
            ]
        }
    )
    w = _win(ViewMode.COST_CODE, eng, lambda pids: seen.update(pids=set(pids)) or {})
    w._v2_project_budgets_for_records([SimpleNamespace(record_id=1)])
    assert seen["pids"] == {"S0198", "S0054"}


def test_contract_inscope_excludes_hidden_leaves():
    """大改造III(owner 2026-06-13, 850 合同金额虚高 bug): 合同「在册项目集」只含可见叶子
    的项目 —— 隐藏别项目子行后不再把别项目(S0054)的合同台账聚进 850(850 自身无合同台账
    却显示 3212 万的根因)。验证 _v2_build_contracts_by_row 把 hide 后的项目集喂给 scoped。"""
    from costflow.app.main_window import MainWindow

    w = MainWindow.__new__(MainWindow)
    w._costflow_db = object()  # 非 None, 走 records 分支
    eng = _Eng(
        {
            1: [
                SimpleNamespace(row_id="r1", recognized_project_name="850 Villa Ave"),
                SimpleNamespace(row_id="r2", recognized_project_name="61 Irving Ave"),
            ]
        }
    )
    result = SimpleNamespace(
        contracts_by_row={},
        ambiguous_row_ids=set(),
        contract_names_by_code={},
        incurred_by_code={},
        incurred_by_project_code={},
        names_by_project_code={},
    )
    w._v2_compute_contract_match = lambda engine: result
    captured = {}

    def fake_scoped(res, inscope):
        captured["inscope"] = set(inscope)
        # owner 2026-06-24 科目合同列改造后 _v2_scoped_contract_maps 返回 3 元组
        # (names_by_code, amount_by_code, dicts_by_code), 调用方按 3 个解包。
        return {}, {}, {}

    w._v2_scoped_contract_maps = fake_scoped
    w._v2_build_contracts_by_row(eng, [SimpleNamespace(record_id=1)], hide_split_row_ids={"r2"})
    assert captured["inscope"] == {"850 villa ave"}  # 别项目 61 irving 不在册


def test_contract_scope_distinguishes_verified_empty_from_explicit_global():
    from costflow.app.main_window import MainWindow

    w = MainWindow.__new__(MainWindow)
    result = SimpleNamespace(
        contract_names_by_code={"01-10-0000": ["Global Contract"]},
        incurred_by_code={"01-10-0000": 125.0},
        incurred_by_project_code={("project one", "01-10-0000"): 125.0},
        names_by_project_code={("project one", "01-10-0000"): ["Global Contract"]},
        dicts_by_project_code={
            ("project one", "01-10-0000"): [
                {"contract_id": "contract-1", "contract_name": "Global Contract"}
            ]
        },
    )

    assert w._v2_scoped_contract_maps(result, set()) == ({}, {}, {})
    names, amounts, contracts = w._v2_scoped_contract_maps(result, None)
    assert names == result.contract_names_by_code
    assert amounts == result.incurred_by_code
    assert contracts == {
        "01-10-0000": [
            {"contract_id": "contract-1", "contract_name": "Global Contract"}
        ]
    }
