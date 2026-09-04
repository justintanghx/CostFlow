from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

import pytest

import business_api.semantic_parity as semantic_parity
from business_api.financial_consistency import build_financial_contract
from business_api.semantic_parity import (
    APPROVED_DECIMAL_VENDOR_AMOUNTS,
    DECIMAL_VENDOR_AGGREGATION_APPROVAL_ID,
    LEAF_COMPARISON_FIELDS,
    LEAF_DIFFERENCE_CATEGORIES,
    REQUIRED_OPERATION_SEQUENCE,
    REQUIRED_VIEW_KEYS,
    SEMANTIC_COMPARISON_FIELDS,
    SemanticParityError,
    approved_money_aggregate,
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
from business_api.semantic_view_surface import (
    COMPOSITE_VIEW_KEYS,
    CORRECTNESS_FOOTER_FIELDS,
    CORRECTNESS_VALUE_FIELDS,
    COST_CODE_DISPLAY_FIELDS,
    SEMANTIC_CORRECTNESS_FIELDS,
    _canonical_composite_widget,
    build_actual_view_evidence,
    compare_view_surfaces,
)
from business_api.semantic_view_surface import (
    canonical_hash as canonical_surface_hash,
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

EXPECTED_RULE_ORACLE_PROFILES = {
    "ai.result_writeback": "calculation_2_2_0_p1",
    "contract.attribution": "calculation_2_2_0_p1",
    "finance.off_process": "approved_2_2_2_override",
    "finance.six_metrics": "approved_2_2_2_override",
    "finance.summary_views": "approved_2_2_2_override",
    "import.contract_ledger": "calculation_2_2_0_p1",
    "import.cost_code_dict": "calculation_2_2_0_p1",
    "import.off_process_cost": "calculation_2_2_0_p1",
    "import.project_area": "calculation_2_2_0_p1",
    "import.project_budget": "calculation_2_2_0_p1",
    "import.project_master": "calculation_2_2_0_p1",
    "import.source_payment_lark": "calculation_2_2_0_p1",
    "import.source_ramp": "approved_2_2_2_override",
    "import.source_speed_lark": "calculation_2_2_0_p1",
    "import.vendor_master": "calculation_2_2_0_p1",
    "import.worker_roster": "calculation_2_2_0_p1",
    "lifecycle.delete_restore": "calculation_2_2_0_p1",
    "mutation.revision_idempotency": "current_cloud_architecture",
    "recognition.cost_code": "recognition_2_1_27",
    "recognition.project": "recognition_2_1_27",
    "recognition.vendor": "recognition_2_1_27",
    "split.rebuild": "calculation_2_2_0_p1",
}


def test_approved_money_aggregate_sums_decimal_and_rounds_half_up_once() -> None:
    assert approved_money_aggregate(["0.004", "0.001"]) == Decimal("0.01")
    assert approved_money_aggregate(["117211.770", "0.005"]) == Decimal("117211.78")


def test_decimal_vendor_adjudication_accepts_only_exact_bound_totals() -> None:
    def leaf(vendor_id: str, amount: str) -> dict[str, object]:
        return {
            "leaf_identity": f"leaf-{vendor_id}",
            "project_id": "project-1",
            "recognition_rule": {"project": "confirmed"},
            "vendor_attribution": {
                "vendor_id": vendor_id,
                "vendor_name": vendor_id,
            },
            "amount": amount,
        }

    rows = [
        leaf("VEN-0167", "117211.775"),
        leaf("VEN-0347", "201408.965"),
    ]
    bindings = [
        {
            "approval_id": DECIMAL_VENDOR_AGGREGATION_APPROVAL_ID,
            "leaf_identity": f"leaf-{vendor_id}",
            "view": "recognition.vendor",
            "record_identity": vendor_id,
            "semantic_field": semantic_field,
        }
        for vendor_id in APPROVED_DECIMAL_VENDOR_AMOUNTS
        for semantic_field in ("amount", "split_result")
    ]
    reference_records = [
        semantic_parity._vendor_aggregate_record(
            vendor_id,
            member_ids={f"leaf-{vendor_id}"},
            rows_by_leaf={f"leaf-{vendor_id}": row},
            active_project_ids=frozenset({"project-1"}),
        )
        for vendor_id, row in zip(APPROVED_DECIMAL_VENDOR_AMOUNTS, rows, strict=True)
    ]

    differences, used_bindings = semantic_parity._approved_decimal_vendor_aggregate_differences(
        bindings=bindings,
        active_project_ids=frozenset({"project-1"}),
        reference_records=reference_records,
        legacy_leaf_rows=rows,
        cloud_leaf_rows=rows,
    )

    assert len(differences) == 4
    assert {difference["field"] for difference in differences} == {
        "amount",
        "split_result",
    }
    assert used_bindings == sorted(
        bindings,
        key=lambda item: (
            item["approval_id"],
            item["leaf_identity"],
            item["record_identity"],
            item["semantic_field"],
        ),
    )
    drifted = deepcopy(rows)
    drifted[0]["amount"] = "117211.785"
    assert semantic_parity._approved_decimal_vendor_aggregate_differences(
        bindings=bindings,
        active_project_ids=frozenset({"project-1"}),
        reference_records=reference_records,
        legacy_leaf_rows=rows,
        cloud_leaf_rows=drifted,
    ) == ([], [])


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


def test_bundled_matrix_has_complete_composite_oracle_contract() -> None:
    validated = validate_migration_matrix(load_migration_matrix())

    assert {
        rule["rule_id"]: rule["oracle_profile"] for rule in validated["rules"]
    } == EXPECTED_RULE_ORACLE_PROFILES
    profiles = validated["oracle_profiles"]
    assert profiles["recognition_2_1_27"] == {
        "source_kind": "EXACT_GIT_SOURCE",
        "version": "2.1.27",
        "commit": "08a6e0c0662752ee8797a8a0af288ae02d3932a2",
        "tree": "4edf410f21026441a88e772648a331e3187629db",
        "scope": [
            "project_name_recognition",
            "vendor_name_recognition",
            "cost_code_recognition",
            "cost_code_final_automatic_contract_alignment",
        ],
    }
    assert profiles["calculation_2_2_0_p1"] == {
        "source_kind": "EXACT_GIT_SOURCE",
        "version": "2.2.0",
        "tag": "v2.2.0-phase9",
        "commit": "265c93fef12035a72bce302b5893c74e7985a879",
        "tree": "bf7be04e6233a6638cdacbd2206dafef0a1e9759",
        "scope": [
            "non_recognition_calculation",
            "import_and_feature_baseline",
            "contract_entity_attribution",
        ],
    }
    assert all("base_oracle_profile" not in rule for rule in validated["rules"])


def test_matrix_validation_rejects_incomplete_or_reassigned_oracle_provenance() -> None:
    missing = deepcopy(load_migration_matrix())
    missing["rules"][0].pop("oracle_profile")
    with pytest.raises(SemanticParityError, match="oracle_profile"):
        validate_migration_matrix(missing)

    reassigned = deepcopy(load_migration_matrix())
    contract_rule = next(
        rule for rule in reassigned["rules"] if rule["rule_id"] == "contract.attribution"
    )
    contract_rule["oracle_profile"] = "recognition_2_1_27"
    with pytest.raises(SemanticParityError, match="oracle_profile"):
        validate_migration_matrix(reassigned)

    unbound = deepcopy(load_migration_matrix())
    unbound["oracle_profiles"]["calculation_2_2_0_p1"]["tree"] = "0" * 40
    with pytest.raises(SemanticParityError, match="profile binding"):
        validate_migration_matrix(unbound)

    exposed_base = deepcopy(load_migration_matrix())
    ramp_rule = next(
        rule for rule in exposed_base["rules"] if rule["rule_id"] == "import.source_ramp"
    )
    ramp_rule["base_oracle_profile"] = "calculation_2_2_0_p1"
    with pytest.raises(SemanticParityError, match="public rule exposes base_oracle_profile"):
        validate_migration_matrix(exposed_base)


@pytest.mark.parametrize(
    ("profile_id", "field"),
    [
        (profile_id, field)
        for profile_id in (
            "approved_2_2_2_override",
            "current_cloud_architecture",
        )
        for field in ("version", "commit", "tree")
    ],
)
def test_matrix_validation_requires_explicit_null_non_git_profile_identity(
    profile_id: str,
    field: str,
) -> None:
    matrix = deepcopy(load_migration_matrix())
    matrix["oracle_profiles"][profile_id].pop(field)

    with pytest.raises(
        SemanticParityError,
        match=rf"profile binding is invalid for {profile_id}",
    ):
        validate_migration_matrix(matrix)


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


def test_cross_system_comparator_requires_revision_fields_but_not_equal_revision_values() -> None:
    reference = _semantic_record("record-1")
    candidate = deepcopy(reference)
    reference["split_result"] = {"lines": [{"id": "line-1", "revision": 1}]}
    candidate["split_result"] = {"lines": [{"id": "line-1", "revision": 9}]}
    candidate["revision"] = 12

    assert compare_semantic_records([reference], [candidate], cross_system=True) == []

    candidate.pop("revision")
    assert compare_semantic_records([reference], [candidate], cross_system=True) == [
        {
            "record_identity": "record-1",
            "field": "revision",
            "reference": reference["revision"],
            "candidate": None,
            "kind": "missing_candidate_field",
        }
    ]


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
        rule["differential_fixture"] for rule in matrix["rules"] if rule.get("differential_fixture")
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
        rule["differential_fixture"] for rule in matrix["rules"] if rule.get("differential_fixture")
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


def test_gate_rejects_composite_view_shape_gaps_even_when_actual_evidence_matches() -> None:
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


def test_equal_reference_and_candidate_totals_still_bind_to_effective_parent_amount() -> None:
    fixture = golden_split_fixture()
    reference = deepcopy(fixture["expected_leaf_rows"])
    reference[0]["amount"] = str(Decimal(str(reference[0]["amount"])) - Decimal("1"))
    candidate = deepcopy(reference)

    result = compare_leaf_multiset(
        reference,
        candidate,
        parent_amounts=fixture["parent_amounts"],
    )

    assert result["ready"] is False
    assert result["difference_counts"]["amount_nonconservation"] == 1


def test_currency_parity_ignores_only_subcent_representation_noise() -> None:
    fixture = golden_split_fixture()
    reference = [deepcopy(fixture["expected_leaf_rows"][0])]
    candidate = deepcopy(reference)
    parent = reference[0]["parent_stable_identity"]
    reference[0]["amount"] = "100.005"
    candidate[0]["amount"] = "100.0049"
    reference[0]["rounding_delta"] = "0"
    candidate[0]["rounding_delta"] = "0.0001"

    result = compare_leaf_multiset(
        reference,
        candidate,
        parent_amounts={parent: "100.005"},
    )

    assert result["ready"] is True
    assert not result["differences"]


def test_candidate_cent_residual_fix_is_classified_by_amount_conservation_invariant() -> None:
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

    assert result["ready"] is True
    assert result["difference_counts"]["field_mismatch"] == 0
    assert result["difference_counts"]["amount_nonconservation"] == 0
    assert len(result["approved_changes"]) == 5
    assert {item["classification"] for item in result["approved_changes"]} == {"KNOWN_BUG_FIXED"}
    assert {item["approval_id"] for item in result["approved_changes"]} == {
        "PHASE4_AMOUNT_CONSERVATION_HARD_GATE"
    }


def test_each_side_conserves_its_bound_source_amount_before_amount_fix_is_approved() -> None:
    fixture = golden_split_fixture()
    reference = [deepcopy(fixture["expected_leaf_rows"][0])]
    candidate = deepcopy(reference)
    parent = reference[0]["parent_stable_identity"]
    candidate[0]["amount"] = str(Decimal(str(reference[0]["amount"])) + Decimal("1"))

    result = compare_leaf_multiset(
        reference,
        candidate,
        parent_amounts={parent: reference[0]["amount"]},
        candidate_parent_amounts={parent: candidate[0]["amount"]},
    )

    assert result["ready"] is True
    assert result["differences"] == []
    assert {change["approval_id"] for change in result["approved_changes"]} == {
        "PHASE4_AMOUNT_CONSERVATION_HARD_GATE"
    }


def test_cent_residual_is_not_approved_when_candidate_still_does_not_conserve() -> None:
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
    candidate[-1]["amount"] = "33.35"
    for row in candidate:
        row["rounding_delta"] = "-0.01"

    result = compare_leaf_multiset(
        reference,
        candidate,
        parent_amounts={"rounding-parent": "100.00"},
    )

    assert result["ready"] is False
    assert result["difference_counts"]["field_mismatch"] == 4
    assert result["difference_counts"]["amount_nonconservation"] == 1
    assert result["approved_changes"] == []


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


def test_recognition_drift_is_approved_only_when_recognition_oracles_pass() -> None:
    fixture = golden_split_fixture()
    reference = [deepcopy(fixture["expected_leaf_rows"][0])]
    candidate = deepcopy(reference)
    candidate[0]["project_id"] = "S0205"
    candidate[0]["project_name"] = "399 N Capitol Ave, San Jose, CA 95133"

    result = compare_leaf_multiset(
        reference,
        candidate,
        parent_amounts={
            reference[0]["parent_stable_identity"]: reference[0]["amount"],
        },
        allow_recognition_oracle_changes=True,
    )

    assert result["ready"] is True
    assert result["differences"] == []
    assert {change["approval_id"] for change in result["approved_changes"]} == {
        "POSTGRES_SHARED_AUTHORITY_AND_RECOGNITION_2_1_27"
    }


def test_approved_source_amount_change_propagates_with_final_half_up_rounding() -> None:
    import business_api.semantic_parity as semantic_parity

    legacy_leaf_rows = [
        {
            "leaf_identity": "leaf-1",
            "project_id": "project-1",
            "recognition_rule": {"project": "confirmed"},
            "vendor_attribution": {
                "vendor_id": "vendor-1",
                "vendor_name": "Vendor One",
            },
            "amount": "2.674",
        }
    ]
    cloud_leaf_rows = deepcopy(legacy_leaf_rows)
    cloud_leaf_rows[0]["amount"] = "2.675"
    vendor_differences = semantic_parity.compare_semantic_records(
        [
            {
                "record_identity": "vendor-1",
                "project": "",
                "cost_code": "",
                "amount": "2.67",
                "contract_attribution": [],
                "split_result": {
                    "vendor_id": "vendor-1",
                    "vendor_name": "Vendor One",
                    "flow_count": 1,
                    "split_amount": 2.67,
                },
                "incurred_cost": "0",
                "paid_amount": "0",
                "pending_cost": "0",
                "dynamic_cost": "0",
                "remaining_unpaid": "0",
                "budget_overrun": "0",
                "deleted": False,
                "revision": 0,
            }
        ],
        [
            {
                "record_identity": "vendor-1",
                "project": "",
                "cost_code": "",
                "amount": "2.68",
                "contract_attribution": [],
                "split_result": {
                    "vendor_id": "vendor-1",
                    "vendor_name": "Vendor One",
                    "flow_count": 1,
                    "split_amount": 2.68,
                },
                "incurred_cost": "0",
                "paid_amount": "0",
                "pending_cost": "0",
                "dynamic_cost": "0",
                "remaining_unpaid": "0",
                "budget_overrun": "0",
                "deleted": False,
                "revision": 0,
            }
        ],
        cross_system=True,
    )
    matrix = {
        "unapproved_intentionally_changed": 0,
        "results": [
            {
                "rule_id": "import.worker_roster",
                "status": "RED",
                "reason": "semantic_differences",
                "differences": [
                    {
                        "kind": "field_mismatch",
                        "field": "paid_amount",
                        "reference": "1.00",
                        "candidate": "1.01",
                    }
                ],
            },
            {
                "rule_id": "recognition.vendor",
                "status": "RED",
                "reason": "semantic_differences",
                "differences": list(reversed(vendor_differences)),
            },
        ],
    }
    leaf_result = {
        "ready": True,
        "approved_changes": [
            {
                "approval_id": "PHASE4_AMOUNT_CONSERVATION_HARD_GATE",
                "leaf_identity": "leaf-1",
                "field": "amount",
            }
        ],
    }
    cloud_evidence = {
        "leaf_rows": cloud_leaf_rows,
        "approved_leaf_matrix_project_ids": ["project-1"],
        "approved_leaf_matrix_bindings": [
            {
                "approval_id": approval_id,
                "leaf_identity": "leaf-1",
                "view": "recognition.vendor",
                "record_identity": "vendor-1",
                "semantic_field": semantic_field,
            }
            for approval_id in (
                "PHASE4_AMOUNT_CONSERVATION_HARD_GATE",
                "POSTGRES_SHARED_AUTHORITY_AND_RECOGNITION_2_1_27",
            )
            for semantic_field in ("amount", "split_result")
        ],
        "differential_fixtures": {
            "recognition.vendor.v1": [
                {
                    "record_identity": "vendor-1",
                    "project": "",
                    "cost_code": "",
                    "amount": "2.68",
                    "contract_attribution": [],
                    "split_result": {
                        "vendor_id": "vendor-1",
                        "vendor_name": "Vendor One",
                        "flow_count": 1,
                        "split_amount": 2.68,
                    },
                    "incurred_cost": "0",
                    "paid_amount": "0",
                    "pending_cost": "0",
                    "dynamic_cost": "0",
                    "remaining_unpaid": "0",
                    "budget_overrun": "0",
                    "deleted": False,
                    "revision": 0,
                }
            ]
        },
    }
    legacy_evidence = {
        "differential_fixtures": {
            "recognition.vendor.v1": [
                semantic_parity._vendor_aggregate_record(
                    "vendor-1",
                    member_ids={"leaf-1"},
                    rows_by_leaf={"leaf-1": legacy_leaf_rows[0]},
                    active_project_ids=frozenset({"project-1"}),
                )
            ]
        }
    }
    uncovered: list[str] = []

    semantic_parity._classify_approved_amount_matrix_changes(
        matrix,
        leaf_result=leaf_result,
        legacy=legacy_evidence,
        cloud=cloud_evidence,
        legacy_leaf_rows=legacy_leaf_rows,
        cloud_leaf_rows=cloud_leaf_rows,
        uncovered=uncovered,
    )

    assert uncovered == []
    assert matrix["ready"] is False
    assert matrix["results"][0]["status"] == "RED"
    assert matrix["results"][1]["status"] == "PASS"
    assert matrix["results"][1]["approval_id"] == ("PHASE4_AMOUNT_CONSERVATION_HARD_GATE")
    assert {
        (
            binding["approval_id"],
            binding["leaf_identity"],
            binding["view"],
            binding["record_identity"],
            binding["semantic_field"],
        )
        for binding in matrix["results"][1]["approval_bindings"]
    } == {
        (
            "PHASE4_AMOUNT_CONSERVATION_HARD_GATE",
            "leaf-1",
            "recognition.vendor",
            "vendor-1",
            "amount",
        ),
        (
            "PHASE4_AMOUNT_CONSERVATION_HARD_GATE",
            "leaf-1",
            "recognition.vendor",
            "vendor-1",
            "split_result",
        ),
    }

    fail_closed_matrix = {
        "unapproved_intentionally_changed": 0,
        "results": [
            {
                "rule_id": "recognition.vendor",
                "status": "RED",
                "reason": "semantic_differences",
                "differences": deepcopy(vendor_differences),
            }
        ],
    }
    semantic_parity._classify_approved_amount_matrix_changes(
        fail_closed_matrix,
        leaf_result={
            "ready": True,
            "approved_changes": [
                {
                    "approval_id": "PHASE4_AMOUNT_CONSERVATION_HARD_GATE",
                    "leaf_identity": "missing-leaf",
                    "field": "amount",
                }
            ],
        },
        legacy=legacy_evidence,
        cloud=cloud_evidence,
        legacy_leaf_rows=legacy_leaf_rows,
        cloud_leaf_rows=cloud_leaf_rows,
        uncovered=[],
    )
    assert fail_closed_matrix["ready"] is False
    assert fail_closed_matrix["results"][0]["status"] == "RED"

    reassigned_legacy_rows = deepcopy(legacy_leaf_rows)
    reassigned_legacy_rows[0]["vendor_attribution"]["vendor_id"] = "vendor-2"
    reassigned_matrix = {
        "unapproved_intentionally_changed": 0,
        "results": [
            {
                "rule_id": "recognition.vendor",
                "status": "RED",
                "reason": "semantic_differences",
                "differences": deepcopy(vendor_differences),
            }
        ],
    }
    semantic_parity._classify_approved_amount_matrix_changes(
        reassigned_matrix,
        leaf_result=leaf_result,
        legacy=legacy_evidence,
        cloud=cloud_evidence,
        legacy_leaf_rows=reassigned_legacy_rows,
        cloud_leaf_rows=cloud_leaf_rows,
        uncovered=[],
    )
    assert reassigned_matrix["ready"] is False
    assert reassigned_matrix["results"][0]["status"] == "RED"

    cost_code_only_matrix = {
        "unapproved_intentionally_changed": 0,
        "results": [
            {
                "rule_id": "recognition.vendor",
                "status": "RED",
                "reason": "semantic_differences",
                "differences": deepcopy(vendor_differences),
            }
        ],
    }
    semantic_parity._classify_approved_amount_matrix_changes(
        cost_code_only_matrix,
        leaf_result={
            "ready": True,
            "approved_changes": [
                {
                    "approval_id": ("POSTGRES_SHARED_AUTHORITY_AND_RECOGNITION_2_1_27"),
                    "leaf_identity": "leaf-1",
                    "field": "cost_code",
                }
            ],
        },
        legacy=legacy_evidence,
        cloud=cloud_evidence,
        legacy_leaf_rows=legacy_leaf_rows,
        cloud_leaf_rows=cloud_leaf_rows,
        uncovered=[],
    )
    assert cost_code_only_matrix["ready"] is False
    assert cost_code_only_matrix["results"][0]["status"] == "RED"

    p1_record = semantic_parity._vendor_aggregate_record(
        "vendor-1",
        member_ids={"leaf-1"},
        rows_by_leaf={
            "leaf-1": {
                **legacy_leaf_rows[0],
                "amount": "117211.775",
            }
        },
        active_project_ids=frozenset({"project-1"}),
    )
    assert p1_record is not None
    assert p1_record["amount"] == "117211.77"
    assert p1_record["split_result"]["split_amount"] == 117211.77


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
    assert not result["actual_view_differences"]

    diagnostic_only = deepcopy(cloud_evidence)
    diagnostic_only["views"]["cost_summary"]["summary"]["record_count"] = 99
    diagnostic_only["views"]["cost_summary"]["content_hash"] = canonical_evidence_hash(
        {
            "details": diagnostic_only["views"]["cost_summary"]["details"],
            "footer": diagnostic_only["views"]["cost_summary"]["footer"],
            "summary": diagnostic_only["views"]["cost_summary"]["summary"],
        }
    )
    diagnostic = run_business_semantic_parity_gate(
        matrix=matrix,
        scenario=scenario,
        legacy_runner=_StaticRunner(legacy_evidence),
        cloud_runner=_StaticRunner(diagnostic_only),
    )
    assert diagnostic["ready"] is False
    assert diagnostic["view_differences"]
    assert diagnostic["actual_view_differences"]

    changed = deepcopy(cloud_evidence)
    changed["operations"]["concurrent_edit"][0]["revision"] = 99
    changed["clients"]["account_b"]["views"]["cost_summary"]["revision"] = 99
    changed["clients"]["account_b"]["views"]["cost_summary"]["content_hash"] = "changed"
    red = run_business_semantic_parity_gate(
        matrix=matrix,
        scenario=scenario,
        legacy_runner=_StaticRunner(legacy_evidence),
        cloud_runner=_StaticRunner(changed),
    )
    assert red["ready"] is False
    assert not red["operation_differences"]
    assert red["view_differences"]

    changed_actual = deepcopy(cloud_evidence)
    changed_actual["clients"]["account_b"]["actual_views"]["cost_summary"]["footer"][
        "dynamic_cost"
    ] = "121.00"
    actual_red = run_business_semantic_parity_gate(
        matrix=matrix,
        scenario=scenario,
        legacy_runner=_StaticRunner(legacy_evidence),
        cloud_runner=_StaticRunner(changed_actual),
    )
    assert actual_red["ready"] is False
    assert actual_red["actual_view_differences"] or actual_red["uncovered"]


def test_gate_uses_effective_p1_amount_oracle_not_raw_source_amount() -> None:
    matrix = load_migration_matrix()
    scenario = _gate_scenario()
    scenario["source_parent_amounts"] = {
        parent: str(Decimal(str(amount)) + Decimal("999"))
        for parent, amount in scenario["parent_amounts"].items()
    }
    legacy = _gate_evidence(matrix, execution_path="legacy_canonical_pure")
    cloud = _gate_evidence(matrix, execution_path="cloud_api_job_postgres")

    result = run_business_semantic_parity_gate(
        matrix=matrix,
        scenario=scenario,
        legacy_runner=_StaticRunner(legacy),
        cloud_runner=_StaticRunner(cloud),
    )

    assert result["ready"] is True
    assert result["leaf_multiset"]["differences"] == []


def test_gate_approves_bound_legacy_to_current_view_delta_and_checks_actual_strictly(
    monkeypatch,
) -> None:
    import business_api.semantic_parity as semantic_parity

    monkeypatch.setattr(semantic_parity, "REQUIRED_VIEW_KEYS", ("cost_summary",))
    matrix = load_migration_matrix()
    scenario = _gate_scenario()
    legacy = _gate_evidence(matrix, execution_path="legacy_canonical_pure")
    cloud = _gate_evidence(matrix, execution_path="cloud_api_job_postgres")
    legacy["leaf_rows"][0]["amount"] = 99
    leaf_identity = str(cloud["leaf_rows"][0]["leaf_identity"])
    actual = _actual_cost_summary_view(dynamic_cost=121)
    current_surface = actual["canonical_surface"]
    current_view = {
        "details": deepcopy(current_surface["details"]),
        "footer": deepcopy(current_surface["footer"]),
        "summary": deepcopy(current_surface["summary"]),
        "revision": actual["revision"],
    }
    for row in current_view["details"]:
        row["revision"] = 9
    current_view["content_hash"] = canonical_evidence_hash(
        {
            "details": current_view["details"],
            "footer": current_view["footer"],
            "summary": current_view["summary"],
        }
    )
    legacy_view = deepcopy(current_view)
    legacy_view["details"][0]["amount"] = "120"
    legacy_view["content_hash"] = canonical_evidence_hash(
        {
            "details": legacy_view["details"],
            "footer": legacy_view["footer"],
            "summary": legacy_view["summary"],
        }
    )
    legacy["views"] = {"cost_summary": legacy_view}
    cloud["views"] = {"cost_summary": deepcopy(current_view)}
    cloud["approved_leaf_view_bindings"] = [
        {
            "approval_id": "PHASE4_AMOUNT_CONSERVATION_HARD_GATE",
            "leaf_identity": leaf_identity,
            "view": "cost_summary",
            "record_identity": str(current_view["details"][0]["record_identity"]),
            "semantic_field": "amount",
        }
    ]
    for evidence in (legacy, cloud):
        evidence["clients"]["account_a"]["views"] = deepcopy(evidence["views"])
        evidence["clients"]["account_b"]["views"] = deepcopy(evidence["views"])
    cloud["actual_views"] = {"cost_summary": deepcopy(actual)}
    cloud["clients"]["account_a"]["actual_views"] = deepcopy(cloud["actual_views"])
    cloud["clients"]["account_b"]["actual_views"] = deepcopy(cloud["actual_views"])

    result = run_business_semantic_parity_gate(
        matrix=matrix,
        scenario=scenario,
        legacy_runner=_StaticRunner(legacy),
        cloud_runner=_StaticRunner(cloud),
    )

    diagnostic = {
        "leaf_ready": result["leaf_multiset"]["ready"],
        "leaf_differences": result["leaf_multiset"]["differences"],
        "approved_leaf_count": len(result["leaf_multiset"]["approved_changes"]),
        "view_count": len(result["view_differences"]),
        "view_first": result["view_differences"][:1],
        "actual_count": len(result["actual_view_differences"]),
        "uncovered": result["uncovered"],
    }
    assert result["ready"] is True, diagnostic
    assert result["view_differences"] == []
    assert result["actual_view_differences"] == []
    assert [
        (
            item["field"],
            item["approval_id"],
            item["leaf_identity"],
        )
        for item in result["approved_view_changes"]
    ] == [
        (
            "amount",
            "PHASE4_AMOUNT_CONSERVATION_HARD_GATE",
            leaf_identity,
        )
    ]

    account_red = deepcopy(cloud)
    account_view = account_red["clients"]["account_b"]["views"]["cost_summary"]
    account_view["details"][0]["amount"] = "122"
    account_view["content_hash"] = canonical_evidence_hash(
        {key: account_view[key] for key in ("details", "footer", "summary")}
    )
    account_result = run_business_semantic_parity_gate(
        matrix=matrix,
        scenario=scenario,
        legacy_runner=_StaticRunner(legacy),
        cloud_runner=_StaticRunner(account_red),
    )
    assert account_result["ready"] is False
    assert any(
        item.get("comparison") == "cloud_to_account_b" and item.get("field") == "amount"
        for item in account_result["view_differences"]
    )

    actual_red = deepcopy(cloud)
    actual_red["actual_views"]["cost_summary"] = _actual_cost_summary_view(dynamic_cost=122)
    actual_red["clients"]["account_a"]["actual_views"] = deepcopy(actual_red["actual_views"])
    actual_red["clients"]["account_b"]["actual_views"] = deepcopy(actual_red["actual_views"])
    actual_result = run_business_semantic_parity_gate(
        matrix=matrix,
        scenario=scenario,
        legacy_runner=_StaticRunner(legacy),
        cloud_runner=_StaticRunner(actual_red),
    )
    assert actual_result["ready"] is False
    assert any(
        item.get("kind") == "actual_view_record_mismatch"
        and item.get("record_identity") == str(current_view["details"][0]["record_identity"])
        for item in actual_result["actual_view_differences"]
    )


def test_leaf_approval_cannot_authorize_an_unrelated_view_section(
    monkeypatch,
) -> None:
    import business_api.semantic_parity as semantic_parity

    monkeypatch.setattr(semantic_parity, "REQUIRED_VIEW_KEYS", ("cost_summary",))
    leaf_identity = "speed_lark:row-1:leaf-1"
    reference = _independent_oracle_view("cost_summary")
    reference["details"].append(
        _zero_semantic_record(
            "cost_summary:project-2",
            project="project-2",
        )
    )
    candidate = deepcopy(reference)
    candidate["details"][0]["project"] = "approved-current-project"
    candidate["details"][1]["project"] = "unrelated-current-project"
    candidate["summary"]["record_count"] = 999
    candidate["content_hash"] = canonical_evidence_hash(
        {
            "details": candidate["details"],
            "footer": candidate["footer"],
            "summary": candidate["summary"],
        }
    )
    legacy = {"views": {"cost_summary": reference}}
    cloud = {
        "leaf_rows": [{"leaf_identity": leaf_identity}],
        "approved_leaf_view_bindings": [
            {
                "approval_id": "POSTGRES_SHARED_AUTHORITY_AND_RECOGNITION_2_1_27",
                "leaf_identity": leaf_identity,
                "view": "cost_summary",
                "record_identity": "cost_summary:project-1",
                "semantic_field": "project",
            }
        ],
        "views": {"cost_summary": candidate},
        "clients": {
            account: {"views": {"cost_summary": deepcopy(candidate)}}
            for account in ("account_a", "account_b")
        },
    }
    leaf_result = {
        "ready": True,
        "approved_changes": [
            {
                "leaf_identity": leaf_identity,
                "field": "project_id",
                "approval_id": "POSTGRES_SHARED_AUTHORITY_AND_RECOGNITION_2_1_27",
            }
        ],
    }
    uncovered: list[str] = []

    differences, approved = semantic_parity._view_differences(
        legacy=legacy,
        cloud=cloud,
        uncovered=uncovered,
        leaf_result=leaf_result,
    )

    assert uncovered == []
    assert [(item["field"], item["approval_id"]) for item in approved] == [
        ("project", "POSTGRES_SHARED_AUTHORITY_AND_RECOGNITION_2_1_27")
    ]
    assert any(
        item["kind"] == "field_mismatch"
        and item["record_identity"] == "cost_summary:project-2"
        and item["field"] == "project"
        for item in differences
    )
    assert any(
        item["kind"] == "view_field_mismatch" and item["field"] == "summary" for item in differences
    )


@pytest.mark.parametrize(
    "binding",
    [
        None,
        {"semantic_field": "project"},
        {
            "approval_id": "POSTGRES_SHARED_AUTHORITY_AND_RECOGNITION_2_1_27",
            "leaf_identity": "speed_lark:row-1:leaf-1",
            "view": "cost_summary",
            "record_identity": "*",
            "semantic_field": "project",
        },
        {
            "approval_id": "POSTGRES_SHARED_AUTHORITY_AND_RECOGNITION_2_1_27",
            "leaf_identity": "cost_summary:project-1",
            "view": "cost_summary",
            "record_identity": "cost_summary:project-1",
            "semantic_field": "project",
        },
        {
            "approval_id": "POSTGRES_SHARED_AUTHORITY_AND_RECOGNITION_2_1_27",
            "leaf_identity": "speed_lark:row-1:leaf-1",
            "view": "flow",
            "record_identity": "cost_summary:project-1",
            "semantic_field": "project",
        },
    ],
)
def test_leaf_view_binding_missing_malformed_or_unverifiable_fails_closed(
    monkeypatch,
    binding,
) -> None:
    import business_api.semantic_parity as semantic_parity

    monkeypatch.setattr(semantic_parity, "REQUIRED_VIEW_KEYS", ("cost_summary",))
    leaf_identity = "speed_lark:row-1:leaf-1"
    reference = _independent_oracle_view("cost_summary")
    candidate = deepcopy(reference)
    candidate["details"][0]["project"] = "approved-current-project"
    candidate["content_hash"] = canonical_evidence_hash(
        {
            "details": candidate["details"],
            "footer": candidate["footer"],
            "summary": candidate["summary"],
        }
    )
    cloud = {
        "leaf_rows": [
            {"leaf_identity": leaf_identity},
            {"leaf_identity": "cost_summary:project-1"},
        ],
        "views": {"cost_summary": candidate},
        "clients": {
            account: {"views": {"cost_summary": deepcopy(candidate)}}
            for account in ("account_a", "account_b")
        },
    }
    if binding is not None:
        cloud["approved_leaf_view_bindings"] = [binding]
    uncovered: list[str] = []

    differences, approved = semantic_parity._view_differences(
        legacy={"views": {"cost_summary": reference}},
        cloud=cloud,
        uncovered=uncovered,
        leaf_result={
            "ready": True,
            "approved_changes": [
                {
                    "approval_id": "POSTGRES_SHARED_AUTHORITY_AND_RECOGNITION_2_1_27",
                    "leaf_identity": leaf_identity,
                    "field": "project_id",
                }
            ],
        },
    )

    assert approved == []
    assert any(item.get("field") == "project" for item in differences)
    assert any(item.startswith("approved_leaf_view_bindings") for item in uncovered)


def test_leaf_red_still_collects_malformed_view_binding_evidence(
    monkeypatch,
) -> None:
    import business_api.semantic_parity as semantic_parity

    monkeypatch.setattr(semantic_parity, "REQUIRED_VIEW_KEYS", ("cost_summary",))
    view = _independent_oracle_view("cost_summary")
    uncovered: list[str] = []

    differences, approved = semantic_parity._view_differences(
        legacy={"views": {"cost_summary": deepcopy(view)}},
        cloud={
            "leaf_rows": [],
            "approved_leaf_view_bindings": [{"semantic_field": "amount"}],
            "views": {"cost_summary": deepcopy(view)},
            "clients": {
                account: {"views": {"cost_summary": deepcopy(view)}}
                for account in ("account_a", "account_b")
            },
        },
        uncovered=uncovered,
        leaf_result={
            "ready": False,
            "approved_changes": [],
            "differences": [{"category": "field_mismatch"}],
        },
    )

    assert differences == []
    assert approved == []
    assert uncovered == ["approved_leaf_view_bindings.0.shape"]


def test_cross_system_view_surface_ignores_only_nested_revision_values() -> None:
    reference_record = _semantic_record("contract-1")
    reference_record["split_result"] = {"lines": [{"id": "line-1", "revision": 41}]}
    reference = {
        "details": [reference_record],
        "footer": [],
        "summary": {"record_count": 1},
        "widget": None,
    }
    candidate = deepcopy(reference)
    candidate["details"][0]["split_result"]["lines"][0]["revision"] = 42

    assert compare_view_surfaces(reference, candidate)
    assert compare_view_surfaces(reference, candidate, cross_system=True) == []


def test_actual_cost_code_detail_identity_includes_parent_scope() -> None:
    baseline = _actual_view_fixture("cost_code")
    header = deepcopy(baseline["details"][0])
    detail = deepcopy(header)
    detail["row_key"] = "detail:speed:record-1:leaf-1"
    detail["entity_type"] = "cost_code_detail"
    detail["entity_id"] = "leaf-1"
    detail["values"].update(
        {
            "row_kind": "detail",
            "parent_row_key": "scope:01-00-0000",
            "row_id": "leaf-1",
            "record_id": 1,
            "is_group": False,
        }
    )

    actual = _actual_fixture_with_rows("cost_code", [header, detail])

    identities = {row["record_identity"] for row in actual["canonical_surface"]["details"]}
    assert "display:detail:scope:01-00-0000:leaf-1" in identities


def test_approved_view_override_ignores_only_bound_legacy_sections() -> None:
    import business_api.semantic_parity as semantic_parity

    reference = _independent_oracle_view("cost_summary")
    candidate = deepcopy(reference)
    candidate["details"][0]["dynamic_cost"] = "121"
    candidate["footer"]["dynamic_cost"] = "121"
    candidate["summary"]["dynamic_cost"] = "121"
    candidate["content_hash"] = canonical_evidence_hash(
        {
            "details": candidate["details"],
            "footer": candidate["footer"],
            "summary": candidate["summary"],
        }
    )
    legacy = {
        "view_oracle_sources": {
            "cost_summary": {
                section: {
                    "oracle_profile": "approved_2_2_2_override",
                    "approval_reference": "user_plan:approved",
                }
                for section in ("details", "footer", "summary")
            }
        }
    }
    ignored = semantic_parity._approved_override_view_fields(
        legacy,
        "cost_summary",
    )

    assert ignored == frozenset({"details", "footer", "summary"})
    assert (
        semantic_parity._compare_view_payloads(
            view="cost_summary",
            reference=reference,
            candidate=candidate,
            comparison="legacy_to_cloud",
            ignored_fields=ignored,
        )
        == []
    )
    candidate["content_hash"] = "invalid"
    invalid = semantic_parity._compare_view_payloads(
        view="cost_summary",
        reference=reference,
        candidate=candidate,
        comparison="legacy_to_cloud",
        ignored_fields=ignored,
    )
    assert [difference["kind"] for difference in invalid] == ["view_content_hash_invalid"]


def test_gate_compares_rebuilt_actual_value_to_oracle_even_after_self_rehash(
    monkeypatch,
) -> None:
    import business_api.semantic_parity as semantic_parity

    monkeypatch.setattr(semantic_parity, "REQUIRED_VIEW_KEYS", ("cost_summary",))
    matrix = load_migration_matrix()
    scenario = _gate_scenario()
    oracle_record = _semantic_record("cost_summary:project-1")
    oracle_record.update(
        {
            "project": "project-1",
            "amount": "120",
            "incurred_cost": "100",
            "paid_amount": "80",
            "pending_cost": "20",
            "dynamic_cost": "120",
            "remaining_unpaid": "40",
            "budget_overrun": "0",
        }
    )
    oracle_finance = {
        "budget_amount": "120",
        "incurred_cost": "100",
        "paid_amount": "80",
        "pending_cost": "20",
        "dynamic_cost": "120",
        "remaining_unpaid": "40",
        "budget_overrun": "0",
        "budget_surplus": "0",
    }
    oracle_view = {
        "details": [oracle_record],
        "footer": dict(oracle_finance),
        "summary": {"record_count": 1, **oracle_finance},
        "revision": "oracle-revision",
    }
    oracle_view["content_hash"] = canonical_evidence_hash(
        {
            "details": oracle_view["details"],
            "footer": oracle_view["footer"],
            "summary": oracle_view["summary"],
        }
    )
    legacy = _gate_evidence(matrix, execution_path="legacy_canonical_pure")
    cloud = _gate_evidence(matrix, execution_path="cloud_api_job_postgres")
    legacy["views"] = {"cost_summary": deepcopy(oracle_view)}
    cloud["views"] = {"cost_summary": deepcopy(oracle_view)}
    for evidence in (legacy, cloud):
        evidence["clients"]["account_a"]["views"] = deepcopy(evidence["views"])
        evidence["clients"]["account_b"]["views"] = deepcopy(evidence["views"])

    changed_actual = _actual_cost_summary_view(dynamic_cost=121)
    cloud["actual_views"] = {"cost_summary": deepcopy(changed_actual)}
    cloud["clients"]["account_a"]["actual_views"] = deepcopy(cloud["actual_views"])
    cloud["clients"]["account_b"]["actual_views"] = deepcopy(cloud["actual_views"])

    result = run_business_semantic_parity_gate(
        matrix=matrix,
        scenario=scenario,
        legacy_runner=_StaticRunner(legacy),
        cloud_runner=_StaticRunner(cloud),
    )

    assert result["ready"] is False
    assert any(
        difference.get("comparison") == "current_composite_oracle_to_actual"
        for difference in result["actual_view_differences"]
    )


def test_supplier_actual_view_includes_unmatched_rows_without_approving_matched_drift(
    monkeypatch,
) -> None:
    unmatched_row = {
        "row_key": "supplier:project-1:unmatched:Mystery Payee",
        "entity_type": "supplier_rollup",
        "entity_id": "unmatched:Mystery Payee",
        "row_revision": 9,
        "values": {
            "vendor_id": "",
            "vendor_name": "Mystery Payee",
            "split_amount": "7.00",
        },
    }
    unmatched = _actual_fixture_with_rows("supplier", [unmatched_row])
    unmatched_result = _single_actual_view_gate(
        monkeypatch,
        view_key="supplier",
        actual=unmatched,
    )

    assert unmatched_result["ready"] is True
    assert unmatched_result["actual_view_differences"] == []

    matched_row = deepcopy(unmatched_row)
    matched_row["row_key"] = "supplier:project-1:master:V-1"
    matched_row["entity_id"] = "master:V-1"
    matched_row["values"] = {
        "vendor_id": "V-1",
        "vendor_name": "Vendor One",
        "split_amount": "7.00",
    }
    matched = _actual_fixture_with_rows("supplier", [matched_row])
    matched_result = _single_actual_view_gate(
        monkeypatch,
        view_key="supplier",
        actual=matched,
    )

    assert matched_result["ready"] is False
    assert any(
        item.get("record_identity") == "supplier-V-1:split_amount"
        and item.get("kind") == "actual_view_extra_record"
        for item in matched_result["actual_view_differences"]
    )

    global_surface = matched["canonical_surface"]
    global_oracle = {
        "details": [{**dict(row), "revision": 1} for row in global_surface["details"]],
        "footer": [{**dict(row), "revision": 1} for row in global_surface["footer"]],
        "summary": {"record_count": len(global_surface["details"])},
        "revision": "1",
    }
    global_oracle["content_hash"] = canonical_evidence_hash(
        {
            "details": global_oracle["details"],
            "footer": global_oracle["footer"],
            "summary": global_oracle["summary"],
        }
    )
    global_result = _single_actual_view_gate(
        monkeypatch,
        view_key="supplier",
        actual=matched,
        oracle_view=global_oracle,
        legacy_oracle_view=_independent_oracle_view("supplier"),
        supplier_authority=True,
    )

    assert global_result["ready"] is True
    assert global_result["view_differences"] == []
    assert global_result["actual_view_differences"] == []
    assert {item["approval_id"] for item in global_result["approved_view_changes"]} == {
        semantic_parity.GLOBAL_SUPPLIER_AUTHORITY_APPROVAL_ID
    }


def test_gate_marks_missing_required_actual_field_as_technical_uncovered(
    monkeypatch,
) -> None:
    incomplete = _actual_fixture_with_rows(
        "flow",
        [
            {
                "row_key": "flow-row-1",
                "entity_type": "split_row",
                "entity_id": "flow-row-1",
                "row_revision": 9,
                "values": {"split_amount": 10},
            }
        ],
    )

    result = _single_actual_view_gate(
        monkeypatch,
        view_key="flow",
        actual=incomplete,
    )

    assert incomplete["surface_error_evidence"] == {
        "row_key": "flow-row-1",
        "missing": ["flow_amount"],
    }
    assert result["ready"] is False
    assert any(
        "actual_view_required_field_missing:flow:flow_amount" in item
        for item in result["uncovered"]
    )


@pytest.mark.parametrize("failure", ["missing", "duplicate"])
def test_gate_marks_actual_identity_missing_or_duplicate_as_technical_uncovered(
    monkeypatch,
    failure: str,
) -> None:
    row = {
        "row_key": "flow-row-1",
        "entity_type": "split_row",
        "entity_id": "flow-row-1",
        "row_revision": 9,
        "values": {"flow_amount": 10, "split_amount": 10},
    }
    rows = [deepcopy(row)]
    if failure == "missing":
        rows[0]["row_key"] = ""
    else:
        rows.append(deepcopy(row))
    invalid = _actual_fixture_with_rows("flow", rows)

    result = _single_actual_view_gate(
        monkeypatch,
        view_key="flow",
        actual=invalid,
    )

    assert result["ready"] is False
    assert any(f"actual_view_row_identity_{failure}" in item for item in result["uncovered"])


def test_gate_recomputes_and_rejects_producer_declared_surface_hash(
    monkeypatch,
) -> None:
    tampered = _actual_view_fixture("cost_summary")
    tampered["canonical_surface_hash"] = "0" * 64

    result = _single_actual_view_gate(
        monkeypatch,
        view_key="cost_summary",
        actual=tampered,
    )

    assert result["ready"] is False
    assert any("actual_view_declared_surface_hash_invalid" in item for item in result["uncovered"])


def test_gate_rejects_rehashed_footer_that_diverges_from_retained_source(
    monkeypatch,
) -> None:
    tampered = _actual_view_fixture("cost_summary")
    tampered["footer"]["summary_dynamic_cost"] = 1
    tampered["content_hash"] = canonical_evidence_hash(
        {
            "details": tampered["details"],
            "footer": tampered["footer"],
            "summary": tampered["summary"],
        }
    )

    result = _single_actual_view_gate(
        monkeypatch,
        view_key="cost_summary",
        actual=tampered,
    )

    assert result["ready"] is False
    assert any(
        "actual_view_footer_source_mismatch:cost_summary:summary_dynamic_cost" in item
        for item in result["uncovered"]
    )


@pytest.mark.parametrize(
    "view_key",
    ["project_budget", "payment", "metrics", "cost_report"],
)
def test_gate_rejects_composite_widget_that_differs_from_retained_snapshot(
    monkeypatch,
    view_key: str,
) -> None:
    tampered = _actual_view_fixture(view_key)
    tampered["summary"]["widget_payload"] = {
        **dict(tampered["summary"]["widget_payload"]),
        "tampered": True,
    }
    tampered["content_hash"] = canonical_evidence_hash(
        {
            "details": tampered["details"],
            "footer": tampered["footer"],
            "summary": tampered["summary"],
        }
    )

    result = _single_actual_view_gate(
        monkeypatch,
        view_key=view_key,
        actual=tampered,
    )

    assert result["ready"] is False
    assert any(
        f"actual_view_widget_summary_mismatch:{view_key}" in item for item in result["uncovered"]
    )


@pytest.mark.parametrize(
    ("view_key", "row", "expected_identity", "expected_amount"),
    [
        (
            "payment",
            {
                "row_key": "payment:project-1\x1f01-00-0000\x1f2026-07-01",
                "entity_type": "projection_row",
                "entity_id": "payment:project-1\x1f01-00-0000\x1f2026-07-01",
                "row_revision": 9,
                "values": {
                    "project_id": "project-1",
                    "project_name": "Project",
                    "cost_code": "01-00-0000",
                    "cost_code_description": "General",
                    "cost_code_description_zh": "一般要求",
                    "budget_amount": 100,
                    "dynamic_cost": 75,
                    "incurred_cost": 60,
                    "period_start": "2026-07-01",
                    "period_label": "26M7",
                    "payment_amount": 25,
                },
            },
            "payment:project-1\x1f01-00-0000\x1f2026-07-01",
            "25",
        ),
        (
            "metrics",
            {
                "row_key": "metrics:project-1",
                "entity_type": "projection_row",
                "entity_id": "metrics:project-1",
                "row_revision": 9,
                "values": {
                    "project_id": "project-1",
                    "project_name": "Project",
                    "area": 120,
                    "budget_amount": 100,
                    "dynamic_cost": 75,
                    "budget_unit_metric": 100 / 120,
                    "dynamic_unit_metric": 75 / 120,
                },
            },
            "metrics:project-1",
            "75",
        ),
    ],
)
def test_payment_and_metrics_actual_details_bind_runtime_rows(
    view_key: str,
    row: dict[str, object],
    expected_identity: str,
    expected_amount: str,
) -> None:
    actual = _actual_fixture_with_rows(view_key, [row])

    assert actual["surface_error"] == ""
    assert actual["canonical_surface"]["details"] == [
        {
            "record_identity": expected_identity,
            "project": "project-1",
            "cost_code": "01-00-0000" if view_key == "payment" else "",
            "amount": expected_amount,
            "contract_attribution": [],
            "split_result": row["values"],
            "incurred_cost": "60" if view_key == "payment" else "0",
            "paid_amount": "25" if view_key == "payment" else "0",
            "pending_cost": "0",
            "dynamic_cost": "75",
            "remaining_unpaid": "0",
            "budget_overrun": "0",
            "deleted": False,
        }
    ]


@pytest.mark.parametrize(
    ("view_key", "missing_field"),
    [
        ("payment", "payment_amount"),
        ("metrics", "budget_unit_metric"),
    ],
)
def test_payment_and_metrics_actual_details_fail_closed_on_missing_runtime_value(
    view_key: str,
    missing_field: str,
) -> None:
    row = deepcopy(
        {
            "payment": {
                "row_key": "payment:project-1\x1f01-00-0000\x1f2026-07-01",
                "entity_type": "projection_row",
                "entity_id": "payment:project-1\x1f01-00-0000\x1f2026-07-01",
                "row_revision": 9,
                "values": {
                    "project_id": "project-1",
                    "project_name": "Project",
                    "cost_code": "01-00-0000",
                    "cost_code_description": "General",
                    "cost_code_description_zh": "一般要求",
                    "budget_amount": 100,
                    "dynamic_cost": 75,
                    "incurred_cost": 60,
                    "period_start": "2026-07-01",
                    "period_label": "26M7",
                    "payment_amount": 25,
                },
            },
            "metrics": {
                "row_key": "metrics:project-1",
                "entity_type": "projection_row",
                "entity_id": "metrics:project-1",
                "row_revision": 9,
                "values": {
                    "project_id": "project-1",
                    "project_name": "Project",
                    "area": 120,
                    "budget_amount": 100,
                    "dynamic_cost": 75,
                    "budget_unit_metric": 100 / 120,
                    "dynamic_unit_metric": 75 / 120,
                },
            },
        }[view_key]
    )
    row["values"].pop(missing_field)

    actual = _actual_fixture_with_rows(view_key, [row])

    assert actual["canonical_surface"] is None
    assert actual["surface_error"] == (
        f"actual_view_required_field_missing:{view_key}:{missing_field}"
    )


def test_cost_report_actual_details_bind_native_snapshot_rows() -> None:
    values = {
        "id": "snapshot-z-stale",
        "project_id": "project-1",
        "label": "July",
        "snapshot_json": json.dumps(
            {
                "schema": 3,
                "output_revision": 1,
                "project_rollup_revision": 1,
                "totals": {
                    "budget": 100,
                    "incurred": 75,
                    "dynamic": 75,
                    "unincurred": 0,
                    "overrun": 0,
                    "surplus": 25,
                },
            }
        ),
        "budget_version_id": "budget-1",
        "author": "tester",
        "total_budget": 100,
        "total_dynamic": 75,
        "created_at": "2026-07-19T00:00:00Z",
        "updated_at": "2026-07-19T00:00:00Z",
        "revision": 9,
        "project_name": "Project",
    }
    row = {
        "row_key": "snapshot-z-stale",
        "entity_type": "cost_report_snapshot",
        "entity_id": "snapshot-z-stale",
        "row_revision": 9,
        "values": values,
    }
    later_values = {
        **values,
        "id": "snapshot-a-latest",
        "total_dynamic": 999,
        "created_at": "2026-07-20T00:00:00Z",
        "updated_at": "2026-07-20T00:00:00Z",
        "snapshot_json": json.dumps(
            {
                "schema": 3,
                "output_revision": 2,
                "project_rollup_revision": 2,
                "totals": {
                    "budget": 100,
                    "incurred": 999,
                    "dynamic": 999,
                    "unincurred": 0,
                    "overrun": 899,
                    "surplus": 0,
                },
            }
        ),
    }
    later_row = {
        **row,
        "row_key": "snapshot-a-latest",
        "entity_id": "snapshot-a-latest",
        "values": later_values,
    }

    actual = _actual_fixture_with_rows("cost_report", [later_row, row])

    assert actual["surface_error"] == ""
    assert actual["canonical_surface"]["details"] == [
        {
            "record_identity": "cost_report:project-1:budget-1",
            "project": "project-1",
            "cost_code": "",
            "amount": "999",
            "contract_attribution": [],
            "split_result": {
                "project_id": "project-1",
                "project_name": "Project",
                "budget_version_id": "budget-1",
                "totals": {
                    "budget": "100",
                    "incurred": "999",
                    "dynamic": "999",
                    "unincurred": "0",
                    "overrun": "899",
                    "surplus": "0",
                },
            },
            "incurred_cost": "0",
            "paid_amount": "0",
            "pending_cost": "0",
            "dynamic_cost": "999",
            "remaining_unpaid": "0",
            "budget_overrun": "0",
            "deleted": False,
        }
    ]
    assert actual["canonical_surface"]["widget"]["snapshots"] == [
        {
            "project_id": "project-1",
            "project_name": "Project",
            "budget_version_id": "budget-1",
            "totals": {
                "budget": "100",
                "incurred": "999",
                "dynamic": "999",
                "unincurred": "0",
                "overrun": "899",
                "surplus": "0",
            },
        }
    ]


def test_project_budget_widget_canonicalizes_postgres_json_aliases() -> None:
    candidate = _independent_project_budget_widget()
    reference = deepcopy(candidate)
    reference_version = dict(reference["versions"][0])
    reference_version["original_columns"] = reference_version.pop("original_columns_json")
    reference_version["snapshot"] = reference_version.pop("snapshot_json")
    reference_version["column_label_map"] = reference_version.pop("column_label_map_json")
    reference_version["recognized"] = reference_version.pop("recognized_json")
    reference["versions"] = [reference_version]
    reference["current_version"] = reference_version
    version = dict(candidate["versions"][0])
    version.pop("project_id")
    version["updated_at"] = "2026-07-20T00:00:00Z"
    candidate["versions"] = [version]
    candidate["current_version"] = version
    tab = dict(candidate["tabs"][0])
    tab.pop("project_id")
    tab["updated_at"] = "2026-07-20T00:00:00Z"
    candidate["tabs"] = [tab]

    assert _canonical_composite_widget(
        "project_budget",
        candidate,
    ) == _canonical_composite_widget(
        "project_budget",
        reference,
    )


def test_off_process_actual_details_bind_native_cost_rows() -> None:
    values = {
        "off_process_cost_id": "off-process-1",
        "project_name": "Project",
        "cost_code": "01-00-0000",
        "amount": 0,
        "cost_item": "Permit",
        "cost_desc": "Permit fee",
        "vendor_id": "vendor-1",
        "payee": "Vendor",
        "pay_date": "2026-07-01",
        "include_in_dynamic": "是",
        "project_id": "project-1",
        "op_paid_amount": 0,
    }
    row = {
        "row_key": "off-process-1",
        "entity_type": "off_process_cost",
        "entity_id": "off-process-1",
        "row_revision": 9,
        "values": values,
    }

    actual = _actual_fixture_with_rows("off_process_cost", [row])

    assert actual["surface_error"] == ""
    assert actual["canonical_surface"]["details"] == [
        {
            "record_identity": "off-process-1",
            "project": "project-1",
            "cost_code": "01-00-0000",
            "amount": "0",
            "contract_attribution": [],
            "split_result": {
                key: values[key]
                for key in (
                    "project_name",
                    "cost_code",
                    "amount",
                    "cost_item",
                    "cost_desc",
                    "vendor_id",
                    "payee",
                    "pay_date",
                    "include_in_dynamic",
                    "project_id",
                )
            },
            "incurred_cost": "0",
            "paid_amount": "0",
            "pending_cost": "0",
            "dynamic_cost": "0",
            "remaining_unpaid": "0",
            "budget_overrun": "0",
            "deleted": False,
        }
    ]


def test_gate_rejects_payment_runtime_row_drift_even_when_financial_totals_match(
    monkeypatch,
) -> None:
    from business_api.app import _compact_runtime_payload

    row = {
        "row_key": "payment:project-1\x1f(未识别)\x1f2026-07-01",
        "entity_type": "projection_row",
        "entity_id": "payment:project-1\x1f(未识别)\x1f2026-07-01",
        "row_revision": 9,
        "field_revisions": {},
        "editable_fields": [],
        "field_mutations": {},
        "row_actions": {},
        "values": {
            "project_id": "project-1",
            "project_name": "Project",
            "cost_code": "(未识别)",
            "cost_code_description": "",
            "cost_code_description_zh": "",
            "budget_amount": 100,
            "dynamic_cost": 75,
            "incurred_cost": 60,
            "period_start": "2026-07-01",
            "period_label": "26M7",
            "payment_amount": 25,
        },
    }
    full_actual = _actual_fixture_with_rows("payment", [row])
    snapshot = deepcopy(full_actual["source"]["snapshot"])
    manifest = deepcopy(full_actual["source"]["manifest"])
    timeline = {
        "project_id": "project-1",
        "months": ["26M7"],
        "by_code": {"(未识别)": {"26M7": 25}},
        "code_total": {"(未识别)": 25},
    }
    widget = snapshot["payload"]["presentation"]["widget_payload"]
    widget.update(
        {
            "timelines": {"project-1": timeline},
            "timelines_by_granularity": {
                "month": timeline,
                "week": {},
                "half_month": {},
                "quarter": {},
            },
            "desc_by_code": {},
            "project_names": {"project-1": "Project"},
            "amounts_by_project": {"project-1": {"(未分类)": {"budget": 100, "dynamic": 75}}},
            "combined_by_code": {},
            "all_codes": [],
            "budget_total_by_project": {"project-1": 100},
            "incurred_total_by_project": {"project-1": 60},
        }
    )
    snapshot["payload"] = _compact_runtime_payload("payment", snapshot["payload"])
    snapshot["content_hash"] = canonical_surface_hash(snapshot["payload"])
    manifest["content_hash"] = snapshot["content_hash"]
    manifest["projections"][0]["content_hash"] = snapshot["content_hash"]
    summary = deepcopy(full_actual["summary"])
    summary["widget_payload"] = deepcopy(widget)
    actual = build_actual_view_evidence(
        view_key="payment",
        scope_key=str(snapshot["scope_key"]),
        snapshot_response=snapshot,
        manifest_response=manifest,
        footer=deepcopy(full_actual["footer"]),
        summary=summary,
    )
    assert actual["surface_error"] == ""
    split_result = actual["canonical_surface"]["details"][0]["split_result"]
    assert canonical_surface_hash(split_result) == canonical_surface_hash(
        {**row["values"], "budget_amount": 0.0, "dynamic_cost": 0.0}
    )
    assert split_result["budget_amount"] == 0.0
    assert actual["canonical_surface"]["details"][0]["dynamic_cost"] == "0"
    oracle = _independent_oracle_view("payment")
    expected = deepcopy(actual["canonical_surface"]["details"][0])
    expected["amount"] = "30"
    expected["paid_amount"] = "30"
    expected["split_result"]["payment_amount"] = 30
    expected["revision"] = 7
    oracle["details"] = [expected]
    oracle["summary"]["record_count"] = 1
    oracle["content_hash"] = canonical_evidence_hash(
        {
            "details": oracle["details"],
            "footer": oracle["footer"],
            "summary": oracle["summary"],
        }
    )

    result = _single_actual_view_gate(
        monkeypatch,
        view_key="payment",
        actual=actual,
        oracle_view=oracle,
    )

    assert result["ready"] is False
    assert any(
        item["view"] == "payment"
        and item["kind"] == "actual_view_record_mismatch"
        and item["record_identity"] == row["row_key"]
        for item in result["actual_view_differences"]
    )


def test_gate_rejects_manifest_snapshot_revision_mismatch(
    monkeypatch,
) -> None:
    tampered = _actual_view_fixture("cost_summary")
    manifest = tampered["source"]["manifest"]
    manifest["revision"] = "cost_summary:10"
    manifest["projections"][0]["revision"] = "cost_summary:10"
    tampered["source"]["manifest_hash"] = canonical_surface_hash(manifest)

    result = _single_actual_view_gate(
        monkeypatch,
        view_key="cost_summary",
        actual=tampered,
    )

    assert result["ready"] is False
    assert any("actual_view_revision_binding_mismatch" in item for item in result["uncovered"])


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
            "release_version": "2.2.2",
            "commit": "a" * 40,
            "tree": "b" * 40,
            "source_archive_path": "C:/tmp/source.tar",
            "source_archive_sha256": "c" * 64,
            "migration_ledger_hash": "d" * 64,
            "canonical_snapshot_sha256": "f" * 64,
            "fixture_manifest_sha256": "1" * 64,
            "runtime_manifest_sha256": "2" * 64,
            "oracle_profile_hash": "e" * 64,
            "database_fingerprint": "3" * 64,
        },
        "project_master_revision": 4,
        "project_master_manifest": {"active_record_count": 438, "max_revision": 4},
        "cost_code_dict_revision": 6,
        "parent_amounts": fixture["parent_amounts"],
        "source_parent_amounts": fixture["parent_amounts"],
        "operation_sequence": list(REQUIRED_OPERATION_SEQUENCE),
    }


