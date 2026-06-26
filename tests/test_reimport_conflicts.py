"""R2 重导冲突分诊(源改 vs 手改·缺口B) diagnose_conflicts / record_conflicts 测试。

事实列(金额/状态)变+用户改过→fact 强制复核; 解释列(成本码/项目)变→interp 告知; 金额归一不假报;
无用户数据不报; 只在一侧(消失/新增)不报(归 R1); 落库复用 conflict_log + 去重(一流程一条未处理)。
"""

from __future__ import annotations

from costflow.db import CellStateDAO, ConflictLogDAO, SplitRowDAO, open_db
from costflow.schema import record_id_for_key
from costflow.services.reimport_conflicts import (
    ReimportConflict,
    adopt_source,
    diagnose_conflicts,
    record_conflicts,
)

RK = "speed_lark:request:REQ-1"


def _flow(
    rk=RK, amount=1000, status="Approved", sw_cost_code="03-12-0000", desc_project_addr="123 Main"
):
    return {
        "record_key": rk,
        "amount": amount,
        "status": status,
        "sw_cost_code": sw_cost_code,
        "desc_cost_code": "",
        "sw_project_addr": desc_project_addr,
        "desc_project_addr": desc_project_addr,
        "payee": "V",
        "payer": "P",
        "desc_project": "Proj",
        "desc_reason": "r",
        "desc_details": "d",
    }


def _all(_rid):  # 所有流程都"有手改"
    return True


def _none(_rid):
    return False


# ---- diagnose_conflicts 分类 --------------------------------------------------
def test_amount_change_is_fact():
    cs = diagnose_conflicts([_flow(amount=1000)], [_flow(amount=1500)], _all)
    assert len(cs) == 1 and cs[0].kind == "fact" and "amount" in cs[0].changed
    assert cs[0].changed["amount"] == (1000, 1500)


def test_status_change_is_fact():
    cs = diagnose_conflicts([_flow(status="Under Review")], [_flow(status="Rejected")], _all)
    assert len(cs) == 1 and cs[0].kind == "fact" and "status" in cs[0].changed


def test_cost_code_change_is_interp():
    cs = diagnose_conflicts(
        [_flow(sw_cost_code="03-12-0000")], [_flow(sw_cost_code="05-00-0000")], _all
    )
    assert len(cs) == 1 and cs[0].kind == "interp" and "sw_cost_code" in cs[0].changed


def test_project_change_is_interp():
    cs = diagnose_conflicts(
        [_flow(desc_project_addr="123 Main")], [_flow(desc_project_addr="456 Oak")], _all
    )
    assert len(cs) == 1 and cs[0].kind == "interp"


def test_fact_takes_priority_over_interp():
    cs = diagnose_conflicts(
        [_flow(amount=1000, sw_cost_code="03-12-0000")],
        [_flow(amount=2000, sw_cost_code="05-00-0000")],
        _all,
    )
    assert len(cs) == 1 and cs[0].kind == "fact"  # 事实列变优先, 不另报 interp


# ---- 不该报的情形 -------------------------------------------------------------
def test_no_user_data_no_conflict():
    assert diagnose_conflicts([_flow(amount=1000)], [_flow(amount=1500)], _none) == []


def test_amount_int_vs_float_not_conflict():
    assert diagnose_conflicts([_flow(amount=1000)], [_flow(amount=1000.0)], _all) == []


def test_amount_str_comma_not_conflict():
    assert diagnose_conflicts([_flow(amount="1,000")], [_flow(amount=1000)], _all) == []


def test_vanished_or_appeared_not_considered():
    # 只在 prev(身份消失)→R1; 只在 new(新出现)→新流程。R2 只管两侧都在的。
    cs = diagnose_conflicts(
        [_flow(rk="a:request:1", amount=1000)], [_flow(rk="b:request:2", amount=9)], _all
    )
    assert cs == []


