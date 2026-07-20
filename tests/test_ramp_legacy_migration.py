from __future__ import annotations

import hashlib

import pytest

from business_api.ramp_legacy_migration import (
    RampLegacyMigrationError,
    plan_initial_ramp_v2_migration,
)


def _parent(link: str) -> str:
    return hashlib.sha256(link.encode("utf-8")).hexdigest()


def _legacy(
    key: str,
    *,
    link: str = "https://ramp.example/txn-1",
    amount: str = "10.00",
    project: str = "",
    manual: bool = False,
) -> dict[str, object]:
    return {
        "record_key": key,
        "identity_version": "",
        "canonical_fields": {
            "url": link,
            "amount": amount,
            "desc_project": project,
            "payee": "Merchant",
            "payer": "Person - 1234",
        },
        "has_manual_overlay": manual,
        "manual_overlay_hash": "m" * 64 if manual else "",
    }


def _incoming(
    *,
    link: str = "https://ramp.example/txn-1",
    amount: str = "10",
    project: str = "",
    fingerprint: str = "f" * 64,
) -> dict[str, object]:
    return {
        "transaction_parent_hash": _parent(link),
        "canonical_fingerprint": fingerprint,
        "canonical_content_hash": "c" * 64,
        "amount": amount,
        "canonical_fields": {
            "receipts_link": link,
            "amount": amount,
            "project": project,
            "merchant_name": "Merchant",
            "user": "Person",
            "card_last_4": "1234",
        },
    }


def test_legacy_manual_duplicate_uses_exact_project_not_position() -> None:
    plan = plan_initial_ramp_v2_migration(
        legacy_rows=[
            _legacy("legacy-blank", project=""),
            _legacy("legacy-manual", project="61 Irving Ave", manual=True),
        ],
        incoming_rows=[
            _incoming(project=""),
            _incoming(project="61 Irving Ave"),
        ],
    )

    assert plan["confirm_allowed"] is True
    manual = next(
        row for row in plan["mappings"] if row["legacy_record_key"] == "legacy-manual"
    )
    assert manual["input_index"] == 1
    assert manual["evidence"] == "exact_legacy_fields"
    assert manual["has_manual_overlay"] is True


def test_legacy_manual_singleton_strong_field_conflict_blocks_confirm() -> None:
    plan = plan_initial_ramp_v2_migration(
        legacy_rows=[_legacy("legacy-manual", project="legacy display", manual=True)],
        incoming_rows=[_incoming(project="new recognized display")],
    )

    assert plan["confirm_allowed"] is False
    assert plan["mappings"] == []
    assert plan["ambiguous_count"] == 1
    assert (
        plan["ambiguous_matches"][0]["reason"]
        == "legacy_manual_singleton_strong_field_conflict"
    )


def test_legacy_manual_singleton_matching_strong_fields_is_mechanical() -> None:
    plan = plan_initial_ramp_v2_migration(
        legacy_rows=[_legacy("legacy-manual", project="61 Irving Ave", manual=True)],
        incoming_rows=[_incoming(project="61 Irving Ave")],
    )

    assert plan["confirm_allowed"] is True
    assert plan["mappings"][0]["legacy_record_key"] == "legacy-manual"
    assert plan["mappings"][0]["evidence"] == "legacy_link_amount_one_to_one"


def test_legacy_manual_duplicate_without_unique_evidence_blocks_confirm() -> None:
    plan = plan_initial_ramp_v2_migration(
        legacy_rows=[
            _legacy("legacy-manual", manual=True),
            _legacy("legacy-other"),
        ],
        incoming_rows=[_incoming(), _incoming()],
    )

    assert plan["confirm_allowed"] is False
    assert plan["ambiguous_count"] == 1
    assert (
        plan["ambiguous_matches"][0]["reason"]
        == "legacy_manual_duplicate_ambiguous"
    )
    assert len(plan["ambiguous_matches"][0]["ambiguity_id"]) == 64
    assert plan["ambiguous_matches"][0]["existing_record_keys"] == [
        "legacy-manual",
        "legacy-other",
    ]


