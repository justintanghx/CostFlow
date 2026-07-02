"""源数据整批同步 (Phase 4 M4.3) —— 让「一人导入 Lark/Payment/Ramp、全员自动同步」(目标 D10)。

# 大白话
主数据、单元格、各业务表都已会自动同步了, 唯独**导入进来的原始流水**(``flow_transactions``,
Speed/Payment/Ramp 三个源)还不会传给别人。本服务补上这一块: 谁导入了一个源, 软件就把该源的
**整批流水**打包(JSON→gzip→base64)推到云端一张 ``cloud_source_batches`` 表(每个源一行, hash/CAS 守卫);
别人的软件同步时拉到、若内容变了就**整批替换本地该源**, 然后触发一次「重新拆分 + 刷新」补齐派生数据。

# 为什么按「整批 blob」而不是逐行
- 源是**整体替换**语义(``FlowTransactionDAO.replace_source`` 删该源全部行再灌新行), 逐行同步既无必要
  又会把最热的 ~2.6 万行表灌爆队列; 整批一行一次传输最省。
- **派生不上云**: 拆分行 ``split_rows`` / 各识别缓存各机本地重算(省流量), 故只传 ``flow_transactions``
  的**基础源列**(``FlowTransactionDAO.COLUMNS``), 识别列不传(本地重算)。
- **不落本地镜像表**: 源真相就是 ``flow_transactions`` 本身, 故 push 时即时序列化、pull 时即时应用,
  只在 ``sync_state`` 存「上次推/应用的指纹」做幂等与防 ping-pong, **无需新增 schema 表**(本地)。

# 防 ping-pong
A 机导入 → 该源 ``updated_at`` 变 → 廉价签名(行数:最大updated_at)变 → 推。B 机拉到、整批替换后,
其行(含 ``updated_at``)与 A 机逐字一致 → 廉价签名与 A 机相同; 应用后把 B 机的「已推指纹」也设为同一
``content_hash`` → B 机下次 push 见签名未变即跳过, 不会把刚拉到的数据又推回去。

服务器表 ``cloud_source_batches`` 的建表/RLS 见 ``admin_service/source_sync.sql``(owner 在 OrcaTerm 跑)。
服务器没建表前, pull 取不到该表 → 静默空转(与其它镜像表上线前同款行为)。
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import time
from typing import Any, Dict, List, Optional

from ..db import ConflictLogDAO, FlowTransactionDAO
from ..master_data_sync import LOCAL_ORG_ID

#: 云端整批表名(每个源一行)。
SOURCE_BATCH_TABLE = "cloud_source_batches"

#: 只传基础源列(识别列各机本地重算, 不上云)。
_SOURCE_COLUMNS = FlowTransactionDAO.COLUMNS


def _to_float(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


class SourceSyncService:
    """把各源 ``flow_transactions`` 整批推/拉。组合 ``CloudClient`` 的 ``push_rows``/``pull_rows`` 通道。"""

    def __init__(self, cloud, db, *, org_id: str = LOCAL_ORG_ID, imported_by: str = "local"):
        self.cloud = cloud
        self.db = db
        self.org_id = org_id
        self.imported_by = imported_by or "local"

    # ---- push: 检测各源是否变了, 变了就整批推 ----
    def push(self) -> Dict[str, int]:
        """对每个源: 廉价签名(行数:最大updated_at)没变 → 跳过; 变了 → 整批序列化推云。

        返回 ``{"pushed": n, "skipped": n}``。本地无源 / 取不到 → 空转。"""
        result = {"pushed": 0, "skipped": 0}
        for source_key in self._source_keys():
            sig = self._cheap_sig(source_key)
            if sig and sig == self._state(f"srcsync_sig:{source_key}"):
                result["skipped"] += 1
                continue
            rows = self._read_source_rows(source_key)
            payload_json, content_hash, row_count = self._encode(rows)
            # 与「已在同步里的指纹」相同(典型: 这批正是刚从云端拉来的)→ 只更签名, 不推回去(防 ping-pong)。
            last_synced = self._state(f"srcsync_hash:{source_key}")
            if content_hash == last_synced:
                self._set_state(f"srcsync_sig:{source_key}", sig)
                result["skipped"] += 1
                continue
            # ── #62 陈旧守卫(CAS·审计 H3): 推前读云端现值, 仅当云端自我方上次同步以来未变才推。
            # 防慢机用旧 Excel 整批盖掉别人已推的新流水(服务器侧 cf_reject_stale_write 之外的客户端兜底)。
            cloud_hash = self._cloud_current_hash(source_key)
            if cloud_hash is None:
                # 取不到云端现值(网络/未建表)→ 保守不推, 下轮重试(跳过=不丢, 本地源仍在)。
                result["skipped"] += 1
                continue
            if cloud_hash and cloud_hash != last_synced:
                # 云端已被他人推进、与我方上次同步态分叉 → 不静默整批覆盖。记一条冲突(去重)告知,
                # 本轮跳过 push, 让 pull 把云端较新版本拉下来收敛(用户若确有更新版可重导后再推)。
                self._log_stale_block(source_key, local_hash=content_hash, cloud_hash=cloud_hash)
                result["stale_blocked"] = int(result.get("stale_blocked", 0)) + 1
                continue
            # 安全: 云端为空 / 或云端 == 我方已同步态 → 在最新已知云态之上推进。
            now = str(time.time())
            body = {
                "org_id": self.org_id,
                "source_key": source_key,
                "version_id": f"{source_key}:{content_hash[:12]}",
                "content_hash": content_hash,
                "row_count": row_count,
                "payload_json": payload_json,
                "imported_by": self.imported_by,
                "imported_at": now,
                "created_at": now,
                "updated_at": now,
                "revision": 1,
                "is_deleted": 0,
                "deleted_at": None,
            }
            self.cloud.push_rows(SOURCE_BATCH_TABLE, [body])
            self._set_state(f"srcsync_sig:{source_key}", sig)
            self._set_state(f"srcsync_hash:{source_key}", content_hash)
            result["pushed"] += 1
        return result

    def _cloud_current_hash(self, source_key: str) -> Optional[str]:
        """云端该源当前 ``content_hash``。无此行 / 已软删 → ``""``(可安全首推); 取不到(网络/未建表) → ``None``。

        只取 ``content_hash`` + ``is_deleted`` 两列(不下载整批大 blob), CAS 守卫用。"""
        try:
            row = self.cloud.fetch_one(
                SOURCE_BATCH_TABLE,
                columns=("content_hash", "is_deleted"),
                org_id=self.org_id,
                source_key=source_key,
            )
        except Exception:
            return None  # 网络/未建表 → 调用方保守跳过本轮 push(不盲推, 不丢)
        if not row:
            return ""  # 云端尚无此源 → 首推安全
        if int(row.get("is_deleted") or 0) == 1:
            return ""  # 云端该源已软删 → 等价于无, 可推新
        return str(row.get("content_hash") or "")

    def _log_stale_block(self, source_key: str, *, local_hash: str, cloud_hash: str) -> None:
        """本地源与云端分叉、本轮拒绝整批覆盖 → 落一条冲突记录(去重)告知用户, 绝不静默丢。"""
        try:
            dao = ConflictLogDAO(self.db)
            if dao.has_unresolved("source_batch", source_key):
                return  # 同一源已有未处理冲突 → 不重复刷屏(每 ~20s 同步会复算)
            dao.append(
                entity_type="source_batch",
                entity_key=source_key,
                field_key="payload",
                local_value=f"本地导入·指纹 {local_hash[:12]}",
                remote_value=f"云端较新·指纹 {cloud_hash[:12]}",
                payload={"source_key": source_key, "reason": "stale_overwrite_blocked"},
            )
        except Exception:
            pass  # 冲突记录失败不连累同步主流程(此守卫纯告知)

    #: pull 时周期性只拉这几列(轻量), 判断「变没变」; 真变了才单独取那一个源的完整 payload。
    _META_COLUMNS = ("org_id", "source_key", "content_hash", "updated_at", "is_deleted")

    # ---- pull: 先拉元数据, 某源内容变了才取它的整批 payload 并替换本地 ----
    def pull(self) -> Dict[str, Any]:
        """拉 ``cloud_source_batches`` 的**轻量元数据**(不含大 blob); 某源 ``content_hash`` 与本地
        已应用不同 → 只对该源取完整 payload → 整批替换本地。

        这样周期同步(~20 秒一次)只传几列元数据, 绝不每周期重传数 MB 的源 blob(链路友好)。
        返回 ``{"applied": [source_key,...], "skipped": n}``; ``applied`` 非空 → UI 需重拆 + 刷新。
        服务器未建表 / 取不到 → 静默返回空(空转)。"""
        result: Dict[str, Any] = {"applied": [], "skipped": 0}
        wm = self._watermark()
        try:
            # 审计 A7 同类: SOURCE_BATCH_TABLE 不在 MIRROR_ENTITIES, 此处此前未传 order_by → 无 ORDER BY
            # → 超 1000 源时 offset 分页落无序集漏行。按全局唯一 (org_id,source_key) 全序分页。
            metas = self.cloud.pull_rows_columns(
                SOURCE_BATCH_TABLE, wm, self._META_COLUMNS, order_by=("org_id", "source_key")
            )
        except Exception:
            return result  # 服务器尚未建表 / 网络问题 → 空转(不报错, 不动本地)
        max_ts = wm
        had_failure = False
        for meta in metas or []:
            rts = _to_float(meta.get("updated_at"))
            if rts > max_ts:
                max_ts = rts
            source_key = str(meta.get("source_key") or "")
            content_hash = str(meta.get("content_hash") or "")
            if not source_key or not content_hash:
                continue
            if int(meta.get("is_deleted") or 0) == 1:
                continue
            if content_hash == self._state(f"srcsync_hash:{source_key}"):
                result["skipped"] += 1
                continue
            # 内容变了 → 只对这一个源取完整 payload(大 blob 只在真需要时传一次)。
            try:
                full = self.cloud.fetch_one(
                    SOURCE_BATCH_TABLE, org_id=self.org_id, source_key=source_key
                )
            except Exception:
                had_failure = True
                continue
            rows = self._decode(str((full or {}).get("payload_json") or "")) if full else None
            if rows is None:
                had_failure = True
                continue
            try:
                FlowTransactionDAO(self.db).replace_source(source_key, rows)
            except Exception:
                had_failure = True
                continue
            # 已应用 → 同步两个指纹: hash(防重复应用) + 廉价签名(=刚替换后的, 防把它又推回去)。
            self._set_state(f"srcsync_hash:{source_key}", content_hash)
            self._set_state(f"srcsync_sig:{source_key}", self._cheap_sig(source_key))
            result["applied"].append(source_key)
        # R6 水位线: 只在全部成功应用时推进(任一失败留原处, 下次整表重拉, 绝不越过漏行)。
        if not had_failure:
            self._set_watermark(max_ts)
        return result

    # ---- helpers ----
    def _source_keys(self) -> List[str]:
        return [
            str(r["source_key"])
            for r in self.db.fetchall_ro(
                "SELECT DISTINCT source_key FROM flow_transactions "
                "WHERE COALESCE(source_key,'')<>'' ORDER BY source_key"
            )
        ]

    def _cheap_sig(self, source_key: str) -> str:
        r = self.db.fetchone_ro(
            "SELECT COUNT(*) AS n, MAX(updated_at) AS m FROM flow_transactions WHERE source_key=?",
            (source_key,),
        )
        if not r:
            return ""
        return f"{int(r['n'] or 0)}:{r['m'] or ''}"

    def _read_source_rows(self, source_key: str) -> List[Dict[str, Any]]:
        cols = ", ".join(_SOURCE_COLUMNS)
        return [
            {k: row[k] for k in row.keys()}
            for row in self.db.fetchall_ro(
                f"SELECT {cols} FROM flow_transactions WHERE source_key=? "  # noqa: S608 — 列名来自固定 registry
                "ORDER BY source_row, record_key",
                (source_key,),
            )
        ]

    @staticmethod
    def _encode(rows: List[Dict[str, Any]]) -> tuple[str, str, int]:
        raw = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
        content_hash = hashlib.sha256(raw).hexdigest()
        payload = base64.b64encode(gzip.compress(raw, mtime=0)).decode("ascii")
        return payload, content_hash, len(rows)

    @staticmethod
    def _decode(payload: str) -> Optional[List[Dict[str, Any]]]:
        try:
            raw = gzip.decompress(base64.b64decode(payload.encode("ascii")))
            data = json.loads(raw)
            return data if isinstance(data, list) else None
        except Exception:
            return None

    def _state(self, key: str) -> str:
        r = self.db.fetchone_ro("SELECT value FROM sync_state WHERE key=?", (key,))
        return str(r["value"]) if r else ""

    def _set_state(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO sync_state(key, value, updated_at) VALUES(?,?,?)",
            (key, str(value), time.time()),
        )

    def _watermark(self) -> float:
        return _to_float(self._state(f"pull_wm:{SOURCE_BATCH_TABLE}"))

    def _set_watermark(self, ts: float) -> None:
        self._set_state(f"pull_wm:{SOURCE_BATCH_TABLE}", str(ts))
