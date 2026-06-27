"""S5「cell_state 迁 Lane B 镜像」的『每格不丢』字节 oracle —— 两机端到端演练。

# 背景(S5)
``cell_state`` 是 owner 最大数据表(~2.6 万格: 单元格手改 + 计入动态), 原走 **Lane A**
(``cloud.push_local_changes`` / ``pull_remote_changes`` 的 ``updated_at`` 时间戳差量推拉, ~110 行专用
代码)。S5 把它**迁成标准镜像表**走 Lane B changes-feed(同步键 ``(record_id, column)``, 只手改格
``is_user_modified=1`` 入队), 从而可退役 Lane A。迁移**绝不能丢任何一格**(铁律)。

# 这个文件做什么
照 ``test_multimachine_sync_drill`` 的「忠实复刻服务器 + 两台已武装本地库」范式, 在 **flag 开
(COSTFLOW_CELL_STATE_MIRROR=1)** 下断言 Lane B 对 cell_state 每格不丢:
  * 场景1: A 设值 → push → B pull → **B 该格 value 与 A 逐字节相同**;
  * 场景2: A 改值(覆盖) → B 收到新值, 旧值不残留;
  * 场景3: A 软删(is_deleted=1) → B 见删;
  * 场景4: A/B 并发改同一格 → 服务器 LWW 后改赢 + 先改方留底冲突箱(对齐 Lane A 语义, 不静默丢);
  * 场景5: **逐格全表扫描 oracle** —— 多格(含数值型文本 '00'/'0'、空串、软删)A→B 后
    **每格 (record_id, column) 的 value/is_deleted 都不丢不错**, 与 A 端逐字节一致;
  * 场景6: 拉下来的云端格存为 ``is_user_modified=0``(对齐 Lane A; 否则被误当本机手改 → 拒后续云端更新/乒乓);
  * 场景7: 已推手改格被远端较新值覆盖 → **护栏保留本地手改 + 落冲突箱**(与 Lane A 等价, 不静默盖)。

# ★flag import-time 处理
``COSTFLOW_CELL_STATE_MIRROR`` 在 ``sync_engine`` import 时读一次决定 cell_state 是否进
``MIRROR_ENTITIES``。本模块在**任何 import 前**置环境变量, 再 ``importlib.reload(sync_engine)`` 确保
``cell_state`` 在 ``MIRROR_ENTITIES`` 内、且 db 开库时给 cell_state 挂上 outbox 触发器。
"""

from __future__ import annotations

# ★flag 隔离铁律: COSTFLOW_CELL_STATE_MIRROR 在 sync_engine **import 时**读一次(见 sync_engine.py:130)。
#   若在模块顶层就 os.environ+reload 翻开 flag, 这副作用会在**收集阶段**全局污染 sync_engine, 致同进程
#   后跑的 test_sync_engine 等 Lane A 用例(默认 flag 关)误判失败。故**不在 import 时翻 flag**, 改由下面
#   module-scoped autouse fixture 在本模块**所有 test 之前**翻开、**全部跑完后还原成关**(yield 前 setup /
#   yield 后 teardown), 把 flag-on 严格限制在本模块生命周期内。
import importlib
import os
import time

import pytest

import costflow.services.sync_engine as se
from costflow.db import CellStateDAO, ConflictLogDAO, Database

# 这些名字由 _flag_on fixture 在 setup 阶段(本模块首个 test 前)重绑到 flag-on 后的 sync_engine。import 时
# 先占位(flag 可能关), 真正取值在 fixture 里——所有 test 函数体执行时 fixture 已跑过 setup, 故拿到 flag-on 值。
SyncEngine = se.SyncEngine
MIRROR_ENTITIES = se.MIRROR_ENTITIES
_KEYCOLS: dict = {}


