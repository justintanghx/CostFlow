"""Recoverable manual IDs must never silently become live contract matches."""

import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from business_api.flow_leaf_projection import (
    _manual_projection_rows,
    _manual_rows,
    _pack_manual_projection_rows,
)
from costflow.db import ContractRowOverrideDAO, open_db
from costflow.schema import record_id_for_key
from costflow.services.contract_override_state import (
    PENDING_RESTORE_WARNING,
    contract_restore_reason,
    contract_restore_warning_flags,
    pending_contract_restore,
)


def pending_metadata():
    return {"unrelated": "keep", "contract_rebuild": {
        "status": "pending_restore", "basis": "business_identity_incomplete",
        "old_contract_id": "old", "old_line_id": "old-line",
        "original_choice": {"contract_ids_json": '["old"]', "manual_code": "03-00-0000"},
    }}


def manual_row():
    key = "payment:pending"
    rid = record_id_for_key(key)
    return {
        "row_id": f"{rid}-L0", "record_id": rid, "record_key": key,
        "level": 0, "sort_order": 0, "split_amount": 125.25,
        "recognized_project_id": "p1", "recognized_project_name": "Project 1",
        "recognized_project_state": "user", "recognized_cost_code": "03-00-0000",
        "recognized_cost_code_state": "user", "is_user_modified": 0,
        "raw_json": {"materialized_from": "flow_projection"},
        "leaf_overrides_json": {"include_in_dynamic": "no", "remark": "keep me"},
        "warning_flags": ["other_warning"], "has_manual_contract_override": True,
        "contract_override_raw_json": pending_metadata(),
    }


@pytest.mark.parametrize("packed", [False, True])
def test_pending_diagnostic_survives_worker_packing_without_changing_manual_values(packed):
    raw = manual_row()
    before = deepcopy(raw)
    rows = _pack_manual_projection_rows([raw]) if packed else [raw]
    result = _manual_projection_rows(
        {"source_key": "payment_lark", "record_key": raw["record_key"]},
        record_id=raw["record_id"], manual_rows=rows, output_revision=2,
    )[0]
    assert raw == before
    assert result.split_amount == 125.25
    assert result.recognized_project_id == "p1"
    assert result.recognized_cost_code == "03-00-0000"
    assert result.attribution_locked
    assert result.warning_flags == (
        "other_warning", PENDING_RESTORE_WARNING + "business_identity_incomplete")


@pytest.mark.parametrize("full_scope,manual_only", [(False, False), (True, False), (True, True)])
def test_contract_only_choice_is_not_discarded_as_automatic_materialization(full_scope, manual_only):
    raw = manual_row()

    class Cursor:
        async def execute(self, sql, params):
            self.sql = sql

        async def fetchall(self):
            if "select distinct" in self.sql:
                return [{"record_key": raw["record_key"], "record_id": raw["record_id"]}]
            assert "as contract_override_raw_json" in self.sql
            return [raw]

    by_key, by_id = asyncio.run(_manual_rows(
        Cursor(), sources=[{"record_key": raw["record_key"]}],
        full_scope=full_scope, manual_only=manual_only,
    ))
    assert by_key[raw["record_key"]] == [raw]
    assert by_id[raw["record_id"]] == [raw]


@pytest.mark.parametrize("new_metadata", [{}, {"contract_rebuild": {"status": "manual_clear"}},
                                         {"contract_rebuild": {"status": "migrated"}}])
def test_reprojection_clears_stale_pending_marker_after_new_choice(new_metadata):
    raw = manual_row()
    raw["warning_flags"] = ["other_warning", PENDING_RESTORE_WARNING + "business_identity_incomplete"]
    raw["contract_override_raw_json"] = new_metadata
    result = _manual_projection_rows(
        {"source_key": "payment_lark", "record_key": raw["record_key"]},
        record_id=raw["record_id"], manual_rows=_pack_manual_projection_rows([raw]), output_revision=3,
    )[0]
    assert result.warning_flags == ("other_warning",)
    assert result.split_amount == 125.25


def test_unknown_reason_is_not_echoed_from_untrusted_metadata():
    raw = pending_metadata()
    raw["contract_rebuild"]["basis"] = "arbitrary source text"
    flags = contract_restore_warning_flags([], raw)
    assert flags == (PENDING_RESTORE_WARNING + "mapping_unverified",)
    assert contract_restore_reason(json.dumps(flags)) == "contract.restore.reason.unverified"
    assert pending_contract_restore(json.dumps(raw)) == raw["contract_rebuild"]


