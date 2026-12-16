"""Real 975 observations through shared parser, splitter, matcher and totals."""

import json
from copy import deepcopy
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path

from business_api.project_rollup_jobs import ProjectFinancialInputs, compute_project_financial_facts
from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.integrations.source_flow_evidence import source_form_flow_result
from costflow.project_map import (
    Project,
    ProjectIndex,
    ProjectResolver,
    Vendor,
    VendorIndex,
    VendorResolver,
)
from costflow.schema import Record
from costflow.services.contract_index import ContractIndex
from costflow.services.contract_matching import LeafKey, LedgerContract, match_contracts
from costflow.services.contract_source_records import assess_source_contract_packet
from costflow.split_engine import SplitEngine


def _replay_original_rodman_sources():
    fixture = json.loads(
        (Path(__file__).parent / "fixtures/rodman_original_source_975.json").read_text(
            encoding="utf8"
        )
    )
    original = deepcopy(fixture)
    codes = [
        "06-00-0000",
        "06-11-0000",
        "06-11-0030",
        "08-00-0000",
        "08-50-0000",
        "08-50-0010",
        "08-50-0030",
    ]
    code_rows = [
        {"code": c, "level": 1 if c[3:] == "00-0000" else 2 if c.endswith("0000") else 3}
        for c in codes
    ]
    index = CostCodeIndex([CostCodeEntry(**r) for r in code_rows])
    projects = ProjectIndex([Project("S0047", "975 Berry Ave")])
    vendors = VendorResolver(VendorIndex([Vendor("VEN-0779", "Rodman Construction")]))
    ci = ContractIndex([])
    ci.source_eligibilities = tuple(
        assess_source_contract_packet(c["packet"], contract_id=c["id"], dictionary=codes)
        for c in fixture["contracts"]
    )
    engine = SplitEngine(projects, index)
    engine.set_contract_index(ci)
    physical, contracts = [], []
    for c in fixture["contracts"]:
        lines = [
            dict(
                line_id=d["line_id"],
                line_project_id=d["project_id"],
                scope_cost_code=d["code"],
                split_amount=d["amount_minor"] / 100,
            )
            for d in c["packet"]["source_contract"]["details"]
        ]
        contracts.append(
            LedgerContract(
                c["id"],
                amount=c["contract_amount"],
                project_id=c["project_id"],
                vendor_id=c["vendor_id"],
                source_packet=c["packet"],
                physical_lines=lines,
            )
        )
        physical.extend(
            dict(
                row,
                contract_id=c["id"],
                contract_project_id=c["project_id"],
                vendor_id=c["vendor_id"],
                award_status=c["award_status"],
                contract_amount=c["contract_amount"],
                contract_raw_json={"_source_contract": c["packet"]},
            )
            for row in lines
        )
    allocations, flow_rows = [], []
    for source in fixture["sources"]:
        parsed = source_form_flow_result(
            source,
            project_resolver=ProjectResolver(projects),
            vendor_resolver=vendors,
            code_index=index,
        )
        assert parsed.ready, parsed.reasons
        record = Record(
            int(source["source_record_id"]),
            1,
            {"amount": source["amount"]},
            {"amount": source["amount"]},
        )
        record.derived["source_flow_result"] = parsed
        rows = engine.auto_split(record)
        assert [asdict(r) for r in rows] == [asdict(r) for r in engine.auto_split(record)]
        for row in rows:
            if row.level not in (0, 3):
                continue
            a = row.contract_allocation
            leaf = LeafKey(
                row.row_id,
                row.cost_code,
                amount=row.split_amount,
                project_id="S0047",
                vendor_id="VEN-0779",
                contract_allocation=a,
                warning_flags=row.warning_flags,
            )
            result = match_contracts([leaf], contracts, cost_code_dictionary=set(codes))
            assert result == match_contracts([leaf], contracts, cost_code_dictionary=set(codes))
            resolved = result.allocations_by_row[row.row_id]
            allocations.extend(resolved)
            flow_rows.append(
                {
                    "project_id": "S0047",
                    "cost_code": row.cost_code,
                    "paid_amount": row.split_amount,
                    "row_count": 1,
                    "contract_ids_json": json.dumps(
                        [v.contract_id for v in resolved if v.contract_id]
                    ),
                }
            )
    inputs = ProjectFinancialInputs(("S0047",), [], flow_rows, [], code_rows, physical, [], [])
    saved_inputs = deepcopy(inputs)
    facts = compute_project_financial_facts(inputs)
    return fixture, original, allocations, inputs, saved_inputs, facts


def test_975_original_rodman_base_allocations_survive_separate_change_review():
    fixture, original, allocations, inputs, saved_inputs, facts = _replay_original_rodman_sources()
    assert len(allocations) == 10
    assert sum(a.amount_minor for a in allocations) == 20067935
    linked = [a for a in allocations if a.contract_id]
    assert sorted(a.amount_minor for a in linked) == [2697069, 5394139]
    assert {a.contract_id for a in linked} == {fixture["contracts"][0]["id"]}
    assert {a.code for a in linked} == {"06-11-0000"}
    changes = [a for a in allocations if not a.contract_id]
    assert sorted((a.code, a.amount_minor) for a in changes) == [
        ("06-11-0030", 1051429), ("06-17-0030", 2697070),
        ("06-43-0030", 3596093), ("06-43-0030", 3596093),
        ("08-50-0010", 409966), ("08-50-0010", 455519),
        ("08-50-0030", 45552), ("08-50-0030", 125005),
    ]
    for item in changes:
        assert item.basis == ("source_contract_change_order_conflict" if item.amount_minor == 1051429
                              else "independent_no_eligible_contract")
    assert facts == compute_project_financial_facts(inputs)
    assert inputs == saved_inputs and fixture == original
    assert facts[0]["S0047"].paid == Decimal("200679.35")
    assert facts[0]["S0047"].incurred == Decimal("308682.27")
    assert Decimal("389594.35") - facts[0]["S0047"].incurred == Decimal("80912.08")
