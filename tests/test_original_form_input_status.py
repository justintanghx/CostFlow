from copy import deepcopy

import pytest

from business_api.original_form_input_summary import (
    make_input_summary,
    progress_input_summary,
    receipt_input_summary,
)
from business_api.original_form_source_state import SCHEMA, progress_source_proof
from costflow.integrations.original_form_input_status import bind_original_form_input
from tests.test_source_flow_evidence import adapt, payment_source


def speed_source():
    return {"source_key": "speed_lark", "source_record_id": "stable", "record_key": "speed-key",
        "request_no": "R1", "amount": "100", "payee": "Keep recipient", "raw_json": {"_original_form": {
            "schema": "costflow.original-form.v1", "source_identity": ["speed_lark", "stable"],
            "source_id": "speed_1", "unique_request_match": True,
            "record": {"record_id": "rec1", "fields": {"Request No.": "R1", "Amount": 100,
                "Currency": ["USD"], "Project": "975 Berry Ave", "Payee's full name": "Contract Supplier"}}}}}


@pytest.mark.parametrize("kind", ["payment", "speed"])
@pytest.mark.parametrize("change,category", [("none", None), ("total", "source_total_changed"),
    ("missing", "binding"), ("identity", "binding"), ("invalid_total", "source_fields")])
def test_input_status_keeps_existing_binding_and_total_rules(kind, change, category):
    row = payment_source() if kind == "payment" else speed_source()
    packet = row["raw_json"]["_original_form"]
    if change in {"total", "invalid_total"}:
        packet["record"]["fields"]["Confirm Total Amount" if kind == "payment" else "Amount"] = (
            200 if change == "total" else "unreadable")
    elif change == "missing":
        row["raw_json"].pop("_original_form")
    elif change == "identity":
        packet["source_identity"][1] = "different"
    before = deepcopy(row)
    bound = bind_original_form_input(row)
    actual = adapt(row)
    assert bound.source_identity == actual.source_identity
    assert bound.total_minor == actual.total_minor == 10000
    assert bound.reasons == actual.reasons
    assert bound.input_categories == (() if category is None else (category,))
    assert row == before
    if change != "none":
        assert actual.details == () and bound.normalized_source == before
    summary = make_input_summary([row])
    assert summary["pending"] == int(category is not None)
    assert summary["counts"]["source_total_changed"] == int(change == "total")


def test_supplier_and_currency_are_separate_from_proven_total_change():
    payment = payment_source()
    payment["raw_json"]["_original_form"].pop("supplier_evidence")
    assert adapt(payment).ready  # Preserve the existing unresolved supplier semantics.
    assert bind_original_form_input(payment).input_categories == ("supplier",)
    speed = speed_source()
    speed["raw_json"]["_original_form"]["record"]["fields"]["Currency"] = ["CAD"]
    assert bind_original_form_input(speed).input_categories == ("currency",)
    assert bind_original_form_input(speed).reasons == adapt(speed).reasons
    assert make_input_summary([payment, speed])["counts"] == {
        "binding": 0, "source_total_changed": 0, "supplier": 1, "currency": 1, "source_fields": 0}


def state(*, status=True):
    proof = {"schema": SCHEMA, "revision": 1, "identity_hash": "identities", "row_count": 1, "input_hash": "content"}
    result = {"schema": SCHEMA, "run_id": "run", "record_keys": ["key"], "before": proof, "after": proof}
    if status:
        result["input_status"] = make_input_summary([payment_source()])
    return result


def test_legacy_receipt_is_unknown_and_replay_preserves_original_state():
    old = state(status=False)
    original = deepcopy(old)
    assert receipt_input_summary(old)["state"] == "unknown"
    assert receipt_input_summary(old)["unknown"] == 1
    result = {"business_changed": False, "revision": 1, "authoritative_readback": {"original_form_refresh": old}}
    progress = {"scope": {"source_proof": old["before"], "record_keys": ["key"]},
                "chunks": [{"run_id": "run", "record_keys": ["key"], "result": result}]}
    assert progress_source_proof(progress) == old["after"]
    assert progress_input_summary(progress)["state"] == "unknown"
    assert old == original and "input_status" not in old


