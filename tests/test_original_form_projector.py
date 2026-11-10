import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from costflow.integrations.original_form_projection import make_original_form_projector

ROOT = Path(__file__).parent
SPEC_PATH = ROOT / "original-form-whitelist.json"
if not SPEC_PATH.exists():
    SPEC_PATH = ROOT.parent / "costflow/integrations/original_form_whitelist.json"
SPECS = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
SCHEMA_PATH = ROOT.parent / "api-evidence/original-form-schemas.json"
SCHEMAS = (
    {
        item["source_id"]: item
        for item in json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))["sources"]
    }
    if SCHEMA_PATH.exists()
    else {key: {"schema": value["fields"]} for key, value in SPECS.items()}
)


@pytest.mark.parametrize("source_id", list(SPECS))
def test_live_schema_bound_minimal_projection(source_id):
    spec = SPECS[source_id]
    source = SimpleNamespace(document_token=spec["document_token"], table_id=spec["table_id"])
    projector = make_original_form_projector(spec, source, SCHEMAS[source_id]["schema"])
    chosen = spec["fields"][0]["field_name"]
    envelope = {
        "code": 0,
        "data": {
            "has_more": False,
            "total": 1,
            "items": [
                {
                    "record_id": "recTest",
                    "fields": {chosen: "necessary", "Unapproved secret field": "excluded"},
                    "private_extra": "excluded",
                }
            ],
        },
    }
    result = projector(envelope)
    assert result == {
        "code": 0,
        "data": {
            "has_more": False,
            "total": 1,
            "items": [{"record_id": "recTest", "fields": {chosen: "necessary"}}],
        },
    }
    assert "excluded" not in json.dumps(result)
    assert envelope["data"]["items"][0]["fields"]["Unapproved secret field"] == "excluded"


def test_binding_rejects_type_change():
    spec = SPECS["payment"]
    source = SimpleNamespace(document_token=spec["document_token"], table_id=spec["table_id"])
    schema = json.loads(json.dumps(SCHEMAS["payment"]["schema"]))
    next(item for item in schema if item["field_id"] == "fldKJIKPxR")["type"] = 17
    with pytest.raises(ValueError):
        make_original_form_projector(spec, source, schema)


def test_no_sensitive_field_ids_allowed():
    for spec in SPECS.values():
        for field in spec["fields"]:
            assert not any(
                term in field["field_name"].lower()
                for term in (
                    "routing",
                    "bank",
                    "account number",
                    "tax info",
                    "w9",
                    "w8",
                    "zelle",
                    "credit card",
                )
            )
