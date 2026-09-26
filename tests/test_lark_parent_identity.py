"""A Lark number owns a parent; source timestamps select its whole version."""
import json

import pytest

from costflow.integrations.source_ingestion import ensure_unique_record_keys


def source_row(number="202506300085", *, amount="150", status="Recalled", submitted="2025-02-20 02:55", completed="", updated="", position=2):
    return {"source_key": "speed_lark", "record_key": f"speed_lark:request:{number}",
            "request_no": number, "amount": amount, "status": status, "source_row": position,
            "flow_split_amount": amount, "desc_details": "original details",
            "raw_json": json.dumps({"流程金额": amount, "流程状态": status,
                "__lark_source_times": {"submitted_at": submitted, "completed_at": completed, "updated_at": updated}})}


def test_repeated_export_and_reordering_have_one_parent_and_latest_whole_payload():
    old = source_row()
    latest = source_row(amount="6750", status="Under Review", submitted="2025-06-30 23:13", position=4938)
    for rows in ([old, latest, dict(latest, source_row=4939)], [latest, dict(old, source_row=3)]):
        ensure_unique_record_keys(rows)
        assert len(rows) == 1
        assert rows[0]["record_key"] == "speed_lark:request:202506300085"
        assert rows[0]["amount"] == "6750"
        assert rows[0]["status"] == "Under Review"
        assert "__lark_identity_conflict" not in json.loads(rows[0]["raw_json"])


def test_completion_selects_later_progress_with_same_submission():
    rows = [source_row(status="Under Review"), source_row(status="Approved", completed="2025-12-24 00:52")]
    ensure_unique_record_keys(rows)
    assert len(rows) == 1 and rows[0]["status"] == "Approved"
    assert "__lark_identity_conflict" not in json.loads(rows[0]["raw_json"])


def test_same_time_different_contents_stay_explicit_conflict():
    rows = [source_row(), source_row(amount="999")]
    ensure_unique_record_keys(rows)
    assert len(rows) == 1
    assert json.loads(rows[0]["raw_json"])["__lark_identity_conflict"]


@pytest.mark.parametrize("updated,expected", [
    ("2026-01-01T01:00:00+02:00", "150"), ("2026-01-01T02:00:00Z", "999")])
def test_updated_times_compare_instants_not_strings(updated, expected):
    rows = [source_row(updated="2026-01-01T00:00:00Z"), source_row(amount="999", updated=updated)]
    ensure_unique_record_keys(rows)
    assert rows[0]["amount"] == expected


def test_parent_details_and_original_amount_are_not_summed():
    row = source_row(amount="100")
    row.update(split_basis="A:40; B:60", desc_details="two legitimate detail lines")
    rows = [row, dict(row, source_row=99)]
    ensure_unique_record_keys(rows)
    assert len(rows) == 1 and rows[0]["amount"] == "100"
    assert rows[0]["split_basis"] == "A:40; B:60"


@pytest.mark.parametrize("updated", ["bad-date", "2026-01-01T00:00:00", ""])
def test_incomplete_or_incomparable_update_evidence_does_not_fall_back(updated):
    rows = [source_row(updated="2026-01-01T00:00:00Z"),
            source_row(amount="999", updated=updated, submitted="2026-01-02 00:00")]
    ensure_unique_record_keys(rows)
    assert json.loads(rows[0]["raw_json"])["__lark_identity_conflict"]


def test_server_checks_selected_content_and_matches_desktop_contract():
    from business_api.lark_source_identity import coalesce_lark_parents as server
    from costflow.integrations.lark_identity import coalesce_lark_parents as desktop
    rows = [source_row(), source_row(amount="6750", submitted="2025-06-30 23:13")]
    assert server(rows) == desktop(rows)
    tampered = desktop(rows)[0]
    tampered["amount"] = "999999"
    with pytest.raises(ValueError, match="selected content"):
        server([tampered])


def test_history_does_not_turn_parse_time_into_source_changes():
    from costflow.integrations.lark_identity import coalesce_lark_parents
    from costflow.services.source_delta import source_content_hash
    rows = [source_row(), source_row(amount="6750", submitted="2025-06-30 23:13")]
    one = coalesce_lark_parents([dict(row, imported_at=1, updated_at=1) for row in rows])[0]
    two = coalesce_lark_parents([dict(row, imported_at=999, updated_at=999) for row in rows])[0]
    assert source_content_hash(one, "speed_lark") == source_content_hash(two, "speed_lark")


def test_completion_before_submission_is_not_a_valid_new_version():
    rows = [source_row(status="Under Review"), source_row(status="Approved", completed="2020-01-01 00:00")]
    ensure_unique_record_keys(rows)
    assert json.loads(rows[0]["raw_json"])["__lark_identity_conflict"]
