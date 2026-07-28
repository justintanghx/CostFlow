from __future__ import annotations

import importlib.util
import types
from pathlib import Path

import pytest

from business_api.semantic_parity import SEMANTIC_COMPARISON_FIELDS
from business_api.semantic_parity_producers import (
    ProducerInputError,
    normalize_fixture_semantic_records,
)

ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str):
    path = ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


legacy = _load_script("phase9_semantic_parity_legacy_adapter.py")
cloud = _load_script("phase9_semantic_parity_cloud_adapter.py")


def _area_values() -> dict[str, object]:
    return {
        "project_id": "P-1",
        "project_name": "Project One",
        "is_sub_row": "",
        **{field: 0.0 for field in legacy.PROJECT_AREA_PARITY_FIELDS},
        "area_type": "建筑面积",
        "show_in_cost_summary": "是",
    }


class _FakeDb:
    def fetchall(self, query, _params):
        if "pragma table_info(cloud_off_process_payments)" in query:
            return [{"name": "off_process_cost_id"}]
        if "cloud_project_master" in query:
            return [{"project_id": "P-1", "revision": 2}]
        if "cloud_project_profile" in query:
            return [{"project_id": "P-1", "revision": 3}]
        if "cloud_vendor_master" in query:
            return [
                {
                    "vendor_id": "V-1",
                    "vendor_name": "Vendor One",
                    "scope_of_work": "Concrete",
                    "revision": 4,
                    "is_deleted": 0,
                }
            ]
        if "cloud_off_process_payments" in query:
            return [{"off_process_cost_id": "O-1", "amount": 5}]
        raise AssertionError(query)


class _CostCodeDao:
    def __init__(self, _db):
        pass

    def list(self, _org):
        return [
            {
                "code": "01-00-0010",
                "description": "Concrete",
                "desc_zh": "混凝土",
                "scope_en": "Foundation",
                "scope_zh": "基础",
                "level": 3,
                "sort_index": 1,
                "source": "import",
                "revision": 5,
                "is_deleted": 0,
            }
        ]


class _WorkerDao:
    def __init__(self, _db):
        pass

    def list(self, _org):
        return [
            {
                "id": "W-1",
                "worker_name": "Jane",
                "labor_trade": "Concrete",
                "day_rate": 400,
                "hour_rate": 50,
                "scope_cost_code": "01-00-0010",
                "revision": 6,
                "is_deleted": 0,
            }
        ]

    @staticmethod
    def recognized_name_of(_row):
        return "Jane"


class _ContractDao:
    def __init__(self, _db):
        pass

    def list_with_lines(self, _org):
        return [
            (
                {
                    "id": "C-1",
                    "project_id": "Project One",
                    "contract_no": "CN-1",
                    "contract_name": "Concrete",
                    "vendor_id": "V-1",
                    "vendor_name": "Vendor One",
                    "contract_amount": 100,
                    "signed_date": "2026-01-01",
                    "remark": "",
                    "contract_kind": "subcontract",
                    "contracting_method": "bid",
                    "award_status": "awarded",
                    "preview_url": "https://example.test/preview",
                    "download_url": "https://example.test/download",
                    "revision": 7,
                    "is_deleted": 0,
                },
                [
                    {
                        "id": "CL-1",
                        "contract_id": "C-1",
                        "project_id": "Project One",
                        "scope_cost_code": "01-00-0010",
                        "split_amount": 100,
                        "revision": 8,
                    }
                ],
            )
        ]


class _OffProcessDao:
    def __init__(self, _db):
        pass

    def list(self, _org):
        return [
            {
                "id": "O-1",
                "project_name": "Project One",
                "project_id": "P-1",
                "cost_code": "01-00-0010",
                "amount": 25,
                "cost_item": "Permit",
                "cost_desc": "Permit fee",
                "vendor_id": "V-1",
                "payee": "Vendor One",
                "pay_date": "2026-01-02",
                "include_in_dynamic": "是",
                "revision": 9,
                "is_deleted": 0,
            }
        ]


