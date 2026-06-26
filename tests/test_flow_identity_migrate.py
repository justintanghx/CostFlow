"""R1b 流程身份迁移**落库** migrate_identities 正确性(重导取数正确性·缺口A)。

立场同 R1a: 漏配可接受、错配不可接受。这里验证落库机制本身:
- 高把握配对 → 把旧 record_id 上的用户手改(cell_state / 手改拆分行 / 修改记录)整体搬到新 record_id;
- **split_rows 的 row_id/parent_row_id 前缀一起改写**(record_id 嵌在 row_id 前缀, 漏改 = 拆分行脱父→错算);
- 只迁**用户手改**(is_user_modified=1)拆分行, 自动行留原地(新流程重拆时自会重生成);
- cell_state 主键冲突时迁移的用户手改胜出(防御);
- record_ids_with_user_data 只收真有手改的; 空 plan 零动作; 不同收款方不迁(手改留旧, 不张冠李戴)。
"""

from __future__ import annotations

from costflow.db import AdjustmentLogDAO, CellStateDAO, SplitRowDAO, open_db
from costflow.schema import record_id_for_key
from costflow.services.flow_identity import (
    IdentityMatch,
    IdentityPlan,
    align_identities,
    migrate_identities,
    record_ids_with_user_data,
)

OLD = "speed_lark:fingerprint:OLD"
NEW = "speed_lark:fingerprint:NEW"


def _rid(k: str) -> int:
    return record_id_for_key(k)


def _flow(
    key,
    payee="Vendor A",
    payer="Payer1",
    project="Proj X",
    reason="材料款",
    details="发票001",
    amount=1000,
):
    return {
        "record_key": key,
        "payee": payee,
        "payer": payer,
        "desc_project": project,
        "desc_reason": reason,
        "desc_details": details,
        "amount": amount,
    }


def _seed_user_edits(db, rid: int) -> None:
    """给 record_id=rid 造典型用户手改: 2 格 cell_state 覆盖 + 1 自动拆分行 + 1 手改拆分行 + 1 修改记录。"""
    CellStateDAO(db).upsert(rid, "sw_cost_code", "03-12-0000", source="user")
    CellStateDAO(db).upsert(rid, "include_in_dynamic", "否", source="user")
    # 自动行(is_user_modified=0): L1 父 —— 迁移不该动它
    SplitRowDAO(db).upsert_one(
        {
            "row_id": f"{rid}-L1",
            "record_id": rid,
            "parent_row_id": None,
            "level": 1,
            "sort_order": 0,
            "is_user_modified": False,
        }
    )
    # 手改行(is_user_modified=1): L2-0, 父=L1 —— 迁移要改写 row_id + parent + record_id
    SplitRowDAO(db).upsert_one(
        {
            "row_id": f"{rid}-L2-0",
            "record_id": rid,
            "parent_row_id": f"{rid}-L1",
            "level": 2,
            "sort_order": 0,
            "split_amount": 5000,
            "is_user_modified": True,
        }
    )
    AdjustmentLogDAO(db).append(
        record_id=rid,
        row_id=f"{rid}-L2-0",
        column_key="sw_cost_code",
        original_value="",
        old_value="",
        new_value="03-12-0000",
        user_name="tester",
    )


def _hi_plan() -> IdentityPlan:
    return IdentityPlan(migrations=[IdentityMatch(OLD, NEW, _rid(OLD), _rid(NEW), 0.95)])


