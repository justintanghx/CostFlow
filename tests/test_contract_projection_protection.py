import asyncio
import json
from dataclasses import replace

import pytest

from business_api.flow_leaf_projection import (
    FlowLeafProjectionRow,
    _manual_projection_rows,
    _merge_manual_leaf,
    _pack_manual_projection_rows,
    annotate_manual_source_amounts,
)


def leaf(**updates):
    values=dict(org_id='local',source_key='speed_lark',record_key='source-record',record_id=1,
                row_id='1-L1',parent_row_id=None,level=1,sort_order=1,is_leaf=True,
                project_name='raw',cost_code='raw',recognized_project_id='p1',
                recognized_project_state='confirmed',recognized_project_name='Project 1',
                recognized_cost_code='03-00-0000',recognized_cost_code_state='confirmed',
                recognized_cost_code_desc='Concrete',split_amount=100.0,split_basis='source',
                warning_flags=(),is_user_modified=True,source_batch_id='batch',output_revision=1,
                amount_origin='auto')
    values.update(updates)
    return FlowLeafProjectionRow(**values)


def test_manual_code_preserves_only_code_while_amount_and_project_refresh(monkeypatch):
    monkeypatch.setenv('BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED','1')
    manual=leaf(recognized_cost_code_state='user')
    automatic=leaf(split_amount=300.0,recognized_cost_code='08-00-0000',recognized_project_id='p2')
    result=_merge_manual_leaf(automatic,manual)
    assert result.split_amount==300.0 and result.recognized_cost_code=='03-00-0000'
    assert result.recognized_project_id=='p2'


def test_note_edit_does_not_lock_code_or_money(monkeypatch):
    monkeypatch.setenv('BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED','1')
    result=_merge_manual_leaf(leaf(split_amount=300.0,recognized_cost_code='08-00-0000'),leaf())
    assert result.split_amount==300.0 and result.recognized_cost_code=='08-00-0000'


@pytest.mark.parametrize("vendor_id", ["chosen-vendor", ""])
@pytest.mark.parametrize("raw_as_text", [False, True])
def test_server_preserves_manual_supplier_and_clear_before_source_split(vendor_id, raw_as_text):
    from business_api.flow_leaf_projection import (
        _apply_source_overrides,
        _record_from_source,
        _stamp_record_vendor,
    )
    from costflow.schema import record_id_for_key
    source = {"source_key": "payment_lark", "record_key": "payment:manual-vendor",
              "payee": "Original payee", "amount": "100", "raw_json": {}}
    if raw_as_text:
        source["raw_json"] = json.dumps(source["raw_json"])
    source["_original_source"] = dict(source)
    record_id = record_id_for_key(source["record_key"])

    class Cursor:
        async def execute(self, *args):
            pass

        async def fetchall(self):
            return [{"record_id": record_id, "column": "recognized_vendor_id",
                     "value": vendor_id, "is_user_modified": 1},
                    {"record_id": record_id, "column": "recognized_vendor_name",
                     "value": "Chosen" if vendor_id else "", "is_user_modified": 1}]

    class Resolver:
        def resolve(self, value):
            raise AssertionError("Explicit manual supplier must not fall back to source")

    result = asyncio.run(_apply_source_overrides(Cursor(), [source]))[0]
    record = _record_from_source(result)
    _stamp_record_vendor(record, Resolver())
    assert record.derived["recognized_vendor_state"] == "user"
    assert record.derived["recognized_vendor_id"] == vendor_id
    assert record.derived["original_source"]["payee"] == "Original payee"
    assert record.derived["original_source"]["raw_json"] == source["raw_json"]
    assert record.raw["amount"] == "100"


@pytest.mark.parametrize("amount", ["700", "0", ""])
@pytest.mark.parametrize("raw_as_text", [False, True])
def test_server_passes_explicit_manual_source_amount_without_rewriting_evidence(amount, raw_as_text):
    from business_api.flow_leaf_projection import _apply_source_overrides, _record_from_source
    from costflow.schema import record_id_for_key
    source = {"source_key": "speed_lark", "record_key": "speed:manual-amount", "amount": "2316.8232024", "raw_json": {}}
    if raw_as_text:
        source["raw_json"] = json.dumps(source["raw_json"])
    source["_original_source"] = dict(source)

    class Cursor:
        async def execute(self, *args):
            pass

        async def fetchall(self):
            return [{"record_id": record_id_for_key(source["record_key"]), "column": "amount",
                     "value": amount, "is_user_modified": 1}]

    record = _record_from_source(asyncio.run(_apply_source_overrides(Cursor(), [source]))[0])
    assert record.derived["source_amount_is_manual"] is True
    assert record.derived["source_amount_manual_value"] == amount
    assert record.derived["original_source"]["amount"] == "2316.8232024"
    assert record.derived["original_source"]["raw_json"] == source["raw_json"]