def _fake_legacy_modules():
    project_row = types.SimpleNamespace(row_key="P-1", values=_area_values())
    supplier_row = types.SimpleNamespace(
        values={
            "vendor_id": "V-1",
            "vendor_name": "Vendor One",
            "flow_count": 2,
            "split_amount": 25,
        }
    )
    unmatched_supplier_row = types.SimpleNamespace(
        values={
            "vendor_id": "",
            "vendor_name": "Unmatched payee",
            "flow_count": 1,
            "split_amount": 5,
        }
    )
    return {
        "costflow.db": types.SimpleNamespace(
            CostCodeDictDAO=_CostCodeDao,
            WorkerRosterDAO=_WorkerDao,
            ContractLedgerDAO=_ContractDao,
            OffProcessCostDAO=_OffProcessDao,
        ),
        "costflow.services.project_views": types.SimpleNamespace(
            _to_float=float,
            ProjectInfoPresenter=lambda _db: types.SimpleNamespace(
                build_view=lambda: types.SimpleNamespace(rows=[project_row])
            ),
        ),
        "costflow.services.analysis_views": types.SimpleNamespace(
            UnifiedAnalysisPresenter=lambda _db, _codes: types.SimpleNamespace(
                _build_supplier_view_uncached=lambda: types.SimpleNamespace(
                    rows=[supplier_row, unmatched_supplier_row]
                )
            )
        ),
    }


def _cloud_responses():
    values = _area_values()
    common = {
        "project_info": {
            "payload": {"rows": [{"row_key": "P-1", "values": values, "profile_revision": 3}]}
        },
        "cost_code_dict": {
            "payload": {
                "rows": [
                    {
                        "row_key": "01-00-0010",
                        "code": "01-00-0010",
                        "description": "Concrete",
                        "desc_zh": "混凝土",
                        "scope_en": "Foundation",
                        "scope_zh": "基础",
                        "level": 3,
                        "sort_index": 1,
                        "source": "import",
                        "revision": 5,
                    }
                ]
            }
        },
        "worker_roster": {
            "payload": {
                "rows": [
                    {
                        "row_key": "W-1",
                        "id": "W-1",
                        "worker_name": "Jane",
                        "labor_trade": "Concrete",
                        "day_rate": 400,
                        "hour_rate": 50,
                        "scope_cost_code": "01-00-0010",
                        "recognized_name": "Jane",
                        "revision": 6,
                    }
                ]
            }
        },
        "contract_ledger": {
            "payload": {
                "contracts": [
                    {
                        "row_key": "C-1",
                        "id": "C-1",
                        "project_id": "P-1",
                        "contract_no": "CN-1",
                        "contract_name": "Concrete",
                        "vendor_id": "V-1",
                        "vendor_name": "Vendor One",
                        "contract_amount": 100,
                        "signed_date": "2026-01-01",
                        "remark": "",
                        "contract_kind": "subcontract",
                        "contracting_method": "bid",
                        "award_status": "awarded",
                        "preview_url": "https://example.test/preview",
                        "download_url": "https://example.test/download",
                        "revision": 8,
                    }
                ],
                "lines": [
                    {
                        "id": "CL-1",
                        "contract_id": "C-1",
                        "project_id": "P-1",
                        "scope_cost_code": "01-00-0010",
                        "split_amount": 100,
                        "revision": 9,
                    }
                ],
            }
        },
        "off_process_cost": {
            "payload": {
                "rows": [
                    {
                        "id": "O-1",
                        "off_process_cost_id": "O-1",
                        "project_name": "Project One",
                        "project_id": "P-1",
                        "cost_code": "01-00-0010",
                        "amount": 25,
                        "cost_item": "Permit",
                        "cost_desc": "Permit fee",
                        "vendor_id": "V-1",
                        "payee": "Vendor One",
                        "pay_date": "2026-01-02",
                        "include_in_dynamic": "是",
                        "op_paid_amount": 5,
                        "revision": 9,
                    }
                ]
            }
        },
        "supplier": {
            "payload": {
                "rows": [
                    {
                        "row_key": "supplier:V-1",
                        "values": {
                            "vendor_id": "V-1",
                            "vendor_name": "Vendor One",
                            "flow_count": 2,
                            "split_amount": 25,
                        },
                    },
                    {
                        "row_key": "supplier:unmatched:Unmatched payee",
                        "values": {
                            "vendor_id": "",
                            "vendor_name": "Unmatched payee",
                            "flow_count": 1,
                            "split_amount": 5,
                        },
                    },
                ]
            }
        },
    }
    return common


