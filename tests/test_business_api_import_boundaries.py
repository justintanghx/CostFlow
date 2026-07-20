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


def test_server_source_identity_matches_existing_desktop_contract() -> None:
    from business_api.source_identity import (
        RAMP_FORM_KEYS,
        RAMP_IDENTITY_VERSION,
        RAMP_SNAPSHOT_MODE,
        SOURCE_PAYMENT_LARK,
        SOURCE_RAMP,
        SOURCE_SPEED_LARK,
        record_id_for_key,
    )
    from costflow import constants
    from costflow.schema import record_id_for_key as desktop_record_id_for_key

    assert SOURCE_SPEED_LARK == constants.SOURCE_SPEED_LARK
    assert SOURCE_PAYMENT_LARK == constants.SOURCE_PAYMENT_LARK
    assert SOURCE_RAMP == constants.SOURCE_RAMP
    assert RAMP_FORM_KEYS == constants.RAMP_FORM_KEYS
    assert RAMP_SNAPSHOT_MODE == constants.RAMP_SNAPSHOT_MODE
    assert RAMP_IDENTITY_VERSION == constants.RAMP_IDENTITY_VERSION
    for record_key in (
        "",
        " ",
        "ramp:txn:" + "a" * 64 + ":line:" + "b" * 64 + ":occ:1",
        "speed_lark:request:REQ-123",
        "付款：测试",
    ):
        assert record_id_for_key(record_key) == desktop_record_id_for_key(
            record_key
        )


def test_ramp_server_modules_use_business_api_source_identity_seam() -> None:
    paths = (
        "business_api/repository.py",
        "business_api/ramp_reconciliation.py",
        "business_api/ramp_legacy_migration.py",
        "business_api/models.py",
        "business_api/file_imports.py",
        "business_api/secure_file_imports.py",
        "business_api/secure_file_import_router.py",
    )
    forbidden = {
        "costflow.constants",
        "costflow.services.source_import_contract",
    }
    for path in paths:
        tree = ast.parse(Path(path).read_text(encoding="utf-8"))
        imported = {
            str(node.module or "")
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
        }
        assert imported.isdisjoint(forbidden), path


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
