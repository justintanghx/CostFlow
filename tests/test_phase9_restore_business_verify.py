from __future__ import annotations

import json
import sys
from io import StringIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_restore_business_verify as mod  # noqa: E402


class _Connection:
    def __init__(self, table_count: int) -> None:
        self.table_count = table_count

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def execute(self, sql: str):
        assert "n.nspname = 'public'" in sql
        return self

    def fetchone(self):
        return (self.table_count,)


def test_exact_public_business_table_count_passes_without_rendering_dsn() -> None:
    output = StringIO()

    result = mod.main(
        environ={"COSTFLOW_RESTORE_DSN": "postgresql://private-dsn"},
        connector=lambda _dsn: _Connection(43),
        stdout=output,
    )

    assert result == 0
    evidence = json.loads(output.getvalue())
    assert evidence["status"] == "passed"
    assert evidence["business_table_count"] == 43
    assert "private-dsn" not in output.getvalue()


def test_wrong_business_table_count_fails_closed() -> None:
    output = StringIO()

    result = mod.main(
        environ={"COSTFLOW_RESTORE_DSN": "postgresql://private-dsn"},
        connector=lambda _dsn: _Connection(42),
        stdout=output,
    )

    assert result == 5
    assert json.loads(output.getvalue())["status"] == "failed"


def test_missing_dsn_fails_before_connecting() -> None:
    output = StringIO()

    result = mod.main(
        environ={},
        connector=lambda _dsn: (_ for _ in ()).throw(AssertionError("must not connect")),
        stdout=output,
    )

    assert result == 2
    assert json.loads(output.getvalue())["error_code"] == "restore_dsn_missing"
