"""Filtering, header-state and search behavior for the CostFlow main window.

Extracted verbatim from ``CostFlow.py`` as a behavior-preserving mixin (an
intermediate step toward a fully composed controller). ``MainWindow`` mixes
``FilteringMixin`` in, so every ``self`` reference resolves through the normal
MRO and runtime behavior is unchanged.

View widgets / engines (``ProjectFilterWidget``, ``ComboFilterPanel``,
``ExcelHeaderMenu`` ...) are imported lazily inside the methods.
"""

from __future__ import annotations

import time
from collections import ChainMap
from collections.abc import Mapping

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QAbstractItemView, QDialog

from costflow.services.flow_ready_grid import ReadyCanonicalRows, canonical_row_sequence
from costflow.services.i18n import t as _ui_t
from costflow.text_utils import clean_text
from costflow.views.app_widgets import SearchDialog

_FLOW_SERVER_QUERY_COLUMNS = frozenset(
    {
        "attributed_contract",
        "sw_cost_code",
        "recognized_cost_code",
        "flow_detail",
        "flow_amount",
        "split_amount",
        "include_in_dynamic",
        "payer",
        "payee",
        "recognized_vendor_name",
        "project_name",
        "recognized_project_name",
        "flow_type",
        "request_no",
        "flow_status",
        "attachment",
        "split_row_type",
        "split_basis",
        "remark",
        "adjustment_log",
        "download_info",
    }
)

# These columns can render a value that is not a one-to-one server value.  A
# paged first screen cannot prove the inverse mapping: for example every raw
# ``Speed Request*`` value may be displayed as ``Speed Lark``, and a semantic
# flow detail may gain localized labels.  Header/combo text filters for these
# fields therefore wait for the verified complete cache instead of guessing a
# raw query from whichever aliases happened to occur on page one.
_FLOW_QUERY_ALIAS_PRONE_TEXT_COLUMNS = frozenset(
    {
        "flow_detail",
        "flow_status",
        "flow_type",
    }
)


