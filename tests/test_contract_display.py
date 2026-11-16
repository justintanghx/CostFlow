import pytest

from costflow.app.controllers.cloud_authority import _display_value
from costflow.services.i18n import current_language, set_language


def test_subject_scope_renders_details_even_for_old_count_mode():
    previous_language = current_language()
    entry = {
        "id": "opaque-contract-id",
        "name": "Demolition",
        "vendor": "Randazzo",
        "contract_method": "Labor and Materials",
        "total_amount": 51000,
    }
    source = {
        "subject_contract_summary_mode": "count",
        "subject_contract_count": 1,
        "subject_contract_entries": [entry],
    }
    try:
        for language in ("zh", "en"):
            set_language(language)
            value = _display_value("1", field_key="subject_contract_names", source_values=source)
            assert all(
                text in value
                for text in ("Demolition", "Randazzo", "Labor and Materials", "51,000.00")
            )
            assert "opaque-contract-id" not in value
    finally:
        set_language(previous_language)


def test_attribution_preserves_separate_leaf_identities_and_unknown_relationships(request):
    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("zh")

    entries = [
        {"id": "contract-a", "name": "Demolition", "vendor": "Randazzo", "total_amount": 51000},
        {"id": "contract-b", "name": "Framing", "vendor": "ABC", "total_amount": 260000},
    ]
    first = {
        "request_no": "same-flow",
        "contract_ids": ["contract-a"],
        "attributed_contract_entries": entries,
    }
    second = {**first, "contract_ids": ["contract-b"]}
    value_a = _display_value("contract-a", field_key="attributed_contract", source_values=first)
    value_b = _display_value("contract-b", field_key="attributed_contract", source_values=second)
    assert "Demolition" in value_a and "Framing" not in value_a
    assert "Framing" in value_b and "Demolition" not in value_b
    unknown = {**first, "contract_ids": ["historical-unknown-id"]}
    label = _display_value(
        "historical-unknown-id", field_key="attributed_contract", source_values=unknown
    )
    assert "暂不可用" in label
    assert "historical-unknown-id" not in label
    assert unknown["contract_ids"] == ["historical-unknown-id"]