@pytest.mark.parametrize("next_ids", [["old"], ["new"], []])
def test_dao_pending_is_locked_no_match_and_explicit_choice_clears_only_diagnostic(tmp_path, next_ids):
    from costflow.services.contract_matching import LeafKey, LedgerContract, match_contracts

    db = open_db(str(tmp_path / "manual.db"))
    try:
        dao = ContractRowOverrideDAO(db)
        dao.set("local", "leaf", ["old"])
        raw = json.dumps(pending_metadata())
        with db.transaction() as conn:
            conn.execute("UPDATE cloud_contract_row_overrides SET raw_json=? WHERE row_id='leaf'", (raw,))
        stored = dict(db.fetchone("SELECT * FROM cloud_contract_row_overrides WHERE row_id='leaf'"))
        assert dao.all_overrides("local") == {"leaf": []}
        assert dao.pending_restores("local")["leaf"]["original_choice"]["contract_ids_json"] == '["old"]'
        contracts = [LedgerContract("old", project="Project", vendor="Vendor", lines=[("03-00-0000", 100)])]
        result = match_contracts([LeafKey("leaf", "03-00-0000", "Project", "Vendor", 125.25)],
                                 contracts, dao.all_overrides("local"))
        assert result.contracts_by_row == {}
        assert dict(db.fetchone("SELECT * FROM cloud_contract_row_overrides WHERE row_id='leaf'")) == stored
        dao.set("local", "leaf", next_ids)
        after = dict(db.fetchone("SELECT * FROM cloud_contract_row_overrides WHERE row_id='leaf'"))
        assert json.loads(after["contract_ids_json"]) == next_ids
        assert json.loads(after["raw_json"]) == {"unrelated": "keep"}
        assert after["revision"] == stored["revision"] + 1
        assert dao.pending_restores("local") == {}
        assert dao.all_overrides("local") == {"leaf": next_ids}
        dao.set("local", "leaf", next_ids)
        assert db.fetchone("SELECT revision FROM cloud_contract_row_overrides WHERE row_id='leaf'")[0] == after["revision"]
    finally:
        db.close()


def test_dao_remove_override_clears_diagnostic_without_destroying_other_metadata(tmp_path):
    db = open_db(str(tmp_path / "clear.db"))
    try:
        dao = ContractRowOverrideDAO(db)
        dao.set("local", "leaf", ["old"])
        with db.transaction() as conn:
            conn.execute("UPDATE cloud_contract_row_overrides SET raw_json=?", (json.dumps(pending_metadata()),))
        dao.clear("local", "leaf")
        row = db.fetchone("SELECT * FROM cloud_contract_row_overrides WHERE row_id='leaf'")
        assert row["is_deleted"] == 1
        assert json.loads(row["raw_json"]) == {"unrelated": "keep"}
        assert dao.pending_restores("local") == {}
    finally:
        db.close()


def test_server_attribution_reads_pending_status_and_keeps_expense_inputs(monkeypatch):
    from business_api import authority_jobs
    from costflow.services.contract_matching import ContractMatchResult

    class Cursor:
        async def execute(self, sql, params):
            self.sql = sql

        async def fetchall(self):
            if "from business_flow_projection_leaf_rows leaf" in self.sql:
                return [{"row_id": "leaf", "recognized_project_id": "p1", "project_name": "P1",
                         "cost_code": "03-00-0000", "split_amount": 125.25,
                         "vendor_id": "manual-vendor", "vendor_is_manual": True}]
            if "from cloud_contract_row_overrides" in self.sql:
                assert "raw_json" in self.sql
                return [{"row_id": "leaf", "contract_ids_json": '["old"]', "raw_json": pending_metadata()}]
            if "from cloud_cost_code_dict" in self.sql:
                return [{"code": "03-00-0000"}]
            if "from cloud_contract_ledger c" in self.sql:
                return []
            raise AssertionError(self.sql)

    def match(leaves, contracts, overrides, **kwargs):
        assert overrides == {"leaf": []}
        assert leaves[0].amount == 125.25
        assert leaves[0].vendor_id == "manual-vendor" and leaves[0].vendor_is_manual
        assert leaves[0].project_id == "p1" and leaves[0].code == "03-00-0000"
        return ContractMatchResult({}, {}, {}, {}, set())

    monkeypatch.setattr(authority_jobs, "match_contracts", match)
    asyncio.run(authority_jobs._rebuild_contract_attributions(
        Cursor(), project_ids=(), output_revision=4,
        project_resolver=SimpleNamespace(), project_name_by_id={"p1": "P1"},
    ))


@pytest.mark.parametrize("language,expected", [("en", "Pending restore: contract identity is incomplete"),
                                               ("zh", "待恢复：合同身份信息不完整")])
