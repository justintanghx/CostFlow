"""Server-side allowlist projection before raw pages leave the approved source host."""

from copy import deepcopy

from costflow.integrations.lark_business_mapping import FieldBinding, bind_fields


def make_original_form_projector(spec, source, live_schema):
    """Bind reviewed IDs/types; return a LarkLiveCapture.base envelope projector.

    The caller loads spec from original-form-whitelist.json[source.source_id].
    Create this inside schema_observer, then use the returned callable as the
    existing base projector. No record data should be staged before projection.
    """
    if source.document_token != spec["document_token"] or source.table_id != spec["table_id"]:
        raise ValueError("original_form_source_mismatch")
    bindings = tuple(
        FieldBinding(item["field_id"], item["field_id"], item["type"]) for item in spec["fields"]
    )
    names = frozenset(bind_fields(live_schema, bindings).values())

    def project(envelope):
        if envelope.get("code") != 0:
            return {"code": envelope.get("code"), "msg": "source_request_failed"}
        data = envelope.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise ValueError("original_form_page_invalid")
        projected = {key: data[key] for key in ("has_more", "page_token", "total") if key in data}
        projected["items"] = []
        for item in data["items"]:
            if not isinstance(item, dict) or not isinstance(item.get("fields"), dict):
                raise ValueError("original_form_record_invalid")
            projected["items"].append(
                {
                    "record_id": item.get("record_id"),
                    "fields": {
                        name: deepcopy(value)
                        for name, value in item["fields"].items()
                        if name in names
                    },
                }
            )
        return {"code": 0, "data": projected}

    return project
