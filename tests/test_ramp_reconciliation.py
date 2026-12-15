from __future__ import annotations

import pytest

from business_api.postgres_repository import _source_snapshot_content_hash
from business_api.ramp_reconciliation import (
    RampReconciliationError,
    bind_ramp_reconciliation_plan,
    build_ramp_authoritative_readback,
    plan_ramp_reconciliation,
    scale_manual_leaf_amounts,
    verify_ramp_reconciliation_plan,
)

PARENT = "a" * 64
FINGERPRINT = "b" * 64
CONTENT = "c" * 64
RAW = "d" * 64


def _existing(
    ordinal: int,
    *,
    form_key: str = "other_ramp",
    content_hash: str = CONTENT,
    raw_hash: str = RAW,
    amount: str = "10.00",
    deleted: bool = False,
    manual: bool = False,
) -> dict[str, object]:
    manual_leaves = (
        [
            {"row_id": "leaf-a", "sort_order": 1, "amount": "3.33"},
            {"row_id": "leaf-b", "sort_order": 2, "amount": "3.33"},
            {"row_id": "leaf-c", "sort_order": 3, "amount": "3.34"},
        ]
        if manual
        else []
    )
    return {
        "record_key": (f"ramp:txn:{PARENT}:line:{FINGERPRINT}:occ:{ordinal}"),
        "source_form_key": form_key,
        "transaction_parent_hash": PARENT,
        "canonical_fingerprint": FINGERPRINT,
        "occurrence_ordinal": ordinal,
        "canonical_content_hash": content_hash,
        "raw_row_hash": raw_hash,
        "amount": amount,
        "canonical_fields": {"amount": amount, "memo": "same"},
        "is_deleted": deleted,
        "has_manual_overlay": manual,
        "has_manual_amount_tree": manual,
        "manual_leaves": manual_leaves,
        "manual_overlay_hash": ("e" * 64 if manual else ""),
    }


def _incoming(
    *,
    content_hash: str = CONTENT,
    raw_hash: str = RAW,
    amount: str = "10.00",
) -> dict[str, object]:
    return {
        "transaction_parent_hash": PARENT,
        "canonical_fingerprint": FINGERPRINT,
        "canonical_content_hash": content_hash,
        "raw_row_hash": raw_hash,
        "amount": amount,
        "canonical_fields": {"amount": amount, "memo": "same"},
    }


def test_unknown_raw_column_change_is_audit_only_not_business_change() -> None:
    plan = plan_ramp_reconciliation(
        existing_rows=[_existing(1)],
        incoming_rows=[_incoming(raw_hash="f" * 64)],
        form_key="other_ramp",
    )

    assert plan["confirm_allowed"] is True
    assert plan["business_changed"] is False
    assert plan["counts"]["exact_existing"] == 1
    assert plan["actions"][0]["kind"] == "exact_existing"
    assert plan["actions"][0]["raw_audit_changed"] is True
    assert len(plan["raw_multiset_hash"]) == 64
    assert len(plan["canonical_multiset_hash"]) == 64


def test_reassigned_identical_lines_keep_occurrences_and_audit():
    olds = [_existing(1), _existing(2, manual=True)]
    news = [_incoming(content_hash="9"*64, raw_hash="8"*64) for _ in range(3)]
    for row in olds:
        row["canonical_fields"]["assignee"] = "A"
    for row in news:
        row["canonical_fields"]["assignee"] = "B"
    plan = plan_ramp_reconciliation(existing_rows=olds, incoming_rows=news, form_key="other_ramp")
    assert plan["confirm_allowed"] and plan["counts"]["new"] == 1
    assert [a["occurrence_ordinal"] for a in plan["actions"]] == [2, 1, 3]
    assert all(a["raw_audit_changed"] for a in plan["actions"][:2])
    plan = plan_ramp_reconciliation(existing_rows=olds, incoming_rows=news[:2], form_key="other_ramp")
    assert not plan["business_changed"]
    news[0]["canonical_fields"]["approval_status"] = "approved"
    assert plan_ramp_reconciliation(existing_rows=olds, incoming_rows=news[:2],
                                    form_key="other_ramp")["counts"]["content_change"] == 1


