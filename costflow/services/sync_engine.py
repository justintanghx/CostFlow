"""统一同步引擎 (Phase 4 核心) —— 把本地「待同步队列」抽干、推到云端镜像表。

# 大白话
软件「离线优先」: 任何业务改动都先**瞬间写本地**(断网也能用), 同时往 `sync_queue` 排一条
「这条改了, 记得同步」。本引擎就是那个**搬运工**: 联网时把队列里排着的改动, 一条条 upsert
到云端对应的 `cloud_*` 镜像表(经 Supabase PostgREST), 别的电脑下次拉取就看到了。

# 设计要点
- **组合(非继承) `CloudClient`**: 复用它的登录态(`is_logged_in`)与 PostgREST 通道(`push_rows`)。
- **两条车道**(都在 `push()` 里走一遍, 让「一键同步」是统一入口):
    * 车道 B(本引擎主体)= 抽干 `sync_queue` → upsert 各 `cloud_*` 镜像表。
    * 车道 A(`cell_state` 单元格水位线)= 仍由 `CloudClient.push_local_changes()` 直接推, 这里末尾顺带调一次。
- **重读「本地权威整行」再推**: 队列 payload 只带「变了哪个字段」(部分列), 直接拿去 upsert 会把
  没列出的列清成 NULL。所以按 payload 里的主键值, 从本地 `cloud_*` 表 `SELECT *` 出完整当前行再推。
  幂等(按云表主键 upsert, 可重放)。
- **删除一律软删**(`is_deleted=1` 走同一 upsert 通道), 绝不硬删, 保历史(LWW + 留痕)。
- **未登录 / 未配置 → 整体空转**(不动队列, 不抛错), 单机/离线/测试零影响。
- **失败重试上限**: 同一条试满 `MAX_ATTEMPTS` 次仍失败就跳过(留在队列, 汇总计数), 不无限重试卡死。
- 不在本引擎处理的 entity_type(如 `account_request`/`*_session` 走服务器 service_role 通道, 源数据
  `flow_transaction`/预算批次走后续子步的整批通道)→ **跳过且留在队列**, 计入 `skipped_unknown`。

车道 B 的 pull(拉云端改动 + LWW 冲突)在后续子步加入; 本文件先把 push(抽干)做扎实并可单测。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from ..db import SyncQueueDAO
from ..master_data_sync import LOCAL_ORG_ID

#: 同一条队列项试满几次仍失败就跳过(留队列, 不无限重试)。
MAX_ATTEMPTS = 5


@dataclass(frozen=True)
class _Mirror:
    """一类业务实体 → 云端镜像表 的同步描述。

    ``key_cols`` 是除 ``org_id`` 外的主键列, 用来从队列 payload 里取主键值、再从本地镜像表
    重读权威整行。所有列都来自我们自己定义的 schema(非用户输入), 故拼进 SQL 安全。
    """

    table: str
    key_cols: tuple[str, ...]


#: entity_type(队列里登记的) → 云端镜像表描述。
#: 仅放「经客户端 PostgREST upsert 同步」的镜像表; account_request/session(走 admin_service
#: service_role)与源数据/预算整批(后续子步)不在此。随各子步逐步扩充。
#: id 主键表(contract_ledger/lines/worker)也走这套——它们仍有 ``org_id`` 列, 故用 ``key_cols=('id',)``
#: 时重读条件 ``org_id=? AND id=?`` 照样命中(id 全局唯一, 多一个 org_id 过滤无害)。
MIRROR_ENTITIES: Dict[str, _Mirror] = {
    # 视角内编辑(已有入队点, M4.0)
    "project_profile": _Mirror("cloud_project_profile", ("project_id",)),
    "project_cost_override": _Mirror(
        "cloud_project_cost_overrides", ("project_id", "field_key")
    ),
    "project_mapping": _Mirror("cloud_project_mapping", ("source_project_token",)),
    # 标准主数据编辑(M4.1 起逐步接入入队点)
    "project_master": _Mirror("cloud_project_master", ("project_id",)),
    "vendor_master": _Mirror("cloud_vendor_master", ("vendor_id",)),
    "vendor_mapping": _Mirror("cloud_vendor_mapping", ("raw_vendor_name",)),
    "cost_code_dict": _Mirror("cloud_cost_code_dict", ("code",)),
    "custom_cell_value": _Mirror(
        "cloud_custom_cell_values", ("view_key", "row_key", "column_key")
    ),
    "contract_ledger": _Mirror("cloud_contract_ledger", ("id",)),
    "contract_ledger_line": _Mirror("cloud_contract_ledger_lines", ("id",)),
    "worker_master": _Mirror("cloud_worker_master", ("id",)),
}


class SyncEngine:
    """抽干 `sync_queue` 并推到云端镜像表 + 顺带推 cell_state 水位线。"""

    def __init__(self, cloud, db):
        self.cloud = cloud
        self.db = db
        self.queue = SyncQueueDAO(db)

    # ---- push (车道 B 抽干 + 车道 A 顺带) ----
    def push(
        self,
        *,
        progress: Optional[Callable[[str], None]] = None,
        limit: int = 200,
    ) -> Dict[str, object]:
        """把待同步队列抽干推到云端, 再推一次 cell_state 水位线。返回一份计数小结。

        未配置 / 未登录 → 直接返回 ``status='offline'`` 空转(队列原封不动)。"""
        progress = progress or (lambda m: None)
        result: Dict[str, object] = {
            "status": "ok",
            "pushed": 0,
            "deleted": 0,
            "skipped_unknown": 0,
            "skipped_maxattempts": 0,
            "failed": 0,
            "cell_state": 0,
        }
        if not (self.cloud.is_configured and self.cloud.is_logged_in):
            result["status"] = "offline"
            return result

        pending = self.queue.pending(limit=limit)
        for row in pending:
            qid = int(row["id"])
            etype = str(row["entity_type"] or "")
            attempts = int(row.get("attempts") or 0)
            mirror = MIRROR_ENTITIES.get(etype)
            if mirror is None:
                # 别处处理 / 后续子步处理 → 留在队列, 不动。
                result["skipped_unknown"] = int(result["skipped_unknown"]) + 1
                continue
            if attempts >= MAX_ATTEMPTS:
                result["skipped_maxattempts"] = int(result["skipped_maxattempts"]) + 1
                continue
            try:
                body = self._canonical_row(mirror, row)
                if body is None:
                    # 本地已无此行(且无法定位)→ 没什么可推, 销账免得反复重试。
                    self.queue.mark_done(qid)
                    continue
                self.cloud.push_rows(mirror.table, [body])
                self.queue.mark_done(qid)
                if int(body.get("is_deleted") or 0) == 1:
                    result["deleted"] = int(result["deleted"]) + 1
                else:
                    result["pushed"] = int(result["pushed"]) + 1
            except Exception as e:  # noqa: BLE001 — 单条失败不连累整批
                self.queue.mark_failed(qid, str(e))
                result["failed"] = int(result["failed"]) + 1

        # 车道 A: cell_state 单元格水位线(沿用既有实现)。
        try:
            result["cell_state"] = self.cloud.push_local_changes(progress=progress)
        except Exception as e:  # noqa: BLE001
            result["cell_state_error"] = str(e)

        progress(
            f"同步上行: 推 {result['pushed']} / 删 {result['deleted']} / "
            f"单元格 {result['cell_state']}(失败 {result['failed']})。"
        )
        return result

    # ---- helpers ----
    def _canonical_row(self, mirror: _Mirror, row: Dict[str, object]) -> Optional[Dict[str, object]]:
        """按队列 payload 里的主键值, 从本地镜像表重读完整当前行(用于 upsert 体)。

        取不到主键值 / 本地行已不存在 → 返回 ``None`` (调用方据此销账)。"""
        payload = row.get("payload") or {}
        if not isinstance(payload, dict):
            return None
        org_id = str(payload.get("org_id") or LOCAL_ORG_ID)
        keyvals: List[object] = []
        for col in mirror.key_cols:
            val = payload.get(col)
            if val is None:
                return None
            keyvals.append(val)
        where = "org_id=? AND " + " AND ".join(f"{c}=?" for c in mirror.key_cols)
        canon = self.db.fetchone(
            f"SELECT * FROM {mirror.table} WHERE {where}",  # noqa: S608 — 表/列名来自固定 registry
            (org_id, *keyvals),
        )
        if canon is None:
            return None
        return {key: canon[key] for key in canon.keys()}
