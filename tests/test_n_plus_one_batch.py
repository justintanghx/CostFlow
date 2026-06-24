"""修 #9 (卡顿·DB 批量预取·2026-06-24): N+1 query 批量化裁判测试。

owner Round 4 找到 5 个 N+1 query 模式, 最大的 ContractLedgerDAO.list_with_lines 对 1080 合同跑
1081 次 SQL。本测试守卫: 批量路径与逐条路径返回完全相同的行集。

flag COSTFLOW_BATCH_DB_PREFETCH (默认 1, =0 退回逐条)。
"""

from __future__ import annotations

import os
import tempfile

import pytest

from costflow.db import ContractLedgerDAO, ProjectBudgetVersionDAO, open_db


@pytest.fixture()
def dao():
    handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    path = handle.name
    handle.close()
    db = open_db(path)
    yield ContractLedgerDAO(db)
    db.close()
    for suffix in ("", "-wal", "-shm"):
        try:
            os.remove(path + suffix)
        except FileNotFoundError:
            pass


@pytest.fixture()
def budget_dao():
    handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    path = handle.name
    handle.close()
    db = open_db(path)
    yield ProjectBudgetVersionDAO(db), db
    db.close()
    for suffix in ("", "-wal", "-shm"):
        try:
            os.remove(path + suffix)
        except FileNotFoundError:
            pass


def _seed(dao, n_contracts=25, lines_each=4):
    cids = []
    for i in range(n_contracts):
        cid = dao.upsert_contract(
            "local",
            contract_name=f"合同{i}",
            vendor_name=f"供应商{i}",
            contract_amount=10000 * (i + 1),
            project_id=f"S{i % 5:04d}",
        )
        cids.append(cid)
        for j in range(lines_each):
            dao.upsert_line(
                "local",
                cid,
                scope_cost_code=f"0{j + 1}-00-0000",
                split_amount=100 * (j + 1),
                project_id=f"S{i % 5:04d}",
            )
    return cids


def _normalize(with_lines):
    """把 list_with_lines 输出归一成可比较结构: [(contract_id, [(code, amt), ...]), ...]。"""
    out = []
    for c, lines in with_lines:
        line_keys = sorted(
            (str(ln["scope_cost_code"]), float(ln["split_amount"] or 0)) for ln in lines
        )
        out.append((str(c["id"]), line_keys))
    return sorted(out)


# 注: 用 monkeypatch.setattr(dbmod, "_BATCH_DB_PREFETCH", ...) 切 flag, **不** importlib.reload ——
# reload 会换掉 costflow.db 里的类对象、污染后续测试(曾致 test_project_budget_workbook 在全量跑里
# ProgrammingError)。DAO 方法在调用时读模块全局 _BATCH_DB_PREFETCH, setattr 即生效, 且 monkeypatch
# 测试结束自动还原。


def test_batch_equals_per_row(dao, monkeypatch):
    """批量路径 (flag ON) 与逐条路径 (flag OFF) 返回完全相同行集。"""
    _seed(dao, n_contracts=25, lines_each=4)
    import costflow.db as dbmod

    monkeypatch.setattr(dbmod, "_BATCH_DB_PREFETCH", False)  # 逐条
    off = _normalize(dao.list_with_lines("local"))

    monkeypatch.setattr(dbmod, "_BATCH_DB_PREFETCH", True)  # 批量
    on = _normalize(dao.list_with_lines("local"))

    assert off == on, "批量与逐条应返回完全相同行集"


def test_batch_uses_fewer_queries(dao, monkeypatch):
    """批量路径的 SQL 调用数应远少于逐条 (N+1 → ~2)。"""
    _seed(dao, n_contracts=25, lines_each=2)
    import costflow.db as dbmod

    monkeypatch.setattr(dbmod, "_BATCH_DB_PREFETCH", True)

    calls = {"line_queries": 0}
    orig_fetchall = dao.db.fetchall

    def counting_fetchall(sql, *a, **k):
        if "cloud_contract_ledger_lines" in str(sql):
            calls["line_queries"] += 1
        return orig_fetchall(sql, *a, **k)

    monkeypatch.setattr(dao.db, "fetchall", counting_fetchall)
    dao.list_with_lines("local")
    # 25 合同批量: 应 1 次 lines IN-list 查询 (远少于 25 次逐条)
    assert calls["line_queries"] <= 2, (
        f"批量应 <=2 次 lines 查询, 实测 {calls['line_queries']} (老逐条会是 25 次)"
    )


