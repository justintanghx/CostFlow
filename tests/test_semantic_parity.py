from __future__ import annotations

import hashlib
from copy import deepcopy

import pytest

from business_api.semantic_parity import (
    LEAF_COMPARISON_FIELDS,
    LEAF_DIFFERENCE_CATEGORIES,
    REQUIRED_OPERATION_SEQUENCE,
    REQUIRED_VIEW_KEYS,
    SEMANTIC_COMPARISON_FIELDS,
    SemanticParityError,
    canonical_evidence_hash,
    compare_leaf_multiset,
    compare_semantic_records,
    complex_financial_golden_fixture,
    evaluate_migration_matrix,
    golden_split_fixture,
    load_migration_matrix,
    run_business_semantic_parity_gate,
    validate_migration_matrix,
    write_semantic_parity_evidence,
)

EXPECTED_IMPORT_RULES = {
    "import.source_speed_lark",
    "import.source_payment_lark",
    "import.source_ramp",
    "import.contract_ledger",
    "import.cost_code_dict",
    "import.off_process_cost",
    "import.project_area",
    "import.project_budget",
    "import.project_master",
    "import.vendor_master",
    "import.worker_roster",
}


def test_bundled_matrix_covers_critical_business_rules_and_all_imports() -> None:
    matrix = load_migration_matrix()
    validated = validate_migration_matrix(matrix)
    rule_ids = {rule["rule_id"] for rule in validated["rules"]}

    assert EXPECTED_IMPORT_RULES <= rule_ids
    assert {
        "recognition.project",
        "recognition.cost_code",
        "recognition.vendor",
        "split.rebuild",
        "contract.attribution",
        "finance.six_metrics",
        "finance.off_process",
        "finance.summary_views",
        "lifecycle.delete_restore",
        "mutation.revision_idempotency",
        "ai.result_writeback",
    } <= rule_ids
    assert not [
        rule
        for rule in validated["rules"]
        if rule["classification"] == "INTENTIONALLY_CHANGED" and not rule.get("user_approval_id")
    ]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"classification": "UNKNOWN"}, "classification"),
        ({"classification": "INTENTIONALLY_CHANGED"}, "user_approval_id"),
        ({"classification": "REIMPLEMENTED"}, "canonical_reference or differential_fixture"),
    ],
)
def test_matrix_validation_fails_closed(change: dict[str, str], message: str) -> None:
    matrix = deepcopy(load_migration_matrix())
    matrix["rules"][0].pop("canonical_reference", None)
    matrix["rules"][0].pop("differential_fixture", None)
    matrix["rules"][0].pop("user_approval_id", None)
    matrix["rules"][0].update(change)

    with pytest.raises(SemanticParityError, match=message):
        validate_migration_matrix(matrix)


def test_comparator_reports_each_semantic_field_and_record_identity() -> None:
    reference = _semantic_record("record-1")
    candidate = deepcopy(reference)
    changed_values: dict[str, object] = {
        "project": "project-2",
        "cost_code": "03-10-0020",
        "amount": "101.00",
        "contract_attribution": "contract-2",
        "split_result": [{"cost_code": "03-10-0020", "amount": "101.00"}],
        "incurred_cost": "101.00",
        "paid_amount": "81.00",
        "pending_cost": "21.00",
        "dynamic_cost": "121.00",
        "remaining_unpaid": "41.00",
        "budget_overrun": "1.00",
        "deleted": True,
        "revision": 8,
    }
    candidate.update(changed_values)

    differences = compare_semantic_records([reference], [candidate])

    assert {difference["field"] for difference in differences} == set(
        SEMANTIC_COMPARISON_FIELDS[1:]
    )
    assert {difference["record_identity"] for difference in differences} == {"record-1"}
    assert all(
        "reference" in difference and "candidate" in difference for difference in differences
    )


