"""Offline guards for the explicitly reviewed, owned-contract correction."""

import json
from copy import deepcopy

import pytest

from business_api import reviewed_contract_correction as module
from business_api.reviewed_contract_import import digest, target_project_hash

# Independent identities from the reviewed evidence; do not derive approval from
# the implementation's allowlist or impose the obsolete four-item size limit.
REVIEWED = (
    ("recuE3j3YHw8cK", "92e6f7eb-4fb5-5ea2-a780-562e0e472c46", "ff20bd8c20a18a83e7b53636d6faeff1"),
    ("recuFIJVphjNnP", "c9b31f1c-3d03-564e-b1ac-0c24027c49d7", "cfd5637044af7ec856fd61480bb50a1d"),
    ("recvaj91f21LyO", "afa72484-213a-5e14-9133-42354ead4208", "8e1f97028440c8fca9f39fabd62cfbd8"),
    ("recvbak4jCz2dI", "b37a6d91-bc89-5267-a32d-0bad5b8d49aa", "43084735f9df6c3c9b94fd14253f389c"),
)


def _bind_snapshot(command, snapshot):
    """Bind fresh proof, without changing independent source/audit ownership."""
    command["expected_ledger_hash"] = target_project_hash(snapshot)
    heads = {head["id"]: head for head in snapshot["heads"]}
    for item in command["items"]:
        item["head_sha256"] = digest(heads[item["contract_id"]])
        item["line_sha256"] = {
            line["id"]: digest(line) for line in snapshot["lines"]
            if line["contract_id"] == item["contract_id"]
        }
        item["retained_snapshot_sha256"] = digest({
            "head": heads[item["retained_contract_id"]],
            "lines": sorted(
                (line for line in snapshot["lines"]
                 if line["contract_id"] == item["retained_contract_id"]),
                key=lambda line: line["id"],
            ),
        })


@pytest.fixture
def owned_case():
    snapshot = {"heads": [], "lines": [], "overrides": []}
    rows, items, mappings = [], [], []
    for index, (source, contract_id, retained_id) in enumerate(REVIEWED, 1):
        line_id = f"00000000-0000-4000-8000-{index:012d}"
        record = {"record_id": source, "fields": {"Awarded": True, "PROJECT": "Synthetic"}}
        source_identity = ["lark", "synthetic-base", "synthetic-table", source]
        row = {
            "source_record": record, "source_identity": source_identity,
            "source_record_sha256": digest(record), "source_snapshot_sha256": "a" * 64,
            "provider_key": digest(source_identity), "contract_id": contract_id,
            "line_id": line_id, "contract_name": f"Synthetic contract {index}",
            "vendor_id": "vendor-1", "vendor_name": "Synthetic vendor", "project_id": "",
            "final_amount": "100.00", "cost_code": "06-11-0000",
        }
        raw = {
            "user_edited": False, "source_identity": source_identity, "source_record": record,
            "source_record_sha256": row["source_record_sha256"],
            "source_snapshot_sha256": row["source_snapshot_sha256"],
            "source_provider_key": row["provider_key"],
            "source_binding_mode": "contract_raw_and_mutation_audit",
        }
        common = {"org_id": "local", "revision": 1, "is_deleted": 0,
                  "deleted_at": None, "updated_at": "2026-11-05T00:00:00Z"}
        head = {
            **common, "id": contract_id, "contract_name": row["contract_name"],
            "vendor_id": row["vendor_id"], "vendor_name": row["vendor_name"],
            "project_id": row["project_id"], "contract_amount": row["final_amount"],
            "raw_json": json.dumps(raw, sort_keys=True),
        }
        retained = {**head, "id": retained_id, "revision": 7, "raw_json": "{}"}
        line = {
            **common, "id": line_id, "contract_id": contract_id, "project_id": "",
            "scope_cost_code": row["cost_code"], "split_amount": row["final_amount"],
            "raw_json": json.dumps({"source_identity": source_identity, "user_edited": False}),
        }
        retained_line = {**line, "id": f"10000000-0000-4000-8000-{index:012d}",
                         "contract_id": retained_id, "revision": 4, "raw_json": "{}"}
        snapshot["heads"].extend((head, retained))
        snapshot["lines"].extend((line, retained_line))
        rows.append(row)
        items.append({"source_record_id": source, "contract_id": contract_id,
                      "retained_contract_id": retained_id, "head_sha256": "0" * 64,
                      "line_sha256": {}, "retained_snapshot_sha256": "0" * 64})
        mappings.append({"source_record_id": source, "contract_id": contract_id,
                         "provider_key": row["provider_key"],
                         "source_record_sha256": row["source_record_sha256"]})
    command = {
        "schema": "costflow.reviewed_contract_correction.v1",
        "original_audit_id": "f13e7db035f44b7fae24277daada4a69",
        "original_operation_id": "sfh-contract-registration-d5b1b32591635b0f9a95bf38bf7fde64",
        "expected_ledger_hash": "0" * 64, "evidence_sha256": module.CERTIFICATE_SHA256,
        "items": items,
    }
    _bind_snapshot(command, snapshot)
    result = {
        "audit_id": command["original_audit_id"], "operation_id": command["original_operation_id"],
        "source_snapshot_sha256": "a" * 64, "created_source_contracts": mappings,
        "created_contract_ids": [row["contract_id"] for row in rows],
        "created_line_ids": [row["line_id"] for row in rows],
    }
    audit = {
        "audit_id": result["audit_id"], "operation_id": result["operation_id"],
        "operation": "import", "entity_type": "contract_ledger",
        "user_id": "postgres-role:costflow_business",
        "payload": {"reviewed_contract_result": result},
    }
    return command, rows, audit, snapshot


