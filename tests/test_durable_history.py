from __future__ import annotations

import pytest

from business_api.durable_history import (
    CANONICAL_VIEWS,
    DEFAULT_HISTORY_SPECS,
    RETIRED_LOCAL_TABLES,
    archive_manifest,
    classify_history,
    fourteen_view_hashes,
    history_metrics,
    reconcile_delta,
)


def test_delta_only_does_not_overwrite_existing_core_rows() -> None:
    source = [{"id": "a", "amount": 10}, {"id": "b", "amount": 20}]
    target = [{"id": "a", "amount": 999}]
    result = reconcile_delta(
        source,
        target,
        target_name="business_audit_history",
        key_fields=("id",),
        amount_field="amount",
    )
    assert result.missing == ({"id": "b", "amount": 20},)
    assert result.target_count == 1
    assert result.unexplained == 2  # missing row + target amount exceeds source total


def test_retired_tables_cannot_be_migrated_and_view_hashes_cover_14_views() -> None:
    with pytest.raises(ValueError, match="retired"):
        reconcile_delta([], [], target_name="sync_queue", key_fields=("id",))
    hashes = fourteen_view_hashes({"source": [{"id": "s1"}]}, key_fields={"source": ("id",)})
    assert set(hashes) == set(CANONICAL_VIEWS)
    assert "sync_queue" in RETIRED_LOCAL_TABLES


@pytest.mark.parametrize(
    "source_name",
    ["cache", "sync_queue", "sync_runtime", "sync_state", "schema_meta", "conflict_log"],
)
def test_runtime_cache_and_legacy_conflict_sources_fail_closed(source_name: str) -> None:
    spec = DEFAULT_HISTORY_SPECS["audit_log"]

    with pytest.raises(ValueError, match="must not be migrated"):
        classify_history(
            spec.with_source(source_name),
            [{"id": 1, "created_at": 10}],
        )


def test_legacy_conflict_is_archive_manifest_only_with_count_hash_and_time_range() -> None:
    rows = [
        {"id": 1, "entity_key": "A", "created_at": 10.0},
        {"id": 2, "entity_key": "B", "created_at": 20.0},
    ]

    manifest = archive_manifest("conflict_log", rows)

    assert manifest.source_name == "conflict_log"
    assert manifest.archive_only is True
    assert manifest.count == 2
    assert len(manifest.source_hash) == 64
    assert manifest.time_min == "10.0"
    assert manifest.time_max == "20.0"


def test_necessary_business_conflicts_require_explicit_durable_classification() -> None:
    spec = DEFAULT_HISTORY_SPECS["necessary_conflict_history"]

    with pytest.raises(ValueError, match="durable_classification"):
        classify_history(spec, [{"id": "c1", "entity_type": "cell"}])

    records = classify_history(
        spec,
        [
            {
                "id": "c1",
                "entity_type": "cell",
                "entity_key": "42",
                "field_key": "amount",
                "durable_classification": "necessary_business_conflict",
            }
        ],
    )
    metrics = history_metrics(records)
    assert metrics.count == 1
    assert metrics.reference_count == 1
    assert metrics.key_amount == "0"
    assert len(metrics.content_hash) == 64