def test_comparator_fails_closed_for_missing_extra_and_duplicate_records() -> None:
    record = _semantic_record("record-1")
    assert compare_semantic_records([record], []) == [
        {
            "record_identity": "record-1",
            "field": "record_identity",
            "reference": "record-1",
            "candidate": None,
            "kind": "missing_candidate_record",
        }
    ]
    assert compare_semantic_records([], [record]) == [
        {
            "record_identity": "record-1",
            "field": "record_identity",
            "reference": None,
            "candidate": "record-1",
            "kind": "extra_candidate_record",
        }
    ]
    with pytest.raises(SemanticParityError, match="duplicate record identity"):
        compare_semantic_records([record, record], [record])


def test_comparator_reports_missing_required_fields_instead_of_equating_none() -> None:
    reference = _semantic_record("record-1")
    candidate = _semantic_record("record-1")
    reference.pop("project")
    candidate.pop("project")

    assert compare_semantic_records([reference], [candidate]) == [
        {
            "record_identity": "record-1",
            "field": "project",
            "reference": None,
            "candidate": None,
            "kind": "missing_both_fields",
        }
    ]


def test_matrix_evaluation_requires_zero_diff_for_every_reimplemented_fixture() -> None:
    matrix = load_migration_matrix()
    record = _semantic_record("record-1")
    fixture_ids = {
        rule["differential_fixture"]
        for rule in matrix["rules"]
        if rule["classification"] == "REIMPLEMENTED" and rule.get("differential_fixture")
    }
    fixtures = {
        fixture_id: {"reference": [record], "candidate": [deepcopy(record)]}
        for fixture_id in fixture_ids
    }

    assert evaluate_migration_matrix(matrix, differential_fixtures={})["ready"] is False
    evaluated = evaluate_migration_matrix(matrix, differential_fixtures=fixtures)
    assert evaluated["ready"] is True
    assert evaluated["unapproved_intentionally_changed"] == 0
    assert not [result for result in evaluated["results"] if result["status"] != "PASS"]

    fixtures["finance.complex_contract_off_process.v1"]["candidate"][0]["remaining_unpaid"] = "0.00"
    red = evaluate_migration_matrix(matrix, differential_fixtures=fixtures)
    assert red["ready"] is False
    assert [
        difference
        for result in red["results"]
        for difference in result.get("differences", [])
        if difference["field"] == "remaining_unpaid"
    ]


def test_matrix_evaluation_accepts_only_the_tracked_empty_off_process_baseline() -> None:
    matrix = load_migration_matrix()
    record = _semantic_record("record-1")
    fixture_ids = {
        rule["differential_fixture"]
        for rule in matrix["rules"]
        if rule["classification"] == "REIMPLEMENTED" and rule.get("differential_fixture")
    }
    fixtures = {
        fixture_id: {"reference": [record], "candidate": [deepcopy(record)]}
        for fixture_id in fixture_ids
    }
    fixtures["import.off_process_cost.v1"] = {"reference": [], "candidate": []}

    evaluated = evaluate_migration_matrix(matrix, differential_fixtures=fixtures)

    assert evaluated["ready"] is True
    fixtures["import.contract_ledger.v1"] = {"reference": [], "candidate": []}
    red = evaluate_migration_matrix(matrix, differential_fixtures=fixtures)
    contract = next(
        result for result in red["results"] if result["rule_id"] == "import.contract_ledger"
    )
    assert contract["status"] == "RED"
    assert contract["reason"] == "differential_fixture_malformed"


