import asyncio
import hashlib
import json
import sys
from dataclasses import asdict
from decimal import Decimal
from io import BytesIO

import pytest

from business_api.file_imports import _apply_rows, parse_import_file
from business_api.models import UserContext
from business_api.source_contract_import import PROTOCOL, TARGET, prepare_packets
from costflow.integrations.sfh_contract_mapping import SFH_BINDINGS


def test_digest_streams_exact_canonical_bytes_without_changing_input(monkeypatch):
    import business_api.source_contract_import as module

    shared = [None, True, False, 0, -1, -0.0, 1.5, 2**62]
    value = {"unicode": "汉字😀\n", "nested": {"z": shared, "a": (shared, "é")}}
    before = repr(value)
    canonical = json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()
    real_sha = hashlib.sha256
    chunks = []

    class RecordingDigest:
        def __init__(self):
            self.result = real_sha()

        def update(self, chunk):
            chunks.append(chunk)
            self.result.update(chunk)

        def hexdigest(self):
            return self.result.hexdigest()

    monkeypatch.setattr(module.hashlib, "sha256", RecordingDigest)
    assert module.digest(value) == real_sha(canonical).hexdigest()
    assert len(chunks) > 1 and b"".join(chunks) == canonical
    assert repr(value) == before
    assert type(value["nested"]["a"]) is tuple
    assert value["nested"]["a"][0] is shared


@pytest.mark.parametrize(
    "case",
    [
        "bigint", "numeric_key", "deep", "cycle", "nan", "invalid_key",
        "surrogate", "surrogate_first", "unsupported_first",
    ],
)
def test_digest_native_fallback_preserves_acceptance_and_errors(monkeypatch, case):
    import business_api.source_contract_import as module

    values = {
        "bigint": {"value": 1 << 100},
        "numeric_key": {1: "allowed"},
        "nan": {"value": float("nan")},
        "invalid_key": {(): "invalid"},
        "surrogate": {"value": "\ud800"},
        "surrogate_first": {"a": "\ud800", "z": Decimal("1")},
        "unsupported_first": {"a": Decimal("1"), "z": "\ud800"},
    }
    if case == "deep":
        value = None
        for _ in range(1200):
            value = [value]
    elif case == "cycle":
        value = []
        value.append(value)
    else:
        value = values[case]

    def forbidden(_):
        raise AssertionError("Non-plain input must retain the native JSON path")

    monkeypatch.setattr(module, "_digest_chunks", forbidden)
    assert not module._digest_safe_shape(value)
    try:
        canonical = json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
    except (TypeError, ValueError, RecursionError) as original:
        with pytest.raises(type(original)) as actual:
            module.digest(value)
        assert str(actual.value) == str(original)
        if isinstance(original, UnicodeEncodeError):
            assert (actual.value.start, actual.value.end, actual.value.reason) == (
                original.start, original.end, original.reason
            )
    else:
        assert module.digest(value) == hashlib.sha256(canonical).hexdigest()


def test_digest_shape_check_does_not_invoke_subclass_callbacks():
    import business_api.source_contract_import as module

    callbacks = []

    class Mapping(dict):
        def items(self):
            callbacks.append("items")
            return super().items()

    value = Mapping(a=[1, 2])
    canonical = json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()
    expected_callbacks = callbacks[:]
    callbacks.clear()
    assert not module._digest_safe_shape(value)
    assert not callbacks
    assert module.digest(value) == hashlib.sha256(canonical).hexdigest()
    assert callbacks == expected_callbacks


@pytest.mark.parametrize("error_type", [RecursionError, MemoryError])
def test_digest_only_falls_back_for_streaming_recursion(monkeypatch, error_type):
    import business_api.source_contract_import as module

    value = {"a": [1, 2]}
    expected = hashlib.sha256(b'{"a":[1,2]}').hexdigest()
    error = error_type("stream resource boundary")

    def failed_chunks(_):
        yield b"{"
        raise error

    monkeypatch.setattr(module, "_digest_chunks", failed_chunks)
    if error_type is RecursionError:
        assert module.digest(value) == expected
    else:
        with pytest.raises(MemoryError) as actual:
            module.digest(value)
        assert actual.value is error


