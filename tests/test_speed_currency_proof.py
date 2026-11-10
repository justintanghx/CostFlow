from copy import deepcopy
from uuid import uuid4

import pytest
from test_speed_original_source import adapter, rich

from costflow.integrations.speed_original_source import speed_record_digest


def fixture():
    record = {
        "record_id": "rec1",
        "fields": {
            "Request No.": rich("R1"),
            "Amount": 7800,
            "Currency": ["202501150001"],
            "Project": rich("975 Berry"),
        },
    }
    proof = {
        "schema": "costflow.speed-approval-currency.v1",
        "table_id": adapter("speed_1").table_id,
        "record_id": "rec1",
        "record_sha256": speed_record_digest(record),
        "serial_number": "R1",
        "serial_verified": True,
        "instance_verified": True,
        "instance_code": str(uuid4()),
        "approval_code": "EA761C59-6AFC-4C28-80E0-EBBBCC799443",
        "controls": [
            {
                "id": "widget16413479133780001",
                "name": "Currency",
                "type": "checkboxV2",
                "value": ["USD"],
            },
            {
                "id": "widget16413479611470001",
                "name": "Amount(Please enter)",
                "type": "number",
                "value": 7800,
            },
        ],
    }
    return record, proof


def test_official_currency_corrects_effective_result_without_changing_bitable():
    record, proof = fixture()
    original = deepcopy(record)
    assert "source_currency_unsupported_or_ambiguous" in adapter("speed_1").decode(record).reasons
    result = adapter("speed_1").decode(record, approval_evidence=proof)
    assert not result.reasons
    assert result.normalized_fields["amount"] == "7800"
    assert record == original and result.original_fields["Currency"] == ["202501150001"]


@pytest.mark.parametrize(
    "change", ["serial", "amount", "cny", "dual", "record", "field", "duplicate", "instance"]
)
def test_currency_proof_fail_closed(change):
    record, proof = fixture()
    if change == "serial":
        proof["serial_number"] = "OTHER"
    if change == "amount":
        proof["controls"][1]["value"] = 7801
    if change == "cny":
        proof["controls"][0]["value"] = ["CNY"]
    if change == "dual":
        proof["controls"][0]["value"] = ["USD", "CNY"]
    if change == "record":
        record["fields"]["Amount"] = 100
    if change == "field":
        proof["controls"][0]["name"] = "Exchange Currency"
    if change == "duplicate":
        proof["controls"].append(proof["controls"][0])
    if change == "instance":
        proof["instance_code"] = "invalid"
    with pytest.raises(ValueError, match="speed_approval_currency_unverified"):
        adapter("speed_1").decode(record, approval_evidence=proof)


@pytest.mark.parametrize("currency", [["CNY"], ["USD", "CNY"]])
def test_currency_pending_terminal_has_no_usd_project_or_code(currency):
    from costflow.cost_code import CostCodeIndex
    from costflow.integrations.source_flow_evidence import source_form_flow_result
    from costflow.project_map import ProjectIndex
    from costflow.schema import Record
    from costflow.services.contract_index import ContractIndex
    from costflow.split_engine import SplitEngine

    raw, _ = fixture()
    raw["fields"]["Currency"] = currency
    source = {
        "source_key": "speed_lark",
        "source_record_id": "source1",
        "request_no": "R1",
        "amount": "7800",
        "raw_json": {
            "_original_form": {
                "schema": "costflow.original-form.v1",
                "source_id": "speed_1",
                "source_identity": ["speed_lark", "source1"],
                "unique_request_match": True,
                "record": raw,
            }
        },
    }
    result = source_form_flow_result(
        source, project_resolver=None, vendor_resolver=None, code_index=None
    )
    assert result.reasons and not result.details
    record = Record(1, 1, {"amount": "7800"}, {"amount": "7800"})
    record.derived["source_flow_result"] = result
    engine = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
    engine.set_contract_index(ContractIndex([]))
    rows = engine.auto_split(record)
    assert len(rows) == 1 and rows[0].split_amount == 7800
    assert not rows[0].recognized_project_id and not rows[0].recognized_cost_code