def test_gate_collects_all_view_shape_gaps_without_discarding_green_leaf_evidence() -> None:
    matrix = load_migration_matrix()
    scenario = _gate_scenario()
    legacy = _gate_evidence(matrix, execution_path="legacy_canonical_pure")
    cloud = _gate_evidence(matrix, execution_path="cloud_api_job_postgres")
    cloud["views"]["cost_summary"]["details"] = [
        {"row_key": "project-1", "values": {"dynamic_cost": 10}},
        {"id": "project-2", "values": {"dynamic_cost": 20}},
    ]

    result = run_business_semantic_parity_gate(
        matrix=matrix,
        scenario=scenario,
        legacy_runner=_StaticRunner(legacy),
        cloud_runner=_StaticRunner(cloud),
    )

    assert result["ready"] is False
    assert result["leaf_multiset"]["ready"] is True
    assert result["matrix"]["ready"] is True
    gaps = [
        difference
        for difference in result["view_differences"]
        if difference.get("kind") == "semantic_shape_gap"
        and difference.get("view") == "cost_summary"
        and difference.get("comparison") == "legacy_to_cloud"
    ]
    by_field = {gap["field"]: gap for gap in gaps}
    assert by_field["record_identity"]["count"] == 2
    assert by_field["record_identity"]["first_record_keys"] == ["project-1", "project-2"]
    assert by_field["project"]["count"] == 2
    assert "evidence.semantic_shape" not in result["uncovered"]


def test_complex_financial_golden_is_a_fixed_independent_oracle() -> None:
    fixture = complex_financial_golden_fixture()

    assert fixture["input"] == {
        "budget_amount": 20000,
        "contracts": [
            {"contract_id": "contract-a", "contract_amount": 8000, "payments": [6000]},
            {"contract_id": "contract-b", "contract_amount": 4000, "payments": [5000]},
        ],
        "non_contract_payments": [1500],
        "off_process_costs": [
            {"off_process_cost_id": "off-process-1", "amount": 3000, "payments": [1000, 500]}
        ],
    }
    assert fixture["expected"] == {
        "incurred_cost": 17500,
        "paid_amount": 14000,
        "pending_cost": 2500,
        "dynamic_cost": 20000,
        "remaining_unpaid": 6000,
        "budget_overrun": 0,
    }
    assert fixture["lower_budget_expected"] == {
        "budget_amount": 15000,
        "incurred_cost": 17500,
        "paid_amount": 14000,
        "pending_cost": 0,
        "dynamic_cost": 17500,
        "remaining_unpaid": 3500,
        "budget_overrun": 2500,
    }


def test_split_golden_has_five_projects_seven_cost_codes_and_seven_leaves() -> None:
    fixture = golden_split_fixture()
    leaves = fixture["expected_leaf_rows"]

    assert len(leaves) == 7
    assert {leaf["project_id"] for leaf in leaves} == {
        "project-1",
        "project-2",
        "project-3",
        "project-4",
        "project-5",
    }
    assert len({leaf["cost_code"] for leaf in leaves}) == 7
    assert (
        compare_leaf_multiset(
            leaves,
            deepcopy(leaves),
            parent_amounts=fixture["parent_amounts"],
        )["ready"]
        is True
    )


@pytest.mark.parametrize("candidate_count", [1, 3, 10])
def test_split_leaf_count_drift_is_red(candidate_count: int) -> None:
    fixture = golden_split_fixture()
    reference = fixture["expected_leaf_rows"]
    if candidate_count <= len(reference):
        candidate = deepcopy(reference[:candidate_count])
    else:
        candidate = deepcopy(reference)
        for occurrence in range(len(reference) + 1, candidate_count + 1):
            extra = deepcopy(reference[-1])
            extra["leaf_identity"] = f"flow-a:leaf:{occurrence}"
            extra["record_key"] = f"flow-a:leaf:{occurrence}"
            extra["occurrence"] = occurrence
            candidate.append(extra)

    result = compare_leaf_multiset(
        reference,
        candidate,
        parent_amounts=fixture["parent_amounts"],
    )

    assert result["ready"] is False
    assert result["difference_counts"]["missing_leaf" if candidate_count < 7 else "extra_leaf"]


