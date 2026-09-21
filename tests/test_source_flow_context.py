import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from business_api import source_flow_publication as publication
from business_api.read_models import ReadModelUnavailable
from business_api.runtime_snapshots import _runtime_project_row_counts


@pytest.mark.parametrize("selected,total_count", [((), 3), (("A", "B"), 2)])
def test_source_context_counts_match_full_reader(monkeypatch, selected, total_count):
    """Organization rows may include an unrecognized row and an empty project."""
    projects = ("A", "B")
    scope = SimpleNamespace(org_id="local", scope_key="__org__", project_ids=selected, scope_hash="scope")
    summary = {"scope": {"authorized_project_ids": list(projects)}, "flow_count": total_count}
    head = {"edit_context": {"payload_metadata": {"total_count": total_count, "shared_refs": {},
        "presentation": {"metadata": {"scope_status_summary": summary,
            "authoritative_footer": {"values": {"flow_amount": 20, "split_amount": 20}}}}}}}
    totals = {"flow_count": total_count, "values": {"flow_amount": 20, "split_amount": 20}}
    changes = {"scope": {"before_rows": [], "deletes": [], "upserts": [],
        "source_totals_before": totals, "source_totals_after": totals}}

    class Cursor:
        def __init__(self):
            self.count_queries = []

        async def execute(self, sql, params=()):
            if "count(*) as row_count" in sql:
                self.count_queries.append((sql, params))

        async def fetchone(self):
            return {"output_revision": 2, "created_at": datetime(2026, 9, 21, tzinfo=UTC)}

        async def fetchall(self):
            return [{"recognized_project_id": "A", "row_count": 2}]

    async def candidates(cur, *, org_id, project_scopes):
        assert org_id == "local" and project_scopes == (projects,)
        return {projects: {}}

    async def facts(cur, build, **kwargs):
        return None, None, [], {"complete": True}

    monkeypatch.setattr(publication, "read_transaction_flow_candidates", candidates)
    monkeypatch.setattr(publication, "_build_with_transaction_reader", facts)
    monkeypatch.setattr(publication, "bind_contract_candidates", lambda *args, **kwargs: None)
    monkeypatch.setattr(publication, "build_flow_only_status_summary", lambda **kwargs: summary)
    cur = Cursor()
    result = asyncio.run(publication.prepare_source_flow_contexts(cur,
        admitted=[(SimpleNamespace(scope=scope), None, head)], changes=changes))["scope"]
    rows = [{"values": {"recognized_project_id": "A"}} for _ in range(2)]
    if not selected:
        rows.append({"values": {"recognized_project_id": ""}})
    expected = _runtime_project_row_counts("flow", rows, projects)
    assert result["authority_evidence"] == {
        "source_complete": True, "empty_query_complete": False, "project_row_counts": expected}
    assert len(cur.count_queries) == 1
    sql, params = cur.count_queries[0]
    assert "org_id=%s and is_leaf=true" in sql
    assert params == ("local", ["A", "B"])
    assert result["context"]["payload_metadata"]["shared_refs"]['["presentation","authority_evidence"]'] == publication._hash(
        result["authority_evidence"])
    if selected:
        head["edit_context"]["payload_metadata"]["total_count"] = 3
        with pytest.raises(ReadModelUnavailable, match="project row counts differ"):
            asyncio.run(publication.prepare_source_flow_contexts(cur,
                admitted=[(SimpleNamespace(scope=scope), None, head)], changes=changes))