@pytest.mark.parametrize("change", ["count", "bool", "schema", "category", "negative", "unreported_pending"])
def test_present_invalid_summary_is_not_treated_as_known_success(change):
    value = state()
    summary = value["input_status"]
    if change == "count":
        summary["checked"] = 2
    elif change == "bool":
        summary["pending"] = False
    elif change == "schema":
        summary["schema"] = "future-unrecognized-schema"
    elif change == "category":
        summary["counts"].pop("currency")
    elif change == "negative":
        summary["counts"]["binding"] = -1
    else:
        summary["pending"] = 1
    with pytest.raises(ValueError, match="original_form_input_summary_invalid"):
        receipt_input_summary(value)


@pytest.mark.parametrize("flag", ["original_form:payment_source_total_changed", "original_form:speed_source_total_changed"])
def test_amount_change_warning_repaints_cloud_and_legacy_without_editing_values(flag):
    import json

    from costflow import ui_colors
    from costflow.schema import Record
    from costflow.services.runtime_presentation import normalize_runtime_presentation_row
    from costflow.split_engine import SplitRow
    from costflow.views.presenter import _populate
    values = {"row_id": "leaf", "level": 0, "split_amount": 100, "warning_flags": json.dumps([flag]),
              "recognized_vendor_id": "", "recognized_vendor_state": "user"}
    before = deepcopy(values)
    structure, normalized = normalize_runtime_presentation_row("flow", row_key="leaf", raw=values, values=values)
    assert structure["cell_backgrounds"]["split_amount"] == ui_colors.WARN
    assert structure["tooltips"]["split_amount"]["message_key"] == "grid.tooltip.original_form.source_total_changed"
    assert normalized["split_amount"] == 100 and normalized["recognized_vendor_id"] == ""
    assert values == before
    rec = Record(1, 1, {"amount": "100", "payee": "Retained"}, {"amount": "100", "payee": "Retained"})
    row = SplitRow("leaf", 1, None, 0, 0, split_amount=100, warning_flags=[flag])
    shown = _populate(rec, row, None, None)
    assert shown.tooltips["split_amount"]["message_key"] == "grid.tooltip.original_form.source_total_changed"
    assert row.split_amount == 100 and rec.get("amount") == "100"
    row.warning_flags = ["original_form_evidence_missing"]
    after = _populate(rec, row, None, None)
    assert "split_amount" not in after.tooltips
    missing = {**values, "warning_flags": ["original_form_evidence_missing"]}
    after, _ = normalize_runtime_presentation_row("flow", row_key="leaf", raw=missing, values=missing)
    assert "split_amount" not in after["tooltips"]


def test_ramp_binding_does_not_depend_on_original_form_packet():
    row = {"source_key": "ramp", "source_record_id": "stable", "record_key": "key", "amount": "100",
           "raw_json": {}, "payee": "Retained", "desc_project": "975 Berry Ave"}
    bound = bind_original_form_input(row)
    assert not bound.reasons and not bound.input_categories and bound.normalized_source is row


@pytest.mark.parametrize("old", [False, True])
def test_server_lost_response_replays_exact_known_or_old_unknown_receipt(monkeypatch, old):
    import asyncio
    from types import SimpleNamespace

    from business_api import original_form_refresh as refresh
    from business_api.models import UserContext
    saved_state = state(status=not old)
    result = {"original_form_record_keys": ["key"], "authoritative_readback": {"original_form_refresh": saved_state}}
    original = deepcopy(result)
    class Store:
        async def begin(self, **kwargs):
            return {"status": "succeeded", "run_id": "run", "commit_idempotency_key": "key"}
    class Repo:
        source_refresh = Store()
        async def source_delta_result(self, request, **kwargs):
            assert request.idempotency_key == "key"
            return SimpleNamespace(original_form_record_keys=["key"], model_dump=lambda **kw: deepcopy(result))
    def forbidden(*args, **kwargs):
        raise AssertionError("Replay must not fetch current forms or manufacture a fresh summary")
    monkeypatch.setattr(refresh, "LarkNightlyCollector", forbidden)
    for _ in range(2):
        replay = asyncio.run(refresh.refresh_original_forms(Repo(), user=UserContext(user_id="u", role="super_admin"),
            session_id="real-session", source_key="speed_lark", record_keys=["key"], begin_key="same-begin",
            impact=None, operation_id="operation", diagnostics_id="diag"))
        assert replay["replayed"] and replay["result"] == original
        summary = receipt_input_summary(replay["result"]["authoritative_readback"]["original_form_refresh"])
        assert summary["state"] == ("unknown" if old else "ready")
    assert result == original