# ---- 核心: 全部用户手改从旧 → 新 ---------------------------------------------
def test_migrate_remaps_cell_split_and_log(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    old, new = _rid(OLD), _rid(NEW)
    _seed_user_edits(db, old)

    assert migrate_identities(db, _hi_plan()) == 1

    # cell_state: 旧 id 清空, 全部落到新 id
    assert db.fetchall("SELECT 1 FROM cell_state WHERE record_id=?", (old,)) == []
    cs = {
        r["column"]: r["value"]
        for r in db.fetchall("SELECT column, value FROM cell_state WHERE record_id=?", (new,))
    }
    assert cs == {"sw_cost_code": "03-12-0000", "include_in_dynamic": "否"}

    # split_rows 手改行: row_id + parent + record_id 全前缀改写到新
    user = db.fetchall(
        "SELECT row_id, parent_row_id, record_id FROM split_rows WHERE is_user_modified=1"
    )
    assert len(user) == 1
    assert user[0]["row_id"] == f"{new}-L2-0"
    assert user[0]["parent_row_id"] == f"{new}-L1"
    assert user[0]["record_id"] == new

    # 自动行(is_user_modified=0)留在旧 id(新流程重拆时由 replace_for_record 在新 id 重生成)
    auto = db.fetchall("SELECT row_id, record_id FROM split_rows WHERE is_user_modified=0")
    assert [(r["row_id"], r["record_id"]) for r in auto] == [(f"{old}-L1", old)]

    # adjustment_log: record_id + row_id 一起搬, 保住修改记录线
    log = db.fetchall("SELECT record_id, row_id FROM adjustment_log")
    assert len(log) == 1 and log[0]["record_id"] == new and log[0]["row_id"] == f"{new}-L2-0"
    db.close()


# ---- record_ids_with_user_data: 只收真有手改的 -------------------------------
def test_record_ids_with_user_data_excludes_auto_only(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    old = _rid(OLD)
    _seed_user_edits(db, old)
    auto_only = _rid("speed_lark:fingerprint:AUTO")
    SplitRowDAO(db).upsert_one(
        {
            "row_id": f"{auto_only}-L1",
            "record_id": auto_only,
            "level": 1,
            "sort_order": 0,
            "is_user_modified": False,
        }
    )
    ids = record_ids_with_user_data(db)
    assert old in ids
    assert auto_only not in ids  # 只有自动行 = 无用户数据 → 不迁
    db.close()


# ---- 空 plan 零动作 ----------------------------------------------------------
def test_empty_plan_is_noop(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    _seed_user_edits(db, _rid(OLD))
    assert migrate_identities(db, IdentityPlan()) == 0
    assert len(db.fetchall("SELECT 1 FROM cell_state WHERE record_id=?", (_rid(OLD),))) == 2
    db.close()


# ---- cell_state 主键冲突: 迁移的用户手改胜出(防御) -----------------------------
def test_cell_state_conflict_migrated_user_wins(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    old, new = _rid(OLD), _rid(NEW)
    CellStateDAO(db).upsert(old, "sw_cost_code", "OLD_USER_VAL", source="user")
    # 理论上新流程刚导入不该有 cell_state; 造一条同列残留验证防御性清除
    CellStateDAO(db).upsert(new, "sw_cost_code", "STALE_NEW_VAL", source="cloud")
    migrate_identities(db, _hi_plan())
    rows = db.fetchall(
        "SELECT value FROM cell_state WHERE record_id=? AND column='sw_cost_code'", (new,)
    )
    assert len(rows) == 1 and rows[0]["value"] == "OLD_USER_VAL"
    db.close()


# ---- 端到端: align → migrate(仅详情改的同一笔, 手改随身份迁移) ------------------
# 注: 审计 #12 后金额一变即降复核(不自动迁移); 故端到端自动迁移用"金额精确相等、仅详情变"的同一笔。
def test_align_then_migrate_details_change(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    old, new = _rid(OLD), _rid(NEW)
    _seed_user_edits(db, old)
    plan = align_identities(
        [_flow(OLD, details="原始详情")],
        [_flow(NEW, details="修正后的详情")],  # 金额/收付款/项目/原因全同非空, 仅详情变 → 自动迁移
        record_ids_with_user_data(db),
    )
    assert len(plan.migrations) == 1
    assert migrate_identities(db, plan) == 1
    assert len(db.fetchall("SELECT 1 FROM cell_state WHERE record_id=?", (new,))) == 2
    assert db.fetchall("SELECT 1 FROM cell_state WHERE record_id=?", (old,)) == []
    db.close()


# ---- 端到端: 不同收款方 → 不迁, 手改留旧(绝不张冠李戴) -------------------------
def test_different_payee_keeps_edits_on_old(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    old = _rid(OLD)
    _seed_user_edits(db, old)
    plan = align_identities(
        [_flow(OLD, payee="供应商甲")],
        [_flow(NEW, payee="供应商乙")],
        record_ids_with_user_data(db),
    )
    assert plan.migrations == [] and plan.reviews == []
    migrate_identities(db, plan)  # 无迁移
    assert len(db.fetchall("SELECT 1 FROM cell_state WHERE record_id=?", (old,))) == 2
    db.close()