def test_command_accepts_reviewed_subset_and_normalizes_without_mutating(owned_case):
    command = owned_case[0]
    command["items"].reverse()
    original = deepcopy(command)
    normalized = module.validate_correction_command(command)
    assert normalized["items"] == sorted(command["items"], key=lambda item: item["source_record_id"])
    assert command == original
    normalized["items"][0]["line_sha256"].clear()
    assert command == original
    command["items"] = command["items"][:1]
    assert len(module.validate_correction_command(command)["items"]) == 1


@pytest.mark.parametrize("field,value", [
    ("schema", "costflow.reviewed_contract_correction.v2"),
    ("original_audit_id", "other-audit"), ("original_operation_id", "other-import"),
    ("evidence_sha256", "a" * 64), ("expected_ledger_hash", "A" * 64),
    ("expected_ledger_hash", "a" * 63), ("expected_ledger_hash", None),
])
def test_command_rejects_wrong_identity_or_unbound_evidence(owned_case, field, value):
    command = owned_case[0]
    command[field] = value
    with pytest.raises(module.CorrectionError):
        module.validate_correction_command(command)


@pytest.mark.parametrize("level,extra", [("command", True), ("command", False),
                                        ("item", True), ("item", False)])
def test_command_requires_exact_keys(owned_case, level, extra):
    command = owned_case[0]
    target = command if level == "command" else command["items"][0]
    if extra:
        target["allow_delete"] = True
    else:
        target.pop("schema" if level == "command" else "retained_contract_id")
    with pytest.raises(module.CorrectionError):
        module.validate_correction_command(command)


def test_command_excludes_hampton_even_with_matching_pair_and_hashes(owned_case):
    command = owned_case[0]
    command["items"][0].update(
        source_record_id="recvh4HAUiPVMg",
        contract_id="1791cb9d-8e35-56f2-bd16-4517fa890ad3",
        retained_contract_id="8eadf33c44cd4a84ea145cb0f0898273",
    )
    with pytest.raises(module.CorrectionError, match="unreviewed_source"):
        module.validate_correction_command(command)


@pytest.mark.parametrize("field", ["contract_id", "retained_contract_id"])
def test_command_rejects_cross_paired_reviewed_identity(owned_case, field):
    command = owned_case[0]
    command["items"][0][field] = command["items"][1][field]
    with pytest.raises(module.CorrectionError, match="unreviewed_contract_identity"):
        module.validate_correction_command(command)


