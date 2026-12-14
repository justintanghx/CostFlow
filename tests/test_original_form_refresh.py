import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from business_api import original_form_refresh as refresh
from business_api import original_form_source_state as source_state
from business_api.source_import_changes import SourceImportChanges, source_content_hash
from business_api.source_refresh_router import create_source_refresh_router


def _user():
    return SimpleNamespace(org_id="local", user_id="admin", role="admin")


def _source():
    return {"record_key": "speed:one", "source_key": "speed_lark", "source_record_id": "one",
            "request_no": "R1", "amount": "123.45", "payee": "original", "raw_json": {"kept": "yes"}}


def compact_fixture(monkeypatch, row):
    proof = {"schema": source_state.SCHEMA, "revision": 4, "row_count": 1,
             "identity_hash": "identity", "input_hash": "input"}
    async def state(*args, **kwargs):
        return dict(proof), [dict(row)], "remainder"
    async def prepare(*args, **kwargs):
        return []
    monkeypatch.setattr(source_state, "read_source_state", state)
    monkeypatch.setattr(source_state, "prepare_content_fingerprints", prepare)
    return proof


def test_receipt_admission_preserves_source_fields_and_checks_snapshot(monkeypatch):
    row = _source()
    packet = {"schema": "costflow.original-form.v1", "source_identity": ["speed_lark", "one"],
              "unique_request_match": False, "binding_invalidated_reason": "api_request_missing"}
    run = {"run_id": "run", "base_revision": 4}
    user = _user()
    proof = compact_fixture(monkeypatch, row)
    receipt = refresh._OfficialReceipt(refresh._SEAL, user=user, session="s", run=run,
        snapshots={row["record_key"]: source_content_hash(row, "speed_lark")}, packets={row["record_key"]: packet},
        source_proof=proof, remainder_hash="remainder")
    body = SimpleNamespace(source_key="speed_lark", actor_session_id="s", base_revision=4, rows=[],
                           capture=SimpleNamespace(run_id="run", artifact_sha256=receipt.hash))
    async def read(*args):
        return [deepcopy(row)]
    monkeypatch.setattr(refresh, "_read_sources", read)
    empty = SourceImportChanges([], [], 0)
    result = asyncio.run(refresh.admit_original_form_receipt(None, receipt, body=body, user=user, changes=empty))
    output = result.changed_rows[0]
    assert output["amount"] == row["amount"] and output["payee"] == row["payee"]
    assert output["raw_json"]["kept"] == "yes"
    assert output["raw_json"]["_original_form"] == packet
    assert "_original_form" not in row["raw_json"]
    with pytest.raises(ValueError, match="receipt_invalid"):
        asyncio.run(refresh.admit_original_form_receipt(None, {"trusted": True}, body=body, user=user, changes=empty))
    row["amount"] = "124"
    with pytest.raises(ValueError, match="source_changed_retry"):
        asyncio.run(refresh.admit_original_form_receipt(None, receipt, body=body, user=user, changes=empty))


def test_refresh_router_authority_precedes_service_and_rejects_uploaded_proof():
    called = []
    async def denied(request):
        raise HTTPException(403, detail={"code": "permission_denied"})
    async def handler(*args):
        called.append(args)
        return {"ok": True}
    app = FastAPI()
    app.include_router(create_source_refresh_router(denied, handler))
    body = {"source_key": "speed_lark", "begin_key": "x", "record_keys": ["k"]}
    with TestClient(app) as client:
        assert client.post("/source/refresh/original-forms", json=body).status_code == 403
    assert not called
    async def authorized(request):
        return object(), _user(), "s"
    app = FastAPI()
    app.include_router(create_source_refresh_router(authorized, handler))
    with TestClient(app) as client:
        assert client.post("/source/refresh/original-forms", json=body).json() == {"ok": True}
        assert client.post("/source/refresh/original-forms", json=body | {"supplier_evidence": {"trusted": True}}).status_code == 422
    assert len(called) == 1


