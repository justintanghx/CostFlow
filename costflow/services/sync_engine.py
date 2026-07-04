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

车道 B 的 pull(M4.2)= 各镜像表按 ``updated_at`` 拉远端新行 → **云端当前版本为显示权威**
→ 若本地有 pending/手改草稿, 先写入 ``conflict_log`` 再应用云端并退休旧 pending, 不自动反推覆盖云端
→ **每表水位线存 ``sync_state``, 取「已见最大远端 ts」**(R6: 绝不用本地墙钟, 防时钟偏移漏行)。
``sync()`` = 先 push 后 pull。端到端跨机验证待服务器镜像表上线(M4.5); 本文件用 FakeCloud 单测固化契约。
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from ..db import ConflictLogDAO, SyncQueueDAO
from ..master_data_sync import LOCAL_ORG_ID
from .source_change_service import (
    SOURCE_ROW_ENTITY,
    SOURCE_ROW_TABLE,
    apply_cloud_source_row_to_flow,
    source_row_delta_enabled,
)

#: 同一条队列项试满几次仍失败就跳过(留队列, 不无限重试)。
MAX_ATTEMPTS = 5

#: S1 空转闸(同步重做·2026-06-25)。开 = 这轮真没写任何东西时跳过 WAL 回收 checkpoint(空转省一次
#: 独占锁抢夺, 多用户并发时它会阻塞别机读写)。**只影响"何时回收 WAL", 不动任何同步内容/水位线/LWW**。
#: 置环境变量 ``COSTFLOW_SYNC_IDLE_GATE=0`` 即反向回到"每轮都 checkpoint"老行为(零数据变)。
SYNC_IDLE_GATE = os.environ.get("COSTFLOW_SYNC_IDLE_GATE", "1") != "0"

#: P1 空转预检(2026-06-27): pull 前先一次 RPC ``cf_any_changes`` 问服务器「任一镜像表有没有新行」,
#: 全无才跳过 27 表逐表 pull(实测空转 tick 27 round-trip ≈1.4s → 一次 RPC ≈ms)。**需服务器先跑
#: admin_service/sync_idle_precheck.sql** 建该 RPC; 没建/出错 → any_changes_since 返 None → 不跳过照常
#: 全量 pull(fail-safe 不遗漏)。★默认**开**(owner 2026-06-27 服务器已建 cf_any_changes 并验证返回正确):
#: 置 ``COSTFLOW_SYNC_IDLE_PRECHECK=0`` 即关回老行为(每 tick 全量 27 表 pull)。owner 真机验空转 tick
#: 1.4s→ms; 即便服务器没这 RPC, fail-safe 也只是多一次返 None 的 RPC 调用、照常全量 pull, 不漏同步。
SYNC_IDLE_PRECHECK = os.environ.get("COSTFLOW_SYNC_IDLE_PRECHECK", "1") != "0"

#: H2 体检守卫每进程只跑一次的标志(首次成功 push 时在后台同步线程归一 content_hash, 之后跳过)。
_HASH_HC_RAN = False


def _to_float(v) -> float:
    """把镜像表里以字符串存的 ``updated_at`` (``str(time.time())``) 安全解析成数值供 LWW 比较。"""
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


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
    "project_cost_override": _Mirror("cloud_project_cost_overrides", ("project_id", "field_key")),
    # owner 2026-06-24 大改造: 科目码级覆盖(待发生/已发生/备注), 替代旧 settings.analysis_overrides JSON
    # blob(无 project_id 串错)。每行 = (项目 × 科目码 × 字段)。父级 cost_code 与叶子共表。
    "cost_code_override": _Mirror(
        "cloud_cost_code_overrides", ("project_id", "cost_code", "field_key")
    ),
    "project_mapping": _Mirror("cloud_project_mapping", ("source_project_token",)),
    # 标准主数据编辑(M4.1 起逐步接入入队点)
    "project_master": _Mirror("cloud_project_master", ("project_id",)),
    "vendor_master": _Mirror("cloud_vendor_master", ("vendor_id",)),
    "vendor_mapping": _Mirror("cloud_vendor_mapping", ("raw_vendor_name",)),
    "cost_code_dict": _Mirror("cloud_cost_code_dict", ("code",)),
    "custom_cell_value": _Mirror("cloud_custom_cell_values", ("view_key", "row_key", "column_key")),
    "contract_ledger": _Mirror("cloud_contract_ledger", ("id",)),
    "contract_ledger_line": _Mirror("cloud_contract_ledger_lines", ("id",)),
    "worker_master": _Mirror("cloud_worker_master", ("id",)),
    "off_process_cost": _Mirror("cloud_off_process_cost", ("id",)),
    # 云端 AI 造价分析结果(待确认/已应用/已弃用): A 机分析、B 机能看 → 走镜像同步。
    # 本地表名 ``ai_cost_analysis``(无 cloud_ 前缀, 与 split_rows 一样表名即镜像表), 主键 ``id``。
    "ai_cost_analysis": _Mirror("ai_cost_analysis", ("id",)),
    # 个性化权限规则(Phase 5): 别机也按同一套规则判权 → 走镜像同步。
    "permission_rule": _Mirror("cloud_permission_rules", ("id",)),
    # 全量上云 Part 1(2026-06-17): 之前漏同步的用户数据 —— 预算工作簿/动态拍照/成本报告/
    # 合同人工归属/自定义列/列偏好/筛选词/用户·项目权限。均已带 org_id/updated_at/revision/is_deleted。
    "budget_version": _Mirror("cloud_project_budget_versions", ("project_id", "version_id")),
    "budget_tab": _Mirror("cloud_project_budget_tabs", ("project_id",)),
    "budget_import_batch": _Mirror("cloud_budget_import_batches", ("id",)),
    "budget_row": _Mirror("cloud_budget_rows", ("id",)),
    "cost_snapshot": _Mirror("cloud_cost_snapshots", ("id",)),
    "report_version": _Mirror("cloud_report_versions", ("id",)),
    "contract_row_override": _Mirror("cloud_contract_row_overrides", ("row_id",)),
    "custom_column": _Mirror("cloud_custom_columns", ("view_key", "column_key")),
    "user_column_pref": _Mirror("cloud_user_column_preferences", ("user_id", "view_key")),
    "filter_synonym": _Mirror("cloud_filter_synonyms", ("id",)),
    "user_project_perm": _Mirror("cloud_user_project_permissions", ("user_id", "project_id")),
    "rescue_request": _Mirror("cloud_rescue_requests", ("id",)),
    # 全量上云 Part 2(2026-06-17): 用户**手动改过的**拆分行(is_user_modified=1)。本地表 split_rows 即镜像表
    # (服务器同名 split_rows, 只收手动行)。同步键 = row_id: 新增手动行的 row_id 用 uuid 后缀(跨机唯一),
    # 编辑的自动行 row_id 各机一致(同源算出)→ 同一逻辑行同键, LWW 正确收敛。只有手动行(is_user_modified=1)
    # 才入队; 自动行不入队(别机由同源重算)。删除走软删 is_deleted=1。
    "split_row": _Mirror("split_rows", ("row_id",)),
}

#: S5: cell_state 迁镜像(默认关 = 现状 Lane A 时间戳差量推拉不变)。开(COSTFLOW_CELL_STATE_MIRROR=1)则
#: cell_state 进 Lane B changes-feed(同步键 record_id+column, 只手改 is_user_modified=1 行入队), Lane A 推拉
#: 旁路(见 push/pull), 从而可退役 Lane A 那 ~110 行专用代码。需 cell_state 本地列(_ensure_cell_state_sync_columns)
#: + 服务器侧同款列 + cf_stamp_server_time(owner 另跑 SQL)。import 时读 env(切换需重启进程)。
CELL_STATE_MIRROR = os.environ.get("COSTFLOW_CELL_STATE_MIRROR", "0") == "1"
if CELL_STATE_MIRROR:
    MIRROR_ENTITIES["cell_state"] = _Mirror("cell_state", ("record_id", "column"))
