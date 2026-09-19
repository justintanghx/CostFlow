"""Bug① 列筛选递进(cascading) —— 像 Excel/WPS：先筛 A 列，再开 B 列筛选菜单时，
B 的候选值只来自"已通过 A 列筛选"的行。否则用户会勾到当前视图里根本不存在的值，
两个筛选一 AND 就全空了。

cascading_rows(rows, filters, col_key) = 应用"除 col_key 自己以外"的所有列筛选后的行，
供 col_key 的筛选菜单收集候选值/颜色。
"""

from costflow.services.grid_amounts import business_amount_identity
from costflow.services.grid_filter_sort import (
    apply_cost_code_filter_scope,
    apply_header_state_to_hierarchy,
    apply_header_state_to_rows,
    cascading_rows,
    derive_cost_code_filter_scope,
    retain_row_ancestors,
)
from costflow.views.excel_header_menu import HeaderFilterSpec
from costflow.views.grid import GridRow
from costflow.views.grid_columns import GridColumn, ViewMode


def _rows():
    return [
        GridRow(
            row_id="1",
            record_id=1,
            level=2,
            cells={"recognized_project_name": "甲", "project_name": "P"},
            cell_backgrounds={"recognized_project_name": "#FFF59D"},
        ),
        GridRow(
            row_id="2",
            record_id=2,
            level=2,
            cells={"recognized_project_name": "乙", "project_name": "Q"},
            cell_backgrounds={"recognized_project_name": "#FFF59D"},
        ),
        GridRow(
            row_id="3",
            record_id=3,
            level=2,
            cells={"recognized_project_name": "丙", "project_name": "R"},
            cell_backgrounds={"recognized_project_name": ""},  # 无色
        ),
    ]


_COLS = {"recognized_project_name", "project_name"}


def test_identity_selection_retains_ancestors_without_depth_times_full_scan():
    class CountedRow(GridRow):
        identity_reads = 0

        def __getattribute__(self, name):
            if name == "row_id":
                CountedRow.identity_reads += 1
            return super().__getattribute__(name)

    rows = [
        CountedRow(row_id=str(index), record_id=index, level=0,
                   parent_row_key=str(index - 1) if 0 < index < 32 else "")
        for index in range(40_000)
    ]
    rows[-1].parent_row_key = "31"
    CountedRow.identity_reads = 0
    selected = retain_row_ancestors(rows, ["39999"])
    assert CountedRow.identity_reads <= 3 * len(rows)
    assert [row.row_id for row in selected] == [*(str(i) for i in range(32)), "39999"]
    assert all(selected[i] is rows[i] for i in range(32))
    assert selected[-1] is rows[-1]


def test_identity_selection_handles_missing_and_cyclic_parents_without_reordering():
    rows = [
        GridRow(row_id="a", record_id=1, level=0, parent_row_key="b"),
        GridRow(row_id="b", record_id=2, level=0, parent_row_key="a"),
        GridRow(row_id="c", record_id=3, level=0, parent_row_key="missing"),
    ]
    assert retain_row_ancestors(rows, ["b", "unknown"]) == rows[:2]
    assert retain_row_ancestors(rows, ["c"]) == rows[2:]
    assert retain_row_ancestors(rows, []) == []


def test_cascading_rows_excludes_own_column_filter():
    rows = _rows()
    # 先按颜色筛 识别项目名称（只留黄色 #FFF59D）→ 命中 row 1、2。
    filters = {
        "recognized_project_name": HeaderFilterSpec(
            column_key="recognized_project_name", selected_colors={"#FFF59D"}
        )
    }
    # 打开 project_name 的筛选菜单：候选行 = 通过"颜色筛"后的行（递进）= 1、2，不含 3。
    cand = cascading_rows(rows, filters, "project_name", column_keys=_COLS)
    assert {r.row_id for r in cand} == {"1", "2"}
    # 即候选值只有 P、Q（不会出现 R）——用户勾了就一定筛得出，不会全空。
    vals = {r.cells["project_name"] for r in cand}
    assert vals == {"P", "Q"}


