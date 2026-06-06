"""#2 项目筛选改为「识别项目名称」叶子级过滤。

owner 口径：项目筛选取值来自「识别项目名称」列；选项目 X → 只显示识别项目名称=X 的
叶子行(无需拆分行 level0 / 二级行 level2)；选「(未识别/空)」→ 只显示识别为空的叶子行。
一级汇总行(level1)在"部分子行被筛掉"时也隐藏(否则汇总额与所显示子行对不上)。
不违反"金额对得上": 每条显示的叶子行金额不变, 项目桶合计=其叶子行之和。
"""

from collections import namedtuple

from costflow.services.project_filter_logic import compute_leaf_hide_ids

Row = namedtuple("Row", "row_id record_id level parent_row_id")


def _rows():
    # 一条流程: L1 汇总 + 三个 L2 叶子(A/A/未识别)。
    return [
        Row("9-L1", 9, 1, None),
        Row("9-L2-0", 9, 2, "9-L1"),  # 识别=A
        Row("9-L2-1", 9, 2, "9-L1"),  # 识别=A
        Row("9-L2-2", 9, 2, "9-L1"),  # 识别=未识别
    ]


_NAME = {"9-L2-0": "A", "9-L2-1": "A", "9-L2-2": "(未识别/空)"}


def _name_is(target):
    def keep(r):
        return _NAME.get(r.row_id, "") == target

    return keep


def test_filter_to_project_A_hides_unrecognized_leaf_and_aggregate():
    hide = compute_leaf_hide_ids(_rows(), _name_is("A"))  # 选了项目 A
    # 未识别叶子被隐藏; 因为部分子行被筛掉, L1 汇总行也隐藏。
    assert hide == {"9-L2-2", "9-L1"}


def test_filter_to_unrecognized_shows_only_unrecognized_leaf():
    hide = compute_leaf_hide_ids(_rows(), _name_is("(未识别/空)"))  # 选了"未识别/空"
    # 只留未识别叶子; 两个已识别叶子 + L1 汇总都隐藏。
    assert hide == {"9-L2-0", "9-L2-1", "9-L1"}


def test_fully_matched_flow_keeps_aggregate():
    hide = compute_leaf_hide_ids(_rows(), lambda r: True)  # 全选 → 全部保留
    assert hide == set()  # 没有子行被筛掉 → L1 汇总保留, 金额对得上


def test_l3_grandchildren_follow_hidden_l2():
    rows = [
        Row("5-L1", 5, 1, None),
        Row("5-L2-0", 5, 2, "5-L1"),  # 识别=A (保留)
        Row("5-L2-1", 5, 2, "5-L1"),  # 识别=B (筛掉)
        Row("5-L3-1-0", 5, 3, "5-L2-1"),  # B 的孙行 → 跟随隐藏
    ]
    hide = compute_leaf_hide_ids(rows, lambda r: r.row_id == "5-L2-0")
    assert hide == {"5-L2-1", "5-L3-1-0", "5-L1"}


def test_unsplit_l0_row():
    rows = [Row("7-L1", 7, 0, None)]  # 无需拆分行(level 0)
    assert compute_leaf_hide_ids(rows, lambda r: True) == set()
    assert compute_leaf_hide_ids(rows, lambda r: False) == {"7-L1"}


