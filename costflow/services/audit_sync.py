"""审计账上云 (审计重做 Step2) —— 让各台机器**汇总全员**的改动记录(含单元格历史)。

# 大白话
「修改记录 / 管理日志 / 单元格历史」本地各存各的(``audit_log``)。本服务把它们**追加式**同步到云端
一张 ``cloud_audit_log`` 表: 每条记录带一个写入时生成的全局唯一键 ``uid`` → 别的机器拉到、按 ``uid``
**去重插入**(已有就跳过), 于是各机都能看到所有人的改动; 单元格历史按「记录+列」聚合时也就显示全员。

# 为什么是「追加型」而不是 LWW 镜像
审计账是**只增不改**的流水(谁在什么时候把某格 A 改成 B 是既成事实)。所以:
- **绝不 LWW 覆盖、绝不按字段合并**: 远端某 ``uid`` 本地没有 → 原样插入一条; 已有 → 跳过(不动本地值)。
- **唯一例外**: 一条删除记录在别机被「恢复」了 → 远端该 ``uid`` 带了 ``restored_at`` 而本地还没有
  → 只补这一个「已恢复」标记(供恢复按钮/状态用), **绝不碰 old/new 等原值**。
- ``synced``: 本机新产生=0(待推); 推过 / 从云端拉来=1(不回推, 防 ping-pong)。

# 保留期(owner 2026-06-16 定): 云端只留最近 3 个月
- **本地永久保留全量**(完整/永久记录在各机本地)。云端=最近 3 月的多人共享汇总窗口。
- 云端裁剪走**服务器端**定时任务(``admin_service/audit_sync.sql`` 里的 ``cloud_audit_prune`` +
  runbook 里 cron 调度), 本客户端不删云端行(避免多客户端并发裁剪 + 需要 DELETE 权限)。

服务器表 ``cloud_audit_log`` 的建表/RLS/裁剪函数见 ``admin_service/audit_sync.sql``(owner 在 OrcaTerm 跑)。
服务器没建表前 pull 取不到该表 → 静默空转(与其它镜像表上线前同款)。push 失败(表不存在)→ 不置
``synced``, 留待下次重推(SyncEngine 包了 try, 不连累其余车道)。
"""

from __future__ import annotations

import time
import uuid
from typing import Any, Dict, List

from ..master_data_sync import LOCAL_ORG_ID

#: 云端审计表名。
AUDIT_TABLE = "cloud_audit_log"


