from __future__ import annotations

import inspect
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from business_api import semantic_parity_producers as producers
from business_api import semantic_view_surface as view_surface
from business_api.semantic_parity import (
    COMPOSITE_ORACLE_EXECUTION_ORDER,
    ORACLE_AUDIT_REASON_CODES,
    REQUIRED_RULE_ORACLE_PROFILES,
    SemanticParityError,
    composite_oracle_contract,
    load_migration_matrix,
    oracle_rule_audit_metadata,
)
from business_api.semantic_view_surface import (
    SemanticViewSurfaceError,
    reference_view_surface,
)
from scripts import phase9_semantic_parity_cloud_adapter as cloud
from scripts import phase9_semantic_parity_evidence as evidence_runner
from scripts import phase9_semantic_parity_legacy_adapter as legacy


def _row(
    row_id: str,
    record_id: int,
    *,
    project_state: str = "unmatched",
    cost_code_state: str = "unmatched",
) -> SimpleNamespace:
    return SimpleNamespace(
        row_id=row_id,
        record_id=record_id,
        is_off_process=False,
        level=0,
        sort_order=0,
        project_name="Raw Project",
        recognized_project_id="current-project",
        recognized_project_name="Current Project",
        recognized_project_state=project_state,
        recognized_cost_code="current-code",
        recognized_cost_code_desc="Current Code",
        recognized_cost_code_state=cost_code_state,
    )


def _recognition_leaf(
    row_id: str,
    record_id: int,
    *,
    project_id: str,
    project_state: str,
    cost_code: str,
    cost_code_state: str,
    vendor_id: str,
    vendor_state: str,
) -> dict[str, object]:
    return {
        "record_key": row_id,
        "project_id": project_id,
        "project_name": f"name:{project_id}",
        "cost_code": cost_code,
        "cost_code_description": f"desc:{cost_code}",
        "recognition_rule": {
            "project": project_state,
            "cost_code": cost_code_state,
        },
        "vendor_attribution": {
            "vendor_id": vendor_id,
            "vendor_name": f"name:{vendor_id}",
            "vendor_state": vendor_state,
        },
        "other_attribution": {"record_id": record_id},
    }


def test_complete_rule_profile_map_replaces_global_legacy_source() -> None:
    assert {
        rule_id: legacy._oracle_source(rule_id) for rule_id in REQUIRED_RULE_ORACLE_PROFILES
    } == REQUIRED_RULE_ORACLE_PROFILES
    assert legacy._oracle_source("contract.attribution") == "calculation_2_2_0_p1"
    assert legacy._oracle_source("recognition.cost_code") == "recognition_2_1_27"


def test_oracle_profile_hash_binds_rules_approval_and_order(
    monkeypatch,
) -> None:
    contract = composite_oracle_contract()
    assert contract["execution_order"] == list(COMPOSITE_ORACLE_EXECUTION_ORDER)
    finance = next(
        item for item in contract["rule_bindings"] if item["rule_id"] == "finance.six_metrics"
    )
    assert finance == {
        "rule_id": "finance.six_metrics",
        "oracle_profile": "approved_2_2_2_override",
        "oracle_version": None,
        "oracle_commit": None,
        "oracle_tree": None,
        "reason": "APPROVED_2_2_2_OVERRIDE",
        "approval_reference": ("user_plan:costflow_2_2_2_final_cloud_phase_0_9:2026-07-19"),
        "override_order": [
            "calculation_2_2_0_p1",
            "approved_2_2_2_override",
        ],
    }
    original_hash = producers.oracle_profile_contract_hash()
    changed = deepcopy(contract)
    changed["execution_order"] = list(reversed(changed["execution_order"]))
    monkeypatch.setattr(producers, "composite_oracle_contract", lambda: changed)
    assert producers.oracle_profile_contract_hash() != original_hash


def test_rule_oracle_audit_metadata_is_code_owned_and_profile_exact() -> None:
    contract = composite_oracle_contract()
    by_rule = {str(item["rule_id"]): item for item in contract["rule_bindings"]}
    for profile_id in (
        "approved_2_2_2_override",
        "current_cloud_architecture",
    ):
        profile = contract["oracle_profiles"][profile_id]
        assert "version" in profile and profile["version"] is None
        assert "commit" in profile and profile["commit"] is None
        assert "tree" in profile and profile["tree"] is None

    assert by_rule["recognition.project"] == {
        "rule_id": "recognition.project",
        "oracle_profile": "recognition_2_1_27",
        "oracle_version": "2.1.27",
        "oracle_commit": "08a6e0c0662752ee8797a8a0af288ae02d3932a2",
        "oracle_tree": "4edf410f21026441a88e772648a331e3187629db",
        "reason": "RECOGNITION_BASELINE_2_1_27",
        "approval_reference": None,
        "override_order": ["recognition_2_1_27"],
    }
    assert by_rule["contract.attribution"] == {
        "rule_id": "contract.attribution",
        "oracle_profile": "calculation_2_2_0_p1",
        "oracle_version": "2.2.0",
        "oracle_commit": "265c93fef12035a72bce302b5893c74e7985a879",
        "oracle_tree": "bf7be04e6233a6638cdacbd2206dafef0a1e9759",
        "reason": "CALCULATION_BASELINE_2_2_0_P1",
        "approval_reference": None,
        "override_order": ["calculation_2_2_0_p1"],
    }
    assert by_rule["mutation.revision_idempotency"] == {
        "rule_id": "mutation.revision_idempotency",
        "oracle_profile": "current_cloud_architecture",
        "oracle_version": None,
        "oracle_commit": None,
        "oracle_tree": None,
        "reason": "CURRENT_CLOUD_ARCHITECTURE",
        "approval_reference": None,
        "override_order": ["current_cloud_architecture"],
    }
    assert {str(item["reason"]) for item in contract["rule_bindings"]} == ORACLE_AUDIT_REASON_CODES
    assert all(
        set(item)
        == {
            "rule_id",
            "oracle_profile",
            "oracle_version",
            "oracle_commit",
            "oracle_tree",
            "reason",
            "approval_reference",
            "override_order",
        }
        for item in contract["rule_bindings"]
    )

    matrix = load_migration_matrix()
    recognition_rule = next(
        item for item in matrix["rules"] if item["rule_id"] == "recognition.project"
    )
    recognition_rule.update(
        reason="CALLER_CONTROLLED",
        oracle_version="caller",
        oracle_commit="0" * 40,
        oracle_tree="1" * 40,
        approval_reference="caller",
        override_order=["approved_2_2_2_override"],
    )
    assert oracle_rule_audit_metadata(
        "recognition.project",
        matrix=matrix,
    ) == {key: value for key, value in by_rule["recognition.project"].items() if key != "rule_id"}
    matrix["oracle_profiles"]["current_cloud_architecture"].update(
        version="caller",
        commit="0" * 40,
        tree="1" * 40,
    )
    with pytest.raises(
        SemanticParityError,
        match="oracle profile binding is invalid",
    ):
        oracle_rule_audit_metadata(
            "mutation.revision_idempotency",
            matrix=matrix,
        )


def test_approved_rule_metadata_fails_closed_without_approval_reference() -> None:
    matrix = load_migration_matrix()
    matrix["oracle_profiles"]["approved_2_2_2_override"]["approval_reference"] = ""

    with pytest.raises(
        SemanticParityError,
        match="oracle profile binding is invalid",
    ):
        composite_oracle_contract(matrix)