class FilteringMixin:
    """Project / combo / source / header filters, persistence and search."""

    def _v2_apply_filters(self, *, immediate: bool = False):
        """Debounced entry point; use ``immediate=True`` during workbook restore."""
        if immediate or getattr(self, "_v2_in_apply", False):
            self._v2_apply_filters_impl()
            return
        timer = getattr(self, "_v2_apply_filters_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(200)
            timer.timeout.connect(self._v2_apply_filters_impl)
            self._v2_apply_filters_timer = timer
        timer.start()

    def _v2_finish_confirmed_combo_filter(self):
        """An explicit Apply/Clear click finishes any pending debounced action once."""
        timer = getattr(self, "_v2_apply_filters_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
            self._v2_apply_filters_impl()

    def _v2_apply_filters_impl(self):
        """Apply v2 filter chain on top of the legacy ``filtered_records``
        and rebuild the grid (Batch A4 + B3).

        Composition (all AND-ed):
            * Legacy filter set (data source / status only)
            * ProjectFilterWidget — required before any grid data is shown
            * ComboFilterPanel — user-defined secondary conditions (optional)

        Performance: address resolution runs only when the user has selected
        projects in the ProjectFilterWidget.
        """
        start = time.perf_counter()
        # 每次筛选发生变化时按用户命名空间持久化，重新打开软件即可恢复。
        self._v2_persist_active_filters()
        cloud_active = getattr(self, "_nav_cloud_authority_active", None)
        if callable(cloud_active) and cloud_active():
            self._v2_apply_cloud_filters_locally()
            return
        if not self._costflow_records:
            self._v2_refresh_grid([])
            return
        try:
            from costflow.views.grid_columns import ViewMode as _GridViewMode

            is_cost_summary = self._v2_view_mode == _GridViewMode.COST_SUMMARY
        except Exception:
            is_cost_summary = False
        # 成本汇总允许未选项目时显示全量。
        proj_state = self._v2_project_filter.state() if self._v2_project_filter else None
        self._v2_handle_project_filter_change(proj_state)
        if proj_state is None or proj_state.is_empty():
            if is_cost_summary:
                self._v2_filtered_ids = None
                self._v2_show_project_select_hint(False)
                if is_cost_summary:
                    self._v2_refresh_grid(
                        [r for r in self._costflow_records if self._v2_summary_record_allowed(r)]
                    )
                else:
                    self._v2_refresh_grid(list(self._costflow_records))
                self.update_data_stats()
                return
            if getattr(self, "_v2_project_drilldown_key", ""):
                proj_state = None
            else:
                self._v2_filtered_ids = set()
                self._v2_refresh_grid([])
                self._v2_show_project_select_hint(True)
                self.update_data_stats()
                return
        self._v2_show_project_select_hint(False)
        legacy_ids = (
            {r.get("record_id") for r in self.filtered_records} if self.filtered_records else None
        )
        need_project_filter = bool(getattr(proj_state, "selected_names", None))
        combo_conditions = []
        combo_logic = "all"
        if self._v2_combo_panel is not None:
            try:
                combo_conditions = getattr(self._v2_combo_panel, "applied_conditions", self._v2_combo_panel.conditions)()
                if hasattr(self._v2_combo_panel, "logic"):
                    combo_logic = getattr(self._v2_combo_panel, "applied_logic", self._v2_combo_panel.logic)()
            except Exception as e:
                print(f"ComboFilterPanel.conditions error: {e}")
                combo_conditions = []
        drilldown_key = str(getattr(self, "_v2_project_drilldown_key", "") or "")
        resolver = self._v2_project_resolver() if drilldown_key else None
        # 成本汇总钻取 → 严格按双击行的 record_ids 集合限定;
        # 这是用户最新要求("跳转就意味着软件根据映射项目在数据源完成一次自动筛选")。
        summary_record_ids = (
            set(getattr(self, "_v2_summary_drilldown_record_ids", set()) or set())
            if getattr(self, "_v2_summary_drilldown_active", False)
            else None
        )
        # Build the project matcher once per pass (memoized) instead of
        # re-deriving the casefolded selected-set for every record.
        proj_matcher = self._v2_make_project_matcher(proj_state) if need_project_filter else None
        survivors = []
        for rec in self._costflow_records:
            if legacy_ids is not None and rec.record_id not in legacy_ids:
                continue
            if summary_record_ids is not None and rec.record_id not in summary_record_ids:
                continue
            if getattr(
                self, "_v2_summary_drilldown_active", False
            ) and not self._v2_summary_record_allowed(rec):
                continue
            if drilldown_key:
                addr = rec.get("sw_project_addr") or rec.get("desc_project_addr")
                resolutions = resolver.resolve_text(addr) if resolver is not None else []
                keys = {getattr(r, "project_id", "") or getattr(r, "key", "") for r in resolutions}
                if drilldown_key not in keys:
                    continue
            if proj_matcher is not None:
                # 按"识别项目"匹配(候选下拉即识别项目名)；预算文本缺失时退回原地址。
                rec_text = getattr(self, "_v2_record_recognized_filter_text", {}).get(rec.record_id)
                if rec_text is None:
                    rec_text = rec.get("sw_project_addr") or rec.get("desc_project_addr")
                if not proj_matcher(rec_text):
                    continue
            if combo_conditions and not self._v2_record_matches_combo(
                rec, combo_conditions, combo_logic
            ):
                continue
            survivors.append(rec)
        self._v2_filtered_ids = {rec.record_id for rec in survivors}
        self._v2_perf(
            "v2_apply_filters.scan",
            start,
            records=len(self._costflow_records),
            survivors=len(survivors),
            combo=len(combo_conditions),
        )
        self._v2_refresh_grid(survivors)
        self.update_data_stats()
        self._v2_update_filter_status_label()

    def _v2_apply_cloud_filters_locally(self, *, only_if_active: bool = False, incremental: bool = False) -> bool:
        """Apply the legacy filter panel to verified rows without cloud I/O.

        Cloud mode does not populate ``_costflow_records``. Treating that
        legacy collection as the source therefore turned every filter change
        into an empty grid and, through the refresh fallback, could start a
        new snapshot request. The verified GridRows are the local source for
        presentation-only project and combination filters.
        """

        apply_rows = getattr(self, "_v2_apply_current_cloud_rows_locally", None)
        incremental_args = {"incremental": True} if incremental else {}
        view_key = str(getattr(getattr(self, "_v2_view_mode", None), "value", "") or "")
        flow_base_complete = getattr(self, "_v2_flow_base_is_complete", None)
        flow_query_active = bool(
            self.__dict__.get("_v2_cloud_flow_query_hash")
            or self.__dict__.get("_v2_cloud_flow_pending_query_hash")
        )
        if (
            view_key == "flow"
            and flow_query_active
            and callable(flow_base_complete)
            and flow_base_complete()
        ):
            restore = getattr(
                self,
                "_v2_restore_complete_flow_base_for_local_action",
                None,
            )
            if not callable(restore) or not restore():
                return False
        base_rows = canonical_row_sequence(getattr(self, "_v2_base_grid_rows", None) or ())
        if not callable(apply_rows) or not base_rows:
            # An initial snapshot may already be loading. A local filter click
            # must neither clear the grid nor start a second worker.
            return False

        state = self._v2_cloud_panel_filter_state(view_key)
        project_matcher, selected_sources, selected_statuses, conditions, logic = state

        header_presentation = bool(
            getattr(self, "_v2_grid_header_filters", {}) or {}
        ) or bool(getattr(self, "_v2_grid_header_sorts", {}) or {})
        summary_state = getattr(self, "_v2_summary_display_filter", None)
        if view_key != "cost_summary":
            summary_presentation = False
        elif isinstance(summary_state, dict):
            summary_presentation = any(
                summary_state.get(key)
                for key in ("cost_owners", "project_types", "project_ids")
            )
        else:
            summary_presentation = bool(
                summary_state
                and any(
                    getattr(summary_state, key, None)
                    for key in ("cost_owners", "project_types", "project_ids")
                )
            )
        flow_query_active = bool(
            self.__dict__.get("_v2_cloud_flow_query_hash")
            if hasattr(self, "__dict__")
            else False
        )

        if (
            project_matcher is None
            and not conditions
            and not selected_sources
            and not selected_statuses
            and not header_presentation
            and not summary_presentation
            and not flow_query_active
        ):
            if only_if_active:
                self._v2_update_filter_status_label()
                return False
            apply_rows(row_ids=None, **incremental_args)
            self._v2_update_filter_status_label()
            return True

        # A paged FLOW base is not a complete filtering authority.  Never
        # repaint a first-page subset as though it were the database result.
        # Conditions that have a lossless server representation are compiled
        # onto the revision-bound FLOW query; local-only conditions leave the
        # last verified surface intact until background prefetch completes.
        if (
            view_key == "flow"
            and callable(flow_base_complete)
            and not flow_base_complete()
        ):
            filters_active = bool(
                project_matcher is not None
                or conditions
                or selected_sources
                or selected_statuses
                or header_presentation
                or flow_query_active
            )
            if not filters_active and only_if_active:
                self._v2_update_filter_status_label()
                return False
            compile_filters = getattr(self, "_v2_flow_server_query_filters", None)
            compiled = compile_filters() if callable(compile_filters) else None
            if compiled is None:
                self._v2_update_filter_status_label()
                return True
            request_query = getattr(self, "_v2_request_flow_query", None)
            if callable(request_query) and request_query(
                search="",
                header_filters=compiled,
            ):
                self._v2_update_filter_status_label()
                return True
            self._v2_set_incomplete_flow_filter_banner(
                _ui_t("status.cloud.flow_query_unavailable"),
                tone="error",
            )
            self._v2_update_filter_status_label()
            return True

        # Header-only filtering/sorting owns its hierarchy semantics. Do not
        # remove budget/contract-only subject groups before that stage.
        matching_row_ids = None
        if project_matcher is not None or conditions or selected_sources or selected_statuses:
            matching_row_ids = self._v2_cloud_panel_matching_row_ids(base_rows, view_key, state)

        apply_rows(row_ids=matching_row_ids, **incremental_args)
        self._v2_update_filter_status_label()
        return True

    def _v2_cloud_panel_filter_state(self, view_key):
        """Read the project, source, status and combination conditions together."""
        project_state = (
            self._v2_project_filter.state()
            if getattr(self, "_v2_project_filter", None) is not None
            else None
        )
        from costflow.services.runtime_presentation import (
            view_presentation_contract,
        )

        presentation_contract = view_presentation_contract(view_key)
        project_filter_supported = bool(
            presentation_contract is not None
            and presentation_contract.project_name_fields
        )
        flow_filter_supported = bool(
            presentation_contract is not None
            and presentation_contract.flow_source_field
            and presentation_contract.flow_status_field
        )
        project_matcher = None
        if (
            project_filter_supported
            and project_state is not None
            and not project_state.is_empty()
        ):
            project_matcher = self._v2_make_project_matcher(project_state)

        selected_sources = (
            set(self.selected_sources())
            if flow_filter_supported
            and callable(getattr(self, "selected_sources", None))
            else set()
        )
        selected_statuses = (
            set(self.selected_statuses())
            if flow_filter_supported
            and callable(getattr(self, "selected_statuses", None))
            else set()
        )

        conditions = []
        logic = "all"
        panel = getattr(self, "_v2_combo_panel", None)
        if panel is not None:
            try:
                conditions = [condition for condition in getattr(panel, "applied_conditions", panel.conditions)() if not condition.is_empty()]
                if hasattr(panel, "logic"):
                    logic = getattr(panel, "applied_logic", panel.logic)()
            except Exception as exc:
                print(f"cloud local filter conditions warning: {exc}")

        return project_matcher, selected_sources, selected_statuses, conditions, logic

    def _v2_cloud_panel_matching_row_ids(self, base_rows, view_key, state):
        """Use the same panel intersection for rendering and header candidates."""
        from costflow.services.runtime_presentation import presentation_filter_values

        project_matcher, selected_sources, selected_statuses, conditions, logic = state
        matching_row_ids: set[str] = set()
        if selected_sources or selected_statuses:
            from costflow.schema import display_flow_type_of, status_text_of

        matches_combo = self._v2_compile_cloud_combo(conditions, logic) if conditions else None
        needs_contract_values = bool(selected_sources or selected_statuses or project_matcher is not None)
        for row in base_rows:
            if bool(getattr(row, "is_group", False)):
                continue
            if needs_contract_values:
                raw = getattr(row, "raw_cells", {}) or {}
                cells = getattr(row, "cells", {}) or {}
                # Preserve the original raw-over-display precedence, including
                # a present null, without formatting every unrelated column.
                filter_values = presentation_filter_values(view_key, ChainMap(raw, cells))
                if selected_sources or selected_statuses:
                    flow_type = str(filter_values["flow_source"] or "")
                    flow_status = str(filter_values["flow_status"] or "")
                    if selected_sources and display_flow_type_of(flow_type) not in selected_sources:
                        continue
                    if selected_statuses and status_text_of(flow_type, flow_status) not in selected_statuses:
                        continue
                if project_matcher is not None and not project_matcher(" | ".join(filter_values["project_names"])):
                    continue
            if matches_combo is None or matches_combo(row):
                matching_row_ids.add(str(getattr(row, "row_id", "") or ""))
        return matching_row_ids

    def _v2_flow_server_query_filters(self):
        """Compile active FLOW filters onto the complete server projection.

        ``None`` means at least one active condition cannot be represented
        without changing its semantics.  The caller must keep the current
        verified surface rather than applying it to a partial local page.
        """

        from costflow.services.filter_synonyms import expand_query
        from costflow.views.excel_header_menu import HeaderFilterSpec
        from costflow.views.project_filter import (
            MATCH_EXACT,
            MODE_EXCLUDE,
            _canonical_match_mode,
            _canonical_mode,
        )

        rows = list(
            getattr(self, "_v2_cloud_flow_base_rows", None)
            or getattr(self, "_v2_base_grid_rows", None)
            or ()
        )
        compiled: dict[str, HeaderFilterSpec] = {}

        def unsupported() -> None:
            raise ValueError("filter requires the complete local FLOW cache")

        def merge(key: str, incoming: HeaderFilterSpec) -> None:
            if key not in _FLOW_SERVER_QUERY_COLUMNS:
                unsupported()
            current = compiled.get(key)
            if current is None:
                compiled[key] = incoming
                return
            if not self._v2_merge_flow_query_specs(current, incoming):
                unsupported()

        try:
            for raw_key, raw_spec in dict(
                getattr(self, "_v2_grid_header_filters", {}) or {}
            ).items():
                key = str(raw_key or "")
                if key not in _FLOW_SERVER_QUERY_COLUMNS:
                    unsupported()
                spec = self._v2_copy_header_filter_spec(raw_spec, key)
                if spec.selected_colors is not None:
                    unsupported()
                if not self._v2_normalize_flow_header_filter(spec, key, rows):
                    unsupported()
                merge(key, spec)

            project_state = (
                self._v2_project_filter.state()
                if getattr(self, "_v2_project_filter", None) is not None
                else None
            )
            project_names = sorted(
                {
                    str(value).strip()
                    for value in getattr(project_state, "selected_names", set()) or set()
                    if str(value).strip()
                }
            )
            if project_names:
                match_mode = _canonical_match_mode(
                    getattr(project_state, "match_mode", MATCH_EXACT)
                )
                exclude = (
                    _canonical_mode(getattr(project_state, "mode", ""))
                    == MODE_EXCLUDE
                )
                if match_mode == MATCH_EXACT and not exclude:
                    merge(
                        "recognized_project_name",
                        HeaderFilterSpec(
                            column_key="recognized_project_name",
                            selected_values=set(project_names),
                        ),
                    )
                else:
                    if len(project_names) > 2:
                        unsupported()
                    modes = (
                        ["not_equals"] * len(project_names)
                        if match_mode == MATCH_EXACT
                        else ["not_contains" if exclude else "contains"]
                        * len(project_names)
                    )
                    join = "and" if exclude else "or"
                    merge(
                        "recognized_project_name",
                        self._v2_flow_text_filter(
                            "recognized_project_name",
                            project_names,
                            modes=modes,
                            join=join,
                        ),
                    )

            selected_sources = (
                set(self.selected_sources())
                if callable(getattr(self, "selected_sources", None))
                else set()
            )
            selected_statuses = (
                set(self.selected_statuses())
                if callable(getattr(self, "selected_statuses", None))
                else set()
            )

            if selected_sources:
                clean_sources = {
                    str(value).strip() for value in selected_sources if str(value).strip()
                }
                speed_selected = "Speed Lark" in clean_sources
                exact_sources = sorted(clean_sources - {"Speed Lark"})
                if speed_selected:
                    if len(exact_sources) > 1:
                        unsupported()
                    values = ["speed request", *exact_sources]
                    modes = ["contains", *(["equals"] if exact_sources else [])]
                    merge(
                        "flow_type",
                        self._v2_flow_text_filter(
                            "flow_type",
                            values,
                            modes=modes,
                            join="or",
                        ),
                    )
                else:
                    merge(
                        "flow_type",
                        HeaderFilterSpec(
                            column_key="flow_type",
                            selected_values=exact_sources,
                        ),
                    )

            if selected_statuses:
                clean_statuses = {
                    str(value).strip() for value in selected_statuses if str(value).strip()
                }
                ramp_selected = "Ramp" in clean_statuses
                raw_statuses = set(clean_statuses - {"Ramp"})
                if ramp_selected:
                    if not selected_sources or (
                        "Ramp" in selected_sources and len(selected_sources) > 1
                    ):
                        if raw_statuses:
                            unsupported()
                    if selected_sources and "Ramp" not in selected_sources:
                        ramp_selected = False
                    else:
                        merge(
                            "flow_type",
                            HeaderFilterSpec(
                                column_key="flow_type",
                                selected_values={"Ramp"},
                            ),
                        )
                        raw_statuses.add("")
                merge(
                    "flow_status",
                    HeaderFilterSpec(
                        column_key="flow_status",
                        selected_values=raw_statuses,
                    ),
                )

            conditions = []
            logic = "all"
            panel = getattr(self, "_v2_combo_panel", None)
            if panel is not None:
                conditions = [
                    condition
                    for condition in getattr(panel, "applied_conditions", panel.conditions)()
                    if not condition.is_empty()
                ]
                if hasattr(panel, "logic"):
                    logic = getattr(panel, "applied_logic", panel.logic)()
            if len(conditions) > 1 and logic == "any":
                unsupported()
            for condition in conditions:
                keys = list(getattr(condition, "keys", ()) or ())
                if len(keys) != 1 or getattr(condition, "date_from", None) or getattr(
                    condition, "date_to", None
                ):
                    unsupported()
                key = str(keys[0] or "")
                terms: list[str] = []
                for raw_term in list(getattr(condition, "terms", ()) or ()):
                    expanded = list(expand_query(raw_term))
                    if len(expanded) != 1:
                        unsupported()
                    terms.append(str(expanded[0]))
                if not terms or len(terms) > 2:
                    unsupported()
                exclude = bool(getattr(condition, "exclude", False))
                all_terms = bool(getattr(condition, "all_fields", False))
                modes = ["not_contains" if exclude else "contains"] * len(terms)
                join = (
                    "or" if exclude and all_terms else
                    "and" if exclude or all_terms else
                    "or"
                )
                spec = self._v2_flow_text_filter(
                    key,
                    terms,
                    modes=modes,
                    join=join,
                )
                if not self._v2_normalize_flow_header_filter(spec, key, rows):
                    unsupported()
                merge(key, spec)
        except (AttributeError, TypeError, ValueError):
            self._v2_set_incomplete_flow_filter_banner(
                _ui_t("status.cloud.flow_filter_requires_complete"),
                tone="warning",
            )
            return None
        return compiled

    @staticmethod
    def _v2_copy_header_filter_spec(raw_spec, key: str):
        from costflow.views.excel_header_menu import HeaderFilterSpec

        if isinstance(raw_spec, HeaderFilterSpec):
            payload = raw_spec.to_dict()
        elif isinstance(raw_spec, dict):
            payload = dict(raw_spec)
        else:
            raise ValueError("invalid FLOW header filter")
        payload["column_key"] = key
        return HeaderFilterSpec.from_dict(payload)

    @staticmethod
    def _v2_flow_text_filter(key: str, values, *, modes, join: str):
        from costflow.views.excel_header_menu import HeaderFilterSpec

        clean_values = list(values)
        clean_modes = list(modes)
        return HeaderFilterSpec(
            column_key=key,
            text_mode=clean_modes[0] if clean_modes else "contains",
            text_query=clean_values[0] if clean_values else "",
            text_mode2=clean_modes[1] if len(clean_modes) > 1 else "contains",
            text_query2=clean_values[1] if len(clean_values) > 1 else "",
            text_join=join if len(clean_values) > 1 else "and",
        )

    @staticmethod
    def _v2_merge_flow_query_specs(current, incoming) -> bool:
        if incoming.selected_colors is not None or current.selected_colors is not None:
            return False
        if incoming.selected_values is not None:
            incoming_values = set(incoming.selected_values)
            current.selected_values = (
                incoming_values
                if current.selected_values is None
                else set(current.selected_values) & incoming_values
            )
        if incoming.num_min is not None:
            current.num_min = (
                incoming.num_min
                if current.num_min is None
                else max(current.num_min, incoming.num_min)
            )
        if incoming.num_max is not None:
            current.num_max = (
                incoming.num_max
                if current.num_max is None
                else min(current.num_max, incoming.num_max)
            )

        current_terms = [
            (current.text_mode, current.text_query),
            (current.text_mode2, current.text_query2),
        ]
        incoming_terms = [
            (incoming.text_mode, incoming.text_query),
            (incoming.text_mode2, incoming.text_query2),
        ]
        current_terms = [entry for entry in current_terms if entry[1]]
        incoming_terms = [entry for entry in incoming_terms if entry[1]]
        if not incoming_terms:
            return True
        if current_terms:
            if current.text_join != "and" or incoming.text_join != "and":
                return False
            incoming_terms = [*current_terms, *incoming_terms]
        if len(incoming_terms) > 2:
            return False
        current.text_mode, current.text_query = incoming_terms[0]
        if len(incoming_terms) > 1:
            current.text_mode2, current.text_query2 = incoming_terms[1]
        else:
            current.text_mode2, current.text_query2 = "contains", ""
        current.text_join = incoming.text_join if not current_terms else "and"
        return True

    @staticmethod
    def _v2_normalize_flow_header_filter(spec, key: str, rows) -> bool:
        from costflow.constants import SPLIT_ROW_LEVEL_LABELS, SPLIT_ROW_TYPE_KEYS
        from costflow.dynamic_cost import parse_in_dynamic_override
        from costflow.services.i18n import t

        def known_semantic(value: object) -> str | None:
            text = str(value or "")
            if key == "include_in_dynamic":
                parsed = parse_in_dynamic_override(value)
                return None if parsed is None else ("yes" if parsed else "no")
            if key == "split_row_type":
                for index, identity in enumerate(SPLIT_ROW_TYPE_KEYS):
                    if text in {identity, SPLIT_ROW_LEVEL_LABELS[index], t(identity)}:
                        return identity
            if key == "attachment":
                if text in {"yes", "Yes", t("attachment.present")}:
                    return "yes"
                if text in {"no", "No", t("attachment.none")}:
                    return "no"
                if text:
                    return None
            # Other columns have no locale-independent display-to-storage
            # contract here.  They are safe only when a loaded row below
            # proves the exact display/raw pair.
            return None

        display_to_raw: dict[str, set[str]] = {}
        display_raw_pairs: list[tuple[str, str]] = []
        for row in rows:
            cells = dict(getattr(row, "cells", {}) or {})
            raw = dict(getattr(row, "raw_cells", {}) or {})
            if key not in cells:
                continue
            display = str(cells.get(key) or "")
            raw_value = raw.get(key)
            semantic = known_semantic(display)
            if key in {"include_in_dynamic", "split_row_type", "attachment"}:
                if semantic is None:
                    raw_text = str(raw_value or "")
                else:
                    raw_text = semantic
            else:
                raw_text = (
                    str(raw_value)
                    if raw_value is not None
                    and raw_value != ""
                    and not isinstance(raw_value, (dict, list, set, tuple))
                    else display
                )
            display_to_raw.setdefault(display, set()).add(raw_text)
            display_raw_pairs.append((display.casefold(), raw_text.casefold()))

        if spec.selected_values is not None:
            if key in _FLOW_QUERY_ALIAS_PRONE_TEXT_COLUMNS:
                return False
            selected: set[str] = set()
            for value in spec.selected_values:
                text = str(value)
                semantic = known_semantic(text)
                proven = display_to_raw.get(text)
                if proven:
                    selected.update(proven)
                elif semantic is not None:
                    selected.add(semantic)
                else:
                    return False
            spec.selected_values = selected

        for query_attr in ("text_query", "text_query2"):
            query = str(getattr(spec, query_attr, "") or "")
            if not query:
                continue
            semantic = known_semantic(query)
            if key in {"include_in_dynamic", "split_row_type", "attachment"}:
                if semantic is None:
                    return False
                setattr(spec, query_attr, semantic)
                continue
            if key in _FLOW_QUERY_ALIAS_PRONE_TEXT_COLUMNS:
                return False
            needle = query.casefold()
            if any(needle in display and needle not in raw for display, raw in display_raw_pairs):
                return False
        return True

    def _v2_set_incomplete_flow_filter_banner(self, message: str, *, tone: str) -> None:
        publish = getattr(self, "_v2_set_data_state_banner", None)
        if callable(publish):
            publish(str(message or ""), tone=tone)
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None:
            hint.setText(str(message or ""))
            hint.setStyleSheet(
                "color: #b3261e; font-weight: bold;"
                if tone == "error"
                else "color: #b06000; font-weight: bold;"
            )

    @staticmethod
    def _v2_compile_cloud_combo(conditions, logic):
        """Bind synonyms and column choices once for this local filter action."""
        from costflow.services.filter_synonyms import expand_query

        plans = [(tuple(getattr(condition, "keys", ()) or ()),
                  tuple(tuple(expand_query(term)) for term in (getattr(condition, "terms", ()) or ())),
                  bool(getattr(condition, "all_fields", False)), bool(getattr(condition, "exclude", False)),
                  getattr(condition, "date_from", None), getattr(condition, "date_to", None))
                 for condition in conditions]

        if len(plans) == 1:
            keys, expansions, _, exclude, date_from, date_to = plans[0]
            if len(keys) == len(expansions) == 1 and len(expansions[0]) == 1 and not (date_from or date_to):
                field, token = keys[0], expansions[0][0]

                def single_field(row):
                    value = row.raw_cells.get(field)
                    if value is None:
                        value = row.cells.get(field) or ""
                    return (token in str(value).casefold()) != exclude

                return single_field

        def matches(raw, cells, plan):
            keys, expansions, all_fields, exclude, date_from, date_to = plan
            if expansions:
                if keys:
                    values = []
                    for key in keys:
                        value = raw.get(key)
                        if value is None:
                            value = cells.get(key) or ""
                        values.append(str(value).casefold())
                else:
                    values = [str(value or "").casefold() for mapping in (raw, cells) for value in mapping.values()]
                hits = (any(token in value for value in values for token in expansion) for expansion in expansions)
                if (all(hits) if all_fields else any(hits)) == exclude:
                    return False
            if date_from or date_to:
                from datetime import date, datetime

                candidate = None
                for key in (*keys, "payment_date", "submitted_at", "completed_at"):
                    value = raw.get(key)
                    if value is None:
                        value = cells.get(key)
                    if isinstance(value, datetime):
                        candidate = value.date()
                        break
                    if isinstance(value, date):
                        candidate = value
                        break
                    text = str(value or "").strip()
                    if text:
                        try:
                            candidate = datetime.fromisoformat(text.replace("Z", "+00:00")).date()
                            break
                        except ValueError:
                            continue
                if candidate is None:
                    return False
                if date_from and candidate < date_from:
                    return False
                if date_to and candidate > date_to:
                    return False
            return True

        def accepts(row):
            raw = getattr(row, "raw_cells", {}) or {}
            cells = getattr(row, "cells", {}) or {}
            results = (matches(raw, cells, plan) for plan in plans)
            return any(results) if logic == "any" else all(results)

        return accepts

    @staticmethod
    def _v2_cloud_row_matches_combo(row, conditions, logic="all") -> bool:
        return FilteringMixin._v2_compile_cloud_combo(conditions, logic)(row)

    def _v2_project_filter_signature(self, state):
        if state is None or state.is_empty():
            return None
        return (
            tuple(sorted(getattr(state, "selected_names", set()) or set())),
            getattr(state, "mode", ""),
            getattr(state, "match_mode", ""),
        )

    def _v2_handle_project_filter_change(self, state) -> None:
        sig = self._v2_project_filter_signature(state)
        if sig is None or sig == self._v2_last_project_filter_signature:
            return
        self._v2_last_project_filter_signature = sig
        if getattr(self, "_v2_suppress_project_default_view", False):
            return
        self._v2_clear_project_scoped_state()
        try:
            from costflow.views.grid_columns import ViewMode

            self._v2_remember_hidden_keys_for_mode()
            self._v2_remember_header_state_for_mode()
            self._v2_remember_frozen_count_for_mode()
            self._v2_view_mode = ViewMode.FLOW
            self._v2_hidden_keys = self._v2_hidden_keys_for_mode(ViewMode.FLOW)
            self._v2_load_header_state_for_mode(ViewMode.FLOW)
            self._v2_flow_group_by_cost_code = True
            self._v2_update_flow_group_cost_button()
            self._v2_update_hide_columns_button()
            self._v2_update_subject_group_buttons()
            if self._v2_top_toolbar is not None:
                self._v2_top_toolbar.set_view_mode(ViewMode.FLOW.value)
            self._v2_set_home_view_mode(ViewMode.FLOW.value)
        except Exception as e:
            print(f"project default view warning: {e}")

    def _v2_clear_project_scoped_state(self) -> None:
        self._v2_project_drilldown_key = ""
        # 退出成本汇总钻取状态，否则后续的项目筛选会被 _v2_summary_record_allowed
        # 限制在汇总视角允许的小集合内，造成“项目筛选失效、数据为空”。
        self._v2_summary_drilldown_active = False
        self._v2_summary_drilldown_record_ids = set()
        self._v2_summary_drilldown_label = ""
        self.save_dir = ""
        if hasattr(self, "lbl_dir_status"):
            self.lbl_dir_status.setText(_ui_t("ui.chrome.save_path_not_selected_yet"))
            self.lbl_dir_status.setStyleSheet("color: #d93025; font-weight: bold;")
        if self._v2_combo_panel is not None:
            try:
                self._v2_combo_panel.blockSignals(True)
                self._v2_combo_panel.clear()
            finally:
                self._v2_combo_panel.blockSignals(False)
        self._v2_grid_header_filters = {}
        self._v2_grid_header_sorts = {}
        self._v2_header_filters_by_mode = {}
        self._v2_header_sorts_by_mode = {}
        self.column_filters = {}
        self._v2_update_header_markers()
        self.check_ready()

    def _v2_show_project_select_hint(self, show: bool) -> None:
        if not hasattr(self, "lbl_table_hint"):
            return
        if show:
            self._v2_project_select_hint_active = True
            self.lbl_table_hint.setText(
                _ui_t("ui.chrome.please_first_select_at_least_one_project_on_the_project_data_source_page_the_data_display_panel_will_load_data_after_selection")
            )
            self.lbl_table_hint.setStyleSheet("color: #d93025; font-weight: bold;")
        elif getattr(self, "_v2_project_select_hint_active", False):
            self._v2_project_select_hint_active = False
            self.lbl_table_hint.setText("")
            self.lbl_table_hint.setStyleSheet("")

    def _v2_combo_field_values(self, rec, key: str):
        """Map grid column keys to values matching what the v2 grid displays."""
        if key == "flow_type":
            return [rec.display_flow_type]
        if key == "flow_status":
            return [rec.status_text]
        if key == "flow_detail":
            try:
                from costflow.views.presenter import _compose_detail

                return [_compose_detail(rec)]
            except Exception:
                return [
                    "\n".join(
                        p
                        for p in (
                            f"【原因】{rec.get('desc_reason')}" if rec.get("desc_reason") else "",
                            f"【明细】{rec.get('desc_details')}" if rec.get("desc_details") else "",
                            f"【归属】{rec.get('desc_project')}" if rec.get("desc_project") else "",
                        )
                        if p
                    )
                ]
        if key == "project_name":
            values = [rec.get("sw_project_addr"), rec.get("desc_project_addr")]
            eng = getattr(self, "_costflow_split_engine", None)
            if eng is not None:
                values.extend(
                    sr.project_name
                    for sr in eng.rows_by_record.get(rec.record_id, [])
                    if getattr(sr, "project_name", "")
                )
            return [str(v) for v in values if v]
        if key in {"sw_cost_code", "split_amount", "split_basis", "split_row_type"}:
            values = []
            eng = getattr(self, "_costflow_split_engine", None)
            if eng is not None:
                for sr in eng.rows_by_record.get(rec.record_id, []):
                    if key == "sw_cost_code":
                        values.append(sr.cost_code)
                    elif key == "split_amount":
                        values.append(str(sr.split_amount or ""))
                    elif key == "split_basis":
                        values.append(sr.split_basis)
                    elif key == "split_row_type":
                        values.append(sr.level_label)
            return [str(v) for v in values if v]
        return [str(rec.get(key) or "")]

    def _v2_record_matches_combo(self, rec, conditions, logic="all"):
        """Apply all ComboFilterPanel conditions to a Record. All conditions
        must pass (AND). Each condition itself is keyword / column / mode."""
        if logic == "any":
            return any(self._v2_record_matches_combo_condition(rec, cond) for cond in conditions)
        for cond in conditions:
            if not self._v2_record_matches_combo_condition(rec, cond):
                return False
        return True

    def _v2_record_matches_combo_condition(self, rec, cond):
        try:
            if cond.is_empty():
                return True
            # Resolve cell texts for the selected columns.
            values = []
            for key in cond.keys:
                values.extend(self._v2_combo_field_values(rec, key))
            if not values:
                # No column chosen -> treat as searching the whole record.
                values = [str(v or "") for v in rec.effective.values()]
            # Keyword matching. R14: 中文输入按中文+英文同义词一起匹配(命中任一即可)。
            if cond.terms:
                from costflow.services.filter_synonyms import expand_query

                def _hit(term, _vals=values):
                    exp = expand_query(term)
                    return any(t in val.lower() for val in _vals for t in exp)

                if cond.all_fields:
                    ok = all(_hit(term) for term in cond.terms)
                else:
                    ok = any(_hit(term) for term in cond.terms)
                if cond.exclude:
                    ok = not ok
                if not ok:
                    return False
            # Date range matching (against rec.payment_date if available).
            if cond.date_from or cond.date_to:
                pd_date = rec.payment_date
                if pd_date is None:
                    return False
                if cond.date_from and pd_date < cond.date_from:
                    return False
                if cond.date_to and pd_date > cond.date_to:
                    return False
        except Exception as e:
            print(f"_v2_record_matches_combo cond error: {e}")
            return True
        return True

    @staticmethod
    def _v2_project_filter_match(state, *, addr_text: str = ""):
        """Match project filter terms against each ``|``-separated token."""
        from costflow.views.project_filter import (
            MATCH_EXACT,
            MODE_EXCLUDE,
            _canonical_match_mode,
            _canonical_mode,
            project_name_matches,
        )

        selected = getattr(state, "selected_names", set()) or set()
        if not selected:
            return True
        match_mode = _canonical_match_mode(getattr(state, "match_mode", MATCH_EXACT))
        mode = _canonical_mode(getattr(state, "mode", ""))
        tokens = [t.strip() for t in (addr_text or "").split("|") if t.strip()]
        if match_mode == MATCH_EXACT:
            selected_cf = {str(term).casefold() for term in selected}
            hit = any(token.casefold() in selected_cf for token in tokens)
        else:
            hit = any(
                project_name_matches(token, term, match_mode)
                for token in tokens
                for term in selected
            )
        if mode == MODE_EXCLUDE:
            return not hit
        return hit  # MODE_INCLUDE 默认

    @staticmethod
    def _v2_make_project_matcher(state):
        """Memoized, per-pass equivalent of :meth:`_v2_project_filter_match`.

        The filter scan and ``_v2_compute_project_hide_ids`` call the project
        match tens of thousands of times per refresh (once per record, once per
        L2 split row), but the *distinct* address/project strings are far fewer
        (≤ the project-master size). The original static method rebuilt the
        casefolded selected-set, re-ran the import and re-split the address on
        **every** call. This factory hoists those per-pass invariants out once
        and caches the boolean result by input string — same result, but the hot
        path collapses from O(records) heavy calls to O(distinct strings).

        Keep the matching rules here in sync with :meth:`_v2_project_filter_match`.
        """
        from costflow.views.project_filter import (
            MATCH_EXACT,
            MODE_EXCLUDE,
            _canonical_match_mode,
            _canonical_mode,
            project_name_matches,
        )

        selected = getattr(state, "selected_names", set()) or set()
        if not selected:
            return lambda _text: True
        match_mode = _canonical_match_mode(getattr(state, "match_mode", MATCH_EXACT))
        exclude = _canonical_mode(getattr(state, "mode", "")) == MODE_EXCLUDE
        cache: dict = {}

        if match_mode == MATCH_EXACT:
            selected_cf = {str(term).casefold() for term in selected}

            def _match(text):
                key = text or ""
                cached = cache.get(key, None)
                if cached is not None:
                    return cached
                tokens = [t.strip() for t in key.split("|") if t.strip()]
                hit = any(token.casefold() in selected_cf for token in tokens)
                result = (not hit) if exclude else hit
                cache[key] = result
                return result
        else:
            selected_terms = list(selected)

            def _match(text):
                key = text or ""
                cached = cache.get(key, None)
                if cached is not None:
                    return cached
                tokens = [t.strip() for t in key.split("|") if t.strip()]
                hit = any(
                    project_name_matches(token, term, match_mode)
                    for token in tokens
                    for term in selected_terms
                )
                result = (not hit) if exclude else hit
                cache[key] = result
                return result

        return _match

    def _v2_compute_project_hide_ids(self, records):
        """项目筛选 = 按「识别项目名称」**叶子级**过滤 (owner 口径 2026-06-06)。

        选项目 X → 只显示识别项目名称=X 的叶子行(无需拆分 level0 / 拆分科目行 level3);
        选「(未识别/空)」→ 只显示识别为空的叶子行。某流程被筛掉部分子行时,其一级汇总行
        也隐藏(否则汇总额与所显示子行对不上)。这不违反"金额对得上": 每条显示叶子行金额
        不变, 项目桶合计=其叶子行之和。匹配器与 _v2_apply_filters 的入选判定同源(同一
        `_v2_make_project_matcher` + 同一 `_v2_leaf_recognized_name`), 故入选的流程必有
        ≥1 叶子保留, 不会"入选却整条空"。"""
        try:
            if self._v2_project_filter is None:
                return set()
            state = self._v2_project_filter.state()
            if not state or not getattr(state, "selected_names", None):
                return set()
            eng = self._costflow_split_engine
            if eng is None:
                return set()
            # 仅在有主数据(识别项目名称可解析)时做叶子级隐藏; 无主数据时候选是原始地址
            # token, 记录级筛选已在 _v2_apply_filters 完成, 这里整条显示(保持旧行为)。
            index = getattr(self, "_costflow_projects", None)
            if index is None or not getattr(index, "all", []):
                return set()
            from costflow.services.project_filter_logic import compute_leaf_hide_ids

            matcher = self._v2_make_project_matcher(state)  # text -> 是否显示(已含 排除模式)
            resolver = self._v2_project_resolver()
            if resolver is None:
                from costflow.project_map import ProjectResolver

                resolver = ProjectResolver(index)
            name_by_id = self._v2_recognition_name_by_id()
            from costflow.cost_rollup import project_recognition_row

            def keep_leaf(sr):
                # 两层: 取数叶子(拆分科目行L3/无需拆分行L0)自带识别 → project_recognition_row
                # 返回叶子自身(兼容遗留三层则爬到父拆分项目行)。
                prow = project_recognition_row(sr, eng)
                return matcher(self._v2_leaf_filter_key(prow, resolver, name_by_id))

            rows = []
            for rec in records:
                rows.extend(eng.rows_by_record.get(rec.record_id) or [])
            return compute_leaf_hide_ids(rows, keep_leaf)
        except Exception as e:
            print(f"_v2_compute_project_hide_ids error: {e}")
            return set()

    def _v2_persist_active_filters(self) -> None:
        """保存当前的项目/组合/数据源/表头筛选到 user_prefs，按用户隔离。

        热路径只采集 payload 并延迟写入，避免每次筛选同步读写 JSON。
        """
        if getattr(self, "_costflow_cache", None) is None:
            return
        try:
            self._v2_pending_active_filters_payload = {
                "project": self._v2_collect_project_filter_payload(),
                "combo": self._v2_collect_combo_filter_payload(),
                "source": self._v2_collect_source_filter_payload(),
                "header": self._v2_collect_header_filter_payload(),
            }
            timer = getattr(self, "_v2_active_filter_persist_timer", None)
            if timer is not None:
                timer.start()
            else:
                self._v2_flush_active_filters()
        except Exception as e:
            print(f"_v2_persist_active_filters warning: {e}")

    def _v2_flush_active_filters(self) -> None:
        payload = getattr(self, "_v2_pending_active_filters_payload", None)
        cache = getattr(self, "_costflow_cache", None)
        if cache is None or payload is None:
            return
        try:
            cache.set_user_pref("active_filters", payload)
            self._v2_pending_active_filters_payload = None
        except Exception as e:
            print(f"_v2_flush_active_filters warning: {e}")

    def _v2_collect_project_filter_payload(self) -> dict:
        # 项目筛选不再跨会话记忆 (owner 决定, 2026-06-06)。旧逻辑把一份"全选"
        # 名单快照存进 user_prefs，重启后按"精确匹配"逐个二级行比对，凡项目名不在
        # 旧名单里的二级行被静默隐藏 → 主界面只显示部分项目，与"打开被拆分行"窗口
        # 不一致 (信息失真)。改为永不持久化项目筛选；每次启动都从"无筛选/全显示"
        # 开始。项目筛选本身待专项改造 (见 plan)。
        return {}

    def _v2_collect_combo_filter_payload(self) -> dict:
        cp = getattr(self, "_v2_combo_panel", None)
        if cp is None:
            return {}
        try:
            conds = getattr(cp, "applied_conditions", cp.conditions)()
            serialized = []
            for c in conds:
                d_from = getattr(c, "date_from", None)
                d_to = getattr(c, "date_to", None)
                serialized.append(
                    {
                        "keys": list(getattr(c, "keys", []) or []),
                        "exclude": bool(getattr(c, "exclude", False)),
                        "all_fields": bool(getattr(c, "all_fields", False)),
                        "terms": list(getattr(c, "terms", []) or []),
                        "date_from": d_from.isoformat() if d_from else "",
                        "date_to": d_to.isoformat() if d_to else "",
                    }
                )
            return {
                "conditions": serialized,
                "logic": getattr(cp, "applied_logic", cp.logic)() if hasattr(cp, "logic") else "all",
            }
        except Exception:
            return {}

    def _v2_collect_source_filter_payload(self) -> dict:
        try:
            if getattr(self, "_v2_source_filter_pending", False):
                from copy import deepcopy

                return deepcopy(self._v2_applied_source_filter_payload)
            capture = getattr(self, "_v2_capture_source_filter_selection", None)
            if callable(capture):
                capture()
            source_box = getattr(self, "cmb_source_filter", None)
            status_box = getattr(self, "cmb_status_filter", None)
            return {
                "flow_types": list(source_box.checked_data()) if source_box is not None else [],
                "statuses": list(status_box.checked_data()) if status_box is not None else [],
            }
        except Exception:
            return {}

    def _v2_collect_header_filter_payload(self) -> dict:
        """收集表头筛选 + 多级排序（按视角独立）。"""
        try:
            from costflow.services.grid_filter_sort import (
                serialize_header_filters,
                serialize_header_sorts,
            )

            by_mode_filters = getattr(self, "_v2_header_filters_by_mode", {}) or {}
            filters_out = {}
            for mode_key, filters in by_mode_filters.items():
                serialized = serialize_header_filters(filters or {})
                if serialized:
                    filters_out[str(mode_key)] = serialized
            by_mode_sorts = getattr(self, "_v2_header_sorts_by_mode", {}) or {}
            sorts_out = {}
            for mode_key, sorts in by_mode_sorts.items():
                if not sorts:
                    continue
                sorts_out[str(mode_key)] = serialize_header_sorts(sorts)
            return {"filters": filters_out, "sorts": sorts_out}
        except Exception:
            return {}

    def _v2_restore_active_filters(self) -> None:
        """启动后调用，按持久化的设置还原 4 类筛选。

        仅在首次刷新前调用一次。调用顺序：先恢复数据源 + 表头筛选 + 组合筛选，
        最后恢复项目筛选（最后一步会触发一次完整 _v2_apply_filters）。
        """
        cache = getattr(self, "_costflow_cache", None)
        if cache is None:
            return
        # owner 2026-06-24 一次性迁移: 默认显示全部流程。老用户(及任何已存窄筛选者)首次进入本版本时,
        # 把数据源/状态筛选强制全勾, 覆盖旧持久化的窄选择; 之后尊重用户手动选择。对新用户也置标志,
        # 防其日后自定义筛选被本迁移误重置。
        migrated_now = False
        try:
            if not cache.get_user_pref("show_all_flows_migrated_v1", False):
                self.resetting_filters = True
                try:
                    for box in (
                        getattr(self, "cmb_source_filter", None),
                        getattr(self, "cmb_status_filter", None),
                    ):
                        if box is not None:
                            box.set_all_checked(True)
                finally:
                    self.resetting_filters = False
                cache.set_user_pref("show_all_flows_migrated_v1", True)
                self._v2_persist_active_filters()
                migrated_now = True
        except Exception as e:
            print(f"show_all_flows migration warning: {e}")
        try:
            active = cache.get_user_pref("active_filters", None)
            if not isinstance(active, dict):
                return
            # 迁移当次跳过还原数据源(保持刚强制的全勾), 其余筛选照常还原。
            if not migrated_now:
                self._v2_restore_source_filter(active.get("source", {}) or {})
            self._v2_restore_header_filter(active.get("header", {}) or {})
            self._v2_restore_combo_filter(active.get("combo", {}) or {})
            # 项目筛选不再恢复 (不跨会话记忆, owner 决定 2026-06-06)；忽略历史
            # 持久化的 "project" 名单，避免旧"全选"快照隐藏新项目的二级行。
        except Exception as e:
            print(f"_v2_restore_active_filters warning: {e}")

    def _v2_restore_source_filter(self, payload: dict) -> None:
        def _apply(box, allowed_values):
            if box is None or allowed_values is None:
                return
            allowed = set(allowed_values)
            model = box.model()
            for row in range(model.rowCount()):
                item = model.item(row)
                if item is None:
                    continue
                data = item.data()
                state = Qt.CheckState.Checked if data in allowed else Qt.CheckState.Unchecked
                item.setData(state, Qt.ItemDataRole.CheckStateRole)
            box.refresh_text()

        try:
            self.resetting_filters = True
            _apply(getattr(self, "cmb_source_filter", None), payload.get("flow_types"))
            _apply(getattr(self, "cmb_status_filter", None), payload.get("statuses"))
            self._v2_source_filter_pending = False
            self._v2_capture_source_filter_selection()
        except Exception as e:
            print(f"_v2_restore_source_filter warning: {e}")
        finally:
            self.resetting_filters = False

    def _v2_restore_header_filter(self, payload: dict) -> None:
        try:
            from costflow.services.grid_filter_sort import (
                deserialize_header_filters,
                deserialize_header_sorts,
            )

            filters_data = payload
            sorts_data = {}
            if isinstance(payload, dict) and ("filters" in payload or "sorts" in payload):
                filters_data = payload.get("filters", {}) or {}
                sorts_data = payload.get("sorts", {}) or {}
            restored_filters = {}
            for mode_key, filters in (filters_data or {}).items():
                if not isinstance(filters, dict):
                    continue
                specs = deserialize_header_filters(filters)
                if specs:
                    restored_filters[str(mode_key)] = specs
            self._v2_header_filters_by_mode = restored_filters
            restored_sorts = {}
            for mode_key, entries in (sorts_data or {}).items():
                ordered = deserialize_header_sorts(entries)
                if ordered:
                    restored_sorts[str(mode_key)] = ordered
            self._v2_header_sorts_by_mode = restored_sorts
            if self._v2_view_mode is not None:
                self._v2_load_header_state_for_mode(self._v2_view_mode)
        except Exception as e:
            print(f"_v2_restore_header_filter warning: {e}")

    def _v2_resolve_header_owner(self, state_owner=None):
        return state_owner if state_owner is not None else self

    def _v2_owner_header_filters(self, owner) -> dict:
        if hasattr(owner, "_header_filters"):
            return owner._header_filters()
        filters = getattr(owner, "_v2_grid_header_filters", None)
        if filters is None:
            owner._v2_grid_header_filters = {}
            return owner._v2_grid_header_filters
        return filters

    def _v2_owner_header_sorts(self, owner) -> dict:
        if hasattr(owner, "_header_sorts"):
            return owner._header_sorts()
        sorts = getattr(owner, "_v2_grid_header_sorts", None)
        if sorts is None:
            owner._v2_grid_header_sorts = {}
            return owner._v2_grid_header_sorts
        return sorts

    def _v2_owner_base_rows(self, owner, grid) -> list:
        if hasattr(owner, "_base_rows"):
            return list(owner._base_rows)
        if str(getattr(getattr(self, "_v2_view_mode", None), "value", "")) == "flow":
            complete = getattr(self, "_v2_flow_base_is_complete", None)
            if callable(complete) and complete():
                return canonical_row_sequence(getattr(self, "_v2_cloud_flow_base_rows", None) or ())
        cached = getattr(self, "_v2_base_grid_rows", None)
        if cached is not None:
            return list(cached)
        return list(grid.grid_model().rows())

    def _v2_owner_on_header_changed(self, owner) -> None:
        if hasattr(owner, "apply_local_filter"):
            owner.apply_local_filter()
            if hasattr(owner, "_persist_header_state_for_mode"):
                owner._persist_header_state_for_mode()
            return
        self._v2_remember_header_state_for_mode()
        self._v2_apply_header_filters()
        self._v2_persist_active_filters()

    def _v2_show_grid_header_menu(
        self,
        col_key: str,
        global_pos,
        *,
        grid=None,
        state_owner=None,
    ) -> None:
        """Open the Excel-style sort + filter menu under the clicked header."""
        target_grid = grid if grid is not None else self._v2_dyn_grid
        if target_grid is None:
            return
        if state_owner is None:
            require_complete = getattr(self, "_v2_require_complete_flow", None)
            if callable(require_complete) and require_complete(
                lambda: self._v2_show_grid_header_menu(
                    col_key,
                    global_pos,
                    grid=grid,
                    state_owner=state_owner,
                )
            ):
                return
        owner = self._v2_resolve_header_owner(state_owner)
        try:
            from costflow.views.excel_header_menu import SORT_NONE, ExcelHeaderMenu
            from costflow.views.grid_columns import COLUMN_BY_KEY, column_title
        except Exception as e:
            print(f"_v2_show_grid_header_menu import warning: {e}")
            return
        col = COLUMN_BY_KEY.get(col_key)
        if col is None:
            for grid_col in target_grid.grid_model().columns():
                if grid_col.key == col_key:
                    col = grid_col
                    break
        if col is None:
            return
        values = []
        seen = set()
        colors = []
        seen_color = set()
        # Bug①：列筛选要递进 (Excel/WPS)。候选值/颜色取自"已通过其它列筛选"的行，
        # 否则用户会勾到当前视图里不存在的值，两个筛选一 AND 就全空了。
        candidate_rows = self._v2_owner_base_rows(owner, target_grid)
        existing_filters = self._v2_owner_header_filters(owner)
        choice_cache = None
        if owner is self and target_grid is self._v2_dyn_grid and getattr(self._v2_view_mode, "value", "") == "flow":
            projection = self.__dict__.get("_v2_flow_display_projection")
            snapshot = self.__dict__.get("_v2_cloud_snapshot")
            if (projection is not None and projection["snapshot"] is snapshot and not projection.get("dirty_row_ids")
                    and self._v2_flow_projection_reuse_key(snapshot) == projection["key"]
                    and (candidate_rows is projection["base_rows"] or len(candidate_rows) == len(projection["base_rows"])
                         and all(x is y for x, y in zip(candidate_rows, projection["base_rows"], strict=True)))):
                choice_cache = projection.setdefault("header_choices", {})
        choice_key = (projection["key"][-1], col_key) if choice_cache is not None else None
        saved = choice_cache.get(choice_key) if choice_cache is not None else None
        if saved is not None:
            values, colors = saved
        else:
            if owner is self and self._v2_cloud_authority_active():
                view_key = self._v2_view_mode.value
                state = self._v2_cloud_panel_filter_state(view_key)
                if state[0] is not None or any(state[1:4]):
                    matching = self._v2_cloud_panel_matching_row_ids(candidate_rows, view_key, state)
                    candidate_rows = [row for row in candidate_rows if str(row.row_id) in matching]
            try:
                from costflow.services.grid_filter_sort import cascading_rows

                column_keys = {c.key for c in target_grid.grid_model().columns()}
                if not isinstance(candidate_rows, ReadyCanonicalRows) or any(k != col_key for k in existing_filters):
                    candidate_rows = cascading_rows(
                        candidate_rows, existing_filters, col_key, column_keys=column_keys
                    )
            except Exception as e:
                choice_cache = None
                print(f"_v2_show_grid_header_menu cascade warning: {e}")
            ready = getattr(candidate_rows[0], "ready", None) if choice_cache is not None and candidate_rows else None
            choices = ready.header_choices(candidate_rows, col_key) if ready is not None else None
            if choices is not None:
                values, colors = choices
            else:
                for row in candidate_rows:
                    cell_values = getattr(row, "cells", row if isinstance(row, Mapping) else {})
                    v = cell_values.get(col_key, "") if isinstance(cell_values, Mapping) else ""
                    if v is not None:
                        sv = str(v)
                        if sv not in seen:
                            seen.add(sv)
                            values.append(sv)
                    # 收集该列出现过的背景色，供"颜色筛选"标签页 (Excel 式)。
                    bg = getattr(row, "cell_backgrounds", None)
                    cv = str((bg or {}).get(col_key, "") or "") if isinstance(bg, dict) else ""
                    if cv not in seen_color:
                        seen_color.add(cv)
                        colors.append(cv)
            if choice_cache is not None:
                if len(choice_cache) >= 6:
                    del choice_cache[next(iter(choice_cache))]
                choice_cache[choice_key] = (tuple(values), tuple(colors))
        header_sorts = self._v2_owner_header_sorts(owner)
        current_sort = header_sorts.get(col_key, SORT_NONE)
        dlg = ExcelHeaderMenu(
            col_key,
            column_title(col.key, col.label),
            values,
            current_sort=current_sort,
            current_spec=existing_filters.get(col_key),
            candidate_colors=colors,
            parent=self,
        )
        try:
            dlg.position_at(global_pos)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            spec = dlg.result_spec()
        finally:
            dlg.deleteLater()
        header_filters = self._v2_owner_header_filters(owner)
        if spec.cleared or spec.is_empty():
            header_filters.pop(col_key, None)
            header_sorts.pop(col_key, None)
        else:
            header_filters[col_key] = spec
            if spec.sort:
                header_sorts[col_key] = spec.sort
            else:
                header_sorts.pop(col_key, None)
        self._v2_owner_on_header_changed(owner)

    def _v2_restore_combo_filter(self, payload: dict) -> None:
        cp = getattr(self, "_v2_combo_panel", None)
        if cp is None:
            return
        conds = payload.get("conditions") or []
        if not conds:
            return
        try:
            from datetime import date as _date

            from costflow.views.combo_filter import LOGIC_ANY, ComboCondition

            try:
                cp.blockSignals(True)
                for r in list(cp._rows):
                    cp.remove_row(r)
                rows = []
                for _ in conds:
                    rows.append(cp.add_row())
                for row_widget, cond_dict in zip(rows, conds, strict=False):
                    d_from_s = cond_dict.get("date_from", "")
                    d_to_s = cond_dict.get("date_to", "")
                    d_from = _date.fromisoformat(d_from_s) if d_from_s else None
                    d_to = _date.fromisoformat(d_to_s) if d_to_s else None
                    cond = ComboCondition(
                        keys=list(cond_dict.get("keys", []) or []),
                        exclude=bool(cond_dict.get("exclude", False)),
                        all_fields=bool(cond_dict.get("all_fields", False)),
                        terms=list(cond_dict.get("terms", []) or []),
                        date_from=d_from,
                        date_to=d_to,
                    )
                    row_widget.restore(cond)
                logic_pref = str(payload.get("logic", "all"))
                if hasattr(cp, "btn_logic"):
                    cp.btn_logic.setChecked(logic_pref == LOGIC_ANY)
                cp.apply()
            finally:
                cp.blockSignals(False)
        except Exception as e:
            print(f"_v2_restore_combo_filter warning: {e}")

    def _v2_restore_project_filter(self, payload: dict) -> None:
        pf = getattr(self, "_v2_project_filter", None)
        if pf is None:
            return
        try:
            from costflow.constants import (
                EMPTY_PROJECT_BUCKET_ID,
                LEGACY_EMPTY_PROJECT_LABEL,
                LEGACY_UNMATCHED_PROJECT_LABEL,
                UNMATCHED_PROJECT_BUCKET_ID,
            )

            legacy_identities = {
                LEGACY_EMPTY_PROJECT_LABEL: EMPTY_PROJECT_BUCKET_ID,
                LEGACY_UNMATCHED_PROJECT_LABEL: UNMATCHED_PROJECT_BUCKET_ID,
            }
            names = [
                legacy_identities.get(str(name), str(name))
                for name in (payload.get("selected_names") or [])
            ]
            if names:
                pf.set_confirmed_names(names, emit=True)
        except Exception as e:
            print(f"_v2_restore_project_filter warning: {e}")

    def _v2_apply_header_filters(self) -> None:
        """Apply column-header sort + filter specs to the grid in-place."""
        if self._v2_dyn_grid is None:
            return
        rows = list(
            getattr(self, "_v2_base_grid_rows", None) or self._v2_dyn_grid.grid_model().rows()
        )
        filter_scope = None
        try:
            from costflow.services.grid_filter_sort import derive_cost_code_filter_scope
            from costflow.views.grid_columns import ViewMode

            if getattr(self, "_v2_view_mode", None) == ViewMode.COST_CODE:
                external_check = getattr(
                    self, "_v2_cost_code_external_filter_active", None
                )
                filter_scope = derive_cost_code_filter_scope(
                    rows,
                    getattr(self, "_v2_grid_header_filters", {}) or {},
                    external_filter_active=(
                        bool(external_check()) if callable(external_check) else False
                    ),
                )
        except Exception as e:
            print(f"header selection scope warning: {e}")
        rows = self._v2_apply_header_filters_to_rows(rows)
        self._v2_dyn_grid.set_rows(rows)
        self._v2_dyn_grid.grid_model()._costflow_filter_scope = filter_scope
        try:
            from costflow.views.presenter import build_footer_row

            footer = build_footer_row(
                rows, self._v2_dyn_grid.grid_model().columns(), self._v2_view_mode
            )
            self._v2_dyn_grid.set_footer_row(footer)
        except Exception as e:
            print(f"header footer rebuild warning: {e}")
        self._v2_update_header_markers()
        self._v2_update_filter_status_label()
        self.update_data_stats()

    def _v2_update_header_markers(self) -> None:
        if self._v2_dyn_grid is None:
            return
        filters = getattr(self, "_v2_grid_header_filters", {}) or {}
        sorts = getattr(self, "_v2_grid_header_sorts", {}) or {}
        marked = set(filters.keys()) | set(sorts.keys())
        try:
            self._v2_dyn_grid.set_marked_header_keys(marked)
        except Exception as e:
            print(f"_v2_update_header_markers warning: {e}")
        self._v2_update_sort_status_label()

    def _v2_update_sort_status_label(self) -> None:
        lbl = getattr(self, "_v2_sort_status", None)
        if lbl is None:
            return
        sorts = getattr(self, "_v2_grid_header_sorts", {}) or {}
        if not sorts:
            lbl.setText(_ui_t("dlg.scoped.sort.none"))
            lbl.setStyleSheet("color:#5f6368;")
            lbl.setToolTip(_ui_t("status.sort.none_tip"))
            return
        try:
            from costflow.views.grid_columns import column_title

            cols = self._v2_dyn_grid.grid_model().columns() if self._v2_dyn_grid else []
            label_by_key = {c.key: column_title(c.key, c.label) for c in cols}
        except Exception:
            label_by_key = {}
        parts = []
        for i, (key, direction) in enumerate(sorts.items(), start=1):
            arrow = "▲" if direction != "desc" else "▼"
            parts.append(f"{i}.{label_by_key.get(key, key)}{arrow}")
        lbl.setText(_ui_t("status.sort.active").format(parts=" → ".join(parts)))
        lbl.setStyleSheet("color:#1A3A6C;font-weight:bold;")
        lbl.setToolTip(_ui_t("ui.chrome.multi_level_sort_priority_left_to_right_click_clear_sort_on_the_right_to_remove_all_sorts_at_once"))

    def _v2_clear_all_header_sorts(self) -> None:
        """清空当前视角的全部多级排序条件并立即刷新。"""
        try:
            self._v2_grid_header_sorts = {}
            self._v2_remember_header_state_for_mode()
            self._v2_apply_header_filters()
            self._v2_persist_active_filters()
            self._v2_update_filter_status_label()
        except Exception as e:
            print(f"_v2_clear_all_header_sorts warning: {e}")

    def _v2_clear_all_header_filters(self) -> None:
        """Clear only column-header filters for the active view (keep sorts)."""
        try:
            self._v2_grid_header_filters = {}
            self._v2_remember_header_state_for_mode()
            self._v2_apply_header_filters()
            self._v2_persist_active_filters()
            self._v2_update_filter_status_label()
        except Exception as e:
            print(f"_v2_clear_all_header_filters warning: {e}")

    def _v2_update_filter_status_label(self) -> None:
        """Refresh the grid-bar label summarising active view filters."""
        lbl = getattr(self, "_v2_filter_status", None)
        if lbl is None:
            return
        parts: list[str] = []
        pf = getattr(self, "_v2_project_filter", None)
        if pf is not None:
            try:
                state = pf.state()
                names = getattr(state, "selected_names", set()) or set()
                if names:
                    parts.append(_ui_t("status.filter.part_projects").format(count=len(names)))
            except Exception:
                pass
        cp = getattr(self, "_v2_combo_panel", None)
        if cp is not None:
            try:
                cond_count = len([c for c in getattr(cp, "applied_conditions", cp.conditions)() if not c.is_empty()])
                if cond_count:
                    parts.append(_ui_t("status.filter.part_combos").format(count=cond_count))
            except Exception:
                pass
        header_filters = getattr(self, "_v2_grid_header_filters", {}) or {}
        if header_filters:
            parts.append(_ui_t("status.filter.part_headers").format(count=len(header_filters)))
        header_sorts = getattr(self, "_v2_grid_header_sorts", {}) or {}
        if header_sorts:
            parts.append(_ui_t("status.filter.part_sorts").format(count=len(header_sorts)))
        display_state = getattr(self, "_v2_summary_display_filter", None)
        if display_state and any(
            getattr(display_state, attr, None)
            for attr in ("cost_owners", "project_types", "project_ids")
        ):
            parts.append(_ui_t("status.filter.part_summary_display"))
        if not parts:
            lbl.setText(_ui_t("dlg.scoped.filter.none"))
            lbl.setStyleSheet("color:#5f6368;")
            lbl.setToolTip(_ui_t("ui.chrome.no_additional_filters_configured_click_view_filters_to_see_details"))
            return
        lbl.setText(_ui_t("status.filter.active").format(parts=" · ".join(parts)))
        lbl.setStyleSheet("color:#1A3A6C;font-weight:bold;")
        lbl.setToolTip(_ui_t("status.filter.active_tip"))

    def _v2_clear_all_view_filters(self) -> None:
        """Clear combo/header/summary-display filters for the active view."""
        try:
            self._v2_grid_header_filters = {}
            self._v2_grid_header_sorts = {}
            self._v2_remember_header_state_for_mode()
            self.column_filters = {}
            if self._v2_combo_panel is not None:
                try:
                    self._v2_combo_panel.blockSignals(True)
                    self._v2_combo_panel.clear()
                finally:
                    self._v2_combo_panel.blockSignals(False)
            if hasattr(self, "_v2_clear_summary_display_filter"):
                self._v2_clear_summary_display_filter(refresh=False)
            self._v2_apply_filters()
            self._v2_persist_active_filters()
            self._v2_update_filter_status_label()
        except Exception as e:
            print(f"_v2_clear_all_view_filters warning: {e}")

    def _v2_apply_header_filters_to_rows(self, rows, *, isolate_result=False, apply_flash=True):
        """Apply persisted v2 header filters/sorts to freshly built GridRows."""
        # R13: 本次导入/更新新增的流程行短暂标色(就地改 background, 须在下方提前 return 之前)。
        if apply_flash and not isolate_result and hasattr(self, "_v2_apply_import_flash"):
            self._v2_apply_import_flash(rows)
        from costflow.services.grid_filter_sort import apply_header_state_to_hierarchy

        def finish(selected):
            if isolate_result:
                from copy import deepcopy

                selected = deepcopy(selected)
                if apply_flash and hasattr(self, "_v2_apply_import_flash"):
                    self._v2_apply_import_flash(selected)
            return selected

        filters = getattr(self, "_v2_grid_header_filters", {}) or {}
        sorts = getattr(self, "_v2_grid_header_sorts", {}) or {}
        if not filters and not sorts:
            return finish(rows)
        try:
            current_keys = {
                c.key
                for c in (self._v2_dyn_grid.grid_model().columns() if self._v2_dyn_grid else [])
            }
        except Exception:
            current_keys = set()
        columns = self._v2_dyn_grid.grid_model().columns() if self._v2_dyn_grid else []
        if isinstance(rows, ReadyCanonicalRows):
            selected = rows.select_flat_column(filters, sorts, current_keys)
            if selected is not None:
                return finish(self._v2_keep_just_added_ledger_rows(rows, selected))
        result = apply_header_state_to_hierarchy(
            rows,
            filters,
            sorts,
            column_keys=current_keys or None,
            aggregate_keys={
                column.key
                for column in columns
                if bool(getattr(column, "is_amount", False))
                and not bool(getattr(column, "is_percent", False))
            },
        )
        # 条 26: 合同台账筛选态下, 刚新增的合同行即使不匹配当前筛选也要保留显示(供在简约界面编辑)。
        return finish(self._v2_keep_just_added_ledger_rows(rows, result))

    def _v2_keep_just_added_ledger_rows(self, all_rows, filtered_rows):
        """条 26: 把刚新增、被当前列筛选挡掉的合同台账行补回筛选结果末尾, 使其在简约界面里可编辑。"""
        try:
            just = getattr(self, "_v2_ledger_just_added", None)
        except RuntimeError:  # 未初始化 stub: getattr 缺属性抛 RuntimeError
            return filtered_rows
        if not just:
            return filtered_rows
        try:
            from costflow.views.grid_columns import ViewMode

            if getattr(self, "_v2_view_mode", None) != ViewMode.CONTRACT_LEDGER:
                return filtered_rows
        except Exception:
            return filtered_rows
        shown = {getattr(r, "row_id", None) for r in filtered_rows}

        def _cid(r):
            return str((getattr(r, "raw_cells", {}) or {}).get("contract_id") or "")

        extra = [
            r
            for r in all_rows
            if getattr(r, "row_id", None) not in shown and _cid(r) in just
        ]
        if not extra:
            return filtered_rows
        # 条 26 修正(owner 2026-06-21): 把刚新增、被筛选挡掉的明细行插到【它合同那一块之后】, 不再甩到
        # 整列表末尾(否则新行脱离合同块, 用户在合同处看不到, 合并渲染也断)。
        result = list(filtered_rows)
        for r in extra:
            cid_r = _cid(r)
            pos = None
            for i, x in enumerate(result):
                if _cid(x) == cid_r:
                    pos = i
            if pos is None:
                result.append(r)  # 整份合同都被筛掉 → 退而追加末尾(至少不丢)
            else:
                result.insert(pos + 1, r)
        return result

    def _v2_ledger_mark_just_added(self, contract_id) -> None:
        """条 26: 标记刚在合同台账新增的合同(或新增明细的合同), 使其行在当前列筛选下也显示供编辑。"""
        cid = str(contract_id or "").strip()
        if not cid:
            return
        try:
            # PyQt 未初始化 stub 上 getattr 缺属性会抛 RuntimeError(非 AttributeError) → 容错跳过。
            just = getattr(self, "_v2_ledger_just_added", None)
        except RuntimeError:
            return
        if not just:
            just = set()
            self._v2_ledger_just_added = just
        just.add(cid)

    def apply_filters(self):
        start = time.perf_counter()
        _pc = time.perf_counter
        context = self.current_filter_context()
        _t_ctx = _pc()
        filtered = []
        for record in self.all_records:
            if not self.accepts_primary_filters(record, context):
                continue
            if not self.accepts_column_filters(record):
                continue
            filtered.append(record)
        _t_loop = _pc()
        if self._v2_dyn_grid is not None:
            self.filtered_records = filtered
            # 修#3: 失效 download_controller 的 record_id→record dict, 让它下次 lazy 重建
            self._download_records_by_id = None
            self.update_data_stats()
            _t_stats = _pc()
            self.update_selection_stats()
            _t_sel = _pc()
            self.check_ready()
            _t_ready = _pc()
            # owner 2026-06-23: apply_filters(legacy_filter.primary_only) 在多用户并发时偶发冻 45-94s,
            # 但 WAL 大小(实测 664MB 仍 50ms 读)、纯 GIL 抢占(实测仅 2-6x)都已被排除。加分段计时, 只在
            # 慢(>800ms)时记一行 BREAKDOWN, 直接定位那几十秒耗在 ctx/loop(扫25718行)/stats(状态栏指纹)/
            # sel(选区统计)/ready 的哪一段——用户机日志一回来就能精准下手, 不再靠猜。
            if (_t_ready - start) * 1000.0 > 800:
                self._v2_perf(
                    "legacy_filter.BREAKDOWN",
                    start,
                    ctx_ms=int((_t_ctx - start) * 1000),
                    loop_ms=int((_t_loop - _t_ctx) * 1000),
                    stats_ms=int((_t_stats - _t_loop) * 1000),
                    sel_ms=int((_t_sel - _t_stats) * 1000),
                    ready_ms=int((_t_ready - _t_sel) * 1000),
                    records=len(filtered),
                )
            self._v2_perf("legacy_filter.primary_only", start, records=len(filtered))
            if not getattr(self, "_v2_in_apply", False):
                self._v2_in_apply = True
                try:
                    self._v2_apply_filters()
                finally:
                    self._v2_in_apply = False
            return
        if self.group_by_cost_code:
            filtered.sort(
                key=lambda item: (
                    clean_text(item.get("cost_code", "")).casefold(),
                    clean_text(item.get("process_id", "")),
                )
            )
            display_records = self.records_with_cost_subtotals(filtered)
        else:
            self.apply_sort_columns(filtered)
            display_records = filtered
        self.filtered_records = filtered
        self.table_model.set_records(display_records)
        self.refresh_table_row_heights()
        self.update_selected_doors_label()
        self.update_data_stats()
        self.update_selection_stats()
        self.check_ready()
        # Batch A4: re-run the v2 filter chain so the new grid stays in sync
        # with every legacy filter change. Guard so we don't loop during the
        # initial _on_v2_loaded flow (which calls both explicitly).
        if self._v2_dyn_grid is not None and not getattr(self, "_v2_in_apply", False):
            self._v2_in_apply = True
            try:
                self._v2_apply_filters()
            finally:
                self._v2_in_apply = False
        self._v2_perf("legacy_filter.full", start, records=len(filtered))

    def _v2_update_sort_status_label(self) -> None:
        from costflow.services.i18n import current_language, t
        from costflow.views.grid_columns import column_title_for_language

        lbl = getattr(self, "_v2_sort_status", None)
        if lbl is None:
            return
        sorts = getattr(self, "_v2_grid_header_sorts", {}) or {}
        if not sorts:
            lbl.setText(t("status.sort.none"))
            lbl.setStyleSheet("color:#5f6368;")
            lbl.setToolTip(t("status.sort.none_tip"))
            return
        try:
            cols = self._v2_dyn_grid.grid_model().columns() if self._v2_dyn_grid else []
            language = current_language()
            label_by_key = {
                c.key: column_title_for_language(c.key, c.label, language)
                for c in cols
            }
        except Exception:
            label_by_key = {}
        parts = []
        for i, (key, direction) in enumerate(sorts.items(), start=1):
            arrow = "↑" if direction != "desc" else "↓"
            parts.append(f"{i}.{label_by_key.get(key, key)}{arrow}")
        lbl.setText(t("status.sort.active").format(parts=" -> ".join(parts)))
        lbl.setStyleSheet("color:#1A3A6C;font-weight:bold;")
        lbl.setToolTip(t("status.sort.active_tip"))

    def _v2_update_filter_status_label(self) -> None:
        """Refresh the grid-bar label summarising active view filters."""
        from costflow.services.i18n import t

        lbl = getattr(self, "_v2_filter_status", None)
        if lbl is None:
            return
        parts: list[str] = []
        pf = getattr(self, "_v2_project_filter", None)
        if pf is not None:
            try:
                state = pf.state()
                names = getattr(state, "selected_names", set()) or set()
                if names:
                    parts.append(t("status.filter.part_projects").format(count=len(names)))
            except Exception:
                pass
        cp = getattr(self, "_v2_combo_panel", None)
        if cp is not None:
            try:
                cond_count = len([c for c in getattr(cp, "applied_conditions", cp.conditions)() if not c.is_empty()])
                if cond_count:
                    parts.append(t("status.filter.part_combos").format(count=cond_count))
            except Exception:
                pass
        header_filters = getattr(self, "_v2_grid_header_filters", {}) or {}
        if header_filters:
            parts.append(t("status.filter.part_headers").format(count=len(header_filters)))
        header_sorts = getattr(self, "_v2_grid_header_sorts", {}) or {}
        if header_sorts:
            parts.append(t("status.filter.part_sorts").format(count=len(header_sorts)))
        display_state = getattr(self, "_v2_summary_display_filter", None)
        if display_state and any(
            getattr(display_state, attr, None)
            for attr in ("cost_owners", "project_types", "project_ids")
        ):
            parts.append(t("status.filter.part_summary_display"))
        if not parts:
            lbl.setText(t("status.filter.none"))
            lbl.setStyleSheet("color:#5f6368;")
            lbl.setToolTip(t("status.filter.none_tip"))
            return
        lbl.setText(t("status.filter.active").format(parts=" · ".join(parts)))
        lbl.setStyleSheet("color:#1A3A6C;font-weight:bold;")
        lbl.setToolTip(t("status.filter.active_tip"))

    def jump_to_cell(self, row, col=None):
        if isinstance(row, tuple) and row and row[0] == "v2":
            _, row_id, col_key = row
            self._v2_jump_to_cell(row_id, col_key)
            return
        if self._v2_dyn_grid is not None and isinstance(row, str):
            self._v2_jump_to_cell(row, col)
            return
        index = self.table_model.index(row, col)
        self.table.setCurrentIndex(index)
        self.table.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtCenter)

    def _v2_jump_to_cell(self, row_id, col_key):
        if self._v2_dyn_grid is None:
            return
        model = self._v2_dyn_grid.grid_model()
        row_idx = model.row_for_id(row_id)
        if row_idx is None:
            return
        cols = model.columns()
        try:
            col_idx = next(i for i, c in enumerate(cols) if c.key == col_key)
        except StopIteration:
            col_idx = 0
        index = model.index(row_idx, col_idx)
        self._v2_dyn_grid.setCurrentIndex(index)
        self._v2_dyn_grid.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtCenter)
        self._v2_dyn_grid.setFocus(Qt.FocusReason.OtherFocusReason)

    def show_search_dialog(self):
        if self.search_dialog is None:
            self.search_dialog = SearchDialog(self)
        self.search_dialog.rebind_to_current_grid()
        self.search_dialog.show()
        self.search_dialog.raise_()
        self.search_dialog.activateWindow()