@pytest.mark.parametrize("packed", [False, True])
def test_proven_total_diagnostic_survives_manual_merge_without_changing_manual_cost(packed, monkeypatch):
    from business_api.flow_leaf_projection import (
        _manual_projection_rows,
        _merge_manual_leaf,
        _pack_manual_projection_rows,
    )
    from tests.test_contract_projection_protection import leaf
    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "1")
    source = speed_source()
    source["raw_json"]["_original_form"]["record"]["fields"]["Amount"] = 200
    original = deepcopy(source)
    source["_source_total_changed"] = bind_original_form_input(source).reasons[0]
    raw = {"row_id": "1-L1", "record_id": 1, "level": 1, "sort_order": 1, "split_amount": 100,
           "recognized_project_id": "S0047", "recognized_cost_code": "", "recognized_cost_code_state": "user",
           "warning_flags": ["kept_note"], "is_user_modified": 1,
           "contract_override_ids_json": "[]", "contract_override_raw_json": "{}"}
    selected = _pack_manual_projection_rows([raw])[0] if packed else raw
    manual = _manual_projection_rows(source, record_id=1, manual_rows=[selected], output_revision=2)[0]
    result = _merge_manual_leaf(leaf(split_amount=200), manual)
    assert result.split_amount == 100 and result.attribution_locked
    assert result.recognized_cost_code == "" and not result.contract_allocation
    assert "original_form:speed_source_total_changed" in result.warning_flags
    assert "kept_note" in result.warning_flags
    assert source["amount"] == original["amount"] and source["raw_json"] == original["raw_json"]
    # Revalidation clears only this derived diagnosis, never the stored manual facts.
    source["_source_total_changed"] = ""
    raw["warning_flags"] = list(result.warning_flags)
    selected = _pack_manual_projection_rows([raw])[0] if packed else raw
    cleared = _manual_projection_rows(source, record_id=1, manual_rows=[selected], output_revision=3)[0]
    assert "original_form:speed_source_total_changed" not in cleared.warning_flags
    assert "kept_note" in cleared.warning_flags and cleared.split_amount == 100


def test_empty_ledger_api_engine_uses_actual_project_uids_for_original_form():
    from business_api.flow_leaf_projection import _projection_engine_from_rows, _record_from_source
    source = speed_source()
    packet = source["raw_json"]["_original_form"]
    packet["source_id"] = "speed_3"
    packet["record"]["fields"] = {"Request No.": "R1", "Confirm Total Amount": 100, "Currency": ["USD"],
        "Payment Details": "Payment Details1|Payment Details2", "Payment Details-Amount": "30|70",
        "Project Name": "975 Berry Ave|976 Berry Ave", "Vendor Name": "Supplier",
        "Payment Details-Hard Cost Cost Code": "06-11-0030|06-11-0030",
        "Payment Details-Reason for payment": "Framing first|Framing second"}
    engine, _ = _projection_engine_from_rows(project_rows=[
        {"project_id": "S0047", "project_name": "975 Berry Ave"},
        {"project_id": "S0048", "project_name": "976 Berry Ave"}],
        cost_code_rows=[{"code": "06-11-0030", "description": "Framing", "level": 3, "sort_index": 0}],
        vendor_rows=[], contract_rows=[])
    assert not engine.contract_index.source_mode
    assert all(key.startswith("__NAME_AUTHORITY") for key in engine.project_index.by_id)
    rows = engine.auto_split(_record_from_source(source))
    leaves = [row for row in rows if row.contract_allocation]
    assert [(row.recognized_project_id, row.split_amount) for row in leaves] == [("S0047", 30), ("S0048", 70)]
    assert all(row.contract_allocation["project_id"] == row.recognized_project_id and not row.contract_allocation["contract_id"] for row in leaves)
    assert source["amount"] == "100" and source["payee"] == "Keep recipient"