def test_frozen_recognition_overlay_is_strict_and_manual_state_wins() -> None:
    automatic = _row("1-L1", 1)
    manual = _row("2-L1", 2, project_state="user", cost_code_state="user")
    records = [
        SimpleNamespace(record_id=1, derived={}),
        SimpleNamespace(
            record_id=2,
            derived={
                "recognized_vendor_id": "manual-vendor",
                "recognized_vendor_name": "Manual Vendor",
                "recognized_vendor_state": "user",
            },
        ),
    ]
    context = SimpleNamespace(
        engine=SimpleNamespace(all_rows={row.row_id: row for row in (automatic, manual)}),
        records=records,
    )
    overlay = legacy._freeze_recognition_output(
        [
            _recognition_leaf(
                "1-L1",
                1,
                project_id="recognized-project",
                project_state="confirmed",
                cost_code="03-10-0020",
                cost_code_state="confirmed",
                vendor_id="recognized-vendor",
                vendor_state="confirmed",
            ),
            _recognition_leaf(
                "2-L1",
                2,
                project_id="ignored-project",
                project_state="confirmed",
                cost_code="ignored-code",
                cost_code_state="confirmed",
                vendor_id="ignored-vendor",
                vendor_state="confirmed",
            ),
        ]
    )

    legacy._apply_frozen_recognition(context, overlay)

    assert automatic.recognized_project_id == "recognized-project"
    assert automatic.recognized_cost_code == "03-10-0020"
    assert records[0].derived["recognized_vendor_id"] == "recognized-vendor"
    assert manual.recognized_project_id == "current-project"
    assert manual.recognized_cost_code == "current-code"
    assert records[1].derived["recognized_vendor_id"] == "manual-vendor"

    with pytest.raises(
        legacy.ProducerInputError,
        match="composite_recognition_identity_mismatch",
    ):
        legacy._apply_frozen_recognition(context, {"1-L1": overlay["1-L1"]})


def test_canonical_hydration_preserves_manual_vendor_cell_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = SimpleNamespace(
        record_id=7,
        record_key="source:record-7",
        raw={},
        effective={},
        derived={"recognized_vendor_state": "unmatched"},
    )

    class Db:
        @staticmethod
        def fetchall(_sql, _params):
            return [
                {
                    "record_id": 7,
                    "column": "recognized_vendor_id",
                    "value": "VEN-0007",
                },
                {
                    "record_id": 7,
                    "column": "recognized_vendor_name",
                    "value": "User Vendor",
                },
            ]

    monkeypatch.setattr(legacy, "SOURCE_COUNTS", {"source": 1})
    context = SimpleNamespace(records=[record], db=Db())
    artifact = {
        "records": [
            {
                "source_key": "source",
                "record_key": "source:record-7",
                "canonical_fields": {"request_no": "7", "payee": "Raw Vendor"},
            }
        ]
    }

    legacy._hydrate_records_from_canonical(context, artifact)

    assert record.effective["recognized_vendor_id"] == "VEN-0007"
    assert record.effective["recognized_vendor_name"] == "User Vendor"
    assert record.derived == {
        "recognized_vendor_id": "VEN-0007",
        "recognized_vendor_method": "user",
        "recognized_vendor_name": "User Vendor",
        "recognized_vendor_state": "user",
    }


def test_frozen_recognition_is_materialized_for_database_presenters() -> None:
    split = _row("1-L1", 1)
    split.recognized_project_id = "project-1"
    split.recognized_project_name = "Project One"
    split.recognized_project_state = "confirmed"
    split.recognized_cost_code = "03-10-0020"
    split.recognized_cost_code_desc = "Concrete"
    split.recognized_cost_code_state = "suggested"
    record = SimpleNamespace(
        record_id=1,
        record_key="record-1",
        derived={
            "recognized_vendor_id": "vendor-1",
            "recognized_vendor_name": "Vendor One",
            "recognized_vendor_state": "confirmed",
        },
    )
    calls: list[tuple[str, list[tuple[object, ...]]]] = []

    class Cursor:
        def executemany(self, sql, params):
            calls.append((sql, list(params)))

    class Transaction:
        def __enter__(self):
            return Cursor()

        def __exit__(self, *_args):
            return False

    context = SimpleNamespace(
        records=[record],
        engine=SimpleNamespace(all_rows={"1-L1": split}),
        db=SimpleNamespace(transaction=lambda: Transaction()),
    )

    legacy._materialize_frozen_recognition_for_presenters(context)

    assert "update split_rows" in calls[0][0].lower()
    assert calls[0][1] == [
        (
            "project-1",
            "Project One",
            "confirmed",
            "03-10-0020",
            "Concrete",
            "suggested",
            "1-L1",
        )
    ]
    assert "update flow_transactions" in calls[1][0].lower()
    assert calls[1][1] == [("vendor-1", "Vendor One", "confirmed", "record-1")]


def test_cloud_historical_cells_are_calculation_profile_not_global_legacy() -> None:
    assert cloud._CALCULATION_VIEW_KEYS == frozenset(
        {"flow", "cost_code", "supplier", "fee_category"}
    )
    assert not hasattr(cloud, "_LEGACY_VIEW_KEYS")


def test_composite_worker_executes_recognition_then_calculation(tmp_path, monkeypatch) -> None:
    artifact = tmp_path / "canonical.json"
    artifact.write_text("{}", encoding="utf-8")
    recognition_root = tmp_path / "recognition"
    calculation_root = tmp_path / "calculation"
    recognition_root.mkdir()
    calculation_root.mkdir()
    expected_overlay = {"row-1": {"project_id": "S0014"}}
    expected_contract_projects = {"15549 miller ave": "S0063"}
    calls: list[dict[str, object]] = []

    monkeypatch.setattr(
        legacy,
        "copy_bound_sqlite_triplet",
        lambda _binding, destination: destination.with_suffix(".db"),
    )
    monkeypatch.setattr(
        legacy,
        "_freeze_recognition_output",
        lambda leaves: expected_overlay if leaves == ["recognition-leaf"] else {},
    )

    def run(argv, **kwargs):
        output = Path(argv[argv.index("--output") + 1])
        call = {"argv": list(argv), **kwargs}
        if "--recognition-overlay" in argv:
            overlay_path = Path(argv[argv.index("--recognition-overlay") + 1])
            call["overlay"] = json.loads(overlay_path.read_text(encoding="utf-8"))
            parent_amounts_path = Path(argv[argv.index("--parent-amounts") + 1])
            call["parent_amounts"] = json.loads(parent_amounts_path.read_text(encoding="utf-8"))
            contract_projects_path = Path(argv[argv.index("--contract-project-identities") + 1])
            call["contract_project_identities"] = json.loads(
                contract_projects_path.read_text(encoding="utf-8")
            )
            output.write_text(
                json.dumps({"source_records": ["calculation-record"]}),
                encoding="utf-8",
            )
        else:
            output.write_text(
                json.dumps(
                    {
                        "leaf_rows": ["recognition-leaf"],
                        "contract_project_identities": expected_contract_projects,
                    }
                ),
                encoding="utf-8",
            )
        calls.append(call)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(legacy.subprocess, "run", run)

    recognition, calculation = legacy._run_composite_oracle_workers(
        artifact_path=artifact,
        db_binding={"binding_sha256": "bound"},
        recognition_root=recognition_root,
        calculation_root=calculation_root,
        project_id="S0014",
        parent_amounts={"speed_lark:row-1": "10.00"},
    )

    assert recognition == {
        "leaf_rows": ["recognition-leaf"],
        "contract_project_identities": expected_contract_projects,
    }
    assert calculation == {"source_records": ["calculation-record"]}
    assert [call["cwd"] for call in calls] == [recognition_root, calculation_root]
    assert "--recognition-overlay" not in calls[0]["argv"]
    assert calls[1]["overlay"] == expected_overlay
    assert calls[1]["parent_amounts"] == {"speed_lark:row-1": "10.00"}
    assert calls[1]["contract_project_identities"] == expected_contract_projects