@pytest.mark.parametrize('packed',[False,True])
def test_contract_override_clear_survives_packed_worker_input(packed,monkeypatch):
    monkeypatch.setenv('BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED','1')
    source={'source_key':'speed_lark','record_key':'source-record'}
    raw={'row_id':'1-L1','record_id':1,'level':1,'sort_order':1,'split_amount':100,
         'recognized_cost_code':'','recognized_cost_code_state':'unmatched',
         'recognized_project_id':'p1','recognized_project_state':'confirmed',
         'is_user_modified':1,'leaf_overrides_json':{'__amount_origin_v1':'auto'},
         'has_manual_contract_override':True}
    selected=_pack_manual_projection_rows([raw])[0] if packed else raw
    manual=_manual_projection_rows(source,record_id=1,manual_rows=[selected],output_revision=2)[0]
    assert manual.attribution_locked
    result=_merge_manual_leaf(leaf(split_amount=300.0),manual)
    assert not result.contract_allocation.get('contract_id') and result.split_amount==300.0


def test_explicit_manual_project_clear_preserves_empty_only(monkeypatch):
    monkeypatch.setenv('BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED','1')
    manual=leaf(recognized_project_id='',recognized_project_state='unmatched',
                protected_fields=('recognized_project_id',))
    result=_merge_manual_leaf(leaf(split_amount=300.0),manual)
    assert result.recognized_project_id=='' and result.split_amount==300.0


def test_joint_lock_difference_is_visible_without_redistribution(monkeypatch):
    monkeypatch.setenv('BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED','1')
    manual=leaf(recognized_cost_code_state='user')
    result=annotate_manual_source_amounts([manual],300.0)[0]
    assert result.split_amount==100.0
    assert 'manual_split_total_mismatch:300.00:100.00:200.00' in result.warning_flags


def test_unrelated_automatic_sibling_refreshes_after_manual_merge(monkeypatch):
    from business_api.flow_leaf_projection import _merge_manual_projection_rows
    monkeypatch.setenv('BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED','1')
    manual=leaf(recognized_cost_code_state='user')
    sibling=replace(leaf(split_amount=200.0),row_id='1-L2',sort_order=2,is_user_modified=False)
    rows=_merge_manual_projection_rows([leaf(split_amount=300.0),sibling],[manual])
    assert [r.split_amount for r in rows]==[300.0,200.0]


def test_source_mode_never_reuses_legacy_automatic_payment_tree():
    from business_api.flow_leaf_projection import _reuse_persisted_tree
    source = {"source_key": "payment_lark"}
    old = {"is_user_modified": 0, "recognized_cost_code_state": "confirmed", "leaf_overrides_json": {}}
    assert _reuse_persisted_tree(source, [old])
    assert not _reuse_persisted_tree(source, [old], source_bound=True)
    for edit in ({"is_user_modified": 1}, {"has_manual_contract_override": True},
                 {"leaf_overrides_json": {"recognized_cost_code": ""}},
                 {"leaf_overrides_json": {"remark": ""}}, {"is_deleted": 1}):
        assert _reuse_persisted_tree(source, [{**old, **edit}], source_bound=True)


def test_explicit_manual_amount_updates_persisted_allocation_amount(monkeypatch):
    monkeypatch.setenv("BUSINESS_API_MANUAL_SOURCE_AMOUNTS_ENABLED", "1")
    allocation = {"amount_minor": 10000, "contract_id": "contract", "source_item_id": "item"}
    automatic = leaf(contract_allocation=allocation, split_amount=100)
    manual = leaf(amount_origin="manual", split_amount=45)
    result = _merge_manual_leaf(automatic, manual)
    assert result.split_amount == 45
    assert result.contract_allocation == {**allocation, "amount_minor": 4500}
    assert allocation["amount_minor"] == 10000


@pytest.mark.parametrize("reason", ["", "source_currency_unsupported_or_ambiguous"])
def test_currency_warning_retains_manual_tree_without_broad_pending_veto(reason):
    source = {"source_key": "speed_lark", "record_key": "record", "_source_currency_blocked": reason}
    original = {"row_id": "manual", "level": 1, "split_amount": 45,
                "recognized_project_id": "chosen-project", "recognized_project_state": "user",
                "recognized_cost_code": "03-00-0000", "recognized_cost_code_state": "user",
                "is_user_modified": 1, "warning_flags": ["original_form_evidence_missing"]}
    result = _manual_projection_rows(source, record_id=1, manual_rows=[original], output_revision=2)[0]
    assert result.recognized_project_id == "chosen-project"
    assert result.recognized_cost_code == "03-00-0000" and result.split_amount == 45
    assert ("source_currency_unsupported_or_ambiguous" in result.warning_flags) == bool(reason)
    assert result.warning_flags[0] == "original_form_evidence_missing"
    assert original["warning_flags"] == ["original_form_evidence_missing"]


def test_reverified_usd_clears_stale_currency_warning_only():
    from business_api.flow_leaf_projection import _source_currency_warnings
    assert _source_currency_warnings({"_source_currency_blocked": ""},
        ["source_currency_unsupported_or_ambiguous", "manual_note"]) == ("manual_note",)