def test_rebuild_and_reset_naturally_bind_the_product_digest():
    import business_api.contract_reset_plan as reset
    import business_api.source_contract_import as source
    import business_api.source_contract_rebuild as rebuild

    assert rebuild.digest is reset.digest is source.digest
    for function in (
        source.prepare_source_contract_import, source.apply_source_contract_rows,
        rebuild.ledger_snapshot_hash, rebuild.replacement_id,
        rebuild.begin_replacement, rebuild.finish_replacement,
        reset.build_reset_plan, reset.validate_reset_plan,
    ):
        assert function.__globals__["digest"] is source.digest


def manifest():
    schema = [
        {
            "field_id": f.field_id,
            "field_name": f.role,
            "type": f.field_type,
            "property": {"currency_code": "USD"} if f.field_type == 2 else {},
        }
        for f in SFH_BINDINGS
    ]
    record = {
        "record_id": "recOne",
        "fields": {
            "scope": ["Framing"],
            "method": "Subcontractor",
            "codes": "06-11-0030 | Framing Subcontractor",
            "final": 100,
            "bid": 200,
            "vendor": "Supplier",
            "project": "975 Berry Ave",
            "date": 1704067200000,
            "awarded": True,
            "change_order": False,
        },
    }
    return {
        "schema": PROTOCOL,
        "capture": {
            "schema": schema,
            "records": [record],
            "capture": {
                "target": asdict(TARGET),
                "unique_count": 1,
                "provider_total": 1,
                "duplicate_count": 0,
                "state": "captured",
                "pages": [{"page": 1, "records": 1}],
            },
        },
    }


def parse(data=None):
    return parse_import_file(
        import_type="contract_ledger",
        filename="source.json",
        stream=BytesIO(json.dumps(data or manifest()).encode()),
    )


PROJECTS = [
    {
        "project_id": "S0047",
        "project_number": "S0047",
        "project_name": "975 Berry Ave",
        "raw_json": {},
    }
]
VENDORS = [
    {
        "vendor_id": "V1",
        "vendor_number": "V1",
        "vendor_name": "Supplier",
        "recognition_aliases": "",
        "is_supplemental": False,
    }
]
CODES = [{"code": "06-11-0030", "description": "Framing", "level": 3, "sort_index": 0}]


def test_source_mapping_releases_read_transaction_before_cpu_work(monkeypatch):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    import business_api.source_contract_import as module

    active = []

    class Cur:
        async def execute(self, query):
            assert query == "set transaction isolation level repeatable read read only"

    class Conn:
        @asynccontextmanager
        async def cursor(self):
            yield Cur()

    class Pool:
        @asynccontextmanager
        async def connection(self):
            active.append(True)
            try:
                yield Conn()
            finally:
                active.pop()

    async def masters(cur):
        assert active
        return {"projects": PROJECTS, "vendors": VENDORS, "codes": CODES}

    original = module.prepare_packets

    def prepare(*args, **kwargs):
        assert not active, "Expensive mapping must not own a transaction or writer fence"
        return original(*args, **kwargs)

    monkeypatch.setattr(module, "_mapping_masters", masters)
    monkeypatch.setattr(module, "prepare_packets", prepare)
    parsed = parse()
    prepared = asyncio.run(module.prepare_source_contract_import(SimpleNamespace(_pool=Pool()), parsed))
    assert prepared.source_hash == parsed.source_metadata["source_hash"]
    assert prepared.packets[0]["source_contract"]["total_minor"] == 10000


@pytest.mark.parametrize("drift", ["masters", "source", "packets"])
def test_prepared_contract_import_rejects_drift_before_any_write(monkeypatch, drift):
    from copy import deepcopy

    import business_api.dependency_scopes as scopes
    import business_api.source_contract_import as module

    parsed = parse()
    masters = {"projects": deepcopy(PROJECTS), "vendors": deepcopy(VENDORS), "codes": deepcopy(CODES)}
    packets = prepare_packets(parsed.rows, parsed.source_metadata["schema"], **masters)
    prepared = module.PreparedSourceContracts(module.digest(parsed.rows), module.digest(parsed.source_metadata["schema"]),
        module.digest(masters), module.digest(packets), packets)
    if drift == "masters":
        masters["projects"][0]["project_name"] = "A newer manual project name"
    elif drift == "source":
        parsed.rows[0]["fields"]["final"] = 90
    else:
        packets[0]["source_contract"]["total_minor"] = 9000

    async def current(_):
        return masters

    async def guard(*args, **kwargs):
        pass

    monkeypatch.setattr(module, "_mapping_masters", current)
    monkeypatch.setattr(scopes, "lock_global_scope", guard)
    cur = Cursor()
    with pytest.raises(ValueError, match="preparation_changed"):
        asyncio.run(module.apply_source_contract_rows(cur, parsed,
            user=UserContext(user_id="actor", role="admin"), changed_rows=[], prepared=prepared))
    assert cur.writes == 0


