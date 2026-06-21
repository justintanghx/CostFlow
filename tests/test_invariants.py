"""不变量防线(owner 2026-06-21「彻底性·像 1+1=2」): 把重算/同步必须恒成立的命题钉成机器测试,
让这些错误类别无法被悄悄重新引入。由不变量审计(5代理)提炼。

不是"保证没 bug", 是: 任何违反下列命题的改动, 在 CI 就变红灯。
"""

import re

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
    for t in ("cloud_source_batches", "cloud_audit_log", "cloud_source_version_records"):
        assert t not in whitelist, f"{t} 是 append-only/rev=1 通道, 不可挂 OCC(会断同步)"


# ─────────────────────────────────────────────────────────────────────────────
# 重算不变量: 去重 当且仅当 (规范项目名, 合同名, 供应商, 金额) 四元组全等才并
# ─────────────────────────────────────────────────────────────────────────────
def _c(cid, name, vendor, project, amount):
    return LedgerContract(
        contract_id=cid, name=name, vendor=vendor, project=project, amount=amount, lines=[]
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
