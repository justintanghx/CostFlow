"""CI prepares only the separately named empty budget-preview test database."""

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from scripts import prepare_ci_postgres as prepare

RUNTIME = "postgresql://costflow_business@127.0.0.1:55439/costflow_shadow"
ADMIN = "postgresql://postgres@127.0.0.1:55439/costflow_shadow"
BUDGET = "postgresql://costflow_business@127.0.0.1:55439/budget_preview_test"


@pytest.mark.parametrize("target", [
    RUNTIME,
    BUDGET.replace("127.0.0.1", "192.0.2.1"),
    BUDGET.replace("55439", "55440"),
    BUDGET.replace("costflow_business", "postgres"),
    BUDGET + "?options=-csearch_path%3Dother",
    BUDGET + "?hostaddr=192.0.2.1",
])
def test_ci_budget_preview_refuses_different_database_identity_before_connect(monkeypatch, target):
    monkeypatch.setattr(prepare.psycopg, "connect", lambda *args, **kwargs: pytest.fail("unexpected connect"))
    with pytest.raises(RuntimeError, match="budget-preview"):
        prepare.prepare_budget_preview(RUNTIME, ADMIN, target)


@pytest.mark.parametrize("existing", [0, 1])
def test_ci_budget_preview_applies_real_migrations_only_to_empty_fixture(monkeypatch, existing):
    queries = []
    connections = []

    def execute(query):
        queries.append(query)
        value = ("budget_preview_test", "postgres") if "current_database()" in query else (existing,)
        return SimpleNamespace(fetchone=lambda: value)

    def connect(dsn):
        connections.append(prepare.conninfo_to_dict(dsn))
        return nullcontext(SimpleNamespace(execute=execute))

    monkeypatch.setattr(prepare.psycopg, "connect", connect)
    if existing:
        with pytest.raises(RuntimeError, match="empty"):
            prepare.prepare_budget_preview(RUNTIME, ADMIN, BUDGET)
        assert len(queries) == 2
    else:
        prepare.prepare_budget_preview(RUNTIME, ADMIN, BUDGET)
        sql_root = prepare.Path(prepare.__file__).resolve().parents[1] / "business_api" / "sql"
        expected = ["020_secure_file_import_runs.sql", "023_import_lifecycle.sql", "024_import_lifecycle_payload.sql"]
        assert queries[2:] == [(sql_root / name).read_text(encoding="utf-8") for name in expected]
    assert connections == [{"user": "postgres", "host": "127.0.0.1", "port": "55439", "dbname": "budget_preview_test"}]