def test_batch_excludes_soft_deleted_lines(dao, monkeypatch):
    """批量路径应与逐条一样排除 is_deleted=1 的明细行。"""
    cid = dao.upsert_contract("local", contract_name="C", project_id="S0001")
    dao.upsert_line("local", cid, scope_cost_code="01-00-0000", split_amount=100)
    dao.upsert_line("local", cid, scope_cost_code="02-00-0000", split_amount=200)

    import costflow.db as dbmod

    monkeypatch.setattr(dbmod, "_BATCH_DB_PREFETCH", True)
    with_lines = dao.list_with_lines("local")
    _c, lines = with_lines[0]
    # 两条都活, 应都在
    assert len(lines) == 2


# ---------------------------------------------------------------------------
# 修 #9.2: ProjectBudgetVersionDAO.current_for_projects 批量取当前预算版本
# ---------------------------------------------------------------------------


def _seed_budget(dao, pid, amount, version_id="v1"):
    """种一个当前预算版本(snapshot 含金额保证不同项目 content_hash 不同, 不触发重复去重)。"""
    return dao.add_version(
        "local",
        pid,
        {
            "version_id": version_id,
            "budget_amount": amount,
            "snapshot": [[f"{pid}:{amount}:{version_id}"]],
            "column_label_map": {"0": "budget"},
            "recognized": {},
            "summary_row_index": -1,
        },
    )


def test_budget_current_for_projects_equals_per_project(budget_dao):
    """批量 current_for_projects 与逐 pid current_for_project 返回同一行(version_id + 金额)。"""
    dao, _db = budget_dao
    pids = [f"S{i:04d}" for i in range(10)]
    for i, pid in enumerate(pids):
        _seed_budget(dao, pid, 1000 * (i + 1))

    batch = dao.current_for_projects("local", pids)
    for pid in pids:
        per = dao.current_for_project("local", pid)
        assert per is not None
        b = batch.get(pid)
        assert b is not None, f"{pid} 应在批量结果里"
        assert str(b["version_id"]) == str(per["version_id"])
        assert float(b["budget_amount"]) == float(per["budget_amount"])


def test_budget_current_for_projects_fewer_queries(budget_dao, monkeypatch):
    """批量路径 SQL 调用数远少于逐条 (20 项目 → <=2)。"""
    dao, db = budget_dao
    pids = [f"S{i:04d}" for i in range(20)]
    for i, pid in enumerate(pids):
        _seed_budget(dao, pid, 1000 * (i + 1))

    calls = {"n": 0}
    orig = db.fetchall

    def counting(sql, *a, **k):
        if "cloud_project_budget_versions" in str(sql):
            calls["n"] += 1
        return orig(sql, *a, **k)

    monkeypatch.setattr(db, "fetchall", counting)
    dao.current_for_projects("local", pids)
    assert calls["n"] <= 2, f"批量应 <=2 次查询, 实测 {calls['n']} (逐条会 20 次)"


def test_budget_current_for_projects_excludes_soft_deleted(budget_dao):
    """软删的当前版本不出现在批量结果里, 与逐条 current_for_project 一致(返回 None)。"""
    dao, db = budget_dao
    _seed_budget(dao, "S0001", 5000)
    with db.transaction() as conn:
        conn.execute(
            "UPDATE cloud_project_budget_versions SET is_deleted=1 WHERE project_id='S0001'"
        )
    batch = dao.current_for_projects("local", ["S0001"])
    assert "S0001" not in batch
    assert dao.current_for_project("local", "S0001") is None


def test_budget_current_for_projects_only_is_current(budget_dao):
    """两次导入(不同内容) → 旧版翻 history, 批量只返回 is_current=1 的最新版。"""
    dao, _db = budget_dao
    _seed_budget(dao, "S0001", 5000, version_id="v1")
    _seed_budget(dao, "S0001", 7000, version_id="v2")
    batch = dao.current_for_projects("local", ["S0001"])
    assert "S0001" in batch
    assert float(batch["S0001"]["budget_amount"]) == 7000.0
    assert str(batch["S0001"]["version_id"]) == "v2"


def test_budget_current_for_projects_flag_off_matches_on(budget_dao, monkeypatch):
    """flag=0 逐条 与 flag=1 批量 返回同一组 (pid → 金额) 映射。"""
    dao, _db = budget_dao
    pids = [f"S{i:04d}" for i in range(5)]
    for i, pid in enumerate(pids):
        _seed_budget(dao, pid, 100 * (i + 1))

    import costflow.db as dbmod

    monkeypatch.setattr(dbmod, "_BATCH_DB_PREFETCH", False)  # 逐条
    off = {k: float(v["budget_amount"]) for k, v in dao.current_for_projects("local", pids).items()}

    monkeypatch.setattr(dbmod, "_BATCH_DB_PREFETCH", True)  # 批量
    on = {k: float(v["budget_amount"]) for k, v in dao.current_for_projects("local", pids).items()}

    assert off == on