def test_cascading_rows_for_self_column_ignores_its_own_filter():
    rows = _rows()
    # 打开 识别项目名称 自己的菜单时，要忽略它自己的筛选，显示全部候选色/值。
    filters = {
        "recognized_project_name": HeaderFilterSpec(
            column_key="recognized_project_name", selected_colors={"#FFF59D"}
        )
    }
    cand = cascading_rows(rows, filters, "recognized_project_name", column_keys=_COLS)
    assert {r.row_id for r in cand} == {"1", "2", "3"}


def test_combined_filters_after_cascading_are_not_empty():
    rows = _rows()
    # 颜色筛(黄) + 在候选(P/Q)里勾 P → AND 后应留下 row 1，而不是全空。
    filters = {
        "recognized_project_name": HeaderFilterSpec(
            column_key="recognized_project_name", selected_colors={"#FFF59D"}
        ),
        "project_name": HeaderFilterSpec(column_key="project_name", selected_values={"P"}),
    }
    out = apply_header_state_to_rows(rows, filters, {}, column_keys=_COLS)
    assert [r.row_id for r in out] == ["1"]


def test_grid_hierarchy_filter_keeps_ancestors_and_recomputes_visible_leaf_amounts(
    loaded_window,
):
    window = loaded_window
    columns = [
        GridColumn("vendor", "Vendor", "g"),
        GridColumn("split_amount", "Split amount", "g", is_amount=True),
    ]
    rows = [
        GridRow(
            row_id="l1",
            record_id=-1,
            level=0,
            is_group=True,
            cells={"vendor": "", "split_amount": "100.00"},
            raw_cells={"row_kind": "header", "split_amount": 100.0},
            cost_code_level=1,
        ),
        GridRow(
            row_id="l2",
            record_id=-1,
            level=0,
            is_group=True,
            cells={"vendor": "", "split_amount": "100.00"},
            raw_cells={"row_kind": "header", "split_amount": 100.0},
            cost_code_level=2,
            parent_row_key="l1",
        ),
        GridRow(
            row_id="leaf-a",
            record_id=1,
            level=3,
            cells={"vendor": "A", "split_amount": "40.00"},
            raw_cells={"row_kind": "detail", "split_amount": 40.0},
            parent_row_key="l2",
        ),
        GridRow(
            row_id="leaf-b",
            record_id=2,
            level=3,
            cells={"vendor": "B", "split_amount": "60.00"},
            raw_cells={"row_kind": "detail", "split_amount": 60.0},
            parent_row_key="l2",
        ),
    ]
    window._v2_view_mode = ViewMode.COST_CODE
    window._v2_dyn_grid.apply_state(
        rows=rows,
        matrix_columns=columns,
        mode=ViewMode.COST_CODE,
    )
    window._v2_grid_header_filters = {
        "vendor": HeaderFilterSpec(column_key="vendor", selected_values={"A"})
    }

    filtered = window._v2_apply_header_filters_to_rows(rows)

    assert [row.row_id for row in filtered] == ["l1", "l2", "leaf-a"]
    assert filtered[0].raw_cells["split_amount"] == 40.0
    assert filtered[0].cells["split_amount"] == "40.00"
    assert filtered[1].raw_cells["split_amount"] == 40.0
    assert filtered[1].cells["split_amount"] == "40.00"
    assert filtered[2] is rows[2]
    assert filtered[0] is not rows[0] and filtered[1] is not rows[1]
    assert rows[0].raw_cells["split_amount"] == rows[1].raw_cells["split_amount"] == 100.0