def test_actual_json_import_parser_and_shared_mapper_keep_source_uuid():
    parsed = parse()
    assert parsed.source_kind == "verified_lark_contract_capture"
    packets = prepare_packets(
        parsed.rows,
        parsed.source_metadata["schema"],
        projects=PROJECTS,
        vendors=VENDORS,
        codes=CODES,
    )
    assert not packets[0]["pending_reasons"]
    assert packets[0]["source_contract"]["details"][0]["amount_minor"] == 10000
    changed = manifest()
    changed["capture"]["records"][0]["fields"].update(date=1704153600000, awarded=False)
    other = parse(changed)
    packets2 = prepare_packets(
        other.rows, other.source_metadata["schema"], projects=PROJECTS, vendors=VENDORS, codes=CODES
    )
    assert (
        packets2[0]["source_contract"]["contract_id"]
        == packets[0]["source_contract"]["contract_id"]
    )
    assert "not_awarded" in packets2[0]["pending_reasons"]


@pytest.mark.parametrize("change", ["duplicate", "missing_page", "wrong_target", "wrong_currency"])
def test_parser_refuses_incomplete_or_changed_source(change):
    data = manifest()
    if change == "duplicate":
        data["capture"]["records"] *= 2
    elif change == "missing_page":
        data["capture"]["capture"]["pages"] = []
    elif change == "wrong_target":
        data["capture"]["capture"]["target"]["table_id"] = "other"
    else:
        next(f for f in data["capture"]["schema"] if f["field_id"] == "fld73ZYkks")["property"][
            "currency_code"
        ] = "CNY"
    with pytest.raises(ValueError):
        parse(data)


class Cursor:
    def __init__(self):
        self.heads = {}
        self.lines = {}
        self.result = []
        self.writes = 0

    async def execute(self, sql, params=()):
        sql = sql if isinstance(sql, str) else sql.as_string()
        self.result = []
        if sql.startswith("select * from cloud_contract_ledger where id="):
            self.result = [row for key, row in self.heads.items() if key in params[0]]
        elif sql.startswith("select id,org_id,contract_id"):
            self.result = [
                {"id": key, "org_id": "local", "contract_id": row["contract_id"]}
                for key, row in self.lines.items()
                if key in params[0]
            ]
        elif sql.startswith("select id,contract_id,project_id,scope_cost_code,split_amount"):
            self.result = [row for row in self.lines.values() if row["contract_id"] in params[1]]
        elif sql.startswith(("select entity_id,payload", "select row_key from cloud_custom_cell_values",
                            "select distinct choice.contract_id")):
            pass
        elif sql.startswith('insert into "cloud_contract_ledger"'):
            for row in params[0].obj:
                old = self.heads.get(row["id"])
                self.heads[row["id"]] = row
                if old is None or old["raw_json"] != row["raw_json"]:
                    self.result.append({"id": row["id"], "revision": 1})
                    self.writes += 1
        elif sql.startswith('insert into "cloud_contract_ledger_lines"'):
            for row in params[0].obj:
                old = self.lines.get(row["id"])
                self.lines[row["id"]] = row
                if old is None or old["raw_json"] != row["raw_json"]:
                    self.result.append({"id": row["id"], "revision": 1,
                                        "contract_id": row["contract_id"]})
                    self.writes += 1
        elif sql.startswith("update cloud_contract_ledger_lines"):
            self.result = []
        else:
            raise AssertionError(sql)

    async def fetchone(self):
        return self.result.pop(0) if self.result else None

    async def fetchall(self):
        result = self.result
        self.result = []
        return result


