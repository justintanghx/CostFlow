"""★Bug5 取证(owner 2026-06-26): 数据对账「拆分行(仅手动)」始终对不上(本机 68 / 云端 125 / 差异 -57),
「一键全量补齐」卡顿且补不上。**只读取证**, 绝不写真实库 / 不碰云端写。给 owner 跑, 看清 57 行到底是
什么, 据此再定修复(身份漂移重复 vs 真漏拉/写失败 vs 孤儿/别用户数据)。

# 它做什么(全程只读)
1. 把真实库复制到临时副本(连 -wal/-shm), 只读分析, 绝不动线上库。
2. **本机侧**(总能跑): 裸 DB 数 `is_user_modified=1 且 is_deleted=0`(应=68) + 被墓碑的手改行 +
   record 不在 flow_transactions 的孤儿手改行。
3. **云端侧**(给了账号密码才跑): remote_count(应=125) + 用既有 content_reconcile 列出**57 个云端独有
   row_id** + 逐个分类:
     ① 本机其实有该 row_id 但 is_deleted=1 / is_user_modified=0(被本机去重或撤销)
     ② 本机完全没有该 row_id
     ③ 其 record_id 在本机 flow_transactions 不存在(别机/别项目数据, 本机没下载)
     ④ 与某本机手改行**内容相同但 row_id 不同**(身份漂移重复 R1a/R1b)
   末尾给一个倾向性判断(候选 A 身份漂移重复 / 候选 B 真漏拉写 / 孤儿)。

# 用法
    python scripts/diag_split_reconcile.py [DB路径] --email <登录邮箱> --password <密码>
    # 或用环境变量: COSTFLOW_EMAIL / COSTFLOW_PASSWORD
    # 不给账号 → 只跑本机侧分析(并提示可在软件里点「深度核对（比内容）」看云端独有行)。
缺省自动找 %APPDATA%/CostFlow/costflow.db。配套不改任何同步逻辑——同步侧修复待 owner 看完本报告再单独批。
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:
        pass

OK = "[OK]"
XX = "[XX]"
WARN = "[..]"
TAG = "[split-reconcile]"


def candidate_db_paths() -> list[str]:
    out: list[str] = []
    for env in ("APPDATA", "LOCALAPPDATA"):
        base = os.environ.get(env, "")
        if base:
            out.append(os.path.join(base, "CostFlow", "costflow.db"))
    out.append(os.path.join(_REPO_ROOT, "data", "costflow.db"))
    seen, uniq = set(), []
    for p in out:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def resolve_db_path(explicit: str | None = None) -> str | None:
    if explicit:
        return explicit if os.path.isfile(explicit) else None
    for p in candidate_db_paths():
        if os.path.isfile(p):
            return p
    return None


def _copy_readonly(path: str) -> str:
    """复制 db(+wal/shm)到临时目录, 只读分析, 绝不动线上库。返回副本路径。"""
    tmp = tempfile.mkdtemp(prefix="cf_split_diag_")
    dst = os.path.join(tmp, "costflow.db")
    shutil.copy2(path, dst)
    for suffix in ("-wal", "-shm"):
        side = path + suffix
        if os.path.isfile(side):
            shutil.copy2(side, dst + suffix)
    return dst


def _one(db, sql, params=()):
    row = db.fetchone(sql, params)
    if not row:
        return 0
    # 取第一列
    try:
        return int(row[0])
    except (KeyError, IndexError, TypeError, ValueError):
        for k in row.keys():  # sqlite3.Row
            return int(row[k] or 0)
    return 0


def _has_col(db, table: str, col: str) -> bool:
    try:
        return col in {r["name"] for r in db.fetchall(f"PRAGMA table_info({table})")}
    except Exception:
        return False


def _valid_record_ids(db) -> set:
    """本机「在册记录」的 record_id 集合 = {record_id_for_key(ft.record_key)}。

    ★关键: split_rows.record_id 是 record_key 的**哈希**(schema.record_id_for_key), 不是 flow_transactions
    的列。这与 app 水合时的 valid_ids 同口径(split_cache._remap_hydrate_rows)。用它判「该手改行的父记录
    在不在本机」。"""
    from costflow.schema import record_id_for_key

    ids = set()
    for r in db.fetchall("SELECT record_key FROM flow_transactions"):
        rk = str(r["record_key"] or "").strip()
        if rk:
            ids.add(record_id_for_key(rk))
    return ids


def local_analysis(db) -> dict:
    has_del = _has_col(db, "split_rows", "is_deleted")
    del_clause = "COALESCE(is_deleted,0)=0" if has_del else "1=1"
    active_manual = _one(
        db, f"SELECT COUNT(*) FROM split_rows WHERE is_user_modified=1 AND {del_clause}"
    )
    total = _one(db, "SELECT COUNT(*) FROM split_rows")
    tombstoned_manual = (
        _one(db, "SELECT COUNT(*) FROM split_rows WHERE is_user_modified=1 AND COALESCE(is_deleted,0)=1")
        if has_del
        else 0
    )
    valid_ids = _valid_record_ids(db)
    # 孤儿手改行: 该 record 不在本机在册记录(record_id 哈希集)。
    orphan_manual = 0
    for r in db.fetchall(
        f"SELECT record_id FROM split_rows WHERE is_user_modified=1 AND {del_clause}"
    ):
        try:
            rid = int(r["record_id"])
        except (KeyError, TypeError, ValueError):
            rid = None
        if rid is None or rid not in valid_ids:
            orphan_manual += 1
    print(f"{TAG} 本机 split_rows 总行: {total:,}")
    print(f"{TAG} 本机在册记录(flow_transactions): {len(valid_ids):,}")
    print(f"{TAG} 本机手改·未删(=对账「本机」数): {active_manual:,}   ← 截图应为 68")
    print(f"{TAG} 本机手改·已墓碑(is_deleted=1): {tombstoned_manual:,}")
    print(f"{TAG} 本机手改·孤儿(父记录不在本机在册记录): {orphan_manual:,}")
    return {
        "active_manual": active_manual,
        "tombstoned_manual": tombstoned_manual,
        "orphan_manual": orphan_manual,
        "has_del": has_del,
        "valid_ids": valid_ids,
    }


def _local_has_row(db, row_id: str) -> bool:
    """本机 split_rows 是否有该 row_id(不论 is_deleted/手改状态)。"""
    return _one(db, "SELECT COUNT(*) FROM split_rows WHERE row_id=?", (row_id,)) > 0


def _local_row_state(db, row_id: str):
    """返回本机该 row 的 (is_deleted, is_user_modified); 不存在返回 None。"""
    row = db.fetchone(
        "SELECT COALESCE(is_deleted,0) AS d, COALESCE(is_user_modified,0) AS m "
        "FROM split_rows WHERE row_id=?",
        (row_id,),
    )
    if not row:
        return None
    return int(row["d"] or 0), int(row["m"] or 0)


def cloud_analysis(db, local: dict, account: str, password: str) -> int:
    from costflow.services.cloud import CloudClient
    from costflow.services.reconcile import content_reconcile, reconcile

    cloud = CloudClient(db)
    try:
        cloud.ensure_default_config()
    except Exception as e:
        print(f"{TAG} {WARN} 云端未配置({e}) → 跳过云端侧")
        return 2
    ok = False
    for fn in ("login", "login_with_username"):
        try:
            if getattr(cloud, fn)(account, password):
                ok = True
                break
        except Exception:
            continue
    if not ok or not cloud.is_logged_in:
        print(f"{TAG} {XX} 云端登录失败(账号/密码不对或网络不通) → 只看本机侧。")
        return 1

    # 1) 条数对账(同对账窗口径)。
    for r in reconcile(cloud, db):
        if r.table == "split_rows":
            print(
                f"{TAG} 条数对账: 本机={r.local:,} 云端={r.remote:,} 差异={r.diff:+d}"
                + ("" if r.match else "  ← 对不上")
            )

    # 2) 列出云端独有 row_id(57) + 本机独有。
    remote_only: list[str] = []
    local_only: list[str] = []
    for cr in content_reconcile(cloud, db):
        if cr.table == "split_rows":
            remote_only = list(cr.remote_only)
            local_only = list(cr.local_only)
    print(f"{TAG} 云端独有手改行: {len(remote_only):,}   ← 截图差异 57 应对得上")
    print(f"{TAG} 本机独有手改行: {len(local_only):,}")
    if not remote_only:
        print(f"{TAG} {OK} 无云端独有行 → 差异可能来自计数口径, 看上面条数。")
        return 0

    # 3) 逐个分类云端独有行。拉云端这些行的 record_id 等列。
    cols = ["row_id", "record_id", "cost_code", "split_amount", "is_deleted", "is_user_modified"]
    want = set(remote_only)
    cloud_rows = {}
    try:
        for rr in cloud.pull_rows_columns("split_rows", 0.0, cols, order_by=("row_id",)):
            rid = str(rr.get("row_id"))
            if rid in want:
                cloud_rows[rid] = rr
    except Exception as e:
        print(f"{TAG} {WARN} 拉云端独有行明细失败({e}) → 只给计数。")

    cat_present_inactive = 0  # ① 本机有该 row_id 但被墓碑/非手改
    cat_deleted_local = 0  # ①a 本机 is_deleted=1(删了, 云端没收墓碑)
    cat_reverted_auto = 0  # ①b 本机 is_user_modified=0 且未删(撤销回自动, 云端仍以为手改)
    cat_absent = 0  # ② 本机完全没有
    cat_record_missing = 0  # ③ record 不在本机 flow_transactions
    cat_content_dup = 0  # ④ 内容相同但 row_id 不同(身份漂移重复)
    samples: list[str] = []
    for rid in remote_only:
        crow = cloud_rows.get(rid)
        st = _local_row_state(db, rid)
        if st is not None:
            cat_present_inactive += 1
            _isdel, _ismod = st
            if _isdel == 1:
                cat_deleted_local += 1
            elif _ismod == 0:
                cat_reverted_auto += 1
            continue
        cat_absent += 1
        if crow is None:
            continue
        try:
            rec_id = int(crow.get("record_id"))
        except (TypeError, ValueError):
            rec_id = None
        has_record = rec_id is not None and rec_id in local.get("valid_ids", set())
        if not has_record:
            cat_record_missing += 1
        # 内容相同但 row_id 不同(身份漂移): 同 record_id + cost_code + split_amount 的本机手改行存在?
        dup = _one(
            db,
            "SELECT COUNT(*) FROM split_rows WHERE record_id=? AND cost_code IS ? "
            "AND ABS(COALESCE(split_amount,0)-?)<0.01 AND row_id<>? AND is_user_modified=1",
            (rec_id, crow.get("cost_code"), float(crow.get("split_amount") or 0.0), rid),
        )
        if dup > 0:
            cat_content_dup += 1
        if len(samples) < 10:
            samples.append(
                f"{rid} record={rec_id} code={crow.get('cost_code')} amt={crow.get('split_amount')}"
                f" record_in_local={has_record} content_dup={dup>0}"
            )

    print(f"{TAG} 分类(云端独有 {len(remote_only)} 行):")
    print(f"{TAG}   ① 本机有该行但被墓碑/非手改: {cat_present_inactive}")
    print(f"{TAG}      ①a 本机已删 is_deleted=1(云端没收墓碑): {cat_deleted_local}")
    print(f"{TAG}      ①b 本机撤销回自动 is_user_modified=0(云端仍以为手改): {cat_reverted_auto}")
    print(f"{TAG}   ② 本机完全没有该行: {cat_absent}")
    print(f"{TAG}      其中 record 不在本机 flow_transactions: {cat_record_missing}")
    print(f"{TAG}      其中 内容相同但 row_id 不同(身份漂移重复): {cat_content_dup}")
    print(f"{TAG} 样例(最多 10):")
    for s in samples:
        print(f"        {s}")

    # 4) 倾向性判断(供 owner 拍板, 非定论)。
    print(f"{TAG} 倾向判断:")
    if cat_content_dup >= max(1, len(remote_only) // 2):
        print(
            f"{TAG}   → 候选 A(最可能): 身份漂移重复——云端积压历史 uuid, 本机内容已有同义行。"
            f" 修复方向: converge 去重把云端历史 uuid 收敛 / 对账按内容身份比对消假红灯。"
        )
    elif cat_record_missing >= max(1, len(remote_only) // 2):
        print(
            f"{TAG}   → 孤儿/别机数据为主: 这些手改行的 record 本机没有(别项目/别机)。"
            f" 修复方向: 对账 split_rows「本机≤云端不算红灯」或按可载入记录 scope。"
        )
    elif cat_present_inactive >= max(1, len(remote_only) // 2):
        if cat_reverted_auto >= cat_deleted_local:
            print(
                f"{TAG}   → 主因 ①b 撤销回自动({cat_reverted_auto}): 手改行变回自动后不再入队上推"
                f"(split_rows 铁律只推 is_user_modified=1)→ 云端留过期手改副本。修复: 手改→自动的"
                f"转变也要推一条让云端把该行降级/删除, 使云端收敛到本机。"
            )
        else:
            print(
                f"{TAG}   → 主因 ①a 已删未收墓碑({cat_deleted_local}): 本机删了手改行但墓碑没推达云端。"
                f"修复: 确认手改行删除的 tombstone 入队并推达云端。"
            )
    else:
        print(
            f"{TAG}   → 候选 B: 这些行本机没有且非重复/孤儿——疑似真漏拉或 _write_remote 落库失败。"
            f" 下一步: 在 _write_remote 加显式异常日志后复跑, 看是否约束冲突。"
        )
    return 0


def run(db_path: str | None = None, account: str = "", password: str = "") -> int:
    from costflow.db import Database

    path = resolve_db_path(db_path)
    if path is None:
        print(f"{TAG} {WARN} 找不到可用 DB → 退出(指定路径或确认软件已运行过)。")
        return 2
    print(f"{TAG} 真实库(只读副本): {path}")
    copy = _copy_readonly(path)
    db = Database(copy)
    try:
        local = local_analysis(db)
        if account and password:
            return cloud_analysis(db, local, account, password)
        print(
            f"{TAG} {WARN} 未提供账号密码 → 只跑了本机侧。补云端侧请加 --email/--password,"
            f" 或在软件「数据对账」里点「深度核对（比内容）」看云端独有行样例。"
        )
        return 0
    finally:
        try:
            db.close()
        except Exception:
            pass


def _parse_args(argv: list[str]):
    db_path = None
    account = os.environ.get("COSTFLOW_EMAIL", "")
    password = os.environ.get("COSTFLOW_PASSWORD", "")
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--email", "--account") and i + 1 < len(argv):
            account = argv[i + 1]
            i += 2
        elif a == "--password" and i + 1 < len(argv):
            password = argv[i + 1]
            i += 2
        elif not a.startswith("--"):
            db_path = a
            i += 1
        else:
            i += 1
    return db_path, account, password


if __name__ == "__main__":
    _db, _acc, _pw = _parse_args(sys.argv[1:])
    sys.exit(run(_db, _acc, _pw))