def test_hierarchy_sort_never_moves_a_leaf_above_its_ancestors():
    rows = [
        GridRow(
            row_id="l1",
            record_id=-1,
            level=0,
            is_group=True,
            cells={"vendor": ""},
            raw_cells={"row_kind": "header"},
        ),
        GridRow(
            row_id="l2",
            record_id=-1,
            level=0,
            is_group=True,
            cells={"vendor": ""},
            raw_cells={"row_kind": "header"},
            parent_row_key="l1",
        ),
        GridRow(
            row_id="leaf-b",
            record_id=2,
            level=3,
            cells={"vendor": "B"},
            raw_cells={"row_kind": "detail"},
            parent_row_key="l2",
        ),
        GridRow(
            row_id="leaf-a",
            record_id=1,
            level=3,
            cells={"vendor": "A"},
            raw_cells={"row_kind": "detail"},
            parent_row_key="l2",
        ),
    ]

    sorted_rows = apply_header_state_to_hierarchy(
        rows,
        {},
        {"vendor": "asc"},
        column_keys={"vendor"},
    )

    assert [row.row_id for row in sorted_rows] == [
        "l1",
        "l2",
        "leaf-a",
        "leaf-b",
    ]


def test_business_amount_identity_is_shared_for_flow_and_split_aliases():
    flow_a = GridRow(
        row_id="flow-a",
        record_id=1,
        level=3,
        source_key="speed_lark",
        record_key="record-1",
    )
    flow_b = GridRow(
        row_id="flow-b",
        record_id=1,
        level=3,
        raw_cells={"source_key": "speed_lark", "record_key": "record-1"},
    )
    split_a = GridRow(
        row_id="split-a",
        record_id=1,
        level=3,
        raw_cells={"_canonical_row_id": "leaf-1"},
    )
    split_b = GridRow(
        row_id="split-b",
        record_id=1,
        level=3,
        source_row_id="leaf-1",
    )

    assert business_amount_identity(flow_a, "flow_amount") == (
        "flow_amount",
        "flow",
        "speed_lark",
        "record-1",
    )
    assert business_amount_identity(flow_b, "flow_amount") == business_amount_identity(
        flow_a,
        "flow_amount",
    )
    assert business_amount_identity(split_a, "split_amount") == (
        "split_amount",
        "leaf",
        "leaf-1",
    )
    assert business_amount_identity(split_b, "split_amount") == business_amount_identity(
        split_a,
        "split_amount",
    )


def test_hierarchy_aggregation_walks_each_leaf_parent_chain_once():
    class _CountingRow:
        parent_reads = 0

        def __init__(self, row_id, *, parent_row_key="", is_group=False, amount=0):
            self.row_id = row_id
            self.record_id = -1 if is_group else 1
            self.level = 0 if is_group else 3
            self.is_group = is_group
            self._parent_row_key = parent_row_key
            self.cells = {"vendor": row_id, "split_amount": f"{amount:.2f}"}
            self.raw_cells = {"split_amount": amount}
            self.source_key = ""
            self.record_key = ""
            self.source_row_id = row_id
            self.shared_columns = set()
            self.merge_group = ""

        @property
        def parent_row_key(self):
            type(self).parent_reads += 1
            return self._parent_row_key

    rows = []
    group_count = 100
    leaves_per_group = 10
    for group_index in range(group_count):
        group_id = f"group-{group_index}"
        rows.append(_CountingRow(group_id, is_group=True))
        rows.extend(
            _CountingRow(
                f"leaf-{group_index}-{leaf_index}",
                parent_row_key=group_id,
                amount=1,
            )
            for leaf_index in range(leaves_per_group)
        )

    projected = apply_header_state_to_hierarchy(
        rows,
        {},
        {"vendor": "asc"},
        column_keys={"vendor", "split_amount"},
        aggregate_keys={"split_amount"},
    )

    assert len(projected) == group_count * (leaves_per_group + 1)
    groups = [row for row in projected if row.is_group]
    assert all(row.raw_cells["split_amount"] == 10.0 for row in groups)
    # A group-by-leaf descendant scan performs >100,000 parent reads here.
    # One parent-chain walk plus hierarchy ordering stays comfortably linear.
    assert _CountingRow.parent_reads < 10_000