def test_legacy_manual_duplicate_accepts_exact_explicit_pairing() -> None:
    legacy_rows = [
        _legacy("legacy-manual", manual=True),
        _legacy("legacy-other"),
    ]
    incoming_rows = [_incoming(), _incoming()]
    preview = plan_initial_ramp_v2_migration(
        legacy_rows=legacy_rows,
        incoming_rows=incoming_rows,
    )
    ambiguity_id = preview["ambiguous_matches"][0]["ambiguity_id"]

    resolved = plan_initial_ramp_v2_migration(
        legacy_rows=legacy_rows,
        incoming_rows=incoming_rows,
        resolutions=[
            {
                "ambiguity_id": ambiguity_id,
                "pairs": [
                    {
                        "existing_record_key": "legacy-other",
                        "incoming_index": 0,
                    },
                    {
                        "existing_record_key": "legacy-manual",
                        "incoming_index": 1,
                    },
                ],
                "as_new_incoming_indexes": [],
                "retire_existing_record_keys": [],
            }
        ],
    )

    assert resolved["confirm_allowed"] is True
    assert resolved["ambiguous_count"] == 0
    assert resolved["new_count"] == 0
    assert resolved["retire_count"] == 0
    manual = next(
        item
        for item in resolved["mappings"]
        if item["legacy_record_key"] == "legacy-manual"
    )
    assert manual["input_index"] == 1
    assert manual["has_manual_overlay"] is True
    assert manual["manual_overlay_hash"] == "m" * 64
    assert manual["evidence"] == "explicit_legacy_resolution"
    assert manual["resolved_ambiguity_id"] == ambiguity_id
    assert resolved["resolved_ambiguities"][0]["ambiguity_id"] == ambiguity_id


def test_legacy_resolution_can_explicitly_make_new_and_retire_manual_history() -> None:
    legacy_rows = [
        _legacy("legacy-manual", manual=True),
        _legacy("legacy-other"),
    ]
    incoming_rows = [_incoming(), _incoming()]
    preview = plan_initial_ramp_v2_migration(
        legacy_rows=legacy_rows,
        incoming_rows=incoming_rows,
    )

    resolved = plan_initial_ramp_v2_migration(
        legacy_rows=legacy_rows,
        incoming_rows=incoming_rows,
        resolutions=[
            {
                "ambiguity_id": preview["ambiguous_matches"][0][
                    "ambiguity_id"
                ],
                "pairs": [],
                "as_new_incoming_indexes": [0, 1],
                "retire_existing_record_keys": [
                    "legacy-manual",
                    "legacy-other",
                ],
            }
        ],
    )

    assert resolved["confirm_allowed"] is True
    assert resolved["migrated_count"] == 0
    assert resolved["new_count"] == 2
    assert resolved["retire_count"] == 2
    retired_manual = next(
        item
        for item in resolved["retired_legacy_rows"]
        if item["legacy_record_key"] == "legacy-manual"
    )
    assert retired_manual["manual_overlay_hash"] == "m" * 64
    assert retired_manual["manual_overlay_becomes_inactive"] is True


@pytest.mark.parametrize(
    ("resolution_mutator", "error"),
    [
        (
            lambda resolution: resolution.update(
                {"ambiguity_id": "0" * 64}
            ),
            "ramp_legacy_resolution_stale",
        ),
        (
            lambda resolution: resolution["pairs"].pop(),
            "ramp_legacy_resolution_incomplete",
        ),
        (
            lambda resolution: resolution["pairs"].__setitem__(
                1,
                {
                    "existing_record_key": "legacy-manual",
                    "incoming_index": 1,
                },
            ),
            "ramp_legacy_resolution_duplicate_use",
        ),
    ],
)
def test_legacy_resolution_rejects_stale_incomplete_and_duplicate_use(
    resolution_mutator,
    error: str,
) -> None:
    legacy_rows = [
        _legacy("legacy-manual", manual=True),
        _legacy("legacy-other"),
    ]
    incoming_rows = [_incoming(), _incoming()]
    preview = plan_initial_ramp_v2_migration(
        legacy_rows=legacy_rows,
        incoming_rows=incoming_rows,
    )
    resolution = {
        "ambiguity_id": preview["ambiguous_matches"][0]["ambiguity_id"],
        "pairs": [
            {
                "existing_record_key": "legacy-manual",
                "incoming_index": 0,
            },
            {
                "existing_record_key": "legacy-other",
                "incoming_index": 1,
            },
        ],
        "as_new_incoming_indexes": [],
        "retire_existing_record_keys": [],
    }
    resolution_mutator(resolution)

    with pytest.raises(RampLegacyMigrationError, match=error):
        plan_initial_ramp_v2_migration(
            legacy_rows=legacy_rows,
            incoming_rows=incoming_rows,
            resolutions=[resolution],
        )