def test_actual_apply_dispatch_writes_source_head_and_true_line_once(monkeypatch):
    import business_api.contract_edit_history as history
    import business_api.dependency_scopes as scopes
    import business_api.flow_leaf_projection as flows
    import business_api.source_contract_import as source
    import business_api.source_contract_rebuild as rebuild

    publications = []
    original_finish = rebuild.finish_replacement

    async def publish(cur, rows, *, entity_type):
        publications.append(entity_type)

    async def finish(*args, **kwargs):
        caller = sys._getframe(1)
        assert caller.f_code is source.apply_source_contract_rows.__code__
        assert not {"heads", "lines", "head_changes", "line_changes"}.intersection(caller.f_locals)
        del caller
        assert publications[-2:] == ["contract_ledger", "contract_ledger_line"]
        return await original_finish(*args, **kwargs)

    async def projects(cur, *, include_original_names):
        assert include_original_names
        return PROJECTS

    async def vendors(cur):
        return VENDORS

    async def codes(cur):
        return CODES

    async def noop(*args, **kwargs):
        pass

    monkeypatch.setattr(flows, "_project_authority_rows", projects)
    monkeypatch.setattr(flows, "_vendor_authority_rows", vendors)
    monkeypatch.setattr(flows, "_cost_code_rows", codes)
    monkeypatch.setattr(scopes, "lock_global_scope", noop)
    monkeypatch.setattr(history, "publish_cascade_line_revisions", publish)
    monkeypatch.setattr(rebuild, "finish_replacement", finish)

    async def run():
        cur = Cursor()
        user = UserContext(user_id="real-user", role="admin")
        changed = []
        assert await _apply_rows(cur, parse(), user=user, changed_master_rows=changed) == 1
        assert len(cur.heads) == len(cur.lines) == len(changed) == 1
        raw = json.loads(next(iter(cur.heads.values()))["raw_json"])
        assert raw["_source_contract"]["source_identity"][-1] == "recOne"
        changed = []
        assert await _apply_rows(cur, parse(), user=user, changed_master_rows=changed) == 1
        assert not changed and cur.writes == 2
        pending = manifest()
        pending["capture"]["records"][0]["fields"]["codes"] = "06-11-0030 | 08-50-0030"
        await _apply_rows(cur, parse(pending), user=user, changed_master_rows=[])
        assert json.loads(next(iter(cur.heads.values()))["raw_json"])["_source_contract"]["pending_reasons"]
        with pytest.raises(ValueError, match="global_import_actor"):
            await _apply_rows(
                cur,
                parse(),
                user=UserContext(user_id="local", role="admin"),
                changed_master_rows=[],
            )

    asyncio.run(run())


def test_existing_file_apply_refuses_unverified_actor_before_source_read(monkeypatch):
    import business_api.source_contract_import as source_import
    from business_api.file_imports import apply_business_file_import
    from business_api.models import ImpactRule
    from business_api.repository import InMemoryBusinessRepository

    async def forbidden(_):
        raise AssertionError("must not read source before actor checks")

    monkeypatch.setattr(source_import, "verify_current_capture", forbidden)
    impact = ImpactRule(
        operation="import",
        entity_type="contract_ledger",
        direct_tables=[],
        read_models=[],
        compute_jobs=[],
        cache_scopes=[],
    )
    with pytest.raises(ValueError, match="authenticated_global_actor"):
        asyncio.run(
            apply_business_file_import(
                InMemoryBusinessRepository(),
                parse(),
                user=UserContext(user_id="real-user", role="editor"),
                impact=impact,
                operation_id="op",
                diagnostics_id="diag",
                actor_session_id="session",
            )
        )


def test_current_official_source_validation_detects_changed_record(monkeypatch):
    from datetime import UTC, datetime

    import costflow.integrations.lark_live_capture as capture_module
    import costflow.integrations.lark_read_transport as transport_module
    from business_api.source_contract_import import verify_current_capture
    from business_api.source_contract_sync import capture_source_contracts
    from costflow.integrations.lark_api_capture import PageReceipt, TableCapture

    data = manifest()["capture"]
    now = datetime.now(UTC)
    receipt = TableCapture(TARGET, 1, 0, 1, "semantic-hash",
                           (PageReceipt(1, 1, 1, "content-hash"),), now, now)

    class Transport:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    class Capture:
        def __init__(self, transport):
            pass

        async def base(self, source, page):
            assert source.source_id == "sfh_contracts"
            await page(1, None, {"data": {"items": data["records"]}}, None)
            return TARGET, data["schema"], receipt, "schema-hash"

    monkeypatch.setattr(transport_module, "LarkReadTransport", Transport)
    monkeypatch.setattr(capture_module, "LarkLiveCapture", Capture)
    parsed = parse()
    scheduled = json.loads(asyncio.run(capture_source_contracts("sfh_contracts"))["payload"])
    wire_receipt = scheduled["capture"]["capture"]
    assert wire_receipt["pages"] == [asdict(receipt.pages[0])]
    assert wire_receipt["started_at"] == wire_receipt["finished_at"] == now.isoformat()
    assert len(asyncio.run(verify_current_capture(parsed))) == 1
    data["records"][0]["fields"]["final"] = 99
    with pytest.raises(ValueError, match="source_changed_repreview"):
        asyncio.run(verify_current_capture(parsed))