def test_exact_calculation_root_requires_clean_detached_tagged_identity(
    tmp_path, monkeypatch
) -> None:
    profile = producers.REQUIRED_ORACLE_PROFILES["calculation_2_2_0_p1"]
    symbolic_returncode = 1

    def run(argv, **_kwargs):
        nonlocal symbolic_returncode
        command = tuple(argv[1:])
        values = {
            ("rev-parse", "HEAD"): profile["commit"],
            ("rev-parse", "HEAD^{tree}"): profile["tree"],
            ("status", "--short"): "",
            ("rev-parse", "v2.2.0-phase9^{commit}"): profile["commit"],
        }
        if command == ("symbolic-ref", "-q", "HEAD"):
            return SimpleNamespace(stdout="", returncode=symbolic_returncode)
        return SimpleNamespace(stdout=values[command], returncode=0)

    monkeypatch.setattr(producers.subprocess, "run", run)

    assert producers.verify_oracle_root(
        tmp_path,
        profile_id="calculation_2_2_0_p1",
    ) == {
        "profile_id": "calculation_2_2_0_p1",
        "version": "2.2.0",
        "commit": profile["commit"],
        "tree": profile["tree"],
        "tag": "v2.2.0-phase9",
    }

    symbolic_returncode = 0
    with pytest.raises(producers.ProducerInputError, match="oracle_root_identity_mismatch"):
        producers.verify_oracle_root(
            tmp_path,
            profile_id="calculation_2_2_0_p1",
        )


def _widget_worker_receipt(view_key: str) -> dict[str, object]:
    payload = {"schema_version": f"{view_key}_widget.v1", "source": view_key}
    if view_key == "cost_report":
        payload["snapshots"] = []
    elif view_key == "project_budget":
        payload.update(
            {
                "project_id": "",
                "project_ids": [],
                "versions": [],
                "tabs": [],
                "current_version_id": "",
                "current_version": None,
                "summary": {},
            }
        )
    input_payload = {"view_key": view_key, "input": "exact-2.2.0"}
    input_hash = producers.canonical_hash(input_payload)
    input_hashes = {"calculation_input": input_hash}
    input_descriptors = {
        "calculation_input": {
            "schema_version": "costflow.canonical_oracle_input.v1",
            "payload": input_payload,
            "sha256": input_hash,
        }
    }
    if view_key == "payment":
        payment_override_receipt = {
            "approval_id": "D221-023",
            "classification": "APPROVED_2_2_2_OVERRIDE",
            "aggregation_rule": "DECIMAL_SUM_THEN_ROUND_HALF_UP_2DP",
            "detail_surfaces_equal": True,
            "rejected_legacy_total": "5432120.54",
            "approved_total": "5448687.17",
            "input_hash": producers.canonical_hash({"incurred_total": "5432120.54"}),
            "output_hash": producers.canonical_hash({"incurred_total": "5448687.17"}),
        }
        payment_override_hash = producers.canonical_hash(payment_override_receipt)
        input_hashes["payment_d221_023_approved_override"] = payment_override_hash
        input_descriptors["payment_d221_023_approved_override"] = {
            "schema_version": "costflow.canonical_oracle_input.v1",
            "payload": payment_override_receipt,
            "sha256": payment_override_hash,
        }
    module_path = legacy.ROOT / "costflow" / "views" / "presenter.py"
    return {
        "schema_version": "costflow.composite_widget_oracle_worker.v1",
        "payload": payload,
        "input_hashes": input_hashes,
        "input_descriptors": input_descriptors,
        "module_receipts": [
            {
                "module": "costflow.views.presenter",
                "relative_path": "costflow/views/presenter.py",
                "sha256": legacy._sha256(module_path),
                "symbols": ["build_rows"],
            }
        ],
    }


def _empty_reference_view() -> dict[str, object]:
    return {
        "details": [],
        "footer": {},
        "summary": {},
        "revision": "1",
        "content_hash": producers.canonical_hash({"details": [], "footer": {}, "summary": {}}),
    }


def test_payment_runtime_oracle_rows_are_derived_from_bound_widget_payload() -> None:
    receipt = {
        "payload": {
            "timelines": {
                "project-1": {
                    "project_id": "project-1",
                    "months": ["26M7"],
                    "by_code": {"01-00-0000": {"26M7": 25}},
                    "code_total": {"01-00-0000": 25},
                }
            },
            "amounts_by_project": {
                "project-1": {
                    "01-00-0000": {
                        "budget": 100,
                        "dynamic": 75,
                        "desc": "一般要求",
                    }
                }
            },
            "project_names": {"project-1": "Project"},
            "desc_by_code": {"01-00-0000": "一般要求"},
            "combined_by_code": {"01-00-0000": "01-00-0000 General"},
            "incurred_total_by_project": {"project-1": 60},
        }
    }

    assert legacy._legacy_payment_runtime_semantics(receipt) == [
        {
            "record_identity": ("payment:project-1\x1f01-00-0000\x1f2026-07-01"),
            "project": "project-1",
            "cost_code": "01-00-0000",
            "amount": 25.0,
            "paid_amount": 25.0,
            "incurred_cost": 60.0,
            "dynamic_cost": 75.0,
            "split_result": {
                "project_id": "project-1",
                "project_name": "Project",
                "cost_code": "01-00-0000",
                "cost_code_description": "General",
                "cost_code_description_zh": "一般要求",
                "budget_amount": 100.0,
                "dynamic_cost": 75.0,
                "incurred_cost": 60.0,
                "period_start": "2026-07-01",
                "period_label": "26M7",
                "payment_amount": 25.0,
            },
        }
    ]


def test_payment_runtime_oracle_preserves_unrecognized_timeline_code() -> None:
    receipt = {
        "payload": {
            "timelines": {
                "project-1": {
                    "project_id": "project-1",
                    "months": ["26M7"],
                    "by_code": {"(未识别)": {"26M7": 25}},
                    "code_total": {"(未识别)": 25},
                }
            },
            "amounts_by_project": {"project-1": {}},
            "project_names": {"project-1": "Project"},
            "desc_by_code": {},
            "combined_by_code": {},
            "incurred_total_by_project": {"project-1": 60},
        }
    }

    assert legacy._legacy_payment_runtime_semantics(receipt) == [
        {
            "record_identity": ("payment:project-1\x1f(未识别)\x1f2026-07-01"),
            "project": "project-1",
            "cost_code": "(未识别)",
            "amount": 25.0,
            "paid_amount": 25.0,
            "incurred_cost": 60.0,
            "dynamic_cost": 0.0,
            "split_result": {
                "project_id": "project-1",
                "project_name": "Project",
                "cost_code": "(未识别)",
                "cost_code_description": "",
                "cost_code_description_zh": "",
                "budget_amount": 0.0,
                "dynamic_cost": 0.0,
                "incurred_cost": 60.0,
                "period_start": "2026-07-01",
                "period_label": "26M7",
                "payment_amount": 25.0,
            },
        }
    ]