@pytest.fixture(scope="module", autouse=True)
def _flag_on():
    """本模块所有 test 之前翻开 COSTFLOW_CELL_STATE_MIRROR + reload sync_engine(cell_state 进
    MIRROR_ENTITIES), 跑完后还原成关 + 清环境变量。把 flag-on 副作用严格限制在本模块内, 零漏到别模块。"""
    global se, SyncEngine, MIRROR_ENTITIES, _KEYCOLS
    prev = os.environ.get("COSTFLOW_CELL_STATE_MIRROR")
    os.environ["COSTFLOW_CELL_STATE_MIRROR"] = "1"
    se = importlib.reload(se)
    assert se.CELL_STATE_MIRROR is True, "flag 应已开（cell_state 走 Lane B）"
    assert "cell_state" in se.MIRROR_ENTITIES, "cell_state 应进 MIRROR_ENTITIES"
    SyncEngine = se.SyncEngine
    MIRROR_ENTITIES = se.MIRROR_ENTITIES
    _KEYCOLS = {m.table: m.key_cols for m in MIRROR_ENTITIES.values()}
    yield
    # 还原: 清 flag(或恢复原值)+ reload 读回默认关 → cell_state 退出 MIRROR_ENTITIES, 后续模块零影响。
    if prev is None:
        os.environ.pop("COSTFLOW_CELL_STATE_MIRROR", None)
    else:
        os.environ["COSTFLOW_CELL_STATE_MIRROR"] = prev
    importlib.reload(se)