def test_legacy_resolution_rejects_cross_group_pair() -> None:
    link_a = "https://ramp.example/txn-a"
    link_b = "https://ramp.example/txn-b"
    legacy_rows = [
        _legacy("legacy-a-manual", link=link_a, manual=True),
        _legacy("legacy-a-other", link=link_a),
        _legacy("legacy-b-manual", link=link_b, manual=True),
        _legacy("legacy-b-other", link=link_b),
    ]
    incoming_rows = [
        _incoming(link=link_a),
        _incoming(link=link_a),
        _incoming(link=link_b),
        _incoming(link=link_b),
    ]
    preview = plan_initial_ramp_v2_migration(
        legacy_rows=legacy_rows,
        incoming_rows=incoming_rows,
    )
    ambiguity_a = next(
        item
        for item in preview["ambiguous_matches"]
        if item["transaction_parent_hash"] == _parent(link_a)
    )

    with pytest.raises(
        RampLegacyMigrationError,
        match="ramp_legacy_resolution_cross_group",
    ):
        plan_initial_ramp_v2_migration(
            legacy_rows=legacy_rows,
            incoming_rows=incoming_rows,
            resolutions=[
                {
                    "ambiguity_id": ambiguity_a["ambiguity_id"],
                    "pairs": [
                        {
                            "existing_record_key": "legacy-b-manual",
                            "incoming_index": 0,
                        },
                        {
                            "existing_record_key": "legacy-a-other",
                            "incoming_index": 1,
                        },
                    ],
                    "as_new_incoming_indexes": [],
                    "retire_existing_record_keys": [],
                }
            ],
        )


def test_legacy_resolution_id_is_stale_when_incoming_identity_changes() -> None:
    legacy_rows = [
        _legacy("legacy-manual", manual=True),
        _legacy("legacy-other"),
    ]
    incoming_rows = [_incoming(), _incoming()]
    preview = plan_initial_ramp_v2_migration(
        legacy_rows=legacy_rows,
        incoming_rows=incoming_rows,
    )
    resolution = {
        "ambiguity_id": preview["ambiguous_matches"][0]["ambiguity_id"],
        "pairs": [
            {
                "existing_record_key": "legacy-manual",
                "incoming_index": 0,
            },
            {
                "existing_record_key": "legacy-other",
                "incoming_index": 1,
            },
        ],
        "as_new_incoming_indexes": [],
        "retire_existing_record_keys": [],
    }
    changed_rows = [
        _incoming(fingerprint="a" * 64),
        _incoming(fingerprint="b" * 64),
    ]

    with pytest.raises(
        RampLegacyMigrationError,
        match="ramp_legacy_resolution_stale",
    ):
        plan_initial_ramp_v2_migration(
            legacy_rows=legacy_rows,
            incoming_rows=changed_rows,
            resolutions=[resolution],
        )


def test_non_manual_residual_multiset_can_use_stable_order() -> None:
    plan = plan_initial_ramp_v2_migration(
        legacy_rows=[_legacy("legacy-b"), _legacy("legacy-a")],
        incoming_rows=[_incoming(), _incoming()],
    )

    assert plan["confirm_allowed"] is True
    assert [row["legacy_record_key"] for row in plan["mappings"]] == [
        "legacy-a",
        "legacy-b",
    ]
    assert {row["evidence"] for row in plan["mappings"]} == {
        "non_manual_multiset_ordinal"
    }


def test_unmatched_legacy_retires_and_unmatched_incoming_is_new() -> None:
    plan = plan_initial_ramp_v2_migration(
        legacy_rows=[_legacy("legacy-old", link="https://ramp.example/old")],
        incoming_rows=[_incoming(link="https://ramp.example/new")],
    )

    assert plan["confirm_allowed"] is True
    assert plan["migrated_count"] == 0
    assert plan["new_count"] == 1
    assert plan["retire_count"] == 1
    assert plan["retired_legacy_rows"][0]["legacy_record_key"] == "legacy-old"


def test_unmatched_legacy_manual_row_is_explicit_confirmable_retirement() -> None:
    plan = plan_initial_ramp_v2_migration(
        legacy_rows=[
            _legacy(
                "legacy-manual",
                link="https://ramp.example/old",
                manual=True,
            )
        ],
        incoming_rows=[_incoming(link="https://ramp.example/new")],
    )

    assert plan["confirm_allowed"] is True
    assert plan["ambiguous_matches"] == []
    assert plan["retire_count"] == 1
    assert plan["retired_legacy_rows"] == [
        {
            "kind": "retire_legacy",
            "legacy_record_key": "legacy-manual",
            "manual_overlay_hash": "m" * 64,
            "manual_overlay_becomes_inactive": True,
        }
    ]


def test_initial_occurrence_is_global_within_parent_and_fingerprint() -> None:
    plan = plan_initial_ramp_v2_migration(
        legacy_rows=[],
        incoming_rows=[
            _incoming(),
            _incoming(),
            _incoming(fingerprint="e" * 64),
        ],
    )

    assert [row["occurrence_ordinal"] for row in plan["new_rows"]] == [1, 2, 1]
    assert plan["new_rows"][1]["record_key"].endswith(":occ:2")