def test_payment_widget_payload_indexes_month_timeline_by_project(tmp_path, monkeypatch) -> None:
    month_timeline = {
        "project_id": "project-1",
        "months": ["26M7"],
        "by_code": {"01-00-0000": {"26M7": 25}},
        "code_total": {"01-00-0000": 25},
    }
    timelines = {
        "month": month_timeline,
        "week": {**month_timeline, "months": ["26W27"]},
        "half_month": {**month_timeline, "months": ["26M7H1"]},
        "quarter": {**month_timeline, "months": ["26Q3"]},
    }
    timeline_receipt = {
        "split_rows": [],
        "off_process_rows": [],
        "module_receipts": [],
    }

    class ProjectBudgetVersionDAO:
        def __init__(self, _db) -> None:
            pass

        def current_for_project(self, _user_id, _project_id):
            return {"budget_amount": 100}

    legacy_db = SimpleNamespace(ProjectBudgetVersionDAO=ProjectBudgetVersionDAO)
    project_views = SimpleNamespace()
    monkeypatch.setattr(
        legacy.importlib,
        "import_module",
        lambda name: (
            legacy_db
            if name == "costflow.db"
            else (
                project_views
                if name == "costflow.services.project_views"
                else pytest.fail(f"unexpected import: {name}")
            )
        ),
    )
    monkeypatch.setattr(
        legacy,
        "_legacy_timelines",
        lambda *_args, **_kwargs: (timelines, timeline_receipt),
    )
    monkeypatch.setattr(
        legacy,
        "_legacy_cost_summary_values",
        lambda *_args, **_kwargs: {"summary_incurred_cost": 5432120.54},
    )
    monkeypatch.setattr(
        legacy,
        "_bound_module_receipt",
        lambda *_args, **_kwargs: {"symbols": []},
    )
    context = SimpleNamespace(
        db=object(),
        cost_codes=SimpleNamespace(
            ordered=(
                SimpleNamespace(
                    code="01-00-0000",
                    desc_zh="一般要求",
                    combined="01-00-0000 General",
                ),
            )
        ),
    )

    receipt = legacy._legacy_payment_widget_oracle(
        context,
        oracle_root=tmp_path,
        project_id="project-1",
        project_row={"project_name": "Project"},
        subject_amounts={
            "01-00-0000": {
                "budget": 100,
                "dynamic": 75,
                "incurred": 5448687.17,
                "desc": "一般要求",
            }
        },
        subject_inputs={},
        subject_modules=[],
        off_process_rows=[],
    )

    assert receipt["payload"]["timelines"] == {"project-1": month_timeline}
    assert legacy._legacy_payment_runtime_semantics(receipt)


def test_metrics_runtime_oracle_row_uses_exact_cost_summary_values(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        legacy,
        "_legacy_cost_summary_values",
        lambda _context, *, project_id: {
            "summary_area": 120,
            "summary_budget_amount": 100,
            "summary_dynamic_cost": 75,
            "summary_budget_unit_metric": 100 / 120,
            "summary_dynamic_unit_metric": 75 / 120,
        },
    )

    assert legacy._legacy_metrics_runtime_semantics(
        object(),
        project_id="project-1",
        project_row={"project_name": "Project"},
    ) == [
        {
            "record_identity": "metrics:project-1",
            "project": "project-1",
            "amount": 75.0,
            "dynamic_cost": 75.0,
            "split_result": {
                "project_id": "project-1",
                "project_name": "Project",
                "area": 120.0,
                "budget_amount": 100.0,
                "dynamic_cost": 75.0,
                "budget_unit_metric": 100 / 120,
                "dynamic_unit_metric": 75 / 120,
            },
        }
    ]


def test_composite_widget_oracles_bind_exact_calculation_identity_and_inputs() -> None:
    identity = {
        "profile_id": "calculation_2_2_0_p1",
        "version": "2.2.0",
        "commit": "2" * 40,
        "tree": "3" * 40,
        "tag": "v2.2.0-phase9",
    }
    views = {view_key: _empty_reference_view() for view_key in legacy.COMPOSITE_WIDGET_VIEW_KEYS}
    worker_receipts = {
        view_key: _widget_worker_receipt(view_key) for view_key in legacy.COMPOSITE_WIDGET_VIEW_KEYS
    }

    bindings = legacy._bind_widget_oracles(
        views,
        worker_receipts,
        calculation_identity=identity,
        calculation_root=legacy.ROOT,
    )

    assert set(bindings) == set(legacy.COMPOSITE_WIDGET_VIEW_KEYS)
    for view_key, binding in bindings.items():
        worker_payload = worker_receipts[view_key]["payload"]
        payload = dict(worker_payload)
        if view_key == "cost_report":
            payload.update(legacy._COST_REPORT_CURRENT_CLOUD_ACTIONS)
        assert views[view_key]["widget_oracle"] == payload
        assert views[view_key]["widget_oracle_binding"] == binding
        assert binding["oracle_identity"] == identity
        assert binding["calculation_root"] == {
            "path": str(legacy.ROOT.resolve()),
            **identity,
        }
        assert binding["section_bindings"]["data"]["oracle_profile"] == ("calculation_2_2_0_p1")
        assert binding["section_bindings"]["actions"]["oracle_profile"] == (
            "current_cloud_architecture"
        )
        assert binding["payload_hash"] == producers.canonical_hash(payload)
        assert binding["worker_receipt_hash"] == producers.canonical_hash(
            {
                "input_hashes": worker_receipts[view_key]["input_hashes"],
                "input_descriptors": worker_receipts[view_key]["input_descriptors"],
                "module_receipts": worker_receipts[view_key]["module_receipts"],
                "payload_hash": producers.canonical_hash(worker_payload),
            }
        )


def test_composite_widget_oracle_missing_input_is_technical_red() -> None:
    identity = {
        "profile_id": "calculation_2_2_0_p1",
        "version": "2.2.0",
        "commit": "2" * 40,
        "tree": "3" * 40,
        "tag": "v2.2.0-phase9",
    }
    views = {view_key: _empty_reference_view() for view_key in legacy.COMPOSITE_WIDGET_VIEW_KEYS}
    receipts = {
        view_key: _widget_worker_receipt(view_key) for view_key in legacy.COMPOSITE_WIDGET_VIEW_KEYS
    }
    receipts["payment"]["input_hashes"] = {}

    with pytest.raises(
        legacy.ProducerInputError,
        match="calculation_widget_oracle:payment_input_hashes_missing",
    ):
        legacy._bind_widget_oracles(
            views,
            receipts,
            calculation_identity=identity,
            calculation_root=legacy.ROOT,
        )


def test_composite_widget_oracle_rejects_uppercase_sha256() -> None:
    identity = {
        "profile_id": "calculation_2_2_0_p1",
        "version": "2.2.0",
        "commit": "2" * 40,
        "tree": "3" * 40,
        "tag": "v2.2.0-phase9",
    }
    views = {view_key: _empty_reference_view() for view_key in legacy.COMPOSITE_WIDGET_VIEW_KEYS}
    receipts = {
        view_key: _widget_worker_receipt(view_key) for view_key in legacy.COMPOSITE_WIDGET_VIEW_KEYS
    }
    value = receipts["payment"]["input_hashes"]["calculation_input"].upper()
    receipts["payment"]["input_hashes"]["calculation_input"] = value
    receipts["payment"]["input_descriptors"]["calculation_input"]["sha256"] = value

    with pytest.raises(
        legacy.ProducerInputError,
        match="calculation_widget_oracle:payment_input_descriptor_invalid",
    ):
        legacy._bind_widget_oracles(
            views,
            receipts,
            calculation_identity=identity,
            calculation_root=legacy.ROOT,
        )


def test_reference_widget_oracle_payload_tamper_is_fail_closed() -> None:
    identity = {
        "profile_id": "calculation_2_2_0_p1",
        "version": "2.2.0",
        "commit": "2" * 40,
        "tree": "3" * 40,
        "tag": "v2.2.0-phase9",
    }
    views = {view_key: _empty_reference_view() for view_key in legacy.COMPOSITE_WIDGET_VIEW_KEYS}
    receipts = {
        view_key: _widget_worker_receipt(view_key) for view_key in legacy.COMPOSITE_WIDGET_VIEW_KEYS
    }
    legacy._bind_widget_oracles(
        views,
        receipts,
        calculation_identity=identity,
        calculation_root=legacy.ROOT,
    )
    views["payment"]["widget_oracle"]["source"] = "forged-cloud-actual"

    with pytest.raises(
        SemanticViewSurfaceError,
        match="reference_view_widget_oracle:payment:data_section_binding_invalid",
    ):
        reference_view_surface("payment", views["payment"])


def test_legacy_widget_oracles_are_reference_independent() -> None:
    source = "\n".join(
        inspect.getsource(value)
        for value in (
            legacy._legacy_widget_oracles,
            legacy._legacy_cost_report_widget_oracle,
            legacy._legacy_timelines,
        )
    )
    assert "business_api.widget_projections" not in source
    assert "phase9_semantic_parity_cloud_adapter" not in source
    assert "actual_view" not in source
    assert '"/jobs"' not in inspect.getsource(legacy._legacy_cost_report_widget_oracle)
    assert "aggregate_monthly_payments" in inspect.getsource(legacy._legacy_timelines)


