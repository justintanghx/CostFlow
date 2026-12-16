"""Exercise the real FLOW rebuild and persistence entry with original forms."""
import asyncio
import json
from copy import deepcopy

from business_api.flow_leaf_projection import rebuild_flow_leaf_projection
from costflow.schema import record_id_for_key
from costflow.services.contract_source_records import mapped_contract_packets
from tests.test_contract_source_records import CODES, mapped
from tests.test_leaf_flow_projection_jobs import _Cursor
from tests.test_source_flow_evidence import payment_source


def test_actual_rebuild_entry_replaces_wrong_automatic_tree_without_append():
    source = payment_source()
    source["original_form"] = source["raw_json"]["_original_form"]
    source["amount"] = "27426.21"
    fields = source["original_form"]["record"]["fields"]
    fields.update({"Confirm Total Amount": 27426.21,
        "Payment Details (Project Expense - Hard Cost)-Cost Code": "06-11-0030 | Framing | 08-50-0030 | Openings Material - Window - Window Subcontractor",
        "Payment Details (Project Expense - Hard Cost)-Amount": "26970.69 | 455.52"})
    row = mapped()
    row["vendor_name"] = "Contract Supplier"
    (packet,) = mapped_contract_packets([row], CODES)
    contract = packet["source_contract"]
    line = contract["details"][0]
    ledger = {"contract_id": contract["contract_id"], "contract_name": "Framing", "project_id": "P1",
              "vendor_id": "V1", "vendor_name": "Contract Supplier", "contract_amount": 100, "award_status": "中标",
              "contract_raw_json": {"_source_contract": packet}, "line_id": line["line_id"],
              "line_project_id": "P1", "scope_cost_code": "06-11-0030", "split_amount": 100}
    old = [{"record_key": source["record_key"], "record_id": record_id_for_key(source["record_key"]),
            "row_id": "wrong-old-" + str(i), "level": 3, "split_amount": 9142.07,
            "is_user_modified": 0, "is_deleted": 0} for i in range(3)]
    original = deepcopy(source)
    outputs = []
    for _ in range(2):
        cursor = _Cursor(sources=[deepcopy(source)], projects=[{"project_id": "P1", "project_name": "975 Berry Ave"}],
            cost_codes=[{"code": code, "description": code, "level": 3} for code in CODES],
            vendors=[{"vendor_id": "V1", "vendor_name": "Contract Supplier"}], contracts=[ledger], manual_rows=old)
        count = asyncio.run(rebuild_flow_leaf_projection(cursor, source_key="payment_lark", output_revision=1,
                     job={"request_scope": {"source_records": [{"source_key": "payment_lark", "record_key": source["record_key"]}]}}))
        persisted = [params for sql, params in cursor.calls if sql.startswith("insert into business_flow_projection_leaf_rows")]
        assert count == len(persisted) == 3
        leaves = [row for row in persisted if row[8]]
        assert len(leaves) == 2
        assert [entry[17] for entry in leaves] == [26970.69, 455.52]
        assert sum(round(entry[17] * 100) for entry in leaves) == 2742621
        assert all(not entry[4].startswith("wrong-old-") for entry in persisted)
        framing, windows = (json.loads(entry[-2]) for entry in leaves)
        assert framing["contract_id"] == contract["contract_id"] and framing["code"] == "06-11-0030"
        assert not windows.get("contract_id") and windows["code"] == "08-50-0030"
        assert any("delete from business_flow_projection_leaf_rows" in sql for sql, _ in cursor.calls)
        outputs.append(persisted)
    assert outputs[0] == outputs[1]
    assert source == original