def _gate_evidence(matrix: dict[str, object], *, execution_path: str) -> dict[str, object]:
    record = _semantic_record("record-1")
    fixture_ids = {
        rule["differential_fixture"] for rule in matrix["rules"] if rule.get("differential_fixture")
    }
    actual_views = {view_key: _actual_view_fixture(view_key) for view_key in REQUIRED_VIEW_KEYS}
    views = {view_key: _independent_oracle_view(view_key) for view_key in REQUIRED_VIEW_KEYS}
    actual_cost_code = actual_views["cost_code"]["canonical_surface"]
    actual_cost_code_details = []
    actual_cost_code_footer = deepcopy(actual_cost_code["footer"])
    for footer_row in actual_cost_code_footer:
        footer_row["revision"] = 7
    views["cost_code"].update(
        {
            "details": actual_cost_code_details,
            "footer": actual_cost_code_footer,
            "summary": deepcopy(actual_cost_code["summary"]),
        }
    )
    views["cost_code"]["content_hash"] = canonical_evidence_hash(
        {key: views["cost_code"][key] for key in ("details", "footer", "summary")}
    )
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
        evidence["approved_leaf_view_bindings"] = []
        evidence["actual_views"] = deepcopy(actual_views)
        evidence["clients"]["account_a"]["actual_views"] = deepcopy(actual_views)
        evidence["clients"]["account_b"]["actual_views"] = deepcopy(actual_views)
        evidence["postgres_binding"] = {
            "engine": "postgresql",
            "mode": "shadow",
            "database_fingerprint": release_identity["database_fingerprint"],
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


def _actual_cost_summary_view(*, dynamic_cost: int) -> dict[str, object]:
    values = {
        "summary_project_id": "project-1",
        "summary_budget_amount": 120,
        "summary_dynamic_cost": dynamic_cost,
        "summary_incurred_cost": 100,
        "summary_paid_amount": 80,
        "summary_pending_cost": 20,
        "summary_budget_overrun": max(dynamic_cost - 120, 0),
        "summary_budget_surplus": max(120 - dynamic_cost, 0),
        "summary_remaining_payment": max(dynamic_cost - 80, 0),
    }
    financial = build_financial_contract(
        [
            {
                "project_id": "project-1",
                "output_revision": 9,
                "values": values,
            }
        ],
        scope_key="project-1",
    )
    payload = {
        "schema_version": "cloud_ui_snapshot.v1",
        "view_key": "cost_summary",
        "complete": True,
        "projection_revision": "cost_summary:9",
        "generated_at": "2026-07-19T00:00:00Z",
        "rows": [
            {
                "row_key": "project-1",
                "entity_type": "project_profile",
                "entity_id": "project-1",
                "row_revision": 9,
                "values": values,
            }
        ],
        "presentation": {
            "kind": "cost_summary",
            "source_schema_version": "project_rollup.v1",
            "metadata": {"financial_contract": financial},
        },
    }
    content_hash = canonical_surface_hash(payload)
    manifest = {
        "scope_key": "project-1",
        "revision": "cost_summary:9",
        "content_hash": content_hash,
        "event_sequence": 11,
        "generated_at": "2026-07-19T00:00:00Z",
        "projections": [
            {
                "view_key": "cost_summary",
                "revision": "cost_summary:9",
                "content_hash": content_hash,
                "event_sequence": 11,
            }
        ],
    }
    snapshot = {
        "view_key": "cost_summary",
        "scope_key": "project-1",
        "revision": "cost_summary:9",
        "content_hash": content_hash,
        "event_sequence": 11,
        "generated_at": "2026-07-19T00:00:00Z",
        "payload": payload,
    }
    metrics = dict(financial["metrics"])
    summary = {
        "record_count": 1,
        **metrics,
        "financial_revision": financial["revision"],
        "financial_content_hash": financial["content_hash"],
        "widget_payload": {},
    }
    footer = {
        provider_field: values[provider_field]
        for provider_field in (
            "summary_budget_amount",
            "summary_dynamic_cost",
            "summary_incurred_cost",
            "summary_paid_amount",
            "summary_pending_cost",
            "summary_budget_overrun",
            "summary_budget_surplus",
            "summary_remaining_payment",
        )
    }
    return build_actual_view_evidence(
        view_key="cost_summary",
        scope_key="project-1",
        snapshot_response=snapshot,
        manifest_response=manifest,
        footer=footer,
        summary=summary,
    )


def _actual_view_fixture(view_key: str) -> dict[str, object]:
    scope_key = "project-1"
    zero_values = {
        "summary_project_id": scope_key,
        "summary_budget_amount": 0,
        "summary_dynamic_cost": 0,
        "summary_incurred_cost": 0,
        "summary_paid_amount": 0,
        "summary_pending_cost": 0,
        "summary_budget_overrun": 0,
        "summary_budget_surplus": 0,
        "summary_remaining_payment": 0,
    }
    financial = build_financial_contract(
        [{"project_id": scope_key, "output_revision": 9, "values": zero_values}],
        scope_key=scope_key,
    )
    rows: list[dict[str, object]] = []
    widget: dict[str, object] | None = None
    if view_key == "cost_summary":
        rows = [
            {
                "row_key": scope_key,
                "entity_type": "project_profile",
                "entity_id": scope_key,
                "row_revision": 9,
                "values": zero_values,
            }
        ]
    elif view_key == "cost_code":
        values = {key: "" for key in COST_CODE_DISPLAY_FIELDS}
        values.update({field: "0" for field in CORRECTNESS_VALUE_FIELDS["cost_code"]})
        values.update(
            {
                "row_kind": "header",
                "parent_row_key": "",
                "row_id": "cc-01-00-0000",
                "record_id": -1,
                "level": 0,
                "cost_code_level": 1,
                "is_group": True,
                "merge_group": "cc-01-00-0000",
                "default_collapsed": False,
                "shared_columns": [],
                "span_overrides": {},
                "scope_cost_code": "01-00-0000",
                "cc_code": "01-00-0000 General",
                "subject_contract_names": "Contract A",
                "subject_contract_amount": "0 / —",
            }
        )
        rows = [
            {
                "row_key": "scope:01-00-0000",
                "entity_type": "cost_code_scope",
                "entity_id": "01-00-0000",
                "row_revision": 9,
                "values": values,
            }
        ]
    elif view_key == "project_budget":
        version = {
            "project_id": scope_key,
            "version_id": "version-1",
            "imported_at": "2026-07-19T00:00:00Z",
            "imported_by": "tester",
            "budget_amount": 0,
            "source_file_name": "budget.xlsx",
            "source_sheet_name": "Budget",
            "header_row_number": 1,
            "summary_row_index": 2,
            "summary_row_manual": False,
            "original_columns_json": [],
            "snapshot_json": {},
            "column_label_map_json": {},
            "recognized_json": {},
            "is_current": True,
            "revision": 9,
        }
        tab = {
            "project_id": scope_key,
            "tab_alias": "Project",
            "tab_order": 0,
            "revision": 9,
        }
        rows = [
            {
                "row_key": "version-1",
                "entity_type": "project_budget_version",
                "entity_id": "version-1",
                "row_revision": 9,
                "values": version,
            }
        ]
        widget = {
            "schema_version": "project_budget_widget.v1",
            "project_id": scope_key,
            "project_ids": [scope_key],
            "versions": [version],
            "tabs": [tab],
            "current_version_id": "version-1",
            "current_version": version,
            "current_versions": [version],
            "summary": {
                "budget_amount": 0,
                "source_file_name": "budget.xlsx",
                "source_sheet_name": "Budget",
                "imported_at": "2026-07-19T00:00:00Z",
                "imported_by": "tester",
            },
        }
    elif view_key == "payment":
        timelines = {granularity: {} for granularity in ("month", "week", "half_month", "quarter")}
        widget = {
            "schema_version": "payment_widget.v1",
            "granularity": "month",
            "timelines": {},
            "timelines_by_granularity": timelines,
            "desc_by_code": {},
            "project_names": {scope_key: "Project"},
            "amounts_by_project": {scope_key: {}},
            "combined_by_code": {},
            "all_codes": [],
            "budget_total_by_project": {scope_key: 0},
            "incurred_total_by_project": {scope_key: 0},
        }
    elif view_key == "metrics":
        widget = {
            "schema_version": "metrics_widget.v1",
            "building": {"rows": []},
            "benchmark": {"rows": []},
            "contract": {"rows": []},
            "available_benchmarks": [],
        }
    elif view_key == "cost_report":
        widget = {
            "schema_version": "cost_report_widget.v1",
            "snapshots": [],
            "capture_action": {},
            "history_action": {},
            "export_authority": "cloud_snapshot_payload",
        }
    presentation = {
        "kind": view_key,
        "source_schema_version": f"{view_key}.test.v1",
        "metadata": {"financial_contract": financial},
    }
    if widget is not None:
        presentation["widget_payload"] = widget
    payload = {
        "schema_version": "cloud_ui_snapshot.v1",
        "view_key": view_key,
        "complete": True,
        "projection_revision": f"{view_key}:9",
        "generated_at": "2026-07-19T00:00:00Z",
        "rows": rows,
        "presentation": presentation,
    }
    content_hash = canonical_surface_hash(payload)
    manifest = {
        "scope_key": scope_key,
        "revision": f"{view_key}:9",
        "content_hash": content_hash,
        "event_sequence": 9,
        "generated_at": "2026-07-19T00:00:00Z",
        "projections": [
            {
                "view_key": view_key,
                "revision": f"{view_key}:9",
                "content_hash": content_hash,
                "event_sequence": 9,
            }
        ],
    }
    snapshot = {
        "view_key": view_key,
        "scope_key": scope_key,
        "revision": f"{view_key}:9",
        "content_hash": content_hash,
        "event_sequence": 9,
        "generated_at": "2026-07-19T00:00:00Z",
        "payload": payload,
    }
    footer: dict[str, object] = {field: 0 for field in CORRECTNESS_FOOTER_FIELDS.get(view_key, ())}
    if view_key == "cost_summary":
        footer = {
            provider_field: zero_values[provider_field]
            for provider_field in (
                "summary_budget_amount",
                "summary_dynamic_cost",
                "summary_incurred_cost",
                "summary_paid_amount",
                "summary_pending_cost",
                "summary_budget_overrun",
                "summary_budget_surplus",
                "summary_remaining_payment",
            )
        }
    elif view_key == "contract_ledger":
        footer = {
            "led_contract_amount": 0,
            "led_scope_split_amount": 0,
        }
    elif view_key == "worker_roster":
        footer = {"wk_applied_amount": 0}
    elif view_key == "off_process_cost":
        footer = {"op_amount": 0, "op_paid_amount": 0}
    summary = {
        "record_count": len(rows),
        **dict(financial["metrics"]),
        "financial_revision": financial["revision"],
        "financial_content_hash": financial["content_hash"],
        "widget_payload": widget or {},
    }
    return build_actual_view_evidence(
        view_key=view_key,
        scope_key=scope_key,
        snapshot_response=snapshot,
        manifest_response=manifest,
        footer=footer,
        summary=summary,
    )


def _zero_semantic_record(
    identity: str,
    *,
    project: str = "",
    cost_code: str = "",
    split_result: object | None = None,
) -> dict[str, object]:
    return {
        "record_identity": identity,
        "project": project,
        "cost_code": cost_code,
        "amount": "0",
        "contract_attribution": [],
        "split_result": [] if split_result is None else split_result,
        "incurred_cost": "0",
        "paid_amount": "0",
        "pending_cost": "0",
        "dynamic_cost": "0",
        "remaining_unpaid": "0",
        "budget_overrun": "0",
        "deleted": False,
        "revision": 7,
    }


def _independent_project_budget_widget() -> dict[str, object]:
    version = {
        "project_id": "project-1",
        "version_id": "version-1",
        "imported_at": "2026-07-19T00:00:00Z",
        "imported_by": "tester",
        "budget_amount": 0,
        "source_file_name": "budget.xlsx",
        "source_sheet_name": "Budget",
        "header_row_number": 1,
        "summary_row_index": 2,
        "summary_row_manual": False,
        "original_columns_json": [],
        "snapshot_json": {},
        "column_label_map_json": {},
        "recognized_json": {},
        "is_current": True,
        "revision": 9,
    }
    tab = {
        "project_id": "project-1",
        "tab_alias": "Project",
        "tab_order": 0,
        "revision": 9,
    }
    return {
        "schema_version": "project_budget_widget.v1",
        "project_id": "project-1",
        "project_ids": ["project-1"],
        "versions": [version],
        "tabs": [tab],
        "current_version_id": "version-1",
        "current_version": version,
        "current_versions": [version],
        "summary": {
            "budget_amount": 0,
            "source_file_name": "budget.xlsx",
            "source_sheet_name": "Budget",
            "imported_at": "2026-07-19T00:00:00Z",
            "imported_by": "tester",
        },
    }


def _independent_widget_fixture(view_key: str) -> dict[str, object]:
    if view_key == "project_budget":
        return _independent_project_budget_widget()
    if view_key == "payment":
        return {
            "schema_version": "payment_widget.v1",
            "granularity": "month",
            "timelines": {},
            "timelines_by_granularity": {
                granularity: {} for granularity in ("month", "week", "half_month", "quarter")
            },
            "desc_by_code": {},
            "project_names": {"project-1": "Project"},
            "amounts_by_project": {"project-1": {}},
            "combined_by_code": {},
            "all_codes": [],
            "budget_total_by_project": {"project-1": 0},
            "incurred_total_by_project": {"project-1": 0},
        }
    if view_key == "metrics":
        return {
            "schema_version": "metrics_widget.v1",
            "building": {"rows": []},
            "benchmark": {"rows": []},
            "contract": {"rows": []},
            "available_benchmarks": [],
        }
    if view_key == "cost_report":
        return {
            "schema_version": "cost_report_widget.v1",
            "snapshots": [],
            "capture_action": {},
            "history_action": {},
            "export_authority": "cloud_snapshot_payload",
        }
    raise AssertionError(f"unexpected composite view: {view_key}")


def _independent_oracle_view(view_key: str) -> dict[str, object]:
    finance_fields = {
        "budget_amount": "0",
        "incurred_cost": "0",
        "paid_amount": "0",
        "pending_cost": "0",
        "dynamic_cost": "0",
        "remaining_unpaid": "0",
        "budget_overrun": "0",
        "budget_surplus": "0",
    }
    details: list[dict[str, object]] = []
    footer: dict[str, object] | list[dict[str, object]] = []
    summary: dict[str, object] = {"record_count": 0}
    if view_key == "cost_summary":
        details = [
            _zero_semantic_record(
                "cost_summary:project-1",
                project="project-1",
            )
        ]
        footer = dict(finance_fields)
        summary = {"record_count": 1, **finance_fields}
    elif view_key in {"payment", "metrics", "cost_report"}:
        footer = dict(finance_fields)
        summary = {"record_count": 0, **finance_fields}
    elif view_key == "cost_code":
        details = [
            _zero_semantic_record(f"cc-01-00-0000:{field}")
            for field in SEMANTIC_CORRECTNESS_FIELDS["cost_code"]
        ]
        footer = [
            _zero_semantic_record(f"__totals__:{field}")
            for field in CORRECTNESS_FOOTER_FIELDS["cost_code"]
        ]
        summary = {"record_count": len(details)}
    elif view_key in {"flow", "supplier", "fee_category"}:
        footer = [
            _zero_semantic_record(f"__totals__:{field}")
            for field in CORRECTNESS_FOOTER_FIELDS[view_key]
        ]
    elif view_key == "project_budget":
        details = [
            _zero_semantic_record(
                "project_budget:project-1:version-1",
                project="project-1",
                split_result=[
                    {
                        "column_label_map": {},
                        "header_row_number": 1,
                        "imported_at": "2026-07-19T00:00:00Z",
                        "imported_by": "tester",
                        "is_current": True,
                        "original_columns": [],
                        "recognized": {},
                        "snapshot": {},
                        "source_file_name": "budget.xlsx",
                        "source_sheet_name": "Budget",
                        "summary_row_index": 2,
                        "summary_row_manual": False,
                        "tab_alias": "Project",
                        "tab_order": 0,
                        "tab_revision": 9,
                        "version_id": "version-1",
                    }
                ],
            )
        ]
        footer = {"budget_amount": "0"}
        summary = {"record_count": 1, "budget_amount": "0"}
    elif view_key == "contract_ledger":
        footer = {"amount": "0"}
        summary = {"record_count": 0, "amount": "0"}
    elif view_key == "worker_roster":
        footer = []
        summary = {"record_count": 0}
    elif view_key == "off_process_cost":
        footer = {"amount": "0", "paid_amount": "0"}
        summary = {"record_count": 0, "amount": "0", "paid_amount": "0"}
    payload: dict[str, object] = {
        "details": details,
        "footer": footer,
        "summary": summary,
        "revision": "oracle-revision",
    }
    if view_key in COMPOSITE_VIEW_KEYS:
        widget = _independent_widget_fixture(view_key)
        payload["widget_oracle"] = widget
        payload["widget_oracle_binding"] = _reference_oracle_binding(
            widget,
            schema_version="costflow.composite_widget_oracle_binding.v2",
            view_key=view_key,
        )
    if view_key == "cost_code":
        display = _independent_cost_code_display_oracle()
        payload["display_oracle"] = display
        payload["display_oracle_binding"] = _reference_oracle_binding(
            display,
            schema_version="costflow.cost_code_display_oracle_binding.v2",
            view_key=None,
        )
    payload["content_hash"] = canonical_evidence_hash(
        {
            "details": payload["details"],
            "footer": payload["footer"],
            "summary": payload["summary"],
        }
    )
    return payload


def _reference_oracle_binding(
    oracle_payload: dict[str, object],
    *,
    schema_version: str,
    view_key: str | None,
) -> dict[str, object]:
    repo_root = Path(__file__).resolve().parents[1]
    module_path = repo_root / "costflow" / "views" / "presenter.py"
    module_hash = hashlib.sha256(module_path.read_bytes()).hexdigest()
    input_payload = {
        "fixture_kind": "independent_reference",
        "view_key": view_key or "cost_code_display",
    }
    input_hash = canonical_surface_hash(input_payload)
    input_hashes = {"fixture": input_hash}
    input_descriptors = {
        "fixture": {
            "schema_version": "costflow.canonical_oracle_input.v1",
            "payload": input_payload,
            "sha256": input_hash,
        }
    }
    modules = [
        {
            "module": "costflow.views.presenter",
            "relative_path": "costflow/views/presenter.py",
            "sha256": module_hash,
            "symbols": ["build_rows"],
        }
    ]
    identity = {
        "profile_id": "calculation_2_2_0_p1",
        "version": "2.2.0",
        "commit": "2" * 40,
        "tree": "3" * 40,
        "tag": "v2.2.0-phase9",
    }
    action_fields = {
        "capture_action",
        "history_action",
        "export_authority",
    }
    if view_key == "cost_report":
        worker_payload = {
            key: value for key, value in oracle_payload.items() if key not in action_fields
        }
        action_payload = {key: oracle_payload[key] for key in sorted(action_fields)}
    else:
        worker_payload = dict(oracle_payload)
        action_payload = {}
    section_bindings = {
        "data": {
            "oracle_profile": "calculation_2_2_0_p1",
            "approval_reference": None,
            "binding_hash": canonical_surface_hash(worker_payload),
        }
    }
    if view_key is not None:
        section_bindings["actions"] = {
            "oracle_profile": "current_cloud_architecture",
            "approval_reference": ("user_plan:costflow_2_2_2_final_cloud_phase_0_9:2026-07-19"),
            "binding_hash": canonical_surface_hash(action_payload),
        }
    payload_hash = canonical_surface_hash(oracle_payload)
    return {
        "schema_version": schema_version,
        "oracle_identity": identity,
        "calculation_root": {"path": str(repo_root), **identity},
        "input_hashes": input_hashes,
        "input_descriptors": input_descriptors,
        "module_receipts": modules,
        "payload_hash": payload_hash,
        "worker_receipt_hash": canonical_surface_hash(
            {
                "input_hashes": input_hashes,
                "input_descriptors": input_descriptors,
                "module_receipts": modules,
                "payload_hash": canonical_surface_hash(worker_payload),
            }
        ),
        "section_bindings": section_bindings,
    }


def _independent_cost_code_display_oracle() -> dict[str, object]:
    amount_fields = {
        "bg_price",
        "bg_amount",
        "subject_dynamic_cost",
        "subject_incurred_dynamic_cost",
        "subject_unincurred_dynamic_cost",
        "subject_budget_overrun",
        "subject_budget_surplus",
        "subject_contract_amount",
        "flow_amount",
        "split_amount",
    }
    columns = [
        {
            "key": key,
            "label": key,
            "group_id": "cost-code",
            "editable": False,
            "width": 120,
            "align": "right" if key in amount_fields else "left",
            "dropdown": None,
            "multi_select": False,
            "is_amount": key in amount_fields,
            "is_percent": False,
            "no_footer_sum": False,
            "description": "",
            "field_key": key,
        }
        for key in COST_CODE_DISPLAY_FIELDS
    ]
    contract_footer = "0"
    footer_cells = {key: "" for key in COST_CODE_DISPLAY_FIELDS}
    footer_cells["subject_contract_amount"] = str(contract_footer)
    cells = {key: "" for key in COST_CODE_DISPLAY_FIELDS}
    cells.update({field: "0" for field in CORRECTNESS_VALUE_FIELDS["cost_code"]})
    cells.update(
        {
            "cc_code": "01-00-0000 General",
            "subject_contract_names": "Contract A",
            "subject_contract_amount": "0 / —",
        }
    )
    rows = [
        {
            "display_ordinal": 0,
            "identity": "scope:01-00-0000",
            "parent_identity": "",
            "source_row_id": "cc-01-00-0000",
            "record_id": -1,
            "level": 0,
            "is_group": True,
            "merge_identity": "scope:01-00-0000",
            "cost_code_level": 1,
            "default_collapsed": False,
            "shared_columns": [],
            "span_overrides": {},
            "cells": cells,
            "contract_display": {
                "scope_text": "Contract A",
                "amount_text": "0 / —",
                "scope_lines": ["Contract A"],
                "amount_lines": [
                    {
                        "ordinal": 1,
                        "contract_amount": "0",
                        "paid_amount": "—",
                        "display": "0 / —",
                    }
                ],
            },
        }
    ]
    return {
        "schema_version": "costflow.cost_code_display_oracle.v1",
        "columns": columns,
        "column_keys": list(COST_CODE_DISPLAY_FIELDS),
        "rows": rows,
        "footer": {
            "identity": "__totals__",
            "cells": footer_cells,
            "numeric_cells": {"subject_contract_amount": str(contract_footer)},
        },
        "legacy_numeric_oracle_omissions": {
            "nonnumeric_display_fields": [
                column["key"] for column in columns if not column["is_amount"]
            ],
            "structured_display_fields": ["subject_contract_amount"],
            "hierarchy_fields": [
                "display_ordinal",
                "identity",
                "parent_identity",
                "source_row_id",
                "record_id",
                "level",
                "is_group",
                "merge_identity",
                "cost_code_level",
                "default_collapsed",
                "shared_columns",
                "span_overrides",
            ],
        },
    }


def _actual_fixture_with_rows(
    view_key: str,
    rows: list[dict[str, object]],
) -> dict[str, object]:
    baseline = _actual_view_fixture(view_key)
    snapshot = deepcopy(baseline["source"]["snapshot"])
    manifest = deepcopy(baseline["source"]["manifest"])
    snapshot["payload"]["rows"] = deepcopy(rows)
    if view_key == "cost_report":
        widget = snapshot["payload"]["presentation"]["widget_payload"]
        widget["snapshots"] = [deepcopy(row["values"]) for row in rows]
    snapshot["content_hash"] = canonical_surface_hash(snapshot["payload"])
    manifest["content_hash"] = snapshot["content_hash"]
    manifest["projections"][0]["content_hash"] = snapshot["content_hash"]
    summary = deepcopy(baseline["summary"])
    summary["record_count"] = len(rows)
    if view_key == "cost_report":
        summary["widget_payload"] = deepcopy(snapshot["payload"]["presentation"]["widget_payload"])
    footer = deepcopy(baseline["footer"])
    if view_key == "supplier":
        footer["split_amount"] = format(
            sum(
                (Decimal(str(row["values"]["split_amount"])) for row in rows),
                Decimal("0"),
            ),
            "f",
        )
    return build_actual_view_evidence(
        view_key=view_key,
        scope_key=str(snapshot["scope_key"]),
        snapshot_response=snapshot,
        manifest_response=manifest,
        footer=footer,
        summary=summary,
    )


def _single_actual_view_gate(
    monkeypatch,
    *,
    view_key: str,
    actual: dict[str, object],
    oracle_view: dict[str, object] | None = None,
    legacy_oracle_view: dict[str, object] | None = None,
    supplier_authority: bool = False,
) -> dict[str, object]:
    import business_api.semantic_parity as semantic_parity

    monkeypatch.setattr(semantic_parity, "REQUIRED_VIEW_KEYS", (view_key,))
    matrix = load_migration_matrix()
    scenario = _gate_scenario()
    legacy = _gate_evidence(matrix, execution_path="legacy_canonical_pure")
    cloud = _gate_evidence(matrix, execution_path="cloud_api_job_postgres")
    oracle_view = oracle_view or _independent_oracle_view(view_key)
    legacy["views"] = {view_key: deepcopy(legacy_oracle_view or oracle_view)}
    cloud["views"] = {view_key: deepcopy(oracle_view)}
    if supplier_authority:
        cloud["supplier_authority"] = {
            "scope": "GLOBAL",
            "membership": "costflow.dynamic_cost.record_in_dynamic",
            "unmatched": "INCLUDE",
            "money": "numeric_decimal_round_half_up_after_aggregation",
        }
    for evidence in (legacy, cloud):
        evidence["clients"]["account_a"]["views"] = deepcopy(evidence["views"])
        evidence["clients"]["account_b"]["views"] = deepcopy(evidence["views"])
    cloud["actual_views"] = {view_key: deepcopy(actual)}
    cloud["clients"]["account_a"]["actual_views"] = deepcopy(cloud["actual_views"])
    cloud["clients"]["account_b"]["actual_views"] = deepcopy(cloud["actual_views"])
    return run_business_semantic_parity_gate(
        matrix=matrix,
        scenario=scenario,
        legacy_runner=_StaticRunner(legacy),
        cloud_runner=_StaticRunner(cloud),
    )
