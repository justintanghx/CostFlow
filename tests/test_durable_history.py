from __future__ import annotations

import pytest

from business_api.durable_history import (
    CANONICAL_VIEWS,
    RETIRED_LOCAL_TABLES,
    fourteen_view_hashes,
    reconcile_delta,
)


def test_delta_only_does_not_overwrite_existing_core_rows() -> None:
    source = [{"id": "a", "amount": 10}, {"id": "b", "amount": 20}]
    target = [{"id": "a", "amount": 999}]
    result = reconcile_delta(source, target, target_name="business_audit_history", key_fields=("id",), amount_field="amount")
    assert result.missing == ({"id": "b", "amount": 20},)
    assert result.target_count == 1
    assert result.unexplained == 2  # missing row + target amount exceeds source total


def test_retired_tables_cannot_be_migrated_and_view_hashes_cover_14_views() -> None:
    with pytest.raises(ValueError, match="retired"):
        reconcile_delta([], [], target_name="sync_queue", key_fields=("id",))
    hashes = fourteen_view_hashes({"source": [{"id": "s1"}]}, key_fields={"source": ("id",)})
    assert set(hashes) == set(CANONICAL_VIEWS)
    assert "sync_queue" in RETIRED_LOCAL_TABLES