def test_cloud_render_and_repaint_show_reason_without_replacing_stored_ids(language, expected):
    from costflow import ui_colors
    from costflow.app.controllers.cloud_authority import _display_value
    from costflow.services.runtime_presentation import normalize_runtime_presentation_row

    values = {"row_id": "leaf", "level": 0, "contract_ids": ["old"],
              "attributed_contract": "old", "split_amount": 125.25,
              "recognized_project_id": "p1", "include_in_dynamic": "no",
              "attributed_contract_entries": [{"id": "old", "name": "Unrelated active same ID"}],
              "warning_flags": list(contract_restore_warning_flags([], pending_metadata()))}
    original = deepcopy(values)
    assert _display_value("old", field_key="attributed_contract", source_values=values, language=language) == expected
    structure, normalized = normalize_runtime_presentation_row("flow", row_key="leaf", raw=values, values=values)
    assert structure["cell_backgrounds"]["attributed_contract"] == ui_colors.WARN
    assert structure["tooltips"]["attributed_contract"]["message_key"] == "grid.tooltip.contract.pending_restore"
    assert normalized["contract_ids"] == ["old"] and normalized["split_amount"] == 125.25
    assert values == original
    cleared = {**values, "contract_ids": [], "warning_flags": []}
    assert _display_value("", field_key="attributed_contract", source_values=cleared, language=language) == ""
    after, _ = normalize_runtime_presentation_row("flow", row_key="leaf", raw=cleared, values=cleared)
    assert "attributed_contract" not in after["tooltips"]


def test_legacy_match_repaint_clears_pending_warning_after_explicit_clear(tmp_path, monkeypatch):
    from costflow.app.main_window import MainWindow
    from costflow.schema import Record
    from costflow.services import contract_index
    from costflow.services.contract_matching import LedgerContract
    from costflow.split_engine import SplitRow
    from costflow.views.presenter import _populate

    monkeypatch.setenv("COSTFLOW_CONTRACT_MATCH_CACHE", "0")
    monkeypatch.setattr(contract_index, "load_ledger_contracts", lambda *args: [
        LedgerContract("old", project="P1", vendor="Vendor", lines=[("03-00-0000", 100)])])
    db = open_db(str(tmp_path / "repaint.db"))
    try:
        dao = ContractRowOverrideDAO(db)
        dao.set("local", "leaf", ["old"])
        with db.transaction() as conn:
            conn.execute("UPDATE cloud_contract_row_overrides SET raw_json=?", (json.dumps(pending_metadata()),))
        rec = Record(1, 1, {"amount": "125.25", "payee": "Vendor"}, {})
        row = SplitRow("leaf", 1, None, 0, 0, split_amount=125.25,
                       recognized_project_id="p1", recognized_project_name="P1",
                       recognized_cost_code="03-00-0000", warning_flags=["other_warning"])
        engine = SimpleNamespace(all_rows={row.row_id: row})
        window = SimpleNamespace(_costflow_db=db, _costflow_records=[rec],
                                 _costflow_cost_codes=SimpleNamespace(by_code={"03-00-0000": None}),
                                 _v2_project_resolver=lambda: None)
        result = MainWindow._v2_compute_contract_match(window, engine)
        assert result is not None and result.contracts_by_row == {}
        shown = _populate(rec, row, None, None)
        assert shown.cells["attributed_contract"]
        assert shown.tooltips["attributed_contract"]["message_key"] == "grid.tooltip.contract.pending_restore"
        assert row.split_amount == 125.25 and row.recognized_project_id == "p1"
        # A reconstructed engine with the same business fingerprint still
        # needs diagnostic hydration when the expensive match is cached.
        monkeypatch.setenv("COSTFLOW_CONTRACT_MATCH_CACHE", "1")
        window._v2_contract_match_cache = ("same-input", result)
        window._v2_contract_match_fingerprint = lambda _engine: "same-input"
        row.warning_flags = ["other_warning"]
        assert MainWindow._v2_compute_contract_match(window, engine) is result
        assert contract_restore_reason(row.warning_flags)
        monkeypatch.setenv("COSTFLOW_CONTRACT_MATCH_CACHE", "0")
        dao.set("local", "leaf", [])
        result = MainWindow._v2_compute_contract_match(window, engine)
        assert result is not None and result.contracts_by_row == {}
        assert row.warning_flags == ["other_warning"]
        repainted = _populate(rec, row, None, None)
        assert not repainted.cells.get("attributed_contract")
        assert "attributed_contract" not in repainted.tooltips
    finally:
        db.close()


def test_pending_source_override_keeps_independent_expense_without_deduction():
    from costflow.services.contract_matching import LeafKey, _match_source_contracts

    leaf = LeafKey("leaf", "03-00-0000", amount=125.25, project_id="p1", vendor_id="v1",
                   contract_allocation={"contract_id": "old"})
    # A present empty override wins over stale automatic contract metadata.
    result = _match_source_contracts([leaf], [], {"leaf": []}, {"03-00-0000"})
    assert result.contracts_by_row == {}
    assert result.uncontracted_by_code == {"03-00-0000": 125.25}
    allocation, = result.allocations_by_row["leaf"]
    assert allocation.amount_minor == 12525 and allocation.contract_id == ""
