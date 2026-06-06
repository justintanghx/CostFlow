"""方案甲 C7: 成本科目维度编辑 apply_cost_codes。

- 无需拆分行(L0): 单选改码原地; 多选 → 展开 流程行→1拆分项目行→N拆分科目行(平均分+标红)。
- 拆分项目行(L2): 单/多选 → 设本项目的拆分科目行集(本项目金额平均分+标红), 其它项目不变。
- 拆分科目行(L3): 单选改码 + 向父项目行聚合。
"""

from costflow.cost_code import CostCodeIndex
from costflow.project_map import Project, ProjectIndex
from costflow.schema import Record
from costflow.split_engine import SplitEngine


def _index():
    return ProjectIndex(
        [
            Project("S1", "924 Magnolia Dr", door_number="924", is_parent=True),
            Project("S2", "9 Oak Avenue", door_number="9", is_parent=True),
        ]
    )


def _rec(rid, addr, amount="100", **extra):
    raw = {"sw_project_addr": addr, "amount": amount}
    raw.update(extra)
    return Record(record_id=rid, excel_row=rid, raw=raw, effective=dict(raw))


def _leaves(rows):
    parents = {r.parent_row_id for r in rows if r.parent_row_id}
    return [r for r in rows if r.row_id not in parents]


def test_l0_multi_code_expands_to_nested():
    eng = SplitEngine(_index(), CostCodeIndex([]))
    rec = _rec(70, "924 Magnolia Dr", amount="200")
    eng.auto_split(rec)  # 1项目1(0)码 → 无需拆分行
    eng.apply_cost_codes("70-L1", ["A-01", "A-02"], record=rec)
    rows = eng.rows_by_record[70]
    assert [r.level for r in rows] == [1, 2, 3, 3]  # 流程行→1拆分项目行→2拆分科目行
    l2 = next(r for r in rows if r.level == 2)
    assert l2.recognized_project_id == "S1"  # 项目识别保留在拆分项目行
    leaves = _leaves(rows)
    assert {r.cost_code for r in leaves} == {"A-01", "A-02"}
    assert [r.split_amount for r in leaves] == [100.0, 100.0]  # 200 平均
    assert all(r.split_basis == "平均拆分" for r in leaves)
    assert all("amount_assumed_average" in r.warning_flags for r in leaves)


def test_l0_single_code_stays_l0():
    eng = SplitEngine(_index(), CostCodeIndex([]))
    rec = _rec(73, "924 Magnolia Dr", amount="100", sw_cost_code="A-01")
    eng.auto_split(rec)
    eng.apply_cost_codes("73-L1", ["B-02"], record=rec)
    rows = eng.rows_by_record[73]
    assert len(rows) == 1
    assert rows[0].level == 0
    assert rows[0].cost_code == "B-02"


def test_l2_multi_code_splits_that_project_only():
    eng = SplitEngine(_index(), CostCodeIndex([]))
    rec = _rec(71, "924 Magnolia Dr | 9 Oak Avenue", amount="200")
    eng.auto_split(rec)  # L1→L2(S1,100)→L3, L2(S2,100)→L3
    l2_s1 = next(
        r for r in eng.rows_by_record[71] if r.level == 2 and r.recognized_project_id == "S1"
    )
    eng.apply_cost_codes(l2_s1.row_id, ["A-01", "A-02"], record=rec)
    rows = eng.rows_by_record[71]
    s1 = next(r for r in rows if r.level == 2 and r.recognized_project_id == "S1")
    s2 = next(r for r in rows if r.level == 2 and r.recognized_project_id == "S2")
    s1_leaves = [r for r in rows if r.parent_row_id == s1.row_id]
    s2_leaves = [r for r in rows if r.parent_row_id == s2.row_id]
    # S1 项目下 2 条科目行(100 平均成 50/50), 标红; S2 分支不变(1 条 100)。
    assert {r.cost_code for r in s1_leaves} == {"A-01", "A-02"}
    assert sorted(r.split_amount for r in s1_leaves) == [50.0, 50.0]
    assert s1.split_amount == 100.0  # 项目行=Σ科目行(不变)
    assert all("amount_assumed_average" in r.warning_flags for r in s1_leaves)
    assert len(s2_leaves) == 1 and s2_leaves[0].split_amount == 100.0
    # 流程行总额不变。
    l1 = next(r for r in rows if r.level == 1)
    assert l1.split_amount == 200.0


def test_l3_single_code_updates_and_propagates():
    eng = SplitEngine(_index(), CostCodeIndex([]))
    rec = _rec(72, "924 Magnolia Dr", amount="100", sw_cost_code="A-01")
    eng.auto_split(rec)
    eng.apply_cost_codes("72-L1", ["A-01", "A-02"], record=rec)  # 先展开成嵌套
    target = next(r for r in eng.rows_by_record[72] if r.level == 3)
    eng.apply_cost_codes(target.row_id, ["B-99"], record=rec)
    rows = eng.rows_by_record[72]
    t = next(r for r in rows if r.row_id == target.row_id)
    assert t.cost_code == "B-99"
    parent = next(r for r in rows if r.row_id == t.parent_row_id)
    assert "B-99" in parent.cost_code  # 父拆分项目行成本码聚合跟随
