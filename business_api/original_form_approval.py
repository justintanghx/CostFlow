"""Minimal official approval read proof; form bodies stay in this server call.

Same registered app and verified endpoints as the historical read capture.
The cache is local to one refresh (no stale cross-run supplier authority).
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime
from uuid import UUID

from costflow.integrations.lark_api_registry import registered_sources
from costflow.integrations.lark_business_mapping import lark_text_value
from costflow.integrations.lark_read_transport import LarkReadTransport
from costflow.integrations.payment_original_source import (
    native_payment_details,
    verified_payment_contract_supplier,
)

_UUID = re.compile(r'\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b')


def _controls(form):
    if isinstance(form, str):
        form = json.loads(form)
    if isinstance(form, list):
        return [c for item in form if isinstance(item, (dict, list)) for c in _controls(item)]
    if not isinstance(form, dict):
        return []
    result = []
    name = form.get("name")
    base = {"control_id": form.get("id"), "type": form.get("type"), "name": name}
    if name == "Vendor Name":
        value = form.get("value")
        result.append({**base, "value": value if isinstance(value, str) and len(value) <= 500 else None})
    if name == "Approved Vendor Info":
        result.append({**base, "instance_codes": sorted(set(_UUID.findall(json.dumps(form.get("value")))))})
    for value in form.values():
        if isinstance(value, (list, dict)):
            result.extend(_controls(value))
    return result


async def verify_payment_packets(packets, *, archive_instance=None):
    """Mutate only these server-built packets with fresh minimal supplier proof.

    A missing/ambiguous query stays explicit. Permission or transport denial
    aborts the refresh; it is not converted into missing business data.
    """
    source = next(s for s in registered_sources() if s.source_id == "payment")
    cache = {}
    async with LarkReadTransport() as transport:
        async def call(method, path, **kwargs):
            await asyncio.sleep(.25)
            return (await transport.request(method, path, **kwargs))["data"]

        async def instance(code):
            canonical = str(UUID(code))
            if canonical not in cache:
                observed_at = datetime.now(UTC)
                data = await call("GET", "/open-apis/approval/v4/instances/" + canonical,
                                  params={"locale": "en-US"})
                if str(UUID(data.get("instance_code"))) != canonical:
                    raise ValueError("payment_supplier_instance_mismatch")
                if archive_instance is not None:
                    await archive_instance(transport.provider.settings, canonical, data, observed_at)
                # Store only projected controls, not the entire approval form.
                cache[canonical] = {"instance_code": canonical, "instance_verified": True,
                    "serial_number": str(data.get("serial_number") or ""),
                    "approval_code": data.get("approval_code"), "approval_name": data.get("approval_name"),
                    "controls": _controls(data.get("form"))}
                try:
                    cache[canonical]["details"] = native_payment_details(data)
                except ValueError:
                    cache[canonical]["detail_issue"] = "native_payment_detail_requires_review"
            return cache[canonical]

        for packet in packets.values():
            if not packet.get("unique_request_match"):
                continue
            record = packet["record"]
            rid = record["record_id"]
            if not re.fullmatch(r'[A-Za-z0-9]+', rid):
                raise ValueError("payment_source_record_identity_invalid")
            request = lark_text_value(record["fields"].get("Request No.")).strip()
            data = await call("GET", f"/open-apis/bitable/v1/apps/{source.document_token}/tables/{source.table_id}/records/{rid}",
                              params={"user_id_type": "open_id"})
            fields = data["record"]["fields"]
            if data["record"]["record_id"] != rid or any(fields.get(k) != v for k, v in record["fields"].items()):
                raise ValueError("payment_source_changed_during_capture")
            requesters = fields.get("Requester")
            submitted = fields.get("Submitted at")
            if (not isinstance(requesters, list) or len(requesters) != 1
                    or not isinstance(requesters[0].get("id"), str)
                    or not requesters[0]["id"].startswith("ou_")
                    or type(submitted) not in (int, float)):
                packet["supplier_proof_status"] = "requester_or_submission_not_unique"
                continue
            found, cursors, token = set(), set(), None
            for _ in range(10):
                params = {"page_size": 100, "user_id_type": "open_id"}
                if token:
                    params["page_token"] = token
                response = await call("POST", "/open-apis/approval/v4/instances/query", params=params,
                    body={"user_id": requesters[0]["id"],
                          "instance_start_time_from": str(int(submitted)-60000),
                          "instance_start_time_to": str(int(submitted)+60000)})
                for item in response["instance_list"]:
                    value = item.get("instance") or {}
                    if str(value.get("serial_id") or "") == request:
                        found.add(str(UUID(value.get("code") or value.get("instance_code"))))
                if not response.get("has_more"):
                    break
                token = response.get("page_token")
                if not token or token in cursors:
                    raise ValueError("payment_supplier_query_cursor_invalid")
                cursors.add(token)
            else:
                raise ValueError("payment_supplier_query_page_limit")
            if len(found) != 1:
                packet["supplier_proof_status"] = "approval_instance_missing_or_ambiguous"
                continue
            code = next(iter(found))
            value = await instance(code)
            if value["serial_number"] != request:
                raise ValueError("payment_supplier_serial_mismatch")
            if value.get("detail_issue"):
                packet["native_detail_issue"] = value["detail_issue"]
            elif value.get("details"):
                packet["native_details"] = value["details"]
            direct = [c for c in value["controls"] if "value" in c]
            links = [c for c in value["controls"] if "instance_codes" in c]
            refs = sorted({u for c in links for u in c["instance_codes"]})
            associated = []
            if len(refs) <= 1:
                for ref in refs:
                    linked = await instance(ref)
                    associated.append({k: linked[k] for k in
                        ("instance_code", "instance_verified", "approval_code", "approval_name")}
                        | {"vendor_controls": [c for c in linked["controls"] if "value" in c]})
            evidence = {"kind": "supplier_evidence", "provider": "lark_approval", "request_no": request,
                "payment_instance_code": code, "serial_verified": True, "serial_number": request,
                "direct_controls": direct, "connect_controls": links, "associated": associated,
                "status": "verified"}
            index = {"kind": "index", "request_no": request, "instance_codes": [code]}
            try:
                verified_payment_contract_supplier(evidence, index, request)
            except ValueError as exc:
                evidence["status"] = "schema_review" if "schema" in str(exc) or "ambiguous" in str(exc) else "missing"
                packet["supplier_proof_status"] = str(exc)
            else:
                packet["supplier_proof_status"] = "official_approval_verified"
            packet.update(supplier_evidence=evidence, index=index)