@pytest.mark.parametrize(("group_name", "payee_group"), [
    ("Details", "Payee's info (First payment, must offer the  info)"),
    ("明细", "Payee's info (First payment, must offer the  info)"),
    ("Details", "Payee's info (Only for New Vendors)"),
])
def test_native_legacy_speed_descriptive_rows_share_one_actual_amount(group_name, payee_group):
    from costflow.integrations.native_approval_source import native_source_values

    instance = {
        "approval_code": "ea761c59-6afc-4c28-80e0-ebbbcc799443",
        "instance_code": "00000000-0000-0000-0000-000000000001",
        "serial_number": "S1",
        "status": "APPROVED",
        "form": [
            {"name": "Amount(Please enter)", "id": "total", "type": "number", "value": 0},
            {"name": "Currency", "value": ["USD"]},
            {"name": "Project (Street #+Street Name Only)", "value": "Example Lot 2"},
            {"name": "Payee's full name", "value": "Sample Vendor"},
            {"name": payee_group, "type": "fieldList",
             "value": [[{"name": "Type", "value": "Bank"}, {"name": "Number", "value": "999"}]]},
            {"name": group_name, "type": "fieldList", "value": [
                [{"name": "Type", "value": "Labor"}, {"name": "Breakdown/Detail", "value": "First"}],
                [{"name": "Memo", "value": "Second"}],
            ]},
        ],
    }
    row = native_source_values(instance, "tenant")
    result = bind_original_form_input(row)
    assert row["payee"] == result.contract_supplier == "Sample Vendor"
    assert result.native_instance and result.total_minor == 0
    assert result.structured_details == [{
        "source_item_id": "total", "amount": 0, "project": "Example Lot 2",
        "work_description": "First\nSecond",
    }]


def test_native_speed_rehydrates_only_same_schedule_and_preserves_trade():
    from copy import deepcopy

    from costflow.integrations.native_approval_source import (
        native_source_values,
        verified_detail_evidence,
    )

    instance = {
        "approval_code": "ea761c59-6afc-4c28-80e0-ebbbcc799443",
        "instance_code": "00000000-0000-0000-0000-000000000002",
        "serial_number": "T1", "status": "APPROVED",
        "form": [{"name": "Amount", "id": "total", "type": "number", "value": 200},
                 {"name": "Currency", "value": ["USD"]},
                 {"name": "Type", "type": "radioV2", "value": "Framing"},
                 {"name": "Details", "type": "fieldList", "value": [
                     [{"name": "Type", "type": "radioV2", "value": "Labor"}]]}],
    }
    packet = native_source_values(instance, "tenant")["raw_json"]["_original_form"]
    old = deepcopy(packet)
    old["native_details"][0].pop("expense_types")
    assert verified_detail_evidence(old, instance)["total"]["expense_types"] == ["Framing", "Labor"]
    assert verified_detail_evidence(old, dict(instance, serial_number="T2")) == {}
    old["native_details"][0]["amount"] = 100
    assert verified_detail_evidence(old, instance) == {}