def test_legacy_supplier_fixture_groups_current_canonical_engine_leaves() -> None:
    class Db:
        @staticmethod
        def fetchall(query, params):
            assert "cloud_project_master" in query
            assert params == ("local",)
            return [{"project_id": "P-1"}]

    leaves = {
        "current-ramp-1": types.SimpleNamespace(
            row_id="current-ramp-1",
            record_id=11,
            sort_order=0,
            split_amount=10,
            recognized_project_id="P-1",
            recognized_project_state="confirmed",
            parent_row_id=None,
        ),
        "current-ramp-2": types.SimpleNamespace(
            row_id="current-ramp-2",
            record_id=12,
            sort_order=0,
            split_amount=5,
            recognized_project_id="P-1",
            recognized_project_state="suggested",
            parent_row_id=None,
        ),
        "unmatched": types.SimpleNamespace(
            row_id="unmatched",
            record_id=13,
            sort_order=0,
            split_amount=99,
            recognized_project_id="",
            recognized_project_state="unmatched",
            parent_row_id=None,
        ),
    }
    context = types.SimpleNamespace(
        db=Db(),
        engine=types.SimpleNamespace(all_rows=leaves),
        records=[
            types.SimpleNamespace(
                record_id=11,
                derived={
                    "recognized_vendor_id": "V-1",
                    "recognized_vendor_name": "Vendor One",
                },
            ),
            types.SimpleNamespace(
                record_id=12,
                derived={
                    "recognized_vendor_id": "V-1",
                    "recognized_vendor_name": "Vendor One",
                },
            ),
            types.SimpleNamespace(record_id=13, derived={}),
        ],
    )

    rows = legacy._legacy_supplier_recognition_inputs(
        context,
        vendor_rows={"V-1": {"revision": 4}},
        to_float=float,
    )

    assert rows == [
        {
            "record_identity": "V-1",
            "amount": 15.0,
            "split_result": {
                "vendor_id": "V-1",
                "vendor_name": "Vendor One",
                "flow_count": 2,
                "split_amount": 15.0,
            },
            "revision": 4,
            "deleted": False,
        }
    ]


def test_actual_legacy_dao_and_cloud_api_rows_share_full_semantic_contract(monkeypatch) -> None:
    modules = _fake_legacy_modules()
    monkeypatch.setattr(
        legacy.importlib,
        "import_module",
        lambda name: modules[name],
    )
    monkeypatch.setattr(
        legacy,
        "_legacy_worker_presenter_amounts",
        lambda _context, *, worker_rows: {str(row["id"]): 0 for row in worker_rows},
    )
    monkeypatch.setattr(
        legacy,
        "_legacy_supplier_recognition_inputs",
        lambda _context, *, vendor_rows, to_float: [
            {
                "record_identity": "V-1",
                "amount": "25.00",
                "split_result": {
                    "vendor_id": "V-1",
                    "vendor_name": "Vendor One",
                    "flow_count": 2,
                    "split_amount": 25,
                },
                "revision": vendor_rows["V-1"]["revision"],
                "deleted": False,
            }
        ],
    )
    reference = legacy._legacy_fixture_records(
        types.SimpleNamespace(db=_FakeDb(), cost_codes=object()),
        project_identity_by_token={"project one": "P-1"},
    )
    candidate = cloud._cloud_master_fixture_records(
        view_responses=_cloud_responses(),
        project_response={
            "payload": [
                {
                    "project_uid": "P-1",
                    "project_name": "Project One",
                    "explicit_parent_uid": "",
                    "revision": 2,
                }
            ]
        },
        vendor_response={
            "payload": [
                {
                    "vendor_uid": "V-1",
                    "vendor_name": "Vendor One",
                    "scope_of_work": "Concrete",
                    "revision": 4,
                }
            ]
        },
        leaf_rows=[
            {
                "leaf_identity": "L-1",
                "occurrence": 1,
                "project_id": "P-1",
                "amount": 10,
                "effective": True,
                "recognition_rule": {"project": "confirmed"},
                "vendor_attribution": {
                    "vendor_id": "V-1",
                    "vendor_name": "Vendor One",
                },
                "other_attribution": {"record_id": 1},
            },
            {
                "leaf_identity": "L-2",
                "occurrence": 2,
                "project_id": "P-1",
                "amount": 15,
                "effective": True,
                "recognition_rule": {"project": "confirmed"},
                "vendor_attribution": {
                    "vendor_id": "V-1",
                    "vendor_name": "Vendor One",
                },
                "other_attribution": {"record_id": 2},
            },
        ],
        active_project_ids=["P-1"],
    )

    assert set(reference) == set(candidate)
    for fixture_id in reference:
        assert reference[fixture_id] == candidate[fixture_id], fixture_id
        assert set(reference[fixture_id][0]) == set(SEMANTIC_COMPARISON_FIELDS)


