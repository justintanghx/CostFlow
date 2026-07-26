"""不变量防线(owner 2026-06-21「彻底性·像 1+1=2」): 把重算/同步必须恒成立的命题钉成机器测试,
让这些错误类别无法被悄悄重新引入。由不变量审计(5代理)提炼。

不是"保证没 bug", 是: 任何违反下列命题的改动, 在 CI 就变红灯。
"""

import re

from costflow.cost_rollup import contract_incurred_amount
from costflow.services.contract_index import _dedup_ledger_contracts, _h1_recanon_ambiguous
from costflow.services.contract_matching import LedgerContract
from costflow.services.sync_engine import MIRROR_ENTITIES

_SQL = "admin_service/sync_hardening.sql"


def _handshake_whitelist():
    """解析 sync_hardening.sql 里 cf_reject_stale_write 的 handshake_tbls 数组。"""
    import pathlib

    txt = pathlib.Path(_SQL).read_text(encoding="utf-8")
    m = re.search(r"handshake_tbls\s+text\[\]\s*:=\s*array\[(.*?)\]", txt, re.S)
    assert m, "找不到 handshake_tbls 数组"
    return set(re.findall(r"'([a-z_]+)'", m.group(1)))


# ─────────────────────────────────────────────────────────────────────────────
# 同步不变量: OCC 只挂走握手的镜像表(防 H3 复发——误挂 append-only 通道致源数据同步断)
# ─────────────────────────────────────────────────────────────────────────────
def test_occ_whitelist_equals_handshake_mirror_tables():
    """OCC(cf_reject_stale_write)白名单 == MIRROR_ENTITIES 镜像表集合 - split_rows。

    任何把 OCC 挂到非握手表(append-only/后写赢/写死 revision=1)的改动都会让这条红。"""
    whitelist = _handshake_whitelist()
    expected = {m.table for m in MIRROR_ENTITIES.values()} - {"split_rows"}
    assert whitelist == expected, (
        f"OCC 白名单与握手镜像表不一致。\n白名单多出: {whitelist - expected}\n白名单缺失: {expected - whitelist}"
    )


def test_append_only_channels_never_get_occ():
    """写死 revision=1、不走握手的通道(源流水/审计/源版本)绝不在 OCC 白名单(否则 H3: 再推被静默拒)。"""
    whitelist = _handshake_whitelist()
    for t in ("cloud_audit_log", "cloud_source_version_records"):
        assert t not in whitelist, f"{t} 是 append-only/rev=1 通道, 不可挂 OCC(会断同步)"


def test_retired_source_sync_paths_stay_removed():
    import pathlib

    assert not pathlib.Path("admin_service/source_sync.sql").exists()
    assert not pathlib.Path("costflow/services/source_sync.py").exists()
    assert not pathlib.Path("costflow/services/source_change_service.py").exists()
    assert not pathlib.Path("costflow/services/embed_browser.py").exists()
    assert "cloud_source_rows" not in {m.table for m in MIRROR_ENTITIES.values()}
    db_source = pathlib.Path("costflow/db.py").read_text(encoding="utf-8")
    assert "def replace_source(" not in db_source
    source_versioning = pathlib.Path("costflow/services/source_versioning.py").read_text(
        encoding="utf-8"
    )
    assert "class SourceVersionService" not in source_versioning
    assert "INSERT INTO flow_transactions" not in source_versioning
    sqlite_repository = pathlib.Path("business_api/sqlite_repository.py").read_text(
        encoding="utf-8"
    )
    assert "INSERT INTO flow_transactions" not in sqlite_repository
    assert "DELETE FROM flow_transactions" not in sqlite_repository
    assert "source_transactions" in sqlite_repository
    assert "cloud_source_batches" not in pathlib.Path("scripts/phase9_bundle_import.py").read_text(
        encoding="utf-8"
    )


def test_vendor_scope_is_not_a_standalone_file_import_type():
    import pathlib

    server_imports = pathlib.Path("business_api/file_imports.py").read_text(encoding="utf-8")
    server_app = pathlib.Path("business_api/app.py").read_text(encoding="utf-8")
    desktop_imports = pathlib.Path("costflow/services/business_api_source_imports.py").read_text(
        encoding="utf-8"
    )
    analysis = pathlib.Path("costflow/app/controllers/analysis.py").read_text(encoding="utf-8")
    user_management = pathlib.Path("costflow/views/user_management_dialog.py").read_text(
        encoding="utf-8"
    )

    for retired in ('"vendor_scope"', '"contract_scope"', "import_contract_scope"):
        assert retired not in server_imports
        assert retired not in server_app
        assert retired not in desktop_imports
        assert retired not in analysis
        assert retired not in user_management
    assert "scope_of_work" in server_imports
    assert "vendor_scope_of_work" in pathlib.Path("costflow/views/grid_columns.py").read_text(
        encoding="utf-8"
    )


