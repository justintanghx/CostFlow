from __future__ import annotations

from types import SimpleNamespace

import pytest

from costflow.app.controllers.filtering import FilteringMixin
from costflow.views.excel_header_menu import HeaderFilterSpec
from costflow.views.grid import GridRow
from costflow.views.grid_columns import ViewMode


class _ProjectState:
    def __init__(
        self,
        *names: str,
        mode: str = "include",
        match_mode: str = "exact",
    ) -> None:
        self.selected_names = set(names)
        self.mode = mode
        self.match_mode = match_mode

    def is_empty(self) -> bool:
        return not self.selected_names


class _ProjectFilter:
    def __init__(self, state: _ProjectState) -> None:
        self._state = state

    def state(self) -> _ProjectState:
        return self._state


class _ComboPanel:
    def __init__(self, conditions=(), logic: str = "all") -> None:
        self._conditions = list(conditions)
        self._logic = logic

    def conditions(self):
        return list(self._conditions)

    def logic(self) -> str:
        return self._logic


class _FlowFilterHarness(FilteringMixin):
    def _v2_bind_local_view(self, mode):
        # This fixture exercises the incomplete online surface without a bundled local database.
        return False

    def __init__(self) -> None:
        self._v2_view_mode = ViewMode.FLOW
        self._v2_project_filter = _ProjectFilter(_ProjectState())
        self._v2_combo_panel = _ComboPanel()
        self._v2_grid_header_filters = {}
        self._v2_grid_header_sorts = {}
        self._v2_cloud_flow_query_hash = ""
        self._sources = set()
        self._statuses = set()
        self._v2_base_grid_rows = [
            GridRow(
                row_id="loaded-first-page",
                record_id=1,
                level=3,
                cells={
                    "recognized_project_name": "Loaded project",
                    "include_in_dynamic": "是",
                },
                raw_cells={
                    "recognized_project_name": "Loaded project",
                    "include_in_dynamic": "yes",
                },
            )
        ]
        self._v2_cloud_flow_base_rows = list(self._v2_base_grid_rows)
        self.applied_row_ids = []
        self.query_requests = []
        self.banners = []

    def _v2_apply_current_cloud_rows_locally(self, *, row_ids=None, **_kwargs):
        self.applied_row_ids.append(row_ids)
        return True

    def _v2_flow_base_is_complete(self) -> bool:
        return False

    def _v2_request_flow_query(self, **kwargs) -> bool:
        self.query_requests.append(kwargs)
        return True

    def _v2_update_filter_status_label(self) -> None:
        return

    def _v2_set_data_state_banner(self, message: str, **kwargs) -> None:
        self.banners.append((message, kwargs))

    def selected_sources(self):
        return set(self._sources)

    def selected_statuses(self):
        return set(self._statuses)


def test_incomplete_flow_project_filter_requires_complete_local_view():
    window = _FlowFilterHarness()
    window._v2_project_filter = _ProjectFilter(_ProjectState("Later project"))

    assert window._v2_apply_cloud_filters_locally()

    assert window.applied_row_ids == []
    assert not window.query_requests and window.banners
    filters = window._v2_flow_server_query_filters()
    assert filters["recognized_project_name"].selected_values == {"Later project"}


def test_incomplete_flow_header_display_value_is_compiled_to_server_semantics():
    window = _FlowFilterHarness()
    window._v2_grid_header_filters = {
        "include_in_dynamic": HeaderFilterSpec(
            column_key="include_in_dynamic",
            selected_values={"是"},
        )
    }

    filters = window._v2_flow_server_query_filters()

    assert filters is not None
    assert filters["include_in_dynamic"].selected_values == {"yes"}


@pytest.mark.parametrize(
    ("key", "display_value"),
    [
        ("flow_type", "Speed Lark"),
        ("flow_type", "速度飞书"),
        ("flow_status", "已批准"),
    ],
)
def test_unseen_flow_header_display_alias_is_not_guessed_as_server_raw(
    key,
    display_value,
):
    window = _FlowFilterHarness()
    window._v2_grid_header_filters = {
        key: HeaderFilterSpec(
            column_key=key,
            selected_values={display_value},
        )
    }

    assert window._v2_flow_server_query_filters() is None
    assert window.banners


