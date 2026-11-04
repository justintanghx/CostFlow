"""An unallocated source total stays unclassified through the cost-fact seam."""

import json
import sqlite3
from dataclasses import replace

import pytest

from business_api.canonical_cost_facts import canonical_flow_cost_facts_cte
from business_api.leaf_cell_overrides import effective_recognized_code_sql
from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import ProjectIndex, make_project
from costflow.schema import Record
from costflow.services.project_fact_views import _scope_cost_code
from costflow.split_engine import SplitEngine


def unresolved_leaf():
    raw = dict(sw_project_addr="Project A", sw_cost_code="01-00-0000",
               flow_split_amount="40|invalid", amount="100")
    engine = SplitEngine(ProjectIndex([make_project("project-a", "Project A")]),
                         CostCodeIndex([CostCodeEntry(code="01-00-0000", description="General")]))
    return engine.auto_split(Record(record_id=1, excel_row=2, raw=raw, effective=dict(raw)))[0]


def effective_code(row):
    # This shared SQL expression uses standard CASE/CAST/LIKE syntax, so the
    # exact expression can run without a database service in the focused lane.
    # The full PostgreSQL canonical-CTE lane remains a release requirement.
    expression = effective_recognized_code_sql()
    assert expression in canonical_flow_cost_facts_cte()
    with sqlite3.connect(":memory:") as conn:
        return conn.execute(
            "select " + expression + " from (select ? as recognized_cost_code_state, "
            "? as recognized_cost_code, ? as cost_code, ? as warning_flags) leaf",
            (row.recognized_cost_code_state, row.recognized_cost_code, row.cost_code,
             json.dumps(row.warning_flags)),
        ).fetchone()[0]


def test_unresolved_source_total_does_not_reenter_original_cost_bucket():
    row = unresolved_leaf()
    assert row.split_amount == 100 and row.recognized_project_id == "project-a"
    assert row.cost_code == "01-00-0000" and row.recognized_cost_code == ""
    code = effective_code(row)
    assert code == ""
    assert _scope_cost_code(code, {"01-00-0000": {"description": "General"}}) == "(unrecognized)"


@pytest.mark.parametrize("state", ["user", "manual_override"])
@pytest.mark.parametrize("code", ["", "02-00-0000"])
def test_explicit_manual_code_selection_still_wins(state, code):
    row = replace(unresolved_leaf(), recognized_cost_code_state=state, recognized_cost_code=code)
    assert effective_code(row) == code


@pytest.mark.parametrize("flags", [[], ["unknown_cost_code"], ["splitXamountYmappingZunresolved"]])
def test_other_warnings_keep_existing_source_code_fallback(flags):
    row = replace(unresolved_leaf(), warning_flags=flags)
    assert effective_code(row) == "01-00-0000"