def test_external_cost_import_bridge_stays_retired():
    import pathlib

    runtime_files = [
        *pathlib.Path("business_api").rglob("*.py"),
        *pathlib.Path("costflow").rglob("*.py"),
        *pathlib.Path("scripts").glob("phase9_*.py"),
    ]
    allowed = {
        pathlib.Path("costflow/db.py"),
        pathlib.Path("scripts/phase9_capture_business_restore_expected.py"),
        pathlib.Path("scripts/phase9_release_sanity_gate.py"),
        pathlib.Path("scripts/phase9_restore_business_verify.py"),
    }
    forbidden = ("external_costs", "scope.dynamic_cost", "external_cost_snapshots")
    offenders: list[str] = []
    for path in runtime_files:
        if path in allowed:
            continue
        text = path.read_text(encoding="utf-8")
        for token in forbidden:
            if token in text:
                offenders.append(f"{path}:{token}")
    assert offenders == []
    drop_sql = pathlib.Path("business_api/sql/012_drop_external_cost_snapshots.sql")
    assert drop_sql.exists()
    assert (
        "drop table if exists external_cost_snapshots"
        in drop_sql.read_text(encoding="utf-8").casefold()
    )


def test_cloud_read_model_mode_ignores_local_flow_transaction_cache(tmp_path):
    """Cloud authority mode must not read or mutate stale local source cache rows."""
    from costflow.db import FlowTransactionDAO, SettingsDAO, open_db

    db = open_db(str(tmp_path / "costflow.db"))
    try:
        db.execute(
            """
            INSERT INTO flow_transactions(
                record_key, source_key, payee, recognized_project_name,
                recognized_vendor_name, imported_at, updated_at
            ) VALUES(?,?,?,?,?,?,?)
            """,
            ("speed_lark:stale", "speed_lark", "Old Vendor", "", "", 1, 1),
        )
        SettingsDAO(db).set("cloud.business_api_read_models", "1")

        dao = FlowTransactionDAO(db)
        assert dao.record_keys_for_source("speed_lark") == set()
        assert dao.identity_rows_for_source("speed_lark") == []
        assert dao.all_rows() == []
        assert dao.count() == 0

        dao.update_project_recognition(
            "speed_lark:stale",
            project_id="P1",
            project_name="Project",
            state="confirmed",
            method="auto",
            score=1.0,
        )
        dao.update_vendor_recognition(
            "speed_lark:stale",
            vendor_id="V1",
            vendor_name="Vendor",
            state="confirmed",
            method="auto",
            score=1.0,
        )

        row = db.fetchone(
            """
            SELECT recognized_project_name, recognized_vendor_name
            FROM flow_transactions
            WHERE record_key=?
            """,
            ("speed_lark:stale",),
        )
        assert dict(row) == {
            "recognized_project_name": "",
            "recognized_vendor_name": "",
        }
    finally:
        db.close()


def test_runtime_flow_transaction_reads_are_cloud_mode_guarded():
    import pathlib

    guarded_files = {
        pathlib.Path("costflow/app/main_window.py"): True,
        pathlib.Path("costflow/app/controllers/refresh.py"): False,
        pathlib.Path("costflow/app/controllers/grid_controller.py"): False,
    }
    for path, retains_legacy_token in guarded_files.items():
        text = path.read_text(encoding="utf-8")
        assert "business_api_read_models_enabled" in text
        assert ("flow_transactions" in text) is retains_legacy_token

    sqlite_repository = pathlib.Path("business_api/sqlite_repository.py").read_text(
        encoding="utf-8"
    )
    assert "flow_transactions" not in sqlite_repository


# ─────────────────────────────────────────────────────────────────────────────
# 重算不变量: 去重 当且仅当 (规范项目名, 合同名, 供应商, 金额) 四元组全等才并
# ─────────────────────────────────────────────────────────────────────────────
def _c(cid, name, vendor, project, amount, lines=None):
    return LedgerContract(
        contract_id=cid,
        name=name,
        vendor=vendor,
        project=project,
        amount=amount,
        lines=list(lines or []),
    )


