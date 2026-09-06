"""同步硬化 第一步 (2026-06-17): 数据对账「一键全量补齐」(reconcile & converge)。

owner: 增量同步只传「改动」, 同步开通前/没接上的**存量**数据永远对不上(对账亮红灯)。本步把对账从
「只量差异」升级成「安全补缺口」: ① 全量 pull 把云端独有的拉下来(LWW 不覆盖本地更新的); ② 只把
「云端仍没有」的本地行上推(纯新增)。**绝不**用可能陈旧的本地行覆盖两边都有的云端行。

契约: ①reset_all_pull_watermarks 清零水位线; ②enqueue_missing_local_rows 只推云端缺的、跳过两边都有的;
③reconcile_and_converge 离线空转; ④端到端: 本地独有→推上去 / 云端独有→拉下来 / 两边都有→不重推。
"""

from __future__ import annotations

from costflow.db import open_db
from costflow.master_data_sync import LOCAL_ORG_ID
from costflow.services.sync_engine import MIRROR_ENTITIES, SyncEngine


class _FakeCloud:
    def __init__(self, remote=None):
        self.is_configured = True
        self.is_logged_in = True
        self.pushed: list = []
        self.remote = remote or {}

    def push_rows(self, table, rows):
        self.pushed.append((table, [dict(r) for r in rows]))
        # 真实地把推上来的行 upsert 进远端镜像 → 可断言云端最终收敛(墓碑/幸存都落地)。
        # split_rows 主键是 row_id(其余镜像表是 id), 按表选键否则会误当新行追加。
        store = self.remote.setdefault(table, [])
        key = "row_id" if table == "split_rows" else "id"
        for r in rows:
            kv = r.get(key)
            for i, ex in enumerate(store):
                if ex.get(key) == kv:
                    store[i] = dict(r)
                    break
            else:
                store.append(dict(r))
        return len(rows)

    def push_local_changes(self, progress=None):
        return 0

    def pull_rows(self, table, since=0.0):
        return [
            dict(r)
            for r in self.remote.get(table, [])
            if float(r.get("updated_at") or 0) >= float(since or 0)
        ]

    def pull_rows_columns(self, table, since=0.0, columns=("*",), *, page_size=1000, order_by=()):
        rows = [dict(r) for r in self.remote.get(table, [])]
        cols = list(columns or ())
        if cols and tuple(cols) != ("*",):
            rows = [{c: r.get(c) for c in cols} for r in rows]
        for key in reversed(list(order_by or ())):
            rows.sort(key=lambda r: str(r.get(key)))
        return rows

    def pull_remote_changes(self, progress=None):
        return (0, [])

    def remote_count(self, table, *, exclude_deleted=False, user_modified_only=False):
        rows = self.remote.get(table, [])
        if exclude_deleted:
            rows = [r for r in rows if int(r.get("is_deleted") or 0) == 0]
        if user_modified_only:
            rows = [r for r in rows if int(r.get("is_user_modified") or 0) == 1]
        return len(rows)


def _add_local_cost(db, wid="w1", name="张三"):
    db.execute(
        "INSERT INTO cloud_off_process_cost(id, org_id, payee, updated_at, revision, is_deleted) "
        "VALUES(?,?,?,?,1,0)",
        (wid, LOCAL_ORG_ID, name, "100.0"),
    )


def _remote_cost(wid="w9", name="李四", ts="200.0"):
    return {
        "id": wid,
        "org_id": LOCAL_ORG_ID,
        "payee": name,
        "updated_at": ts,
        "revision": 1,
        "is_deleted": 0,
    }