def test_native_historical_payment_keeps_declined_face_amount_and_currency_state():
    from costflow.integrations.native_approval_source import native_source_values

    instance = {
        "approval_code": "bd3715b7-879f-4014-b3cb-43d3eff9fdb5",
        "instance_code": "00000000-0000-0000-0000-000000000002",
        "serial_number": "P1",
        "status": "REJECTED",
        "form": [{"name": "Payment Details", "id": "lines", "type": "fieldList", "value": [
            [{"name": "Amount", "type": "number", "value": 10}],
            [{"name": "Amount", "type": "number", "value": 20}],
        ]}],
    }
    row = native_source_values(instance, "tenant")
    assert row["amount"] == "30.00" and row["status"] == "Rejected"
    assert row["raw_json"]["_original_form"]["currency"] == ""
    bound = bind_original_form_input(row)
    assert bound.native_instance and [item["amount"] for item in bound.structured_details] == [10, 20]
    assert bind_original_form_input({**row, "status": "Approved"}).reasons
    instance["status"] = "APPROVED"
    with pytest.raises(ValueError, match="native_approval_currency_requires_review"):
        native_source_values(instance, "tenant")
    instance["form"].append({"name": "Currency", "value": ["EUR"]})
    with pytest.raises(ValueError, match="native_approval_currency_requires_review"):
        native_source_values(instance, "tenant")


def test_confirmed_native_currency_is_bound_to_one_amount_and_one_original():
    from costflow.integrations.native_approval_source import native_source_values

    template = "ea761c59-6afc-4c28-80e0-ebbbcc799443"
    code = "00000000-0000-0000-0000-000000000004"
    instance = dict(approval_code=template, instance_code=code, serial_number="S1", status="APPROVED", form=[
        {"name": "Confirm Total Amount", "value": 37, "ext": {"currency": "CNY"}},
        {"name": "Project Name", "value": "21 Garden Way"},
        {"name": "Cost Code", "value": "06-11-0010 Framing Labor"},
        {"type": "fieldList", "id": "test", "name": "Payment Details", "value": [
            [{"name": "Amount", "value": 37}]]},
    ])
    decision = dict(tenant_key="tenant", approval_code=template, instance_code=code,
                    request_no="S1", observed_currency="CNY", total_minor=3700)
    for proof in (None, *({**decision, k: "different"} for k in decision)):
        with pytest.raises(ValueError, match="native_approval_currency_requires_review"):
            native_source_values(instance, "tenant", usd_confirmation=proof)
    row = native_source_values(instance, "tenant", usd_confirmation=decision)
    packet = row["raw_json"]["_original_form"]
    assert packet["currency"] == "USD" and packet["usd_confirmation"] == decision
    assert instance["form"][0]["ext"]["currency"] == "CNY"
    assert row["amount"] == "37.00" and row["desc_project"] == "21 Garden Way"
    assert row["desc_cost_code"] == "06-11-0010 Framing Labor"
    assert native_source_values(instance, "tenant", row, usd_confirmation=decision) == row

    choices = ["USD", "CNY"]
    instance["form"].append({"name": "Currency", "value": choices})
    multi = {**decision, "observed_currency": ["CNY", "USD"]}
    for proof in (None, decision, {**multi, "total_minor": 3701}, {**multi, "instance_code": "other"}):
        with pytest.raises(ValueError, match="native_approval_currency_requires_review"):
            native_source_values(instance, "tenant", usd_confirmation=proof)
    confirmed = native_source_values(instance, "tenant", usd_confirmation=multi)
    assert confirmed["amount"] == "37.00"
    assert confirmed["raw_json"]["_original_form"]["usd_confirmation"] == multi
    assert instance["form"][-1]["value"] == ["USD", "CNY"]
    choices.reverse()
    assert native_source_values(instance, "tenant", usd_confirmation=multi)["amount"] == "37.00"
    choices.append("EUR")
    with pytest.raises(ValueError, match="native_approval_currency_requires_review"):
        native_source_values(instance, "tenant", usd_confirmation=multi)