def test_dedup_merges_iff_signature_equal():
    # 同 canon 项目+同名+同供应商+同额 → 并(同一合同两种拼写归一后)。
    a = _c("z", "Foundation", "GB", "MILLER-STD", 851382.0)
    b = _c("a", "Foundation", "GB", "MILLER-STD", 851382.0)
    assert len(_dedup_ledger_contracts([a, b])) == 1
    # 不同真实项目(63 vs 61 Irving, 同名同额不同址)→ 绝不并。
    x = _c("a", "Foundation", "Valnor", "63 Irving Ave", 426000.0)
    y = _c("b", "Foundation", "Valnor", "61 Irving Ave", 426000.0)
    assert len(_dedup_ledger_contracts([x, y])) == 2
    # 金额差一分 → 不并(两份真合同)。
    p = _c("a", "Found", "V", "P", 100.00)
    q = _c("b", "Found", "V", "P", 100.01)
    assert len(_dedup_ledger_contracts([p, q])) == 2


def test_dedup_prefers_complete_twin_over_residual():
    # 审计 B3: 同签名重复合同里, 优先保留**有真实明细码的完整份**, 而非 contract_id 最小但残缺的份。
    # (否则留空壳份 → 承诺按合同名模糊落错码 / 一份金额为 0 的份把合同压成 $0, 如真实库 Soil Testing。)
    complete = _c("z", "Soil Testing", "V", "P", 1800.0, lines=[("33-10-0000", 1800.0)])
    residual = _c("a", "Soil Testing", "V", "P", 1800.0, lines=[("", 0.0)])  # 空码 + 0 额
    out = _dedup_ledger_contracts([complete, residual])
    assert len(out) == 1
    assert out[0].contract_id == "z", "应保留有真实明细码的完整份(不按 min contract_id 留残缺份)"
    assert out[0].lines == [("33-10-0000", 1800.0)]
    # 两份都完整(都有真实码)→ 才退回 min contract_id 确定性。
    c1 = _c("z", "F", "V", "P", 10.0, lines=[("01-00-0000", 10.0)])
    c2 = _c("a", "F", "V", "P", 10.0, lines=[("01-00-0000", 10.0)])
    out2 = _dedup_ledger_contracts([c1, c2])
    assert len(out2) == 1 and out2[0].contract_id == "a"


def test_dedup_keeps_min_contract_id_deterministically():
    import itertools

    for order in itertools.permutations(["mmm", "aaa", "zzz"]):
        cs = [_c(i, "F", "V", "P", 10.0) for i in order]
        out = _dedup_ledger_contracts(cs)
        assert len(out) == 1 and out[0].contract_id == "aaa"


# ─────────────────────────────────────────────────────────────────────────────
# H1 不变量: 歧义项目名 resolver 感知去重——并入已确认项目当且仅当(候选含该确认项目 ∧ 同名同供应商同额);
# 绝不把 ADU 的独立合同误并进主屋。
# ─────────────────────────────────────────────────────────────────────────────
class _Res:
    def __init__(self, state, project_name="", candidates=()):
        self.state, self.project_name = state, project_name
        self.candidates = [type("P", (), {"name": n})() for n in candidates]


class _FakeResolver:
    def __init__(self, table):
        self.table = table  # token -> _Res

    def resolve_token(self, tok):
        return self.table.get(str(tok), _Res("unmatched"))


def _patch_resolver(monkeypatch, table):
    # _h1_recanon_ambiguous 在函数内 `from ..master_data_sync import load_projects_from_db` /
    # `from ..project_map import ProjectResolver` → 须 patch 源模块, 函数调用时的 from-import 才取到桩。
    import costflow.master_data_sync as mds
    import costflow.project_map as pm

    monkeypatch.setattr(mds, "load_projects_from_db", lambda *a, **k: object())
    monkeypatch.setattr(pm, "ProjectResolver", lambda *a, **k: _FakeResolver(table))


PARENT = "1059 Ernst Way Concord CA 94518"
AMBIG = "1059 Ernst Way"
ADU = "1059 Ernst Way (ADU)"


def test_h1_ambiguous_spelling_recanon_to_confirmed_when_same_contract(monkeypatch):
    # AMBIG resolve 歧义(候选含 PARENT + ADU); PARENT resolve 确认。同 (名,供应商,金额) → 认回 PARENT。
    _patch_resolver(
        monkeypatch,
        {
            PARENT: _Res("confirmed", PARENT),
            AMBIG: _Res("ambiguous", "", candidates=[PARENT, ADU]),
        },
    )
    conf = _c("c1", "Foundation", "GB", PARENT, 27480.0)
    amb = _c("c2", "Foundation", "GB", AMBIG, 27480.0)
    out = _h1_recanon_ambiguous(None, "local", [conf, amb])
    assert all(c.project == PARENT for c in out), "歧义拼写应认回已确认项目"
    assert len(_dedup_ledger_contracts(out)) == 1, "认回后去重并成一份(不再双计)"


