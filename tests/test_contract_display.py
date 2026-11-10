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