def _to_float_safe(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


class _FakeServer:
    """忠实复刻服务器: 存全部镜像表 + 盖服务器 updated_at + 按各表主键 + 水位线 pull。

    ★cell_state OCC 口径(对齐 admin_service/cloud_cell_state_mirror.sql): cell_state **不挂** OCC
    cf_reject_stale_write(它不在 sync_hardening.sql 的 handshake 白名单)→ 走纯「后写赢」墙钟 LWW。
    故本假服务器对 cell_state / split_rows **不做** revision OCC 拒写, 与真服务器一致; 其余握手白名单
    表仍按 revision OCC 拒陈旧写(与 test_multimachine_sync_drill 同款)。
    """

    is_configured = True
    is_logged_in = True

    #: 服务器侧不挂 OCC 的表（走纯墙钟 LWW, 与客户端 _WALL_CLOCK_ONLY_TABLES 对齐）。
    _NO_OCC_TABLES = frozenset({"cell_state", "split_rows"})

    def __init__(self):
        self.t: dict = {}  # table -> {key_tuple: row}
        # ★服务器时钟用**真实 epoch** 基准 + 严格递增: cell_state 本地经 CellStateDAO.upsert 写真 epoch
        #   时间戳, 真服务器 cf_stamp_server_time 也盖真服务器时间(arrival 时刻, 晚于编辑时刻)。故假服务器
        #   时钟须与本地 epoch 同量纲, 否则墙钟 LWW 用 1000 基小数会被本地 epoch 大数恒判「本地更新」→ 远端
        #   永远 skipped_stale、护栏/收敛分支测不到(与真实跨机行为不符)。每次 _now 步进保证「后到的写时间
        #   戳更大」(LWW 后写赢); 步进 0.001 模拟 arrival 紧贴编辑、又严格大于上一条服务器戳。
        self.clock = time.time()

    def _now(self, incoming=0.0):
        # arrival 时刻必严格大于「自己上一条戳」**和**「这条客户端写时间戳」(服务器晚于客户端写)。
        # 这样跨机 LWW 确定性: 后 push 的行其服务器戳必更大 → 后写赢; 也消除真实 wall-clock 抖动致的偶发
        # 相等/倒序(本地 CellStateDAO.upsert 与 time.time() 极接近)。
        base = max(self.clock, float(incoming or 0.0))
        self.clock = base + 0.001
        return str(self.clock)

    def _key(self, table, row):
        return tuple(str(row.get(c)) for c in _KEYCOLS[table])

    def push_rows(self, table, rows):
        store = self.t.setdefault(table, {})
        occ = table not in self._NO_OCC_TABLES
        for r in rows:
            k = self._key(table, r)
            cur = store.get(k)
            nr = dict(r)
            if (
                occ
                and cur is not None
                and nr.get("revision") is not None
                and cur.get("revision") is not None
            ):
                if int(nr.get("revision") or 0) <= int(cur.get("revision") or 0):
                    raise RuntimeError(f"stale write (occ): {table} {k}")
            nr["updated_at"] = self._now(_to_float_safe(r.get("updated_at")))  # A2: 服务器盖时间戳
            store[k] = nr
        return len(rows)

    def pull_rows(self, table, since=0.0):
        return self.pull_rows_columns(table, since, ("*",), order_by=_KEYCOLS.get(table, ()))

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

    def any_changes_since(self, watermarks):
        return None  # 预检不可用 → 调用方 fail-safe 全量 pull

    def pull_remote_changes(self, progress=None):
        return (0, [])

    def push_local_changes(self, progress=None):
        return 0


def _machine(tmp_path, name):
    db = Database(str(tmp_path / name))
    db.set_outbox_enabled(True)  # 武装 outbox 触发器（cell_state 只对 is_user_modified=1 开火）
    return db


def _drain(engine, rounds=5):
    for _ in range(rounds):
        engine.push()


def _set_cell(db, rid, col, value, *, source="user"):
    """经 CellStateDAO 写一格（user → is_user_modified=1 → outbox 入队; cloud → =0 不入队）。"""
    CellStateDAO(db).upsert(rid, col, value, source=source)


def _soft_delete_cell(db, rid, col):
    """软删一格: is_deleted=1 且保持 is_user_modified=1（手改态才入队 Lane B）。提版 + 提时钟。"""
    db.execute(
        "UPDATE cell_state SET is_deleted=1, is_user_modified=1, "
        "updated_at=(SELECT COALESCE(MAX(updated_at),0)+1 FROM cell_state) "
        "WHERE record_id=? AND column=?",
        (rid, col),
    )


def _cell(db, rid, col):
    return db.fetchone(
        "SELECT value, is_deleted, is_user_modified FROM cell_state WHERE record_id=? AND column=?",
        (rid, col),
    )


# ---- 场景0: 健全性 —— 触发器只对手改格开火 -------------------------------
def test_cell_state_outbox_only_fires_for_user_edits(tmp_path):
    db = _machine(tmp_path, "A.db")
    _set_cell(db, 1, "c1", "v", source="user")  # 入队
    _set_cell(db, 2, "c2", "r", source="cloud")  # 刷新态, 不入队
    q = db.fetchall("SELECT entity_key FROM sync_queue WHERE entity_type='cell_state'")
    assert {r["entity_key"] for r in q} == {"1:c1"}, "只手改格入 Lane B 队列"
    db.close()


# ---- 场景1: A 设值 → B pull → 逐字节相同 ----------------------------------
def test_cell_state_set_value_syncs_A_to_B_byte_for_byte(tmp_path):
    srv = _FakeServer()
    dbA, dbB = _machine(tmp_path, "A.db"), _machine(tmp_path, "B.db")
    engA, engB = SyncEngine(srv, dbA), SyncEngine(srv, dbB)
    _set_cell(dbA, 42, "动态成本", "是", source="user")
    engA.push()
    engB.pull()
    rb = _cell(dbB, 42, "动态成本")
    assert rb is not None and rb["value"] == "是", "B 该格 value 应与 A 逐字节相同"
    assert int(rb["is_deleted"] or 0) == 0
    dbA.close()
    dbB.close()


# ---- 场景2: A 改值(覆盖) → B 收新值, 旧值不残留 --------------------------
def test_cell_state_edit_overwrite_propagates(tmp_path):
    srv = _FakeServer()
    dbA, dbB = _machine(tmp_path, "A.db"), _machine(tmp_path, "B.db")
    engA, engB = SyncEngine(srv, dbA), SyncEngine(srv, dbB)
    _set_cell(dbA, 7, "col", "first", source="user")
    engA.push()
    engB.pull()
    assert _cell(dbB, 7, "col")["value"] == "first"
    # A 改成新值, 再推; B 拉到新值。
    _set_cell(dbA, 7, "col", "second", source="user")
    engA.push()
    engB.pull()
    assert _cell(dbB, 7, "col")["value"] == "second", "B 应收到覆盖后的新值, 旧值不残留"
    dbA.close()
    dbB.close()


# ---- 场景3: A 软删(is_deleted=1) → B 见删 --------------------------------
def test_cell_state_soft_delete_propagates(tmp_path):
    srv = _FakeServer()
    dbA, dbB = _machine(tmp_path, "A.db"), _machine(tmp_path, "B.db")
    engA, engB = SyncEngine(srv, dbA), SyncEngine(srv, dbB)
    _set_cell(dbA, 9, "col", "live", source="user")
    engA.push()
    engB.pull()
    assert int(_cell(dbB, 9, "col")["is_deleted"] or 0) == 0
    # A 软删 → 推 → B 见删
    _soft_delete_cell(dbA, 9, "col")
    engA.push()
    engB.pull()
    rb = _cell(dbB, 9, "col")
    assert rb is not None and int(rb["is_deleted"] or 0) == 1, "软删应作为 tombstone 传播到 B"
    dbA.close()
    dbB.close()


# ---- 场景4: A/B 并发改同一格 → 后改赢 + 先改留底冲突箱(对齐 Lane A) -------
def test_cell_state_concurrent_edit_later_wins_loser_kept(tmp_path):
    srv = _FakeServer()
    dbA, dbB = _machine(tmp_path, "A.db"), _machine(tmp_path, "B.db")
    engA, engB = SyncEngine(srv, dbA), SyncEngine(srv, dbB)
    # 共同起点
    _set_cell(dbA, 100, "col", "orig", source="user")
    engA.push()
    engB.pull()
    assert _cell(dbB, 100, "col")["value"] == "orig"
    # 两台离线各改同一格
    _set_cell(dbA, 100, "col", "A-val", source="user")
    _set_cell(dbB, 100, "col", "B-val", source="user")
    engA.push()  # A 先推（服务器先得 A-val）
    engB.push()  # B 后推（服务器墙钟 LWW → B-val 赢, cell_state 无 OCC 故直接接受）
    srv_row = srv.fetch_one("cell_state", org_id="local", record_id=100, column="col")
    assert srv_row["value"] == "B-val", "后改 B 应为服务器最终值（墙钟 LWW）"
    # A 拉 → 见 B-val 较新, 但 A 本地是已推手改格（不在 pending）→ 护栏保留本地 A-val + 落冲突箱
    engA.pull()
    assert _cell(dbA, 100, "col")["value"] == "A-val", "A 本地手改不被静默覆盖（对齐 Lane A）"
    assert ConflictLogDAO(dbA).unresolved_count() >= 1, "被覆盖的先改值应留底冲突箱（不丢格）"
    dbA.close()
    dbB.close()


# ---- 场景5: 逐格全表 oracle —— 每格 value/is_deleted 不丢不错 -------------
def test_cell_state_full_table_oracle_every_cell_intact(tmp_path):
    srv = _FakeServer()
    dbA, dbB = _machine(tmp_path, "A.db"), _machine(tmp_path, "B.db")
    engA, engB = SyncEngine(srv, dbA), SyncEngine(srv, dbB)
    # 多格: 含数值型文本('00' vs '0' 不可强转判等)、空串、中文、软删, 覆盖各种字节边界。
    cells = [
        (1, "c", "00"),
        (1, "d", "0"),
        (2, "c", ""),  # 空串
        (2, "动态", "是"),
        (3, "金额", "12345.67"),
        (4, "note", "包含:冒号 与空格"),
        (5, "x", "5.0"),
        (5, "y", "5"),
    ]
    for rid, col, val in cells:
        _set_cell(dbA, rid, col, val, source="user")
    # 一格软删
    _soft_delete_cell(dbA, 4, "note")
    _drain(engA)
    for _ in range(5):
        engB.pull()
    # 逐格断言: B 的每格 value/is_deleted 与 A 完全一致（A 是真相源）。
    a_cells = dbA.fetchall(
        "SELECT record_id, column, value, COALESCE(is_deleted,0) AS d FROM cell_state "
        "WHERE is_user_modified=1 ORDER BY record_id, column"
    )
    assert len(a_cells) == len(cells), "A 应有全部手改格"
    for ar in a_cells:
        br = _cell(dbB, ar["record_id"], ar["column"])
        assert br is not None, f"格 ({ar['record_id']},{ar['column']}) 在 B 缺失（丢格!）"
        assert (br["value"] or "") == (ar["value"] or ""), (
            f"格 ({ar['record_id']},{ar['column']}) value 不一致: "
            f"A={ar['value']!r} B={br['value']!r}"
        )
        assert int(br["is_deleted"] or 0) == int(ar["d"] or 0), (
            f"格 ({ar['record_id']},{ar['column']}) is_deleted 不一致"
        )
    dbA.close()
    dbB.close()


# ---- 场景6: 拉下来的云端格存为 is_user_modified=0(对齐 Lane A, 不被误当本机手改) ----
def test_cell_state_pulled_cell_marked_not_user_modified(tmp_path):
    """★关键不变量: 接收方落地远端格必须 is_user_modified=0(云端来源), 否则后续:
    ①本机护栏误把它当「我的手改」拒绝下一次云端更新(真实编辑被挡)、②它会被误推回云端(乒乓)。
    对齐 Lane A(cloud.pull_remote_changes 写 is_user_modified=0)。"""
    srv = _FakeServer()
    dbA, dbB = _machine(tmp_path, "A.db"), _machine(tmp_path, "B.db")
    engA, engB = SyncEngine(srv, dbA), SyncEngine(srv, dbB)
    _set_cell(dbA, 300, "col", "v1", source="user")
    engA.push()
    engB.pull()
    rb = _cell(dbB, 300, "col")
    assert rb["value"] == "v1"
    assert int(rb["is_user_modified"] or 0) == 0, (
        "B 拉下来的云端格应 is_user_modified=0(不是 B 的手改)"
    )
    # 它不该被 B 误推回云端（B 没碰过它 → 队列里没有这格）。
    q = dbB.fetchall("SELECT entity_key FROM sync_queue WHERE entity_type='cell_state'")
    assert "300:col" not in {r["entity_key"] for r in q}, "拉下来的云端格不该被本机误推回(乒乓)"
    # A 再改 → B 拉到新值(因 B 本地是云端格非手改 → 护栏不挡, 正常 LWW 跟随)。
    _set_cell(dbA, 300, "col", "v2", source="user")
    engA.push()
    engB.pull()
    assert _cell(dbB, 300, "col")["value"] == "v2", "云端格应跟随后续云端更新(护栏只护本机真手改)"
    dbA.close()
    dbB.close()


# ---- 场景7: 已推手改格被远端较新覆盖 → 护栏保留 + 冲突箱(Lane A 等价) -----
def test_cell_state_pushed_user_cell_not_silently_overwritten(tmp_path):
    srv = _FakeServer()
    dbA, dbB = _machine(tmp_path, "A.db"), _machine(tmp_path, "B.db")
    engA, engB = SyncEngine(srv, dbA), SyncEngine(srv, dbB)
    # 共同起点 + A 已推自己的手改 A-edit。
    _set_cell(dbA, 200, "col", "A-edit", source="user")
    engA.push()
    engB.pull()  # B 拉到 A-edit(B 本地 is_user_modified=0)
    # B 独立改成 B-edit2 并推 → 服务器最终是 B-edit2(墙钟更晚)。
    _set_cell(dbB, 200, "col", "B-edit2", source="user")
    engB.push()
    # A 拉: 服务器 B-edit2 较新, 但 A 本地 A-edit 是**本机已推手改格**(is_user_modified=1, 不在 pending)
    # → 护栏保留 A-edit + 落冲突箱(对齐 Lane A: 用户手改永不被静默盖)。
    n0 = ConflictLogDAO(dbA).unresolved_count()
    engA.pull()
    assert _cell(dbA, 200, "col")["value"] == "A-edit", "已推手改格不被远端较新值静默覆盖"
    assert ConflictLogDAO(dbA).unresolved_count() > n0, "远端较新覆盖手改格应落冲突箱(不丢格)"
    dbA.close()
    dbB.close()