def test_h1_adu_distinct_contract_never_merged_into_parent(monkeypatch):
    # 严防误并: AMBIG 下一份合同 (名/额) 与 PARENT 下任何合同都不同 → 不认回(保留), 不能把 ADU 的并进主屋。
    _patch_resolver(
        monkeypatch,
        {
            PARENT: _Res("confirmed", PARENT),
            AMBIG: _Res("ambiguous", "", candidates=[PARENT, ADU]),
        },
    )
    conf = _c("c1", "Foundation", "GB", PARENT, 27480.0)
    adu_only = _c("c2", "ADU Foundation", "GB", AMBIG, 9999.0)  # 不同合同
    out = _h1_recanon_ambiguous(None, "local", [conf, adu_only])
    projs = {c.contract_id: c.project for c in out}
    assert projs["c2"] == AMBIG, "ADU 的独立合同绝不认回主屋(误并之害甚于双计)"
    assert len(_dedup_ledger_contracts(out)) == 2


def test_h1_confirmed_not_in_candidates_not_merged(monkeypatch):
    # 已确认项目不在歧义候选集里 → 不认回(防把无关项目并进来)。
    _patch_resolver(
        monkeypatch,
        {
            PARENT: _Res("confirmed", PARENT),
            AMBIG: _Res("ambiguous", "", candidates=[ADU, "别的项目"]),  # 不含 PARENT
        },
    )
    conf = _c("c1", "Foundation", "GB", PARENT, 27480.0)
    amb = _c("c2", "Foundation", "GB", AMBIG, 27480.0)
    out = _h1_recanon_ambiguous(None, "local", [conf, amb])
    assert {c.project for c in out} == {PARENT, AMBIG}, "确认项目不在候选里 → 保留, 不认回"


# ─────────────────────────────────────────────────────────────────────────────
# 重算不变量: 已发生「每码口径」(contract_incurred_amount, commitment_by_code 分支)
#   - #1 对齐前提: 实付与承诺落**同一码**(已对齐) → max 取大不双计;
#   - #2 退款: **无承诺码**用实付净额(退款负数照实减, 绝不夹 0); **有承诺码**承诺为底取大。
# ─────────────────────────────────────────────────────────────────────────────
class _Leaf:
    __slots__ = ("row_id", "split_amount", "parent_row_id", "recognized_cost_code")

    def __init__(self, amount, code, row_id="r"):
        self.row_id = row_id
        self.split_amount = amount
        self.parent_row_id = None
        self.recognized_cost_code = code


def _incurred(*leaves, commitment):
    for i, lf in enumerate(leaves):  # 唯一 row_id: leaf_items 按 row_id 去重, 同键会被吞
        lf.row_id = f"r{i}"
    bucket = [(None, lf) for lf in leaves]
    return contract_incurred_amount(bucket, {}, commitment_by_code=commitment)


def test_aligned_paid_and_commitment_no_double_count():
    # #1 对齐前提成立(实付码==承诺码): 03-32-0000 承诺 115480 + 同码实付 102425.65 → max=115480, 不双计。
    got = _incurred(_Leaf(102425.65, "03-32-0000"), commitment={"03-32-0000": 115480.0})
    assert got == 115480.0, got


def test_signed_unpaid_commitment_counts_full():
    # 已签未付(实付 0)→ 计全额承诺(无流程合同也显示, 如 Stucco)。
    assert _incurred(commitment={"07-24-0000": 50000.0}) == 50000.0


def test_refund_on_uncommitted_code_reflected_not_clamped():
    # #2: 无承诺码净退款 -500 → 已发生反映 -500(旧 max(0,-500) 会吞成 0)。
    assert _incurred(_Leaf(-500.0, "07-21-0000"), commitment={}) == -500.0
    # 同码内退款与实付先净: 800 + (-500) = 300。
    assert (
        _incurred(_Leaf(800.0, "07-21-0000"), _Leaf(-500.0, "07-21-0000"), commitment={}) == 300.0
    )


def test_refund_on_committed_code_floored_at_commitment():
    # #2 边界: 有承诺码即便净退款也以承诺为底(退款不抵消合同义务)。
    assert _incurred(_Leaf(-500.0, "07-21-0000"), commitment={"07-21-0000": 1000.0}) == 1000.0
    # 实付超承诺仍取大。
    assert _incurred(_Leaf(1500.0, "07-21-0000"), commitment={"07-21-0000": 1000.0}) == 1500.0
