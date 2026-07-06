"""同步根治「完工铁证 #3」—— 端到端两机演练(经真实 push/pull/converge + 内容对账)。

不同于 test_occ_multimachine_drill(只在 worker_master 上演练握手), 本演练用一个**忠实复刻服务器**
(OCC 拒陈旧写 + A2 服务器盖 updated_at + 存全部镜像表 + 按水位线 pull + fetch_one + 分页列拉)的假
PostgREST, 两台**已武装**本地库共享它, 走 SyncEngine 的真实 push()/pull(), 覆盖:
- 场景1: **两个原始漏洞之一**——【成本汇总】视角自定义格(裸 INSERT cloud_custom_cell_values)A 改 → B 见。
- 场景2: 主数据创建 + **软删 tombstone** 传播(A 建供应商→B 见; A 删→B 见删)。
- 场景3: **并发改同一行**(项目主数据)→ 云端默认赢 + 本地草稿留底 + 显式覆盖后双方收敛。
- 场景4: **内容对账端到端**——推送后一致; 改而不推 → content_reconcile 抓 rev_mismatch。
证明 owner 三大关切(改了没同步 / 同数不同内容 / 旧本地值覆盖新云端)在真实同步循环里都过关。
"""

from __future__ import annotations

import pytest

from costflow.db import ConflictLogDAO, Database
from costflow.services.conflict_resolution import force_local_over_cloud
from costflow.services.reconcile import content_reconcile
from costflow.services.sync_engine import MIRROR_ENTITIES, SyncEngine

pytestmark = pytest.mark.slow

_KEYCOLS = {m.table: m.key_cols for m in MIRROR_ENTITIES.values()}


class _FakeServer:
    """忠实复刻服务器: OCC 拒陈旧写 + 盖服务器 updated_at + 存全部镜像表(按各表主键)。"""

    is_configured = True
    is_logged_in = True

    def __init__(self):
        self.t: dict = {}  # table -> {key_tuple: row}
        self.clock = 1000.0

    def _now(self):
        self.clock += 1.0
        return str(self.clock)

    def _key(self, table, row):
        return tuple(str(row.get(c)) for c in _KEYCOLS[table])

    def push_rows(self, table, rows):
        store = self.t.setdefault(table, {})
        for r in rows:
            k = self._key(table, r)
            cur = store.get(k)
            nr = dict(r)
            if (
                cur is not None
                and nr.get("revision") is not None
                and cur.get("revision") is not None
            ):
                if int(nr.get("revision") or 0) <= int(cur.get("revision") or 0):
                    raise RuntimeError(f"stale write (occ): {table} {k}")
            nr["updated_at"] = self._now()  # A2: 服务器盖时间戳
            store[k] = nr
        return len(rows)

    def pull_rows(self, table, since=0.0):
        return [
            dict(r)
            for r in self.t.get(table, {}).values()
            if float(r.get("updated_at") or 0) >= float(since or 0)
        ]

    def fetch_one(self, table, **eq):
        k = tuple(str(eq.get(c)) for c in _KEYCOLS[table])
        r = self.t.get(table, {}).get(k)
        return dict(r) if r else None

    def pull_rows_columns(self, table, since=0.0, columns=("*",), page_size=1000, order_by=()):
        rows = [
            dict(r)
            for r in self.t.get(table, {}).values()
            if float(r.get("updated_at") or 0) >= float(since or 0)
        ]
        if order_by:
            rows.sort(key=lambda x: tuple(str(x.get(c)) for c in order_by))
        if tuple(columns) == ("*",):
            return rows
        return [{c: r.get(c) for c in columns} for r in rows]

    def remote_count(self, table, *, exclude_deleted=False, user_modified_only=False):
        rows = list(self.t.get(table, {}).values())
        if exclude_deleted:
            rows = [r for r in rows if int(r.get("is_deleted") or 0) == 0]
        if user_modified_only:
            rows = [r for r in rows if int(r.get("is_user_modified") or 0) == 1]
        return len(rows)

    def pull_remote_changes(self, progress=None):
        return (0, [])

    def push_local_changes(self, progress=None):
        return 0


def _machine(tmp_path, name):
    db = Database(str(tmp_path / name))
    db.set_outbox_enabled(True)  # 模拟已接入云同步 → 触发器武装
    return db


def _drain(engine, rounds=5):
    for _ in range(rounds):
        engine.push()


# ---- 场景1: 原始漏洞——成本汇总自定义格端到端同步 -------------------------
def test_drill_cost_summary_custom_cell_syncs_A_to_B(tmp_path):
    srv = _FakeServer()
    dbA, dbB = _machine(tmp_path, "A.db"), _machine(tmp_path, "B.db")
    engA, engB = SyncEngine(srv, dbA), SyncEngine(srv, dbB)
    # HOLE1 路径: 裸 INSERT 成本汇总自定义格(旧版漏入队→永不上云)。现触发器入队→推→拉。
    dbA.execute(
        "INSERT INTO cloud_custom_cell_values(org_id, view_key, row_key, column_key, value, "
        "updated_at, revision, is_deleted) VALUES('local','cost_summary','S0001','custom_1','HELLO','1.0',1,0)"
    )
    engA.push()
    engB.pull()
    row = dbB.fetchone(
        "SELECT value FROM cloud_custom_cell_values WHERE view_key='cost_summary' "
        "AND row_key='S0001' AND column_key='custom_1' AND COALESCE(is_deleted,0)=0"
    )
    assert row is not None and row["value"] == "HELLO", "成本汇总自定义格(旧洞)应端到端同步到 B"
    dbA.close()
    dbB.close()