@pytest.mark.parametrize("field", LEAF_COMPARISON_FIELDS[1:])
def test_split_any_leaf_field_drift_is_red(field: str) -> None:
    fixture = golden_split_fixture()
    reference = fixture["expected_leaf_rows"]
    candidate = deepcopy(reference)
    candidate[0][field] = _changed_leaf_value(field, candidate[0][field])

    result = compare_leaf_multiset(
        reference,
        candidate,
        parent_amounts=fixture["parent_amounts"],
    )

    assert result["ready"] is False
    assert sum(result["difference_counts"].values()) >= 1
    assert set(result["difference_counts"]) == set(LEAF_DIFFERENCE_CATEGORIES)


def test_split_duplicate_persistence_and_amount_nonconservation_are_red() -> None:
    fixture = golden_split_fixture()
    reference = fixture["expected_leaf_rows"]
    candidate = deepcopy(reference) + [deepcopy(reference[0])]

    result = compare_leaf_multiset(
        reference,
        candidate,
        parent_amounts=fixture["parent_amounts"],
    )

    assert result["difference_counts"]["duplicate_persistence"] == 1
    assert result["difference_counts"]["amount_nonconservation"] >= 1


def test_candidate_cent_residual_change_is_blocking_semantic_drift() -> None:
    fixture = golden_split_fixture()
    reference = deepcopy(fixture["expected_leaf_rows"][:3])
    for index, row in enumerate(reference, start=1):
        row["leaf_identity"] = f"rounding-parent:leaf-{index}"
        row["parent_stable_identity"] = "rounding-parent"
        row["record_key"] = f"rounding-leaf-{index}"
        row["occurrence"] = index
        row["amount"] = "33.33"
        row["rounding_delta"] = "0.01"
    candidate = deepcopy(reference)
    candidate[-1]["amount"] = "33.34"
    for row in candidate:
        row["rounding_delta"] = "0.00"

    result = compare_leaf_multiset(
        reference,
        candidate,
        parent_amounts={"rounding-parent": "100.00"},
    )

    assert result["ready"] is False
    assert result["difference_counts"]["field_mismatch"] == 4
    assert result["known_bug_fixed"] == []


def test_identical_ineffective_leaf_amounts_do_not_create_false_nonconservation() -> None:
    fixture = golden_split_fixture()
    reference = deepcopy(fixture["expected_leaf_rows"][:1])
    reference[0]["effective"] = False
    candidate = deepcopy(reference)

    result = compare_leaf_multiset(
        reference,
        candidate,
        parent_amounts={
            reference[0]["parent_stable_identity"]: str(float(reference[0]["amount"]) + 1.0)
        },
    )

    assert result["ready"] is True
    assert result["difference_counts"]["amount_nonconservation"] == 0


def test_project_recognition_drift_remains_blocking() -> None:
    fixture = golden_split_fixture()
    reference = deepcopy(fixture["expected_leaf_rows"])
    candidate = deepcopy(reference)
    candidate[0]["project_id"] = "S0205"
    candidate[0]["project_name"] = "399 N Capitol Ave, San Jose, CA 95133"

    result = compare_leaf_multiset(
        reference,
        candidate,
        parent_amounts=fixture["parent_amounts"],
    )

    assert result["ready"] is False
    assert result["approved_changes"] == []
    assert {
        (item["field"], item["reference"], item["candidate"]) for item in result["differences"]
    } == {
        ("project_id", reference[0]["project_id"], "S0205"),
        ("project_name", reference[0]["project_name"], "399 N Capitol Ave, San Jose, CA 95133"),
    }