def _to_float(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


class AuditSyncService:
    """把本地 ``audit_log`` 追加式推/拉到云端 ``cloud_audit_log``。组合 ``CloudClient`` 的
    ``push_rows`` / ``pull_rows`` 通道(与镜像表同一 PostgREST 链路)。"""

    #: 随行同步的审计字段(本地 audit_log → 云端 body)。**不含** 本地 autoincrement ``id`` 与
    #: ``undo_audit_id``(后者是「restore 记录指回 delete 记录」的**本地 id** 链接, 跨机无意义 →
    #: 不同步; 跨机「已恢复」状态靠 delete 记录上的 ``restored_at`` 标记传播)。
    _SYNC_FIELDS = (
        "entity_type",
        "entity_key",
        "field_key",
        "old_value",
        "new_value",
        "action",
        "source_window",
        "created_by",
        "created_at",
        "payload_json",
        "project_id",
        "project_name",
        "restored_at",
        "restored_by",
    )

    def __init__(self, cloud, db, *, org_id: str = LOCAL_ORG_ID):
        self.cloud = cloud
        self.db = db
        self.org_id = org_id

    # ---- push: 把本机 synced=0 的审计行追加推到云端 ----
    def push(self, *, limit: int = 500) -> Dict[str, int]:
        """推本机新产生(``synced=0``)的审计行到 ``cloud_audit_log``(按 ``uid`` upsert, 幂等)。

        成功后才把这些行置 ``synced=1``(push_rows 抛错→不置→下次重推)。返回 ``{"pushed": n}``。"""
        result = {"pushed": 0}
        rows = self.db.fetchall(
            "SELECT * FROM audit_log WHERE synced=0 ORDER BY id ASC LIMIT ?", (int(limit),)
        )
        if not rows:
            return result
        bodies: List[Dict[str, Any]] = []
        ids: List[int] = []
        now = str(time.time())
        for r in rows:
            uid = r["uid"]
            if not uid:
                # 旧库旧行(v26 之前产生)uid 为 NULL → 惰性补一个稳定唯一键。
                uid = uuid.uuid4().hex
                self.db.execute("UPDATE audit_log SET uid=? WHERE id=?", (uid, int(r["id"])))
            body: Dict[str, Any] = {
                "org_id": self.org_id,
                "uid": uid,
                "updated_at": now,  # 水位线列(restore 再推时刷新 → 别机据此重新拉到补「已恢复」)
                "revision": 1,
                "is_deleted": 0,
                "deleted_at": None,
            }
            for f in self._SYNC_FIELDS:
                body[f] = r[f]
            bodies.append(body)
            ids.append(int(r["id"]))
        self.cloud.push_rows(AUDIT_TABLE, bodies)  # 失败(表不存在/网络)→ 抛出, 下面不置 synced
        placeholders = ",".join("?" for _ in ids)
        self.db.execute(
            f"UPDATE audit_log SET synced=1 WHERE id IN ({placeholders})",  # noqa: S608 — 全是本地 int id
            tuple(ids),
        )
        result["pushed"] = len(ids)
        return result

    # ---- pull: 拉云端新审计行, 按 uid 去重追加(+ 仅补「已恢复」标记) ----
    def pull(self) -> Dict[str, int]:
        """拉 ``cloud_audit_log`` 里 ``updated_at`` 过水位线的远端行, 按 ``uid`` 去重:
        本地没有 → 追加插入(``synced=1``, 不回推); 已有且远端带 ``restored_at`` 本地没有 →
        只补「已恢复」标记。**绝不覆盖**本地任何原值。

        服务器未建表 / 网络问题 → 静默返回空。水位线 R6: 仅全部成功应用时推进(防漏行)。"""
        result = {"inserted": 0, "restored": 0}
        wm = self._watermark()
        try:
            # ★审计 A7(2026-06-21): cloud_audit_log **不在** MIRROR_ENTITIES → pull_rows 的
            # _mirror_key_cols 返 () → 无 ORDER BY → 超 1000 有效行时 offset 分页落在无序结果集上,
            # 边界行被静默跳过且水位线越过 = **永久漏审计行**(append-only 永不回补)。显式按全局唯一
            # (org_id,uid) 全序分页根治。
            remote = self.cloud.pull_rows_columns(
                AUDIT_TABLE, wm, ("*",), order_by=("org_id", "uid")
            )
        except Exception:
            return result  # 服务器尚未建表 / 网络问题 → 空转
        if not remote:
            return result
        max_ts = wm
        had_failure = False
        insert_cols = list(self._SYNC_FIELDS) + ["uid", "synced"]
        col_sql = ",".join(insert_cols)
        ph = ",".join("?" for _ in insert_cols)
        for r in remote:
            rts = _to_float(r.get("updated_at"))
            if rts > max_ts:
                max_ts = rts
            uid = str(r.get("uid") or "")
            if not uid:
                continue
            try:
                existing = self.db.fetchone(
                    "SELECT id, restored_at FROM audit_log WHERE uid=?", (uid,)
                )
                if existing is None:
                    vals = [r.get(f) for f in self._SYNC_FIELDS] + [uid, 1]
                    self.db.execute(
                        f"INSERT INTO audit_log({col_sql}) VALUES({ph})",  # noqa: S608 — 固定列名
                        tuple(vals),
                    )
                    result["inserted"] += 1
                elif r.get("restored_at") and not existing["restored_at"]:
                    # 别机恢复了这条删除 → 只补「已恢复」标记(绝不动原值)。
                    self.db.execute(
                        "UPDATE audit_log SET restored_at=?, restored_by=? WHERE uid=?",
                        (r.get("restored_at"), r.get("restored_by") or "", uid),
                    )
                    result["restored"] += 1
            except Exception:
                had_failure = True
        if not had_failure:
            self._set_watermark(max_ts)
        return result

    # ---- helpers ----
    def _watermark(self) -> float:
        r = self.db.fetchone(
            "SELECT value FROM sync_state WHERE key=?", (f"pull_wm:{AUDIT_TABLE}",)
        )
        return _to_float(r["value"]) if r else 0.0

    def _set_watermark(self, ts: float) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO sync_state(key, value, updated_at) VALUES(?,?,?)",
            (f"pull_wm:{AUDIT_TABLE}", str(ts), time.time()),
        )