def test_official_speed_reader_builds_proof_not_private_fields(monkeypatch):
    import asyncio
    import json

    from business_api import original_form_speed_approval as api

    record, expected = fixture()
    packets = {"key": {"source_id": "speed_1", "unique_request_match": True, "record": record}}
    code = expected["instance_code"]

    class Transport:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def request(self, method, path, **kwargs):
            if "/bitable/" in path:
                return {
                    "data": {
                        "record": {
                            "record_id": "rec1",
                            "fields": record["fields"]
                            | {"Requester": [{"id": "ou_private"}], "Submitted at": 100000},
                        }
                    }
                }
            if path.endswith("/query"):
                return {
                    "data": {
                        "instance_list": [{"instance": {"serial_id": "R1", "code": code}}],
                        "has_more": False,
                    }
                }
            return {
                "data": {
                    "instance_code": code,
                    "serial_number": "R1",
                    "approval_code": expected["approval_code"],
                    "form": json.dumps(
                        expected["controls"] + [{"id": "bank", "name": "Bank", "value": "SECRET"}]
                    ),
                }
            }

    async def no_delay(_):
        pass

    monkeypatch.setattr(api, "LarkReadTransport", Transport)
    monkeypatch.setattr(api.asyncio, "sleep", no_delay)
    asyncio.run(api.verify_speed_currency_packets(packets))
    assert packets["key"]["currency_proof_status"] == "official_approval_verified"
    assert "SECRET" not in str(packets) and "ou_private" not in str(packets)
    assert (
        not adapter("speed_1")
        .decode(record, approval_evidence=packets["key"]["currency_evidence"])
        .reasons
    )


def test_currency_gate_preserves_manual_tree_but_excludes_usd_cost():
    from costflow.cost_code import CostCodeIndex
    from costflow.cost_rollup import contract_incurred_amount, leaf_items, split_amount
    from costflow.integrations.source_flow_evidence import (
        source_currency_blocking_reason,
        source_form_flow_result,
    )
    from costflow.project_map import ProjectIndex
    from costflow.schema import Record
    from costflow.services.contract_index import ContractIndex
    from costflow.split_engine import SplitEngine, SplitRow
    raw, _ = fixture()
    raw["fields"]["Currency"] = ["CNY"]
    source = {"source_key": "speed_lark", "source_record_id": "source1", "request_no": "R1", "amount": "7800",
        "raw_json": {"_original_form": {"schema": "costflow.original-form.v1", "source_id": "speed_1",
        "source_identity": ["speed_lark", "source1"], "unique_request_match": True, "record": raw}}}
    assert source_currency_blocking_reason(source) == "source_currency_unsupported_or_ambiguous"
    assert source_currency_blocking_reason({**source, "raw_json": {}}) == ""
    result = source_form_flow_result(source, project_resolver=None, vendor_resolver=None, code_index=None)
    record = Record(1, 1, {"amount": "7800"}, {"amount": "7800"})
    record.derived["source_flow_result"] = result
    engine = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
    engine.set_contract_index(ContractIndex([]))
    manual = SplitRow("manual", 1, None, 3, 0, split_amount=7800, recognized_project_id="P1",
        recognized_cost_code="06-11-0030", recognized_cost_code_state="user", is_user_modified=True)
    engine._install(1, [manual])
    rows = engine.auto_split(record)
    assert rows[0] is manual
    assert manual.recognized_project_id == "P1" and manual.recognized_cost_code == "06-11-0030"
    assert manual.split_amount == 7800 and "source_currency_unsupported_or_ambiguous" in manual.warning_flags
    bucket = [(record, manual)]
    assert len(leaf_items(bucket)) == 1
    assert split_amount(bucket) == contract_incurred_amount(bucket, {}) == 0