def test_phase9_local_authority_manual_split_repair_is_not_blocking() -> None:
    fixture = golden_split_fixture()
    reference = [deepcopy(fixture["expected_leaf_rows"][0])]
    reference[0]["leaf_identity"] = (
        "speed_lark:speed_lark:request:202508080029:3796207282261791792-L1"
    )
    reference[0]["parent_stable_identity"] = "speed_lark:request:202508080029"
    reference[0]["record_key"] = "3796207282261791792-L1"
    reference[0]["manual_override_state"] = {
        "is_user_modified": False,
        "split_basis": "",
        "warning_flags": ["unknown_cost_code"],
    }
    candidate = deepcopy(reference)
    candidate[0]["manual_override_state"]["is_user_modified"] = True

    result = compare_leaf_multiset(
        reference,
        candidate,
        parent_amounts={"speed_lark:request:202508080029": reference[0]["amount"]},
    )

    assert result["ready"] is True
    assert result["differences"] == []
    assert result["approved_changes"] == [
        {
            "category": "unrecognized_state_changed",
            "leaf_identity": reference[0]["leaf_identity"],
            "field": "manual_override_state",
            "reference": reference[0]["manual_override_state"],
            "candidate": candidate[0]["manual_override_state"],
            "classification": "KNOWN_BUG_FIXED",
            "approval_id": "PHASE9_P1_11_LOCAL_AUTHORITY_SPLIT_ROWS",
        }
    ]


def test_manual_split_text_newlines_are_canonicalized_without_hiding_state_drift() -> None:
    fixture = golden_split_fixture()
    reference = deepcopy(fixture["expected_leaf_rows"])
    candidate = deepcopy(reference)
    reference[0]["manual_override_state"] = {
        "is_user_modified": True,
        "split_basis": "first\r\nsecond",
        "warning_flags": [],
    }
    candidate[0]["manual_override_state"] = {
        "is_user_modified": True,
        "split_basis": "first\nsecond",
        "warning_flags": [],
    }

    result = compare_leaf_multiset(
        reference,
        candidate,
        parent_amounts=fixture["parent_amounts"],
    )

    assert result["ready"] is True
    assert result["differences"] == []


def test_split_duplicate_composite_persistence_key_is_red_even_with_new_leaf_id() -> None:
    fixture = golden_split_fixture()
    reference = fixture["expected_leaf_rows"]
    duplicate = deepcopy(reference[0])
    duplicate["leaf_identity"] = "different-leaf-id"

    result = compare_leaf_multiset(
        reference,
        deepcopy(reference) + [duplicate],
        parent_amounts=fixture["parent_amounts"],
    )

    assert result["difference_counts"]["duplicate_persistence"] == 1


def test_business_semantic_parity_gate_closes_matrix_operations_views_and_clients() -> None:
    matrix = load_migration_matrix()
    scenario = _gate_scenario()
    legacy_evidence = _gate_evidence(matrix, execution_path="legacy_canonical_pure")
    cloud_evidence = _gate_evidence(matrix, execution_path="cloud_api_job_postgres")

    result = run_business_semantic_parity_gate(
        matrix=matrix,
        scenario=scenario,
        legacy_runner=_StaticRunner(legacy_evidence),
        cloud_runner=_StaticRunner(cloud_evidence),
    )

    assert result["gate"] == "BUSINESS_SEMANTIC_PARITY_GATE"
    assert result["ready"] is True
    assert result["uncovered"] == []
    assert result["unauthorized_changes"] == 0
    assert not result["operation_differences"]
    assert not result["view_differences"]

    changed = deepcopy(cloud_evidence)
    changed["operations"]["concurrent_edit"][0]["revision"] = 99
    changed["clients"]["account_b"]["views"]["cost_summary"]["content_hash"] = "changed"
    red = run_business_semantic_parity_gate(
        matrix=matrix,
        scenario=scenario,
        legacy_runner=_StaticRunner(legacy_evidence),
        cloud_runner=_StaticRunner(changed),
    )
    assert red["ready"] is False
    assert red["operation_differences"]
    assert red["view_differences"]