def test_fixture_normalizer_fails_closed_for_empty_or_duplicate_actual_rows() -> None:
    with pytest.raises(ProducerInputError, match="semantic_fixture_rows_empty"):
        normalize_fixture_semantic_records("import.project_master.v1", [])
    assert (
        normalize_fixture_semantic_records("import.off_process_cost.v1", [], allow_empty=True) == []
    )
    row = {"record_identity": "P-1", "revision": 1}
    with pytest.raises(ProducerInputError, match="semantic_fixture_identity_duplicate"):
        normalize_fixture_semantic_records("import.project_master.v1", [row, row])


def test_cloud_fixture_adapter_does_not_coerce_missing_revision_to_zero() -> None:
    responses = _cloud_responses()
    del responses["cost_code_dict"]["payload"]["rows"][0]["revision"]

    with pytest.raises(
        ProducerInputError,
        match="semantic_fixture_revision_invalid:import.cost_code_dict.v1",
    ):
        cloud._cloud_master_fixture_records(
            view_responses=responses,
            project_response={
                "payload": [
                    {
                        "project_uid": "P-1",
                        "project_name": "Project One",
                        "explicit_parent_uid": "",
                        "revision": 2,
                    }
                ]
            },
            vendor_response={
                "payload": [
                    {
                        "vendor_uid": "V-1",
                        "vendor_name": "Vendor One",
                        "scope_of_work": "Concrete",
                        "revision": 4,
                    }
                ]
            },
            leaf_rows=[],
            active_project_ids=["P-1"],
        )


def test_cloud_fixture_adapter_excludes_its_own_off_process_probe() -> None:
    responses = _cloud_responses()
    responses["off_process_cost"]["payload"]["rows"] = [
        {
            "id": "terminal-probe",
            "off_process_cost_id": "terminal-probe",
            "project_id": "P-1",
            "amount": 25,
            "revision": 1,
            "raw_json": {"source_window": "semantic_parity"},
        }
    ]

    candidate = cloud._cloud_master_fixture_records(
        view_responses=responses,
        project_response={
            "payload": [
                {
                    "project_uid": "P-1",
                    "project_name": "Project One",
                    "explicit_parent_uid": "",
                    "revision": 2,
                }
            ]
        },
        vendor_response={
            "payload": [
                {
                    "vendor_uid": "V-1",
                    "vendor_name": "Vendor One",
                    "scope_of_work": "Concrete",
                    "revision": 4,
                }
            ]
        },
        leaf_rows=[
            {
                "leaf_identity": "L-1",
                "occurrence": 1,
                "project_id": "P-1",
                "amount": 25,
                "effective": True,
                "recognition_rule": {"project": "confirmed"},
                "vendor_attribution": {
                    "vendor_id": "V-1",
                    "vendor_name": "Vendor One",
                },
                "other_attribution": {"record_id": 1},
            }
        ],
        active_project_ids=["P-1"],
    )

    assert candidate["import.off_process_cost.v1"] == []