def test_service_reuses_existing_inventory_preview_commit_with_private_receipt(monkeypatch):
    row = _source()
    proof = compact_fixture(monkeypatch, row)
    calls = []
    run = {"run_id": "00000000-0000-0000-0000-000000000001", "base_revision": 4,
           "generation": 1, "export_scope_id": "speed.all-tables.v1", "commit_idempotency_key": "commit"}
    class Store:
        async def begin(self, **kwargs):
            calls.append("begin")
            return run
        async def operate(self, **kwargs):
            calls.append(kwargs["action"])
    class Context:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        def cursor(self):
            return self
        async def execute(self, sql):
            assert sql == "set transaction isolation level repeatable read read only"
    class Repo:
        source_refresh = Store()
        _pool = SimpleNamespace(connection=lambda: Context())
        async def compare_source_inventory(self, body, **kwargs):
            calls.append("inventory")
            assert body.items == [] and kwargs["actor_session_id"] == "s"
            return SimpleNamespace(inventory_hash="a"*64)
        async def preview_source_delta(self, body, **kwargs):
            calls.append("preview")
            return SimpleNamespace(preview_hash="b"*64, source_conflicts=[])
        async def import_source(self, body, **kwargs):
            calls.append("commit")
            assert body.rows == [] and body.preview_hash == "b"*64
            receipt = kwargs["original_form_receipt"]
            changed = await refresh.admit_original_form_receipt(None, receipt, body=body,
                user=kwargs["user"], changes=SourceImportChanges([], [], 0))
            assert changed.changed_rows[0]["amount"] == "123.45"
            return SimpleNamespace(model_dump=lambda **kw: {"ok": True, "authoritative_readback": {
                "original_form_refresh": {"schema": source_state.SCHEMA, "before": proof, "after": proof}}})
    async def read(*args):
        return [deepcopy(row)]
    class Collector:
        def __init__(self, *, sink, capture_unit):
            self.unit = capture_unit
        async def __call__(self, claim):
            calls.append(self.unit)
    def binder(rows, groups):
        return [{"source_identity": ["speed_lark", "one"], "original_form": None,
                 "pending_binding_reasons": ["api_request_missing"]}]
    monkeypatch.setattr(refresh, "_read_sources", read)
    monkeypatch.setattr(refresh, "LarkNightlyCollector", Collector)
    monkeypatch.setattr(refresh, "bind_original_form_evidence", binder)
    result = asyncio.run(refresh.refresh_original_forms(Repo(), user=_user(), session_id="s",
        source_key="speed_lark", record_keys=[row["record_key"]], begin_key="x",
        impact=object(), operation_id="op", diagnostics_id="diag"))
    assert result["pending_binding"] == 1
    assert calls == ["begin", "flow:speed_1", "flow:speed_2", "flow:speed_3", "inventory", "preview", "commit"]


def test_payment_official_verifier_uses_requester_query_serial_and_minimal_projection(monkeypatch):
    from business_api import original_form_approval as approval
    code = "00000000-0000-0000-0000-000000000010"
    record = {"record_id": "recA", "fields": {"Request No.": "R1", "Confirm Total Amount": 10}}
    packets = {"key": {"unique_request_match": True, "record": deepcopy(record)}}
    calls = []
    class Transport:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def request(self, method, path, **kwargs):
            calls.append((method, path, kwargs))
            if "/bitable/" in path:
                return {"data": {"record": {"record_id": "recA", "fields": record["fields"] |
                    {"Requester": [{"id": "ou_private"}], "Submitted at": 100000}}}}
            if path.endswith("/query"):
                assert kwargs["body"]["user_id"] == "ou_private"
                return {"data": {"instance_list": [{"instance": {"serial_id": "R1", "code": code}}], "has_more": False}}
            return {"data": {"instance_code": code, "serial_number": "R1", "approval_code": "payment",
                "form": '[{"id":"widget17700109661140001","name":"Vendor Name","type":"input","value":"Supplier"},{"name":"Bank","value":"SECRET"}]'}}
    async def no_delay(_):
        pass
    monkeypatch.setattr(approval, "LarkReadTransport", Transport)
    monkeypatch.setattr(approval.asyncio, "sleep", no_delay)
    asyncio.run(approval.verify_payment_packets(packets))
    proof = packets["key"]
    assert proof["supplier_proof_status"] == "official_approval_verified"
    assert proof["supplier_evidence"]["serial_number"] == "R1"
    assert "SECRET" not in str(proof) and "ou_private" not in str(proof)
    assert len(calls) == 3


def test_payment_connect_controls_keep_uuid_values_and_ignore_nested_scalar_options():
    import json

    from business_api.native_approval_instances import payment_vendor_links

    linked = "00000000-0000-0000-0000-000000000011"
    form = [
        {"type": "fieldList", "value": [[{"type": "radioV2", "option": {"en_us": ["Street"]}}]]},
        {"type": "connect", "name": "Approved Vendor Info", "id": "widget17678306027200001",
         "value": [linked]},
    ]
    assert payment_vendor_links({"form": json.dumps(form)}) == (linked,)


def test_payment_permission_denial_aborts_instead_of_claiming_missing(monkeypatch):
    from business_api import original_form_approval as approval
    from costflow.integrations.lark_read_transport import LarkReadError
    class Denied:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def request(self, *args, **kwargs):
            raise LarkReadError("lark_read_document_or_scope_forbidden")
    async def no_delay(_):
        pass
    monkeypatch.setattr(approval, "LarkReadTransport", Denied)
    monkeypatch.setattr(approval.asyncio, "sleep", no_delay)
    packet = {"unique_request_match": True, "record": {"record_id": "recA", "fields": {"Request No.": "R1"}}}
    with pytest.raises(LarkReadError, match="forbidden"):
        asyncio.run(approval.verify_payment_packets({"key": packet}))
    assert "supplier_evidence" not in packet