def test_cost_code_filter_does_not_treat_shared_subject_values_as_leaf_contributions():
    amount_keys = (
        "subject_dynamic_cost",
        "subject_incurred_dynamic_cost",
        "subject_unincurred_dynamic_cost",
        "subject_budget_overrun",
        "subject_budget_surplus",
    )

    def group(row_id, parent="", values=None):
        values = values or {}
        return GridRow(
            row_id=row_id,
            record_id=-1,
            level=0,
            is_group=True,
            parent_row_key=parent,
            cells={key: f"{value:.2f}" for key, value in values.items()},
            raw_cells=dict(values),
        )

    def detail(row_id, parent, vendor, merge_group, values):
        return GridRow(
            row_id=row_id,
            record_id=1,
            level=3,
            parent_row_key=parent,
            merge_group=merge_group,
            shared_columns=set(amount_keys),
            cells={
                "vendor": vendor,
                **{key: f"{value:.2f}" for key, value in values.items()},
            },
            raw_cells=dict(values),
        )

    all_values = {
        "subject_dynamic_cost": 15_000,
        "subject_incurred_dynamic_cost": 11_000,
        "subject_unincurred_dynamic_cost": 4_000,
        "subject_budget_overrun": 800,
        "subject_budget_surplus": 500,
    }
    visible_values = {
        "subject_dynamic_cost": 4_300,
        "subject_incurred_dynamic_cost": 3_000,
        "subject_unincurred_dynamic_cost": 1_300,
        "subject_budget_overrun": 300,
        "subject_budget_surplus": 0,
    }
    hidden_values = {
        key: all_values[key] - visible_values[key] for key in amount_keys
    }
    rows = [
        group("l1", values=all_values),
        group("l2", "l1", all_values),
        group("l3-a", "l2", visible_values),
        detail("leaf-a", "l3-a", "A", "code-a", visible_values),
        group("l3-b", "l2", hidden_values),
        detail("leaf-b", "l3-b", "B", "code-b", hidden_values),
    ]

    filtered = apply_header_state_to_hierarchy(
        rows,
        {"vendor": HeaderFilterSpec(column_key="vendor", selected_values={"A"})},
        {},
        column_keys={"vendor", *amount_keys},
        aggregate_keys=amount_keys,
    )

    by_id = {row.row_id: row for row in filtered}
    assert list(by_id) == ["l1", "l2", "l3-a", "leaf-a"]
    # subject_* cells are a code-group authority copied into detail rows for
    # merged display; they are not per-flow contributions.  Even though the
    # generic caller supplies every amount column, this service must not add
    # those copied values or fabricate a filtered financial formula.
    assert {key: by_id["l1"].raw_cells[key] for key in amount_keys} == {
        key: float(value) for key, value in all_values.items()
    }
    assert {key: by_id["l2"].raw_cells[key] for key in amount_keys} == {
        key: float(value) for key, value in all_values.items()
    }
    assert {key: by_id["l3-a"].raw_cells[key] for key in amount_keys} == {
        key: float(value) for key, value in visible_values.items()
    }


def _subject_header(
    row_id: str,
    code: str,
    level: int,
    *,
    parent: str = "",
    budget: float = 0.0,
) -> GridRow:
    own = {"bg_amount": budget, "subject_contract_amount": budget / 2}
    if level == 1:
        own.update(
            {
                "subject_unincurred_dynamic_cost": 25.0,
                "subject_budget_overrun": 5.0,
                "subject_budget_surplus": 0.0,
            }
        )
    return GridRow(
        row_id=row_id,
        record_id=-1,
        level=level,
        is_group=True,
        parent_row_key=parent,
        cost_code_level=level,
        cells={"cc_code": code, "cc_desc_zh": f"desc-{code}"},
        raw_cells={
            "row_kind": "header",
            "scope_cost_code_key": code,
            "scope_cost_code": code,
        },
        footer_own=own,
    )