def test_payment_timeline_executes_exact_builder_for_all_four_granularities(
    tmp_path, monkeypatch
) -> None:
    module_path = tmp_path / "costflow" / "services" / "payment_timeline.py"
    module_path.parent.mkdir(parents=True)
    module_path.write_text(
        "class MonthlyPaymentTimeline:\n    pass\n"
        "def aggregate_monthly_payments(*args, **kwargs):\n    return {}\n",
        encoding="utf-8",
    )
    calls: list[dict[str, object]] = []

    class MonthlyPaymentTimeline:
        def __init__(self, project_id: str, granularity: str) -> None:
            self.project_id = project_id
            self.months = [granularity]
            self.by_code = {"01": {granularity: 10.0}}
            self.code_total = {"01": 10.0}

    def aggregate_monthly_payments(
        db,
        *,
        project_ids,
        granularity,
        off_process_rows,
    ):
        rows = db.fetchall(
            "SELECT row_id, parent_row_id, recognized_cost_code, "
            "recognized_project_id, split_amount, record_key "
            "FROM split_rows WHERE COALESCE(is_deleted,0)=0"
        )
        calls.append(
            {
                "project_ids": project_ids,
                "granularity": granularity,
                "off_process_rows": off_process_rows,
                "rows": rows,
            }
        )
        project_id = next(iter(project_ids))
        return {project_id: MonthlyPaymentTimeline(project_id, granularity)}

    timeline_module = SimpleNamespace(
        __name__="costflow.services.payment_timeline",
        __file__=str(module_path),
        MonthlyPaymentTimeline=MonthlyPaymentTimeline,
        aggregate_monthly_payments=aggregate_monthly_payments,
    )
    monkeypatch.setattr(
        legacy.importlib,
        "import_module",
        lambda name: (
            timeline_module
            if name == "costflow.services.payment_timeline"
            else pytest.fail(f"unexpected import: {name}")
        ),
    )
    row = SimpleNamespace(
        row_id="row-1",
        parent_row_id=None,
        recognized_cost_code="01",
        cost_code="",
        recognized_project_id="project-1",
        split_amount=10,
        record_id=1,
        sort_order=0,
        is_off_process=False,
    )
    context = SimpleNamespace(
        records=[SimpleNamespace(record_id=1, record_key="record-1")],
        engine=SimpleNamespace(all_rows={"row-1": row}),
        db=SimpleNamespace(fetchall=lambda _sql, _params=(): []),
    )

    timelines, receipt = legacy._legacy_timelines(
        context,
        oracle_root=tmp_path,
        project_id="project-1",
        off_process_rows=[
            {
                "project_id": "project-1",
                "cost_code": "02",
                "amount": 5,
                "pay_date": "20260719",
            }
        ],
    )

    assert list(timelines) == ["month", "week", "half_month", "quarter"]
    assert [call["granularity"] for call in calls] == list(timelines)
    assert all(call["rows"][0]["record_key"] == "record-1" for call in calls)
    assert receipt["module_receipts"][0]["symbols"] == [
        "MonthlyPaymentTimeline",
        "aggregate_monthly_payments",
    ]


def test_evidence_validator_rejects_widget_identity_tamper(monkeypatch) -> None:
    identity = {
        "profile_id": "calculation_2_2_0_p1",
        "version": "2.2.0",
        "commit": "2" * 40,
        "tree": "3" * 40,
        "tag": "v2.2.0-phase9",
    }
    views = {view_key: _empty_reference_view() for view_key in legacy.COMPOSITE_WIDGET_VIEW_KEYS}
    receipts = {
        view_key: _widget_worker_receipt(view_key) for view_key in legacy.COMPOSITE_WIDGET_VIEW_KEYS
    }
    bindings = legacy._bind_widget_oracles(
        views,
        receipts,
        calculation_identity=identity,
        calculation_root=legacy.ROOT,
    )
    legacy_evidence = {
        "views": views,
        "composite_oracle": {
            "calculation": identity,
            "widget_oracles": bindings,
        },
    }
    monkeypatch.setattr(
        evidence_runner,
        "verify_oracle_root",
        lambda _root, *, profile_id: identity if profile_id == "calculation_2_2_0_p1" else {},
    )
    evidence_runner._validate_legacy_widget_oracles(legacy_evidence)

    legacy_evidence["views"]["metrics"]["widget_oracle_binding"]["oracle_identity"]["commit"] = (
        "4" * 40
    )
    with pytest.raises(
        evidence_runner.EvidenceRuntimeError,
        match="legacy_widget_oracle_binding_mismatch:metrics",
    ):
        evidence_runner._validate_legacy_widget_oracles(legacy_evidence)


def _display_column(key: str, *, is_amount: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        key=key,
        label=f"label:{key}",
        group_id="cost-code",
        editable=False,
        width=120,
        align="right" if is_amount else "left",
        dropdown=None,
        multi_select=False,
        is_amount=is_amount,
        is_percent=False,
        no_footer_sum=False,
        description="",
        field_key=key,
    )


def _display_row(
    row_id: str,
    *,
    is_group: bool,
    cells: dict[str, object],
    merge_group: str,
    cost_code_level: int,
) -> SimpleNamespace:
    return SimpleNamespace(
        row_id=row_id,
        record_id=-1 if is_group else 7,
        level=0,
        is_group=is_group,
        merge_group=merge_group,
        cost_code_level=cost_code_level,
        default_collapsed=False,
        cells=cells,
        raw_cells={"cc_code": row_id.removeprefix("cc-")} if is_group else {},
        shared_columns={"cc_code", "subject_contract_amount"},
        span_overrides={"subject_contract_amount": merge_group},
    )


def _cost_code_display_payload(
    *,
    contract_scope_text: str = "Contract A · Vendor A",
    duplicate_detail_in_second_scope: bool = False,
) -> dict[str, object]:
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
        _display_column(key, is_amount=key in amount_fields)
        for key in view_surface.COST_CODE_DISPLAY_FIELDS
    ]
    header_cells = {key: "" for key in view_surface.COST_CODE_DISPLAY_FIELDS}
    header_cells.update(
        {
            "cc_code": "01-00-0000 General",
            "subject_contract_names": contract_scope_text,
            "subject_contract_amount": "100.00 / 40.00",
        }
    )
    detail_cells = dict(header_cells)
    detail_cells["recognized_cost_code"] = "01-00-0000"
    footer_cells = {key: "" for key in view_surface.COST_CODE_DISPLAY_FIELDS}
    footer_cells["subject_contract_amount"] = "100.00"
    rows = [
        _display_row(
            "cc-01-00-0000",
            is_group=True,
            cells=header_cells,
            merge_group="cc-01-00-0000",
            cost_code_level=1,
        ),
        _display_row(
            "7-L1",
            is_group=False,
            cells=detail_cells,
            merge_group="cc-01-00-0000",
            cost_code_level=4,
        ),
    ]
    if duplicate_detail_in_second_scope:
        second_header_cells = dict(header_cells)
        second_header_cells["cc_code"] = "02-00-0000 General"
        second_detail_cells = dict(detail_cells)
        second_detail_cells["recognized_cost_code"] = "02-00-0000"
        rows.extend(
            [
                _display_row(
                    "cc-02-00-0000",
                    is_group=True,
                    cells=second_header_cells,
                    merge_group="cc-02-00-0000",
                    cost_code_level=1,
                ),
                _display_row(
                    "7-L1",
                    is_group=False,
                    cells=second_detail_cells,
                    merge_group="cc-02-00-0000",
                    cost_code_level=4,
                ),
            ]
        )
    return legacy._serialize_cost_code_display(
        rows,
        columns,
        SimpleNamespace(cells=footer_cells),
    )


