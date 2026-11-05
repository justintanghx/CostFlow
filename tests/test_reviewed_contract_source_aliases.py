from copy import deepcopy

import pytest

from business_api import reviewed_contract_import as module
from tests.test_reviewed_contract_import import registration_manifest


def _manifest_with_alias():
    data = registration_manifest()
    row = data["rows"][0]
    row["source_record"]["fields"]["Signed Contract Attachment"] = (
        "https://drive.google.com/file/d/reviewedSignedContract01/view"
    )
    alias = deepcopy(row["source_record"])
    alias["record_id"] = "recAlias1"
    alias["fields"].update({
        "Bid Amount": 14000,
        "Contract": [{"file_token": "aliasContractFile", "name": "contract-copy.pdf"}],
        "Proposals": [{"file_token": "aliasProposalFile", "name": "proposal-copy.pdf"}],
    })
    row["reviewed_source_alias_records"] = [alias]
    return data


def test_registration_alias_preserves_one_contract_and_full_source_identity():
    data = _manifest_with_alias()
    alias = data["rows"][0]["reviewed_source_alias_records"][0]
    without_alias = deepcopy(data)
    without_alias["rows"][0].pop("reviewed_source_alias_records")
    original = module.parse_reviewed_contract_manifest(without_alias)[0]

    rows = module.parse_reviewed_contract_manifest(data)

    assert len(rows) == 1
    assert rows[0]["contract_id"] == original["contract_id"]
    assert rows[0]["source_identity"] == data["rows"][0]["source_identity"]
    assert rows[0]["source_identity_aliases"] == [[*module.SOURCE_SCOPE, "recAlias1"]]
    assert rows[0]["source_alias_record_sha256"] == {"recAlias1": module.digest(alias)}
    assert rows[0]["reviewed_source_alias_records"] == [alias]


@pytest.mark.parametrize(("field", "value"), [
    ("SOW", [{"text": "Different scope", "type": "text"}]),
    ("Negotiated / Final Amount", 15000),
    ("PROJECT", "456 Other Street"),
])
def test_registration_alias_rejects_business_field_changes(field, value):
    data = _manifest_with_alias()
    data["rows"][0]["reviewed_source_alias_records"][0]["fields"][field] = value

    with pytest.raises(ValueError, match="source_alias_business_fields_differ"):
        module.parse_reviewed_contract_manifest(data)


@pytest.mark.parametrize("duplicate_location", [
    "canonical_in_alias",
    "repeated_alias",
    "alias_as_later_canonical",
    "earlier_canonical_as_later_alias",
])
def test_registration_alias_rejects_duplicate_source_ids(duplicate_location):
    data = _manifest_with_alias()
    row = data["rows"][0]
    alias = row["reviewed_source_alias_records"][0]
    if duplicate_location == "canonical_in_alias":
        alias["record_id"] = row["source_record"]["record_id"]
    elif duplicate_location == "repeated_alias":
        row["reviewed_source_alias_records"].append(deepcopy(alias))
    else:
        other = deepcopy(row)
        other["reviewed_source_alias_records"] = []
        other_id = alias["record_id"] if duplicate_location == "alias_as_later_canonical" else "recOther2"
        other["source_identity"][-1] = other_id
        other["source_record"]["record_id"] = other_id
        if duplicate_location == "earlier_canonical_as_later_alias":
            other["reviewed_source_alias_records"] = [deepcopy(row["source_record"])]
        data["rows"].append(other)

    with pytest.raises(ValueError, match="duplicate_source"):
        module.parse_reviewed_contract_manifest(data)