# ---- 场景2: 主数据创建 + 软删 tombstone 传播 ------------------------------
def test_drill_master_create_and_soft_delete_propagate(tmp_path):
    srv = _FakeServer()
    dbA, dbB = _machine(tmp_path, "A.db"), _machine(tmp_path, "B.db")
    engA, engB = SyncEngine(srv, dbA), SyncEngine(srv, dbB)
    dbA.execute(
        "INSERT INTO cloud_vendor_master(org_id, vendor_id, vendor_name, updated_at, revision, is_deleted) "
        "VALUES('local','V1','Acme','1.0',1,0)"
    )
    engA.push()
    engB.pull()
    assert (
        dbB.fetchone("SELECT vendor_name FROM cloud_vendor_master WHERE vendor_id='V1'")[
            "vendor_name"
        ]
        == "Acme"
    ), "创建应同步到 B"

    dbA.execute(
        "UPDATE cloud_vendor_master SET is_deleted=1, revision=revision+1, updated_at='2.0' WHERE vendor_id='V1'"
    )
    engA.push()
    engB.pull()
    assert (
        int(
            dbB.fetchone("SELECT is_deleted FROM cloud_vendor_master WHERE vendor_id='V1'")[
                "is_deleted"
            ]
        )
        == 1
    ), "软删应作为 tombstone 传播到 B"
    dbA.close()
    dbB.close()


# ---- 场景3: 并发改同一行 → 云端默认赢 + 显式覆盖 + 收敛(完整 push/pull) ----
def test_drill_concurrent_master_edit_cloud_wins_until_explicit_overwrite(tmp_path):
    srv = _FakeServer()
    dbA, dbB = _machine(tmp_path, "A.db"), _machine(tmp_path, "B.db")
    engA, engB = SyncEngine(srv, dbA), SyncEngine(srv, dbB)
    # A 建项目, 推上; B 拉到共同起点
    dbA.execute(
        "INSERT INTO cloud_project_master(org_id, project_id, project_name, updated_at, revision, is_deleted) "
        "VALUES('local','P1','orig','1.0',1,0)"
    )
    engA.push()
    engB.pull()
    assert (
        dbB.fetchone("SELECT project_name FROM cloud_project_master WHERE project_id='P1'")
        is not None
    )

    # 两台离线各改同一行
    dbA.execute(
        "UPDATE cloud_project_master SET project_name='A-name', revision=revision+1, updated_at='2.0' WHERE project_id='P1'"
    )
    dbB.execute(
        "UPDATE cloud_project_master SET project_name='B-name', revision=revision+1, updated_at='2.0' WHERE project_id='P1'"
    )
    engA.push()  # A 先推成功
    _drain(engB)  # B 被拒 → 显示采用 A-name, B-name 留作冲突草稿

    srv_row = srv.fetch_one("cloud_project_master", org_id="local", project_id="P1")
    assert srv_row["project_name"] == "A-name", "陈旧 B 写不应自动覆盖云端 A"
    assert ConflictLogDAO(dbB).unresolved_count() >= 1, "B-name 本地草稿应留底"
    blob = " ".join((c.get("payload_json") or "") for c in ConflictLogDAO(dbB).unresolved())
    assert "A-name" in blob and "B-name" in blob, "留底应同时含云端行与本地草稿"

    c = ConflictLogDAO(dbB).unresolved()[0]
    assert force_local_over_cloud(dbB, c, resolved_by="tester") is True
    _drain(engB)
    srv_row = srv.fetch_one("cloud_project_master", org_id="local", project_id="P1")
    assert srv_row["project_name"] == "B-name", "显式覆盖后 B 才成为服务器最终值"

    engA.pull()  # A 再拉 → 收敛到 B-name
    assert (
        dbA.fetchone("SELECT project_name FROM cloud_project_master WHERE project_id='P1'")[
            "project_name"
        ]
        == "B-name"
    ), "A 应收敛到后改者 B 的值"
    dbA.close()
    dbB.close()


# ---- 场景4: 内容对账端到端——推后一致, 改而不推则抓到 ---------------------
def test_drill_content_reconcile_clean_then_detects_unpushed_edit(tmp_path):
    srv = _FakeServer()
    dbA = _machine(tmp_path, "A.db")
    engA = SyncEngine(srv, dbA)
    dbA.execute(
        "INSERT INTO cloud_vendor_master(org_id, vendor_id, vendor_name, updated_at, revision, is_deleted) "
        "VALUES('local','V1','Acme','1.0',1,0)"
    )
    engA.push()
    bad = [r for r in content_reconcile(srv, dbA) if not r.match]
    assert not bad, (
        f"推送后内容对账应全一致, 却有: {[(r.table, r.rev_mismatch, r.local_only) for r in bad]}"
    )

    # 改而**不推**(模拟漏同步)→ 内容对账应抓到 rev_mismatch
    dbA.execute(
        "UPDATE cloud_vendor_master SET vendor_name='changed', revision=revision+1, updated_at='9.0' WHERE vendor_id='V1'"
    )
    vm = next(r for r in content_reconcile(srv, dbA) if r.table == "cloud_vendor_master")
    assert vm.rev_mismatch == ["V1"], "未推的本地改动应被内容对账抓到(同数不同内容)"
    dbA.close()