def _cost_code_display_receipt(
    payload: dict[str, object],
) -> dict[str, object]:
    input_payload = {"source": "2.2.0", "rows": 2}
    input_hash = producers.canonical_hash(input_payload)
    module_path = legacy.ROOT / "costflow" / "views" / "presenter.py"
    return {
        "schema_version": "costflow.cost_code_display_oracle_worker.v1",
        "payload": payload,
        "input_hashes": {"exact_cost_code_rows": input_hash},
        "input_descriptors": {
            "exact_cost_code_rows": {
                "schema_version": "costflow.canonical_oracle_input.v1",
                "payload": input_payload,
                "sha256": input_hash,
            }
        },
        "module_receipts": [
            {
                "module": "costflow.views.presenter",
                "relative_path": "costflow/views/presenter.py",
                "sha256": legacy._sha256(module_path),
                "symbols": ["build_rows", "build_footer_row"],
            }
        ],
    }


def _cost_code_reference_view(
    payload: dict[str, object],
) -> dict[str, object]:
    identity = {
        "profile_id": "calculation_2_2_0_p1",
        "version": "2.2.0",
        "commit": "2" * 40,
        "tree": "3" * 40,
        "tag": "v2.2.0-phase9",
    }
    view = {
        "details": [],
        "footer": [
            legacy.semantic_record_from_input(
                {
                    "record_identity": "__totals__:subject_contract_amount",
                    "amount": "100.00",
                },
                revision=1,
            )
        ],
        "summary": {"record_count": 0},
        "revision": "1",
        "content_hash": "unused",
    }
    legacy._bind_cost_code_display_oracle(
        view,
        _cost_code_display_receipt(payload),
        calculation_identity=identity,
        calculation_root=legacy.ROOT,
    )
    return view


def test_cost_code_display_oracle_preserves_full_cells_hierarchy_and_contract_lines() -> None:
    payload = _cost_code_display_payload()

    assert payload["column_keys"] == list(view_surface.COST_CODE_DISPLAY_FIELDS)
    assert payload["rows"][0]["identity"] == "scope:01-00-0000"
    assert payload["rows"][1]["parent_identity"] == "scope:01-00-0000"
    assert payload["rows"][0]["contract_display"] == {
        "scope_text": "Contract A · Vendor A",
        "amount_text": "100.00 / 40.00",
        "scope_lines": ["Contract A · Vendor A"],
        "amount_lines": [
            {
                "ordinal": 1,
                "contract_amount": "100.00",
                "paid_amount": "40.00",
                "display": "100.00 / 40.00",
            }
        ],
    }
    omissions = payload["legacy_numeric_oracle_omissions"]
    assert "subject_contract_names" in omissions["nonnumeric_display_fields"]
    assert omissions["structured_display_fields"] == ["subject_contract_amount"]
    assert payload["footer"]["numeric_cells"]["subject_contract_amount"] == "100.00"

    surface = view_surface.reference_view_surface(
        "cost_code",
        _cost_code_reference_view(payload),
    )
    assert [row["record_identity"] for row in surface["details"]] == [
        "display:detail:scope:01-00-0000:7-L1",
        "display:scope:01-00-0000",
    ]
    assert surface["summary"]["record_count"] == 2


def test_cost_code_display_oracle_accepts_two_scope_lines_per_amount() -> None:
    payload = _cost_code_display_payload(contract_scope_text="Contract A\nVendor A")

    assert payload["rows"][0]["contract_display"]["scope_lines"] == [
        "Contract A",
        "Vendor A",
    ]
    surface = view_surface.reference_view_surface(
        "cost_code",
        _cost_code_reference_view(payload),
    )
    assert surface["summary"]["record_count"] == 2


def test_cost_code_display_identity_is_unique_per_stable_scope() -> None:
    payload = _cost_code_display_payload(duplicate_detail_in_second_scope=True)

    detail_identities = [row["identity"] for row in payload["rows"] if not row["is_group"]]
    assert detail_identities == [
        "detail:scope:01-00-0000:7-L1",
        "detail:scope:02-00-0000:7-L1",
    ]
    surface = view_surface.reference_view_surface(
        "cost_code",
        _cost_code_reference_view(payload),
    )
    assert surface["summary"]["record_count"] == 4


def test_cost_code_display_oracle_tamper_is_fail_closed() -> None:
    view = _cost_code_reference_view(_cost_code_display_payload())
    view["display_oracle"]["rows"][0]["cells"]["subject_contract_amount"] = "forged"

    with pytest.raises(
        SemanticViewSurfaceError,
        match="reference_view_cost_code_display:data_section_binding_invalid",
    ):
        view_surface.reference_view_surface("cost_code", view)


def test_actual_cost_code_display_reports_all_missing_coverage_fields() -> None:
    with pytest.raises(
        SemanticViewSurfaceError,
        match="actual_view_cost_code_display_coverage_incomplete",
    ) as caught:
        view_surface._actual_cost_code_display_records(
            [
                {
                    "row_key": "scope:01-00-0000",
                    "values": {"scope_cost_code": "01-00-0000"},
                }
            ]
        )

    evidence = caught.value.evidence
    assert "subject_contract_amount" in evidence["missing_fields"]
    assert "subject_contract_names" in evidence["missing_fields"]
    assert "parent_row_key" in evidence["missing_fields"]
    assert evidence["invalid_fields"] == [
        "row_id",
        "shared_columns",
        "span_overrides",
    ]


def test_cost_code_contract_amount_is_display_only_but_footer_numeric() -> None:
    assert "subject_contract_amount" not in view_surface.CORRECTNESS_VALUE_FIELDS["cost_code"]
    assert "subject_contract_amount" in view_surface.CORRECTNESS_FOOTER_FIELDS["cost_code"]


def test_contract_alignment_index_uses_the_bound_historical_modules(tmp_path, monkeypatch) -> None:
    root = tmp_path / "oracle"
    project_module_path = root / "costflow" / "project_map.py"
    contract_module_path = root / "costflow" / "services" / "contract_index.py"
    contract_module_path.parent.mkdir(parents=True)
    project_module_path.write_text("", encoding="utf-8")
    contract_module_path.write_text("", encoding="utf-8")
    built: dict[str, object] = {}

    class VendorResolver:
        def __init__(self, vendors):
            self.vendors = vendors

    def build_contract_index(db, org_id, cost_codes, vendor_resolver, canonical_project):
        built.update(
            db=db,
            org_id=org_id,
            cost_codes=cost_codes,
            vendor_resolver=vendor_resolver,
            canonical_project=canonical_project,
        )
        return "historical-contract-index"

    modules = {
        "costflow.project_map": SimpleNamespace(
            __file__=str(project_module_path),
            VendorResolver=VendorResolver,
        ),
        "costflow.services.contract_index": SimpleNamespace(
            __file__=str(contract_module_path),
            build_contract_index=build_contract_index,
        ),
    }
    monkeypatch.setattr(
        legacy.importlib,
        "import_module",
        lambda name: modules[name],
    )
    installed: list[object] = []
    engine = SimpleNamespace(set_contract_index=installed.append)
    context = SimpleNamespace(
        db="historical-db",
        cost_codes="historical-cost-codes",
        vendors="historical-vendors",
        project_resolver=SimpleNamespace(
            resolve_token=lambda token: SimpleNamespace(project_name=f"project:{token}")
        ),
        engine=engine,
    )

    legacy._attach_contract_alignment_index(context, oracle_root=root)

    assert installed == ["historical-contract-index"]
    assert built["org_id"] == "local"
    assert built["db"] == "historical-db"
    assert built["cost_codes"] == "historical-cost-codes"
    assert built["vendor_resolver"].vendors == "historical-vendors"
    assert built["canonical_project"]("S0014") == "project:S0014"
    assert engine._commitment_vendor_resolver is built["vendor_resolver"]