def test_historical_payment_usd_rows_preserve_amount_without_payee_details():
    from costflow.integrations.native_approval_source import native_source_values

    rows = [[{"id": "widget16413479611470001", "name": "Amount(USD)", "type": "number", "value": v}]
            for v in (0, 123)]
    instance = {"approval_code": "bd3715b7-879f-4014-b3cb-43d3eff9fdb5",
                "instance_code": "00000000-0000-0000-0000-000000000002", "serial_number": "P2",
                "status": "REJECTED", "form": [
                    {"name": "Project", "type": "input", "value": "123 Sample"},
                    {"id": "widget16794530484870001", "type": "fieldList", "name": "Payment Details", "value": rows},
                    {"name": "Payee Details", "type": "fieldList",
                     "value": [[{"type": "textarea", "name": "Wire Instruction", "value": "private"}]]}]}
    result = native_source_values(instance, "tenant")
    packet = result["raw_json"]["_original_form"]
    assert result["status"] == "Rejected" and result["amount"] == "123.00" and packet["currency"] == "USD"
    assert [(x["project"], x["amount"]) for x in packet["native_details"]] == [("123 Sample", 0), ("123 Sample", 123)]
    assert "private" not in str(packet)
    instance["form"].append({"name": "Currency", "value": "EUR"})
    with pytest.raises(ValueError, match="currency_requires_review"):
        native_source_values(instance, "tenant")


def test_historical_payment_bare_amount_keeps_rejected_value_without_claiming_usd():
    from costflow.integrations.native_approval_source import native_source_values

    amount = {"id": "widget16413479611470001", "name": "Amount", "type": "number", "value": 10000}
    group = {"id": "widget16794530484870001", "name": "Payment Details", "type": "fieldList", "value": [[amount]]}
    instance = {"approval_code": "bd3715b7-879f-4014-b3cb-43d3eff9fdb5",
                "instance_code": "00000000-0000-0000-0000-000000000003", "serial_number": "P3",
                "form": [group], "status": "REJECTED"}
    result = native_source_values(instance, "tenant")
    packet = result["raw_json"]["_original_form"]
    assert (result["status"], result["amount"], packet["currency"]) == ("Rejected", "10000.00", "")
    assert [line["amount"] for line in packet["native_details"]] == [10000]
    instance["status"] = "APPROVED"
    with pytest.raises(ValueError, match="currency_requires_review"):
        native_source_values(instance, "tenant")


def test_site_workbooks_require_balanced_prices_and_ignore_hidden_sheets():
    from io import BytesIO

    from openpyxl import Workbook

    from costflow.integrations.approval_site_schedule import _read_schedule

    book = Workbook()
    for page in (book.active, book.create_sheet()):
        page.append(["Job Address", "Invoice Amount"])
        page.append(["100 Sample St", 1.25])
        page.append(["200 Other Ave", 3.15])
        page.append(["Total", 4.40])
    book.worksheets[1].sheet_state = "hidden"
    buf = BytesIO()
    book.save(buf)
    assert _read_schedule(buf.getvalue(), 440)["rows"] == [("100 Sample St", 125), ("200 Other Ave", 315)]
    assert _read_schedule(buf.getvalue(), 315) is None