@pytest.mark.parametrize("kind", ["source", "line", "empty", "head_hash", "retained_hash"])
def test_command_rejects_duplicate_or_invalid_items(owned_case, kind):
    command = owned_case[0]
    if kind == "source":
        command["items"].append(deepcopy(command["items"][0]))
    elif kind == "line":
        command["items"][1]["line_sha256"] = deepcopy(command["items"][0]["line_sha256"])
    elif kind == "empty":
        command["items"] = []
    else:
        command["items"][0]["head_sha256" if kind == "head_hash" else "retained_snapshot_sha256"] = "bad"
    with pytest.raises(module.CorrectionError):
        module.validate_correction_command(command)


def test_owned_snapshot_accepts_original_untouched_rows(owned_case):
    original = deepcopy(owned_case)
    assert module.validate_owned_snapshot(*owned_case) is None
    assert owned_case == original


@pytest.mark.parametrize("field,value", [("revision", 2), ("is_deleted", 1),
                                        ("deleted_at", "2026-11-05T01:00:00Z"),
                                        ("org_id", "other")])
def test_owned_snapshot_rejects_edited_head_even_with_fresh_hash(owned_case, field, value):
    command, _, _, snapshot = owned_case
    snapshot["heads"][0][field] = value
    _bind_snapshot(command, snapshot)
    with pytest.raises(module.CorrectionError, match="head_edited_or_deleted"):
        module.validate_owned_snapshot(*owned_case)


@pytest.mark.parametrize("field,value", [
    ("user_edited", True), ("source_record_sha256", "b" * 64),
    ("source_snapshot_sha256", "b" * 64), ("source_provider_key", "other-provider"),
    ("source_binding_mode", "other-mode"), ("source_identity_aliases", [["other"]]),
    ("source_alias_records", [{"record_id": "other"}]),
])
def test_owned_snapshot_rejects_source_drift_even_with_fresh_hash(owned_case, field, value):
    command, _, _, snapshot = owned_case
    raw = json.loads(snapshot["heads"][0]["raw_json"])
    raw[field] = value
    snapshot["heads"][0]["raw_json"] = json.dumps(raw)
    _bind_snapshot(command, snapshot)
    with pytest.raises(module.CorrectionError, match="head_source_changed"):
        module.validate_owned_snapshot(*owned_case)


def test_owned_snapshot_rejects_amount_change_even_with_fresh_hash(owned_case):
    command, _, _, snapshot = owned_case
    snapshot["heads"][0]["contract_amount"] = "101.00"
    _bind_snapshot(command, snapshot)
    with pytest.raises(module.CorrectionError, match="imported_value_changed"):
        module.validate_owned_snapshot(*owned_case)


@pytest.mark.parametrize("kind", ["audit_actor", "receipt_head", "receipt_line", "mapping", "source_duplicate"])
def test_owned_snapshot_requires_original_receipt_ownership(owned_case, kind):
    _, rows, audit, _ = owned_case
    receipt = audit["payload"]["reviewed_contract_result"]
    if kind == "audit_actor":
        audit["user_id"] = "web-admin"
    elif kind == "receipt_head":
        receipt["created_contract_ids"].pop(0)
    elif kind == "receipt_line":
        receipt["created_line_ids"].pop(0)
    elif kind == "mapping":
        receipt["created_source_contracts"].append(deepcopy(receipt["created_source_contracts"][0]))
    else:
        rows.append(deepcopy(rows[0]))
    with pytest.raises(module.CorrectionError):
        module.validate_owned_snapshot(*owned_case)