def test_unchanged_no_conflict():
    assert diagnose_conflicts([_flow()], [_flow()], _all) == []


# ---- record_conflicts 落库 + 去重 ---------------------------------------------
def test_record_writes_payload_and_dedups(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    cs = [ReimportConflict(RK, "fact", {"amount": (1000, 1500)})]
    assert record_conflicts(db, cs) == 1
    un = ConflictLogDAO(db).unresolved()
    assert len(un) == 1
    row = un[0]
    assert row["entity_type"] == "flow_transaction" and row["entity_key"] == RK
    assert row["payload"]["reimport_kind"] == "fact"
    assert row["payload"]["changed"]["amount"]["new"] == 1500
    assert "金额 1000→1500" in str(row["remote_value"])
    # 同流程再写 → 去重(一条未处理), 不新增
    assert record_conflicts(db, cs) == 0
    assert ConflictLogDAO(db).unresolved_count() == 1
    db.close()


def test_resolved_allows_new_conflict(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    record_conflicts(db, [ReimportConflict(RK, "fact", {"amount": (1000, 1500)})])
    ConflictLogDAO(db).resolve_all(resolution="kept_mine", resolved_by="me")
    # 已处理后同流程新冲突可再写(去重只挡未处理)
    assert record_conflicts(db, [ReimportConflict(RK, "fact", {"amount": (1500, 2000)})]) == 1
    db.close()


# ---- R3 adopt_source: 采用源值 = 清变化列上的用户单格手改, 让源值生效(最安全) -----------
def test_adopt_source_clears_only_changed_user_override(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    rid = record_id_for_key(RK)
    cs = CellStateDAO(db)
    cs.upsert(rid, "sw_cost_code", "07-00-0000", source="user")  # 变化列·用户手改 → 应清
    cs.upsert(rid, "sw_project_addr", "999 Other", source="user")  # 非变化列·用户手改 → 应留
    cs.upsert(rid, "desc_cost_code", "auto", source="refresh")  # 刷新来源(非用户) → 应留
    n = adopt_source(db, RK, ["sw_cost_code"])
    assert n == 1
    ov = cs.all_overrides()
    assert (rid, "sw_cost_code") not in ov, "变化列用户覆盖应被清除(源值生效)"
    assert (rid, "sw_project_addr") in ov, "非变化列覆盖应保留"
    assert (rid, "desc_cost_code") in ov, "刷新来源(非用户)覆盖应保留"
    db.close()


def test_adopt_source_noop_when_no_override_or_bad_input(tmp_path):
    db = open_db(str(tmp_path / "t.db"))
    assert adopt_source(db, RK, ["sw_cost_code"]) == 0  # 没覆盖 → 0
    assert adopt_source(db, "", ["sw_cost_code"]) == 0  # 空 record_key → 0
    assert adopt_source(db, RK, []) == 0  # 无字段 → 0
    db.close()


def test_adopt_source_never_touches_split_rows(tmp_path):
    """红线: 采用源值绝不删手改拆分行(只 DELETE cell_state), 即便传了拆分相关字段名。"""
    db = open_db(str(tmp_path / "t.db"))
    rid = record_id_for_key(RK)
    CellStateDAO(db).upsert(rid, "sw_cost_code", "07-00-0000", source="user")
    SplitRowDAO(db).replace_for_record(
        rid,
        [
            {
                "row_id": f"{rid}-L1",
                "level": 1,
                "sort_order": 0,
                "split_amount": 500,
                "is_user_modified": True,
            }
        ],
    )
    before = db.fetchone("SELECT COUNT(*) AS n FROM split_rows WHERE record_id=?", (rid,))["n"]
    adopt_source(db, RK, ["sw_cost_code", "amount", "split_amount"])
    after = db.fetchone("SELECT COUNT(*) AS n FROM split_rows WHERE record_id=?", (rid,))["n"]
    assert before == after == 1, "采用源值绝不删手改拆分行"
    db.close()