def _published_kirk_display_rows():
    import json
    from copy import deepcopy
    from dataclasses import asdict

    from tests.test_source_contract_split_terminal import replay_kirk_source

    _source, _contract, _packet, _parsed, projected = replay_kirk_source()
    rows = []
    for leaf in projected:
        if not leaf.is_leaf:
            continue
        row = asdict(leaf)
        allocation = row["contract_allocation"]
        row.update(project_id="raw:125 Kirk Ave.", row_kind="detail",
            split_basis="source_contract_change_order_conflict",
            warning_flags=["source_contract_change_order_conflict", "retain_other_warning"],
            contract_ids=[allocation["contract_id"]],
            contract_allocations=[{key: deepcopy(allocation[key]) for key in (
                "source_item_id", "project_id", "code", "amount_minor", "contract_id",
                "contract_line_ids", "basis", "assumed_average")}])
        row["contract_allocations_json"] = json.dumps(row["contract_allocations"],
            ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        rows.append(row)
    return rows


def test_published_kirk_basis_is_display_only_and_preserves_all_warnings():
    from copy import deepcopy

    from costflow.services.contract_display import published_allocation_basis
    from costflow.services.runtime_presentation import flow_display_aliases

    rows = _published_kirk_display_rows()
    before = deepcopy(rows)
    assert len(rows) == 5
    assert round(sum(row["split_amount"] for row in rows) * 100) == 9669916
    for row in rows:
        assert published_allocation_basis(row) == "same_project_supplier_candidates"
        assert flow_display_aliases(row)["split_basis"] == "same_project_supplier_candidates"
    assert rows == before


def test_basis_requires_current_successful_publication_without_manual_authority():
    import json
    from copy import deepcopy

    from costflow.services.contract_display import published_allocation_basis

    original = _published_kirk_display_rows()[0]
    without_text = deepcopy(original)
    without_text.pop("contract_allocations_json")
    assert published_allocation_basis(without_text) == original["split_basis"]
    changes = [
        {"is_user_modified": True}, {"recognized_project_state": "user"},
        {"recognized_project_state": []}, {"recognized_cost_code_state": {}},
        {"recognized_cost_code_state": "manual_override"}, {"allocation_assignment_revision": 1},
        {"allocation_line_id": "manual"}, {"override_contract_ids_json": "[]"},
        {"warning_flags": ["manual_contract_pending_restore:line_missing"]},
        {"project_id": "raw:125 Kirk Ave"}, {"project_id": "S0118"},
        {"recognized_cost_code": "03-00-0000"}, {"split_amount": 16200.01},
        {"contract_ids": []}, {"contract_allocations": []},
    ]
    for fields in changes:
        row = {**deepcopy(original), **fields}
        row["contract_allocations_json"] = json.dumps(row["contract_allocations"],
            ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        assert published_allocation_basis(row) == original["split_basis"], fields
    for key, value in (("contract_id", "other"), ("contract_line_ids", ["other-line"]),
            ("amount_minor", 1), ("basis", "source_contract_change_order_conflict"),
            ("source_item_id", "other-item"), ("project_id", "other"), ("code", "other"),
            ("assumed_average", True)):
        row = deepcopy(original)
        row["contract_allocations"][0][key] = value
        row["contract_allocations_json"] = json.dumps(row["contract_allocations"],
            ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        assert published_allocation_basis(row) == original["split_basis"], key
    row = deepcopy(original)
    row["contract_allocation"]["source_work"]["source_item_id"] = "wrong-original-item"
    assert published_allocation_basis(row) == original["split_basis"]
    row = deepcopy(original)
    row["contract_allocation"]["contract_line_ids"] = []
    row["contract_allocations"][0]["contract_line_ids"] = []
    assert published_allocation_basis(row) == original["split_basis"]
    row = deepcopy(original)
    row["split_basis"] = "manual_display_basis"
    assert published_allocation_basis(row) == "manual_display_basis"


@pytest.mark.parametrize("code", [1, " "])
def test_published_basis_rejects_malformed_bare_code_even_if_metadata_agrees(code):
    from costflow.services.contract_display import published_allocation_basis

    row = _published_kirk_display_rows()[0]
    row["recognized_cost_code"] = code
    row["contract_allocation"]["code"] = code
    row["contract_allocations"][0]["code"] = code
    assert published_allocation_basis(row) == "source_contract_change_order_conflict"


@pytest.mark.parametrize("encoding", ["invalid", "deep-invalid", "pretty", "unsorted", "producer"])
def test_published_basis_requires_same_producer_text_without_mutating_raw_names(encoding):
    import json
    from copy import deepcopy

    from costflow.services.contract_display import published_allocation_basis
    from costflow.services.runtime_presentation import flow_display_aliases

    row = _published_kirk_display_rows()[0]
    project = 'raw:陈 家 "A"'
    row["project_id"] = project
    row["contract_allocation"]["project_id"] = project
    row["contract_allocations"][0]["project_id"] = project
    row["contract_allocations_json"] = {
        "invalid": "{",
        "deep-invalid": "[" * 20_000,
        "pretty": json.dumps(row["contract_allocations"], ensure_ascii=False, sort_keys=True),
        "unsorted": json.dumps(row["contract_allocations"], ensure_ascii=False, separators=(",", ":")),
        "producer": json.dumps(row["contract_allocations"], ensure_ascii=False, sort_keys=True, separators=(",", ":")),
    }[encoding]
    before = deepcopy(row)
    expected = "same_project_supplier_candidates" if encoding == "producer" else "source_contract_change_order_conflict"
    assert published_allocation_basis(row) == expected
    assert flow_display_aliases(row)["split_basis"] == expected
    assert row == before