@pytest.mark.parametrize("kind", ["line_amount", "line_raw", "missing_line", "retained_head", "retained_line"])
def test_owned_snapshot_rejects_line_or_retained_contract_drift(owned_case, kind):
    command, _, _, snapshot = owned_case
    if kind == "line_amount":
        snapshot["lines"][0]["split_amount"] = "101.00"
        _bind_snapshot(command, snapshot)
    elif kind == "line_raw":
        snapshot["lines"][0]["raw_json"] = "{}"
        _bind_snapshot(command, snapshot)
    elif kind == "missing_line":
        snapshot["lines"].pop(0)
    elif kind == "retained_head":
        snapshot["heads"][1]["contract_amount"] = "101.00"
    else:
        snapshot["lines"][1]["split_amount"] = "101.00"
    command["expected_ledger_hash"] = target_project_hash(snapshot)
    with pytest.raises(module.CorrectionError):
        module.validate_owned_snapshot(*owned_case)


@pytest.mark.parametrize("location", ["contract_ids", "nested_raw_line"])
def test_owned_snapshot_holds_manual_override_references(owned_case, location):
    command, rows, _, snapshot = owned_case
    override = {"row_id": "manual-row", "contract_ids_json": "[]", "raw_json": "{}"}
    if location == "contract_ids":
        override["contract_ids_json"] = json.dumps([rows[0]["contract_id"]])
    else:
        override["raw_json"] = json.dumps({"nested": [{rows[0]["line_id"]: "manual"}]})
    snapshot["overrides"].append(override)
    _bind_snapshot(command, snapshot)
    with pytest.raises(module.CorrectionError, match="manual_override_present"):
        module.validate_owned_snapshot(*owned_case)


def _tombstone_case(owned_case):
    command, _, _, before = owned_case
    after = deepcopy(before)
    head_ids = {item["contract_id"] for item in command["items"]}
    line_ids = {identity for item in command["items"] for identity in item["line_sha256"]}
    for table, ids in (("heads", head_ids), ("lines", line_ids)):
        for row in after[table]:
            if row["id"] in ids:
                row.update(is_deleted=1, revision=2, deleted_at="2026-11-05T01:00:00Z",
                           updated_at="2026-11-05T01:00:00Z")
    return before, after, head_ids, line_ids


def test_delta_allows_only_four_tombstone_fields_and_revision_one_to_two(owned_case):
    args = _tombstone_case(owned_case)
    original = deepcopy(args)
    assert module.validate_correction_delta(*args) is None
    assert args == original


@pytest.mark.parametrize("kind", [
    "head_amount", "head_raw", "line_amount", "line_raw", "retained_head", "retained_line",
    "missing_head", "missing_line", "duplicate_line", "new_column", "override", "new_table",
])
def test_delta_rejects_every_unrelated_change(owned_case, kind):
    before, after, heads, lines = _tombstone_case(owned_case)
    if kind in {"head_amount", "retained_head"}:
        after["heads"][0 if kind == "head_amount" else 1]["contract_amount"] = "101.00"
    elif kind in {"line_amount", "retained_line"}:
        after["lines"][0 if kind == "line_amount" else 1]["split_amount"] = "101.00"
    elif kind in {"head_raw", "line_raw"}:
        after["heads" if kind == "head_raw" else "lines"][0]["raw_json"] = "{}"
    elif kind in {"missing_head", "missing_line"}:
        after["heads" if kind == "missing_head" else "lines"].pop(0)
    elif kind == "duplicate_line":
        after["lines"].append(deepcopy(after["lines"][0]))
    elif kind == "new_column":
        after["heads"][0]["new_column"] = "unexpected"
    elif kind == "override":
        after["overrides"].append({"row_id": "unexpected", "raw_json": "{}"})
    else:
        after["other_table"] = []
    with pytest.raises(module.CorrectionError):
        module.validate_correction_delta(before, after, heads, lines)


@pytest.mark.parametrize("field,value", [("revision", 1), ("revision", 3), ("is_deleted", 0),
                                        ("deleted_at", None), ("updated_at", None)])
def test_delta_requires_complete_tombstone(owned_case, field, value):
    before, after, heads, lines = _tombstone_case(owned_case)
    after["heads"][0][field] = value
    with pytest.raises(module.CorrectionError, match="delta_not_exact_tombstone"):
        module.validate_correction_delta(before, after, heads, lines)

