import hashlib
import json
from copy import deepcopy
from uuid import NAMESPACE_URL, uuid5

import pytest

from costflow.services.contract_source_records import (
    assess_source_contract_packet,
    mapped_contract_packets,
    source_contract_id,
)

CODES = frozenset({"06-11-0030", "08-50-0030"})


def mapped(record_id="rec1"):
    return {
        "source_identity": ["tenant", "international", "base", "table", record_id],
        "raw_record": {"record_id": record_id, "fields": {"Amount": 100}},
        "issues": [],
        "eligible": True,
        "vendor_id": "V1",
        "vendor_name": "Supplier",
        "project_id": "P1",
        "projects": [{"project_id": "P1", "project_name": "975 Berry Ave"}],
        "amount": "100.00",
        "awarded": True,
        "change_order": False,
        "scope": ["Framing"],
        "date_utc": "2026-01-01",
        "codes": ["06-11-0030"],
        "details": [
            {
                "project_id": "P1",
                "code": "06-11-0030",
                "amount": "100",
                "basis": "source_single_project_single_code",
            }
        ],
    }


def assess(packet, dictionary=CODES):
    return assess_source_contract_packet(
        packet, contract_id=packet["source_contract"]["contract_id"], dictionary=dictionary
    )


def test_single_detail_total_is_eligible_and_preserves_raw():
    row = mapped()
    before = deepcopy(row)
    (packet,) = mapped_contract_packets([row], CODES)
    result = assess(packet)
    assert result.eligible, result.reasons
    assert result.contract.total_minor == 10000
    assert result.contract.details[0].amount_minor == 10000
    assert row == before
    assert packet["raw_record"] == row["raw_record"]


