"""Regression for real durable-confirm rollback caused by divergent journal IDs."""

import asyncio
from types import SimpleNamespace

import pytest

from business_api import source_contract_rebuild as rebuild
from business_api.source_contract_import import digest


@pytest.mark.parametrize("reset", [None, {"plan_hash": "c" * 64}])
def test_begin_and_terminal_lookup_use_same_scoped_identity(monkeypatch, reset):
    before = {"cloud_contract_ledger": [], "cloud_contract_ledger_lines": [], "cloud_custom_cell_values": []}
    metadata = {
        "mode": rebuild.REPLACE_MODE,
        "source_hash": "a" * 64,
        "expected_ledger_hash": rebuild.ledger_snapshot_hash(before),
    }
    if reset is not None:
        metadata["historical_contract_reset"] = reset
    monkeypatch.setattr(
        "business_api.contract_reset_plan.validate_reset_plan", lambda *a, **k: None
    )

    async def snapshot(*a, **k):
        return before

    monkeypatch.setattr(rebuild, "read_rebuild_snapshot", snapshot)

    class Cursor:
        async def execute(self, query, params=None):
            self.query, self.params = query, params
            if (
                query.startswith("insert into")
                or "insert into business_source_contract_rebuilds" in query
            ):
                self.inserted = params[0]

        async def fetchone(self):
            if "select status" in self.query:
                return None
            if "returning before_snapshot" in self.query:
                return {"before_snapshot": before}
            assert self.params == ("local", self.inserted)
            return {"result": {"applied": True}}

    cur = Cursor()
    state = asyncio.run(
        rebuild.begin_replacement(
            cur,
            SimpleNamespace(source_metadata=metadata),
            user=SimpleNamespace(org_id="local", user_id="u"),
        )
    )
    assert state[0] == cur.inserted
    assert asyncio.run(rebuild.read_replacement_result(cur, metadata, org_id="local")) == {
        "applied": True
    }
    old_id = digest({"source": metadata["source_hash"], "before": metadata["expected_ledger_hash"]})
    assert (state[0] == old_id) is (reset is None)


def test_missing_terminal_receipt_still_fails_closed():
    class Cursor:
        async def execute(self, *args):
            pass

        async def fetchone(self):
            return None

    with pytest.raises(ValueError, match="terminal_result_missing"):
        asyncio.run(
            rebuild.read_replacement_result(
                Cursor(), {"source_hash": "a", "expected_ledger_hash": "b"}, org_id="local"
            )
        )