if source_row_delta_enabled():
    MIRROR_ENTITIES[SOURCE_ROW_ENTITY] = _Mirror(SOURCE_ROW_TABLE, ("source_key", "record_key"))


class SyncEngine:
    """抽干 `sync_queue` 并推到云端镜像表 + 顺带推 cell_state 水位线。"""

    def __init__(self, cloud, db):
        self.cloud = cloud
        self.db = db
        self.queue = SyncQueueDAO(db)
        # #6(水位线 held-back 可观测·2026-06-27): 已写过持久警告的 etype(本会话内去重, 防每 ~20s
        # 一个 tick 把同一张卡住的表重复刷屏)。新会话重置 → 慢性卡住每次开 app 仍重新浮现一次。
        self._held_back_logged: set = set()

    def _mirror_entities(self) -> dict[str, _Mirror]:
        """Return active mirror entities for this client, including gray-gated lanes."""

        mirrors = dict(MIRROR_ENTITIES)
        if source_row_delta_enabled(self.db):
            mirrors[SOURCE_ROW_ENTITY] = _Mirror(SOURCE_ROW_TABLE, ("source_key", "record_key"))
        return mirrors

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
        seen_keys: set = (
            set()
        )  # B6: 同 (entity_type, entity_key) 只推一次(抽干总重读本地最新, 重推冗余)
        for row in pending:
            qid = int(row["id"])
            etype = str(row["entity_type"] or "")
            attempts = int(row.get("attempts") or 0)
            mirror = self._mirror_entities().get(etype)
            if mirror is None:
                # 别处处理 / 后续子步处理 → 留在队列, 不动。
                result["skipped_unknown"] = int(result["skipped_unknown"]) + 1
                continue
            if attempts >= MAX_ATTEMPTS:
                # B6: 毒丸项置 dead 离开 pending 扫描(否则永停 pending、改动永远推不出、无人知)。
                self.queue.mark_dead(qid, "exceeded MAX_ATTEMPTS")
                result["skipped_maxattempts"] = int(result["skipped_maxattempts"]) + 1
                continue
            dedupe_key = (etype, str(row["entity_key"] or ""))
            if dedupe_key in seen_keys:
                # 本周期已推过同键 → 销账这条冗余, 不再重推(抽干已带最新本地状态)。
                self.queue.mark_done(qid)
                continue
            try:
                body = self._canonical_row(mirror, row)
                if body is None:
                    # 本地已无此行(且无法定位)→ 没什么可推, 销账免得反复重试。
                    self.queue.mark_done(qid)
                    continue
                self.cloud.push_rows(mirror.table, [body])
                self.queue.mark_done(qid)
                seen_keys.add(dedupe_key)
                if int(body.get("is_deleted") or 0) == 1:
                    result["deleted"] = int(result["deleted"]) + 1
                else:
                    result["pushed"] = int(result["pushed"]) + 1
            except Exception as e:  # noqa: BLE001 — 单条失败不连累整批
                msg = str(e)
                # 第3层 OCC: 服务器拒了「陈旧」写(NEW.revision<=OLD)→ 云端当前版本为显示权威,
                # 本地旧写进入冲突箱, 不再自动提版重推覆盖云端。
                if "stale write (occ)" in msg.lower():
                    # 握手**自己**负责销账本条 qid: 成功(adopt 或冲突)在内部 mark_done。握手未完成
                    # (服务器暂不可达/缺行)→ 返回 False, 这里 mark_failed 累计 attempts → 持续失败终将 dead 报警。
                    if self._handle_occ_reject(mirror, etype, body, qid, result):
                        result["occ_resolved"] = int(result.get("occ_resolved", 0)) + 1
                    else:
                        self.queue.mark_failed(qid, msg)
                        result["occ_retry"] = int(result.get("occ_retry", 0)) + 1
                else:
                    self.queue.mark_failed(qid, msg)
                    result["failed"] = int(result["failed"]) + 1

        # Cloud-ready hotfix: never infer source writes by scanning local cache.
        # Source rows may only be queued by explicit user import/refresh services.
        result["source_pushed"] = 0
        result["source_background_push_disabled"] = True
        result["push_skipped_reason"] = "background_source_publish_disabled"

        # 审计重做 Step2: 把本机新产生的审计行(修改记录/管理日志/单元格历史)追加推到云端。
        try:
            from .audit_sync import AuditSyncService

            result["audit_pushed"] = AuditSyncService(self.cloud, self.db).push()["pushed"]
        except Exception as e:  # noqa: BLE001 — 审计同步失败不连累其余车道
            result["audit_error"] = str(e)

        # 车道 A: cell_state 单元格水位线(沿用既有实现)。S5: flag 开则 cell_state 已走 Lane B changes-feed
        # (上面抽干队列时推), 这里旁路 Lane A 推送, 防双推。
        if not CELL_STATE_MIRROR:
            try:
                result["cell_state"] = self.cloud.push_local_changes(progress=progress)
            except Exception as e:  # noqa: BLE001
                result["cell_state_error"] = str(e)

        # B6: 顺手清掉早于 7 天的终态(done/dead)队列行, 防无界增长; dead 计数报警。
        try:
            self.queue.purge_terminal()
            result["dead"] = self.queue.dead_count()
        except Exception:  # noqa: BLE001
            pass

        # H2 体检守卫接入(2026-06-26): 每会话首次成功 push 在**后台同步线程**跑一次, 把 content_hash 归一到
        # 权威可重算口径(content_hash_for_db_row)→ 解锁同步集合判 + H3 Realtime。只读 + 只改 content_hash 元
        # 数据列(suppress_outbox 不入队、不动 updated_at/revision)→ **财务零影响**; 实测 4.8 万行 ~2s、修复分批
        # 提交不长锁。flag COSTFLOW_HASH_HEALTHCHECK(默认开)。
        global _HASH_HC_RAN
        if not _HASH_HC_RAN:
            try:
                from .mirror_write import HASH_HEALTHCHECK, verify_content_hash

                if HASH_HEALTHCHECK:
                    _HASH_HC_RAN = True
                    result["hash_healthcheck"] = verify_content_hash(self.db, repair=True)
            except Exception as e:  # noqa: BLE001 — 体检失败绝不连累同步
                result["hash_healthcheck_error"] = str(e)

        progress(
            f"同步上行: 推 {result['pushed']} / 删 {result['deleted']} / "
            f"单元格 {result['cell_state']}(失败 {result['failed']})。"
        )
        return result

    # ---- helpers ----
    def _canonical_row(
        self, mirror: _Mirror, row: Dict[str, object]
    ) -> Optional[Dict[str, object]]:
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
        out = {key: canon[key] for key in canon.keys()}
        if mirror.table == "cell_state":
            # Local-only sync metadata; the cloud row stores the business cell value.
            out.pop("sync_dirty", None)
            out.pop("server_updated_at", None)
        return out

    @staticmethod
    def _val_eq(a: object, b: object) -> bool:
        """OCC 内容比较的健壮相等。两边皆 None 相等; 仅一边 None 不等。

        **按操作数类型分流, 不按"能否 parse 成数"分流**(复审 REAL#1/#4/#5): 仅当两边都是真数值类型
        (int/float, 排除 bool)才按数值比 —— 消除 PostgREST 回 int 40000 vs 本地 float 40000.0 的假不等
        (REAL#6); 否则按**文本精确比**。这样数值型文本(如自定义格 value='00' vs '0'、'5.0' vs '5')绝不被
        float() 强转判等而**误当相同→静默 adopt 丢掉真实编辑**(那比误报冲突更糟, 违背「绝不静默丢」)。"""
        if a is None and b is None:
            return True
        if a is None or b is None:
            return False
        a_num = isinstance(a, (int, float)) and not isinstance(a, bool)
        b_num = isinstance(b, (int, float)) and not isinstance(b, bool)
        if a_num and b_num:
            return float(a) == float(b)  # int 40000 == float 40000.0(REAL#6)
        return str(a) == str(b)  # 文本(含数值型文本)精确比, 绝不强转误判等

    #: A6: 判断手改拆分行远端是否真与本地不同的内容列(不比 updated_at/revision 等元数据)。
    _SPLIT_CONTENT_COLS = (
        "split_amount",
        "project_name",
        "cost_code",
        "recognized_cost_code",
        "recognized_project_name",
        "recognized_project_id",
        "recognized_cost_code_state",
        "is_deleted",
    )
    _SPLIT_EMPTY_TEXT_COLS = frozenset(set(_SPLIT_CONTENT_COLS) - {"split_amount", "is_deleted"})

    @classmethod
    def _split_content_differs(cls, local, remote: Dict[str, object]) -> bool:
        """本地手改拆分行(sqlite Row)与远端(dict)的**内容**是否不同(任一内容列不等即真)。"""
        try:
            lkeys = set(local.keys())
        except Exception:  # noqa: BLE001
            lkeys = set()
        for c in cls._SPLIT_CONTENT_COLS:
            lv = local[c] if c in lkeys else None
            rv = remote.get(c)
            if c in cls._SPLIT_EMPTY_TEXT_COLS:
                lv = "" if lv is None else lv
                rv = "" if rv is None else rv
            elif c == "is_deleted":
                lv = int(lv or 0)
                rv = int(rv or 0)
            if not cls._val_eq(lv, rv):
                return True
        return False

    #: S5: 判断手改单元格远端是否真与本地不同的内容列(不比 updated_at/revision/source 等元数据)。
    #: cell_state 的「内容」= 单元格值 value + 软删标志 is_deleted; 与 Lane A 比对一致(它只比 value)。
    _CELL_STATE_CONTENT_COLS = ("value", "is_deleted")

    @classmethod
    def _cell_state_content_differs(cls, local, remote: Dict[str, object]) -> bool:
        """本地手改单元格(sqlite Row)与远端(dict)的**内容**是否不同(value/is_deleted 任一不等即真)。

        S5: 与 ``_split_content_differs`` 同款, 用 ``_val_eq`` 健壮相等(数值型文本如 '00' vs '0' 精确比,
        绝不 float 强转误判等而静默 adopt 丢真实编辑)。value 用 ``'' is None`` 归一(Lane A 写 ``value or ''``)。"""
        try:
            lkeys = set(local.keys())
        except Exception:  # noqa: BLE001
            lkeys = set()
        for c in cls._CELL_STATE_CONTENT_COLS:
            lv = local[c] if c in lkeys else None
            rv = remote.get(c)
            if c == "value":
                # Lane A 口径: 空与 None 等价(它一律 ``value or ''``); 避免 ''/None 抖动当成内容差。
                lv = "" if lv is None else lv
                rv = "" if rv is None else rv
            elif c == "is_deleted":
                lv = int(lv or 0)
                rv = int(rv or 0)
            if not cls._val_eq(lv, rv):
                return True
        return False

    @classmethod
    def _mirror_content_differs(cls, mirror: _Mirror, local, remote: Dict[str, object]) -> bool:
        """Whether local cached content differs from the cloud row, ignoring sync metadata."""

        if local is None:
            return True
        if mirror.table == "split_rows":
            return cls._split_content_differs(local, remote)
        if mirror.table == "cell_state":
            return cls._cell_state_content_differs(local, remote)
        try:
            lkeys = set(local.keys())
        except Exception:  # noqa: BLE001
            lkeys = set()
        ignore = {
            "org_id",
            "revision",
            "updated_at",
            "created_at",
            "deleted_at",
            "raw_json",
            "content_hash",
            "sync_dirty",
            "server_updated_at",
        }
        for key in (lkeys | set(remote)) - ignore:
            lv = local[key] if key in lkeys else None
            if not cls._val_eq(lv, remote.get(key)):
                return True
        return False

    @staticmethod
    def _row_to_plain_dict(row) -> Dict[str, object]:
        return {key: row[key] for key in row.keys()}

    def _conflict_actor(self) -> str:
        try:
            label = self.cloud.current_user_label()
        except Exception:
            label = ""
        if label:
            return str(label)
        try:
            user_id = self.cloud.current_user_id()
        except Exception:
            user_id = ""
        return str(user_id or "local")

    def _handle_occ_reject(
        self,
        mirror: _Mirror,
        etype: str,
        body: Optional[Dict[str, object]],
        qid: int,
        result: Dict[str, object],
    ) -> bool:
        """服务器 OCC 拒了陈旧写 → 云端权威 + 本地草稿留底。

        返回 True = 已处理; False = 未完成(服务器暂不可达/缺行),
        调用方 mark_failed 累计 attempts 终将 dead 报警。

        云端当前行立即写回本地显示层; 本地旧写只作为冲突草稿保存。只有用户在冲突箱显式选择
        “用我的覆盖云端”时, 才会基于当前服务器 revision 生成一条新的写入。"""
        if not body:
            return False
        try:
            org_id = str(body.get("org_id") or LOCAL_ORG_ID)
            keyvals = [body.get(c) for c in mirror.key_cols]
            if any(v is None for v in keyvals):
                return False
            eq: Dict[str, object] = {"org_id": org_id}
            eq.update({c: body.get(c) for c in mirror.key_cols})
            server = self.cloud.fetch_one(mirror.table, **eq)
            if not server:
                return False  # 服务器没这行却拒写 → 异常, 交给调用方累计重试(终将 dead 报警)
            srev = int(server.get("revision") or 0)
            ignore = {"revision", "updated_at", "created_at", "deleted_at", "org_id"}
            differs = any(
                not self._val_eq(body.get(k), server.get(k))
                for k in (set(body) | set(server)) - ignore
            )
            # 内容本就相同, 只是本地版本落后 → 采用服务器元数据即可(不算冲突)。销账本条。
            if not differs:
                self._write_remote(mirror, server, org_id, keyvals)
                self._apply_source_row_display_if_needed(mirror, server, result)
                self.queue.mark_done(qid)
                return True

            ekey = ":".join(str(v) for v in keyvals)
            ConflictLogDAO(self.db).append(
                entity_type=etype,
                entity_key=ekey,
                field_key="",
                local_value="(本机未同步草稿·已保留到冲突记录)",
                remote_value=f"(云端当前显示版本, 服务器 revision={srev})",
                payload={
                    "table": mirror.table,
                    "entity_type": etype,
                    "entity_key": ekey,
                    "key_cols": list(mirror.key_cols),
                    "key_values": keyvals,
                    "server_revision": srev,
                    "conflict_user": self._conflict_actor(),
                    "local_row": {k: body.get(k) for k in body if k != "raw_json"},
                    "server_row": {k: server.get(k) for k in server if k != "raw_json"},
                    "note": "云端当前版本已显示; 本机未同步修改已保存为冲突草稿, 不会自动覆盖云端。",
                },
            )
            result["occ_conflicts"] = int(result.get("occ_conflicts", 0)) + 1
            self._write_remote(mirror, server, org_id, keyvals)
            self._apply_source_row_display_if_needed(mirror, server, result)
            self.queue.mark_done(qid)
            return True
        except Exception:  # noqa: BLE001 — 握手失败退回普通重试(不销账), 绝不静默丢
            return False

    # ---- pull (车道 B 下行 + 车道 A 顺带) ----
    def pull(
        self,
        *,
        progress: Optional[Callable[[str], None]] = None,
        limit: int = 500,
    ) -> Dict[str, object]:
        """拉取云端镜像表并按云端权威显示/冲突草稿策略应用本地, 再拉一次 cell_state。

        未配置 / 未登录 → ``status='offline'`` 空转。``limit`` 透传给 cloud(每表上限)。"""
        progress = progress or (lambda m: None)
        result: Dict[str, object] = {
            "status": "ok",
            "applied": 0,
            # #9(B 端刷视图): 本轮真正应用了哪些实体类型(set)。UI 线程据此补刷那几张不在
            # _V2_MASTER_TABLES、也非 source/split 的显示相关表(off_process/识别覆盖/自定义格)。
            "applied_entities": set(),
            "conflicts": 0,
            "skipped_stale": 0,
            "protected_local": 0,  # legacy counter; kept for callers that display it
            "cloud_overrode_local": 0,
            "cell_state": 0,
        }
        if not (self.cloud.is_configured and self.cloud.is_logged_in):
            result["status"] = "offline"
            return result

        # P1 空转预检(2026-06-27): 先一次 RPC 问服务器「有没有任何镜像表有新行」, 确认**全无变化**才跳过
        # 下面 27 表逐表 pull(实测空转 tick 27 round-trip ≈1.4s → 一次 RPC ≈ms)。★fail-safe(铁律 不遗漏):
        # 仅当服务器**明确**答"无变化"才跳过; RPC 不可用/出错/不确定 → 照常全量 pull, 绝不因预检漏拉。
        mirror_pull_skipped = False
        if SYNC_IDLE_PRECHECK and self._idle_precheck_says_no_changes():
            result["idle_skipped"] = True
            # The precheck only covers MIRROR_ENTITIES. Do not return here:
            # source batches, audit rows, and Lane A cell_state have separate
            # watermarks/tables and must still run even when mirror tables are idle.
            mirror_pull_skipped = True

        # 卡顿根治(2026-06-23): 收集本周期要推进的各表水位线, 循环结束后**一个事务一次性写**。原先
        # 每表一条独立 INSERT OR REPLACE INTO sync_state 各抢一次全局写锁 → 十几条串行抢锁、每条等 1-6s,
        # 把主线程的状态栏刷新饿死几十秒(日志 _safe_sync 写风暴)。批量只把 N 次抢锁并成 1 次, 不改写入内容。
        watermarks_to_advance: List[tuple] = []
        # 注册表顺序即「主表先于子表」(contract_ledger 在 lines 前), dict 保序。
        for etype, mirror in () if mirror_pull_skipped else self._mirror_entities().items():
            try:
                wm = self._pull_watermark(etype)
                remote_rows = self.cloud.pull_rows(mirror.table, wm)
            except Exception as e:  # noqa: BLE001 — 单表失败不连累其余
                result.setdefault("errors", []).append(f"{etype}: {e}")  # type: ignore[attr-defined]
                continue
            if not remote_rows:
                continue
            pending = self._pending_keys(etype)
            max_ts = wm
            had_failure = False
            apply_failures = 0
            for remote in remote_rows:
                rts = _to_float(remote.get("updated_at"))
                if rts > max_ts:
                    max_ts = rts
                try:
                    self._apply_remote(mirror, etype, remote, rts, pending, result)
                except Exception as e:  # noqa: BLE001 — 单行失败不连累其余
                    had_failure = True
                    apply_failures += 1
                    result.setdefault("errors", []).append(  # type: ignore[attr-defined]
                        f"{etype} apply: {e}"
                    )
            # R6: 水位线 = 已见最大远端 ts(绝不用本地墙钟, 防时钟偏移漏行)。
            # ★但只在本表全部行都成功应用时才推进——否则把水位线留在原处, 下次整表重拉,
            #   绝不让某行 apply 失败却被水位线越过 → 该行永远 .gte 不到 → 永久漏行(审计 critical)。
            if not had_failure:
                watermarks_to_advance.append((etype, max_ts))
            else:
                # #6(纯可观测·2026-06-27): 该表有行 apply 失败 → 水位线按设计 held-back(下次整表重拉,
                # 绝不越过失败行=不漏行, 上面语义不变)。但若某表每轮都失败则水位线会**永久卡住**, 现状
                # 只在 in-memory result['errors'] 记录、打包版不可查 → 慢性卡住无人知晓。这里补一条**持久**
                # 警告日志(同 #3 入队失败日志范式), 让打包版可诊断。绝不改任何同步行为/数据(只多一条日志)。
                self._log_watermark_held_back(etype, wm, apply_failures)

        # 卡顿根治: 各表水位线推进合并成一个事务一次提交(只把 N 次抢锁并成 1 次)。不改写入内容、不改
        # 「只在该表全部行成功应用才推进」的语义(had_failure 的表本就没进 watermarks_to_advance)。
        # 批量失败 → 退回逐条(仍正确, 只是慢), 绝不丢水位线推进。
        if watermarks_to_advance:
            try:
                with self.db.transaction():
                    for _et, _ts in watermarks_to_advance:
                        self._set_pull_watermark(_et, _ts)
            except Exception:  # noqa: BLE001 — 批量失败退回逐条, 仍正确
                for _et, _ts in watermarks_to_advance:
                    try:
                        self._set_pull_watermark(_et, _ts)
                    except Exception:
                        pass

        # M4.3 源数据整批同步: 拉云端整批, 某源内容变了就整批替换本地 flow_transactions。
        # ``source_applied`` 非空 → 派生(拆分/识别)已过时, UI 线程据此触发一次「重拆 + 刷新」。
        try:
            from .source_sync import SourceSyncService

            row_sources = list(result.get("source_applied") or [])
            src = SourceSyncService(self.cloud, self.db).pull()
            result["source_applied"] = list(dict.fromkeys(row_sources + list(src["applied"])))
        except Exception as e:  # noqa: BLE001 — 源数据同步失败不连累其余
            result["source_error"] = str(e)

        # 审计重做 Step2: 拉云端审计行, 按 uid 去重追加(各机汇总全员的改动 + 单元格历史)。
        try:
            from .audit_sync import AuditSyncService

            au = AuditSyncService(self.cloud, self.db).pull()
            result["audit_inserted"] = au["inserted"]
            result["audit_restored"] = au["restored"]
        except Exception as e:  # noqa: BLE001 — 审计同步失败不连累其余
            result["audit_error"] = str(e)

        # 车道 A: cell_state 单元格水位线下行(沿用既有实现, 自带 last_pull 水位线 + 冲突返回)。S5: flag 开则
        # cell_state 已在上面 Lane B 抽干(_apply_remote 应用), 这里旁路 Lane A 下行, 防双拉/双冲突。
        result.setdefault("cell_state", 0)
        if not CELL_STATE_MIRROR:
            try:
                applied, conflicts = self.cloud.pull_remote_changes(progress=progress)
                result["cell_state"] = applied
                result["cell_state_conflicts"] = len(conflicts)
                # ★B4 冲突收件箱: 车道 A 的冲突过去只计数就丢了。现在云端版本先显示, 本地草稿
                #   写入 conflict_log。只跳过完全相同的未处理值对; 同一格后续产生的新草稿必须保留。
                clog = ConflictLogDAO(self.db)
                for cf in conflicts:
                    ekey = f"{cf.record_id}:{cf.column}"
                    if clog.has_unresolved_value(
                        "cell_state",
                        ekey,
                        field_key=cf.column,
                        local_value=str(cf.local_value),
                        remote_value=str(cf.remote_value),
                    ):
                        continue
                    clog.append(
                        entity_type="cell_state",
                        entity_key=ekey,
                        field_key=cf.column,
                        local_value=str(cf.local_value),
                        remote_value=str(cf.remote_value),
                        payload={
                            "record_id": cf.record_id,
                            "column": cf.column,
                            "local_ts": cf.local_updated_at,
                            "remote_ts": cf.remote_updated_at,
                            "conflict_user": self._conflict_actor(),
                            "note": "云端当前版本已显示; 本地修改已保存为冲突草稿。",
                        },
                    )
            except Exception as e:  # noqa: BLE001
                result["cell_state_error"] = str(e)

        progress(
            f"同步下行: 应用 {result['applied']} / 冲突 {result['conflicts']} / "
            f"单元格 {result['cell_state']}。"
        )
        return result

    def sync(
        self, *, progress: Optional[Callable[[str], None]] = None
    ) -> Dict[str, Dict[str, object]]:
        """一键双向: **先 push 后 pull**(先把本地改动推上去, 再拉别人的下来, 减少无谓冲突)。"""
        push_res = self.push(progress=progress)
        pull_res = self.pull(progress=progress)
        # 卡顿根治(2026-06-23 用户机日志): 每个同步周期末尾回收 WAL, 不让它被反复重拆/同步写撑到 ~90MB
        # (巨 WAL 会让主线程状态栏的只读全表指纹读放大成几十秒冻结)。TRUNCATE 非阻塞——有读者占用就只
        # checkpoint 不缩文件、绝不挂起; 任何失败都吞掉, 绝不连累同步。只回收 WAL, 不改任何同步内容。
        # S1 空转闸: 这轮真没写东西(没推/没删/没应用任何行)→ WAL 没增长 → 跳过 checkpoint, 省一次
        # 独占锁抢夺(空转时它是纯浪费且会阻塞别机)。flag 关 → 恢复每轮都 checkpoint(零数据变)。
        if (not SYNC_IDLE_GATE) or self._tick_wrote(push_res, pull_res):
            try:
                self.db.checkpoint(truncate=True)
            except Exception:  # noqa: BLE001 — WAL 回收尽力而为, 失败不影响同步正确性
                pass
        return {"push": push_res, "pull": pull_res}

    @staticmethod
    def _tick_wrote(push_res: Dict[str, object], pull_res: Dict[str, object]) -> bool:
        """这轮 sync 是否对本地/云端真写了行(决定要不要回收 WAL)。空转(全 0)→ False。

        统计**写动作**: 上行 推/删/单元格, 下行 应用/单元格/手改拆分行/整批源替换(source_applied 是 list)。
        指纹/水位线推进不算"写业务行", 但它们极轻、不撑 WAL, 不纳入即可。任何取数异常 → 保守判 True
        (照常 checkpoint), 绝不因判断失误漏回收 WAL。"""
        try:

            def _n(d: object, k: str) -> int:
                return int((d or {}).get(k) or 0) if isinstance(d, dict) else 0  # type: ignore[union-attr]

            wrote = (
                _n(push_res, "pushed")
                + _n(push_res, "deleted")
                + _n(push_res, "cell_state")
                + _n(pull_res, "applied")
                + _n(pull_res, "cell_state")
                + _n(pull_res, "split_applied")
            )
            sa = pull_res.get("source_applied") if isinstance(pull_res, dict) else None
            if isinstance(sa, (list, tuple)):
                wrote += len(sa)
            elif sa:
                wrote += 1
            return wrote > 0
        except Exception:  # noqa: BLE001 — 判断失误就保守 checkpoint, 不冒漏回收 WAL 的险
            return True

    # ---- pull helpers ----
    def _where(self, mirror: _Mirror) -> str:
        return " AND ".join(f"{c}=?" for c in mirror.key_cols)

    def _local_row_dict(
        self, mirror: _Mirror, org_id: str, keyvals: List[object]
    ) -> Optional[Dict[str, object]]:
        row = self.db.fetchone(
            f"SELECT * FROM {mirror.table} WHERE org_id=? AND {self._where(mirror)}",  # noqa: S608
            (org_id, *keyvals),
        )
        return self._row_to_plain_dict(row) if row is not None else None

    def _record_cloud_authority_conflict(
        self,
        *,
        mirror: _Mirror,
        etype: str,
        ekey: str,
        field_key: str,
        local_row: Optional[Dict[str, object]],
        remote: Dict[str, object],
        local_value: str,
        remote_value: str,
        lts: float,
        rts: float,
        result: Dict[str, object],
    ) -> None:
        ConflictLogDAO(self.db).append(
            entity_type=etype,
            entity_key=ekey,
            field_key=field_key,
            local_value=local_value,
            remote_value=remote_value,
            payload={
                "table": mirror.table,
                "entity_type": etype,
                "entity_key": ekey,
                "key_cols": list(mirror.key_cols),
                "local_row": local_row or {},
                "server_row": {k: remote.get(k) for k in remote if k != "raw_json"},
                "server_revision": int(remote.get("revision") or 0),
                "conflict_user": self._conflict_actor(),
                "local_ts": lts,
                "remote_ts": rts,
                "note": "云端当前版本已显示; 本机修改已保存为冲突草稿, 不会自动覆盖云端。",
            },
        )
        result["conflicts"] = int(result["conflicts"]) + 1

    # revision 列存在但**非权威裁判键**的表 → 强制走墙钟 LWW(不可用 revision 主序 OCC)。
    # ``split_rows``: v28 给它加了 revision 列(辅助写入计数), 但其多条写路径(_insert_split_row 的
    # INSERT OR REPLACE 把 revision 重置回 DEFAULT 1, 手动编辑/软删才 revision=revision+1)使 revision
    # 在同一 row_id 上**非单调**, 拿来当 OCC 主序会比错。服务器也**未**对 split_rows 挂 OCC(它不在握手
    # 白名单)→ 客户端必须同样退回墙钟, 两侧口径才一致。审计 #4(2026-06-21): 此前 _table_has_revision
    # 误返回 True 致 pull 走 revision OCC, 与注释/服务器漂移。
    # S5(cell_state 迁 Lane B): cell_state 的 revision 列由 _ensure_cell_state_sync_columns 补, 但
    # CellStateDAO.upsert(db.py)**从不 +1**(永远停在 DEFAULT 1)→ 非单调、不可作 OCC 主序; 服务器侧
    # cloud_cell_state_mirror.sql 明确「cell_state 不挂 OCC cf_reject_stale_write(不在 handshake_tbls 白名单)」。
    # 故客户端必须同 split_rows 退回服务器 updated_at 口径, 与服务器一致——否则 pull 走
    # revision 主序(全 1 平局后再比墙钟, 看似无害), 而 push 在「忠实复刻服务器」演练里会被 revision<=cur OCC
    # 误拒、每次重编辑都触发一次伪冲突握手。
    _WALL_CLOCK_ONLY_TABLES = frozenset({"split_rows", "cell_state"})

    def _table_has_revision(self, table: str) -> bool:
        """该镜像表的 ``revision`` 列是否可作 pull 比较的**权威主序**(A3: revision OCC vs 纯墙钟)。

        多数镜像表 ``revision`` 每次写 +1 单调 → 用作 OCC 主序; ``split_rows`` 虽有 revision 列但非单调,
        在 ``_WALL_CLOCK_ONLY_TABLES`` 里被强制返回 False → 退回 ``updated_at`` 墙钟 LWW(与服务器一致)。
        结果缓存, 避免每行都 PRAGMA。"""
        if table in self._WALL_CLOCK_ONLY_TABLES:
            return False
        cache = getattr(self, "_rev_col_cache", None)
        if cache is None:
            cache = {}
            self._rev_col_cache = cache
        if table not in cache:
            try:
                cols = {r["name"] for r in self.db.fetchall(f"PRAGMA table_info({table})")}
            except Exception:  # noqa: BLE001 — 取不到列就当没有 revision, 走墙钟兜底
                cols = set()
            cache[table] = "revision" in cols
        return cache[table]

    def _apply_remote(
        self,
        mirror: _Mirror,
        etype: str,
        remote: Dict[str, object],
        rts: float,
        pending: set,
        result: Dict[str, object],
    ) -> None:
        """把一条远端行应用到本地镜像表; 远端覆盖本地草稿时先记冲突。"""
        org_id = str(remote.get("org_id") or LOCAL_ORG_ID)
        keyvals: List[object] = []
        for c in mirror.key_cols:
            v = remote.get(c)
            if v is None:
                return  # 主键不全 → 跳过这条
            keyvals.append(v)
        has_rev = self._table_has_revision(mirror.table)
        sel = "updated_at, revision" if has_rev else "updated_at"
        local = self.db.fetchone(
            f"SELECT {sel} FROM {mirror.table} WHERE org_id=? AND {self._where(mirror)}",  # noqa: S608
            (org_id, *keyvals),
        )
        if local is not None:
            lts = _to_float(local["updated_at"])
            # A3(2026-06-18, #14 同源加固): revision 主序 OCC 替纯墙钟 LWW。本地每次编辑/软删都
            # ``revision=revision+1``(db.py 全线), 故「高 revision = 改得更多 = 该赢」; 仅 revision 相等
            # (或无此列, 如 split_rows)才回退 ``updated_at`` 墙钟当 tiebreaker。平局(<=)仍本地赢。
            # → 直接消灭「本地改得更多却被别机旧时钟的陈旧行覆盖」这一类墙钟偏差丢数据。
            if has_rev:
                lrev = int(local["revision"] or 0)
                rrev = int(remote.get("revision") or 0)
                remote_newer = (rrev > lrev) or (rrev == lrev and rts > lts)
            else:
                remote_newer = rts > lts
            ekey = ":".join(str(v) for v in keyvals)
            local_row = self._local_row_dict(mirror, org_id, keyvals)
            conflict_recorded = False
            if not remote_newer:
                # Cloud is the display authority. A newer-looking local timestamp/revision can
                # be an old cache or a clock artifact, so it must not block a pulled cloud row.
                # If there is no content difference, this is just an idempotent duplicate.
                if not self._mirror_content_differs(mirror, local_row, remote):
                    result["skipped_stale"] = int(result["skipped_stale"]) + 1
                    return
                # Only an actual pending write is a sync conflict. Non-pending local cache
                # divergence is overwritten by the cloud row; historical local edits can use
                # the explicit local-rescue flow instead of blocking convergence.
                if ekey in pending:
                    self._record_cloud_authority_conflict(
                        mirror=mirror,
                        etype=etype,
                        ekey=ekey,
                        field_key="",
                        local_row=local_row,
                        remote=remote,
                        local_value="(本地待同步修改·已保存为冲突草稿)",
                        remote_value="(云端当前版本·当前已显示)",
                        lts=lts,
                        rts=rts,
                        result=result,
                    )
                    conflict_recorded = True
                    self.queue.mark_done_for_entity(etype, ekey)
                    result["cloud_overrode_local"] = int(result.get("cloud_overrode_local", 0)) + 1
            if not conflict_recorded and ekey in pending:
                self._record_cloud_authority_conflict(
                    mirror=mirror,
                    etype=etype,
                    ekey=ekey,
                    field_key="",
                    local_row=local_row,
                    remote=remote,
                    local_value="(本地待同步修改·已保存为冲突草稿)",
                    remote_value="(云端较新版本·当前已显示)",
                    lts=lts,
                    rts=rts,
                    result=result,
                )
                conflict_recorded = True
                self.queue.mark_done_for_entity(etype, ekey)
                result["cloud_overrode_local"] = int(result.get("cloud_overrode_local", 0)) + 1
            # split_rows 暂按云端时间权威: 远端较新时显示云端, 本地手改差异只进冲突草稿。
            if mirror.table == "split_rows":
                if (
                    not conflict_recorded
                    and remote_newer
                    and local_row is not None
                    and int((local_row.get("is_user_modified") if local_row else 0) or 0) == 1
                    and self._split_content_differs(local_row, remote)
                ):
                    self._record_cloud_authority_conflict(
                        mirror=mirror,
                        etype=etype,
                        ekey=ekey,
                        field_key="",
                        local_row=local_row,
                        remote=remote,
                        local_value="(本地手改拆分行·已保存为冲突草稿)",
                        remote_value="(云端较新版本·当前已显示)",
                        lts=lts,
                        rts=rts,
                        result=result,
                    )
                    result["cloud_overrode_local"] = int(result.get("cloud_overrode_local", 0)) + 1
            # cell_state 迁 Lane B 时同样云端显示权威; is_user_modified 只保留业务含义, 不再挡同步。
            if mirror.table == "cell_state":
                if (
                    not conflict_recorded
                    and remote_newer
                    and local_row is not None
                    and int((local_row.get("is_user_modified") if local_row else 0) or 0) == 1
                    and int((local_row.get("is_deleted") if local_row else 0) or 0) == 0
                    and self._cell_state_content_differs(local_row, remote)
                ):
                    self._record_cloud_authority_conflict(
                        mirror=mirror,
                        etype=etype,
                        ekey=ekey,
                        field_key=str(keyvals[1]) if len(keyvals) > 1 else "",
                        local_row=local_row,
                        remote=remote,
                        local_value="(本地手改单元格·已保存为冲突草稿)",
                        remote_value="(云端较新版本·当前已显示)",
                        lts=lts,
                        rts=rts,
                        result=result,
                    )
                    result["cloud_overrode_local"] = int(result.get("cloud_overrode_local", 0)) + 1
        # cell_state 落地远端时保留人工覆盖业务含义, 但清同步 dirty; 后续不会因 is_user_modified=1 自动回推。
        write_remote = remote
        if mirror.table == "cell_state":
            write_remote = dict(remote)
            write_remote["is_user_modified"] = int(write_remote.get("is_user_modified") or 1)
            write_remote["sync_dirty"] = 0
            write_remote["server_updated_at"] = rts
            write_remote["source"] = "cloud"
        self._write_remote(mirror, write_remote, org_id, keyvals)
        if mirror.table == SOURCE_ROW_TABLE:
            changed_source = apply_cloud_source_row_to_flow(self.db, write_remote)
            if changed_source:
                applied_sources = result.setdefault("source_applied", [])
                if isinstance(applied_sources, list) and changed_source not in applied_sources:
                    applied_sources.append(changed_source)
        result["applied"] = int(result["applied"]) + 1
        # #9(B 端刷视图): 记下应用了的实体类型, UI 线程据此补刷显示相关但现有路径不覆盖的表。
        ents = result.get("applied_entities")
        if isinstance(ents, set):
            ents.add(etype)
        # v28: 手动拆分行被拉下来 → 计数, UI 线程据此重水合引擎 + 刷新(否则别机改动要重启才见)。
        if mirror.table == "split_rows":
            result["split_applied"] = int(result.get("split_applied", 0)) + 1

    def _write_remote(
        self,
        mirror: _Mirror,
        remote: Dict[str, object],
        org_id: str,
        keyvals: List[object],
    ) -> None:
        """整行替换式落地远端行: 先按主键删本地行再插完整远端行(PK 无关, 兼容 org+key / id 两种主键)。

        只取本地表真实存在的列(过滤掉远端可能多出的列, 防 schema 漂移报错)。"""
        cols = {r["name"] for r in self.db.fetchall(f"PRAGMA table_info({mirror.table})")}
        data = {k: v for k, v in remote.items() if k in cols}
        if not data:
            return
        names = list(data)
        # 第1层 outbox: pull 落地是「应用云端」非「用户改」→ 抑制触发器, 否则刚拉下来的行又入队推回去(乒乓)。
        with self.db.transaction(suppress_outbox=True) as conn:
            conn.execute(
                f"DELETE FROM {mirror.table} WHERE org_id=? AND {self._where(mirror)}",  # noqa: S608
                (org_id, *keyvals),
            )
            conn.execute(
                f"INSERT INTO {mirror.table}({', '.join(names)}) "  # noqa: S608 — 列名来自本地 PRAGMA
                f"VALUES({', '.join('?' for _ in names)})",
                tuple(data[c] for c in names),
            )

    def _apply_source_row_display_if_needed(
        self, mirror: _Mirror, row: Dict[str, object], result: Dict[str, object]
    ) -> None:
        """Keep source-row OCC resolution aligned with the visible source cache."""

        if mirror.table != SOURCE_ROW_TABLE:
            return
        source_key = apply_cloud_source_row_to_flow(self.db, row)
        if not source_key:
            return
        sources = list(result.get("source_applied") or [])
        sources.append(source_key)
        result["source_applied"] = list(dict.fromkeys(sources))

    def converge_if_needed(
        self, *, progress: Optional[Callable[[str], None]] = None
    ) -> Dict[str, object]:
        """开机/登录后**自动与云端对齐**: 先轻量对账(各表行数), 有不一致才跑一次安全补齐, 都一致则只做
        普通增量 sync。让「打开软件 = 自动对齐」, 用户无需点「一键全量补齐」按钮; 已对齐时只付增量 sync 的
        轻量代价(不做全量重拉)。返回里始终带 ``pull`` 键, 供后台同步完成回调判断是否需要重载视图。

        未登录/未配置 → 空转。对账本身失败(如某表云端缺失)不拦正常同步 → 退回普通 sync。"""
        if not (
            getattr(self.cloud, "is_configured", False)
            and getattr(self.cloud, "is_logged_in", False)
        ):
            return {"status": "offline"}
        progress = progress or (lambda m: None)
        try:
            from .reconcile import reconcile, summarize  # 延迟导入避免与 reconcile 循环依赖

            results = reconcile(self.cloud, self.db, progress=progress)
            _ok, bad = summarize(results)
        except Exception as e:  # noqa: BLE001 — 对账失败不该拦住正常同步
            res = self.sync(progress=progress)
            return {"status": "reconcile_failed", "error": str(e), "converged": False, **res}
        if bad == 0:
            # 已对齐: 只做普通增量 sync(把刚发生的改动推/拉一下), 不做全量重拉。
            res = self.sync(progress=progress)
            return {"status": "aligned", "converged": False, **res}
        # 有表对不上: 跑一次安全补齐(只补缺口, 绝不覆盖两边都有的行)。统一暴露 ``pull`` 键。
        cres = self.reconcile_and_converge(progress=progress)
        return {
            "status": "converged",
            "converged": True,
            "enqueued_missing": cres.get("enqueued_missing", 0),
            "push": cres.get("push", {}),
            "pull": cres.get("pulled_first", {}),
        }

    def _pending_keys(self, etype: str) -> set:
        """该 entity_type 当前仍 ``pending`` 的 entity_key 集合(= 本地脏未推的键, 用于冲突提醒)。"""
        rows = self.db.fetchall(
            "SELECT entity_key FROM sync_queue WHERE entity_type=? AND status='pending'",
            (etype,),
        )
        return {str(r["entity_key"]) for r in rows}

    def _idle_precheck_says_no_changes(self) -> bool:
        """P1 空转预检: 服务器是否**确认**「无任何镜像表有 ``updated_at > 本表水位线`` 的行」(可跳过 27
        表逐表 pull)。

        ★fail-safe(铁律 不遗漏): 仅当服务器 RPC **明确**返回 ``False``(无变化)才返 True(可跳过); RPC
        不可用/出错/不确定(``None``)或答有变化(``True``)→ 返 False(调用方照常全量 pull, 绝不漏拉)。
        水位线用与 pull 循环**同一** ``_pull_watermark``, 服务器逐表 ``exists(updated_at>wm)`` 与本地逐表
        pull 判定一致; 空表(无行)→服务器 exists=false 不误报、慢表(水位线低)→exists 查得到不漏报。"""
        try:
            mirrors = self._mirror_entities()
            wms = {mirrors[et].table: self._pull_watermark(et) for et in mirrors}
            changed = self.cloud.any_changes_since(wms)
        except Exception:  # noqa: BLE001 — 取水位线/RPC 调用失败(含 cloud 无此方法)→ 不跳过(fail-safe)
            return False
        return changed is False

    def _log_watermark_held_back(self, etype: str, wm: float, n_failures: int) -> None:
        """#6: 某表 pull 水位线因 apply 失败 held-back 时写一条**持久**警告日志(打包版可查)。

        语义零变化——水位线本就该停在原处(下次整表重拉=不漏行); 这里只把「停住了」这件事写到
        ``error_guard`` 的日志文件, 否则慢性卡住(每轮都失败)只在内存 result 里、关 app 即丢、无人知晓。
        本会话内同一 etype 只写一次(去重防每 ~20s 一个 tick 刷屏)。日志本身全程 try-wrap —— 可观测性
        **绝不**允许连累同步主流程(写日志失败也得当没事继续)。"""
        try:
            if etype in self._held_back_logged:
                return
            self._held_back_logged.add(etype)
            from . import error_guard

            error_guard.log_exception(
                RuntimeError(
                    f"pull 水位线 held-back: 表 {etype} 在水位线 {wm} 处有 {n_failures} 行 apply 失败, "
                    f"水位线按设计停在原处(下次整表重拉, 不漏行); 若每轮都失败则会永久卡住, 请查 "
                    f"result['errors'] 里 '{etype} apply:' 的具体原因(疑 RLS/FK/schema)。"
                ),
                context="sync pull watermark held-back (#6 可观测)",
            )
        except Exception:  # noqa: BLE001 — 纯可观测, 写日志失败绝不连累同步
            pass

    def _pull_watermark(self, etype: str) -> float:
        row = self.db.fetchone("SELECT value FROM sync_state WHERE key=?", (f"pull_wm:{etype}",))
        return _to_float(row["value"]) if row is not None else 0.0

    def _set_pull_watermark(self, etype: str, ts: float) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO sync_state(key, value, updated_at) VALUES(?,?,?)",
            (f"pull_wm:{etype}", str(ts), time.time()),
        )

    # ---- 状态对齐(reconcile & converge): 数据对账「一键全量补齐」(同步硬化 第一步) ----
    # owner 2026-06-17: 增量同步只传「改动」, 同步开通前/没接上的**存量**数据会永远对不上(对账亮红灯)。
    # 这是把「数据对账(只量差异)」升级成「量完安全补齐」的第一步, **纯客户端、不改服务器**:
    #   ① 重置水位线 + 全量 pull —— 把「云端有、本机没有」的行拉下来(走既有 LWW, **绝不**覆盖本地更新的行)。
    #   ② 只把「云端仍没有」的本地行入队上推 —— 纯补缺口, **绝不**用可能陈旧的本地行去覆盖两边都有的云端行
    #      (这正是 owner 最担心的「旧机器悄悄盖掉新数据」, 本步从设计上避免)。
    # 「两边都有但内容不同」的并发冲突 = 留给后续「版本号乐观锁(OCC)」阶段处理; 本步只做安全补缺口。
    def reset_all_pull_watermarks(self) -> None:
        """把所有镜像表的拉取水位线清零 → 下次 pull 全量重取(对账补齐用)。"""
        for etype in self._mirror_entities():
            self._set_pull_watermark(etype, 0.0)

    def enqueue_missing_local_rows(
        self, *, progress: Optional[Callable[[str], None]] = None
    ) -> int:
        """把「云端没有」的本地镜像行入队上推(安全补缺: 纯新增, 不碰两边都有的行)。返回入队条数。

        逐表: 取云端该表全部行的主键集合, 凡本地有、云端键不在其中 → 入队上推。某表云端不存在/网络错
        只跳过该表, 不连累其余。"""
        progress = progress or (lambda m: None)
        n = 0
        for etype, mirror in self._mirror_entities().items():
            progress(f"核对 {mirror.table} …")
            try:
                remote = self.cloud.pull_rows(mirror.table, 0.0)
            except Exception:  # noqa: BLE001 — 云端无此表/网络问题 → 跳过该表
                continue
            remote_keys = {tuple(str(r.get(k)) for k in mirror.key_cols) for r in remote}
            # split_rows 铁律: 只有用户**手动改过的**行(is_user_modified=1)才同步; 自动拆分行各机由
            # 同源重算、绝不上云(见 Part2)。补缺口同样只补手动行, 否则会把自动行误推上云。
            extra = " AND is_user_modified=1" if etype == "split_row" else ""
            local = self.db.fetchall(
                f"SELECT * FROM {mirror.table} WHERE org_id=?{extra}",  # noqa: S608 — 片段来自固定 registry
                (LOCAL_ORG_ID,),
            )
            for r in local:
                key = tuple(str(r[k]) for k in mirror.key_cols)
                if key in remote_keys:
                    continue  # 两边都有 → 不强推(避免陈旧覆盖)
                self.queue.enqueue(
                    entity_type=etype,
                    entity_key=":".join(key),
                    action="upsert",
                    payload={"org_id": LOCAL_ORG_ID, **{k: r[k] for k in mirror.key_cols}},
                )
                n += 1
        return n

    def reconcile_and_converge(
        self, *, progress: Optional[Callable[[str], None]] = None
    ) -> Dict[str, object]:
        """数据对账「一键全量补齐」: 安全双向补缺口(拉下云端独有 + 上推本地独有), 不覆盖两边都有的行。

        未配置 / 未登录 → 空转返回 ``status='offline'``。"""
        progress = progress or (lambda m: None)
        if not (
            getattr(self.cloud, "is_configured", False)
            and getattr(self.cloud, "is_logged_in", False)
        ):
            return {"status": "offline"}
        # ① 先把云端独有的行拉下来(全量重取, LWW 不覆盖本地更新的)。
        progress("拉取云端数据 …")
        self.reset_all_pull_watermarks()
        pull_res = self.pull(progress=progress)
        # ①.5 存量去重收云端: 全量 pull 会把**别机**遗留的随机 id 行拉成本地活行(本机之前没见过、
        #      故没法墓碑它们)。这里立即用确定性内容标识把本地(= 全网并集)再归一一次: 同一逻辑记录写到
        #      同一 target、所有随机 id 打墓碑并入队 → 上推阶段就把云端的旧重复一并收敛。客户端做精确归一
        #      (复用 Phase A 的 _norm_*), 免去在服务器重写哈希的高风险 SQL。force 绕过一次性守卫; 内部按
        #      「有活儿才动」+ 仅首次备份, 无重复行时空转。失败不拦补齐。
        try:
            dedup_res = self.db._dedup_stable_ids_once(force=True)
        except Exception as e:  # noqa: BLE001 — 去重失败不拦正常补齐
            dedup_res = {"status": "error", "error": str(e)}
        # ② 再把云端仍缺的本地行入队上推(纯补缺)。
        progress("核对本地独有数据 …")
        enqueued = self.enqueue_missing_local_rows(progress=progress)
        # ②.5 收口「云端过期手改拆分行」(owner 2026-06-26, 数据对账 -57 取证根因 ①b): 手改行被改回
        #      自动/重识别重置后, 本机变 is_user_modified=0, 但 split_rows 铁律「只推手改行」致这转变
        #      传不上云 → 云端死守旧手改副本(本机 68 / 云端 125 永久对不上)。这里把这类「云端仍是
        #      有效手改、本机已降级」的行入队, push 重读本机当前态覆盖云端 → 云端从手改集掉出、对账收敛。
        demoted_stale = self._enqueue_demoted_cloud_manual_split_rows(progress=progress)
        # 反复抽干队列直到清空: 单次 push 上限 200, 而存量补传可能上千条 → 一次 push 推不完。
        # 每轮推不动(失败/无 pending)即停, 绝不死循环。
        progress("上传本地缺失数据 …")
        pushed_total = 0
        deleted_total = 0
        last: Dict[str, object] = {}
        for _ in range(1000):  # 硬上限防极端情况死循环(1000×200=20万行, 远超实际)
            last = self.push(progress=progress)
            moved = int(last.get("pushed", 0)) + int(last.get("deleted", 0))
            pushed_total += int(last.get("pushed", 0))
            deleted_total += int(last.get("deleted", 0))
            row = self.db.fetchone("SELECT COUNT(*) AS c FROM sync_queue WHERE status='pending'")
            remaining = int(row["c"]) if row else 0
            if remaining == 0 or moved == 0:
                break
        return {
            "status": "ok",
            "pulled_first": pull_res,
            "dedup": dedup_res,
            "enqueued_missing": enqueued,
            "demoted_stale": demoted_stale,
            "push": {**last, "pushed": pushed_total, "deleted": deleted_total},
        }

    def _enqueue_demoted_cloud_manual_split_rows(
        self, *, progress: Optional[Callable[[str], None]] = None
    ) -> int:
        """★Bug5 收口(owner 2026-06-26): 修「手改→自动(或删)的转变没传到云端」造成的云端过期手改孤儿。

        数据对账 ``拆分行(仅手动)`` 本机 68 / 云端 125 / -57, 取证铁证 57 行全是「本机已撤销回自动
        (is_user_modified=0), 云端仍是有效手改」。根因: split_rows 铁律「只推 is_user_modified=1」→ 行从
        手改变回自动后不再入队, 「它已不是手改」传不上云。本机正向修 ``_v2_reconcile_reverted_manual_rows``
        只管之后的转变, 不回头清存量(且当时可能卡同步积压没送达)。这里在 converge 收尾扫云端有效手改行,
        把「本机已降级」的入队 → push 走 ``_canonical_row`` 重读本机当前整行覆盖云端 → 云端该行变
        is_user_modified=0(或墓碑) → ``remote_count(user_modified_only)`` 掉出 → 对账收敛。返回入队条数。

        安全三闸(owner 红线: 不错乱/不遗漏/不旧盖新):
        ① 本机**没有**该 row_id → 跳过不碰(绝不对未载入记录的行推删);
        ② 本机仍是**有效手改**(is_user_modified=1 且未删) → 跳过保留(两边一致);
        ③ 仅 ``本机 revision >= 云端 revision`` 才入队(防用旧本机态覆盖更新的云端手改; 多机冲突已由
           前面全量 pull 的 LWW 仲裁——本机降级若更旧, pull 阶段已被云端手改覆盖回 is_user_modified=1,
           本步自然在闸②跳过)。
        幂等: push 重读 canonical; 跑第二次云端已 is_user_modified=0 → 不再命中下面的「有效手改」过滤。
        """
        progress = progress or (lambda m: None)
        mirror = MIRROR_ENTITIES.get("split_row")
        if mirror is None:
            return 0
        progress("收口云端过期手改拆分行 …")
        try:
            cloud_rows = self.cloud.pull_rows_columns(
                "split_rows",
                0.0,
                ["row_id", "is_user_modified", "is_deleted", "revision"],
                order_by=("row_id",),
            )
        except Exception as e:  # noqa: BLE001 — 云端无此表/网络/旧客户端无 pull_rows_columns → 跳过收口
            # 打日志(非静默): 否则旧客户端/网络异常时本步悄悄跳过, 用户/支持无法诊断为何 -57 没收敛。
            print(f"_enqueue_demoted_cloud_manual_split_rows 跳过(云端取数失败): {e}")
            return 0
        n = 0
        for cr in cloud_rows:
            if int(cr.get("is_user_modified") or 0) != 1 or int(cr.get("is_deleted") or 0) != 0:
                continue  # 只看云端「有效手改行」(is_user_modified=1 且未删)
            rid = str(cr.get("row_id") or "")
            if not rid:
                continue
            local = self.db.fetchone(
                "SELECT is_user_modified AS m, COALESCE(is_deleted,0) AS d, "
                "COALESCE(revision,0) AS rev FROM split_rows WHERE org_id=? AND row_id=?",
                (LOCAL_ORG_ID, rid),
            )
            if local is None:
                continue  # 闸①: 本机没有该行 → 不碰(可能是未载入记录)
            if int(local["m"] or 0) == 1 and int(local["d"] or 0) == 0:
                continue  # 闸②: 本机仍是有效手改 → 两边一致, 保留
            if int(local["rev"] or 0) < int(cr.get("revision") or 0):
                continue  # 闸③: 本机态比云端旧 → 不旧盖新(LWW 已仲裁, 此为显式兜底)
            # 本机已降级(撤销回自动 is_user_modified=0 / 已删 is_deleted=1) 且不比云端旧 → 入队收口。
            self.queue.enqueue(
                entity_type="split_row",
                entity_key=rid,
                action="upsert",
                payload={"org_id": LOCAL_ORG_ID, "row_id": rid},
            )
            n += 1
        return n