def test_compute_project_hide_ids_by_recognition(loaded_window):
    """端到端: 项目筛选按「识别项目名称」叶子级隐藏 (含未识别桶)。"""
    from costflow.project_map import Project, ProjectIndex
    from costflow.split_engine import SplitRow

    window = loaded_window
    window._costflow_projects = ProjectIndex([Project(project_id="P1", name="Alpha")])
    eng = window._costflow_split_engine
    rid = 999999
    rows = [
        SplitRow(
            row_id="999999-L1",
            record_id=rid,
            parent_row_id=None,
            level=1,
            sort_order=0,
            project_name="Alpha | Zzz",
        ),
        SplitRow(
            row_id="999999-L2-0",
            record_id=rid,
            parent_row_id="999999-L1",
            level=2,
            sort_order=1,
            project_name="Alpha",
            recognized_project_id="P1",
        ),
        SplitRow(
            row_id="999999-L2-1",
            record_id=rid,
            parent_row_id="999999-L1",
            level=2,
            sort_order=2,
            project_name="Zzz Unknown Place",
            recognized_project_id="",
        ),
    ]
    eng.rows_by_record[rid] = rows
    for r in rows:
        eng.all_rows[r.row_id] = r

    class _Rec:
        record_id = rid

    rec = _Rec()

    # 选「无法与标准项目名称对应」→ 只留该未匹配叶子(有名未匹配); 已识别叶子 + 一级汇总隐藏。
    window._v2_project_filter.set_confirmed_names(["无法与标准项目名称对应"], emit=False)
    assert window._v2_compute_project_hide_ids([rec]) == {"999999-L2-0", "999999-L1"}

    # 选「Alpha」→ 只留已识别叶子; 未识别叶子 + 一级汇总隐藏。
    window._v2_project_filter.set_confirmed_names(["Alpha"], emit=False)
    assert window._v2_compute_project_hide_ids([rec]) == {"999999-L2-1", "999999-L1"}


def test_nested_l3_leaf_climbs_to_parent_l2_recognition(loaded_window):
    """方案甲: 取数叶子=拆分科目行(L3, 无项目识别); 项目筛选爬到父拆分项目行(L2)取识别。"""
    from costflow.project_map import Project, ProjectIndex
    from costflow.split_engine import SplitRow

    window = loaded_window
    window._costflow_projects = ProjectIndex([Project(project_id="P1", name="Alpha")])
    eng = window._costflow_split_engine
    rid = 888888
    rows = [
        SplitRow("888888-L1", rid, None, 1, 0, project_name="Alpha | Zzz"),
        SplitRow(
            "888888-L2-0", rid, "888888-L1", 2, 1, project_name="Alpha", recognized_project_id="P1"
        ),
        SplitRow("888888-L3-0-0", rid, "888888-L2-0", 3, 2, project_name="Alpha", cost_code="01"),
        SplitRow("888888-L2-1", rid, "888888-L1", 2, 3, project_name="Zzz Unknown Place"),
        SplitRow(
            "888888-L3-1-0",
            rid,
            "888888-L2-1",
            3,
            4,
            project_name="Zzz Unknown Place",
            cost_code="02",
        ),
    ]
    eng.rows_by_record[rid] = rows
    for r in rows:
        eng.all_rows[r.row_id] = r

    class _Rec:
        record_id = rid

    rec = _Rec()
    # 选 Alpha → 只留 Alpha 分支(拆分项目行L2-0 + 其拆分科目行L3); Zzz 分支 + 流程行隐藏。
    window._v2_project_filter.set_confirmed_names(["Alpha"], emit=False)
    assert window._v2_compute_project_hide_ids([rec]) == {
        "888888-L3-1-0",
        "888888-L2-1",
        "888888-L1",
    }


def test_project_bucket_empty_vs_unmatched_vs_recognized(loaded_window):
    """① 归桶: 已识别→标准名; 名空→空项目名称; 有名未匹配→无法与标准项目名称对应。"""
    from costflow.project_map import Project, ProjectIndex, ProjectResolver

    window = loaded_window
    window._costflow_projects = ProjectIndex([Project(project_id="P1", name="Alpha")])
    resolver = window._v2_project_resolver() or ProjectResolver(window._costflow_projects)
    nbid = window._v2_recognition_name_by_id()

    def bucket(rid, raw):
        return window._v2_project_bucket(
            recognized_id=rid,
            recognized_snapshot="",
            raw_name=raw,
            resolver=resolver,
            name_by_id=nbid,
        )

    assert bucket("P1", "anything") == "Alpha"  # 已识别 → 主数据现名
    assert bucket("", "   ") == "空项目名称"  # 名为空
    assert bucket("", "Nowhere Rd") == "无法与标准项目名称对应"  # 有名但解析不到