def test_gate_evidence_is_deterministic_json_with_sha256(tmp_path) -> None:
    evidence = {
        "gate": "BUSINESS_SEMANTIC_PARITY_GATE",
        "ready": True,
        "uncovered": [],
    }
    first = write_semantic_parity_evidence(tmp_path / "first.json", evidence)
    second = write_semantic_parity_evidence(tmp_path / "second.json", evidence)

    assert first["ready"] is True
    assert first["sha256"] == second["sha256"]
    assert (tmp_path / "first.json").read_text(encoding="utf-8").endswith("\n")
    with pytest.raises(SemanticParityError, match="different bytes"):
        write_semantic_parity_evidence(tmp_path / "first.json", {**evidence, "ready": False})


def test_gate_evidence_writer_does_not_buffer_complete_json(monkeypatch, tmp_path) -> None:
    import business_api.semantic_parity as semantic_parity

    monkeypatch.setattr(
        semantic_parity.json,
        "dumps",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("complete JSON string buffered")
        ),
    )
    evidence = {"gate": "BUSINESS_SEMANTIC_PARITY_GATE", "ready": True}
    output = tmp_path / "streamed.json"

    first = semantic_parity.write_semantic_parity_evidence(output, evidence)
    second = semantic_parity.write_semantic_parity_evidence(output, evidence)

    raw = output.read_bytes()
    assert raw == (b'{\n  "gate": "BUSINESS_SEMANTIC_PARITY_GATE",\n  "ready": true\n}\n')
    assert first["sha256"] == second["sha256"] == hashlib.sha256(raw).hexdigest()
    with pytest.raises(SemanticParityError, match="different bytes"):
        semantic_parity.write_semantic_parity_evidence(
            output, {"gate": "BUSINESS_SEMANTIC_PARITY_GATE", "ready": False}
        )


def test_gate_cli_loads_evidence_and_scenario_from_file_objects(monkeypatch, tmp_path) -> None:
    from scripts.phase9_semantic_parity import JsonEvidenceRunner, _load_json_object

    path = tmp_path / "evidence.json"
    path.write_text('{"ready":true}', encoding="utf-8")
    monkeypatch.setattr(
        type(path),
        "read_text",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("complete JSON text buffered")
        ),
    )

    assert _load_json_object(path) == {"ready": True}
    assert JsonEvidenceRunner(path).run({}) == {"ready": True}


def test_gate_fails_closed_for_identity_malformed_operation_and_unauthorized_change() -> None:
    matrix = load_migration_matrix()
    scenario = _gate_scenario()
    legacy = _gate_evidence(matrix, execution_path="legacy_canonical_pure")
    cloud = _gate_evidence(matrix, execution_path="cloud_api_job_postgres")

    missing_identity = deepcopy(scenario)
    missing_identity.pop("release_identity")
    red = run_business_semantic_parity_gate(
        matrix=matrix,
        scenario=missing_identity,
        legacy_runner=_StaticRunner(legacy),
        cloud_runner=_StaticRunner(cloud),
    )
    assert red["ready"] is False
    assert "scenario.release_identity" in red["uncovered"]

    malformed = deepcopy(cloud)
    malformed["operations"]["create"] = []
    red = run_business_semantic_parity_gate(
        matrix=matrix,
        scenario=scenario,
        legacy_runner=_StaticRunner(legacy),
        cloud_runner=_StaticRunner(malformed),
    )
    assert red["ready"] is False
    assert "operation.create" in red["uncovered"]

    unauthorized_matrix = deepcopy(matrix)
    unauthorized_matrix["rules"][0]["classification"] = "INTENTIONALLY_CHANGED"
    unauthorized_matrix["rules"][0].pop("user_approval_id", None)
    red = run_business_semantic_parity_gate(
        matrix=unauthorized_matrix,
        scenario=scenario,
        legacy_runner=_StaticRunner(legacy),
        cloud_runner=_StaticRunner(cloud),
    )
    assert red["ready"] is False
    assert red["unauthorized_changes"] == 1