@pytest.mark.parametrize("query_attr", ["text_query", "text_query2"])
def test_unseen_flow_header_text_alias_waits_for_complete_cache(query_attr):
    window = _FlowFilterHarness()
    spec = HeaderFilterSpec(column_key="flow_type")
    setattr(spec, query_attr, "Speed Lark")
    window._v2_grid_header_filters = {"flow_type": spec}

    assert window._v2_flow_server_query_filters() is None
    assert window.banners


def test_seen_flow_header_alias_does_not_assume_first_page_inverse_is_complete():
    window = _FlowFilterHarness()
    window._v2_cloud_flow_base_rows = [
        GridRow(
            row_id="speed-first-page",
            record_id=1,
            level=3,
            cells={"flow_type": "Speed Lark"},
            raw_cells={"flow_type": "Speed Request1"},
        )
    ]
    window._v2_grid_header_filters = {
        "flow_type": HeaderFilterSpec(
            column_key="flow_type",
            selected_values={"Speed Lark"},
        )
    }

    assert window._v2_flow_server_query_filters() is None
    assert window.banners


def test_incomplete_flow_color_filter_preserves_verified_surface_and_blocks_query():
    window = _FlowFilterHarness()
    window._v2_grid_header_filters = {
        "recognized_project_name": HeaderFilterSpec(
            column_key="recognized_project_name",
            selected_colors={"#FFF59D"},
        )
    }

    assert window._v2_apply_cloud_filters_locally()

    assert window.applied_row_ids == []
    assert window.query_requests == []
    assert window.banners


def test_incomplete_flow_source_and_status_compile_to_raw_server_columns():
    window = _FlowFilterHarness()
    window._sources = {"Speed Lark", "Ramp"}
    window._statuses = {"Approved"}

    assert window._v2_apply_cloud_filters_locally()

    assert window.applied_row_ids == []
    assert not window.query_requests and window.banners
    filters = window._v2_flow_server_query_filters()
    source = filters["flow_type"]
    assert (source.text_mode, source.text_query) == ("contains", "speed request")
    assert (source.text_mode2, source.text_query2) == ("equals", "Ramp")
    assert source.text_join == "or"
    assert filters["flow_status"].selected_values == {"Approved"}


def test_incomplete_flow_multi_source_shape_not_representable_keeps_surface():
    window = _FlowFilterHarness()
    window._sources = {
        "Speed Lark",
        "Ramp",
        "Payment - Entity Expense",
    }

    assert window._v2_apply_cloud_filters_locally()

    assert window.applied_row_ids == []
    assert window.query_requests == []
    assert window.banners


def test_incomplete_flow_ramp_status_is_compiled_from_display_fallback():
    window = _FlowFilterHarness()
    window._statuses = {"Ramp"}

    filters = window._v2_flow_server_query_filters()

    assert filters is not None
    assert filters["flow_type"].selected_values == {"Ramp"}
    assert filters["flow_status"].selected_values == {""}


def test_incomplete_flow_complex_cross_column_combo_waits_for_complete_cache():
    condition = SimpleNamespace(
        keys=["flow_detail", "payee"],
        terms=["needle"],
        exclude=False,
        all_fields=False,
        date_from=None,
        date_to=None,
        is_empty=lambda: False,
    )
    window = _FlowFilterHarness()
    window._v2_combo_panel = _ComboPanel([condition])

    assert window._v2_apply_cloud_filters_locally()

    assert window.applied_row_ids == []
    assert window.query_requests == []
    assert window.banners


def test_complete_flow_keeps_instant_local_filtering():
    window = _FlowFilterHarness()
    window._v2_flow_base_is_complete = lambda: True
    window._v2_project_filter = _ProjectFilter(_ProjectState("Loaded project"))

    assert window._v2_apply_cloud_filters_locally()

    assert window.query_requests == []
    assert window.applied_row_ids == [{"loaded-first-page"}]


def test_clearing_filters_cannot_restore_an_incomplete_base():
    window = _FlowFilterHarness()
    window._v2_cloud_flow_query_hash = "prior-query"

    assert window._v2_apply_cloud_filters_locally()

    assert window.applied_row_ids == []
    assert not window.query_requests and window.banners
    assert window._v2_flow_server_query_filters() == {}
