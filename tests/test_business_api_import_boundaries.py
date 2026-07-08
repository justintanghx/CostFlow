from __future__ import annotations

import ast
from pathlib import Path


def test_business_api_app_does_not_import_sqlite_repository_at_module_import() -> None:
    tree = ast.parse(Path("business_api/app.py").read_text(encoding="utf-8"))
    top_level_imports = [
        node for node in tree.body if isinstance(node, ast.Import | ast.ImportFrom)
    ]

    assert not any(
        isinstance(node, ast.ImportFrom) and node.module == "sqlite_repository"
        for node in top_level_imports
    )


def test_postgres_repository_does_not_import_desktop_costflow_package() -> None:
    tree = ast.parse(Path("business_api/postgres_repository.py").read_text(encoding="utf-8"))

    assert not any(
        isinstance(node, ast.ImportFrom) and str(node.module or "").startswith("costflow")
        for node in ast.walk(tree)
    )
    assert not any(
        isinstance(node, ast.Import)
        and any(
            alias.name == "costflow" or alias.name.startswith("costflow.") for alias in node.names
        )
        for node in ast.walk(tree)
    )


def test_postgres_read_model_permission_self_uses_auth_metadata() -> None:
    from business_api.models import UserContext
    from business_api.postgres_read_models import PostgresReadModelProvider

    payload = PostgresReadModelProvider("postgresql://example").permission_self(
        user=UserContext(user_id="u1", role="editor", display_name="Test", project_ids=["p1"]),
        project_uid="p1",
    )

    assert payload["user_id"] == "u1"
    assert payload["role"] == "editor"
    assert payload["actions"]["edit_business"]["allowed"] is True