def _subject_filter_rows() -> list[GridRow]:
    return [
        _subject_header("l1-a", "01-00-0000", 1, budget=10.0),
        _subject_header("l2-a", "01-10-0000", 2, parent="l1-a", budget=20.0),
        _subject_header("l3-a", "01-10-0010", 3, parent="l2-a", budget=30.0),
        GridRow(
            row_id="leaf-a",
            record_id=1,
            level=4,
            parent_row_key="l3-a",
            cost_code_level=4,
            cells={"cc_code": "01-10-0010", "vendor": "A"},
            raw_cells={"row_kind": "detail", "split_amount": 30.0},
            source_key="speed",
            record_key="record-a",
            source_row_id="split-a",
        ),
        _subject_header("l1-b", "02-00-0000", 1, budget=40.0),
        _subject_header("l2-b", "02-10-0000", 2, parent="l1-b", budget=50.0),
        GridRow(
            row_id="leaf-b",
            record_id=2,
            level=4,
            parent_row_key="l2-b",
            cost_code_level=4,
            cells={"cc_code": "02-10-0000", "vendor": "B"},
            raw_cells={"row_kind": "detail", "split_amount": 50.0},
            source_key="speed",
            record_key="record-b",
            source_row_id="split-b",
        ),
    ]


def test_subject_filter_selecting_l2_keeps_complete_subtree_and_context_ancestor():
    rows = _subject_filter_rows()
    scope = derive_cost_code_filter_scope(
        rows,
        {
            "cc_code": HeaderFilterSpec(
                column_key="cc_code", selected_values={"01-10-0000"}
            )
        },
    )

    assert scope.kind == "cost_code_subset"
    assert scope.selected_root_ids == ("l2-a",)
    assert scope.owner_row_ids == ("l2-a", "l3-a")
    assert not scope.all_roots_l1
    projected = apply_cost_code_filter_scope(rows, scope)
    assert [row.row_id for row in projected] == ["l1-a", "l2-a", "l3-a", "leaf-a"]


def test_subject_filter_normalizes_selected_parent_and_child_to_one_l1_root():
    rows = _subject_filter_rows()
    scope = derive_cost_code_filter_scope(
        rows,
        {
            "cc_code": HeaderFilterSpec(
                column_key="cc_code",
                selected_values={"01-00-0000", "01-10-0000"},
            )
        },
    )

    assert scope.selected_root_ids == ("l1-a",)
    assert scope.owner_row_ids == ("l1-a", "l2-a", "l3-a")
    assert scope.all_roots_l1


def test_subject_filter_selecting_two_l1_roots_excludes_every_other_subject_tree():
    rows = [
        *_subject_filter_rows(),
        _subject_header("l1-c", "03-00-0000", 1, budget=60.0),
        _subject_header("l2-c", "03-10-0000", 2, parent="l1-c", budget=70.0),
        GridRow(
            row_id="leaf-c",
            record_id=3,
            level=4,
            parent_row_key="l2-c",
            cost_code_level=4,
            cells={"cc_code": "03-10-0000", "vendor": "C"},
            raw_cells={"row_kind": "detail", "split_amount": 70.0},
            source_key="speed",
            record_key="record-c",
            source_row_id="split-c",
        ),
    ]
    scope = derive_cost_code_filter_scope(
        rows,
        {
            "cc_code": HeaderFilterSpec(
                column_key="cc_code",
                selected_values={"01-00-0000", "02-00-0000"},
            )
        },
    )

    projected = apply_cost_code_filter_scope(rows, scope)
    projected_ids = {row.row_id for row in projected}
    assert scope.selected_root_ids == ("l1-a", "l1-b")
    assert {"l1-a", "l2-a", "l3-a", "leaf-a", "l1-b", "l2-b", "leaf-b"} == (
        projected_ids
    )
    assert projected_ids.isdisjoint({"l1-c", "l2-c", "leaf-c"})


def test_subject_filter_mixed_with_flow_condition_is_flow_subset():
    scope = derive_cost_code_filter_scope(
        _subject_filter_rows(),
        {
            "cc_code": HeaderFilterSpec(
                column_key="cc_code", selected_values={"01-10-0000"}
            )
        },
        external_filter_active=True,
    )

    assert scope.kind == "flow_subset"
    assert scope.selected_root_ids == ()
    assert scope.owner_row_ids == ()
