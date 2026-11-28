"""Official Speed currency exceptions, minimal fields inside the trusted receipt."""
import asyncio
import json
from datetime import UTC, datetime
from uuid import UUID

from costflow.integrations.lark_api_registry import registered_sources
from costflow.integrations.lark_business_mapping import lark_text_value
from costflow.integrations.lark_read_transport import LarkReadTransport
from costflow.integrations.source_flow_evidence import _adapter
from costflow.integrations.speed_original_source import (
    native_speed_details,
    speed_record_digest,
    verified_speed_currency,
)


async def verify_speed_currency_packets(packets, *, archive_instance=None):
    selected = [p for p in packets.values() if p.get("unique_request_match") is True
                and (archive_instance is not None or
                     p.get("record", {}).get("fields", {}).get("Currency") not in (None, "", [], ["USD"]))]
    if not selected:
        return
    sources = {s.source_id: s for s in registered_sources()}
    async with LarkReadTransport() as transport:
        async def call(method, path, **kwargs):
            await asyncio.sleep(.25)
            return (await transport.request(method, path, **kwargs))["data"]
        for packet in selected:
            source = sources[packet["source_id"]]
            record = packet["record"]
            decoded = _adapter(packet["source_id"]).decode(record)
            rid = record["record_id"]
            data = await call("GET", f"/open-apis/bitable/v1/apps/{source.document_token}/tables/{source.table_id}/records/{rid}", params={"user_id_type": "open_id"})
            current = data["record"]
            fields = current["fields"]
            if current["record_id"] != rid or any(fields.get(k) != v for k, v in record["fields"].items()):
                raise ValueError("speed_source_changed_during_capture")
            users, submitted = fields.get("Requester"), fields.get("Submitted at")
            if (not isinstance(users, list) or len(users) != 1 or not isinstance(users[0].get("id"), str)
                    or not users[0]["id"].startswith("ou_") or type(submitted) not in (int, float)):
                packet["currency_proof_status"] = "requester_or_submission_not_unique"
                continue
            if lark_text_value(fields.get("Request No.")).strip() != decoded.request_no:
                raise ValueError("speed_approval_request_mismatch")
            codes, tokens = set(), set()
            token = None
            for page in range(10):
                params = {"page_size": 100, "user_id_type": "open_id"}
                if token:
                    params["page_token"] = token
                data = await call("POST", "/open-apis/approval/v4/instances/query", params=params,
                    body={"user_id": users[0]["id"], "instance_start_time_from": str(int(submitted)-60000),
                          "instance_start_time_to": str(int(submitted)+60000)})
                for item in data.get("instance_list", []):
                    instance = item.get("instance") or {}
                    if str(instance.get("serial_id")) == decoded.request_no:
                        codes.add(str(UUID(instance.get("code") or instance.get("instance_code"))))
                if not data.get("has_more"):
                    break
                token = data.get("page_token")
                if not token or token in tokens or page == 9:
                    raise ValueError("speed_approval_pagination_incomplete")
                tokens.add(token)
            if len(codes) != 1:
                packet["currency_proof_status"] = "approval_instance_missing_or_ambiguous"
                continue
            code = next(iter(codes))
            observed_at = datetime.now(UTC)
            data = await call("GET", "/open-apis/approval/v4/instances/"+code, params={"locale": "en-US"})
            if str(UUID(data.get("instance_code"))) != code or str(data.get("serial_number")) != decoded.request_no:
                raise ValueError("speed_approval_identity_mismatch")
            if archive_instance is not None:
                await archive_instance(transport.provider.settings, code, data, observed_at)
            form = json.loads(data["form"]) if isinstance(data["form"], str) else data["form"]
            try:
                details = native_speed_details(form)
            except ValueError:
                packet["native_detail_issue"] = "native_speed_detail_requires_review"
            else:
                if details:
                    packet["native_details"] = details
            if fields.get("Currency") in (None, "", [], ["USD"]):
                continue
            controls = [{k: c.get(k) for k in ("id", "name", "type", "value")} for c in form
                        if c.get("id") in {"widget16413479611470001", "widget16413479133780001"}]
            proof = {"schema": "costflow.speed-approval-currency.v1", "table_id": source.table_id,
                "record_id": rid, "record_sha256": speed_record_digest(record), "instance_code": code,
                "approval_code": data.get("approval_code"), "serial_number": decoded.request_no,
                "serial_verified": True, "instance_verified": True, "controls": controls}
            try:
                verified_speed_currency(proof, record=record, table_id=source.table_id,
                    request_no=decoded.request_no, amount=decoded.normalized_fields.get("amount"))
            except ValueError:
                packet["currency_proof_status"] = "official_currency_or_amount_requires_review"
                continue
            packet["currency_evidence"] = proof
            packet["currency_proof_status"] = "official_approval_verified"
