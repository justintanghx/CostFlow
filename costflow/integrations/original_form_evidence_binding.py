"""Pure binding of complete, registered, allowlisted original-form observations.

This constructs evidence; it does not certify an upload or authorize persistence.
Only the server's official-reader refresh transaction may install its packets.
Ordinary source imports must use retain_original_form_evidence instead.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path

from costflow.integrations.lark_api_registry import registered_sources
from costflow.integrations.lark_business_mapping import lark_text_value
from costflow.integrations.original_form_projection import make_original_form_projector


def bind_original_form_evidence(
    existing_sources, captured_groups, *, supplier_evidence=None, supplier_index=None
):
    """Return one result per existing active Lark source; never create API-only flows.

    Captures require source_id, schema, records, and the complete Lark capture
    receipt under capture. The official caller must independently verify this
    capture on the registered connection immediately before its write.
    """
    specs = json.loads(
        Path(__file__).with_name("original_form_whitelist.json").read_text(encoding="utf8")
    )
    registrations = {s.source_id: s for s in registered_sources()}
    groups = {g["source_id"]: g for g in captured_groups}
    if len(groups) != len(captured_groups) or set(groups) - set(specs):
        raise ValueError("original_form_capture_sources_invalid")
    sources = [
        s
        for s in existing_sources
        if s.get("source_key") in {"payment_lark", "speed_lark"} and not s.get("is_deleted")
    ]
    required = set()
    if any(s["source_key"] == "payment_lark" for s in sources):
        required.add("payment")
    if any(s["source_key"] == "speed_lark" for s in sources):
        required.update({"speed_1", "speed_2", "speed_3"})
    if not required.issubset(groups):
        raise ValueError("original_form_complete_source_set_required")
    api = defaultdict(list)
    for sid, group in groups.items():
        source = registrations[sid]
        receipt = group["capture"]
        records = group["records"]
        target = receipt.get("target", {})
        if (
            target.get("app_token") != source.document_token
            or target.get("table_id") != source.table_id
            or target.get("tenant") != source.tenant
            or target.get("region") != "international"
        ):
            raise ValueError("original_form_capture_target_invalid")
        ids = [r.get("record_id") for r in records]
        if (
            any(not isinstance(i, str) or not i for i in ids)
            or len(set(ids)) != len(ids)
            or receipt.get("duplicate_count") != 0
            or receipt.get("provider_total") != len(records)
            or receipt.get("unique_count") != len(records)
            or receipt.get("state") != "captured"
        ):
            raise ValueError("original_form_capture_incomplete")
        pages = receipt.get("pages")
        if (
            not isinstance(pages, list)
            or not pages
            or [p.get("page") for p in pages] != list(range(1, len(pages) + 1))
            or sum(p.get("records", -1) for p in pages) != len(records)
        ):
            raise ValueError("original_form_capture_pages_incomplete")
        projector = make_original_form_projector(specs[sid], source, group["schema"])
        minimal = projector({"code": 0, "data": {"items": records}})["data"]["items"]
        channel = "payment_lark" if sid == "payment" else "speed_lark"
        for record in minimal:
            try:
                request = lark_text_value(record["fields"].get("Request No.")).strip()
            except ValueError:
                continue
            if request:
                api[channel, request].append((sid, record))
    counts = Counter((s["source_key"], str(s.get("request_no") or "").strip()) for s in sources)
    result = []
    for source in sources:
        channel = source["source_key"]
        request = str(source.get("request_no") or "").strip()
        identity = [channel, str(source.get("source_record_id") or "")]
        key = (channel, request)
        reasons = []
        hits = api.get(key, [])
        if not all(identity):
            reasons.append("source_identity_missing")
        if not request:
            reasons.append("source_request_missing")
        if counts[key] != 1:
            reasons.append("persisted_request_not_unique")
        if len(hits) != 1:
            reasons.append(
                "api_request_missing" if not hits else "api_request_not_unique_across_tables"
            )
        packet = None
        if not reasons:
            sid, record = hits[0]
            packet = {
                "schema": "costflow.original-form.v1",
                "source_identity": identity,
                "unique_request_match": True,
                "source_id": sid,
                "record": deepcopy(record),
            }
            if channel == "payment_lark":
                evidence = (supplier_evidence or {}).get(request)
                index = (supplier_index or {}).get(request)
                if evidence is not None:
                    from costflow.integrations.payment_original_source import (
                        verified_payment_contract_supplier,
                    )

                    try:
                        verified_payment_contract_supplier(evidence, index, request)
                    except ValueError as exc:
                        reasons.append(str(exc))
                    else:
                        packet.update(supplier_evidence=deepcopy(evidence), index=deepcopy(index))
        result.append(
            {
                "source_identity": identity,
                "request_no": request,
                "original_form": packet,
                "pending_binding_reasons": reasons,
            }
        )
    return tuple(result)