def test_large_hierarchy_filter_retains_leaf_objects(record_property, loaded_window, qapp, monkeypatch):
    import time

    from PyQt6.QtCore import QEvent, QObject

    group = GridRow(row_id="group", record_id=-1, level=0, is_group=True,
                    cells={"split_amount": "original"}, raw_cells={"split_amount": -1})
    leaves = [GridRow(row_id=f"leaf-{i}", record_id=i, level=3, parent_row_key="group",
                      cells={"vendor": "A", "split_amount": "1.25"},
                      raw_cells={"split_amount": 1.25}, source_key="source", record_key=str(i))
              for i in range(40000)]
    began = time.perf_counter()
    selected = apply_header_state_to_hierarchy([group, *leaves],
        {"vendor": HeaderFilterSpec(column_key="vendor", selected_values={"A"})}, {},
        column_keys={"vendor", "split_amount"}, aggregate_keys={"split_amount"})
    record_property("hierarchy_filter_40000_ms", (time.perf_counter() - began) * 1000)
    assert len(selected) == 40001
    assert selected[0] is not group
    assert selected[0].raw_cells["split_amount"] == 50000.0
    assert group.raw_cells["split_amount"] == -1
    assert all(actual is source for actual, source in zip(selected[1:], leaves, strict=True))

    window = loaded_window
    rows = [group, *leaves]
    window._v2_view_mode = ViewMode.COST_CODE
    window._v2_dyn_grid.apply_state(rows=rows, mode=ViewMode.COST_CODE, matrix_columns=[
        GridColumn("vendor", "Vendor", "g"),
        GridColumn("split_amount", "Split amount", "g", is_amount=True)])
    window._v2_base_grid_rows = rows
    window._v2_grid_header_filters = {
        "vendor": HeaderFilterSpec(column_key="vendor", selected_values={"A"})}
    window.show()
    qapp.processEvents()

    class PaintObserver(QObject):
        paints = 0

        def eventFilter(self, watched, event):  # noqa: N802 - Qt virtual
            if event.type() == QEvent.Type.Paint:
                self.paints += 1
            return False

    observer = PaintObserver(window._v2_dyn_grid)
    viewport = window._v2_dyn_grid.viewport()
    viewport.installEventFilter(observer)
    from costflow.views import presenter

    phases = {}

    def measure(owner, name):
        original = getattr(owner, name)

        def measured(*args, **kwargs):
            started = time.perf_counter()
            try:
                return original(*args, **kwargs)
            finally:
                phases[name] = phases.get(name, 0) + (time.perf_counter() - started) * 1000

        monkeypatch.setattr(owner, name, measured)

    measure(window, "_v2_apply_header_filters_to_rows")
    measure(window._v2_dyn_grid, "set_rows")
    measure(window._v2_dyn_grid, "set_footer_row")
    measure(presenter, "build_footer_row")
    measure(window, "update_data_stats")
    began = time.perf_counter()
    window._v2_apply_header_filters()
    applied = time.perf_counter()
    viewport.repaint()
    qapp.processEvents()
    record_property("hierarchy_filter_entry_to_paint_40000_ms", (time.perf_counter() - began) * 1000)
    record_property("hierarchy_filter_controller_40000_ms", (applied - began) * 1000)
    for name, elapsed in phases.items():
        record_property("hierarchy_filter_phase_" + name + "_ms", elapsed)
    assert observer.paints > 0
    displayed = window._v2_dyn_grid.grid_model().rows()
    assert len(displayed) == 40001
    assert displayed[0].raw_cells["split_amount"] == 50000.0
    assert all(actual is source for actual, source in zip(displayed[1:], leaves, strict=True))
    assert group.raw_cells["split_amount"] == -1
    assert window._v2_dyn_grid._footer_model.rows()[0].cells["split_amount"] == "50,000.00"
