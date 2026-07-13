from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts import phase9_full_cloud_cutover_rollback as cli


def _args(report: Path) -> list[str]:
    return [
        "--target",
        "staging",
        "--cutover-run-id",
        "run-1",
        "--operator-identity",
        "release-operator",
        "--json-out",
        str(report),
    ]


def test_rollback_cli_dry_run_opens_no_connection(tmp_path: Path) -> None:
    report = tmp_path / "rollback.json"

    assert cli.main(_args(report)) == 0
    assert not report.exists()


def test_rollback_cli_executes_injected_verified_rollback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = tmp_path / "rollback.json"
    calls: list[dict[str, Any]] = []

    def _rollback(connection: Any, **kwargs: Any) -> int:
        calls.append({"connection": connection, **kwargs})
        return 3

    monkeypatch.setattr(cli, "rollback_committed_cutover", _rollback)
    connection = object()

    assert cli.main(_args(report) + ["--execute"], target_connection=connection) == 0
    assert calls == [
        {
            "connection": connection,
            "cutover_run_id": "run-1",
            "operator_identity": "release-operator",
        }
    ]
    assert json.loads(report.read_text(encoding="utf-8"))["restored_rows"] == 3


def test_rollback_cli_requires_explicit_production_confirmation(tmp_path: Path) -> None:
    args = _args(tmp_path / "rollback.json") + ["--execute"]
    args[args.index("staging")] = "prod"

    with pytest.raises(SystemExit, match="requires --i-understand-production"):
        cli.main(args, target_connection=object())