def test_large_site_workbook_reads_all_sheets_but_skips_photos_and_rejects_changed_ranges():
    import asyncio
    import io
    import zipfile

    import httpx
    from openpyxl import Workbook

    from costflow.integrations.approval_site_schedule import read_site_schedule

    url = "https://lf16-approval-file-sign.larksuitecdn.com/f/doc?x-expires=10000&x-signature=a"
    form = [{"type": "attachmentV2", "id": "docs", "ext": "sites.xlsx", "value": [url]}]
    book = Workbook()
    book.active.append(["Job Address", "Invoice Amount"])
    book.active.append(["100 Sample St", 1.25])
    book.active.append(["200 Other Ave", 3.15])
    book.active.append(["Total", 4.40])
    data = io.BytesIO()
    book.save(data)
    with zipfile.ZipFile(data, "a") as archive:
        archive.writestr("xl/media/photo.jpeg", b"x" * 2**21)
        archive.writestr("xl/worksheets/extra.xml", b" " * 100000 + b"<unused/>")
    raw = data.getvalue()

    async def check(mode):
        served = []

        def serve(request):
            first, last = map(int, request.headers["range"][6:].split("-"))
            piece = raw[first:last + 1]
            tag = '"second"' if served and mode == "changed" else '"first"'
            if served and mode == "truncated":
                piece = piece[:-1]
            served.append(len(piece))
            return httpx.Response(206, content=piece, headers={
                "ETag": tag, "Content-Range": f"bytes {first}-{last}/{len(raw)}"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            result = await read_site_schedule(client, form, 440)
        assert sum(served) < len(raw) // 4
        return result

    result = asyncio.run(check("stable"))
    assert result["rows"] == [("100 Sample St", 125), ("200 Other Ave", 315)]
    assert "table_archive_sha256" in result and "sha256" not in result
    assert asyncio.run(check("changed")) is None
    assert asyncio.run(check("truncated")) is None


def test_hourly_pdf_uses_site_column_and_verified_worker_subtotal():
    import pymupdf

    from costflow.integrations.approval_site_schedule import _pdf_schedule

    with pymupdf.open() as doc:
        page = doc.new_page()
        for i, values in enumerate((
                ["Date", "Employee Name:", "Schedule", "Project Address:", "Project Name:", "Total Hour(s)"],
                ["2025/01/02", "Worker", "Work", "105 Sample", "Framing", "4"],
                ["2025/01/03", "Worker", "Work", "302 Other", "Flooring", "8"],
                ["", "", "", "", "Total Hours", "12"],
                ["", "", "", "Pay Rate", "$30", "$360"],
        )):
            for column, value in enumerate(values):
                page.insert_text((20 + column * 90, 20 + i * 12), value, fontsize=8)
        raw = doc.tobytes()
    assert _pdf_schedule(raw, 36000) == {"basis": "attachment_prices",
        "rows": [("105 Sample", 12000), ("302 Other", 24000)], "hourly_trades": ["Framing", "Flooring"]}
    assert _pdf_schedule(raw, 35000) is None


def test_payment_recipient_and_attachment_are_stable_across_api_signatures():
    from costflow.integrations.native_approval_source import native_source_values
    from costflow.integrations.native_attachments import approval_link

    file = {"type": "attachmentV2", "id": "docs", "ext": "receipt.pdf"}
    url = "https://lf16-approval-file-sign.larksuitecdn.com/f/doc?x-expires=10000&x-signature="
    file["value"] = [url + "a#/obj/obj.pdf"]
    instance = {
        "approval_code": "bd3715b7-879f-4014-b3cb-43d3eff9fdb5",
        "instance_code": "00000000-0000-0000-0000-000000000002", "serial_number": "P2",
        "status": "APPROVED", "form": [
            {"name": "Project", "type": "input", "value": "123 Sample"},
            {"name": "Payment Company", "type": "input", "value": "Payer"},
            {"name": "Vendor", "type": "input", "value": "VEN0209 Example Construction"},
            {"name": "Payee Name", "type": "input", "value": "Payee"},
            {"id": "widget16794530484870001", "type": "fieldList", "name": "Payment Details",
             "value": [[{"id": "widget16413479611470001", "name": "Amount(USD)", "type": "number", "value": 125}]]},
            file]}
    first = native_source_values(instance, "tenant")
    assert first["url"] == approval_link(instance["instance_code"])
    assert (first["payer"], first["payee"], first["attachment_count"]) == ("Payer", "Payee", "1")
    assert first["raw_json"]["_original_form"]["contract_supplier"] == "Example Construction"
    assert "x-signature" not in str(first)
    file["value"] = [url + "b"]
    assert native_source_values(instance, "tenant", first) == first
    protected = native_source_values(instance, "tenant", dict(first, payee="Existing", url="https://example.org/preview"))
    assert protected["payee"] == "Existing" and protected["url"] == "https://example.org/preview"
    file["value"] = [url.replace(".com/", ".com.example.test/") + "c"]
    assert not native_source_values(instance, "tenant").get("url")
    file["value"] = []
    refreshed = native_source_values(instance, "tenant", first)
    assert not refreshed["url"] and not refreshed["attachment_count"]


def test_reuse_bound_schedule_on_signature_rotation_but_reread_changed_price(monkeypatch):
    import asyncio

    from costflow.integrations import approval_site_schedule as schedules
    from costflow.integrations.native_approval_source import native_source_values

    prefix = "https://lf16-approval-file-sign.larksuitecdn.com/f/doc?x-expires=10000&x-signature="
    price = {"id": "widget16413479611470001", "name": "Amount(USD)", "type": "number", "value": 125}
    file = {"type": "attachmentV2", "id": "docs", "ext": "sites.pdf", "value": [prefix + "a"]}
    instance = {
        "approval_code": "bd3715b7-879f-4014-b3cb-43d3eff9fdb5",
        "instance_code": "00000000-0000-0000-0000-000000000002", "serial_number": "P2",
        "status": "APPROVED", "form": [
            {"name": "Project", "type": "input", "value": "Multiple Projects"},
            {"id": "widget16794530484870001", "type": "fieldList", "name": "Payment Details", "value": [[price]]},
            file]}
    schedule = {"basis": "attachment_prices", "prices": [4000, 8500]}
    stored = native_source_values(instance, "tenant", site_schedule=schedule)["raw_json"]["_original_form"]
    reads = []

    async def previous():
        return stored

    async def read(_client, _form, amount, _work):
        reads.append(amount)

    monkeypatch.setattr(schedules, "read_site_schedule", read)
    file["value"] = [prefix + "b"]
    assert asyncio.run(schedules.instance_site_schedule(instance, "tenant", previous=previous)) == schedule
    assert not reads
    price["value"] = 130
    assert not asyncio.run(schedules.instance_site_schedule(instance, "tenant", previous=previous))
    assert reads == [13000]


def test_payment_preserves_earlier_project_input_on_each_expense_line():
    from costflow.integrations.payment_original_source import native_payment_details

    def row(name, amount):
        return [{"id": "widget17613514268730001", "name": "Project", "type": "input", "value": name},
                {"id": "widget17674122606190001", "name": "Amount", "type": "amount", "value": amount},
                {"id": "widget17677591611150001", "name": "COA with ID", "type": "radioV2", "value": "Other"}]

    rows = [row("A Lot 3", 10), row("B", 20)]
    instance = {"approval_code": "bd3715b7-879f-4014-b3cb-43d3eff9fdb5", "form": [
        {"id": "widget17674121858430001", "name": "Payment Details (Project Expense - Holding Cost)",
         "type": "fieldList", "value": rows}]}
    details = native_payment_details(instance)
    assert [(v["project"], v["amount"]) for v in details] == [("A Lot 3", 10), ("B", 20)]
    assert all("code" not in v for v in details)
    rows[0].append({"id": "widget17891537419350001", "name": "Project", "type": "radioV2", "value": "C"})
    with pytest.raises(ValueError, match="control_invalid"):
        native_payment_details(instance)


def test_refund_picker_replays_by_native_row_and_amount():
    from costflow.integrations.payment_original_source import (
        missing_refund_projects,
        native_payment_details,
    )

    def item(title, value):
        return [{"id": "widget17891538470280001", "name": "Project ID and Name", "type": "radioV2", "value": title},
                {"id": "widget17849131551240001", "name": "Refund Amount", "type": "amount", "value": value}]

    form = [{"id": "widget17849130294380001", "type": "fieldList",
             "value": [item("P01 | 101 Oak Dr", 42), item("P02 | 102 Pine Rd", 20)]}]
    approval = "bd3715b7-879f-4014-b3cb-43d3eff9fdb5"
    fresh = native_payment_details({"approval_code": approval, "form": form})
    assert [(row["project"], row["amount"]) for row in fresh] == [("P01 | 101 Oak Dr", 42), ("P02 | 102 Pine Rd", 20)]
    saved = [{k: v for k, v in row.items() if k != "project"} for row in fresh]
    packet = {"approval_code": approval, "native_details": saved}
    assert missing_refund_projects(packet, form) == {r["source_item_id"]: r["project"] for r in fresh}
    saved[0]["project"] = "preserved"
    assert missing_refund_projects(packet, form) == {fresh[1]["source_item_id"]: "P02 | 102 Pine Rd"}
    form[0]["value"].reverse()
    assert missing_refund_projects(packet, form) == {}