def test_itemized_replacement_keeps_old_manual_tree_on_inactive_source():
    old = _existing(1, manual=True)
    rows = [_incoming(content_hash="1"*64, amount="6.00"), _incoming(content_hash="2"*64, amount="4.00")]
    rows[0]["canonical_fields"]["statement_amount"] = "6.00"
    rows[1]["canonical_fingerprint"] = "d"*64
    plan = plan_ramp_reconciliation(existing_rows=[old], incoming_rows=rows, form_key="other_ramp")
    assert plan["confirm_allowed"] and plan["counts"]["new"] == 2
    assert [a["record_key"] for a in plan["actions"] if a["kind"] == "retire"
            and a["manual_overlay_becomes_inactive"]] == [old["record_key"]]
    assert all(a["record_key"] != old["record_key"] for a in plan["actions"] if a["kind"] == "new")
    rows[1]["amount"] = "3.99"
    assert not plan_ramp_reconciliation(existing_rows=[old], incoming_rows=rows,
                                        form_key="other_ramp")["confirm_allowed"]


def test_bound_line_memo_and_supplier_change_require_recognition():
    from costflow.integrations.ramp_line_evidence import ramp_work

    row = _incoming(raw_hash="1"*64)
    row["source_key"] = "ramp"
    raw = {"Line Memo": "Member - Roofing Materials", "User": "Member",
           "Header Memo": "Ramp Card transactions 01.01.26 to 01.31.26"}
    row["raw_json"] = {"raw_values": raw}
    assert ramp_work(row, "") == "Roofing Materials"
    raw["Line Memo"] = "Member"
    assert ramp_work(row, "") == ""
    raw["Header Memo"] = "Project: 123 Pine Ave"
    assert ramp_work(row, "") == raw["Header Memo"]
    assert plan_ramp_reconciliation(existing_rows=[_existing(1)], incoming_rows=[row],
                                    form_key="other_ramp")["business_changed"]
    raw["Header Memo"] = ""
    raw["Intacct Vendor"] = "Test Vendor"
    assert plan_ramp_reconciliation(existing_rows=[_existing(1)], incoming_rows=[row],
                                    form_key="other_ramp")["business_changed"]


def test_new_occurrence_uses_global_historical_max_across_forms() -> None:
    plan = plan_ramp_reconciliation(
        existing_rows=[
            _existing(1, form_key="other_ramp"),
            _existing(4, form_key="other_ramp", deleted=True),
        ],
        incoming_rows=[_incoming()],
        form_key="construction_ramp",
    )

    action = plan["actions"][0]
    assert action["kind"] == "new"
    assert action["occurrence_ordinal"] == 5
    assert action["record_key"].endswith(":occ:5")


def test_duplicate_reduction_preserves_manual_occurrence_then_lowest_ordinal() -> None:
    plan = plan_ramp_reconciliation(
        existing_rows=[
            _existing(1),
            _existing(2, manual=True),
            _existing(3),
        ],
        incoming_rows=[_incoming(), _incoming()],
        form_key="other_ramp",
    )

    exact_keys = {
        action["record_key"] for action in plan["actions"] if action["kind"] == "exact_existing"
    }
    retired = [action["record_key"] for action in plan["actions"] if action["kind"] == "retire"]
    assert exact_keys == {
        _existing(1)["record_key"],
        _existing(2)["record_key"],
    }
    assert retired == [_existing(3)["record_key"]]
    assert plan["duplicate_multiset"] == [{"canonical_content_hash": CONTENT, "count": 2}]
    assert plan["manual_overlay_impacts"][0]["record_key"] == _existing(2)["record_key"]


def test_exact_tombstone_reappears_with_same_identity_and_manual_overlay() -> None:
    plan = plan_ramp_reconciliation(
        existing_rows=[_existing(7, deleted=True, manual=True)],
        incoming_rows=[_incoming()],
        form_key="other_ramp",
    )

    assert plan["counts"]["reactivate"] == 1
    assert plan["actions"][0]["kind"] == "reactivate"
    assert plan["actions"][0]["record_key"] == _existing(7)["record_key"]


def test_many_to_many_content_change_is_ambiguous_and_blocks_confirm() -> None:
    existing = [
        _existing(1, content_hash="1" * 64),
        _existing(2, content_hash="2" * 64),
    ]
    incoming = [
        _incoming(content_hash="3" * 64),
        _incoming(content_hash="4" * 64),
    ]

    plan = plan_ramp_reconciliation(
        existing_rows=existing,
        incoming_rows=incoming,
        form_key="other_ramp",
    )

    assert plan["confirm_allowed"] is False
    assert plan["counts"]["ambiguous"] == 1
    assert plan["ambiguous_matches"][0]["reason"] == "duplicate_content_change"


