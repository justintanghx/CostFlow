"""Exercise comparison write selection with the real refresh function.

SQL results and external reads are synthetic; no PostgreSQL connection is made.
"""

from types import SimpleNamespace

import pytest

from business_api import dependency_scopes, ledger_comparison_refresh, project_analysis_outputs
from business_api.dependency_scopes import DependencyScope


def _run_immediate(coroutine):
    try:
        coroutine.send(None)
    except StopIteration as completed:
        return completed.value
    finally:
        coroutine.close()
    raise AssertionError("synthetic comparison refresh unexpectedly yielded")


class _ComparisonCursor:
    async def execute(self, sql, params=()):
        statement = " ".join(sql.split())
        if statement.startswith("select ledger.project_id"):
            _org, global_write, projects, _limit = params
            self.selection = global_write, tuple(projects)
            self.rows = [{"project_id": project} for project in ("p1", "p2")
                         if global_write or project in projects]
        elif "from business_financial_ledger_comparisons" in statement:
            # Both ledgers have an obsolete annotation, so selected projects
            # must reach the real refresh loop and call store_comparisons.
            self.rows = [{"row_kind": "flow", "row_id": "obsolete", "status": "pending",
                          "ledger_amount": None, "flow_amount": None, "line_refs": [],
                          "project_names": [], "reason": ""}]
        elif any(table in statement for table in (
                "business_dependency_revisions", "business_project_analysis_heads",
                "business_financial_ledger_flags", "business_financial_ledger_links")):
            self.rows = []
        else:
            raise AssertionError(f"Unexpected comparison SQL: {statement}")

    async def fetchall(self):
        return self.rows


@pytest.mark.parametrize(("scope", "expected", "selection"), [
    (DependencyScope(project_ids=("p1", "p2"), write_project_ids=("p2",),
                     comparison_project_ids=("p2",)), {"p2"}, (False, ("p2",))),
    (DependencyScope(global_write=True, project_ids=("p1", "p2"),
                     comparison_project_ids=("p2",)), {"p2"}, (False, ("p2",))),
    (DependencyScope(global_write=True, project_ids=("p1", "p2"),
                     comparison_project_ids=()), set(), (False, ())),
    (DependencyScope(project_ids=("p2",)), {"p2"}, (False, ("p2",))),
    (DependencyScope(global_write=True, project_ids=("p2",)), {"p1", "p2"},
     (True, ("p2",))),
    (DependencyScope(), set(), (False, ())),
])
def test_comparison_refresh_respects_explicit_writes_and_legacy_scope(
        monkeypatch, scope, expected, selection):
    writes, reads = [], []

    async def lock_scope(_cur, _job):
        return SimpleNamespace(scope=scope, versions=(("global", 1),))

    async def coverage(_cur, read_scope, *, ledger_project_ids):
        assert read_scope is scope  # Preserve the full dependency read closure.
        assert set(ledger_project_ids) == expected
        return {"complete": True}

    async def flow_context(_cur, *, org_id, scope, ledger_project_ids):
        reads.extend(ledger_project_ids)
        return [], [], {}

    async def read_ledger(_cur, project_id, *, org_id):
        assert project_id in expected
        return {"rule_version": ledger_comparison_refresh.RULE_VERSION,
                "ledger_lines": [], "import_context": {}, "flow_content_hash": "",
                "revision": 1}

    async def store(_cur, *, org_id, project_id, revision, rows):
        writes.append(project_id)
        assert rows == []
        return []

    async def checkpoint(*_args, **_kwargs):
        return None

    async def build(_cur, callback):
        return callback(lambda *_args: [])

    monkeypatch.setattr(dependency_scopes, "lock_projection_scope", lock_scope)
    monkeypatch.setattr(ledger_comparison_refresh, "ledger_flow_input_coverage", coverage)
    monkeypatch.setattr(ledger_comparison_refresh, "load_flow_comparison_context", flow_context)
    monkeypatch.setattr(ledger_comparison_refresh, "read_ledger", read_ledger)
    monkeypatch.setattr(ledger_comparison_refresh, "store_comparisons", store)
    monkeypatch.setattr(ledger_comparison_refresh, "checkpoint_job", checkpoint)
    monkeypatch.setattr(project_analysis_outputs, "_build_with_transaction_reader", build)
    cursor, job = _ComparisonCursor(), {}

    changed = _run_immediate(ledger_comparison_refresh.refresh_ledger_comparisons(cursor, job))

    assert changed == expected
    assert set(writes) == expected
    assert len(writes) == len(expected)
    assert set(reads) == expected
    assert cursor.selection == selection
    assert set(job["_ledger_comparison_input_hashes"]) == expected
