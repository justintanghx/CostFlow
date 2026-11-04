"""Exercise the retained deployed owner/alias bridge through projection."""
import asyncio

import pytest

from business_api.flow_projection_jobs import rebuild_flow_projection
from tests.test_additional_compute_jobs import _unit_dependency_guard  # noqa: F401
from tests.test_leaf_flow_projection_jobs import (
    _cost_code_rows,
    _Cursor,
    _inserted_rows,
    _project_rows,
    _source_row,
)


def owner_cursor(owners):
    source = {**_source_row(), "flow_split_amount": "100", "sw_project_addr": "Project One",
              "sw_cost_code": "01-00-0010", "desc_project": "Project One",
              "desc_details": "Project One"}
    return _Cursor(sources=[source], projects=_project_rows(), cost_codes=_cost_code_rows(),
                   source_owners=owners)


def rebuild(cursor):
    return asyncio.run(rebuild_flow_projection(cursor, {
        "job_id": "owner-alias-projection", "job_type": "rebuild_split_rows",
        "source_key": "speed_lark", "source_batch_id": "batch-7",
    }))


def test_existing_source_owner_alias_survives_split_fix_integration():
    cursor = owner_cursor([{"project_id": "P1", "resolved_project_id": "P2"}])
    rebuild(cursor)
    leaves = [row for row in _inserted_rows(cursor, "business_flow_projection_leaf_rows") if row["is_leaf"]]
    assert len(leaves) == 1
    assert leaves[0]["project_name"] == "Project One"
    assert leaves[0]["recognized_project_id"] == "P2"
    assert leaves[0]["recognized_project_name"] == "Project Two"
    assert leaves[0]["split_amount"] == 100
    assert cursor.sources[0]["sw_project_addr"] == "Project One"


def test_owner_chain_rejects_before_any_projection_leaf_is_written():
    cursor = owner_cursor([{"project_id": "P1", "resolved_project_id": "P2"},
                           {"project_id": "P2", "resolved_project_id": "P1"}])
    with pytest.raises(ValueError, match="project_source_owner_chain"):
        rebuild(cursor)
    assert _inserted_rows(cursor, "business_flow_projection_leaf_rows") == []