def test_native_payment_projection_preserves_form_row_boundaries():
    from costflow.integrations.payment_original_source import native_payment_details
    template = "bd3715b7-879f-4014-b3cb-43d3eff9fdb5"
    def controls(project, code, amount):
        return [{"id":"widget17891538221160001","type":"radioV2","value":project},
                {"id":"widget17703206585190001","type":"radioV2","value":code},
                {"id":"widget17685074301300001","type":"amount","value":amount},
                {"id":"private","name":"Bank","value":"SECRET"}]
    rows = [controls("P1 | Oak","06-43-0020",0), controls("P1 | Oak","08-50-0030",5)]
    instance = {"approval_code":template, "form":[{"id":"widget17685074295810001","type":"fieldList","value":rows}]}
    result = native_payment_details(instance)
    assert [(r["project"],r["code"],r["amount"]) for r in result] == [
        ("P1 | Oak","06-43-0020",0), ("P1 | Oak","08-50-0030",5)]
    assert result[0]["source_item_id"] != result[1]["source_item_id"]
    assert "SECRET" not in str(result)


def test_native_speed_code_prefers_valid_detail_then_same_item_parent():
    from costflow.integrations.native_approval_source import native_source_values

    rows = [[{"name": "Amount", "value": 21},
             {"name": "Cost Code Level 3", "value": "NA"},
             {"name": "Cost Code Level 2", "value": "08-50-0000 Window"}],
            [{"name": "Amount", "value": 9},
             {"name": "Cost Code", "value": "NA"},
             {"name": "Hard Cost Cost Code", "value": "06-11-0010 Framing Labor"}],
            [{"name": "Amount", "value": 5}]]
    source = native_source_values({
        "approval_code": "ea761c59-6afc-4c28-80e0-ebbbcc799443",
        "instance_code": "00000000-0000-0000-0000-000000000123",
        "serial_number": "expense-test", "status": "APPROVED",
        "form": [{"name": "Confirm Total Amount", "value": 35, "ext": {"currency": "USD"}},
                 {"name": "Cost Code", "value": "01-74-0012 Final Cleaning"},
                 {"id": "lines", "name": "Payment Details", "type": "fieldList", "value": rows}],
    }, "tenant")
    assert [(d["amount"], d.get("code")) for d in source["raw_json"]["_original_form"]["native_details"]] == [
        (21, "08-50-0000 Window"), (9, "06-11-0010 Framing Labor"), (5, None)]


def test_native_window_counts_partial_reads_and_returns_provider_cursor(monkeypatch):
    from uuid import UUID

    from business_api import native_approval_instances as native
    from business_api.source_refresh_router import NativeApprovalPage

    template, first, second = [str(UUID(int=n)) for n in (1,2,3)]
    saved = []
    class Context:
        async def __aenter__(self):
            return self
        async def __aexit__(self,*args):
            pass
        def cursor(self):
            return self
        def connection(self):
            return self
    class Transport(Context):
        provider = SimpleNamespace(settings=SimpleNamespace(org_id="local",tenant_key="tenant"))
        async def request(self, method, path, *, params, body=None):
            if path.endswith("/instances/query"):
                assert method == "POST"
                assert params == {"page_size": 20, "page_token": "prior"}
                assert body == {"approval_code": template.upper(), "instance_start_time_from": "1",
                                "instance_start_time_to": "10", "with_revoked_instance": True}
                return {"data":{"instance_list":[{"instance":{"code":c}} for c in (first,first,second)],
                                "has_more":True,"page_token":"next"}}
            assert method == "GET"
            if path.endswith(second):
                raise native.LarkReadError("lark_read_document_or_scope_forbidden")
            return {"data":{"approval_code":template,"instance_code":first,"comment_list":["kept"],
                            "form":"[]","status":"APPROVED"}}
    async def save(_cur,**kwargs):
        saved.append(kwargs)
        return True
    async def check():
        pass
    monkeypatch.setattr(native,"LarkReadTransport",Transport)
    monkeypatch.setattr(native,"save_instance",save)
    result=asyncio.run(native.capture_page(SimpleNamespace(_pool=Context()),_user(),
        NativeApprovalPage(approval_code=template,start_time=1,end_time=10,page_token="prior"),check))
    assert result == {"listed":3,"distinct":2,"read":1,"changed":1,"failed":[
        {"instance_code":second,"reason":"lark_read_document_or_scope_forbidden"}],"has_more":True,"page_token":"next"}
    assert saved[0]["instance"]["comment_list"] == ["kept"] and saved[0]["tenant_key"] == "tenant"