def test_final_recognition_alignment_recomputes_before_contract_attribution() -> None:
    events: list[object] = []
    record = SimpleNamespace(
        record_id=7,
        derived={"recognized_vendor_id": "vendor-from-2.1.27"},
    )

    class Engine:
        def re_recognize_flows(self, records_by_id):
            events.append(("realign", records_by_id[7].derived["recognized_vendor_id"]))

    def build_contracts(_db, records, _engine, _resolver):
        events.append(("contracts", records[0].derived["recognized_vendor_id"]))
        return {"row-7": ["historical-contract"]}

    context = SimpleNamespace(
        db="db",
        records=[record],
        engine=Engine(),
        project_resolver="resolver",
        contracts_by_row={},
    )
    oracle = SimpleNamespace(_build_contracts_by_row=build_contracts)

    legacy._finalize_recognition_alignment(context, oracle=oracle)

    assert events == [
        ("realign", "vendor-from-2.1.27"),
        ("contracts", "vendor-from-2.1.27"),
    ]
    assert context.contracts_by_row == {"row-7": ["historical-contract"]}


def test_2_2_0_cost_summary_stays_unmodified_until_approved_override(
    monkeypatch,
) -> None:
    calls: dict[str, object] = {}

    class CostSummaryFilter:
        def __init__(self, *, project_ids):
            calls["project_ids"] = project_ids

    class CostSummaryPresenter:
        def __init__(self, db):
            calls["db"] = db

        def _build_view_uncached(self, filters, *, user_id, include_unconfirmed):
            calls.update(
                filters=filters,
                user_id=user_id,
                include_unconfirmed=include_unconfirmed,
            )
            return SimpleNamespace(
                confirmed_rows=(
                    SimpleNamespace(
                        row_key="P-1",
                        values={
                            "summary_project_id": "P-1",
                            "summary_incurred_cost": "90",
                            "summary_paid_amount": "125",
                            "summary_pending_cost": "10",
                            "summary_dynamic_cost": "100",
                            "summary_remaining_payment": "-25",
                            "summary_budget_overrun": "0",
                        },
                    ),
                )
            )

    monkeypatch.setattr(
        legacy.importlib,
        "import_module",
        lambda name: (
            SimpleNamespace(
                CostSummaryFilter=CostSummaryFilter,
                CostSummaryPresenter=CostSummaryPresenter,
            )
            if name == "costflow.services.project_views"
            else (_ for _ in ()).throw(AssertionError(name))
        ),
    )

    records = legacy._legacy_cost_summary_records(
        SimpleNamespace(db="bound-2.2.0-db"),
        project_id="P-1",
        revision=17,
    )

    assert calls["db"] == "bound-2.2.0-db"
    assert calls["project_ids"] == frozenset({"P-1"})
    assert calls["include_unconfirmed"] is False
    assert records == [
        {
            "record_identity": "cost_summary:P-1",
            "project": "P-1",
            "cost_code": "",
            "amount": "100",
            "contract_attribution": [],
            "split_result": [],
            "incurred_cost": "90",
            "paid_amount": "125",
            "pending_cost": "10",
            "dynamic_cost": "100",
            "remaining_unpaid": "-25",
            "budget_overrun": "0",
            "deleted": False,
            "revision": 17,
        }
    ]
    overridden, receipt = legacy._apply_approved_finance_overrides(records)
    assert overridden[0]["remaining_unpaid"] == "0"
    assert records[0]["remaining_unpaid"] == "-25"
    assert "base_oracle_profile" not in receipt
    assert receipt["changed_record_count"] == 1
    assert receipt["approval_reference"].startswith("user_plan:")


def test_legacy_view_footer_is_independent_and_part_of_content_hash() -> None:
    details, footer = legacy._legacy_view_records(
        [
            {"row_id": "row-1", "metric": "split_amount", "value": "1,012.50"},
            {"row_id": "__totals__", "metric": "split_amount", "value": "1,012.50"},
        ],
        revision=9,
    )
    payload = legacy._view_payload(
        details,
        footer=footer,
        summary={"record_count": 1},
        revision=9,
    )

    assert [row["record_identity"] for row in details] == ["row-1:split_amount"]
    assert [row["record_identity"] for row in footer] == ["__totals__:split_amount"]
    assert details[0]["amount"] == "1012.50"
    assert footer[0]["amount"] == "1012.50"
    assert payload["content_hash"] == producers.canonical_hash(
        {
            "details": details,
            "footer": footer,
            "summary": {"record_count": 1},
        }
    )
    changed = deepcopy(payload)
    changed["footer"][0]["amount"] = "99"
    assert changed["content_hash"] != producers.canonical_hash(
        {
            "details": changed["details"],
            "footer": changed["footer"],
            "summary": changed["summary"],
        }
    )


def test_exact_2_2_0_lifecycle_receipt_executes_roundtrip(
    tmp_path,
    monkeypatch,
) -> None:
    root = tmp_path / "oracle"
    module_path = root / "costflow" / "split_engine.py"
    module_path.parent.mkdir(parents=True)
    module_path.write_text("# exact module\n", encoding="utf-8")
    row = SimpleNamespace(
        row_id="7-L1",
        record_id=7,
        sort_order=1,
        parent_row_id=None,
        is_off_process=False,
        is_user_modified=False,
        level=0,
        warning_flags=[],
    )

    class Engine:
        _SNAPSHOT_FIELDS = (
            "row_id",
            "record_id",
            "sort_order",
            "is_user_modified",
            "level",
            "warning_flags",
        )

        def __init__(self):
            self.all_rows = {row.row_id: row}

        def snapshot_subtree(self, row_id):
            if row_id not in self.all_rows:
                return []
            return [
                {
                    "row_id": row_id,
                    "record_id": 7,
                    "sort_order": 1,
                    "is_user_modified": row.is_user_modified,
                    "level": row.level,
                    "warning_flags": list(row.warning_flags),
                }
            ]

        def delete_row(self, row_id):
            self.all_rows.pop(row_id)
            return []

        def restore_rows(self, snapshot):
            if row.row_id in self.all_rows:
                return []
            row.is_user_modified = True
            row.level = int(snapshot[0].get("level") or 1)
            self.all_rows[row.row_id] = row
            return [7]

        @staticmethod
        def _snapshot_to_row(snapshot):
            return SimpleNamespace(
                row_id=str(snapshot.get("row_id")),
                record_id=int(snapshot.get("record_id")),
                sort_order=int(snapshot.get("sort_order") or 0),
                is_user_modified=True,
                level=int(snapshot.get("level") or 1),
                warning_flags=list(snapshot.get("warning_flags") or []),
            )

    module = SimpleNamespace(
        __file__=str(module_path),
        __name__="costflow.split_engine",
        SplitEngine=Engine,
    )
    monkeypatch.setattr(legacy.importlib, "import_module", lambda _name: module)

    receipt = legacy._exercise_legacy_lifecycle(
        SimpleNamespace(engine=Engine()),
        oracle_root=root,
    )

    assert receipt["roundtrip"] == "passed"
    assert receipt["restored_record_ids"] == [7]
    assert receipt["second_restore_record_ids"] == []
    assert receipt["restore_forced_user_modified"] is True
    assert receipt["restore_level_zero_to_one"] is True
    assert receipt["module_receipt"]["relative_path"] == "costflow/split_engine.py"