def _changed_leaf_value(field: str, value: object) -> object:
    if field in {"amount", "rounding_delta"}:
        return "999.99"
    if field in {"deleted", "effective", "is_leaf"}:
        return not bool(value)
    if field == "occurrence":
        return int(value) + 1
    return f"changed-{value}"


class _StaticRunner:
    def __init__(self, evidence: dict[str, object]) -> None:
        self._evidence = evidence

    def run(self, scenario: dict[str, object]) -> dict[str, object]:
        assert scenario["all_active_source"] is True
        return deepcopy(self._evidence)


def _gate_scenario() -> dict[str, object]:
    fixture = golden_split_fixture()
    source_records = [
        {"source_key": "speed_lark", "record_key": "flow-a"},
        {"source_key": "payment_lark", "record_key": "flow-b"},
        {"source_key": "ramp", "record_key": "flow-c"},
    ]
    return {
        "all_active_source": True,
        "normalized_source_records": source_records,
        "active_source_manifest": {
            "record_count": len(source_records),
            "content_hash": canonical_evidence_hash(source_records),
            "source_counts": {"speed_lark": 1, "payment_lark": 1, "ramp": 1},
        },
        "release_identity": {
            "commit": "a" * 40,
            "tree": "b" * 40,
            "source_archive_sha256": "c" * 64,
        },
        "project_master_revision": 4,
        "project_master_manifest": {"active_record_count": 438, "max_revision": 4},
        "cost_code_dict_revision": 6,
        "parent_amounts": fixture["parent_amounts"],
        "operation_sequence": list(REQUIRED_OPERATION_SEQUENCE),
    }


def _gate_evidence(matrix: dict[str, object], *, execution_path: str) -> dict[str, object]:
    record = _semantic_record("record-1")
    fixture_ids = {
        rule["differential_fixture"]
        for rule in matrix["rules"]
        if rule["classification"] == "REIMPLEMENTED" and rule.get("differential_fixture")
    }
    view_payload = {
        "details": [deepcopy(record)],
        "summary": {"dynamic_cost": "120.00", "paid_amount": "80.00"},
        "revision": "revision-7",
        "content_hash": "content-hash-7",
    }
    views = {view: deepcopy(view_payload) for view in REQUIRED_VIEW_KEYS}
    scenario = _gate_scenario()
    release_identity = scenario["release_identity"]
    evidence = {
        "execution_path": execution_path,
        "input_binding": {
            "source_content_hash": scenario["active_source_manifest"]["content_hash"],
            "project_master_revision": 4,
            "project_master_manifest": {"active_record_count": 438, "max_revision": 4},
            "cost_code_dict_revision": 6,
            **release_identity,
        },
        "differential_fixtures": {fixture_id: [deepcopy(record)] for fixture_id in fixture_ids},
        "leaf_rows": golden_split_fixture()["expected_leaf_rows"],
        "operations": {operation: [deepcopy(record)] for operation in REQUIRED_OPERATION_SEQUENCE},
        "views": views,
        "clients": {
            "account_a": {"views": deepcopy(views)},
            "account_b": {"views": deepcopy(views)},
        },
    }
    if execution_path == "cloud_api_job_postgres":
        evidence["postgres_binding"] = {
            "engine": "postgresql",
            "mode": "shadow",
            "database_fingerprint": "pg-shadow-fixture",
            "source_record_count": 3,
        }
    return evidence


def _semantic_record(identity: str) -> dict[str, object]:
    return {
        "record_identity": identity,
        "project": "project-1",
        "cost_code": "03-10-0010",
        "amount": "100.00",
        "contract_attribution": "contract-1",
        "split_result": [{"cost_code": "03-10-0010", "amount": "100.00"}],
        "incurred_cost": "100.00",
        "paid_amount": "80.00",
        "pending_cost": "20.00",
        "dynamic_cost": "120.00",
        "remaining_unpaid": "40.00",
        "budget_overrun": "0.00",
        "deleted": False,
        "revision": 7,
    }