def test_reuses_historical_source_identity_namespaces():
    identity = mapped()["source_identity"]
    digest = hashlib.sha256(
        json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    for line, kind in ((False, "contract_ledger"), (True, "contract_ledger_line")):
        assert source_contract_id(identity, line=line) == str(
            uuid5(NAMESPACE_URL, f"costflow:local:{kind}:{digest}")
        )


def test_amount_or_label_change_does_not_rekey_source():
    first = mapped()
    second = deepcopy(first)
    second.update(amount="200", scope=["Changed scope"])
    second["details"][0]["amount"] = "200"
    (a,) = mapped_contract_packets([first], CODES)
    (b,) = mapped_contract_packets([second], CODES)
    assert a["source_contract"]["contract_id"] == b["source_contract"]["contract_id"]
    assert (
        a["source_contract"]["details"][0]["line_id"]
        == b["source_contract"]["details"][0]["line_id"]
    )


def test_blank_amount_remains_none_not_zero_or_invented_detail():
    row = mapped()
    row.update(amount=None, details=[], eligible=False, issues=["amount:missing"])
    (packet,) = mapped_contract_packets([row], CODES)
    result = assess(packet)
    assert not result.eligible
    assert result.contract.total_minor is None
    assert result.contract.details == ()


def test_valid_zero_is_not_blank():
    row = mapped()
    row["amount"] = row["details"][0]["amount"] = "0"
    (packet,) = mapped_contract_packets([row], CODES)
    assert assess(packet).eligible
    assert assess(packet).contract.total_minor == 0


def test_whole_multi_project_contract_cannot_use_one_project_partial():
    row = mapped()
    row["projects"].append({"project_id": "P2", "project_name": "Other"})
    row.update(eligible=False, issues=["details:real_project_amounts_missing"])
    (packet,) = mapped_contract_packets([row], CODES)
    result = assess(packet)
    assert not result.eligible
    assert "source_projects_not_fully_allocated" in result.reasons


def test_real_multiple_details_need_stable_source_item_identity():
    row = mapped()
    row["details"][0]["amount"] = "50"
    row["details"].append(dict(row["details"][0]))
    (packet,) = mapped_contract_packets([row], CODES)
    assert not assess(packet).eligible
    for item, item_id in zip(row["details"], ["source-widget:a", "source-widget:b"], strict=True):
        item["source_item_id"] = item_id
    (packet,) = mapped_contract_packets([row], CODES)
    result = assess(packet)
    assert result.eligible, result.reasons
    assert len({item.line_id for item in result.contract.details}) == 2


def test_duplicate_sources_remain_addressable_but_not_double_cost():
    packets = mapped_contract_packets([mapped("rec1"), mapped("rec2")], CODES)
    assert len(packets) == 2
    assert sum(assess(packet).eligible for packet in packets) == 1
    assert {packet["duplicate"]["state"] for packet in packets} == {"canonical", "duplicate"}


def test_contracts_with_distinct_amounts_remain_separate():
    a, b = mapped("rec1"), mapped("rec2")
    b["amount"] = b["details"][0]["amount"] = "200"
    packets = mapped_contract_packets([a, b], CODES)
    assert len(packets) == 2
    assert all(assess(packet).eligible for packet in packets)


def test_dictionary_change_revalidates_stored_packet():
    (packet,) = mapped_contract_packets([mapped()], CODES)
    assert not assess(packet, frozenset({"08-50-0030"})).eligible


def test_source_identity_and_persisted_identity_must_agree():
    (packet,) = mapped_contract_packets([mapped()], CODES)
    with pytest.raises(ValueError, match="id_mismatch"):
        assess_source_contract_packet(packet, contract_id="unrelated", dictionary=CODES)
    packet["source_contract"]["source_record_id"] = "other"
    with pytest.raises(ValueError, match="identity_mismatch"):
        assess(packet)


def test_missing_date_does_not_disqualify_business_duplicate_evidence():
    a, b = mapped("rec1"), mapped("rec2")
    a["date_utc"] = b["date_utc"] = ""
    packets = mapped_contract_packets([a, b], CODES)
    assert sorted(assess(packet).eligible for packet in packets) == [False, True]
    assert {p['duplicate']['state'] for p in packets} == {'duplicate', 'canonical'}


def persisted_rows(packet):
    contract = packet["source_contract"]
    return [dict(contract_id=contract["contract_id"], contract_raw_json={"_source_contract": packet},
                 vendor_id=contract["supplier_key"], contract_amount=contract["total_minor"] / 100,
                 line_id=line["line_id"], line_project_id=line["project_id"],
                 scope_cost_code=line["code"], split_amount=line["amount_minor"] / 100)
            for line in contract["details"]]


def test_cost_input_filter_uses_whole_packet_without_hiding_pending_ledger():
    from costflow.services.contract_source_records import cost_eligible_contract_rows
    good = mapped()
    bad = mapped("rec2")
    bad["awarded"] = False
    packets = mapped_contract_packets([good, bad], CODES)
    rows = [row for packet in packets for row in persisted_rows(packet)]
    before = deepcopy(rows)
    assert cost_eligible_contract_rows(rows, CODES) == rows[:1]
    assert rows == before


@pytest.mark.parametrize("key,value", [("split_amount", 50), ("vendor_id", "Other"),
                                        ("contract_amount", 120), ("scope_cost_code", "08-50-0030"),
                                        ("line_project_id", "Other"), ("line_id", "fake")])
def test_cost_input_filter_rejects_drifted_physical_details(key, value):
    from costflow.services.contract_source_records import cost_eligible_contract_rows
    (packet,) = mapped_contract_packets([mapped()], CODES)
    rows = persisted_rows(packet)
    rows[0][key] = value
    assert cost_eligible_contract_rows(rows, CODES) == []


@pytest.mark.parametrize("header_key", ["project_id", "contract_project_id"])
def test_cost_filter_checks_actual_header_even_when_line_project_is_unchanged(header_key):
    from costflow.services.contract_source_records import cost_eligible_contract_rows

    (packet,) = mapped_contract_packets([mapped()], CODES)
    rows = persisted_rows(packet)
    rows[0][header_key] = "Other"
    assert cost_eligible_contract_rows(rows, CODES) == []
    rows[0][header_key] = "P1"
    assert cost_eligible_contract_rows(rows, CODES) == rows


def test_cost_input_filter_allows_complete_project_subset_not_partial_same_project():
    from costflow.services.contract_source_records import cost_eligible_contract_rows
    row = mapped()
    row["projects"].append({"project_id": "P2", "project_name": "Other"})
    row["details"][0].update(amount="50", source_item_id="a")
    row["details"].append(dict(row["details"][0], project_id="P2", source_item_id="b"))
    (packet,) = mapped_contract_packets([row], CODES)
    rows = persisted_rows(packet)
    assert cost_eligible_contract_rows(rows[:1], CODES) == rows[:1]
    row["projects"] = row["projects"][:1]
    row["details"][1]["project_id"] = "P1"
    (packet,) = mapped_contract_packets([row], CODES)
    assert cost_eligible_contract_rows(persisted_rows(packet)[:1], CODES) == []


def test_cost_input_filter_does_not_reintroduce_old_ledger_rows():
    from costflow.services.contract_source_records import cost_eligible_contract_rows
    legacy = {"contract_id": "old", "contract_amount": 50, "award_status": "中标"}
    assert cost_eligible_contract_rows([legacy], CODES) == [legacy]
    (packet,) = mapped_contract_packets([mapped()], CODES)
    rows = persisted_rows(packet)
    assert cost_eligible_contract_rows(rows + [legacy], CODES) == rows

def test_source_marker_reader_never_treats_malformed_evidence_as_legacy():
    import pytest

    from costflow.services.contract_source_records import source_contract_packet_from_raw
    for raw in (None, "", " ", {}, '{"old_key": 1}'):
        assert source_contract_packet_from_raw(raw) is None
    assert source_contract_packet_from_raw('{"_source_contract": {}}') == {}
    for raw in ({"_source_contract": None}, {"_source_contract": []},
                {"_source_contract": "wrong"}, '{"_source_contract":', '[1]', 'not json'):
        with pytest.raises(ValueError, match="contract_source_"):
            source_contract_packet_from_raw(raw)


def test_packet_retains_signed_files_without_making_them_allocations():
    row = mapped()
    row["contract_attachments"] = [{"file_token": "signed", "source_field_id": "flddxOnNyv",
                                     "source_record_id": "rec1", "raw": {"size": 12}}]
    row["proposals"] = [{"file_token": "proposal"}]
    row["issues"] = ["contract_attachments:invalid_attachment"]
    original = deepcopy(row)
    (packet,) = mapped_contract_packets([row], CODES)
    assert assess(packet).eligible
    assert packet["display"]["contract_attachments"] == row["contract_attachments"]
    assert packet["display"]["proposals"] == row["proposals"]
    assert packet["source_contract"]["details"][0]["amount_minor"] == 10000
    packet["display"]["contract_attachments"][0]["raw"]["size"] = 99
    assert row == original