def test_explicit_resolution_can_pair_one_row_and_treat_another_as_new() -> None:
    existing = [
        _existing(1, content_hash="1" * 64, manual=True),
        _existing(2, content_hash="2" * 64),
    ]
    incoming = [
        _incoming(content_hash="3" * 64),
        _incoming(content_hash="4" * 64),
    ]
    preview = plan_ramp_reconciliation(
        existing_rows=existing,
        incoming_rows=incoming,
        form_key="other_ramp",
    )
    ambiguity_id = preview["ambiguous_matches"][0]["ambiguity_id"]

    resolved = plan_ramp_reconciliation(
        existing_rows=existing,
        incoming_rows=incoming,
        form_key="other_ramp",
        resolutions=[
            {
                "ambiguity_id": ambiguity_id,
                "pairs": [
                    {
                        "existing_record_key": _existing(1)["record_key"],
                        "incoming_index": 0,
                    }
                ],
                "as_new_incoming_indexes": [1],
                "retire_existing_record_keys": [_existing(2)["record_key"]],
            }
        ],
    )

    assert resolved["confirm_allowed"] is True
    assert resolved["ambiguous_matches"] == []
    assert resolved["counts"]["ambiguous"] == 0
    assert resolved["counts"]["content_change"] == 1
    assert resolved["counts"]["new"] == 1
    assert resolved["counts"]["retire"] == 1
    assert {row["kind"] for row in resolved["actions"]} == {
        "content_change",
        "new",
        "retire",
    }
    assert resolved["resolved_ambiguities"][0]["ambiguity_id"] == ambiguity_id


def test_resolution_must_cover_every_old_and_new_member_exactly_once() -> None:
    existing = [
        _existing(1, content_hash="1" * 64),
        _existing(2, content_hash="2" * 64),
    ]
    incoming = [
        _incoming(content_hash="3" * 64),
        _incoming(content_hash="4" * 64),
    ]
    preview = plan_ramp_reconciliation(
        existing_rows=existing,
        incoming_rows=incoming,
        form_key="other_ramp",
    )

    with pytest.raises(RampReconciliationError, match="ramp_resolution_incomplete"):
        plan_ramp_reconciliation(
            existing_rows=existing,
            incoming_rows=incoming,
            form_key="other_ramp",
            resolutions=[
                {
                    "ambiguity_id": preview["ambiguous_matches"][0]["ambiguity_id"],
                    "pairs": [],
                    "as_new_incoming_indexes": [0],
                    "retire_existing_record_keys": [],
                }
            ],
        )


def test_different_link_parent_is_never_reused_as_same_source_row() -> None:
    incoming = _incoming()
    incoming["transaction_parent_hash"] = "9" * 64

    plan = plan_ramp_reconciliation(
        existing_rows=[_existing(1, manual=True)],
        incoming_rows=[incoming],
        form_key="other_ramp",
    )

    assert [action["kind"] for action in plan["actions"]] == ["new", "retire"]
    assert plan["actions"][0]["record_key"] != _existing(1)["record_key"]
    assert plan["actions"][1]["manual_overlay_becomes_inactive"] is True


def test_amount_only_manual_change_requires_rebase_but_preserves_record_key() -> None:
    incoming = _incoming(content_hash="8" * 64, amount="20.00")
    incoming["canonical_fields"] = {"amount": "20.00", "memo": "same"}

    plan = plan_ramp_reconciliation(
        existing_rows=[_existing(1, manual=True)],
        incoming_rows=[incoming],
        form_key="other_ramp",
    )

    action = plan["actions"][0]
    assert action["kind"] == "amount_only_change"
    assert action["record_key"] == _existing(1)["record_key"]
    assert action["manual_rebase_required"] is True
    assert action["manual_rebase_plan"] == {
        "old_amount": "10.00",
        "new_amount": "20.00",
        "ratio": "2",
        "residual": "0.00",
        "residual_row_id": "leaf-c",
        "leaves": [
            {
                "row_id": "leaf-a",
                "sort_order": 1,
                "old_amount": "3.33",
                "new_amount": "6.66",
            },
            {
                "row_id": "leaf-b",
                "sort_order": 2,
                "old_amount": "3.33",
                "new_amount": "6.66",
            },
            {
                "row_id": "leaf-c",
                "sort_order": 3,
                "old_amount": "3.34",
                "new_amount": "6.68",
            },
        ],
    }
    assert plan["manual_overlay_impacts"] == [
        {
            "kind": "amount_only_change",
            "record_key": _existing(1)["record_key"],
            "manual_overlay_hash": "e" * 64,
            "manual_rebase_required": True,
            "manual_rebase_plan": action["manual_rebase_plan"],
        }
    ]
    assert plan["confirm_allowed"] is True