def test_reset_all_pull_watermarks_zeroes_them(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    eng = SyncEngine(_FakeCloud(), db)
    eng._set_pull_watermark("off_process_cost", 555.0)
    eng.reset_all_pull_watermarks()
    assert eng._pull_watermark("off_process_cost") == 0.0
    # 覆盖所有镜像实体, 不只一个。
    for etype in MIRROR_ENTITIES:
        assert eng._pull_watermark(etype) == 0.0
    db.close()


def test_enqueue_missing_pushes_cloud_absent_rows(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _add_local_cost(db, "w1")
    eng = SyncEngine(_FakeCloud(), db)  # 云端空 → w1 是云端缺的
    n = eng.enqueue_missing_local_rows()
    assert n == 1
    rows = db.fetchall("SELECT entity_type, entity_key FROM sync_queue")
    assert any(r["entity_type"] == "off_process_cost" and r["entity_key"] == "w1" for r in rows)
    db.close()


def test_enqueue_missing_skips_rows_present_on_both(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _add_local_cost(db, "w1")
    # 云端也有 w1 → 不该入队(避免用可能陈旧的本地覆盖)。
    eng = SyncEngine(_FakeCloud({"cloud_off_process_cost": [_remote_cost("w1")]}), db)
    n = eng.enqueue_missing_local_rows()
    assert n == 0
    rows = db.fetchall("SELECT COUNT(*) AS c FROM sync_queue WHERE entity_type='off_process_cost'")
    assert rows[0]["c"] == 0
    db.close()


def test_converge_offline_is_noop(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud()
    cloud.is_logged_in = False
    res = SyncEngine(cloud, db).reconcile_and_converge()
    assert res.get("status") == "offline"
    db.close()


def test_converge_pushes_local_only_and_pulls_cloud_only(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _add_local_cost(db, "w1", "张三")  # 本地独有
    cloud = _FakeCloud({"cloud_off_process_cost": [_remote_cost("w9", "李四")]})  # 云端独有
    res = SyncEngine(cloud, db).reconcile_and_converge()
    assert res.get("status") == "ok"
    # 本地独有的 w1 被推上去。
    pushed_cost_ids = {
        row["id"] for table, rows in cloud.pushed if table == "cloud_off_process_cost" for row in rows
    }
    assert "w1" in pushed_cost_ids
    # 云端独有的 w9 被拉下来。
    local_ids = {r["id"] for r in db.fetchall("SELECT id FROM cloud_off_process_cost")}
    assert "w9" in local_ids and "w1" in local_ids
    db.close()


def test_converge_does_not_repush_rows_on_both_sides(tmp_path):
    # 两边都有、且 id 已是确定性 target 的行(去重不动它)→ 不该被重推(无陈旧覆盖)。
    # 用确定性 id 隔离「补缺口不重推」这个契约, 避免与「随机 id 归一」纠缠。
    from costflow.schema import off_process_stable_id

    wid = off_process_stable_id("", "", None, "", "张三")
    db = open_db(str(tmp_path / "t.db"))
    _add_local_cost(db, wid, "张三")
    cloud = _FakeCloud({"cloud_off_process_cost": [_remote_cost(wid, "张三")]})
    SyncEngine(cloud, db).reconcile_and_converge()
    pushed_cost_ids = {
        row["id"] for table, rows in cloud.pushed if table == "cloud_off_process_cost" for row in rows
    }
    assert wid not in pushed_cost_ids
    db.close()


def test_reconcile_local_count_split_rows_only_manual(tmp_path):
    # 对账只数「该上云的」拆分行(手动 is_user_modified=1); 自动行各机重算不上云, 不算进对账,
    # 否则本机数万自动行 vs 云端永远对不上 = 假红灯。
    from costflow.db import SplitRowDAO
    from costflow.services.reconcile import _local_count

    db = open_db(str(tmp_path / "t.db"))
    SplitRowDAO(db).upsert_one(
        {
            "row_id": "m1",
            "record_id": 1,
            "level": 3,
            "sort_order": 0,
            "cost_code": "x",
            "split_amount": 1.0,
            "is_user_modified": 1,
        }
    )
    for i in range(5):
        SplitRowDAO(db).upsert_one(
            {
                "row_id": f"a{i}",
                "record_id": 1,
                "level": 3,
                "sort_order": i + 1,
                "cost_code": "x",
                "split_amount": 1.0,
                "is_user_modified": 0,
            }
        )
    assert _local_count(db, "split_rows") == 1  # 只数手动行, 5 条自动行不算
    db.close()


def test_enqueue_missing_only_pushes_manual_split_rows(tmp_path):
    # 铁律: split_rows 只同步用户手改行(is_user_modified=1); 自动拆分行各机重算、绝不上云。
    # 补缺口同样只补手动行。
    from costflow.db import SplitRowDAO

    db = open_db(str(tmp_path / "t.db"))
    SplitRowDAO(db).upsert_one(
        {
            "row_id": "r-man",
            "record_id": 1,
            "level": 3,
            "sort_order": 0,
            "cost_code": "06-11-0010",
            "split_amount": 1.0,
            "is_user_modified": 1,
        }
    )
    SplitRowDAO(db).upsert_one(
        {
            "row_id": "r-auto",
            "record_id": 1,
            "level": 3,
            "sort_order": 1,
            "cost_code": "06-11-0010",
            "split_amount": 2.0,
            "is_user_modified": 0,
        }
    )
    SyncEngine(_FakeCloud(), db).enqueue_missing_local_rows()  # 云端空
    keys = {
        r["entity_key"]
        for r in db.fetchall("SELECT entity_key FROM sync_queue WHERE entity_type='split_row'")
    }
    assert keys == {"r-man"}  # 只手动行入队, 自动行 r-auto 不入队
    db.close()


def _remote_split_manual(row_id="cm1", rec=1, amount=14350.0, ts="100.0"):
    return {
        "row_id": row_id,
        "org_id": LOCAL_ORG_ID,
        "record_id": rec,
        "parent_row_id": None,
        "level": 3,
        "sort_order": 0,
        "project_name": "P",
        "cost_code": "06-11-0010",
        "split_amount": amount,
        "is_user_modified": 1,
        "is_deleted": 0,
        "updated_at": ts,
        "revision": 1,
    }


def test_converge_pulls_cloud_only_manual_split_rows(tmp_path):
    # ★Bug5 守卫(owner 2026-06-26): 本机 0 手改拆分行, 云端有 1 手改行(is_user_modified=1) →
    # 「一键全量补齐」须把云端独有手改拆分行真正落到本机库, 裸 DB 本机数应到 1(对账才会一致)。
    # 真实库 -57 对不上是 dedup/身份漂移/孤儿等真实形态(取证脚本 diag_split_reconcile.py 分类),
    # 本测试钉「干净单行能拉到本机」这一基本能力, 防回归。
    from costflow.services.reconcile import _local_count

    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud({"split_rows": [_remote_split_manual("cm1")]})
    res = SyncEngine(cloud, db).reconcile_and_converge()
    assert res.get("status") == "ok"
    assert _local_count(db, "split_rows") == 1
    db.close()


def _add_local_split(db, row_id, *, is_user_modified, is_deleted=0, revision=1, rec=1):
    from costflow.db import SplitRowDAO

    SplitRowDAO(db).upsert_one(
        {
            "row_id": row_id,
            "record_id": rec,
            "level": 3,
            "sort_order": 0,
            "cost_code": "06-11-0010",
            "split_amount": 1.0,
            "is_user_modified": is_user_modified,
        }
    )
    db.execute(
        "UPDATE split_rows SET revision=?, is_deleted=?, org_id='local' WHERE row_id=?",
        (revision, is_deleted, row_id),
    )


def _cloud_manual_split(row_id, *, revision=1, ts="50.0", rec=1):
    return {
        "row_id": row_id,
        "org_id": LOCAL_ORG_ID,
        "record_id": rec,
        "level": 3,
        "sort_order": 0,
        "cost_code": "06-11-0010",
        "split_amount": 1.0,
        "is_user_modified": 1,
        "is_deleted": 0,
        "revision": revision,
        "updated_at": ts,
    }


def test_converge_demotes_stale_cloud_manual_split_row(tmp_path):
    # ★Bug5 核心修复守卫(owner 2026-06-26): 本机已把该手改行撤销回自动(is_user_modified=0, revision 更新),
    # 云端仍是有效手改 → 「一键全量补齐」应把本机降级态推上云, 使云端该行从手改集掉出, 对账收敛。
    db = open_db(str(tmp_path / "t.db"))
    _add_local_split(db, "r1", is_user_modified=0, revision=5)  # 本机已降级, 比云端新
    cloud = _FakeCloud({"split_rows": [_cloud_manual_split("r1", revision=1)]})
    res = SyncEngine(cloud, db).reconcile_and_converge()
    assert res.get("status") == "ok"
    assert int(res.get("demoted_stale") or 0) >= 1
    # 云端有效手改计数收敛到 0(那条被本机自动态覆盖)。
    assert cloud.remote_count("split_rows", exclude_deleted=True, user_modified_only=True) == 0
    # 本机未被云端旧手改复活(LWW 保护): 仍是自动。
    local = db.fetchone("SELECT is_user_modified FROM split_rows WHERE row_id='r1'")
    assert int(local["is_user_modified"] or 0) == 0
    db.close()


def test_demote_skips_when_local_absent(tmp_path):
    # 闸①: 云端有手改行但本机**没有**该 row_id → 绝不入队(不对未载入记录的行推删)。
    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud({"split_rows": [_cloud_manual_split("ghost")]})
    n = SyncEngine(cloud, db)._enqueue_demoted_cloud_manual_split_rows()
    assert n == 0
    rows = db.fetchall("SELECT COUNT(*) AS c FROM sync_queue WHERE entity_type='split_row'")
    assert rows[0]["c"] == 0
    db.close()


def test_demote_skips_when_local_revision_older(tmp_path):
    # 闸③: 本机降级态的 revision 比云端手改旧 → 不旧盖新(多机冲突由 LWW 仲裁, 此为兜底)。
    db = open_db(str(tmp_path / "t.db"))
    _add_local_split(db, "r3", is_user_modified=0, revision=2)  # 本机自动但 revision 旧
    cloud = _FakeCloud({"split_rows": [_cloud_manual_split("r3", revision=9)]})
    n = SyncEngine(cloud, db)._enqueue_demoted_cloud_manual_split_rows()
    assert n == 0
    db.close()


def test_demote_keeps_active_manual_row(tmp_path):
    # 闸②: 本机仍是有效手改(is_user_modified=1, 未删)→ 两边一致, 不动。
    db = open_db(str(tmp_path / "t.db"))
    _add_local_split(db, "r4", is_user_modified=1, revision=5)
    cloud = _FakeCloud({"split_rows": [_cloud_manual_split("r4", revision=1)]})
    n = SyncEngine(cloud, db)._enqueue_demoted_cloud_manual_split_rows()
    assert n == 0
    db.close()


def test_converge_if_needed_offline_is_noop(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud()
    cloud.is_logged_in = False
    res = SyncEngine(cloud, db).converge_if_needed()
    assert res.get("status") == "offline"
    db.close()


def test_converge_if_needed_aligned_skips_converge(tmp_path):
    # 本机与云端都为空 → 各表行数一致 → 只做普通增量 sync, 不跑补齐(轻量)。
    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud()
    res = SyncEngine(cloud, db).converge_if_needed()
    assert res.get("status") == "aligned" and res.get("converged") is False
    # 没有任何镜像行被推(对齐时不补缺)。
    assert all(table != "cloud_off_process_cost" for table, _rows in cloud.pushed)
    db.close()


def _remote_cost_full(wid, name="张三", trade="Framing", ts="100.0"):
    return {
        "id": wid,
        "org_id": LOCAL_ORG_ID,
        "payee": name,
        "cost_item": trade,
        "updated_at": ts,
        "revision": 1,
        "is_deleted": 0,
    }


def test_converge_dedups_cloud_duplicates_end_to_end(tmp_path):
    # 同步硬化 Phase B 收云端: 云端有 3 条同内容、不同随机 id 的工人(别机历史遗留), 本机原本没有。
    # 「一键全量补齐」应: 全量 pull 拉下 3 条 → 客户端按确定性标识归一(1 幸存 target + 3 墓碑)→ 推回
    # → 云端有效行收敛成 1。证明跨机重复能纯客户端收干净, 无需服务器 SQL。
    from costflow.schema import off_process_stable_id

    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud(
        {
            "cloud_off_process_cost": [
                _remote_cost_full("rand1"),
                _remote_cost_full("rand2"),
                _remote_cost_full("rand3"),
            ]
        }
    )
    res = SyncEngine(cloud, db).reconcile_and_converge()
    assert res.get("status") == "ok"
    target = off_process_stable_id("", "", None, "", "张三", "Framing")
    # 本机: 仅 1 条有效工人, id == 确定性 target。
    local_active = db.fetchall("SELECT id FROM cloud_off_process_cost WHERE COALESCE(is_deleted,0)=0")
    assert [r["id"] for r in local_active] == [target]
    # 云端: 有效行(is_deleted=0)收敛成 1 = target; 3 个随机 id 已成墓碑。
    assert cloud.remote_count("cloud_off_process_cost", exclude_deleted=True) == 1
    active_remote = [
        r for r in cloud.remote["cloud_off_process_cost"] if int(r.get("is_deleted") or 0) == 0
    ]
    assert [r["id"] for r in active_remote] == [target]
    tombstoned = [
        r["id"] for r in cloud.remote["cloud_off_process_cost"] if int(r.get("is_deleted") or 0) == 1
    ]
    assert set(tombstoned) == {"rand1", "rand2", "rand3"}
    db.close()


def test_converge_dedups_cloud_contracts_with_lines_end_to_end(tmp_path):
    # owner 实际数据形态: 云端有 2 份同内容、不同随机 id 的合同(各挂一条同额明细), 本机原本没有。
    # 「一键全量补齐」应把云端合同收敛成 1(确定性 target) + 明细重指并收敛成 1, 无孤儿。
    from costflow.schema import contract_stable_id

    def rc(cid):
        return {
            "id": cid,
            "org_id": LOCAL_ORG_ID,
            "contract_name": "Framing",
            "vendor_name": "Acme",
            "contract_amount": 77000,
            "project_id": "S1",
            "updated_at": "100.0",
            "revision": 1,
            "is_deleted": 0,
        }

    def rl(lid, cid):
        return {
            "id": lid,
            "org_id": LOCAL_ORG_ID,
            "contract_id": cid,
            "scope_cost_code": "06-11",
            "split_amount": 77000,
            "project_id": "S1",
            "updated_at": "100.0",
            "revision": 1,
            "is_deleted": 0,
        }

    db = open_db(str(tmp_path / "t.db"))
    cloud = _FakeCloud(
        {
            "cloud_contract_ledger": [rc("c1"), rc("c2")],
            "cloud_contract_ledger_lines": [rl("l1", "c1"), rl("l2", "c2")],
        }
    )
    SyncEngine(cloud, db).reconcile_and_converge()
    ct = contract_stable_id("S1", "Framing", "Acme", 77000)
    # 云端合同: 有效行收敛成 1 = target。
    assert cloud.remote_count("cloud_contract_ledger", exclude_deleted=True) == 1
    active_c = [
        r for r in cloud.remote["cloud_contract_ledger"] if int(r.get("is_deleted") or 0) == 0
    ]
    assert [r["id"] for r in active_c] == [ct]
    # 云端明细: 有效行收敛成 1, contract_id 重指到幸存合同(无孤儿)。
    active_l = [
        r for r in cloud.remote["cloud_contract_ledger_lines"] if int(r.get("is_deleted") or 0) == 0
    ]
    assert len(active_l) == 1 and active_l[0]["contract_id"] == ct
    db.close()


def test_converge_if_needed_mismatch_triggers_converge(tmp_path):
    # 本机有 w1、云端没有 → 行数对不上 → 自动跑安全补齐, 把 w1 推上去。
    db = open_db(str(tmp_path / "t.db"))
    _add_local_cost(db, "w1")
    cloud = _FakeCloud()  # 云端空 → off_process_cost 1 vs 0 对不上
    res = SyncEngine(cloud, db).converge_if_needed()
    assert res.get("status") == "converged" and res.get("converged") is True
    pushed_cost_ids = {
        row["id"] for table, rows in cloud.pushed if table == "cloud_off_process_cost" for row in rows
    }
    assert "w1" in pushed_cost_ids
    db.close()