def test_original_project_name_import_uses_raw_group_without_master_mutation():
    from copy import deepcopy

    data = manifest()
    data["capture"]["records"][0]["fields"]["project"] = "345 Morse"
    parsed = parse(data)
    projects = deepcopy(PROJECTS)
    packets = prepare_packets(parsed.rows, parsed.source_metadata["schema"],
                              projects=projects, vendors=VENDORS, codes=CODES)
    packet = packets[0]
    assert not packet["pending_reasons"]
    assert packet["source_contract"]["projects"] == ("raw:345 Morse",)
    assert packet["source_contract"]["details"][0]["project_id"] == "raw:345 Morse"
    assert packet["source_contract"]["details"][0]["amount_minor"] == 10000
    assert packet["display"]["project_names"] == {"raw:345 Morse": "345 Morse"}
    assert projects == PROJECTS
    assert packet["raw_record"] == parsed.rows[0]


def test_same_original_scope_for_contract_and_payment_without_master_ids():
    from business_api.flow_leaf_projection import _project_recognition_authority_from_rows
    from costflow.project_map import ProjectResolver
    from costflow.services.source_flow_details import adapt_source_transaction
    from tests.test_source_flow_details import INDEX, source
    from tests.test_source_flow_details import VENDORS as flow_vendors

    names = [{"original_name":"881 Alder Ave Unit 2"}, {"original_name":"881 Alder Ave Unit 3"}]
    index, ids = _project_recognition_authority_from_rows(names)
    resolver = ProjectResolver(index)
    assert not ids and not index.by_id
    for supplied, expected in [
        ("P0922 | 881 ALDER AVENUE, Unit 2", "881 Alder Ave Unit 2"),
        ("881 Alder Ave. unit 3", "881 Alder Ave Unit 3"),
        ("881 Alder Ave Lot 2", "881 Alder Ave Lot 2"),
        ("882 Alder Ave Unit 2", "882 Alder Ave Unit 2"),
    ]:
        data = manifest()
        data["capture"]["records"][0]["fields"]["project"] = supplied
        parsed = parse(data)
        packet = prepare_packets(parsed.rows, parsed.source_metadata["schema"],
                                 projects=names,vendors=VENDORS,codes=CODES)[0]
        assert packet["source_contract"]["projects"] == ("raw:"+expected,)
        flow = source()
        flow["sw_project_addr"] = supplied
        details = adapt_source_transaction(flow,project_resolver=resolver,vendor_resolver=flow_vendors,code_index=INDEX)
        assert details.ready and {d.project_id for d in details.details} == {"raw:"+expected}
        assert details.raw_source["sw_project_addr"] == supplied


def test_provider_project_alias_uses_the_same_accounting_parent_for_contract_and_flow():
    from business_api.flow_leaf_projection import _project_recognition_authority_from_rows
    from costflow.project_map import ProjectResolver

    rows = [
        {"project_id":"PARENT","project_name":"85 Lake St","show_in_cost_summary":True,"raw_json":{}},
        {"project_id":"CHILD","project_name":"85 Lake St Unit 2","show_in_cost_summary":False,
         "raw_json":{"parent_id":"PARENT","_api_name_aliases":["Old unit office"]}},
    ]
    for expected in ("PARENT","CHILD"):
        resolver, ids = _project_recognition_authority_from_rows(rows)
        match = ProjectResolver(resolver).resolve_token("OLD UNIT OFFICE")
        assert match.method == "alias" and ids[match.project_id]["project_id"] == expected
        data = manifest()
        data["capture"]["records"][0]["fields"]["project"] = "Old unit office"
        parsed = parse(data)
        mapped = prepare_packets(parsed.rows,parsed.source_metadata["schema"],projects=rows,vendors=VENDORS,codes=CODES)[0]
        assert mapped["source_contract"]["projects"] == (expected,)
        rows[0]["show_in_cost_summary"] = False
        rows[1]["show_in_cost_summary"] = True


def test_original_project_import_does_not_invent_placeholder_groups():
    data = manifest()
    data["capture"]["records"][0]["fields"]["project"] = "Multiple Projects"
    parsed = parse(data)
    packet = prepare_packets(parsed.rows, parsed.source_metadata["schema"],
                             projects=PROJECTS, vendors=VENDORS, codes=CODES)[0]
    assert packet["pending_reasons"]
    assert not packet["source_contract"]["details"]