def test_exact_2_2_0_ai_receipt_executes_bound_callable(
    tmp_path,
    monkeypatch,
) -> None:
    root = tmp_path / "oracle"
    module_path = root / "costflow" / "services" / "ai_cost_analysis.py"
    module_path.parent.mkdir(parents=True)
    module_path.write_text("# exact module\n", encoding="utf-8")
    row = SimpleNamespace(
        row_id="7-L1",
        record_id=7,
        sort_order=1,
        parent_row_id=None,
        is_off_process=False,
        split_amount=25,
        recognized_project_name="Project",
        project_name="",
        recognized_cost_code="03-10-0010",
        cost_code="",
    )
    engine = SimpleNamespace(all_rows={row.row_id: row})
    record = SimpleNamespace(record_id=7)
    calls: list[dict[str, object]] = []

    def apply_ai_cost_split(actual_engine, record_id, rows, **kwargs):
        calls.append(
            {
                "engine": actual_engine,
                "record_id": record_id,
                "rows": rows,
                **kwargs,
            }
        )
        return {
            "ok": True,
            "leaf_count": 1,
            "project_count": 1,
            "anchored_total": 25,
        }

    module = SimpleNamespace(
        __file__=str(module_path),
        __name__="costflow.services.ai_cost_analysis",
        apply_ai_cost_split=apply_ai_cost_split,
    )
    monkeypatch.setattr(legacy.importlib, "import_module", lambda _name: module)

    receipt = legacy._exercise_legacy_ai_writeback(
        SimpleNamespace(engine=engine, records=[record]),
        oracle_root=root,
    )

    assert calls[0]["engine"] is engine
    assert calls[0]["record_id"] == 7
    assert receipt["target"].endswith("apply_ai_cost_split")
    assert receipt["anchored_total"] == "25"


def test_name_authority_adapter_keeps_distinct_same_address_projects_ambiguous() -> None:
    from costflow import project_map

    projects = [
        SimpleNamespace(
            project_id="S0002",
            name="4146 Mitzi Dr, San Jose, CA 95117",
            door_number="4146",
            street_tokens=[],
            is_parent=True,
            parent_id=None,
        ),
        SimpleNamespace(
            project_id="S0347",
            name="4146 Mitzi Dr, San Jose, CA 95117",
            door_number="4146",
            street_tokens=[],
            is_parent=True,
            parent_id=None,
        ),
    ]
    row = SimpleNamespace(
        row_id="leaf-1",
        parent_row_id=None,
        is_off_process=False,
        project_name="4146 Mitzi Drive",
        recognized_project_id="",
        recognized_project_name="",
        recognized_project_state="unmatched",
    )
    context = SimpleNamespace(
        projects=SimpleNamespace(all=projects),
        vendors=SimpleNamespace(all=[]),
        engine=SimpleNamespace(all_rows={"leaf-1": row}),
        records=[],
    )

    legacy._apply_approved_name_authority(context, project_map)

    assert row.recognized_project_id == ""
    assert row.recognized_project_name == "4146 Mitzi Drive"
    assert row.recognized_project_state == "ambiguous"


def test_name_authority_adapter_uses_canonical_ramp_merchant_for_vendor() -> None:
    from costflow import project_map

    fields = {"merchant_name": "The Home Depot"}
    record = SimpleNamespace(
        derived={},
        get=lambda key: fields.get(key),
    )
    context = SimpleNamespace(
        projects=SimpleNamespace(all=[]),
        vendors=SimpleNamespace(all=[SimpleNamespace(vendor_id="VEN-0011", name="Home Depot")]),
        engine=SimpleNamespace(all_rows={}),
        records=[record],
    )

    legacy._apply_approved_name_authority(context, project_map)

    assert record.derived["recognized_vendor_id"] == "VEN-0011"
    assert record.derived["recognized_vendor_name"] == "Home Depot"
    assert record.derived["recognized_vendor_state"] == "confirmed"


def test_canonical_ramp_oracle_uses_bound_transformer_flow_fields() -> None:
    row = {
        "record_key": "ramp:txn:a:line:b:occ:1",
        "source_form_key": "other_ramp",
        "identity_version": "ramp.identity.v2",
        "transaction_parent_hash": "a" * 64,
        "canonical_fingerprint": "b" * 64,
        "occurrence_ordinal": 1,
        "raw_row_hash": "c" * 64,
        "canonical_content_hash": "d" * 64,
        "canonical_fields": {
            "project": "15549 Miller Ave Fontana SCA 92336 (15505-15589 Westpoint Ln)",
            "cost_code_id": "06-10-0020",
            "cost_code": "Rough Carpentry Materials",
            "merchant_name": "The Home Depot",
            "amount": "137.56",
        },
        "flow_fields": {
            "desc_project": "15549 Miller Ave Fontana SCA 92336 (15505-15589 Westpoint Ln)",
            "desc_project_addr": (
                "15549 Miller Ave Fontana SCA 92336 | 15505 Westpoint Ln | 15589 Westpoint Ln"
            ),
            "sw_project_addr": (
                "15549 Miller Ave Fontana SCA 92336 | 15505 Westpoint Ln | 15589 Westpoint Ln"
            ),
            "desc_cost_code": "06-10-0020 Rough Carpentry Materials",
            "sw_cost_code": "06-10-0020 Rough Carpentry Materials",
            "payee": "The Home Depot",
            "amount": "137.56",
            "flow_split_amount": "137.56",
            "sw_split_amount": "137.56",
        },
        "provenance": {
            "source_name": "download.csv",
            "sheet": "Ramp",
            "logical_row": 1,
        },
    }

    result = legacy._canonical_flow_transaction(row)

    assert result["desc_project_addr"].count("|") == 2
    assert result["sw_cost_code"] == "06-10-0020 Rough Carpentry Materials"
    assert result["payee"] == "The Home Depot"


def test_recognition_worker_emits_only_frozen_recognition_fields(tmp_path, monkeypatch) -> None:
    root = tmp_path / "recognition"
    module_path = root / "costflow" / "project_map.py"
    module_path.parent.mkdir(parents=True)
    module_path.write_text("", encoding="utf-8")
    artifact = tmp_path / "canonical.json"
    artifact.write_text("{}", encoding="utf-8")
    output = tmp_path / "recognition.json"
    closed: list[bool] = []
    context = SimpleNamespace(db=SimpleNamespace(close=lambda: closed.append(True)))
    oracle = SimpleNamespace(
        load_headless=lambda _path, copy_first: context,
        view_snapshot=lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("2.1.27 calculation view must not run")
        ),
    )

    monkeypatch.setattr(legacy, "_load_legacy_correctness_oracle", lambda _root: oracle)
    monkeypatch.setattr(
        legacy.importlib,
        "import_module",
        lambda _name: SimpleNamespace(__file__=str(module_path)),
    )
    monkeypatch.setattr(legacy, "_reconcile_legacy_ramp_snapshot", lambda *_args: None)
    monkeypatch.setattr(legacy, "_hydrate_records_from_canonical", lambda *_args: None)
    monkeypatch.setattr(legacy, "_attach_contract_alignment_index", lambda *_args, **_kw: None)
    monkeypatch.setattr(legacy, "_rebuild_automatic_legacy_splits", lambda *_args, **_kw: None)
    monkeypatch.setattr(legacy, "_apply_approved_name_authority", lambda *_args: None)
    monkeypatch.setattr(legacy, "_finalize_recognition_alignment", lambda *_args, **_kw: None)
    monkeypatch.setattr(
        legacy,
        "_recognition_actual_rows",
        lambda _context: [{"record_key": "row-1", "project_id": "S0014"}],
    )
    monkeypatch.setattr(
        legacy,
        "_recognized_contract_project_identities",
        lambda _context: {"15549 miller ave": "S0063"},
    )

    assert (
        legacy._worker(
            artifact_path=artifact,
            db_path=tmp_path / "database.db",
            output=output,
            oracle_root=root,
            project_id="S0014",
        )
        == 0
    )

    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["leaf_rows"] == [{"record_key": "row-1", "project_id": "S0014"}]
    assert payload["contract_project_identities"] == {"15549 miller ave": "S0063"}
    assert payload["invocation"]["recognition_overlay_applied"] is False
    assert set(payload) == {"leaf_rows", "contract_project_identities", "invocation"}
    assert closed == [True]