@pytest.mark.parametrize(
    ("old_amount", "leaf_amount", "reason"),
    [
        ("0.00", "0.00", "old_amount_zero"),
        ("10.00", "9.99", "manual_leaf_amount_nonconservation"),
    ],
)
def test_invalid_manual_amount_rebase_blocks_preview(
    old_amount: str,
    leaf_amount: str,
    reason: str,
) -> None:
    existing = _existing(1, amount=old_amount, manual=True)
    existing["canonical_fields"] = {"amount": old_amount, "memo": "same"}
    existing["manual_leaves"] = [{"row_id": "leaf-only", "sort_order": 1, "amount": leaf_amount}]
    incoming = _incoming(content_hash="8" * 64, amount="20.00")
    incoming["canonical_fields"] = {"amount": "20.00", "memo": "same"}

    plan = plan_ramp_reconciliation(
        existing_rows=[existing],
        incoming_rows=[incoming],
        form_key="other_ramp",
    )

    assert plan["confirm_allowed"] is False
    assert plan["counts"]["amount_only_change"] == 0
    assert plan["counts"]["ambiguous"] == 1
    ambiguity = plan["ambiguous_matches"][0]
    assert ambiguity["reason"] == reason
    assert ambiguity["pair_allowed"] is False
    assert ambiguity["forbidden_pairs"][0]["reason"] == reason
    assert ambiguity["existing_summaries"][0]["amount"] == (old_amount)
    assert ambiguity["incoming_summaries"][0]["amount"] == ("20.00")


def test_manual_amount_tree_non_amount_change_cannot_be_paired() -> None:
    existing = _existing(1, content_hash="1" * 64, manual=True)
    incoming = _incoming(content_hash="2" * 64, amount="20.00")
    incoming["canonical_fields"] = {"amount": "20.00", "memo": "changed"}
    preview = plan_ramp_reconciliation(
        existing_rows=[existing],
        incoming_rows=[incoming],
        form_key="other_ramp",
    )
    ambiguity = preview["ambiguous_matches"][0]

    assert ambiguity["reason"] == "manual_overlay_non_amount_change"
    assert ambiguity["pair_allowed"] is False
    assert ambiguity["existing_summaries"][0]["memo"] == "same"
    assert ambiguity["incoming_summaries"][0]["memo"] == "changed"
    with pytest.raises(
        RampReconciliationError,
        match="ramp_resolution_pair_forbidden",
    ):
        plan_ramp_reconciliation(
            existing_rows=[existing],
            incoming_rows=[incoming],
            form_key="other_ramp",
            resolutions=[
                {
                    "ambiguity_id": ambiguity["ambiguity_id"],
                    "pairs": [
                        {
                            "existing_record_key": existing["record_key"],
                            "incoming_index": 0,
                        }
                    ],
                    "as_new_incoming_indexes": [],
                    "retire_existing_record_keys": [],
                }
            ],
        )


def test_ambiguity_identity_binds_manual_overlay_state() -> None:
    existing = [
        _existing(1, content_hash="1" * 64, manual=True),
        _existing(2, content_hash="2" * 64),
    ]
    incoming = [
        _incoming(content_hash="3" * 64),
        _incoming(content_hash="4" * 64),
    ]
    first = plan_ramp_reconciliation(
        existing_rows=existing,
        incoming_rows=incoming,
        form_key="other_ramp",
    )
    existing[0]["manual_overlay_hash"] = "f" * 64
    changed = plan_ramp_reconciliation(
        existing_rows=existing,
        incoming_rows=incoming,
        form_key="other_ramp",
    )

    assert (
        first["ambiguous_matches"][0]["ambiguity_id"]
        != changed["ambiguous_matches"][0]["ambiguity_id"]
    )


def test_reconciliation_plan_hash_binds_revision_actions_and_manual_state() -> None:
    existing = _existing(1, content_hash="1" * 64, manual=True)
    incoming = _incoming(content_hash="2" * 64, amount="20.00")
    incoming["canonical_fields"] = {"amount": "20.00", "memo": "same"}
    plan = plan_ramp_reconciliation(
        existing_rows=[existing],
        incoming_rows=[incoming],
        form_key="other_ramp",
    )

    first = bind_ramp_reconciliation_plan(plan=plan, source_revision=7)
    assert first["source_revision"] == 7
    assert first["affected_record_keys"] == [existing["record_key"]]
    assert first["manual_overlay_hashes"] == ["e" * 64]
    assert len(first["reconciliation_plan_hash"]) == 64
    assert (
        bind_ramp_reconciliation_plan(plan=plan, source_revision=8)["reconciliation_plan_hash"]
        != first["reconciliation_plan_hash"]
    )
    changed = plan_ramp_reconciliation(
        existing_rows=[
            {
                **existing,
                "manual_overlay_hash": "f" * 64,
            }
        ],
        incoming_rows=[incoming],
        form_key="other_ramp",
    )
    assert (
        bind_ramp_reconciliation_plan(plan=changed, source_revision=7)["reconciliation_plan_hash"]
        != first["reconciliation_plan_hash"]
    )
    with pytest.raises(
        RampReconciliationError,
        match="ramp_reconciliation_stale_preview",
    ):
        verify_ramp_reconciliation_plan(
            expected_plan_hash=first["reconciliation_plan_hash"],
            plan=changed,
            source_revision=7,
        )


def test_retired_manual_overlay_readback_is_inactive_but_preserved() -> None:
    before = _existing(1, manual=True)
    after = {
        **before,
        "is_deleted": True,
        "retirement_reason": "complete_form_omission",
    }

    readback = build_ramp_authoritative_readback(
        before_rows=[before],
        after_rows=[after],
        actions=[
            {
                "kind": "retire",
                "record_key": before["record_key"],
                "manual_overlay_hash": before["manual_overlay_hash"],
            }
        ],
    )

    assert readback["collection_active_count"] == 0
    assert readback["collection_retired_count"] == 1
    assert readback["form_active_counts"] == {}
    assert len(readback["collection_snapshot_hash"]) == 64
    assert readback["affected_rows"] == [
        {
            "record_key": before["record_key"],
            "source_form_key": "other_ramp",
            "identity_version": "",
            "occurrence_ordinal": 1,
            "canonical_content_hash": CONTENT,
            "raw_row_hash": RAW,
            "is_deleted": True,
            "retirement_reason": "complete_form_omission",
            "manual_overlay_hash": "e" * 64,
            "manual_overlay_state": ("inactive_due_to_source_retirement"),
            "manual_leaf_count": 3,
            "overlay_preserved": True,
        }
    ]


def test_retirement_readback_fails_if_manual_overlay_was_removed() -> None:
    before = _existing(1, manual=True)
    after = {
        **before,
        "is_deleted": True,
        "manual_overlay_hash": "",
        "manual_leaves": [],
        "has_manual_overlay": False,
        "has_manual_amount_tree": False,
    }

    with pytest.raises(
        RampReconciliationError,
        match="ramp_retirement_overlay_drift",
    ):
        build_ramp_authoritative_readback(
            before_rows=[before],
            after_rows=[after],
            actions=[
                {
                    "kind": "retire",
                    "record_key": before["record_key"],
                    "manual_overlay_hash": before["manual_overlay_hash"],
                }
            ],
        )


def test_manual_leaf_scaling_assigns_residual_to_stable_last_leaf() -> None:
    result = scale_manual_leaf_amounts(
        old_amount="100.00",
        new_amount="101.00",
        leaves=[
            {"row_id": "leaf-b", "sort_order": 2, "amount": "33.33"},
            {"row_id": "leaf-a", "sort_order": 1, "amount": "33.33"},
            {"row_id": "leaf-c", "sort_order": 2, "amount": "33.34"},
        ],
    )

    assert [(row["row_id"], row["new_amount"]) for row in result["leaves"]] == [
        ("leaf-a", "33.66"),
        ("leaf-b", "33.66"),
        ("leaf-c", "33.68"),
    ]
    assert result["ratio"] == "1.01"
    assert result["residual"] == "0.01"
    assert result["residual_row_id"] == "leaf-c"


def test_source_snapshot_hash_uses_only_sorted_business_identity_and_content() -> None:
    first = [
        {
            "record_key": "ramp-b",
            "canonical_content_hash": "2" * 64,
            "imported_at": 1,
            "source_artifact_path": "first.csv",
            "raw_json": {"unknown": "before"},
        },
        {
            "record_key": "ramp-a",
            "canonical_content_hash": "1" * 64,
            "imported_at": 1,
        },
    ]
    replay = [
        {
            "record_key": "ramp-a",
            "canonical_content_hash": "1" * 64,
            "imported_at": 999,
        },
        {
            "record_key": "ramp-b",
            "canonical_content_hash": "2" * 64,
            "imported_at": 999,
            "source_artifact_path": "replay.csv",
            "raw_json": {"unknown": "after"},
        },
    ]

    assert _source_snapshot_content_hash(first) == _source_snapshot_content_hash(replay)
    replay[1]["canonical_content_hash"] = "3" * 64
    assert _source_snapshot_content_hash(first) != _source_snapshot_content_hash(replay)
