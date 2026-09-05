"""Legacy/migration SQLite schema plus the device-private settings store.

CostFlow 2.2.2 does not use these business tables as a shared-business read,
write, compute, queue, cache, or fallback authority.  PostgreSQL is the sole
shared-business authority in the shipping cloud runtime; the business-shaped
tables below remain only for migration, rollback, compatibility tests, and
unreachable legacy tooling.  Once cloud authority is attached, the connection
guard permits only the explicit device-private allowlist.

Historical tables:
    cell_state           Per-cell overrides keyed by (record_id, column).
                         ``source`` ∈ {refresh, user, cloud}; resolution order
                         on load is user > cloud > refresh.
    split_rows           Hierarchical split tree (一级/二级/三级).
    contracts            Contract-name groupings + 主/变更 selection.
    budgets              Per-project budget rows (Phase 2 manual import).
    undo_redo            Edit journal for left/right undo buttons.
    downloads_index      Authoritative "已下载" record (item 17 fix).
    sync_state           Cloud sync watermarks (Phase 4).
    settings             Device-private key/value config (allowlisted fields).
    data_source_meta     Last cloud import status cached for display.
    flow_transactions    Read-only display cache for cloud source_transactions.
    cloud_*              Local display/cache mirrors for Supabase business tables.
    cloud_rescue_requests  Local-data rescue requests awaiting admin approval.
    sync_queue           Local-first write queue for cloud sync.
    audit_log            Append-only business audit entries.
    conflict_log         Local/remote sync conflict records.

The schema uses simple TEXT/INTEGER columns and JSON blobs where the shape is
fluid (warning_flags, propagation_meta). All writes go through tiny DAO
helpers below so callers never write raw SQL.
"""

from __future__ import annotations

import glob
import json
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from .constants import (
    CLOUD_AUTHORITY_DEVICE_SETTING_ALLOWLIST,
    CLOUD_AUTHORITY_DEVICE_SETTING_PREFIX_ALLOWLIST,
    CLOUD_AUTHORITY_LOCAL_WRITE_ALLOWLIST,
)
from .schema import (
    contract_line_stable_id,
    contract_stable_id,
    off_process_stable_id,
    worker_stable_id,
)

DB_FILENAME = "costflow.db"
SCHEMA_VERSION = 37

# 修#9 (卡顿·DB 批量预取·2026-06-24): 把刷新路径上的 N+1 查询合并成 chunked IN-list。
# flag=0 退回逐条查询老行为。SQLite 默认 SQLITE_MAX_VARIABLE_NUMBER=999 (旧) / 32766 (3.32+);
# 用 800/chunk 留余量给 org_id 等前导参数。
_BATCH_DB_PREFETCH = os.environ.get("COSTFLOW_BATCH_DB_PREFETCH", "1") != "0"
# 卡顿·修#14(2026-06-24): all_rows 把每行 sqlite3.Row 用 {k:row[k] for k in row.keys()} 逐键物化成 dict;
# 改 dict(zip(keys,row)) 按列位置整体打包(单表 SELECT* 无重名列 → 等价)。启动期 29,981 行少建大量临时。
_FAST_ALL_ROWS_ZIP = os.environ.get("FAST_ALL_ROWS_ZIP", "1") != "0"


class CloudAuthorityLocalWriteError(RuntimeError):
    """A normal cloud runtime attempted to mutate shared SQLite business state."""


class CloudAuthorityLocalReadError(RuntimeError):
    """A normal cloud runtime attempted to read shared SQLite business state."""


def _chunks(seq, n: int = 800):
    """把序列切成每 n 个一块 (SQLite IN-list 参数上限保护)。"""
    items = list(seq)
    for i in range(0, len(items), n):
        yield items[i : i + n]


FLOW_RECOGNITION_COLUMNS = {
    "recognized_project_id": "TEXT",
    "recognized_project_name": "TEXT",
    "recognized_project_state": "TEXT",
    "recognized_project_method": "TEXT",
    "recognized_project_score": "REAL",
    "recognized_vendor_id": "TEXT",
    "recognized_vendor_name": "TEXT",
    "recognized_vendor_state": "TEXT",
    "recognized_vendor_method": "TEXT",
    "recognized_vendor_score": "REAL",
}

# Per-split-row project recognition (item 1C-2). Stored on each 二级行/无需拆分行:
# the FROZEN mapping is the project_id; the displayed 识别项目名称 is looked up
# live from the master by that id (so a master rename auto-follows). The name here
# is a snapshot fallback for when the id no longer resolves (project deleted).
SPLIT_RECOGNITION_COLUMNS = {
    "recognized_project_id": "TEXT",
    "recognized_project_state": "TEXT",
    "recognized_project_name": "TEXT",
}

# Per-split-row cost-code recognition (动态成本大改造 M0). Mirrors the project
# recognition above: the FROZEN value is the bare ``recognized_cost_code`` (the
# canonical 科目释义 code, used as the join key for all rollups); the cell shows
# "code␠Description" looked up live from the dict. ``recognized_cost_code_desc``
# is a snapshot fallback for when the code no longer resolves. State mirrors the
# project-recognition states (confirmed/suggested/ambiguous/unmatched/user; "" =
# aggregate L1 row / not recognised).
SPLIT_COST_CODE_RECOGNITION_COLUMNS = {
    "recognized_cost_code": "TEXT",
    "recognized_cost_code_state": "TEXT",
    "recognized_cost_code_desc": "TEXT",
}

# 来源标记(第二批 base): 标准项目/供应商每行记 'manual'(用户在管理界面手动新增/
# 修改) 还是 'import'(从 Excel 导入)。供 ④自动重识别 与 ⑤导入不覆盖手动行 使用。
# 旧库里没有此列的行(NULL) 视为 import(seed/历史导入)，只有显式 'manual' 才受保护。
MASTER_SOURCE_COLUMNS = {
    "cloud_project_master": {"source": "TEXT", "project_number": "TEXT"},
    "cloud_vendor_master": {"source": "TEXT", "vendor_number": "TEXT"},
}


def _epoch(value) -> float:
    """把以字符串存的时间戳(``str(time.time())``)安全解析成数值供 LWW/排序比较; 无法解析→0。"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


# ---------------------------------------------------------------------------
# Connection management
# ---------------------------------------------------------------------------


class Database:
    """Thread-safe SQLite wrapper.

    Uses one connection per database with an RLock for serialization. WAL mode
    is enabled so the auto-cache snapshot worker can checkpoint without
    blocking writers for long.
    """

    def __init__(self, path: str, *, device_settings_only: bool = False):
        self.path = path
        self.device_settings_only = bool(device_settings_only)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            path,
            check_same_thread=False,
            isolation_level=None,  # autocommit; we use BEGIN explicitly
            detect_types=sqlite3.PARSE_DECLTYPES,
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        # 卡顿根治(2026-06-23 用户机日志: WAL 在会话中长到 ~90MB 且读者钉住无法回收 → RO 全表扫描在巨
        # WAL 上读放大成几十秒; 主线程状态栏刷新冻 45-94 秒)。两道物理加固(只改"WAL 何时回收/读多久肯
        # 等锁", 数据一字节不变):
        #  ① busy_timeout=5000: 短暂锁冲突(如 checkpoint 抢 WAL 写锁瞬间)时读等最多 5s 而非立刻 BUSY 失败。
        #  ② wal_autocheckpoint=1000: 每积 1000 页(~4MB)自动 PASSIVE checkpoint, 把 WAL 落回主库、空间复用,
        #     防止它被反复重拆/同步写撑到 90MB。(显式设, 不依赖默认。)
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA wal_autocheckpoint=1000")
        if self.device_settings_only:
            self._ensure_device_settings_schema()
        else:
            self._migrate()
        self._retire_translation_cache_v1()
        # 卡顿根治(2026-06-23 真实库实测: 写锁串行化所有只读查询, replace_source 12s 大事务期间
        # 界面/同步/心跳的读全等 8-13s → 界面冻死)。WAL 支持并发读: 单开一条**只读连接**, 只读查询
        # 经 fetchone_ro/fetchall_ro 走它、**完全不碰写锁** → 写事务再长也不挡读。query_only=ON 物理
        # 兜底(经此句柄绝不可能写)。RO 连接对象本身非线程并发安全 → 用一把**独立**轻锁(微秒级、与写锁
        # 无关)串其自身游标。RO 读看到的是已提交快照(WAL), 最多滞后一次提交, 对指纹/缓存类读完全够。
        # 每线程一条独立只读连接(threading.local): 只读查询互不串行、也不等写锁。单条共享 RO 连接
        # +一把 _ro_lock 时, 一个慢只读读(如反复查 cloud_project_profile / 4.3万行水合)会把别的
        # 只读读也卡住; 每线程独立则彻底无读读竞争。连接懒建(各线程首次只读时), query_only=ON 物理兜底。
        self._ro_local = threading.local()
        # 登记**所有线程**懒建过的只读连接, 供 close() 统一关闭。threading.local 只能让 close()
        # 关到调用线程那条; 后台线程(如 store_all 的 writer)建的 RO 连接若不登记就永不关闭 →
        # Windows 下持有库文件句柄, 临时库删不掉(WinError 32)。_ro_conns_lock 仅护这个 list,
        # **只在「建新连接」(每线程一次)和 close() 时取**, 完全不在只读热路径上、与 _lock 无关。
        self._ro_conns: List[sqlite3.Connection] = []
        self._ro_conns_lock = threading.Lock()
        # 每线程「当前是否在写事务内」深度。fetchall/fetchone 据此自动路由: 事务内(读自己未提交)
        # 走写连接保证正确; 事务外(纯读)走只读连接不等写锁。零审计风险、所有读一次性受益。
        self._txn_local = threading.local()
        self._authority_denial_local = threading.local()
        self._authority_write_guard_active = False
        self._authority_local_write_tables: frozenset[str] = frozenset()
        self._authority_counter_lock = threading.Lock()
        self._authority_setting_lock = threading.Lock()
        self._authority_device_settings: dict[str, str] = {}
        self._authority_counters = {
            "shared_business_reads": 0,
            "shared_business_writes": 0,
            "sync_queue_accesses": 0,
            "forbidden_setting_reads": 0,
            "forbidden_setting_writes": 0,
            "local_fallback_attempts": 0,
        }

    # 锁等待阈值(ms): 超过即打印 [perf] db.lock_wait——卡顿根治 P0 仪表, 把"主线程被后台写库
    # 事务卡住"从黑洞变成一行可见日志。快路径 acquire(blocking=False) 命中时零开销。
    _LOCK_WAIT_WARN_MS = 100.0

    def enable_cloud_authority_write_guard(
        self,
        *,
        local_write_tables: Iterable[str] | None = None,
    ) -> None:
        """Permanently deny shared-business SQLite writes on this connection.

        Activation happens only after schema migration and the online session
        barrier. SQLite's connection authorizer covers raw statements, DAO
        helpers, triggers, and the raw connection yielded by ``transaction``.
        """

        if self._authority_write_guard_active:
            raise RuntimeError("cloud authority SQLite write guard is already active")
        requested = frozenset(
            str(table or "").strip()
            for table in (
                CLOUD_AUTHORITY_LOCAL_WRITE_ALLOWLIST
                if local_write_tables is None
                else local_write_tables
            )
            if str(table or "").strip()
        )
        unauthorized = requested - CLOUD_AUTHORITY_LOCAL_WRITE_ALLOWLIST
        if unauthorized:
            raise ValueError(
                "cloud authority local-write allowlist cannot be expanded: "
                + ", ".join(sorted(unauthorized))
            )
        self._install_cloud_authority_setting_guards()
        self._authority_local_write_tables = requested
        self._authority_write_guard_active = True
        self._conn.set_authorizer(self._cloud_authority_authorizer)
        with self._ro_conns_lock:
            for connection in self._ro_conns:
                connection.set_authorizer(self._cloud_authority_authorizer)

    @property
    def cloud_authority_guard_active(self) -> bool:
        return bool(self._authority_write_guard_active)

    def cloud_authority_runtime_counters(self) -> dict[str, int]:
        with self._authority_counter_lock:
            return dict(self._authority_counters)

    def _increment_cloud_authority_counter(self, key: str) -> None:
        with self._authority_counter_lock:
            self._authority_counters[key] = int(self._authority_counters.get(key, 0)) + 1

    @staticmethod
    def _cloud_authority_setting_is_allowed(key: str) -> bool:
        clean = str(key or "").strip()
        return clean in CLOUD_AUTHORITY_DEVICE_SETTING_ALLOWLIST or clean.startswith(
            CLOUD_AUTHORITY_DEVICE_SETTING_PREFIX_ALLOWLIST
        )

    def assert_cloud_authority_setting_allowed(self, key: str, *, write: bool) -> None:
        if not self._authority_write_guard_active:
            return
        clean = str(key or "").strip()
        if self._cloud_authority_setting_is_allowed(clean):
            return
        counter = "forbidden_setting_writes" if write else "forbidden_setting_reads"
        self._increment_cloud_authority_counter(counter)
        if clean == "cloud.business_api_allow_local_fallback":
            self._increment_cloud_authority_counter("local_fallback_attempts")
        detail = f"settings.{clean or '<empty>'}"
        error_type = CloudAuthorityLocalWriteError if write else CloudAuthorityLocalReadError
        operation = "write" if write else "read"
        raise error_type(f"cloud authority forbids local SQLite {operation}: {detail}")

    def cloud_authority_setting_value(
        self,
        key: str,
        default: str | None = None,
    ) -> str | None:
        """Read one allowlisted device setting without exposing the SQLite table."""
        self.assert_cloud_authority_setting_allowed(key, write=False)
        clean = str(key or "").strip()
        with self._authority_setting_lock:
            return self._authority_device_settings.get(clean, default)

    def _install_cloud_authority_setting_guards(self) -> None:
        rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
        with self._authority_setting_lock:
            self._authority_device_settings = {
                str(row["key"]): str(row["value"])
                for row in rows
                if self._cloud_authority_setting_is_allowed(str(row["key"]))
            }
        self._conn.create_function(
            "_costflow_cloud_setting_allowed",
            1,
            self._cloud_authority_setting_allowed_for_trigger,
        )
        self._conn.create_function(
            "_costflow_cloud_setting_cache_update",
            2,
            self._cloud_authority_update_setting_cache,
        )
        self._conn.executescript(
            """
            CREATE TEMP TRIGGER IF NOT EXISTS cloud_authority_settings_insert_guard
            BEFORE INSERT ON settings
            WHEN NOT _costflow_cloud_setting_allowed(NEW.key)
            BEGIN
                SELECT RAISE(ABORT, 'cloud authority setting key denied');
            END;
            CREATE TEMP TRIGGER IF NOT EXISTS cloud_authority_settings_update_guard
            BEFORE UPDATE ON settings
            WHEN NOT _costflow_cloud_setting_allowed(NEW.key)
                 OR NOT _costflow_cloud_setting_allowed(OLD.key)
            BEGIN
                SELECT RAISE(ABORT, 'cloud authority setting key denied');
            END;
            CREATE TEMP TRIGGER IF NOT EXISTS cloud_authority_settings_delete_guard
            BEFORE DELETE ON settings
            WHEN NOT _costflow_cloud_setting_allowed(OLD.key)
            BEGIN
                SELECT RAISE(ABORT, 'cloud authority setting key denied');
            END;
            CREATE TEMP TRIGGER IF NOT EXISTS cloud_authority_settings_insert_cache
            AFTER INSERT ON settings
            BEGIN
                SELECT _costflow_cloud_setting_cache_update(NEW.key, NEW.value);
            END;
            CREATE TEMP TRIGGER IF NOT EXISTS cloud_authority_settings_update_cache
            AFTER UPDATE ON settings
            BEGIN
                SELECT _costflow_cloud_setting_cache_update(NEW.key, NEW.value);
            END;
            CREATE TEMP TRIGGER IF NOT EXISTS cloud_authority_settings_delete_cache
            AFTER DELETE ON settings
            BEGIN
                SELECT _costflow_cloud_setting_cache_update(OLD.key, NULL);
            END;
            """
        )

    def _cloud_authority_update_setting_cache(self, key: str, value: str | None) -> int:
        clean = str(key or "").strip()
        if not self._cloud_authority_setting_is_allowed(clean):
            return 0
        with self._authority_setting_lock:
            if value is None:
                self._authority_device_settings.pop(clean, None)
            else:
                self._authority_device_settings[clean] = str(value)
        return 1

    def _cloud_authority_setting_allowed_for_trigger(self, key: str) -> int:
        clean = str(key or "").strip()
        if self._cloud_authority_setting_is_allowed(clean):
            return 1
        self._authority_denial_local.detail = f"settings.{clean or '<empty>'}"
        self._authority_denial_local.kind = "write"
        self._increment_cloud_authority_counter("forbidden_setting_writes")
        if clean == "cloud.business_api_allow_local_fallback":
            self._increment_cloud_authority_counter("local_fallback_attempts")
        return 0

    def _cloud_authority_authorizer(
        self,
        action_code: int,
        arg1: str | None,
        arg2: str | None,
        database_name: str | None,
        trigger_name: str | None,
    ) -> int:
        del arg2, database_name
        table_name = str(arg1 or "").strip()
        trigger_source = str(trigger_name or "").strip()
        write_actions = {
            sqlite3.SQLITE_INSERT,
            sqlite3.SQLITE_UPDATE,
            sqlite3.SQLITE_DELETE,
        }
        schema_actions = {
            getattr(sqlite3, name)
            for name in (
                "SQLITE_ALTER_TABLE",
                "SQLITE_ATTACH",
                "SQLITE_CREATE_INDEX",
                "SQLITE_CREATE_TABLE",
                "SQLITE_CREATE_TEMP_INDEX",
                "SQLITE_CREATE_TEMP_TABLE",
                "SQLITE_CREATE_TEMP_TRIGGER",
                "SQLITE_CREATE_TEMP_VIEW",
                "SQLITE_CREATE_TRIGGER",
                "SQLITE_CREATE_VIEW",
                "SQLITE_DETACH",
                "SQLITE_DROP_INDEX",
                "SQLITE_DROP_TABLE",
                "SQLITE_DROP_TEMP_INDEX",
                "SQLITE_DROP_TEMP_TABLE",
                "SQLITE_DROP_TEMP_TRIGGER",
                "SQLITE_DROP_TEMP_VIEW",
                "SQLITE_DROP_TRIGGER",
                "SQLITE_DROP_VIEW",
                "SQLITE_REINDEX",
            )
            if hasattr(sqlite3, name)
        }
        denied = False
        denial_kind = ""
        if action_code == sqlite3.SQLITE_READ:
            allowed_internal_read = table_name in {
                "sqlite_master",
                "sqlite_schema",
                "sqlite_temp_master",
                "sqlite_temp_schema",
            }
            allowed_setting_trigger_read = (
                table_name == "settings"
                and trigger_source.startswith("cloud_authority_settings_")
            )
            denied = not (allowed_internal_read or allowed_setting_trigger_read)
            denial_kind = "read"
        elif action_code in write_actions:
            denied = table_name not in self._authority_local_write_tables
            denial_kind = "write"
        elif action_code in schema_actions:
            denied = True
            denial_kind = "write"
        elif action_code == sqlite3.SQLITE_PRAGMA and table_name.casefold() in {
            "foreign_keys",
            "journal_mode",
            "query_only",
            "writable_schema",
        }:
            denied = True
            denial_kind = "write"
        if denied:
            self._authority_denial_local.detail = table_name or "schema/runtime control"
            self._authority_denial_local.kind = denial_kind or "write"
            counter = (
                "shared_business_reads"
                if denial_kind == "read"
                else "shared_business_writes"
            )
            self._increment_cloud_authority_counter(counter)
            if denial_kind == "read" and table_name == "settings":
                self._increment_cloud_authority_counter("forbidden_setting_reads")
            if table_name.casefold() in {"sync_queue", "sync_runtime"}:
                self._increment_cloud_authority_counter("sync_queue_accesses")
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def _clear_cloud_authority_denial(self) -> None:
        self._authority_denial_local.detail = ""
        self._authority_denial_local.kind = ""

    def _raise_cloud_authority_denial(self, exc: BaseException) -> None:
        detail = str(getattr(self._authority_denial_local, "detail", "") or "").strip()
        kind = str(getattr(self._authority_denial_local, "kind", "") or "").strip()
        if self._authority_write_guard_active and detail:
            self._clear_cloud_authority_denial()
            error_type = (
                CloudAuthorityLocalReadError
                if kind == "read"
                else CloudAuthorityLocalWriteError
            )
            operation = "read" if kind == "read" else "write"
            raise error_type(
                f"cloud authority forbids local SQLite {operation}: {detail}"
            ) from exc
        raise exc

    def _acquire_lock_timed(self, tag) -> None:
        if self._lock.acquire(blocking=False):
            return
        start = time.perf_counter()
        self._lock.acquire()
        waited_ms = (time.perf_counter() - start) * 1000.0
        if waited_ms >= self._LOCK_WAIT_WARN_MS:
            try:
                from costflow.services import perf_log

                perf_log.write(f"[perf] db.lock_wait {waited_ms:.0f}ms tag={str(tag)[:90]}")
            except Exception:
                pass

    @contextmanager
    def transaction(self, *, suppress_outbox: bool = False) -> Iterator[sqlite3.Connection]:
        """显式事务(BEGIN IMMEDIATE…COMMIT/ROLLBACK), 全程持锁。

        ``suppress_outbox=True``: 在本事务内把「发件箱触发器抑制开关」置 1 → 事务里对镜像表的写
        **不入队**(用于 pull 落地 / split 重算 / 应用云端 等「非用户改动」的写, 防乒乓回推与派生 churn)。
        开关存 ``sync_runtime`` 表、触发器 WHEN 读它。**关键**: 置位与写都在同一次持锁的事务内, 提交前置回 0,
        故开关绝不会在锁释放后仍为 1(否则会误抑制并发的真实用户编辑 = 重造丢入队 bug)。分批写库(store_all
        每批一个事务、批间 sleep 让锁)天然安全: sleep 时锁已释放、开关也已随提交回 0。"""
        self._acquire_lock_timed("transaction")
        self._clear_cloud_authority_denial()
        self._txn_local.depth = getattr(self._txn_local, "depth", 0) + 1
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                if suppress_outbox:
                    self._set_suppress_outbox(True)
                yield self._conn
                if suppress_outbox:
                    self._set_suppress_outbox(False)
                self._conn.execute("COMMIT")
            except Exception as exc:
                self._conn.execute("ROLLBACK")
                self._raise_cloud_authority_denial(exc)
        finally:
            self._txn_local.depth = getattr(self._txn_local, "depth", 1) - 1
            self._lock.release()

    def _set_suppress_outbox(self, on: bool) -> None:
        """在当前(持锁的)事务里翻转 outbox 触发器抑制开关。仅供 ``transaction(suppress_outbox=True)``。

        sync_runtime 尚未建(极早期空库)→ 无触发器可抑制, 静默忽略。"""
        if self._authority_write_guard_active:
            raise CloudAuthorityLocalWriteError(
                "cloud authority forbids local SQLite write: sync_runtime"
            )
        try:
            self._conn.execute(
                "UPDATE sync_runtime SET v=? WHERE k='suppress_outbox'",
                ("1" if on else "0",),
            )
        except Exception:
            pass

    @contextmanager
    def suppress_outbox(self) -> Iterator[sqlite3.Connection]:
        """便捷上下文: 在一个被抑制的事务里执行写(= ``transaction(suppress_outbox=True)``)。

        用于零散的「应用云端/重算派生」单条写与测试。**不可嵌套在已开的事务里**(内部自开事务)。"""
        with self.transaction(suppress_outbox=True) as conn:
            yield conn

    def set_outbox_enabled(self, on: bool) -> None:
        """武装/解除 outbox 触发器(持久)。仅在本机已接入云同步时 on=True(workbook 在云端配置好时调)。

        未武装时所有写镜像表的触发器空转、队列不积压(等价旧 `_v2_enqueue_sync` 的 cloud.is_configured 闸)。
        武装后「写镜像表即入队」结构生效, 任何写入点(含裸 SQL)都不可能漏同步。"""
        if self._authority_write_guard_active:
            raise CloudAuthorityLocalWriteError(
                "cloud authority forbids local SQLite write: sync_runtime"
            )
        try:
            self.execute(
                "UPDATE sync_runtime SET v=? WHERE k='outbox_enabled'",
                ("1" if on else "0",),
            )
        except Exception:  # noqa: BLE001 — sync_runtime 尚未建(极早期)不拦
            pass

    def is_outbox_enabled(self) -> bool:
        row = self.fetchone("SELECT v FROM sync_runtime WHERE k='outbox_enabled'")
        return bool(row and str(row["v"]) == "1")

    def execute(self, sql: str, params: Iterable = ()) -> sqlite3.Cursor:
        self._acquire_lock_timed(sql)
        self._clear_cloud_authority_denial()
        try:
            try:
                return self._conn.execute(sql, tuple(params))
            except sqlite3.DatabaseError as exc:
                self._raise_cloud_authority_denial(exc)
        finally:
            self._lock.release()

    def executemany(self, sql: str, rows: Iterable[Iterable]) -> sqlite3.Cursor:
        self._acquire_lock_timed(sql)
        self._clear_cloud_authority_denial()
        try:
            try:
                return self._conn.executemany(sql, [tuple(r) for r in rows])
            except sqlite3.DatabaseError as exc:
                self._raise_cloud_authority_denial(exc)
        finally:
            self._lock.release()

    def fetchall(self, sql: str, params: Iterable = ()) -> List[sqlite3.Row]:
        # 自动路由(卡顿根治): 写事务内 → 写连接(读自己未提交, 正确); 事务外 → 本线程只读连接,
        # 不等写锁。这让全仓所有只读查询一次性绕开写锁, 且读后写永远正确, 无需逐点改。
        if getattr(self._txn_local, "depth", 0) > 0:
            return list(self.execute(sql, params).fetchall())
        ro = self._ro_conn_for_thread()
        if ro is None:
            return list(self.execute(sql, params).fetchall())
        self._clear_cloud_authority_denial()
        try:
            return list(ro.execute(sql, tuple(params)).fetchall())
        except sqlite3.DatabaseError as exc:
            self._raise_cloud_authority_denial(exc)

    def fetchone(self, sql: str, params: Iterable = ()) -> Optional[sqlite3.Row]:
        if getattr(self._txn_local, "depth", 0) > 0:
            return self.execute(sql, params).fetchone()
        ro = self._ro_conn_for_thread()
        if ro is None:
            return self.execute(sql, params).fetchone()
        self._clear_cloud_authority_denial()
        try:
            return ro.execute(sql, tuple(params)).fetchone()
        except sqlite3.DatabaseError as exc:
            self._raise_cloud_authority_denial(exc)

    def _ro_conn_for_thread(self) -> Optional[sqlite3.Connection]:
        """取本线程专属只读连接(懒建)。建失败返回 None(调用方回退加锁读)。"""
        # 内存库特例: ``:memory:`` / 无路径库每开一条连接都是**各自独立的私有空库**, 另开只读连接
        # 看不到写连接已建的表与已提交的数据(读到空库 → "no such table" 或读不到刚写的值)。
        # 故内存库直接返回 None, 让调用方(fetchone/fetchall/*_ro)回退到加锁的共享写连接读 —— 即性能
        # 优化引入前一直正确的读路径。文件库(生产 costflow.db)不受影响, 照旧每线程独立只读连接。
        if not self.path or self.path == ":memory:":
            return None
        ro = getattr(self._ro_local, "conn", None)
        if ro is not None:
            return ro
        try:
            ro = sqlite3.connect(
                self.path,
                check_same_thread=False,
                isolation_level=None,
                detect_types=sqlite3.PARSE_DECLTYPES,
            )
            ro.row_factory = sqlite3.Row
            ro.execute("PRAGMA query_only=ON")
            # 卡顿根治: 只读连接也设 busy_timeout, 避免 checkpoint 抢 WAL 写锁的瞬间只读全表扫描立刻
            # SQLITE_BUSY 失败→回退加锁读→反被写锁堵。等最多 5s(实际多为毫秒级)更稳。
            ro.execute("PRAGMA busy_timeout=5000")
            if self._authority_write_guard_active:
                ro.set_authorizer(self._cloud_authority_authorizer)
        except Exception:
            ro = None
        self._ro_local.conn = ro
        if ro is not None:
            # 登记供 close() 统一关闭(防后台线程的 RO 连接泄漏锁住库文件)。仅每线程首次建连接时执行一次。
            with self._ro_conns_lock:
                self._ro_conns.append(ro)
        return ro

    def fetchall_ro(self, sql: str, params: Iterable = ()) -> List[sqlite3.Row]:
        """只读查询: 走**本线程专属**只读连接, 完全不碰写锁、也不与其它只读读串行(WAL 并发读)。
        仅用于纯 SELECT 的显示/缓存/指纹/水合类读 —— 看到的是已提交快照(最多滞后写连接一次提交,
        这类读完全可接受)。连接建失败 → 回退加锁读(仍正确)。**绝不可用于「读自己刚写未提交的数据」。**"""
        ro = self._ro_conn_for_thread()
        if ro is None:
            return self.fetchall(sql, params)
        self._clear_cloud_authority_denial()
        try:
            return list(ro.execute(sql, tuple(params)).fetchall())
        except sqlite3.DatabaseError as exc:
            self._raise_cloud_authority_denial(exc)

    def fetchone_ro(self, sql: str, params: Iterable = ()) -> Optional[sqlite3.Row]:
        """单行只读查询(同 :meth:`fetchall_ro` 语义)。"""
        ro = self._ro_conn_for_thread()
        if ro is None:
            return self.fetchone(sql, params)
        self._clear_cloud_authority_denial()
        try:
            return ro.execute(sql, tuple(params)).fetchone()
        except sqlite3.DatabaseError as exc:
            self._raise_cloud_authority_denial(exc)

    def checkpoint(self, *, truncate: bool = True) -> None:
        with self._lock:
            mode = "TRUNCATE" if truncate else "PASSIVE"
            self._conn.execute(f"PRAGMA wal_checkpoint({mode})")

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass
            # 关闭**所有线程**建过的只读连接(不只调用线程那条): 否则后台线程懒建的 RO 连接
            # 永不关闭, Windows 下持有库文件句柄 → 临时库删不掉(WinError 32)。逐个 try/except,
            # 关完清空登记表。close 为终态(库即将销毁), 其它线程不会再读。
            ro_conns = getattr(self, "_ro_conns", None)
            if ro_conns is not None:
                with self._ro_conns_lock:
                    for ro in ro_conns:
                        try:
                            ro.close()
                        except Exception:
                            pass
                    ro_conns.clear()
            # 清掉调用线程自己的 threading.local 缓存(其连接已在上面关过)。
            try:
                if getattr(self._ro_local, "conn", None) is not None:
                    self._ro_local.conn = None
            except Exception:
                pass

    # ---- schema migrations ---------------------------------------------------
    def _ensure_device_settings_schema(self) -> None:
        """Create only the local device-settings table for cloud startup."""
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
            """
        )

    def _retire_translation_cache_v1(self) -> None:
        """Remove only the retired feature's derived cache and private settings.

        Cloud startup opens device settings only, so this small versioned
        migration also runs without constructing any local business schema.
        """
        key = "app.retired_translation_v1"
        row = self._conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if row and row["value"] == "1":
            return
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute("DROP TABLE IF EXISTS translation_cache")
            self._conn.executemany(
                "DELETE FROM settings WHERE key=?",
                [(name,) for name in ("local_ai_enabled", "local_ai_base_url", "local_ai_model")],
            )
            self._conn.execute(
                "INSERT OR REPLACE INTO settings(key,value) VALUES(?, '1')", (key,)
            )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def _migrate(self) -> None:
        cur = self._conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT)"
        )
        row = self._conn.execute("SELECT value FROM schema_meta WHERE key='version'").fetchone()
        current = int(row["value"]) if row else 0
        if current < 1:
            self._apply_v1()
        if current < 2:
            self._apply_v2()
        if current < 3:
            self._apply_v3()
        if current < 4:
            self._apply_v4()
        if current < 5:
            self._apply_v5()
        if current < 6:
            self._apply_v6()
        if current < 7:
            self._apply_v7()
        if current < 8:
            self._apply_v8()
        if current < 9:
            self._apply_v9()
        if current < 10:
            self._apply_v10()
        if current < 11:
            self._apply_v11()
        if current < 12:
            self._apply_v12()
        if current < 13:
            self._apply_v13()
        self._ensure_current_schema()
        self._conn.execute(
            "INSERT OR REPLACE INTO schema_meta(key, value) VALUES('version', ?)",
            (str(SCHEMA_VERSION),),
        )
        # 同步硬化 Phase B: 一次性把存量主数据(合同/明细/工人/无流程成本)收敛到「确定性
        # 内容标识」(治跨机重复, 见 _dedup_stable_ids_once)。守卫存 schema_meta、跑完置位、
        # 幂等可重跑。整步单事务: 失败整体回滚(守卫不置位)→ 下次开库重试, 绝不留半截、不拦启动。
        try:
            self._dedup_stable_ids_once()
        except Exception as e:  # noqa: BLE001 — 一次性去重失败不拦应用启动, 下次开库自动重试
            try:
                print(f"[sync] dedup_stable_ids deferred: {e}")
            except Exception:
                pass

    def _apply_v1(self) -> None:
        cur = self._conn
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS cell_state (
                record_id INTEGER NOT NULL,
                column    TEXT    NOT NULL,
                value     TEXT,
                source    TEXT    NOT NULL DEFAULT 'user',
                updated_at REAL   NOT NULL,
                is_user_modified INTEGER NOT NULL DEFAULT 0,
                sync_dirty INTEGER NOT NULL DEFAULT 0,
                server_updated_at REAL,
                PRIMARY KEY (record_id, column)
            );
            CREATE INDEX IF NOT EXISTS idx_cell_state_user
                ON cell_state(is_user_modified);

            CREATE TABLE IF NOT EXISTS split_rows (
                row_id      TEXT PRIMARY KEY,            -- e.g. "42-L1", "42-L2-0", "42-L3-0-1"
                record_id   INTEGER NOT NULL,
                parent_row_id TEXT,
                level       INTEGER NOT NULL,            -- 1=一级, 2=二级, 3=三级
                sort_order  INTEGER NOT NULL,
                project_name TEXT,
                cost_code   TEXT,
                split_amount REAL,
                split_basis  TEXT,                       -- 计算拆分 / 比例拆分 / ...
                warning_flags TEXT,                      -- JSON list[str]
                is_user_modified INTEGER NOT NULL DEFAULT 0,
                updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_split_rows_record
                ON split_rows(record_id, sort_order);

            CREATE TABLE IF NOT EXISTS contracts (
                contract_id   TEXT PRIMARY KEY,
                project_key   TEXT NOT NULL,             -- e.g. project name or '*'
                name          TEXT NOT NULL,
                cost_code     TEXT,
                kind          TEXT NOT NULL DEFAULT '主合同',  -- 主合同 / 变更合同
                standalone_change INTEGER NOT NULL DEFAULT 0,
                amount_override REAL,
                updated_at    REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_contracts_project
                ON contracts(project_key);

            CREATE TABLE IF NOT EXISTS contract_rows (
                contract_id TEXT NOT NULL,
                row_id      TEXT NOT NULL,
                PRIMARY KEY (contract_id, row_id)
            );

            CREATE TABLE IF NOT EXISTS budgets (
                project_key TEXT NOT NULL,
                cost_code   TEXT NOT NULL,
                item        TEXT,
                description TEXT,
                quantity    REAL,
                unit        TEXT,
                unit_price  REAL,
                budget      REAL,
                remark      TEXT,
                updated_at  REAL NOT NULL,
                PRIMARY KEY (project_key, cost_code)
            );

            CREATE TABLE IF NOT EXISTS undo_redo (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                ts  REAL NOT NULL,
                kind TEXT NOT NULL,        -- cell, split, contract, ...
                payload TEXT NOT NULL,     -- JSON
                applied INTEGER NOT NULL DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS downloads_index (
                record_id INTEGER NOT NULL,
                link_hash TEXT NOT NULL,
                file_path TEXT NOT NULL,
                downloaded_at REAL NOT NULL,
                PRIMARY KEY (record_id, link_hash)
            );

            CREATE TABLE IF NOT EXISTS sync_state (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            );
            """
        )

    def _apply_v2(self) -> None:
        """Phase 1.5 — persistent split-row cache fingerprint table.

        We key the cache by ``(excel_path, fingerprint)`` so multiple workbooks
        can coexist in the same DB without trampling each other.
        """
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS split_cache_meta (
                excel_path  TEXT PRIMARY KEY,
                fingerprint TEXT NOT NULL,
                row_count   INTEGER NOT NULL DEFAULT 0,
                record_count INTEGER NOT NULL DEFAULT 0,
                updated_at  REAL NOT NULL
            );
            """
        )

    def _apply_v3(self) -> None:
        """项目 8.1 — contracts 表新增 planned_amount 列（合约规划金额）。

        允许用户在合约视角第一栏填入预先规划的合同金额，独立于
        ``amount_override``（合同金额合计的人工修正值）。
        """
        try:
            cols = [r["name"] for r in self._conn.execute("PRAGMA table_info(contracts)")]
        except Exception:
            cols = []
        if "planned_amount" not in cols:
            try:
                self._conn.execute("ALTER TABLE contracts ADD COLUMN planned_amount REAL")
            except Exception:
                # Older sqlite or table missing — fall through; the field will
                # simply remain unavailable until the table is rebuilt.
                pass

    def _apply_v4(self) -> None:
        """Budget band now stores list item + list description."""
        try:
            cols = [r["name"] for r in self._conn.execute("PRAGMA table_info(budgets)")]
        except Exception:
            cols = []
        for name in ("item", "description"):
            if name not in cols:
                try:
                    self._conn.execute(f"ALTER TABLE budgets ADD COLUMN {name} TEXT")
                except Exception:
                    pass

    def _apply_v5(self) -> None:
        """Per-source refresh metadata for independent update tasks."""
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS data_source_meta (
                source_key TEXT PRIMARY KEY,
                updated_at REAL NOT NULL,
                status TEXT NOT NULL,
                detail TEXT,
                excel_path TEXT
            );
            """
        )

    def _apply_v6(self) -> None:
        """Effective per-cell adjustment journal for the 调整记录 column."""
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS adjustment_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                record_id INTEGER NOT NULL,
                row_id TEXT,
                column_key TEXT NOT NULL,
                original_value TEXT,
                old_value TEXT,
                new_value TEXT,
                user_name TEXT,
                adjusted_at REAL NOT NULL,
                adjusted_date TEXT NOT NULL,
                action TEXT NOT NULL DEFAULT 'cell'
            );
            CREATE INDEX IF NOT EXISTS idx_adjustment_log_row
                ON adjustment_log(row_id, column_key, adjusted_at);
            CREATE INDEX IF NOT EXISTS idx_adjustment_log_record
                ON adjustment_log(record_id, adjusted_at);
            """
        )

    def _apply_v7(self) -> None:
        """Contract split subject / amount rows for dynamic-cost grouping."""
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS contract_splits (
                contract_id TEXT NOT NULL,
                split_subject TEXT NOT NULL,
                split_amount REAL,
                updated_at REAL NOT NULL,
                PRIMARY KEY (contract_id, split_subject)
            );
            """
        )

    def _apply_v8(self) -> None:
        """Retired v8 external-cost snapshot table."""
        return None

    def _apply_v9(self) -> None:
        """Contract split remarks for allocation audit trail."""
        try:
            cols = [r["name"] for r in self._conn.execute("PRAGMA table_info(contract_splits)")]
        except Exception:
            cols = []
        if "split_remark" not in cols:
            try:
                self._conn.execute("ALTER TABLE contract_splits ADD COLUMN split_remark TEXT")
            except Exception:
                pass

    def _apply_v10(self) -> None:
        """Contract planning metadata: user-visible plan no/name."""
        try:
            cols = [r["name"] for r in self._conn.execute("PRAGMA table_info(contracts)")]
        except Exception:
            cols = []
        for name in ("planned_no", "planned_name"):
            if name not in cols:
                try:
                    self._conn.execute(f"ALTER TABLE contracts ADD COLUMN {name} TEXT")
                except Exception:
                    pass

    def _apply_v11(self) -> None:
        """Online source ingestion canonical transaction table."""
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS flow_transactions (
                record_key TEXT PRIMARY KEY,
                source_key TEXT NOT NULL,
                flow_type TEXT,
                request_no TEXT,
                status TEXT,
                desc_project TEXT,
                has_attachment TEXT,
                url TEXT,
                attachment_count TEXT,
                desc_reason TEXT,
                desc_details TEXT,
                desc_cost_code TEXT,
                sw_cost_code TEXT,
                payer TEXT,
                payee TEXT,
                amount TEXT,
                flow_split_amount TEXT,
                sw_split_amount TEXT,
                d_door_numbers TEXT,
                fg_door_numbers TEXT,
                desc_project_addr TEXT,
                sw_project_addr TEXT,
                split_row_type TEXT,
                split_basis TEXT,
                remark TEXT,
                source_artifact_path TEXT,
                source_sheet TEXT,
                source_row INTEGER,
                source_record_id TEXT,
                imported_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                raw_json TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_flow_transactions_source
                ON flow_transactions(source_key, imported_at);
            CREATE INDEX IF NOT EXISTS idx_flow_transactions_request
                ON flow_transactions(request_no);
            """
        )

    def _apply_v12(self) -> None:
        """UI redesign Phase 1 local data foundation."""
        self._ensure_flow_recognition_columns()
        self._conn.executescript(
            """
            CREATE INDEX IF NOT EXISTS idx_flow_transactions_recognized_project
                ON flow_transactions(recognized_project_id, recognized_project_state);
            CREATE INDEX IF NOT EXISTS idx_flow_transactions_recognized_vendor
                ON flow_transactions(recognized_vendor_id, recognized_vendor_state);

            CREATE TABLE IF NOT EXISTS cloud_profiles (
                user_id TEXT PRIMARY KEY,
                org_id TEXT,
                display_name TEXT,
                email TEXT,
                status TEXT,
                created_at TEXT,
                approved_by TEXT,
                approved_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT
            );

            CREATE TABLE IF NOT EXISTS cloud_user_roles (
                user_id TEXT NOT NULL,
                org_id TEXT NOT NULL,
                role TEXT NOT NULL,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT,
                PRIMARY KEY (user_id, org_id, role)
            );

            CREATE TABLE IF NOT EXISTS cloud_user_project_permissions (
                user_id TEXT NOT NULL,
                org_id TEXT NOT NULL,
                project_id TEXT NOT NULL,
                can_view INTEGER NOT NULL DEFAULT 0,
                can_edit_profile INTEGER NOT NULL DEFAULT 0,
                can_edit_mapping INTEGER NOT NULL DEFAULT 0,
                can_import_budget INTEGER NOT NULL DEFAULT 0,
                can_edit_contracts INTEGER NOT NULL DEFAULT 0,
                can_generate_reports INTEGER NOT NULL DEFAULT 0,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT,
                PRIMARY KEY (user_id, org_id, project_id)
            );

            CREATE TABLE IF NOT EXISTS cloud_account_requests (
                id TEXT PRIMARY KEY,
                org_id TEXT,
                display_name TEXT,
                email TEXT,
                status TEXT,
                requested_at TEXT,
                approved_by TEXT,
                approved_at TEXT,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT
            );

            CREATE TABLE IF NOT EXISTS cloud_rescue_requests (
                org_id TEXT NOT NULL,
                id TEXT NOT NULL,
                requester_user_id TEXT,
                requester_label TEXT,
                project_id TEXT,
                project_name TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                summary_json TEXT,
                payload_json TEXT,
                requested_at TEXT,
                reviewed_by TEXT,
                reviewed_at TEXT,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT,
                content_hash TEXT,
                PRIMARY KEY (org_id, id)
            );
            CREATE INDEX IF NOT EXISTS idx_cloud_rescue_requests_status
                ON cloud_rescue_requests(org_id, status, updated_at);

            CREATE TABLE IF NOT EXISTS cloud_project_master (
                org_id TEXT NOT NULL,
                project_id TEXT NOT NULL,
                project_number TEXT,
                project_name TEXT,
                raw_json TEXT,
                source_file_hash TEXT,
                import_batch_id TEXT,
                source TEXT,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                PRIMARY KEY (org_id, project_id)
            );

            CREATE TABLE IF NOT EXISTS cloud_vendor_master (
                org_id TEXT NOT NULL,
                vendor_id TEXT NOT NULL,
                vendor_number TEXT,
                vendor_name TEXT,
                normalized_vendor_name TEXT,
                raw_json TEXT,
                source_file_hash TEXT,
                source TEXT,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                PRIMARY KEY (org_id, vendor_id)
            );

            CREATE TABLE IF NOT EXISTS cloud_project_profile (
                org_id TEXT NOT NULL,
                project_id TEXT NOT NULL,
                project_type TEXT,
                cost_owner TEXT,
                latest_progress TEXT,
                area_type TEXT,
                house_type TEXT,
                floor_count REAL,
                main_living_area REAL,
                main_floor_1_area REAL,
                main_floor_2_area REAL,
                main_garage_area REAL,
                main_porch_area REAL,
                main_balcony_deck_area REAL,
                main_exterior_wall_area REAL,
                main_roof_area REAL,
                adu_living_area REAL,
                adu_garage_area REAL,
                adu_porch_area REAL,
                adu_balcony_deck_area REAL,
                adu_exterior_wall_area REAL,
                adu_roof_area REAL,
                show_in_cost_summary TEXT,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT,
                PRIMARY KEY (org_id, project_id)
            );

            CREATE TABLE IF NOT EXISTS cloud_project_mapping (
                org_id TEXT NOT NULL,
                source_project_token TEXT NOT NULL,
                project_id TEXT,
                mapping_state TEXT,
                mapping_method TEXT,
                confidence REAL,
                flow_count INTEGER NOT NULL DEFAULT 0,
                split_amount_total REAL,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT,
                PRIMARY KEY (org_id, source_project_token)
            );

            CREATE TABLE IF NOT EXISTS cloud_vendor_mapping (
                org_id TEXT NOT NULL,
                raw_vendor_name TEXT NOT NULL,
                vendor_id TEXT,
                vendor_name TEXT,
                mapping_state TEXT,
                mapping_method TEXT,
                confidence REAL,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT,
                PRIMARY KEY (org_id, raw_vendor_name)
            );

            CREATE TABLE IF NOT EXISTS cloud_source_version_records (
                org_id TEXT NOT NULL,
                source_key TEXT NOT NULL,
                version_id TEXT NOT NULL,
                source_updated_at TEXT,
                artifact_name TEXT,
                artifact_hash TEXT,
                row_count INTEGER,
                insert_count INTEGER,
                update_count INTEGER,
                delete_or_missing_count INTEGER,
                row_fingerprint_hash TEXT,
                created_by TEXT,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT,
                PRIMARY KEY (org_id, source_key, version_id)
            );

            CREATE TABLE IF NOT EXISTS cloud_source_row_fingerprints (
                org_id TEXT NOT NULL,
                source_key TEXT NOT NULL,
                version_id TEXT NOT NULL,
                record_key TEXT NOT NULL,
                row_hash TEXT NOT NULL,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT,
                PRIMARY KEY (org_id, source_key, version_id, record_key)
            );

            CREATE TABLE IF NOT EXISTS cloud_source_import_versions (
                org_id TEXT NOT NULL,
                source_key TEXT NOT NULL,
                version_id TEXT NOT NULL,
                client_id TEXT NOT NULL,
                imported_at TEXT,
                affected_record_keys TEXT,
                rollback_payload_ref TEXT,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT,
                PRIMARY KEY (org_id, source_key, version_id, client_id)
            );

            CREATE TABLE IF NOT EXISTS cloud_budget_import_batches (
                id TEXT PRIMARY KEY,
                org_id TEXT NOT NULL,
                file_name TEXT,
                file_hash TEXT,
                imported_by TEXT,
                imported_at TEXT,
                project_match_json TEXT,
                column_match_json TEXT,
                header_row_number INTEGER,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT
            );

            CREATE TABLE IF NOT EXISTS cloud_budget_rows (
                id TEXT PRIMARY KEY,
                org_id TEXT NOT NULL,
                project_id TEXT NOT NULL,
                scope_cost_code TEXT NOT NULL,
                item TEXT,
                description TEXT,
                quantity REAL,
                unit TEXT,
                unit_price REAL,
                budget_amount REAL,
                remark TEXT,
                import_batch_id TEXT,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_cloud_budget_rows_project
                ON cloud_budget_rows(org_id, project_id, scope_cost_code, import_batch_id);

            CREATE TABLE IF NOT EXISTS cloud_project_cost_overrides (
                org_id TEXT NOT NULL,
                project_id TEXT NOT NULL,
                field_key TEXT NOT NULL,
                override_value TEXT,
                default_value_at_edit TEXT,
                reason TEXT,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT,
                PRIMARY KEY (org_id, project_id, field_key)
            );

            CREATE TABLE IF NOT EXISTS cloud_custom_columns (
                org_id TEXT NOT NULL,
                view_key TEXT NOT NULL,
                column_key TEXT NOT NULL,
                label TEXT,
                value_type TEXT,
                order_index INTEGER,
                created_by TEXT,
                is_fixed INTEGER NOT NULL DEFAULT 0,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT,
                PRIMARY KEY (org_id, view_key, column_key)
            );

            CREATE TABLE IF NOT EXISTS cloud_custom_cell_values (
                org_id TEXT NOT NULL,
                view_key TEXT NOT NULL,
                row_key TEXT NOT NULL,
                column_key TEXT NOT NULL,
                value TEXT,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT,
                PRIMARY KEY (org_id, view_key, row_key, column_key)
            );

            CREATE TABLE IF NOT EXISTS cloud_user_column_preferences (
                org_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                view_key TEXT NOT NULL,
                preferences_json TEXT,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT,
                PRIMARY KEY (org_id, user_id, view_key)
            );

            CREATE TABLE IF NOT EXISTS cloud_report_definitions (
                id TEXT PRIMARY KEY,
                org_id TEXT NOT NULL,
                report_type TEXT,
                definition_json TEXT,
                created_at TEXT,
                created_by TEXT,
                updated_at TEXT,
                updated_by TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT
            );

            CREATE TABLE IF NOT EXISTS cloud_report_versions (
                id TEXT PRIMARY KEY,
                org_id TEXT NOT NULL,
                report_type TEXT,
                scope_type TEXT,
                scope_key TEXT,
                period_key TEXT,
                generated_by TEXT,
                generated_at TEXT,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT
            );

            CREATE TABLE IF NOT EXISTS cloud_report_revision_versions (
                id TEXT PRIMARY KEY,
                org_id TEXT NOT NULL,
                report_version_id TEXT,
                revision_label TEXT,
                created_at TEXT,
                created_by TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT
            );

            CREATE TABLE IF NOT EXISTS cloud_report_snapshots (
                id TEXT PRIMARY KEY,
                org_id TEXT NOT NULL,
                report_revision_id TEXT,
                snapshot_json TEXT,
                created_at TEXT,
                created_by TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT
            );

            CREATE TABLE IF NOT EXISTS cloud_cost_snapshots (
                id TEXT PRIMARY KEY,
                org_id TEXT NOT NULL,
                project_id TEXT,
                label TEXT,
                snapshot_json TEXT,
                budget_version_id TEXT,
                author TEXT,
                total_budget REAL,
                total_dynamic REAL,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_cloud_cost_snapshots_proj
                ON cloud_cost_snapshots(org_id, project_id, is_deleted);

            CREATE TABLE IF NOT EXISTS cloud_contract_ledger (
                id TEXT PRIMARY KEY,
                org_id TEXT NOT NULL,
                contract_no TEXT,
                contract_name TEXT,
                vendor_id TEXT,
                vendor_name TEXT,
                contract_amount REAL,
                payment_terms TEXT,
                signed_date TEXT,
                remark TEXT,
                contract_plan_no TEXT,
                contract_plan_name TEXT,
                project_id TEXT,
                contract_type TEXT,
                contract_status TEXT,
                contract_kind TEXT,
                attachment_url TEXT,
                preview_url TEXT,
                download_url TEXT,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_cloud_contract_ledger_project
                ON cloud_contract_ledger(org_id, project_id);

            CREATE TABLE IF NOT EXISTS cloud_contract_ledger_lines (
                id TEXT PRIMARY KEY,
                org_id TEXT NOT NULL,
                contract_id TEXT NOT NULL,
                scope_cost_code TEXT,
                split_amount REAL,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT
            );

            CREATE TABLE IF NOT EXISTS cloud_labor_recognition_rules (
                id TEXT PRIMARY KEY,
                org_id TEXT NOT NULL,
                rule_json TEXT,
                created_at TEXT,
                created_by TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT
            );

            CREATE TABLE IF NOT EXISTS cloud_labor_entries (
                id TEXT PRIMARY KEY,
                org_id TEXT NOT NULL,
                project_id TEXT,
                worker_name TEXT,
                labor_trade TEXT,
                labor_total_hours REAL,
                labor_total_cost REAL,
                labor_state TEXT,
                labor_confidence REAL,
                source_request_no TEXT,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT
            );

            CREATE TABLE IF NOT EXISTS cloud_worker_master (
                id TEXT PRIMARY KEY,
                org_id TEXT NOT NULL,
                worker_name TEXT NOT NULL,
                labor_trade TEXT,
                day_rate REAL,
                hour_rate REAL,
                scope_cost_code TEXT,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT
            );

            CREATE TABLE IF NOT EXISTS sync_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entity_type TEXT NOT NULL,
                entity_key TEXT NOT NULL,
                action TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_sync_queue_pending
                ON sync_queue(status, created_at);
            CREATE INDEX IF NOT EXISTS idx_sync_queue_entity
                ON sync_queue(entity_type, entity_key);

            CREATE TABLE IF NOT EXISTS audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entity_type TEXT NOT NULL,
                entity_key TEXT NOT NULL,
                field_key TEXT,
                old_value TEXT,
                new_value TEXT,
                action TEXT NOT NULL,
                source_window TEXT,
                created_by TEXT,
                created_at REAL NOT NULL,
                payload_json TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_audit_log_entity
                ON audit_log(entity_type, entity_key, created_at);

            CREATE TABLE IF NOT EXISTS conflict_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entity_type TEXT NOT NULL,
                entity_key TEXT NOT NULL,
                field_key TEXT,
                local_value TEXT,
                remote_value TEXT,
                resolution TEXT,
                resolved_by TEXT,
                resolved_at REAL,
                created_at REAL NOT NULL,
                payload_json TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_conflict_log_unresolved
                ON conflict_log(resolution, created_at);
            """
        )

    def _apply_v13(self) -> None:
        """UI redesign Phase 10-13 local service additions."""
        try:
            cols = [r["name"] for r in self._conn.execute("PRAGMA table_info(cloud_worker_master)")]
        except Exception:
            cols = []
        if "effective_date" not in cols:
            try:
                self._conn.execute("ALTER TABLE cloud_worker_master ADD COLUMN effective_date TEXT")
            except Exception:
                pass

    def _apply_v15(self) -> None:
        """Split-row stable record_key for incremental cache invalidation."""
        cols = set(self._table_columns("split_rows"))
        if "record_key" not in cols:
            self._conn.execute("ALTER TABLE split_rows ADD COLUMN record_key TEXT")
        self._conn.executescript(
            """
            CREATE INDEX IF NOT EXISTS idx_split_rows_record_key
                ON split_rows(record_key);
            """
        )
        # The backfill below (and the identical one in ``_apply_v16``) joins on
        # ``flow_transactions.source_row``. ``_ensure_current_schema`` re-runs
        # this on every open, so without an index each pass full-scans
        # flow_transactions per split row (38k x 26k) and stalls startup for
        # minutes. Index it once source_row exists (guarded for the v11->phase1
        # migration path where the column is added later).
        if "source_row" in set(self._table_columns("flow_transactions")):
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_flow_transactions_source_row "
                "ON flow_transactions(source_row)"
            )
        try:
            self._conn.execute(
                """
                UPDATE split_rows
                SET record_key = (
                    SELECT ft.record_key FROM flow_transactions ft
                    WHERE ft.source_row = split_rows.record_id
                    LIMIT 1
                )
                WHERE (record_key IS NULL OR record_key = '')
                  AND EXISTS (
                    SELECT 1 FROM flow_transactions ft
                    WHERE ft.source_row = split_rows.record_id
                  )
                """
            )
        except Exception:
            pass

    def _apply_v14(self) -> None:
        """UI redesign Phase 15 release-hardening indexes."""
        self._conn.executescript(
            """
            CREATE INDEX IF NOT EXISTS idx_flow_transactions_record_key_source
                ON flow_transactions(record_key, source_key);
            CREATE INDEX IF NOT EXISTS idx_split_rows_parent
                ON split_rows(parent_row_id);
            CREATE INDEX IF NOT EXISTS idx_cloud_project_profile_scope
                ON cloud_project_profile(org_id, cost_owner, project_type, project_id);
            CREATE INDEX IF NOT EXISTS idx_cloud_project_mapping_token
                ON cloud_project_mapping(org_id, source_project_token, is_deleted);
            CREATE INDEX IF NOT EXISTS idx_cloud_source_version_latest
                ON cloud_source_version_records(org_id, source_key, created_at);
            CREATE INDEX IF NOT EXISTS idx_cloud_user_permissions_lookup
                ON cloud_user_project_permissions(org_id, user_id, project_id, is_deleted);
            CREATE INDEX IF NOT EXISTS idx_cloud_report_versions_scope
                ON cloud_report_versions(org_id, report_type, scope_type, scope_key, period_key);
            CREATE INDEX IF NOT EXISTS idx_cloud_contract_ledger_status
                ON cloud_contract_ledger(org_id, project_id, contract_status, is_deleted);
            """
        )

    def _ensure_current_schema(self) -> None:
        """Repair partially migrated local DBs without touching user data."""
        self._apply_v1()
        self._apply_v2()
        self._apply_v3()
        self._apply_v4()
        self._apply_v5()
        self._apply_v6()
        self._apply_v7()
        self._apply_v8()
        self._apply_v9()
        self._apply_v10()
        self._apply_v11()
        self._apply_v12()
        self._apply_v13()
        self._apply_v14()
        self._apply_v15()
        self._apply_v16()
        self._apply_v17()
        self._apply_v18()
        self._apply_v19()
        self._apply_v20()
        self._apply_v21()
        self._apply_v22()
        self._apply_v23()
        self._apply_v24()
        self._apply_v25()
        self._apply_v26()
        self._apply_v27()
        self._apply_v28()
        self._apply_v29()
        self._apply_v30()
        self._apply_v31()
        self._apply_v32()
        self._apply_v34()
        self._apply_v35()
        self._apply_v36()
        self._apply_v37()
        self._ensure_split_recognition_columns()
        self._ensure_split_cost_code_recognition_columns()
        self._ensure_master_source_columns()
        self._ensure_cell_state_sync_columns()
        self._ensure_contract_ledger_link_columns()
        self._ensure_rescue_requests()
        self._ensure_outbox_triggers()

    def _ensure_rescue_requests(self) -> None:
        """Idempotently create the local-data rescue request mirror table."""
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS cloud_rescue_requests (
                org_id TEXT NOT NULL,
                id TEXT NOT NULL,
                requester_user_id TEXT,
                requester_label TEXT,
                project_id TEXT,
                project_name TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                summary_json TEXT,
                payload_json TEXT,
                requested_at TEXT,
                reviewed_by TEXT,
                reviewed_at TEXT,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT,
                content_hash TEXT,
                PRIMARY KEY (org_id, id)
            );
            CREATE INDEX IF NOT EXISTS idx_cloud_rescue_requests_status
                ON cloud_rescue_requests(org_id, status, updated_at);
            """
        )

    def _ensure_cell_state_sync_columns(self) -> None:
        """S5: 给 ``cell_state`` 补镜像同步列(``org_id``/``revision``/``is_deleted``/``content_hash``)——
        纯增量、守卫式 ALTER、幂等, **不升 SCHEMA_VERSION**(每次开库补, 避开版本号错乱风险)。

        cell_state 原走 Lane A(``cloud.push_local_changes``/``pull_remote_changes`` 时间戳差量, 独立于 Lane B
        changes-feed)。S5 把它迁成标准镜像表(同步键 ``(record_id, column)``)走 outbox/changes-feed, 从而可
        退役 Lane A 那 ~110 行专用推拉。这些列的默认值让旧行/默认插入天然 ``org_id='local'``/``revision=1``/
        ``is_deleted=0`` → **flag(COSTFLOW_CELL_STATE_MIRROR)关时列存在但不参与同步, 完全无害**; flag 开时
        cell_state 进 MIRROR_ENTITIES、挂 outbox 触发器(只对 is_user_modified=1 开火)。content_hash 由 H2
        体检守卫归一。需服务器侧 cell_state 表同步加这些列 + cf_stamp_server_time(owner 发版前另跑 SQL)。"""
        cols = set(self._table_columns("cell_state"))
        if not cols:
            return  # 极早期空库, CREATE TABLE 建好后续 open 再补
        guarded = (
            ("org_id", "TEXT NOT NULL DEFAULT 'local'"),
            ("revision", "INTEGER NOT NULL DEFAULT 1"),
            ("is_deleted", "INTEGER NOT NULL DEFAULT 0"),
            ("content_hash", "TEXT"),
            ("sync_dirty", "INTEGER NOT NULL DEFAULT 0"),
            ("server_updated_at", "REAL"),
        )
        for name, sql_type in guarded:
            if name not in cols:
                try:
                    self._conn.execute(f"ALTER TABLE cell_state ADD COLUMN {name} {sql_type}")
                except Exception:  # noqa: BLE001 — 列已存在/极早期 → 下次开库重补
                    pass

    def _ensure_contract_ledger_link_columns(self) -> None:
        """合同台账「预览链接 / 下载链接」两列(owner 2026-06-27): 守卫式 ALTER、幂等、**不升 SCHEMA_VERSION**
        (每次开库补, 避开多窗口版本号错乱风险, 同 :meth:`_ensure_cell_state_sync_columns`)。

        两列由用户导入的合同台账表格自带(可空), 随合同头走 Lane B 同步(``business_cols`` 机器派生自动纳入指纹)。
        旧行/无链接合同天然 NULL, 显示层一律 try/except 兼容。**服务器侧 cloud_contract_ledger 须先加同名两列**
        (owner 已 ALTER), 否则带新列整行 push 被 PostgREST 以「列不存在」打回变 dead。"""
        cols = set(self._table_columns("cloud_contract_ledger"))
        if not cols:
            return  # 极早期空库, CREATE TABLE 建好后续 open 再补
        for name in ("preview_url", "download_url"):
            if name not in cols:
                try:
                    self._conn.execute(f"ALTER TABLE cloud_contract_ledger ADD COLUMN {name} TEXT")
                except Exception:  # noqa: BLE001 — 列已存在/极早期 → 下次开库重补
                    pass

    def _ensure_outbox_triggers(self) -> None:
        """同步根治 第1层: 由 ``MIRROR_ENTITIES`` 注册表生成「写镜像表即入队」的 SQLite 触发器。

        让「入队」成为「写镜像表」这个动作自带的副作用 → 任何写入点(含裸 SQL)都不可能漏入队。
        每次开库幂等重建(DROP+CREATE), 新增镜像表进注册表即自动获触发器、无需手接。顺带:
          * 建抑制开关表 ``sync_runtime`` 并**开机重置为 0**(崩在抑制区间不会永久卡 1 → 入队恢复)。
          * 建队列入队折叠的部分唯一索引(同键待推只留一条; 先收掉历史重复 pending 否则索引建不上)。
        放 ``_ensure_current_schema`` 末尾, 此时所有镜像表与补列都已就绪(触发器引用这些列)。"""
        conn = self._conn
        # 1) 运行时开关表。
        conn.execute(
            "CREATE TABLE IF NOT EXISTS sync_runtime (k TEXT PRIMARY KEY, v TEXT NOT NULL)"
        )
        # suppress_outbox: 每开库重置 0(崩在抑制区间不会永久卡 1 → 入队恢复)。
        conn.execute(
            "INSERT INTO sync_runtime(k, v) VALUES('suppress_outbox','0') "
            "ON CONFLICT(k) DO UPDATE SET v='0'"
        )
        # outbox_enabled: 仅在已接入云同步时武装。**持久保留**(不每开重置)——一旦本机是云同步机就一直武装,
        # 由 workbook 在云端配置好时 set_outbox_enabled(True)。默认 '0' = 单机/未配置不积压队列(等价旧 is_configured 闸)。
        conn.execute(
            "INSERT INTO sync_runtime(k, v) VALUES('outbox_enabled','0') ON CONFLICT(k) DO NOTHING"
        )
        # 2) 入队折叠: 先把历史重复的 pending 收成每键一条(取最大 id), 再建部分唯一索引。
        try:
            conn.execute(
                "DELETE FROM sync_queue WHERE status='pending' AND id NOT IN "
                "(SELECT MAX(id) FROM sync_queue WHERE status='pending' "
                "GROUP BY entity_type, entity_key)"
            )
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_sync_queue_pending_dedup "
                "ON sync_queue(entity_type, entity_key) WHERE status='pending'"
            )
        except Exception as e:  # noqa: BLE001 — 索引建不上不拦启动(守卫测试会发现)
            print(f"[sync] queue dedup index deferred: {e}")
        # 3) 触发器: 逐镜像表生成 + 执行。缺列(org_id/is_deleted/主键)→ 跳过并告警
        #    (守卫测试 B 会因此变红 → CI 立刻发现, 绝不静默留洞)。
        try:
            from .services.outbox_triggers import (
                OUTBOX_SKIP_ENTITIES,
                trigger_statements,
            )
            from .services.sync_engine import MIRROR_ENTITIES
        except Exception as e:  # noqa: BLE001 — 极早期 import 失败不拦启动
            print(f"[sync] outbox triggers skipped (import): {e}")
            return
        for etype, mirror in MIRROR_ENTITIES.items():
            if etype in OUTBOX_SKIP_ENTITIES:
                continue  # split_row 等特殊表: 见 outbox_triggers.OUTBOX_SKIP_ENTITIES
            cols = set(self._table_columns(mirror.table))
            if not cols:
                continue  # 表尚未建(极早期空库), 下次开库再补
            need = {"org_id", "is_deleted", *mirror.key_cols}
            if not need.issubset(cols):
                print(
                    f"[sync] outbox trigger skipped for {mirror.table}: "
                    f"missing {sorted(need - cols)}"
                )
                continue
            try:
                for stmt in trigger_statements(etype, mirror.table, mirror.key_cols):
                    conn.execute(stmt)
            except Exception as e:  # noqa: BLE001 — 单表触发器失败不连累其余
                print(f"[sync] outbox trigger failed for {mirror.table}: {e}")

    def _ensure_split_recognition_columns(self) -> None:
        """Idempotently add the per-split-row project-recognition columns (1C-2).

        Runs every open like the other ``_ensure_*`` repairs so the columns exist
        without a one-shot migration (split_rows is rebuilt by the split cache, so
        the columns just need to be present)."""
        cols = set(self._table_columns("split_rows"))
        if not cols:
            return
        for name, sql_type in SPLIT_RECOGNITION_COLUMNS.items():
            if name not in cols:
                self._conn.execute(f"ALTER TABLE split_rows ADD COLUMN {name} {sql_type}")

    def _ensure_split_cost_code_recognition_columns(self) -> None:
        """Idempotently add the per-split-row cost-code-recognition columns
        (动态成本大改造 M0). Same rationale as ``_ensure_split_recognition_columns``
        — split_rows is rebuilt by the split cache, so the columns just need to
        be present."""
        cols = set(self._table_columns("split_rows"))
        if not cols:
            return
        for name, sql_type in SPLIT_COST_CODE_RECOGNITION_COLUMNS.items():
            if name not in cols:
                self._conn.execute(f"ALTER TABLE split_rows ADD COLUMN {name} {sql_type}")

    def _apply_v18(self) -> None:
        """v18 — 动态成本大改造地基.

        ``cloud_contract_row_overrides``: 人工指定某条流程(叶子 split row)归属哪个
        合同的覆盖表。合同匹配引擎(M4)优先读它、跳过自动打分；重导入/字典变都不覆盖
        (同 ``is_user_modified`` 哲学)。合同台账主表 ``cloud_contract_ledger`` /
        ``cloud_contract_ledger_lines`` 已在既有迁移中创建，此处不重复。识别Cost Code
        列由 ``_ensure_split_cost_code_recognition_columns`` 随每次开库幂等补列。"""
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS cloud_contract_row_overrides (
                org_id            TEXT NOT NULL,
                row_id            TEXT NOT NULL,
                contract_ids_json TEXT,
                created_at        TEXT,
                updated_at        TEXT,
                revision          INTEGER NOT NULL DEFAULT 1,
                is_deleted        INTEGER NOT NULL DEFAULT 0,
                deleted_at        TEXT,
                raw_json          TEXT,
                PRIMARY KEY (org_id, row_id)
            );
            """
        )

    def _apply_v16(self) -> None:
        """Backfill ``split_rows.record_key`` for legacy rows.

        Historically this ALSO remapped ``split_rows.record_id`` to
        ``flow_transactions.source_row`` on every open. That is now obsolete and
        HARMFUL: since the Q1 fix, ``record_id`` is a globally-unique hash of
        ``record_key`` (see ``schema.record_id_for_key``), NOT source_row. The
        old remap clobbered the freshly-rebuilt hash ids back to source_row on
        every launch, breaking the split-row↔flow-row join (and re-collided
        across sources). The split-cache rebuild re-derives the correct
        record_id from record_key on load, so all this migration must still
        guarantee is that every legacy split row carries a ``record_key``; the
        record_id remap (and its companion ``DELETE FROM split_cache_meta``)
        have been removed.
        """
        cols = set(self._table_columns("split_rows"))
        if "record_key" not in cols or "record_id" not in cols:
            return
        if not self._table_columns("flow_transactions"):
            return
        try:
            self._conn.execute(
                """
                UPDATE split_rows
                SET record_key = (
                    SELECT ft.record_key FROM flow_transactions ft
                    WHERE ft.source_row = split_rows.record_id
                    LIMIT 1
                )
                WHERE (record_key IS NULL OR record_key = '')
                  AND EXISTS (
                    SELECT 1 FROM flow_transactions ft
                    WHERE ft.source_row = split_rows.record_id
                  )
                """
            )
        except Exception:
            pass

    def _apply_v17(self) -> None:
        """v17 — 科目释义可编辑字典 + 项目预算工作簿存储 (本批新增).

        ``cloud_cost_code_dict``: DB 持久化的成本科目字典(科目释义)，取代只读
        xlsx 载入，成为 费用类别识别 + 项目预算科目识别 的唯一来源。沿用主数据列
        规范(source/revision/is_deleted)。``code`` 为唯一键(识别查表的 key)。
        其余项目预算表(版本快照/标签)在后续里程碑追加进同一方法。
        """
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS cloud_cost_code_dict (
                org_id      TEXT NOT NULL,
                code        TEXT NOT NULL,
                description TEXT,
                desc_zh     TEXT,
                scope_en    TEXT,
                scope_zh    TEXT,
                level       INTEGER NOT NULL DEFAULT 3,
                sort_index  INTEGER NOT NULL DEFAULT 0,
                source      TEXT,
                created_at  TEXT,
                updated_at  TEXT,
                revision    INTEGER NOT NULL DEFAULT 1,
                is_deleted  INTEGER NOT NULL DEFAULT 0,
                deleted_at  TEXT,
                raw_json    TEXT,
                PRIMARY KEY (org_id, code)
            );
            CREATE INDEX IF NOT EXISTS idx_cloud_cost_code_dict_sort
                ON cloud_cost_code_dict(org_id, sort_index, code);

            CREATE TABLE IF NOT EXISTS cloud_project_budget_versions (
                org_id                TEXT NOT NULL,
                project_id            TEXT NOT NULL,
                version_id            TEXT NOT NULL,
                imported_at           TEXT,
                imported_by           TEXT,
                budget_amount         REAL,
                source_file_name      TEXT,
                source_sheet_name     TEXT,
                header_row_number     INTEGER,
                summary_row_index     INTEGER NOT NULL DEFAULT -1,
                summary_row_manual    INTEGER NOT NULL DEFAULT 0,
                original_columns_json TEXT,
                snapshot_json         TEXT,
                column_label_map_json TEXT,
                recognized_json       TEXT,
                is_current            INTEGER NOT NULL DEFAULT 1,
                created_at            TEXT,
                updated_at            TEXT,
                revision              INTEGER NOT NULL DEFAULT 1,
                is_deleted            INTEGER NOT NULL DEFAULT 0,
                deleted_at            TEXT,
                raw_json              TEXT,
                PRIMARY KEY (org_id, project_id, version_id)
            );
            CREATE INDEX IF NOT EXISTS idx_cloud_pbudget_versions_current
                ON cloud_project_budget_versions(org_id, project_id, is_current, is_deleted);

            CREATE TABLE IF NOT EXISTS cloud_project_budget_tabs (
                org_id      TEXT NOT NULL,
                project_id  TEXT NOT NULL,
                tab_alias   TEXT,
                tab_order   INTEGER NOT NULL DEFAULT 0,
                is_deleted  INTEGER NOT NULL DEFAULT 0,
                deleted_at  TEXT,
                created_at  TEXT,
                updated_at  TEXT,
                revision    INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (org_id, project_id)
            );
            """
        )

    def _apply_v19(self) -> None:
        """v19 — 动态成本大改造 II 地基 (16 需求, M0)。

        纯增量、守卫式 ALTER（列已存在则跳过），随每次开库幂等重跑：
          * ``cloud_contract_ledger_lines.project_id`` — 合同明细的项目维度。R1 两层
            嵌套(合同→拆分项目→Cost Code)需要它；旧明细为 NULL，M1 回填合同头项目。
          * ``cloud_contract_ledger.contracting_method`` — 承包方式(R1，自由文本，不参与计算)。
          * ``cloud_vendor_master.scope_of_work`` — 供应商承包范围(R3，可手改/可单独导入)。
          * ``cloud_project_profile.plot_area`` — 地块面积(R12)。
          * 新表 ``cloud_filter_synonyms`` — 组合筛选中文搜的「中文→英文」同义词(R14)，
            与代码内置种子词典合并；用户可经 ``FilterSynonymDAO`` 增量维护。
        这些表均在 ``_apply_v12`` 创建，故此处它们必已存在。"""
        guarded = (
            ("cloud_contract_ledger_lines", "project_id", "TEXT"),
            ("cloud_contract_ledger", "contracting_method", "TEXT"),
            ("cloud_vendor_master", "scope_of_work", "TEXT"),
            ("cloud_project_profile", "plot_area", "REAL"),
        )
        for table, col, sql_type in guarded:
            if col not in set(self._table_columns(table)):
                try:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {sql_type}")
                except Exception:
                    pass
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS cloud_filter_synonyms (
                id          TEXT PRIMARY KEY,
                org_id      TEXT NOT NULL,
                zh          TEXT NOT NULL,
                en          TEXT NOT NULL,
                weight      REAL NOT NULL DEFAULT 1.0,
                source      TEXT,
                created_at  TEXT,
                updated_at  TEXT,
                revision    INTEGER NOT NULL DEFAULT 1,
                is_deleted  INTEGER NOT NULL DEFAULT 0,
                deleted_at  TEXT,
                raw_json    TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_cloud_filter_synonyms_zh
                ON cloud_filter_synonyms(org_id, zh, is_deleted);
            """
        )

    def _apply_v20(self) -> None:
        """v20 — owner 第3批: 面积表扩列 + 合同投标状态(守卫式 ALTER, 幂等)。
        * ``cloud_project_profile.construction_type`` — 建造类型(如 V-B), 面积表 Property Summary。
        * ``cloud_project_profile.zone`` — 分区(如 R1-7500)。
        * ``cloud_project_profile.occupancy_group`` — 占用组别(如 R3/U)。
        * ``cloud_project_profile.main_floor_3_area`` — 主屋三层面积(部分项目有三层)。
        * ``cloud_contract_ledger.award_status`` — 投标状态(中标/在投标中), 合同台账导入回填+可手改。"""
        guarded = (
            ("cloud_project_profile", "construction_type", "TEXT"),
            ("cloud_project_profile", "zone", "TEXT"),
            ("cloud_project_profile", "occupancy_group", "TEXT"),
            ("cloud_project_profile", "main_floor_3_area", "REAL"),
            ("cloud_contract_ledger", "award_status", "TEXT"),
        )
        for table, col, sql_type in guarded:
            if col not in set(self._table_columns(table)):
                try:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {sql_type}")
                except Exception:
                    pass

    def _apply_v21(self) -> None:
        """v21 — 大改造III D 批: 成本拍照(snapshot)基础设施。

        新表 ``cloud_cost_snapshots`` 冻结某项目某时点的成本汇总(不可变, 只增不改):
        项目/标签/成本汇总 JSON/拍照时当前预算版本/拍照人/合计冗余列。成本报告(动态对比/后评估)
        据历次拍照生成。``CREATE TABLE IF NOT EXISTS`` 幂等, 旧库随开库补建。"""
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS cloud_cost_snapshots (
                id TEXT PRIMARY KEY,
                org_id TEXT NOT NULL,
                project_id TEXT,
                label TEXT,
                snapshot_json TEXT,
                budget_version_id TEXT,
                author TEXT,
                total_budget REAL,
                total_dynamic REAL,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_cloud_cost_snapshots_proj
                ON cloud_cost_snapshots(org_id, project_id, is_deleted);
            """
        )

    def _apply_v22(self) -> None:
        """v22 — 大改造III 第三验收批 Step 1b: 预算「手动汇总行」标志(守卫式 ALTER, 幂等)。

        ``cloud_project_budget_versions.summary_row_manual`` 区分 ``summary_row_index`` 是
        **导入时自动检测**(0, owner Q2: 汇总行下面的明细也计入)还是**用户在单表右键手动指定**
        (1, owner Q2: 汇总行下面的明细不计入, 科目视角预算只统计该行及以上)。旧库 ALTER 默认 0
        = 自动 → 行为不变(向后兼容)。"""
        if "summary_row_manual" not in set(self._table_columns("cloud_project_budget_versions")):
            try:
                self._conn.execute(
                    "ALTER TABLE cloud_project_budget_versions "
                    "ADD COLUMN summary_row_manual INTEGER NOT NULL DEFAULT 0"
                )
            except Exception:
                pass

    def _apply_v23(self) -> None:
        """v23 — 修复批 条23: 每项目「修改记录 + 恢复被删行」(复用既有 ``audit_log``, 不新建大表)。

        守卫式 ALTER 给 ``audit_log`` 加: ``project_id``/``project_name``(按项目维度归档与查询)、
        ``restored_at``/``restored_by``(某条删除记录被恢复的留痕)、``undo_audit_id``(restore 记录
        指回它撤销的那条 delete 记录)。删除行的整行快照仍存进既有 ``payload_json``(不新增列)。
        旧库 ALTER 后旧记录这些列为 NULL → 行为不变(向后兼容)。再建按项目查询的索引。"""
        guarded = (
            ("audit_log", "project_id", "TEXT"),
            ("audit_log", "project_name", "TEXT"),
            ("audit_log", "restored_at", "REAL"),
            ("audit_log", "restored_by", "TEXT"),
            ("audit_log", "undo_audit_id", "INTEGER"),
        )
        existing = set(self._table_columns("audit_log"))
        for table, col, sql_type in guarded:
            if col not in existing:
                try:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {sql_type}")
                except Exception:
                    pass
        try:
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_audit_log_project "
                "ON audit_log(project_id, created_at)"
            )
        except Exception:
            pass

    def _apply_v24(self) -> None:
        """v24 — 登录/权限/同步 大批 地基 (Phase 0).

        纯增量、守卫式 ALTER + ``CREATE TABLE IF NOT EXISTS``，随每次开库经
        ``_ensure_current_schema`` 幂等重跑，旧库自动补齐、不动用户数据：
          * ``cloud_profiles.username`` / ``.department`` — 用户名登录(非邮箱) + 部门。
            管理员建号时填写；登录时 username→内部邮箱 ``<username>@costflow.local``。
          * 新表 ``cloud_sessions`` — 在线用户 + 登录设备追踪(心跳)。管理员看谁在线、
            在哪台电脑；``is_online`` 由最近 ``last_seen_at`` 近似。
          * 新表 ``cloud_permission_rules`` — 系统化细粒度权限(Phase 5)：按 主体(用户/角色)
            × 范围(项目/项目类型/成本经办人/视角/表/全局) × 操作(查看/改单元格/导入/新增行/
            插入行/删除行/删除表…) × 允许或拒绝。

        ⚠ 跨 worktree 版本号协调(R1)：原计划这三张表是 v23，但 main 的 v23 已被「修复批 条23」
        占用 → 合并时本批顺延为 v24(本方法)。并行的本地 AI 分支同样从 v23 顺延，合并时取 v25。
        三者均为纯增量 + 幂等，无破坏风险(每次开库经 ``_ensure_current_schema`` 幂等重跑自愈)。"""
        guarded = (
            ("cloud_profiles", "username", "TEXT"),
            ("cloud_profiles", "department", "TEXT"),
        )
        for table, col, sql_type in guarded:
            if col not in set(self._table_columns(table)):
                try:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {sql_type}")
                except Exception:
                    pass
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS cloud_sessions (
                session_id   TEXT PRIMARY KEY,
                user_id      TEXT NOT NULL,
                org_id       TEXT NOT NULL,
                username     TEXT,
                device_name  TEXT,
                machine_id   TEXT,
                app_version  TEXT,
                login_at     TEXT,
                last_seen_at TEXT,
                is_online    INTEGER NOT NULL DEFAULT 1,
                created_at   TEXT,
                updated_at   TEXT,
                revision     INTEGER NOT NULL DEFAULT 1,
                is_deleted   INTEGER NOT NULL DEFAULT 0,
                deleted_at   TEXT,
                raw_json     TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_cloud_sessions_user
                ON cloud_sessions(org_id, user_id, is_deleted);
            CREATE INDEX IF NOT EXISTS idx_cloud_sessions_online
                ON cloud_sessions(org_id, is_online, last_seen_at);

            CREATE TABLE IF NOT EXISTS cloud_permission_rules (
                id           TEXT PRIMARY KEY,
                org_id       TEXT NOT NULL,
                subject_type TEXT NOT NULL DEFAULT 'user',
                subject_id   TEXT NOT NULL,
                scope_type   TEXT NOT NULL DEFAULT 'global',
                scope_value  TEXT,
                action       TEXT NOT NULL,
                effect       TEXT NOT NULL DEFAULT 'allow',
                created_at   TEXT,
                updated_at   TEXT,
                revision     INTEGER NOT NULL DEFAULT 1,
                is_deleted   INTEGER NOT NULL DEFAULT 0,
                deleted_at   TEXT,
                raw_json     TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_cloud_permission_rules_subject
                ON cloud_permission_rules(org_id, subject_type, subject_id, is_deleted);
            CREATE INDEX IF NOT EXISTS idx_cloud_permission_rules_scope
                ON cloud_permission_rules(org_id, scope_type, scope_value, is_deleted);
            """
        )

    def _apply_v25(self) -> None:
        """v25 — 大改造III F(本地 AI 修复+补齐): 文档智能 4 张本地表(纯本机, 不出本机)。

        ① ocr_text_cache —— 附件 OCR 文字缓存(避免重复 OCR + 支撑全文搜索 M5)。
        ② cost_code_embeddings —— 科目释义描述的嵌入向量缓存(M3 语义映射, 算一次)。
        ③ reconciliation_results —— 本地对账结果(系统值/AI值/判定/建议 JSON, 供审阅弹窗+体检看板)。
        ④ knowledge_base_entries —— 本地知识库(M7 对话 RAG, 可带嵌入向量)。
        ★跨 worktree 版本协调: 原为 v23, 但 main v23=修复批条23、v24=登录批 → 本批顺延 v25(纯增量幂等)。
        全部 CREATE IF NOT EXISTS, 幂等; 随 _ensure_current_schema 每次开库自愈。"""
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS ocr_text_cache (
                file_hash   TEXT PRIMARY KEY,
                file_path   TEXT NOT NULL,
                record_id   INTEGER,
                ocr_text    TEXT NOT NULL,
                ocr_engine  TEXT,
                line_count  INTEGER NOT NULL DEFAULT 0,
                updated_at  REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_ocr_text_cache_record
                ON ocr_text_cache(record_id);

            CREATE TABLE IF NOT EXISTS cost_code_embeddings (
                code        TEXT NOT NULL,
                text_kind   TEXT NOT NULL,
                model       TEXT NOT NULL,
                dim         INTEGER NOT NULL,
                vector      BLOB NOT NULL,
                text_hash   TEXT NOT NULL,
                source_text TEXT,
                updated_at  REAL NOT NULL,
                PRIMARY KEY (code, text_kind, model)
            );

            CREATE TABLE IF NOT EXISTS reconciliation_results (
                record_id   INTEGER PRIMARY KEY,
                status      TEXT NOT NULL,
                confidence  REAL,
                payload     TEXT NOT NULL,
                source_file TEXT,
                updated_at  REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS knowledge_base_entries (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                title       TEXT,
                content     TEXT NOT NULL,
                tags        TEXT,
                embedding   BLOB,
                embed_model TEXT,
                author      TEXT,
                created_at  REAL NOT NULL,
                updated_at  REAL NOT NULL
            );
            """
        )

    def _apply_v26(self) -> None:
        """v26 — 审计重做 Step2(上云): 给 ``audit_log`` 加 ``uid``(全局唯一键) + ``synced``(同步标记)。

        ``audit_log.id`` 此前是本地 autoincrement(非全局唯一)→ 跨机汇总需一个稳定全局键: 新增
        ``uid``(写入时生成 uuid4.hex)。``synced``: 0=本机新产生待推 / 1=已推或从云端拉来(不回推)。
        守卫式 ALTER + 索引(uid 唯一[多 NULL 与旧行兼容]、synced 选 push 集、created_at 拉取/3 月裁剪)。
        旧库旧行 ``uid`` 暂为 NULL → 首次 push 时惰性补 uid(见 ``services.audit_sync``)。``synced``
        带默认 0(非「NOT NULL 无默认」, 不破 test_redesign_phase_14_15)。纯增量、随每次开库幂等自愈。"""
        guarded = (
            ("audit_log", "uid", "TEXT"),
            ("audit_log", "synced", "INTEGER NOT NULL DEFAULT 0"),
        )
        existing = set(self._table_columns("audit_log"))
        for table, col, sql_type in guarded:
            if col not in existing:
                try:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {sql_type}")
                except Exception:
                    pass
        for idx_sql in (
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_audit_log_uid ON audit_log(uid)",
            "CREATE INDEX IF NOT EXISTS idx_audit_log_synced ON audit_log(synced)",
            "CREATE INDEX IF NOT EXISTS idx_audit_log_created ON audit_log(created_at)",
        ):
            try:
                self._conn.execute(idx_sql)
            except Exception:
                pass

    def _apply_v27(self) -> None:
        """v27 — 新增主数据表 无流程成本(cloud_off_process_cost)。纯增量、CREATE IF NOT EXISTS, 幂等。

        记录“费用确实发生但没走 Lark/Ramp 线上流程”的成本。每行被合成为一条虚拟流程拆分,
        计入动态成本(默认 include_in_dynamic="是", 用户可改"否")。scaffold_table.py 生成。"""
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS cloud_off_process_cost (
                id             TEXT PRIMARY KEY,
                org_id         TEXT,
                project_name   TEXT,
                cost_code      TEXT,
                amount         TEXT,
                cost_item      TEXT,
                cost_desc      TEXT,
                vendor_id      TEXT,
                payee          TEXT,
                pay_date       TEXT,
                include_in_dynamic TEXT,
                project_id     TEXT,
                created_at     TEXT,
                updated_at     TEXT,
                revision       INTEGER NOT NULL DEFAULT 1,
                is_deleted     INTEGER NOT NULL DEFAULT 0,
                deleted_at     TEXT,
                raw_json       TEXT
            );
            """
        )

    def _apply_v28(self) -> None:
        """v28 — 让「用户手动改过的拆分行」(is_user_modified=1) 能上云同步。

        给 ``split_rows`` 加镜像同步所需列(纯增量、守卫式 ALTER, 幂等):
          * ``org_id``  —— 镜像引擎 _canonical_row/_write_remote 必带 org_id 过滤; 旧行回填 'local'。
          * ``revision`` —— 写入计数(辅助, LWW 实际按 updated_at)。
          * ``is_deleted`` —— 手动行改「软删除」(tombstone)才能把删除同步到别机; hydrate 跳过它。
        同步主键 = ``row_id``(MIRROR_ENTITIES['split_row'].key_cols=('row_id',))。手动**新增**行的 row_id 用
        uuid 后缀(见 split_engine.insert_child)→ 跨机全局唯一; **编辑**的自动行 row_id 在各机一致(同源算出)
        → 同一逻辑行同键, LWW 正确收敛。故无需额外 sync_uid。split_rows 本身即本地镜像表(服务器同名 split_rows),
        不另建 cloud_split_rows。"""
        cols = set(self._table_columns("split_rows"))
        if not cols:
            return  # 极早期空库, 由 CREATE TABLE 建好后续 open 再补
        guarded = (
            ("org_id", "TEXT"),
            ("revision", "INTEGER NOT NULL DEFAULT 1"),
            ("is_deleted", "INTEGER NOT NULL DEFAULT 0"),
        )
        added_org = "org_id" not in cols
        for name, sql_type in guarded:
            if name not in cols:
                try:
                    self._conn.execute(f"ALTER TABLE split_rows ADD COLUMN {name} {sql_type}")
                except Exception:
                    pass
        if added_org:  # 旧行回填(仅首次加列时)
            try:
                self._conn.execute(
                    "UPDATE split_rows SET org_id='local' WHERE org_id IS NULL OR org_id=''"
                )
            except Exception:
                pass
        try:
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_split_rows_sync ON split_rows(org_id, updated_at)"
            )
        except Exception:
            pass

    def _apply_v29(self) -> None:
        """v29 — 新增 cloud_cost_code_overrides 表(2026-06-24 owner 大改造)。

        全软件「待发生成本/历史已发生覆盖/待发生备注」按 (项目 × 科目码 × 字段) 行级持久化。
        替代旧的 settings.analysis_overrides JSON blob(按 cc-{code} 索引, 无 project_id →
        跨项目串错)。父级行(cost_code 为 L1/L2 父级码) 与叶子行共表；当前 L1/L2/L3
        待发生采用独立人工锁，写入或清空只改变目标科目码，不删除祖先或后代锁。

        与现有 cloud_project_cost_overrides 共存；旧项目级待发生金额只作历史审计，不参与
        财务计算。纯增量、CREATE IF NOT EXISTS, 幂等。
        """
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS cloud_cost_code_overrides (
                org_id TEXT NOT NULL,
                project_id TEXT NOT NULL,
                cost_code TEXT NOT NULL,
                field_key TEXT NOT NULL,
                override_value TEXT,
                default_value_at_edit TEXT,
                reason TEXT,
                created_at TEXT,
                updated_at TEXT,
                revision INTEGER NOT NULL DEFAULT 1,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                deleted_at TEXT,
                raw_json TEXT,
                PRIMARY KEY (org_id, project_id, cost_code, field_key)
            );
            CREATE INDEX IF NOT EXISTS idx_cloud_cost_code_overrides_proj
                ON cloud_cost_code_overrides(org_id, project_id);
            CREATE INDEX IF NOT EXISTS idx_cloud_cost_code_overrides_updated
                ON cloud_cost_code_overrides(updated_at);
            """
        )

    def _apply_v30(self) -> None:
        """v30 — 新增表 ``ai_cost_analysis``: 云端 AI 造价分析结果的持久化 + 多机同步。

        「AI 分析流程造价」对一条流程产出一份拆分建议(待确认/已应用/已弃用)。本表把这份结果
        落库, 让汇总窗误关后可重开、且**多机同步**(A 机分析、B 机能看)。与其它 ``cloud_*`` 主数据
        同构: ``id`` (uuid) TEXT 主键 + ``org_id`` + 软删(``is_deleted``) + ``revision`` + 时间戳 TEXT
        (epoch 串, 给 LWW)。镜像同步键 = ``id`` (见 MIRROR_ENTITIES['ai_cost_analysis'])。
        纯增量、CREATE IF NOT EXISTS, 幂等可重跑。

        ★合 main 时 renumber: 本表原在分支里是 v29; 因 three-cols 批的 cloud_cost_code_overrides
        已占 v29(已合 origin/main), 合并时本表顺延为 v30(避免迁移号撞车)。"""
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS ai_cost_analysis (
                id             TEXT PRIMARY KEY,
                org_id         TEXT,
                record_id      INTEGER,
                project_id     TEXT,
                status         TEXT,
                reported_total REAL,
                rows_json      TEXT,
                advice         TEXT,
                warnings_json  TEXT,
                created_by     TEXT,
                created_at     TEXT,
                updated_at     TEXT,
                revision       INTEGER NOT NULL DEFAULT 1,
                is_deleted     INTEGER NOT NULL DEFAULT 0,
                deleted_at     TEXT,
                raw_json       TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_ai_cost_analysis_status
                ON ai_cost_analysis(org_id, status);
            CREATE INDEX IF NOT EXISTS idx_ai_cost_analysis_record
                ON ai_cost_analysis(record_id);
            """
        )

    #: 同步重做(2026-06-25): 每张镜像表加 ``content_hash`` —— 写入集中闸 ``mirror_write.gated_upsert``
    #: 写库前算业务列指纹存这里; 下次写同内容→指纹相同→**早返不写、不盖时间、不入队**(根治"重导=全新")。
    #: 这份清单必须 == ``services.sync_engine.MIRROR_ENTITIES`` 的全部镜像表;
    #: ``tests/test_gated_upsert_guard.py`` 遍历 MIRROR_ENTITIES 断言每表都有此列(漏一张构建即红)。
    _CONTENT_HASH_TABLES = (
        "cloud_project_profile",
        "cloud_project_cost_overrides",
        "cloud_cost_code_overrides",
        "cloud_project_mapping",
        "cloud_project_master",
        "cloud_vendor_master",
        "cloud_vendor_mapping",
        "cloud_cost_code_dict",
        "cloud_custom_cell_values",
        "cloud_contract_ledger",
        "cloud_contract_ledger_lines",
        "cloud_worker_master",
        "cloud_off_process_cost",
        "ai_cost_analysis",
        "cloud_permission_rules",
        "cloud_project_budget_versions",
        "cloud_project_budget_tabs",
        "cloud_budget_import_batches",
        "cloud_budget_rows",
        "cloud_cost_snapshots",
        "cloud_report_versions",
        "cloud_contract_row_overrides",
        "cloud_custom_columns",
        "cloud_user_column_preferences",
        "cloud_filter_synonyms",
        "cloud_user_project_permissions",
        "split_rows",
        "cloud_rescue_requests",
    )

    def _apply_v31(self) -> None:
        """v31 — 同步增量化重做: 27 张镜像表加 ``content_hash TEXT``(守卫式 ALTER, 幂等)。

        纯加元数据列(NULL 默认), **不动任何业务/金额列**; 财务 oracle 前后字节一致。
        集中闸 ``mirror_write.gated_upsert`` 写库前比此列, 相同则零动作(根治重盖时间章的 churn)。"""
        for table in self._CONTENT_HASH_TABLES:
            try:
                if "content_hash" not in set(self._table_columns(table)):
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN content_hash TEXT")
            except Exception:
                pass  # 表尚未建/迁移顺序 → 下次开库 _ensure_current_schema 重跑补上

    def _apply_v32(self) -> None:
        """v32 - project profile display flag and ADU exterior/roof area fields."""
        guarded = (
            ("adu_exterior_wall_area", "REAL"),
            ("adu_roof_area", "REAL"),
            ("show_in_cost_summary", "TEXT"),
        )
        existing = set(self._table_columns("cloud_project_profile"))
        if not existing:
            return
        for col, sql_type in guarded:
            if col not in existing:
                try:
                    self._conn.execute(
                        f"ALTER TABLE cloud_project_profile ADD COLUMN {col} {sql_type}"
                    )
                except Exception:
                    pass

    def _apply_v34(self) -> None:
        """v34 - display-only project/vendor number columns for master rows."""
        self._ensure_master_source_columns()

    def _apply_v35(self) -> None:
        """v35 - retire local external-cost snapshot storage."""
        self._conn.execute("DROP TABLE IF EXISTS external_cost_snapshots")

    def _apply_v36(self) -> None:
        """v36 - retire local source-row delta staging."""
        self._conn.execute("DROP TABLE IF EXISTS cloud_source_rows")

    def _apply_v37(self) -> None:
        """v37 - local bridge table matching cloud source_transactions."""
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS source_import_batches (
                source_batch_id TEXT PRIMARY KEY,
                source_key TEXT NOT NULL,
                source_kind TEXT NOT NULL DEFAULT 'source_rows',
                source_detail TEXT NOT NULL DEFAULT '',
                rows_imported INTEGER NOT NULL DEFAULT 0,
                rows_skipped INTEGER NOT NULL DEFAULT 0,
                imported_at REAL NOT NULL DEFAULT 0,
                raw_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS idx_source_import_batches_source_imported
                ON source_import_batches(source_key, imported_at DESC);

            CREATE TABLE IF NOT EXISTS source_transactions (
                source_key TEXT NOT NULL,
                record_key TEXT NOT NULL,
                flow_type TEXT NOT NULL DEFAULT '',
                request_no TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT '',
                desc_project TEXT NOT NULL DEFAULT '',
                has_attachment TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL DEFAULT '',
                attachment_count TEXT NOT NULL DEFAULT '',
                desc_reason TEXT NOT NULL DEFAULT '',
                desc_details TEXT NOT NULL DEFAULT '',
                desc_cost_code TEXT NOT NULL DEFAULT '',
                sw_cost_code TEXT NOT NULL DEFAULT '',
                payer TEXT NOT NULL DEFAULT '',
                payee TEXT NOT NULL DEFAULT '',
                amount TEXT NOT NULL DEFAULT '',
                flow_split_amount TEXT NOT NULL DEFAULT '',
                sw_split_amount TEXT NOT NULL DEFAULT '',
                d_door_numbers TEXT NOT NULL DEFAULT '',
                fg_door_numbers TEXT NOT NULL DEFAULT '',
                desc_project_addr TEXT NOT NULL DEFAULT '',
                sw_project_addr TEXT NOT NULL DEFAULT '',
                split_row_type TEXT NOT NULL DEFAULT '',
                split_basis TEXT NOT NULL DEFAULT '',
                remark TEXT NOT NULL DEFAULT '',
                source_artifact_path TEXT NOT NULL DEFAULT '',
                source_sheet TEXT NOT NULL DEFAULT '',
                source_row INTEGER,
                source_record_id TEXT NOT NULL DEFAULT '',
                imported_at REAL NOT NULL DEFAULT 0,
                updated_at REAL NOT NULL DEFAULT 0,
                raw_json TEXT NOT NULL DEFAULT '{}',
                source_batch_id TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (source_key, record_key)
            );
            CREATE INDEX IF NOT EXISTS idx_source_transactions_source_imported
                ON source_transactions(source_key, imported_at DESC);
            """
        )

    def _ensure_flow_recognition_columns(self) -> None:
        cols = set(self._table_columns("flow_transactions"))
        for name, sql_type in FLOW_RECOGNITION_COLUMNS.items():
            if name not in cols:
                self._conn.execute(f"ALTER TABLE flow_transactions ADD COLUMN {name} {sql_type}")

    def _ensure_master_source_columns(self) -> None:
        """Idempotently add the ``source`` 来源标记 column to the master tables
        (第二批 base). Runs every open like the other ``_ensure_*`` repairs so
        existing DBs gain the column without a one-shot migration. Legacy rows
        stay NULL (treated as 'import')."""
        for table, columns in MASTER_SOURCE_COLUMNS.items():
            existing = set(self._table_columns(table))
            if not existing:
                continue
            for name, sql_type in columns.items():
                if name not in existing:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}")
                    existing.add(name)
            if table == "cloud_project_master" and "project_number" in existing:
                self._conn.execute(
                    "UPDATE cloud_project_master SET project_number=project_id "
                    "WHERE project_number IS NULL"
                )
            if table == "cloud_vendor_master" and "vendor_number" in existing:
                self._conn.execute(
                    "UPDATE cloud_vendor_master SET vendor_number=vendor_id "
                    "WHERE vendor_number IS NULL"
                )

    def _table_columns(self, table_name: str) -> List[str]:
        try:
            return [row["name"] for row in self._conn.execute(f"PRAGMA table_info({table_name})")]
        except Exception:
            return []

    # ---- 同步硬化 Phase B: 存量去重迁移(一次性, MDM 黄金记录收敛) ------------------
    #: 守卫键(schema_meta): 置位后不再重跑(算法本身亦幂等, 守卫只为省事+留痕)。
    _DEDUP_GUARD = "dedup_stable_ids_v1"
    #: 幸存行这些列由迁移统一改写(身份键/审计列), 不参与「字段级 survivorship 补全」。
    _DEDUP_OVERRIDE_COLS = frozenset(
        {"id", "created_at", "updated_at", "revision", "is_deleted", "deleted_at", "org_id"}
    )

    def _dedup_target_id(self, table: str, rec: Dict[str, object]) -> str:
        """按表算一行的「确定性内容标识」(身份元组只在 schema.py 一处定义, 此处转发)。

        身份全空 → 返回 ""(调用方据此**跳过不动**, 避免多条空行撞到同一常量 id)。"""
        if table == "cloud_contract_ledger":
            return contract_stable_id(
                rec.get("project_id"),
                rec.get("contract_name"),
                rec.get("vendor_name"),
                rec.get("contract_amount"),
            )
        if table == "cloud_contract_ledger_lines":
            return contract_line_stable_id(
                rec.get("contract_id"),
                rec.get("scope_cost_code"),
                rec.get("split_amount"),
                rec.get("project_id"),
            )
        if table == "cloud_worker_master":
            return worker_stable_id(rec.get("worker_name"), rec.get("labor_trade"))
        if table == "cloud_off_process_cost":
            return off_process_stable_id(
                rec.get("project_id"),
                rec.get("cost_code"),
                rec.get("amount"),
                rec.get("pay_date"),
                rec.get("payee"),
                rec.get("cost_item"),
                rec.get("cost_desc"),
            )
        return ""

    def _dedup_enqueue(self, conn, etype: str, org_id, key, action: str) -> None:
        """把一条改动(幸存 upsert / 旧 id 墓碑 / 重指行)排进 ``sync_queue`` 待推。

        payload 只带主键(``id`` 或 override 的 ``row_id``)+ ``org_id``; push 时按键从本地
        镜像表重读权威整行(含 is_deleted)再推, 故墓碑也会被正确地以 is_deleted=1 推上云。"""
        key_field = "row_id" if etype == "contract_row_override" else "id"
        payload = json.dumps(
            {"org_id": org_id, key_field: str(key)}, ensure_ascii=False, sort_keys=True
        )
        ts = time.time()
        conn.execute(
            "INSERT INTO sync_queue(entity_type, entity_key, action, payload_json, status, "
            "attempts, created_at, updated_at) VALUES(?,?,?,?,'pending',0,?,?) "
            "ON CONFLICT(entity_type, entity_key) WHERE status='pending' "
            "DO UPDATE SET action=excluded.action, payload_json=excluded.payload_json, "
            "updated_at=excluded.updated_at, attempts=0, last_error=NULL",
            (etype, str(key), action, payload, ts, ts),
        )

    def _dedup_one_table(
        self, conn, table: str, etype: str, stats: Dict[str, object]
    ) -> Dict[str, str]:
        """把 ``table`` 的活行(is_deleted=0)按确定性标识去重收敛, 返回 ``{旧 id: 幸存 id}`` 重指图。

        每组(同 org_id+target_id): 取 LWW(updated_at 最新)内容写到 ``id=target_id`` 的幸存行
        (created_at 取组内最早, revision 取组内最大+1), 其余旧 id 打软删墓碑。幸存 + 各墓碑都入队。
        组内仅一行且 id 已等于 target → 已归一, 跳过(幂等)。身份全空(target="")→ 整行不动。"""
        cols = self._table_columns(table)
        if not cols or "id" not in cols:
            return {}
        raw = conn.execute(
            f"SELECT * FROM {table} WHERE COALESCE(is_deleted,0)=0"  # noqa: S608 — 固定表名
        ).fetchall()
        groups: Dict[tuple, List[Dict[str, object]]] = {}
        for row in raw:
            rec = {c: row[c] for c in cols}
            tid = self._dedup_target_id(table, rec)
            if not tid:
                continue  # 身份全空 → 留原 id 不动
            org = rec.get("org_id")
            groups.setdefault((str(org), tid), []).append(rec)

        id_map: Dict[str, str] = {}
        now = str(time.time())
        survivors = tombstoned = 0
        active_before = len(raw)
        for (_org, tid), grp in groups.items():
            if len(grp) == 1 and str(grp[0]["id"]) == tid:
                continue  # 已归一, 无操作
            # 幸存基线 = LWW(updated_at 最新, 平手按 revision/id 稳定排序取头)。
            ordered = sorted(
                grp,
                key=lambda r: (
                    _epoch(r.get("updated_at")),
                    int(r.get("revision") or 0),
                    str(r["id"]),
                ),
                reverse=True,
            )
            survivor = ordered[0]
            earliest = min(grp, key=lambda r: _epoch(r.get("created_at")))
            max_rev = max(int(r.get("revision") or 0) for r in grp)
            data = dict(survivor)
            # 字段级 survivorship(MDM「最完整记录存活」): 幸存某业务列若为空, 用组内其它行(按新→旧)的
            # 首个非空值补全 → 绝不因 LWW 恰好挑了较空的副本而丢掉另一副本已填的 signed_date/remark 等。
            # 身份键列(项目/合同名/供应商/金额)组内本就相同, 不受影响; 故只补全非身份的描述/日期类字段。
            for col in cols:
                if col in self._DEDUP_OVERRIDE_COLS:
                    continue
                cur = data.get(col)
                if cur is None or (isinstance(cur, str) and not cur.strip()):
                    for other in ordered[1:]:
                        v = other.get(col)
                        if v is not None and not (isinstance(v, str) and not v.strip()):
                            data[col] = v
                            break
            data["id"] = tid
            data["created_at"] = earliest.get("created_at") or survivor.get("created_at") or now
            data["updated_at"] = now
            data["revision"] = max_rev + 1
            data["is_deleted"] = 0
            if "deleted_at" in data:
                data["deleted_at"] = None
            # 幸存行整行落到 id=target_id(REPLACE: target 已存在则覆盖, 不存在则新增; 无 FK 级联)。
            conn.execute(
                f"INSERT OR REPLACE INTO {table}({', '.join(cols)}) "  # noqa: S608 — 列名来自 PRAGMA
                f"VALUES({', '.join('?' for _ in cols)})",
                tuple(data.get(c) for c in cols),
            )
            self._dedup_enqueue(conn, etype, survivor.get("org_id"), tid, "upsert")
            survivors += 1
            for r in grp:
                rid = str(r["id"])
                if rid == tid:
                    continue  # 幸存自身(若它本就是 target)不墓碑
                conn.execute(
                    f"UPDATE {table} SET is_deleted=1, deleted_at=?, updated_at=?, "  # noqa: S608
                    f"revision=revision+1 WHERE id=?",
                    (now, now, rid),
                )
                self._dedup_enqueue(conn, etype, r.get("org_id"), rid, "delete")
                id_map[rid] = tid
                tombstoned += 1
        stats[f"{table}.active_before"] = active_before
        stats[f"{table}.survivors_written"] = survivors
        stats[f"{table}.tombstoned"] = tombstoned
        # 实数 = 操作后真实活行数(幸存写到 target 是新行, 不能用 before-tombstoned 推算)。
        stats[f"{table}.active_after"] = conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE COALESCE(is_deleted,0)=0"  # noqa: S608 — 固定表名
        ).fetchone()[0]
        return id_map

    def _dedup_repoint_contract_children(
        self, conn, id_map: Dict[str, str], stats: Dict[str, object]
    ) -> None:
        """合同旧 id 收敛后, 把子表外键从旧 id 重指到幸存 id(先重指、后跑明细去重)。

        ① ``cloud_contract_ledger_lines.contract_id``(活行); ② ``cloud_contract_row_overrides``
        的 ``contract_ids_json`` 数组逐 id 改写并去重。重指行均入队待推。"""
        if not id_map:
            stats["lines_repointed"] = 0
            stats["overrides_repointed"] = 0
            return
        now = str(time.time())
        relinked = 0
        for old, new in id_map.items():
            affected = conn.execute(
                "SELECT id, org_id FROM cloud_contract_ledger_lines "
                "WHERE contract_id=? AND COALESCE(is_deleted,0)=0",
                (old,),
            ).fetchall()
            if not affected:
                continue
            conn.execute(
                "UPDATE cloud_contract_ledger_lines SET contract_id=?, updated_at=?, "
                "revision=revision+1 WHERE contract_id=? AND COALESCE(is_deleted,0)=0",
                (new, now, old),
            )
            for ln in affected:
                self._dedup_enqueue(conn, "contract_ledger_line", ln["org_id"], ln["id"], "upsert")
                relinked += 1
        stats["lines_repointed"] = relinked

        ov_repointed = 0
        try:
            ov_rows = conn.execute(
                "SELECT org_id, row_id, contract_ids_json FROM cloud_contract_row_overrides "
                "WHERE COALESCE(is_deleted,0)=0"
            ).fetchall()
        except Exception:
            ov_rows = []
        for ov in ov_rows:
            try:
                ids = [str(i) for i in (json.loads(ov["contract_ids_json"] or "[]") or [])]
            except (ValueError, TypeError):
                continue
            mapped = [id_map.get(i, i) for i in ids]
            seen: set = set()
            deduped = [x for x in mapped if not (x in seen or seen.add(x))]
            if deduped != ids:
                conn.execute(
                    "UPDATE cloud_contract_row_overrides SET contract_ids_json=?, updated_at=?, "
                    "revision=revision+1 WHERE org_id=? AND row_id=?",
                    (json.dumps(deduped), now, ov["org_id"], ov["row_id"]),
                )
                self._dedup_enqueue(
                    conn, "contract_row_override", ov["org_id"], ov["row_id"], "upsert"
                )
                ov_repointed += 1
        stats["overrides_repointed"] = ov_repointed

    def _dedup_stable_ids_once(self, *, force: bool = False) -> Dict[str, object]:
        """一次性把存量主数据收敛到「确定性内容标识」(MDM 黄金记录去重), 根治跨机重复。

        根因: 合同/明细/工人/无流程成本 的历史行主键是导入时随机 uuid → 同一逻辑记录在多台机
        各得不同 id → 同步互相当成新行 → 跨机重复(owner 实测合同台账翻倍)。Phase A 已让**新**写入
        用确定性 id; 本迁移把**存量**也归一: 每活行按内容算 target_id → 同组取 LWW 写到 id=target
        → 重指子表外键 → 旧 id 打软删墓碑 → 幸存+墓碑+重指 全部入 sync_queue。推云端后别机拉到墓碑即
        隐藏旧重复、拉到 target 行即收敛 → 全网同一份; 日后各机重导同一文件也算出同 target → 不再重复。

        - **表序 合同→(重指子表)→明细→工人→无流程**: 明细 target 依赖 contract_id, 故先把合同 id
          定下并重指, 再算明细 target。
        - **单事务**: 任一步抛错整体回滚, 守卫不置位 → 下次开库重试, 绝不留半截。
        - **幂等可重跑**: 已归一(组内一行且 id==target)跳过; 守卫 ``schema_meta`` 跑完置位。
          ``force=True`` 供 演练/测试 重跑(忽略守卫)。
        - **保守、绝不误并**: 只合「自然键(项目+供应商+合同名+金额 等)完全相同」的真重复, 不做模糊匹配。
        """
        if not force:
            guard = self._conn.execute(
                "SELECT value FROM schema_meta WHERE key=?", (self._DEDUP_GUARD,)
            ).fetchone()
            if guard is not None:
                return {"status": "skipped", "reason": "already-done"}
        # 先只读判断是否真有活儿(任一表有活行 id≠其内容 target)。无活儿(空库/新装/已归一)→ 直接置位
        # 返回, 不备份不动数据 —— 故测试/全新库零副作用、幂等重跑零开销。
        if not self._dedup_work_pending():
            self._conn.execute(
                "INSERT OR REPLACE INTO schema_meta(key, value) VALUES(?, 'done')",
                (self._DEDUP_GUARD,),
            )
            return {"status": "ok", "reason": "nothing-to-do"}
        # B1 安全网: 真正动手前先在线 backup() 一份(WAL 安全), 可一键回退。备份失败则中止迁移
        # (宁可不迁移也不在无备份下动财务数据), 留待下次开库重试。
        backup_path = self._backup_before_dedup()
        stats: Dict[str, object] = {"status": "ok", "backup": backup_path}
        with self.transaction() as conn:
            id_map = self._dedup_one_table(conn, "cloud_contract_ledger", "contract_ledger", stats)
            self._dedup_repoint_contract_children(conn, id_map, stats)
            self._dedup_one_table(
                conn, "cloud_contract_ledger_lines", "contract_ledger_line", stats
            )
            self._dedup_one_table(conn, "cloud_worker_master", "worker_master", stats)
            self._dedup_one_table(conn, "cloud_off_process_cost", "off_process_cost", stats)
            conn.execute(
                "INSERT OR REPLACE INTO schema_meta(key, value) VALUES(?, 'done')",
                (self._DEDUP_GUARD,),
            )
        if backup_path:
            try:
                print(f"[sync] 存量去重前已备份数据库: {backup_path}")
            except Exception:
                pass
        return stats

    def _dedup_work_pending(self) -> bool:
        """只读快检: 四表里是否存在「活行 id ≠ 其内容 target」(即需归一/去重的行)。

        命中即返回(不全表扫完)。全 False = 空库/全新装/已归一 → 迁移无需动手、不必备份。"""
        for table in (
            "cloud_contract_ledger",
            "cloud_contract_ledger_lines",
            "cloud_worker_master",
            "cloud_off_process_cost",
        ):
            cols = self._table_columns(table)
            if not cols or "id" not in cols:
                continue
            for row in self._conn.execute(
                f"SELECT * FROM {table} WHERE COALESCE(is_deleted,0)=0"  # noqa: S608 — 固定表名
            ):
                rec = {c: row[c] for c in cols}
                tid = self._dedup_target_id(table, rec)
                if tid and str(rec["id"]) != tid:
                    return True
        return False

    def _backup_before_dedup(self) -> Optional[str]:
        """去重前用 SQLite 在线 ``backup()`` API(WAL 安全, 非裸 copy)备份到带时间戳的 .bak 文件。

        返回备份路径(``:memory:``/无路径库 → None, 跳过)。已存在本轮 .bak 则不重复备份(失败重试场景)。
        备份抛错 → 向上传播中止迁移(无备份不动财务数据)。回退: 关 app, 用该 .bak 覆盖回 costflow.db。"""
        if not self.path or self.path == ":memory:":
            return None
        existing = glob.glob(f"{self.path}.bak_before_dedup_*")
        if existing:
            return existing[0]  # 上次迁移已备份(可能事务回滚重试中), 不再重复占盘
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = f"{self.path}.bak_before_dedup_{ts}"
        dst = sqlite3.connect(dest)
        try:
            with dst:
                self._conn.backup(dst)
        finally:
            dst.close()
        return dest


# ---------------------------------------------------------------------------
# DAO helpers
# ---------------------------------------------------------------------------


@dataclass
class CellOverride:
    record_id: int
    column: str
    value: str
    source: str
    updated_at: float
    is_user_modified: bool


class CellStateDAO:
    """Cell-level override storage with the user > cloud > refresh resolution."""

    def __init__(self, db: Database):
        self.db = db

    def upsert(
        self,
        record_id: int,
        column: str,
        value: str,
        source: str = "user",
    ) -> None:
        is_user = 1 if source == "user" else 0
        # Don't downgrade a user-modified cell with a refresh-source write.
        if source != "user":
            existing = self.db.fetchone(
                "SELECT is_user_modified FROM cell_state WHERE record_id=? AND column=?",
                (record_id, column),
            )
            if existing and existing["is_user_modified"]:
                return
        ts = time.time()
        if is_user:
            # ★审计 H2 修(2026-06-26): cell_state 走 Lane A 时间戳差量推送(cloud.py push_local_changes
            # `WHERE updated_at > last_push`)。本机系统钟回拨(NTP 步退/手改时间/VM 恢复)后, time.time() 可能
            # **小于**已推水位线 last_push → 这条真实编辑永远选不到 → 永不上推、别机永远收不到(数据遗漏)。
            # 全局单调钳制: 用户写的 updated_at 至少比 cell_state 现有最大值大一点 → 严格递增、永远 > 任何
            # 历史水位线, 与本机钟回拨彻底解耦。云端 cf_stamp_server_time 落地时会重盖, 不影响跨机 LWW 排序。
            row = self.db.fetchone("SELECT COALESCE(MAX(updated_at), 0) AS m FROM cell_state")
            floor = (float(row["m"]) if row and row["m"] is not None else 0.0) + 0.001
            if ts < floor:
                ts = floor
        self.db.execute(
            """
            INSERT INTO cell_state(
                record_id, column, value, source, updated_at, is_user_modified, sync_dirty
            )
            VALUES(?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(record_id, column) DO UPDATE SET
                value=excluded.value,
                source=excluded.source,
                updated_at=excluded.updated_at,
                is_user_modified=excluded.is_user_modified,
                sync_dirty=excluded.sync_dirty
            """,
            (record_id, column, value, source, ts, is_user, 1 if is_user else 0),
        )

    def all_overrides(self) -> Dict[Tuple[int, str], CellOverride]:
        out: Dict[Tuple[int, str], CellOverride] = {}
        for row in self.db.fetchall("SELECT * FROM cell_state"):
            out[(row["record_id"], row["column"])] = CellOverride(
                record_id=row["record_id"],
                column=row["column"],
                value=row["value"] or "",
                source=row["source"],
                updated_at=row["updated_at"],
                is_user_modified=bool(row["is_user_modified"]),
            )
        return out

    def is_user_modified(self, record_id: int, column: str) -> bool:
        row = self.db.fetchone(
            "SELECT is_user_modified FROM cell_state WHERE record_id=? AND column=?",
            (record_id, column),
        )
        return bool(row and row["is_user_modified"])


class AdjustmentLogDAO:
    """Append-only edit log with final-effective summaries for grid display."""

    def __init__(self, db: Database):
        self.db = db

    def append(
        self,
        *,
        record_id: int,
        row_id: str,
        column_key: str,
        original_value: str,
        old_value: str,
        new_value: str,
        user_name: str,
        action: str = "cell",
    ) -> None:
        existing = self.db.fetchone(
            """
            SELECT original_value FROM adjustment_log
            WHERE row_id=? AND column_key=?
            ORDER BY id ASC LIMIT 1
            """,
            (row_id or str(record_id), column_key),
        )
        if existing:
            original_value = existing["original_value"] or ""
        now = time.time()
        bj = datetime.utcfromtimestamp(now) + timedelta(hours=8)
        self.db.execute(
            """
            INSERT INTO adjustment_log(
                record_id, row_id, column_key, original_value, old_value,
                new_value, user_name, adjusted_at, adjusted_date, action
            ) VALUES(?,?,?,?,?,?,?,?,?,?)
            """,
            (
                int(record_id),
                row_id or str(record_id),
                column_key,
                str(original_value or ""),
                str(old_value or ""),
                str(new_value or ""),
                user_name or "",
                now,
                bj.strftime("%Y/%m/%d"),
                action or "cell",
            ),
        )

    def effective_by_row(self) -> Dict[str, str]:
        rows = self.db.fetchall("SELECT * FROM adjustment_log ORDER BY id ASC")
        effective: Dict[Tuple[str, str], sqlite3.Row] = {}
        for row in rows:
            key = (row["row_id"] or str(row["record_id"]), row["column_key"])
            if self._norm(row["new_value"]) == self._norm(row["original_value"]):
                effective.pop(key, None)
            else:
                effective[key] = row
        by_row: Dict[str, List[str]] = {}
        for (row_id, _column), row in effective.items():
            by_row.setdefault(row_id, []).append(self._format_row(row))
        return {row_id: "；".join(parts) for row_id, parts in by_row.items()}

    def for_cell(self, record_id: int, column_key: str) -> List[sqlite3.Row]:
        """All edit-history rows for one cell (record_id + column), oldest first.
        Backs the 单元格历史右键查看 feature."""
        return self.db.fetchall(
            "SELECT * FROM adjustment_log WHERE record_id=? AND column_key=? "
            "ORDER BY adjusted_at ASC, id ASC",
            (record_id, column_key),
        )

    @staticmethod
    def _norm(value) -> str:
        return str(value or "").strip()

    @staticmethod
    def _format_row(row: sqlite3.Row) -> str:
        user = row["user_name"] or "未知用户"
        date = row["adjusted_date"] or ""
        column = row["column_key"] or ""
        if row["action"] == "insert_split":
            return f"{user}于{date}插入拆分行"
        return (
            f"{user}于{date}修改{column}：{row['original_value'] or ''} → {row['new_value'] or ''}"
        )


class SplitRowDAO:
    def __init__(self, db: Database):
        self.db = db

    def replace_for_record(self, record_id: int, rows: List[Dict]) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                "DELETE FROM split_rows WHERE record_id=? AND is_user_modified=0", (record_id,)
            )
            for r in rows:
                # v28 同步: 总带 org_id='local' + is_deleted=0; 同步键=row_id, 无需 sync_uid。
                conn.execute(
                    """
                    INSERT OR REPLACE INTO split_rows(
                        row_id, record_id, parent_row_id, level, sort_order,
                        project_name, cost_code, split_amount, split_basis,
                        warning_flags, is_user_modified, updated_at,
                        recognized_project_id, recognized_project_state, recognized_project_name,
                        recognized_cost_code, recognized_cost_code_state, recognized_cost_code_desc,
                        org_id, is_deleted
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        r["row_id"],
                        record_id,
                        r.get("parent_row_id"),
                        r["level"],
                        r["sort_order"],
                        r.get("project_name"),
                        r.get("cost_code"),
                        r.get("split_amount"),
                        r.get("split_basis"),
                        json.dumps(r.get("warning_flags") or []),
                        1 if r.get("is_user_modified") else 0,
                        time.time(),
                        r.get("recognized_project_id") or "",
                        r.get("recognized_project_state") or "",
                        r.get("recognized_project_name") or "",
                        r.get("recognized_cost_code") or "",
                        r.get("recognized_cost_code_state") or "",
                        r.get("recognized_cost_code_desc") or "",
                        "local",
                        0,
                    ),
                )

    def upsert_one(self, row: Dict) -> None:
        # v28 同步: 总带 org_id='local' + is_deleted=0(写回=未删态; tombstone 由删除流程独立 UPDATE 打,
        # 不经此路径)。同步键=row_id, 无需 sync_uid。
        self.db.execute(
            """
            INSERT OR REPLACE INTO split_rows(
                row_id, record_id, parent_row_id, level, sort_order,
                project_name, cost_code, split_amount, split_basis,
                warning_flags, is_user_modified, updated_at,
                recognized_project_id, recognized_project_state, recognized_project_name,
                recognized_cost_code, recognized_cost_code_state, recognized_cost_code_desc,
                org_id, is_deleted
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                row["row_id"],
                row["record_id"],
                row.get("parent_row_id"),
                row["level"],
                row["sort_order"],
                row.get("project_name"),
                row.get("cost_code"),
                row.get("split_amount"),
                row.get("split_basis"),
                json.dumps(row.get("warning_flags") or []),
                1 if row.get("is_user_modified") else 0,
                time.time(),
                row.get("recognized_project_id") or "",
                row.get("recognized_project_state") or "",
                row.get("recognized_project_name") or "",
                row.get("recognized_cost_code") or "",
                row.get("recognized_cost_code_state") or "",
                row.get("recognized_cost_code_desc") or "",
                "local",
                0,
            ),
        )

    def delete(self, row_id: str) -> None:
        self.db.execute(
            "DELETE FROM split_rows WHERE row_id=? OR parent_row_id=?", (row_id, row_id)
        )

    def for_record(self, record_id: int) -> List[sqlite3.Row]:
        # v28: 软删 tombstone(is_deleted=1)不进引擎/视图(它只为把删除同步到别机而保留)。
        return self.db.fetchall(
            "SELECT * FROM split_rows WHERE record_id=? AND COALESCE(is_deleted,0)=0 ORDER BY sort_order",
            (record_id,),
        )

    def all_rows(self) -> List[sqlite3.Row]:
        # v28: hydrate/读取一律排除软删 tombstone(is_deleted=1)。
        # 卡顿根治: 4.3 万行的水合大读走只读连接, 不被写锁卡(纯批量读, 无读后写)。
        return self.db.fetchall_ro(
            "SELECT * FROM split_rows WHERE COALESCE(is_deleted,0)=0 ORDER BY record_id, sort_order"
        )


class DownloadsIndexDAO:
    def __init__(self, db: Database):
        self.db = db

    def mark_downloaded(self, record_id: int, link_hash: str, file_path: str) -> None:
        self.db.execute(
            """
            INSERT OR REPLACE INTO downloads_index(record_id, link_hash, file_path, downloaded_at)
            VALUES(?,?,?,?)
            """,
            (record_id, link_hash, file_path, time.time()),
        )

    def is_downloaded(self, record_id: int, link_hash: str) -> Optional[str]:
        row = self.db.fetchone(
            "SELECT file_path FROM downloads_index WHERE record_id=? AND link_hash=?",
            (record_id, link_hash),
        )
        return row["file_path"] if row else None

    def first_existing_path(self, record_id: int) -> Optional[str]:
        """该 record 任一**已下载且仍存在**的附件路径(F-M4 本地核对取附件; 最近下载优先)。"""
        for row in self.db.fetchall(
            "SELECT file_path FROM downloads_index WHERE record_id=? ORDER BY downloaded_at DESC",
            (int(record_id),),
        ):
            p = row["file_path"]
            if p and os.path.isfile(p):
                return p
        return None

    def clear_record(self, record_id: int) -> None:
        self.db.execute("DELETE FROM downloads_index WHERE record_id=?", (record_id,))




class SettingsDAO:
    def __init__(self, db: Database):
        self.db = db

    def get(self, key: str, default: Optional[str] = None) -> Optional[str]:
        if self.db.cloud_authority_guard_active:
            return self.db.cloud_authority_setting_value(key, default)
        # 卡顿根治: 走只读连接, 不被写锁卡(心跳/同步每轮都读 settings)。set 是 autocommit,
        # 故 RO 读总能看到最新提交值, 无读后写滞后。
        row = self.db.fetchone_ro("SELECT value FROM settings WHERE key=?", (key,))
        return row["value"] if row else default

    def set(self, key: str, value: str) -> None:
        self.db.assert_cloud_authority_setting_allowed(key, write=True)
        self.db.execute(
            "INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)",
            (key, value),
        )


class DataSourceMetaDAO:
    def __init__(self, db: Database):
        self.db = db

    def set(
        self,
        source_key: str,
        *,
        status: str,
        detail: str = "",
        excel_path: str = "",
        updated_at: Optional[float] = None,
    ) -> None:
        self.db.execute(
            """
            INSERT OR REPLACE INTO data_source_meta(
                source_key, updated_at, status, detail, excel_path
            ) VALUES(?,?,?,?,?)
            """,
            (source_key, updated_at or time.time(), status, detail, excel_path),
        )

    def get(self, source_key: str) -> Optional[Dict[str, object]]:
        row = self.db.fetchone(
            "SELECT * FROM data_source_meta WHERE source_key=?",
            (source_key,),
        )
        if not row:
            return None
        return {
            "source_key": row["source_key"],
            "updated_at": float(row["updated_at"]),
            "status": row["status"],
            "detail": row["detail"] or "",
            "excel_path": row["excel_path"] or "",
        }

    def all(self) -> Dict[str, Dict[str, object]]:
        return {
            row["source_key"]: {
                "source_key": row["source_key"],
                "updated_at": float(row["updated_at"]),
                "status": row["status"],
                "detail": row["detail"] or "",
                "excel_path": row["excel_path"] or "",
            }
            for row in self.db.fetchall("SELECT * FROM data_source_meta")
        }


class FlowTransactionDAO:
    """Canonical online Speed/Payment/Ramp transaction rows."""

    COLUMNS = (
        "record_key",
        "source_key",
        "flow_type",
        "request_no",
        "status",
        "desc_project",
        "has_attachment",
        "url",
        "attachment_count",
        "desc_reason",
        "desc_details",
        "desc_cost_code",
        "sw_cost_code",
        "payer",
        "payee",
        "amount",
        "flow_split_amount",
        "sw_split_amount",
        "d_door_numbers",
        "fg_door_numbers",
        "desc_project_addr",
        "sw_project_addr",
        "split_row_type",
        "split_basis",
        "remark",
        "source_artifact_path",
        "source_sheet",
        "source_row",
        "source_record_id",
        "imported_at",
        "updated_at",
        "raw_json",
    )
    PROJECT_RECOGNITION_COLUMNS = (
        "recognized_project_id",
        "recognized_project_name",
        "recognized_project_state",
        "recognized_project_method",
        "recognized_project_score",
    )
    VENDOR_RECOGNITION_COLUMNS = (
        "recognized_vendor_id",
        "recognized_vendor_name",
        "recognized_vendor_state",
        "recognized_vendor_method",
        "recognized_vendor_score",
    )

    def __init__(self, db: Database):
        self.db = db

    def _cloud_source_cache_disabled(self) -> bool:
        raw = str(os.environ.get("COSTFLOW_BUSINESS_API_READ_MODELS", "") or "").strip()
        if raw:
            return raw not in {"0", "false", "False", "no", "No"}
        try:
            stored = str(SettingsDAO(self.db).get("cloud.business_api_read_models", "0") or "0").strip()
            return stored not in {"", "0", "false", "False", "no", "No"}
        except Exception:
            return False

    def record_keys_for_source(self, source_key: str) -> "set[str]":
        """该数据源现有的全部 record_key 集合(R13: replace 前取一次, 与导入行 diff 出"新增")。"""
        if self._cloud_source_cache_disabled():
            return set()
        return {
            str(r["record_key"])
            for r in self.db.fetchall(
                "SELECT record_key FROM flow_transactions WHERE source_key=?", (source_key,)
            )
        }

    def identity_rows_for_source(self, source_key: str) -> List[Dict[str, object]]:
        """该源现有流程的**重导诊断相关字段**(replace_source **之前**取一次, 一份快照供 R1+R2)。

        R1 身份迁移(align_identities)用 record_key + 收付款/项目/原因/详情/金额; R2 冲突分诊
        (diagnose_conflicts)另用 status + 成本码/项目地址 比对源改。只取这些不拉大 blob。"""
        if self._cloud_source_cache_disabled():
            return []
        cols = (
            "record_key",
            "payee",
            "payer",
            "desc_project",
            "desc_reason",
            "desc_details",
            "amount",
            "status",
            "sw_cost_code",
            "desc_cost_code",
            "sw_project_addr",
            "desc_project_addr",
        )
        return [
            {k: r[k] for k in cols}
            for r in self.db.fetchall(
                f"SELECT {','.join(cols)} FROM flow_transactions WHERE source_key=?", (source_key,)
            )
        ]

    def all_rows(self) -> List[Dict[str, object]]:
        if self._cloud_source_cache_disabled():
            return []
        rows = self.db.fetchall(
            """
            SELECT * FROM flow_transactions
            ORDER BY imported_at ASC, source_key ASC, source_row ASC, record_key ASC
            """
        )
        if not _FAST_ALL_ROWS_ZIP or not rows:
            return [{key: row[key] for key in row.keys()} for row in rows]
        # 修#14: 列名取一次, 各行按位置 zip 打包(等价: 单表 SELECT* 无重名列)。
        keys = rows[0].keys()
        return [dict(zip(keys, row)) for row in rows]

    def count(self) -> int:
        if self._cloud_source_cache_disabled():
            return 0
        row = self.db.fetchone("SELECT COUNT(*) AS n FROM flow_transactions")
        return int(row["n"] if row else 0)

    def update_recognition_cache(
        self,
        record_key: str,
        *,
        project_id: Optional[str] = None,
        project_name: Optional[str] = None,
        project_state: Optional[str] = None,
        project_method: Optional[str] = None,
        project_score: Optional[float] = None,
        vendor_id: Optional[str] = None,
        vendor_name: Optional[str] = None,
        vendor_state: Optional[str] = None,
        vendor_method: Optional[str] = None,
        vendor_score: Optional[float] = None,
    ) -> None:
        if self._cloud_source_cache_disabled():
            return
        self.db.execute(
            """
            UPDATE flow_transactions SET
                recognized_project_id=?,
                recognized_project_name=?,
                recognized_project_state=?,
                recognized_project_method=?,
                recognized_project_score=?,
                recognized_vendor_id=?,
                recognized_vendor_name=?,
                recognized_vendor_state=?,
                recognized_vendor_method=?,
                recognized_vendor_score=?,
                updated_at=?
            WHERE record_key=? AND (
                recognized_project_id IS NOT ?
                OR recognized_project_name IS NOT ?
                OR recognized_project_state IS NOT ?
                OR recognized_project_method IS NOT ?
                OR recognized_vendor_id IS NOT ?
                OR recognized_vendor_name IS NOT ?
                OR recognized_vendor_state IS NOT ?
                OR recognized_vendor_method IS NOT ?
            )
            """,
            (
                project_id,
                project_name,
                project_state,
                project_method,
                project_score,
                vendor_id,
                vendor_name,
                vendor_state,
                vendor_method,
                vendor_score,
                time.time(),
                record_key,
                # 卡顿根治: 识别结果没变 → 上面 WHERE 判同为假 → 0 行受影响 → updated_at 不churn。
                project_id,
                project_name,
                project_state,
                project_method,
                vendor_id,
                vendor_name,
                vendor_state,
                vendor_method,
            ),
        )

    def update_project_recognition(
        self,
        record_key: str,
        *,
        project_id: str,
        project_name: str,
        state: str,
        method: str,
        score: float,
    ) -> None:
        if self._cloud_source_cache_disabled():
            return
        # 卡顿根治(2026-06-23 真凶): 识别在每次加载/同步都确定性重算并写回, 原先无条件 bump
        # updated_at=now → 全部 3 万行 updated_at 每轮被刷新 → 同步廉价签名/指纹churn → 凭空"导入"
        # 死循环。改为**只在识别结果真变了才写 + bump**(WHERE 加「任一识别字段不同」), 结果没变 =
        # 0 行受影响 = updated_at 不动 = 不churn。score 是派生小数, 不参与判同(免浮点微差误判)。
        self.db.execute(
            """
            UPDATE flow_transactions SET
                recognized_project_id=?,
                recognized_project_name=?,
                recognized_project_state=?,
                recognized_project_method=?,
                recognized_project_score=?,
                updated_at=?
            WHERE record_key=? AND (
                recognized_project_id IS NOT ?
                OR recognized_project_name IS NOT ?
                OR recognized_project_state IS NOT ?
                OR recognized_project_method IS NOT ?
            )
            """,
            (
                project_id,
                project_name,
                state,
                method,
                score,
                time.time(),
                record_key,
                project_id,
                project_name,
                state,
                method,
            ),
        )

    def update_vendor_recognition(
        self,
        record_key: str,
        *,
        vendor_id: str,
        vendor_name: str,
        state: str,
        method: str,
        score: float,
    ) -> None:
        if self._cloud_source_cache_disabled():
            return
        # 卡顿根治(同 update_project_recognition): 只在供应商识别真变了才写 + bump updated_at,
        # 结果没变 = 0 行受影响 = 不churn updated_at = 不触发凭空"导入"。
        self.db.execute(
            """
            UPDATE flow_transactions SET
                recognized_vendor_id=?,
                recognized_vendor_name=?,
                recognized_vendor_state=?,
                recognized_vendor_method=?,
                recognized_vendor_score=?,
                updated_at=?
            WHERE record_key=? AND (
                recognized_vendor_id IS NOT ?
                OR recognized_vendor_name IS NOT ?
                OR recognized_vendor_state IS NOT ?
                OR recognized_vendor_method IS NOT ?
            )
            """,
            (
                vendor_id,
                vendor_name,
                state,
                method,
                score,
                time.time(),
                record_key,
                vendor_id,
                vendor_name,
                state,
                method,
            ),
        )

    @staticmethod
    def _coerce_value(name: str, value: object) -> object:
        if name in {"source_row"}:
            try:
                return int(value or 0)
            except (TypeError, ValueError):
                return 0
        if name in {"imported_at", "updated_at"}:
            try:
                return float(value or time.time())
            except (TypeError, ValueError):
                return time.time()
        return "" if value is None else str(value)


class MasterDataMirrorDAO:
    """Local mirror writes for Project/Vendor master data."""

    def __init__(self, db: Database):
        self.db = db

    def replace_projects(
        self,
        org_id: str,
        projects: Iterable[object],
        *,
        source_file_hash: str = "",
        import_batch_id: str = "",
    ) -> int:
        now = str(time.time())
        rows = list(projects)
        # 编号解耦后: 业务实体由 project_name 维持, project_id 只是隐藏 UID。replace 不再按导入编号
        # delete+reinsert; 同名项目优先复用既有 UID, 只更新展示编号/主数据字段。
        from .services import mirror_write

        staged: list = []
        for project in rows:
            incoming_id = str(getattr(project, "project_id", "") or "").strip()
            project_number = str(getattr(project, "project_number", "") or incoming_id).strip()
            project_name = str(getattr(project, "name", "") or "").strip()
            if not incoming_id and not project_name:
                continue
            staged.append(
                {
                    "incoming_id": incoming_id,
                    "project_number": project_number,
                    "project_name": project_name,
                    "door_number": getattr(project, "door_number", ""),
                    "is_parent": bool(getattr(project, "is_parent", True)),
                    "parent_id": getattr(project, "parent_id", None),
                }
            )
        with self.db.transaction() as conn:
            existing_rows = conn.execute(
                """
                SELECT project_id, project_number, project_name, created_at, updated_at, revision,
                       raw_json, COALESCE(is_deleted,0) AS is_deleted
                FROM cloud_project_master
                WHERE org_id=?
                """,
                (org_id,),
            ).fetchall()
            old_rev = {str(r["project_id"]): int(r["revision"] or 0) for r in existing_rows}
            old_created_at = {str(r["project_id"]): str(r["created_at"] or now) for r in existing_rows}
            old_active = {
                str(r["project_id"])
                for r in existing_rows
                if int(r["is_deleted"] or 0) == 0
            }
            existing_by_id = {str(r["project_id"]): r for r in existing_rows}
            existing_name_groups: dict[str, list[sqlite3.Row]] = {}
            for row in existing_rows:
                key = _normalize_master_name(row["project_name"])
                if not key:
                    continue
                existing_name_groups.setdefault(key, []).append(row)
            existing_by_name: dict[str, sqlite3.Row] = {}
            for key, matches in existing_name_groups.items():
                if len(matches) > 1:
                    raise ValueError(f"project_name_ambiguous:{key}")
                existing_by_name[key] = matches[0]

            prepared: list = []  # [(pid, project_number, project_name, raw_json)]
            seen_targets: set = set()
            seen_names: set = set()
            for item in staged:
                name_key = _normalize_master_name(item["project_name"])
                if name_key in seen_names:
                    raise ValueError(f"project_name_duplicate_in_import:{name_key}")
                seen_names.add(name_key)
                matched = existing_by_name.get(name_key) if name_key else None
                target_id = str(matched["project_id"]).strip() if matched is not None else ""
                if not target_id and item["incoming_id"] in existing_by_id:
                    target_id = item["incoming_id"]
                if not target_id:
                    # Non-empty IDs at this DAO boundary are already typed UIDs.
                    # External workbooks are stripped to project_number by the
                    # loader before they reach this method.
                    target_id = item["incoming_id"] or f"project-{uuid.uuid4().hex}"
                if target_id in seen_targets:
                    raise ValueError(f"project_name_duplicate_in_import:{name_key}")
                seen_targets.add(target_id)
                raw: dict[str, Any] = {}
                matched_row = existing_by_id.get(target_id)
                if matched_row is not None:
                    try:
                        decoded = json.loads(matched_row["raw_json"] or "{}")
                        if isinstance(decoded, dict):
                            raw.update(decoded)
                    except (TypeError, ValueError):
                        pass
                project_number = item["project_number"] or (
                    str(matched["project_number"] or "").strip()
                    if matched is not None
                    else ""
                )
                raw.update({
                    "project_id": target_id,
                    "project_number": project_number,
                    "project_name": item["project_name"],
                    "door_number": item["door_number"],
                })
                if item["parent_id"] is not None:
                    raw["parent_id"] = str(item["parent_id"] or "").strip()
                prepared.append(
                    (
                        target_id,
                        project_number,
                        item["project_name"],
                        json.dumps(raw, ensure_ascii=False, sort_keys=True),
                    )
                )
            incoming = {
                pid: {"project_number": pnum, "project_name": pn, "raw_json": rj}
                for pid, pnum, pn, rj in prepared
            }
            # 整批没变(键集相同 + 每行 project_name/raw_json 相同)→ 跳过(import_batch_id/source_file_hash
            # 是导入凭证、每次都变, 故意不纳入比较, 否则同份 Excel 重导也被判"变了"而白白重盖几百行)。
            if mirror_write.bulk_set_unchanged(
                conn,
                "cloud_project_master",
                org_id,
                "project_id",
                incoming,
                ("project_number", "project_name", "raw_json"),
            ):
                return len(rows)
            new_ids: set = set()
            for pid, project_number, project_name, raw_json in prepared:
                new_ids.add(pid)
                conn.execute(
                    """
                    INSERT INTO cloud_project_master(
                        org_id, project_id, project_number, project_name, raw_json,
                        source_file_hash, import_batch_id, created_at, updated_at,
                        revision, is_deleted, deleted_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,0,NULL)
                    ON CONFLICT(org_id, project_id) DO UPDATE SET
                        project_number=excluded.project_number,
                        project_name=excluded.project_name,
                        raw_json=excluded.raw_json,
                        source_file_hash=excluded.source_file_hash,
                        import_batch_id=excluded.import_batch_id,
                        updated_at=excluded.updated_at,
                        revision=excluded.revision,
                        is_deleted=0,
                        deleted_at=NULL
                    """,
                    (
                        org_id,
                        pid,
                        project_number,
                        project_name,
                        raw_json,
                        source_file_hash,
                        import_batch_id,
                        old_created_at.get(pid, now),
                        now,
                        old_rev.get(pid, 0) + 1,
                    ),
                )
            for pid in old_active - new_ids:  # 本次移除 → 软删 tombstone
                conn.execute(
                    """
                    UPDATE cloud_project_master
                    SET is_deleted=1, deleted_at=?, updated_at=?, revision=?
                    WHERE org_id=? AND project_id=?
                    """,
                    (now, now, old_rev.get(pid, 0) + 1, org_id, pid),
                )
        return len(rows)

    def replace_vendors(
        self,
        org_id: str,
        vendors: Iterable[object],
        *,
        source_file_hash: str = "",
    ) -> int:
        now = str(time.time())
        rows = list(vendors)
        # 编号解耦后: vendor_name 是业务身份, vendor_id 只是隐藏 UID。replace 保持同名供应商 UID
        # 稳定, 供应商编号变化只更新展示字段。
        from .services import mirror_write

        staged: list = []
        for vendor in rows:
            vendor_id = str(getattr(vendor, "vendor_id", "") or "").strip()
            vendor_number = str(getattr(vendor, "vendor_number", "") or vendor_id).strip()
            vendor_name = str(getattr(vendor, "name", "") or "").strip()
            normalized = _normalize_master_name(vendor_name)
            if not vendor_id and not normalized:
                continue
            staged.append(
                {
                    "incoming_id": vendor_id,
                    "vendor_number": vendor_number,
                    "vendor_name": vendor_name,
                    "normalized_vendor_name": normalized,
                }
            )
        with self.db.transaction() as conn:
            existing_rows = conn.execute(
                """
                SELECT vendor_id, vendor_name, normalized_vendor_name, created_at, updated_at,
                       revision, COALESCE(is_deleted,0) AS is_deleted
                FROM cloud_vendor_master
                WHERE org_id=?
                """,
                (org_id,),
            ).fetchall()
            old_rev = {str(r["vendor_id"]): int(r["revision"] or 0) for r in existing_rows}
            old_created_at = {str(r["vendor_id"]): str(r["created_at"] or now) for r in existing_rows}
            old_active = {
                str(r["vendor_id"])
                for r in existing_rows
                if int(r["is_deleted"] or 0) == 0
            }
            existing_by_id = {str(r["vendor_id"]): r for r in existing_rows}
            existing_by_name: Dict[str, sqlite3.Row] = {}
            for row in existing_rows:
                key = _normalize_master_name(row["vendor_name"])
                if not key:
                    key = str(row["normalized_vendor_name"] or "").strip()
                if not key:
                    continue
                current = existing_by_name.get(key)
                if current is None:
                    existing_by_name[key] = row
                    continue
                current_deleted = int(current["is_deleted"] or 0)
                row_deleted = int(row["is_deleted"] or 0)
                if row_deleted < current_deleted or (
                    row_deleted == current_deleted
                    and int(row["revision"] or 0) > int(current["revision"] or 0)
                ):
                    existing_by_name[key] = row

            prepared: list = []  # [(vendor_id, vendor_number, vendor_name, normalized, raw_json)]
            seen_targets: set = set()
            for item in staged:
                matched = (
                    existing_by_name.get(item["normalized_vendor_name"])
                    if item["normalized_vendor_name"]
                    else None
                )
                target_id = (
                    str(matched["vendor_id"])
                    if matched is not None
                    else item["incoming_id"]
                    if item["incoming_id"] in existing_by_id
                    else item["incoming_id"] or item["normalized_vendor_name"]
                ).strip()
                if not target_id or target_id in seen_targets:
                    continue
                seen_targets.add(target_id)
                raw = {
                    "vendor_id": target_id,
                    "vendor_number": item["vendor_number"],
                    "vendor_name": item["vendor_name"],
                    "normalized_vendor_name": item["normalized_vendor_name"],
                }
                prepared.append(
                    (
                        target_id,
                        item["vendor_number"],
                        item["vendor_name"],
                        item["normalized_vendor_name"],
                        json.dumps(raw, ensure_ascii=False, sort_keys=True),
                    )
                )
            incoming = {
                vkey: {
                    "vendor_number": vnum,
                    "vendor_name": vn,
                    "normalized_vendor_name": nm,
                    "raw_json": rj,
                }
                for vkey, vnum, vn, nm, rj in prepared
            }
            if mirror_write.bulk_set_unchanged(
                conn,
                "cloud_vendor_master",
                org_id,
                "vendor_id",
                incoming,
                ("vendor_number", "vendor_name", "normalized_vendor_name", "raw_json"),
            ):
                return len(rows)
            new_ids: set = set()
            for vkey, vendor_number, vendor_name, normalized, raw_json in prepared:
                new_ids.add(vkey)
                conn.execute(
                    """
                    INSERT INTO cloud_vendor_master(
                        org_id, vendor_id, vendor_number, vendor_name, normalized_vendor_name,
                        raw_json, source_file_hash, created_at, updated_at,
                        revision, is_deleted, deleted_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,0,NULL)
                    ON CONFLICT(org_id, vendor_id) DO UPDATE SET
                        vendor_number=excluded.vendor_number,
                        vendor_name=excluded.vendor_name,
                        normalized_vendor_name=excluded.normalized_vendor_name,
                        raw_json=excluded.raw_json,
                        source_file_hash=excluded.source_file_hash,
                        updated_at=excluded.updated_at,
                        revision=excluded.revision,
                        is_deleted=0,
                        deleted_at=NULL
                    """,
                    (
                        org_id,
                        vkey,
                        vendor_number,
                        vendor_name,
                        normalized,
                        raw_json,
                        source_file_hash,
                        old_created_at.get(vkey, now),
                        now,
                        old_rev.get(vkey, 0) + 1,
                    ),
                )
            for vkey in old_active - new_ids:  # 本次移除 → 软删 tombstone
                conn.execute(
                    """
                    UPDATE cloud_vendor_master
                    SET is_deleted=1, deleted_at=?, updated_at=?, revision=?
                    WHERE org_id=? AND vendor_id=?
                    """,
                    (now, now, old_rev.get(vkey, 0) + 1, org_id, vkey),
                )
        return len(rows)

    def project_count(self, org_id: str) -> int:
        row = self.db.fetchone(
            "SELECT COUNT(*) AS n FROM cloud_project_master WHERE org_id=? AND COALESCE(is_deleted,0)=0",
            (org_id,),
        )
        return int(row["n"] if row else 0)

    def vendor_count(self, org_id: str) -> int:
        row = self.db.fetchone(
            "SELECT COUNT(*) AS n FROM cloud_vendor_master WHERE org_id=? AND COALESCE(is_deleted,0)=0",
            (org_id,),
        )
        return int(row["n"] if row else 0)

    # ---- editable master-data CRUD (Step 0b 管理界面) -----------------------
    # The DB is the source of truth; the management UI edits these tables. Every
    # write bumps updated_at + revision (for the later sync feature) and clears
    # the soft-delete flag. Deletes are SOFT (is_deleted=1) so a row never
    # silently vanishes and edits remain auditable/syncable.

    def list_projects(self, org_id: str, *, include_deleted: bool = False) -> List[sqlite3.Row]:
        sql = (
            "SELECT project_id, project_number, project_name, raw_json, source, revision, "
            "updated_at, is_deleted "
            "FROM cloud_project_master WHERE org_id=?"
        )
        if not include_deleted:
            sql += " AND COALESCE(is_deleted,0)=0"
        sql += " ORDER BY COALESCE(project_number, project_id), project_name"
        return self.db.fetchall(sql, (org_id,))

    def upsert_project(
        self,
        org_id: str,
        project_id: str,
        project_name: str,
        parent_id=None,
        *,
        project_number: Optional[str] = None,
        source: str = "manual",
    ) -> str:
        # source: 'manual'(默认,管理界面手动新增/修改) 或 'import'(从 Excel 导入)。
        # 来源标记供 ④自动重识别 与 ⑤导入不覆盖手动行 使用 (第二批 base)。
        # ★硬化 A3「导入不盖 NOW」: ON CONFLICT 末尾的 WHERE 让「内容没变」的 upsert 变成真·空操作
        # —— 不再无脑 updated_at=now + revision+1。否则重导同一/旧文件会把每行盖成「最新」,
        # 在 LWW 下越过别人较新的云端修改(owner 最担心的「陈旧导入悄悄覆盖」)。同理见 upsert_vendor /
        # CostCodeDictDAO.upsert。注: IS NOT 是 SQLite 的 null 安全不等比较。
        now = str(time.time())
        pid = str(project_id or "").strip() or f"project-{uuid.uuid4().hex}"
        name = str(project_name or "").strip()
        existing_number = None
        existing_payload: dict[str, Any] = {}
        existing = self.db.fetchone(
            "SELECT project_number, raw_json FROM cloud_project_master "
            "WHERE org_id=? AND project_id=?",
            (org_id, pid),
        )
        if existing is not None:
            existing_number = existing["project_number"]
            try:
                decoded = json.loads(existing["raw_json"] or "{}")
                if isinstance(decoded, dict):
                    existing_payload = decoded
            except (TypeError, ValueError):
                pass
        number = (
            str(project_number or "").strip()
            if project_number is not None
            else str(existing_number if existing_number is not None else pid).strip()
        )
        payload = dict(existing_payload)
        payload.update(
            {
                "project_id": pid,
                "project_number": number,
                "project_name": name,
            }
        )
        # parent_id is an explicit hidden parent UID. Project numbers never derive hierarchy.
        if parent_id is not None:
            explicit_parent = str(parent_id or "").strip()
            if explicit_parent:
                payload["parent_id"] = explicit_parent
            else:
                payload.pop("parent_id", None)
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO cloud_project_master(
                    org_id, project_id, project_number, project_name, raw_json, source,
                    created_at, updated_at, revision, is_deleted, deleted_at
                ) VALUES(?,?,?,?,?,?,?,?,1,0,NULL)
                ON CONFLICT(org_id, project_id) DO UPDATE SET
                    project_number=excluded.project_number,
                    project_name=excluded.project_name,
                    raw_json=excluded.raw_json,
                    source=excluded.source,
                    updated_at=excluded.updated_at,
                    revision=cloud_project_master.revision+1,
                    is_deleted=0,
                    deleted_at=NULL
                WHERE cloud_project_master.project_number IS NOT excluded.project_number
                   OR cloud_project_master.project_name IS NOT excluded.project_name
                   OR cloud_project_master.raw_json IS NOT excluded.raw_json
                   OR COALESCE(cloud_project_master.is_deleted, 0) <> 0
                """,
                (org_id, pid, number, name, raw, source, now, now),
            )
        return pid

    def set_project_sub_row(self, org_id: str, project_id: str, is_sub_row: bool) -> None:
        """Persist presentation hierarchy without inventing a business parent UID."""
        now = str(time.time())
        pid = str(project_id or "").strip()
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT project_number, project_name, raw_json FROM cloud_project_master "
                "WHERE org_id=? AND project_id=?",
                (org_id, pid),
            ).fetchone()
            if row is None:
                return
            try:
                payload = json.loads(row["raw_json"] or "{}")
                if not isinstance(payload, dict):
                    payload = {}
            except (TypeError, ValueError):
                payload = {}
            payload.update(
                project_id=pid,
                project_number=str(row["project_number"] or pid).strip(),
                project_name=str(row["project_name"] or ""),
                is_sub_row=bool(is_sub_row),
            )
            if (
                not str(payload.get("parent_id") or "").strip()
                or payload.get("parent_id") == "__child__"
            ):
                payload.pop("parent_id", None)
            raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
            conn.execute(
                """
                UPDATE cloud_project_master
                SET raw_json=?, updated_at=?, revision=revision+1,
                    is_deleted=0, deleted_at=NULL
                WHERE org_id=? AND project_id=?
                """,
                (raw, now, org_id, pid),
            )

    def update_project_number(self, org_id: str, project_id: str, project_number: str) -> None:
        now = str(time.time())
        pid = str(project_id or "").strip()
        number = str(project_number or "").strip()
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT project_name, raw_json FROM cloud_project_master "
                "WHERE org_id=? AND project_id=?",
                (org_id, pid),
            ).fetchone()
            if row is None:
                return
            try:
                payload = json.loads(row["raw_json"] or "{}")
                if not isinstance(payload, dict):
                    payload = {}
            except (TypeError, ValueError):
                payload = {}
            payload["project_id"] = pid
            payload["project_number"] = number
            payload["project_name"] = str(row["project_name"] or "")
            raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
            conn.execute(
                """
                UPDATE cloud_project_master
                SET project_number=?, raw_json=?, updated_at=?, revision=revision+1,
                    is_deleted=0, deleted_at=NULL
                WHERE org_id=? AND project_id=?
                  AND (project_number IS NOT ? OR raw_json IS NOT ? OR COALESCE(is_deleted,0)<>0)
                """,
                (number, raw, now, org_id, pid, number, raw),
            )

    def soft_delete_project(self, org_id: str, project_id: str) -> None:
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE cloud_project_master SET is_deleted=1, deleted_at=?, "
                "updated_at=?, revision=revision+1 WHERE org_id=? AND project_id=?",
                (now, now, org_id, str(project_id or "").strip()),
            )

    def restore_project(self, org_id: str, project_id: str) -> None:
        """条23: 恢复被软删的标准项目(翻 is_deleted=0)。镜像 soft_delete_project。"""
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE cloud_project_master SET is_deleted=0, deleted_at=NULL, "
                "updated_at=?, revision=revision+1 WHERE org_id=? AND project_id=?",
                (now, org_id, str(project_id or "").strip()),
            )

    def list_vendors(self, org_id: str, *, include_deleted: bool = False) -> List[sqlite3.Row]:
        sql = (
            "SELECT vendor_id, vendor_number, vendor_name, normalized_vendor_name, scope_of_work, source, "
            "revision, updated_at, is_deleted "
            "FROM cloud_vendor_master WHERE org_id=?"
        )
        if not include_deleted:
            sql += " AND COALESCE(is_deleted,0)=0"
        sql += " ORDER BY COALESCE(vendor_number, vendor_id), vendor_name"
        return self.db.fetchall(sql, (org_id,))

    def upsert_vendor(
        self,
        org_id: str,
        vendor_id: str,
        vendor_name: str,
        *,
        vendor_number: Optional[str] = None,
        source: str = "manual",
    ) -> None:
        # source: 'manual'(默认) 或 'import'。来源标记见 upsert_project (第二批 base)。
        now = str(time.time())
        vid = str(vendor_id or "").strip()
        name = str(vendor_name or "").strip()
        normalized = _normalize_master_name(name)
        vid = vid or normalized
        existing_number = None
        existing = self.db.fetchone(
            "SELECT vendor_number FROM cloud_vendor_master WHERE org_id=? AND vendor_id=?",
            (org_id, vid),
        )
        if existing is not None:
            existing_number = existing["vendor_number"]
        number = (
            str(vendor_number or "").strip()
            if vendor_number is not None
            else str(existing_number if existing_number is not None else vid).strip()
        )
        raw = json.dumps(
            {
                "vendor_id": vid,
                "vendor_number": number,
                "vendor_name": name,
                "normalized_vendor_name": normalized,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO cloud_vendor_master(
                    org_id, vendor_id, vendor_number, vendor_name, normalized_vendor_name,
                    raw_json, source,
                    created_at, updated_at, revision, is_deleted, deleted_at
                ) VALUES(?,?,?,?,?,?,?,?,?,1,0,NULL)
                ON CONFLICT(org_id, vendor_id) DO UPDATE SET
                    vendor_number=excluded.vendor_number,
                    vendor_name=excluded.vendor_name,
                    normalized_vendor_name=excluded.normalized_vendor_name,
                    raw_json=excluded.raw_json,
                    source=excluded.source,
                    updated_at=excluded.updated_at,
                    revision=cloud_vendor_master.revision+1,
                    is_deleted=0,
                    deleted_at=NULL
                WHERE cloud_vendor_master.vendor_number IS NOT excluded.vendor_number
                   OR cloud_vendor_master.vendor_name IS NOT excluded.vendor_name
                   OR cloud_vendor_master.normalized_vendor_name IS NOT excluded.normalized_vendor_name
                   OR cloud_vendor_master.raw_json IS NOT excluded.raw_json
                   OR COALESCE(cloud_vendor_master.is_deleted, 0) <> 0
                """,
                (org_id, vid, number, name, normalized, raw, source, now, now),
            )

    def update_vendor_number(self, org_id: str, vendor_id: str, vendor_number: str) -> None:
        now = str(time.time())
        vid = str(vendor_id or "").strip()
        number = str(vendor_number or "").strip()
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT vendor_name, normalized_vendor_name, raw_json FROM cloud_vendor_master "
                "WHERE org_id=? AND vendor_id=?",
                (org_id, vid),
            ).fetchone()
            if row is None:
                return
            try:
                payload = json.loads(row["raw_json"] or "{}")
                if not isinstance(payload, dict):
                    payload = {}
            except (TypeError, ValueError):
                payload = {}
            payload["vendor_id"] = vid
            payload["vendor_number"] = number
            payload["vendor_name"] = str(row["vendor_name"] or "")
            payload["normalized_vendor_name"] = str(row["normalized_vendor_name"] or "")
            raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
            conn.execute(
                """
                UPDATE cloud_vendor_master
                SET vendor_number=?, raw_json=?, updated_at=?, revision=revision+1,
                    is_deleted=0, deleted_at=NULL
                WHERE org_id=? AND vendor_id=?
                  AND (vendor_number IS NOT ? OR raw_json IS NOT ? OR COALESCE(is_deleted,0)<>0)
                """,
                (number, raw, now, org_id, vid, number, raw),
            )

    def soft_delete_vendor(self, org_id: str, vendor_id: str) -> None:
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE cloud_vendor_master SET is_deleted=1, deleted_at=?, "
                "updated_at=?, revision=revision+1 WHERE org_id=? AND vendor_id=?",
                (now, now, org_id, str(vendor_id or "").strip()),
            )

    def restore_vendor(self, org_id: str, vendor_id: str) -> None:
        """条23: 恢复被软删的标准供应商(翻 is_deleted=0)。镜像 soft_delete_vendor。"""
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE cloud_vendor_master SET is_deleted=0, deleted_at=NULL, "
                "updated_at=?, revision=revision+1 WHERE org_id=? AND vendor_id=?",
                (now, org_id, str(vendor_id or "").strip()),
            )

    def vendor_scope_map(self, org_id: str) -> "Dict[str, str]":
        """{vendor_id → 承包范围(scope_of_work)}（动态成本大改造 II, R3）。"""
        out: Dict[str, str] = {}
        for r in self.db.fetchall(
            "SELECT vendor_id, scope_of_work FROM cloud_vendor_master "
            "WHERE org_id=? AND COALESCE(is_deleted,0)=0",
            (org_id,),
        ):
            scope = str(r["scope_of_work"] or "").strip()
            if scope:
                out[str(r["vendor_id"])] = scope
        return out

    def set_vendor_scope(self, org_id: str, vendor_id: str, scope: str) -> None:
        """只改某供应商的承包范围, 不动名称/编号(R3, 可手改/可导入)。"""
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE cloud_vendor_master SET scope_of_work=?, updated_at=?, "
                "revision=revision+1 WHERE org_id=? AND vendor_id=?",
                (str(scope or "").strip(), now, org_id, str(vendor_id or "").strip()),
            )


def _normalize_master_name(value: str) -> str:
    return " ".join(str(value or "").casefold().split())


class CostCodeDictDAO:
    """Editable local mirror for the 科目释义 Cost Code dictionary.

    DB-backed replacement for the read-only xlsx load (``cost_code.load_cost_codes``):
    the management 视图 edits these rows; 费用类别识别 与 项目预算科目识别 都读它。
    ``source`` ∈ {'seed'(首次从 xlsx 播种), 'import'(Excel 合并导入), 'manual'(界面
    手动新增/修改)}。合并导入时保护 'manual' 行(⑤导入不覆盖手动行, 与主数据一致)。
    Deletes are SOFT。``code`` 是唯一键(识别查表的 key)。
    """

    def __init__(self, db: "Database"):
        self.db = db

    def count(self, org_id: str) -> int:
        row = self.db.fetchone(
            "SELECT COUNT(*) AS n FROM cloud_cost_code_dict "
            "WHERE org_id=? AND COALESCE(is_deleted,0)=0",
            (org_id,),
        )
        return int(row["n"] if row else 0)

    def list(self, org_id: str, *, include_deleted: bool = False) -> List[sqlite3.Row]:
        sql = (
            "SELECT code, description, desc_zh, scope_en, scope_zh, level, sort_index, "
            "source, revision, updated_at, is_deleted FROM cloud_cost_code_dict WHERE org_id=?"
        )
        if not include_deleted:
            sql += " AND COALESCE(is_deleted,0)=0"
        sql += " ORDER BY sort_index, code"
        return self.db.fetchall(sql, (org_id,))

    def get(self, org_id: str, code: str) -> Optional[sqlite3.Row]:
        return self.db.fetchone(
            "SELECT * FROM cloud_cost_code_dict WHERE org_id=? AND code=?",
            (org_id, str(code or "").strip()),
        )

    def _next_sort_index(self, org_id: str) -> int:
        row = self.db.fetchone(
            "SELECT COALESCE(MAX(sort_index),-1)+1 AS nxt FROM cloud_cost_code_dict WHERE org_id=?",
            (org_id,),
        )
        return int(row["nxt"] if row else 0)

    def upsert(
        self,
        org_id: str,
        code: str,
        *,
        description: str = "",
        desc_zh: str = "",
        scope_en: str = "",
        scope_zh: str = "",
        level: Optional[int] = None,
        sort_index: Optional[int] = None,
        source: str = "manual",
    ) -> None:
        from .cost_code import classify_level

        now = str(time.time())
        c = str(code or "").strip()
        if level is None:
            level = classify_level(c)
        if sort_index is None:
            existing = self.db.fetchone(
                "SELECT sort_index FROM cloud_cost_code_dict WHERE org_id=? AND code=?",
                (org_id, c),
            )
            sort_index = (
                int(existing["sort_index"] or 0)
                if existing is not None
                else self._next_sort_index(org_id)
            )
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO cloud_cost_code_dict(
                    org_id, code, description, desc_zh, scope_en, scope_zh, level, sort_index,
                    source, created_at, updated_at, revision, is_deleted, deleted_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,1,0,NULL)
                ON CONFLICT(org_id, code) DO UPDATE SET
                    description=excluded.description,
                    desc_zh=excluded.desc_zh,
                    scope_en=excluded.scope_en,
                    scope_zh=excluded.scope_zh,
                    level=excluded.level,
                    sort_index=excluded.sort_index,
                    source=excluded.source,
                    updated_at=excluded.updated_at,
                    revision=cloud_cost_code_dict.revision+1,
                    is_deleted=0,
                    deleted_at=NULL
                WHERE cloud_cost_code_dict.description IS NOT excluded.description
                   OR cloud_cost_code_dict.desc_zh IS NOT excluded.desc_zh
                   OR cloud_cost_code_dict.scope_en IS NOT excluded.scope_en
                   OR cloud_cost_code_dict.scope_zh IS NOT excluded.scope_zh
                   OR cloud_cost_code_dict.level IS NOT excluded.level
                   OR cloud_cost_code_dict.sort_index IS NOT excluded.sort_index
                   OR COALESCE(cloud_cost_code_dict.is_deleted, 0) <> 0
                """,
                (
                    org_id,
                    c,
                    description,
                    desc_zh,
                    scope_en,
                    scope_zh,
                    int(level),
                    int(sort_index),
                    source,
                    now,
                    now,
                ),
            )

    def soft_delete(self, org_id: str, code: str) -> None:
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE cloud_cost_code_dict SET is_deleted=1, deleted_at=?, "
                "updated_at=?, revision=revision+1 WHERE org_id=? AND code=?",
                (now, now, org_id, str(code or "").strip()),
            )

    def restore(self, org_id: str, code: str) -> None:
        """条23: 恢复被软删的科目释义条目(翻 is_deleted=0)。镜像 soft_delete。"""
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE cloud_cost_code_dict SET is_deleted=0, deleted_at=NULL, "
                "updated_at=?, revision=revision+1 WHERE org_id=? AND code=?",
                (now, org_id, str(code or "").strip()),
            )

    def seed_from_index(self, org_id: str, index: object) -> int:
        """One-time bulk seed from a parsed ``CostCodeIndex`` (call only when empty)."""
        now = str(time.time())
        count = 0
        with self.db.transaction() as conn:
            for e in getattr(index, "ordered", []) or []:
                code = str(getattr(e, "code", "") or "").strip()
                if not code:
                    continue
                conn.execute(
                    """
                    INSERT INTO cloud_cost_code_dict(
                        org_id, code, description, desc_zh, scope_en, scope_zh, level, sort_index,
                        source, created_at, updated_at, revision, is_deleted, deleted_at
                    ) VALUES(?,?,?,?,?,?,?,?,'seed',?,?,1,0,NULL)
                    ON CONFLICT(org_id, code) DO NOTHING
                    """,
                    (
                        org_id,
                        code,
                        str(getattr(e, "description", "") or ""),
                        str(getattr(e, "desc_zh", "") or ""),
                        str(getattr(e, "scope_en", "") or ""),
                        str(getattr(e, "scope_zh", "") or ""),
                        int(getattr(e, "level", 3) or 3),
                        int(getattr(e, "sort_index", count) or count),
                        now,
                        now,
                    ),
                )
                count += 1
        return count

    def merge_import(
        self, org_id: str, entries: Iterable[object], *, protect_manual: bool = True
    ) -> Tuple[int, int]:
        """Merge parsed entries by ``code``; skip rows the user manually edited.

        Mirrors 主数据 merge import (⑤导入不覆盖手动行). Returns
        ``(upserted, skipped_manual)``."""
        now = str(time.time())
        manual: set = set()
        if protect_manual:
            for r in self.db.fetchall(
                "SELECT code FROM cloud_cost_code_dict WHERE org_id=? AND source='manual' "
                "AND COALESCE(is_deleted,0)=0",
                (org_id,),
            ):
                manual.add(str(r["code"]))
        next_sort = self._next_sort_index(org_id)
        upserted = 0
        skipped = 0
        with self.db.transaction() as conn:
            for e in entries:
                code = str(getattr(e, "code", "") or "").strip()
                if not code:
                    continue
                if code in manual:
                    skipped += 1
                    continue
                existing = conn.execute(
                    "SELECT sort_index FROM cloud_cost_code_dict WHERE org_id=? AND code=?",
                    (org_id, code),
                ).fetchone()
                if existing is not None:
                    si = int(existing["sort_index"] or 0)
                else:
                    si = next_sort
                    next_sort += 1
                conn.execute(
                    """
                    INSERT INTO cloud_cost_code_dict(
                        org_id, code, description, desc_zh, scope_en, scope_zh, level, sort_index,
                        source, created_at, updated_at, revision, is_deleted, deleted_at
                    ) VALUES(?,?,?,?,?,?,?,?,'import',?,?,1,0,NULL)
                    ON CONFLICT(org_id, code) DO UPDATE SET
                        description=excluded.description,
                        desc_zh=excluded.desc_zh,
                        scope_en=excluded.scope_en,
                        scope_zh=excluded.scope_zh,
                        level=excluded.level,
                        sort_index=excluded.sort_index,
                        source='import',
                        updated_at=excluded.updated_at,
                        revision=cloud_cost_code_dict.revision+1,
                        is_deleted=0,
                        deleted_at=NULL
                    """,
                    (
                        org_id,
                        code,
                        str(getattr(e, "description", "") or ""),
                        str(getattr(e, "desc_zh", "") or ""),
                        str(getattr(e, "scope_en", "") or ""),
                        str(getattr(e, "scope_zh", "") or ""),
                        int(getattr(e, "level", 3) or 3),
                        si,
                        now,
                        now,
                    ),
                )
                upserted += 1
        return upserted, skipped


class ContractLedgerDAO:
    """合同台账（动态成本大改造 M3）：可编辑主数据。

    操作既有两表 ``cloud_contract_ledger``(合同头) + ``cloud_contract_ledger_lines``
    (对应 Cost Code 拆分明细)。一份合同 → 一个供应商 → 一笔金额 → N 条
    ``(scope_cost_code, split_amount)`` 明细。沿用主数据规范(revision/is_deleted/软删)，
    仿 ``MasterDataMirrorDAO`` / ``CostCodeDictDAO``。``id`` 为内部 UUID 主键。
    """

    def __init__(self, db: "Database"):
        self.db = db

    def recognized_vendor_overrides(self, org_id: str) -> dict[str, str]:
        """Return active contract-to-vendor identities, separate from imported suppliers."""
        return {
            str(row["row_key"] or "").strip(): str(row["value"] or "").strip()
            for row in self.db.fetchall(
                """SELECT row_key,value FROM cloud_custom_cell_values
                WHERE org_id=? AND view_key='contract_ledger'
                  AND column_key='recognized_vendor_id' AND COALESCE(is_deleted,0)=0""",
                (org_id,),
            )
            if str(row["row_key"] or "").strip()
        }

    def set_recognized_vendor_override(
        self,
        org_id: str,
        contract_id: str,
        *,
        vendor_id: str,
        vendor_name: str,
        source_vendor_name: str,
        restore_automatic: bool = False,
    ) -> bool:
        """Persist a selection or undo it without rewriting the source contract.

        Return whether an override was written and requires its existing sync
        notification. Restoring an absent/already-deleted override is a no-op.
        """
        if restore_automatic:
            existing = self.db.fetchone(
                """SELECT is_deleted FROM cloud_custom_cell_values
                WHERE org_id=? AND view_key='contract_ledger'
                  AND row_key=? AND column_key='recognized_vendor_id'""",
                (org_id, contract_id),
            )
            if existing is None or bool(existing["is_deleted"]):
                return False
        payload = {
            "contract_id": contract_id,
            "recognized_vendor_id": "" if restore_automatic else vendor_id,
            "recognized_vendor_name": vendor_name,
            "source_vendor_name": source_vendor_name,
        }
        if restore_automatic:
            payload["cleared"] = True
        raw_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        now = str(time.time())
        if restore_automatic:
            self.db.execute(
                """UPDATE cloud_custom_cell_values SET
                    updated_at=?,revision=revision+1,is_deleted=1,
                    deleted_at=?,raw_json=?
                    WHERE org_id=? AND view_key='contract_ledger'
                      AND row_key=? AND column_key='recognized_vendor_id'""",
                (now, now, raw_json, org_id, contract_id),
            )
        else:
            self.db.execute(
                """INSERT INTO cloud_custom_cell_values(
                    org_id,view_key,row_key,column_key,value,created_at,updated_at,
                    revision,is_deleted,deleted_at,raw_json
                ) VALUES(?,'contract_ledger',?,'recognized_vendor_id',?,?,?,1,0,NULL,?)
                ON CONFLICT(org_id,view_key,row_key,column_key) DO UPDATE SET
                    value=excluded.value,updated_at=excluded.updated_at,
                    revision=cloud_custom_cell_values.revision+1,is_deleted=0,
                    deleted_at=NULL,raw_json=excluded.raw_json""",
                (org_id, contract_id, vendor_id, now, now, raw_json),
            )
        return True

    def list_contracts(
        self, org_id: str, *, project_id: Optional[str] = None, include_deleted: bool = False
    ) -> List[sqlite3.Row]:
        sql = "SELECT * FROM cloud_contract_ledger WHERE org_id=?"
        params: List[object] = [org_id]
        if project_id is not None:
            sql += " AND COALESCE(project_id,'')=?"
            params.append(str(project_id))
        if not include_deleted:
            sql += " AND COALESCE(is_deleted,0)=0"
        sql += " ORDER BY created_at, id"
        return self.db.fetchall(sql, tuple(params))

    def lines_for(self, contract_id: str, *, include_deleted: bool = False) -> List[sqlite3.Row]:
        sql = "SELECT * FROM cloud_contract_ledger_lines WHERE contract_id=?"
        if not include_deleted:
            sql += " AND COALESCE(is_deleted,0)=0"
        sql += " ORDER BY created_at, id"
        return self.db.fetchall(sql, (str(contract_id),))

    def list_with_lines(
        self, org_id: str, *, project_id: Optional[str] = None
    ) -> List[Tuple[sqlite3.Row, List[sqlite3.Row]]]:
        contracts = self.list_contracts(org_id, project_id=project_id)
        if not _BATCH_DB_PREFETCH:
            # 老行为: 每合同 1 次 lines_for (1080 合同 = 1081 SQL)
            return [(c, self.lines_for(c["id"])) for c in contracts]
        # 修#9 N+1 #1: 批量 IN-list 拉所有合同的明细行 (1081 SQL → ~2 SQL), 再 Python 按 contract_id
        # 分桶。返回行集与逐条 lines_for 完全相同 (同 WHERE is_deleted=0, 同 ORDER BY created_at,id
        # 在 chunk 内保留; 跨合同顺序无关——caller 按 contract_id 分桶取)。
        cids = [str(c["id"]) for c in contracts]
        lines_by_cid: Dict[str, List[sqlite3.Row]] = {cid: [] for cid in cids}
        for chunk in _chunks(cids):
            if not chunk:
                continue
            placeholders = ",".join("?" * len(chunk))
            rows = self.db.fetchall(
                f"SELECT * FROM cloud_contract_ledger_lines "  # noqa: S608 — placeholders 全是 ?
                f"WHERE contract_id IN ({placeholders}) AND COALESCE(is_deleted,0)=0 "
                f"ORDER BY created_at, id",
                tuple(chunk),
            )
            for r in rows:
                lines_by_cid.setdefault(str(r["contract_id"]), []).append(r)
        return [(c, lines_by_cid.get(str(c["id"]), [])) for c in contracts]

    def upsert_contract(
        self,
        org_id: str,
        contract_id: Optional[str] = None,
        *,
        contract_name: str = "",
        vendor_id: str = "",
        vendor_name: str = "",
        contract_amount: Optional[float] = None,
        signed_date: str = "",
        project_id: str = "",
        contract_no: str = "",
        remark: str = "",
        contract_kind: str = "",
        contracting_method: str = "",
        award_status: str = "",
        preview_url: str = "",
        download_url: str = "",
        raw_json: Optional[str] = None,
        resurrect_deleted: bool = True,
    ) -> str:
        import uuid

        now = str(time.time())
        # id 仅在「首次创建(未传 contract_id)」时按内容算确定性标识 → 同一合同各机算出同 id、同步天然去重;
        # 编辑都回传原 contract_id(见 editing.py)故号冻结。身份全空(新建空白合同)→ stable_id 返 "" → 退回 uuid4。
        cid = (
            str(contract_id or "").strip()
            or contract_stable_id(project_id, contract_name, vendor_name, contract_amount)
            or uuid.uuid4().hex
        )
        if not resurrect_deleted:
            existing = self.db.fetchone(
                "SELECT is_deleted FROM cloud_contract_ledger WHERE org_id=? AND id=?",
                (org_id, cid),
            )
            if existing is not None and int(existing["is_deleted"] or 0):
                return cid
        amount = None if contract_amount is None else float(contract_amount)
        # raw_json 留给 M1 存合同头多选项目清单(project_ids)等扩展; None=不改既有值。
        keep_raw = raw_json is None
        raw = "" if raw_json is None else str(raw_json)
        # 预览/下载链接(owner 2026-06-27): owner D4「有值更新、空白保留」——导入表格留空的链接绝不清空已有值。
        # 实现同 keep_raw: 只在**非空**时放进 resulting(否则空白导入会被写入闸误判「变了」而空转写库+入队);
        # INSERT 存传入值(可空), 冲突时 CASE「excluded 非空才覆盖、否则保留库值」。
        pv = str(preview_url or "")
        dl = str(download_url or "")
        # S2 集中写入闸(根治"重导=全新"): 这次要写的业务列结果若与库里现有行逐列全等 → 早返不写、
        # 不触发器、不入队、不重盖 updated_at/revision(就是它把 2 周前的老合同一次次打"新"标签卡死)。
        # keep_raw=True 时 raw_json 保持原值故不纳入比较; 否则纳入。is_deleted=0(本次必为活行)纳入 →
        # 若现有行是软删态则不算 no-op、照常写以"复活"。
        from .services import mirror_write

        resulting = {
            "contract_no": contract_no,
            "contract_name": contract_name,
            "vendor_id": vendor_id,
            "vendor_name": vendor_name,
            "contract_amount": amount,
            "signed_date": signed_date,
            "remark": remark,
            "project_id": project_id,
            "contract_kind": contract_kind,
            "contracting_method": contracting_method,
            "award_status": award_status,
            "is_deleted": 0,
        }
        if not keep_raw:
            resulting["raw_json"] = raw
        if pv:
            resulting["preview_url"] = pv  # 非空才纳入比较(空=保留, 不算变)
        if dl:
            resulting["download_url"] = dl
        skip, chash = mirror_write.evaluate_upsert(
            self.db, "cloud_contract_ledger", "org_id=? AND id=?", (org_id, cid), resulting
        )
        if skip:
            return cid
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO cloud_contract_ledger(
                    id, org_id, contract_no, contract_name, vendor_id, vendor_name,
                    contract_amount, signed_date, remark, project_id, contract_kind,
                    contracting_method, award_status, preview_url, download_url, raw_json,
                    created_at, updated_at, revision, is_deleted, deleted_at, content_hash
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,0,NULL,?)
                ON CONFLICT(id) DO UPDATE SET
                    contract_no=excluded.contract_no,
                    contract_name=excluded.contract_name,
                    vendor_id=excluded.vendor_id,
                    vendor_name=excluded.vendor_name,
                    contract_amount=excluded.contract_amount,
                    signed_date=excluded.signed_date,
                    remark=excluded.remark,
                    project_id=excluded.project_id,
                    contract_kind=excluded.contract_kind,
                    contracting_method=excluded.contracting_method,
                    award_status=excluded.award_status,
                    preview_url=CASE WHEN excluded.preview_url IS NOT NULL AND excluded.preview_url<>''
                                THEN excluded.preview_url ELSE cloud_contract_ledger.preview_url END,
                    download_url=CASE WHEN excluded.download_url IS NOT NULL AND excluded.download_url<>''
                                THEN excluded.download_url ELSE cloud_contract_ledger.download_url END,
                    raw_json=CASE WHEN ? THEN cloud_contract_ledger.raw_json ELSE excluded.raw_json END,
                    updated_at=excluded.updated_at,
                    revision=cloud_contract_ledger.revision+1,
                    is_deleted=0, deleted_at=NULL, content_hash=excluded.content_hash
                """,
                (
                    cid,
                    org_id,
                    contract_no,
                    contract_name,
                    vendor_id,
                    vendor_name,
                    amount,
                    signed_date,
                    remark,
                    project_id,
                    contract_kind,
                    contracting_method,
                    award_status,
                    pv,
                    dl,
                    raw,
                    now,
                    now,
                    chash,
                    1 if keep_raw else 0,
                ),
            )
        return cid

    def upsert_line(
        self,
        org_id: str,
        contract_id: str,
        *,
        line_id: Optional[str] = None,
        scope_cost_code: str = "",
        split_amount: Optional[float] = None,
        project_id: str = "",
        raw_json: Optional[str] = None,
    ) -> str:
        import uuid

        now = str(time.time())
        # 首次创建按内容算确定性标识(父合同 id+科目+拆分额+项目); 编辑回传原 line_id 故冻结; 全空退回 uuid4。
        lid = (
            str(line_id or "").strip()
            or contract_line_stable_id(str(contract_id), scope_cost_code, split_amount, project_id)
            or uuid.uuid4().hex
        )
        amount = None if split_amount is None else float(split_amount)
        keep_raw = raw_json is None
        raw = "" if raw_json is None else str(raw_json)
        # S2 集中写入闸: 同一条合同明细重导内容全等 → 早返不写不入队(根治合同明细积压 churn:
        # owner 库里 572 条 contract_ledger_line dead 多是这条路无谓重写堆出来的)。contract_id 由
        # ON CONFLICT 保留(不在 SET 里)故不纳入比较; raw_json 同 keep_raw 语义。
        from .services import mirror_write

        resulting = {
            "scope_cost_code": scope_cost_code,
            "split_amount": amount,
            "project_id": project_id,
            "is_deleted": 0,
        }
        if not keep_raw:
            resulting["raw_json"] = raw
        skip, chash = mirror_write.evaluate_upsert(
            self.db, "cloud_contract_ledger_lines", "org_id=? AND id=?", (org_id, lid), resulting
        )
        if skip:
            return lid
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO cloud_contract_ledger_lines(
                    id, org_id, contract_id, scope_cost_code, split_amount, project_id, raw_json,
                    created_at, updated_at, revision, is_deleted, deleted_at, content_hash
                ) VALUES(?,?,?,?,?,?,?,?,?,1,0,NULL,?)
                ON CONFLICT(id) DO UPDATE SET
                    scope_cost_code=excluded.scope_cost_code,
                    split_amount=excluded.split_amount,
                    project_id=excluded.project_id,
                    raw_json=CASE WHEN ? THEN cloud_contract_ledger_lines.raw_json ELSE excluded.raw_json END,
                    updated_at=excluded.updated_at,
                    revision=cloud_contract_ledger_lines.revision+1,
                    is_deleted=0, deleted_at=NULL, content_hash=excluded.content_hash
                """,
                (
                    lid,
                    org_id,
                    str(contract_id),
                    scope_cost_code,
                    amount,
                    project_id,
                    raw,
                    now,
                    now,
                    chash,
                    1 if keep_raw else 0,
                ),
            )
        return lid

    def soft_delete_contract(self, org_id: str, contract_id: str) -> None:
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE cloud_contract_ledger SET is_deleted=1, deleted_at=?, updated_at=?, "
                "revision=revision+1 WHERE org_id=? AND id=?",
                (now, now, org_id, str(contract_id)),
            )
            conn.execute(
                "UPDATE cloud_contract_ledger_lines SET is_deleted=1, deleted_at=?, updated_at=?, "
                "revision=revision+1 WHERE org_id=? AND contract_id=?",
                (now, now, org_id, str(contract_id)),
            )

    def soft_delete_line(self, org_id: str, line_id: str) -> None:
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE cloud_contract_ledger_lines SET is_deleted=1, deleted_at=?, updated_at=?, "
                "revision=revision+1 WHERE org_id=? AND id=?",
                (now, now, org_id, str(line_id)),
            )

    def restore_contract(self, org_id: str, contract_id: str) -> None:
        """条23: 恢复被软删的合同(含其全部 Cost Code 明细, 级联翻 is_deleted=0)。
        镜像 soft_delete_contract。"""
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE cloud_contract_ledger SET is_deleted=0, deleted_at=NULL, updated_at=?, "
                "revision=revision+1 WHERE org_id=? AND id=?",
                (now, org_id, str(contract_id)),
            )
            conn.execute(
                "UPDATE cloud_contract_ledger_lines SET is_deleted=0, deleted_at=NULL, updated_at=?, "
                "revision=revision+1 WHERE org_id=? AND contract_id=?",
                (now, org_id, str(contract_id)),
            )

    def set_remark(self, org_id: str, contract_id: str, remark: str) -> None:
        """只改合同头备注(指标·合同单方备注 ↔ 合同台账备注双向同步, 大改造III C2h)。

        定点 UPDATE 仅动 remark/updated_at/revision, 不碰 vendor/金额/范围等其它字段
        (有别于 ``upsert_contract`` 的整行替换), 防止单改备注时误清其它数据。"""
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE cloud_contract_ledger SET remark=?, updated_at=?, revision=revision+1 "
                "WHERE org_id=? AND id=?",
                (str(remark or ""), now, org_id, str(contract_id)),
            )


class ContractRowOverrideDAO:
    """人工指定某条流程(叶子 split row)归属哪个合同的覆盖（动态成本大改造 M4）。

    合同匹配引擎优先读它、跳过自动打分；重导入/字典变都不动它，仅 owner 重选时覆写
    (同 ``is_user_modified`` 哲学)。``contract_ids_json`` 存合同 id 列表(支持一行归多合同)。
    """

    def __init__(self, db: "Database"):
        self.db = db

    def all_overrides(self, org_id: str) -> "Dict[str, List[str]]":
        out: Dict[str, List[str]] = {}
        for r in self.db.fetchall(
            "SELECT row_id, contract_ids_json FROM cloud_contract_row_overrides "
            "WHERE org_id=? AND COALESCE(is_deleted,0)=0",
            (org_id,),
        ):
            try:
                ids = json.loads(r["contract_ids_json"] or "[]")
            except (ValueError, TypeError):
                ids = []
            out[str(r["row_id"])] = [str(i) for i in ids if str(i).strip()]
        return out

    def set(self, org_id: str, row_id: str, contract_ids: "Sequence[str]") -> None:
        now = str(time.time())
        payload = json.dumps([str(i) for i in (contract_ids or []) if str(i).strip()])
        # S2 集中写入闸(#50 批3): 同一行归属合同列表全等重写 → 早返不写/不入队/不重盖 + 顺手存 content_hash。
        # 业务列 = contract_ids_json/is_deleted(is_deleted=0 → 软删态因不等而照写复活)。
        from .services import mirror_write

        resulting = {"contract_ids_json": payload, "is_deleted": 0}
        skip, chash = mirror_write.evaluate_upsert(
            self.db,
            "cloud_contract_row_overrides",
            "org_id=? AND row_id=?",
            (org_id, str(row_id)),
            resulting,
        )
        if skip:
            return
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO cloud_contract_row_overrides(
                    org_id, row_id, contract_ids_json,
                    created_at, updated_at, revision, is_deleted, deleted_at, content_hash
                ) VALUES(?,?,?,?,?,1,0,NULL,?)
                ON CONFLICT(org_id, row_id) DO UPDATE SET
                    contract_ids_json=excluded.contract_ids_json,
                    updated_at=excluded.updated_at,
                    revision=cloud_contract_row_overrides.revision+1,
                    is_deleted=0, deleted_at=NULL, content_hash=excluded.content_hash
                """,
                (org_id, str(row_id), payload, now, now, chash),
            )

    def clear(self, org_id: str, row_id: str) -> None:
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE cloud_contract_row_overrides SET is_deleted=1, deleted_at=?, updated_at=?, "
                "revision=revision+1 WHERE org_id=? AND row_id=?",
                (now, now, org_id, str(row_id)),
            )


class WorkerRosterDAO:
    """工人名单（动态成本大改造 II, R2）：可编辑主数据，操作既有 ``cloud_worker_master``。

    一名工人可能涉及多个工种 → 多行(同 ``worker_name`` 不同 ``labor_trade``)，
    每行有自己的 ``scope_cost_code``(据工种自动识别、可手改)。``已申请支付金额`` 由
    流程视角实时计算、不落库。沿用主数据规范(revision/is_deleted/软删)，``id`` 为 UUID 主键。
    """

    def __init__(self, db: "Database"):
        self.db = db

    def count(self, org_id: str) -> int:
        row = self.db.fetchone(
            "SELECT COUNT(*) AS n FROM cloud_worker_master "
            "WHERE org_id=? AND COALESCE(is_deleted,0)=0",
            (org_id,),
        )
        return int(row["n"] if row else 0)

    def list(self, org_id: str, *, include_deleted: bool = False) -> List[sqlite3.Row]:
        sql = "SELECT * FROM cloud_worker_master WHERE org_id=?"
        if not include_deleted:
            sql += " AND COALESCE(is_deleted,0)=0"
        sql += " ORDER BY worker_name, labor_trade, id"
        return self.db.fetchall(sql, (org_id,))

    def get(self, org_id: str, worker_id: str) -> Optional[sqlite3.Row]:
        return self.db.fetchone(
            "SELECT * FROM cloud_worker_master WHERE org_id=? AND id=?",
            (org_id, str(worker_id)),
        )

    def upsert(
        self,
        org_id: str,
        worker_id: Optional[str] = None,
        *,
        worker_name: str = "",
        labor_trade: str = "",
        scope_cost_code: str = "",
        day_rate: Optional[float] = None,
        hour_rate: Optional[float] = None,
        recognized_name: Optional[str] = None,
    ) -> str:
        """条11-3: ``recognized_name`` = 识别工人名称(归一到标准供应商, 可手改)的人工覆盖,
        存进 ``raw_json``。``None``＝不动既有(保留之前的覆盖); 传字符串(含 "")＝写覆盖。"""
        import json
        import uuid

        now = str(time.time())
        # 首次创建按内容算确定性标识(姓名+工种, 与导入认重口径一致); 编辑回传原 worker_id 故冻结; 全空退回 uuid4。
        wid = (
            str(worker_id or "").strip()
            or worker_stable_id(worker_name, labor_trade)
            or uuid.uuid4().hex
        )
        keep_raw = recognized_name is None
        raw = (
            ""
            if keep_raw
            else json.dumps({"recognized_name": str(recognized_name or "")}, ensure_ascii=False)
        )
        # S2 集中写入闸: 工人名单重导/重识别内容全等 → 早返不写不入队。keep_raw 时 raw_json 保留原值
        # 故不纳入比较; is_deleted=0 纳入(软删工人重导仍复活)。
        from .services import mirror_write

        resulting = {
            "worker_name": str(worker_name or ""),
            "labor_trade": str(labor_trade or ""),
            "day_rate": (None if day_rate is None else float(day_rate)),
            "hour_rate": (None if hour_rate is None else float(hour_rate)),
            "scope_cost_code": str(scope_cost_code or ""),
            "is_deleted": 0,
        }
        if not keep_raw:
            resulting["raw_json"] = raw
        skip, chash = mirror_write.evaluate_upsert(
            self.db, "cloud_worker_master", "org_id=? AND id=?", (org_id, wid), resulting
        )
        if skip:
            return wid
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO cloud_worker_master(
                    id, org_id, worker_name, labor_trade, day_rate, hour_rate, scope_cost_code,
                    raw_json, created_at, updated_at, revision, is_deleted, deleted_at, content_hash
                ) VALUES(?,?,?,?,?,?,?,?,?,?,1,0,NULL,?)
                ON CONFLICT(id) DO UPDATE SET
                    worker_name=excluded.worker_name,
                    labor_trade=excluded.labor_trade,
                    day_rate=excluded.day_rate,
                    hour_rate=excluded.hour_rate,
                    scope_cost_code=excluded.scope_cost_code,
                    raw_json=CASE WHEN ? THEN cloud_worker_master.raw_json ELSE excluded.raw_json END,
                    updated_at=excluded.updated_at,
                    revision=cloud_worker_master.revision+1,
                    is_deleted=0, deleted_at=NULL, content_hash=excluded.content_hash
                """,
                (
                    wid,
                    org_id,
                    str(worker_name or ""),
                    str(labor_trade or ""),
                    (None if day_rate is None else float(day_rate)),
                    (None if hour_rate is None else float(hour_rate)),
                    str(scope_cost_code or ""),
                    raw,
                    now,
                    now,
                    chash,
                    1 if keep_raw else 0,
                ),
            )
        return wid

    @staticmethod
    def recognized_name_of(row) -> str:
        """从一行(``sqlite3.Row`` 或 ``dict``)的 ``raw_json`` 解析「识别工人名称」人工覆盖;
        没有则 ``""``。"""
        import json

        raw = None
        try:
            raw = row["raw_json"]
        except (KeyError, IndexError, TypeError):
            try:
                raw = row.get("raw_json")  # dict
            except AttributeError:
                raw = None
        if not raw:
            return ""
        try:
            return str(json.loads(raw).get("recognized_name") or "").strip()
        except (ValueError, TypeError, AttributeError):
            return ""

    def soft_delete(self, org_id: str, worker_id: str) -> None:
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE cloud_worker_master SET is_deleted=1, deleted_at=?, updated_at=?, "
                "revision=revision+1 WHERE org_id=? AND id=?",
                (now, now, org_id, str(worker_id)),
            )

    def restore(self, org_id: str, worker_id: str) -> None:
        """条23: 恢复被软删的工人(翻 is_deleted=0)。镜像 soft_delete。"""
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE cloud_worker_master SET is_deleted=0, deleted_at=NULL, updated_at=?, "
                "revision=revision+1 WHERE org_id=? AND id=?",
                (now, org_id, str(worker_id)),
            )


class OffProcessCostDAO:
    """无流程成本 主数据 (scaffold 生成)。与其它 cloud_* 主数据同构:
    org_id + id 主键、软删(is_deleted)、revision、raw_json、时间戳 TEXT(epoch 串)。

    记录“费用确实发生但没走 Lark/Ramp 线上流程”的成本; 每行被合成为一条虚拟流程拆分计入动态成本。
    """

    def __init__(self, db: "Database"):
        self.db = db

    def list(self, org_id: str, include_deleted: bool = False) -> list:
        sql = "SELECT * FROM cloud_off_process_cost WHERE org_id=?"
        if not include_deleted:
            sql += " AND is_deleted=0"
        # ★审计第二轮复核(2026-06-21): 必须返回 **dict** 而非 sqlite3.Row。所有消费方(build_off_process_
        # synthetics / _v2_inject_off_process / _commitment_incurred_by_project)都对行调 ``r.get(...)``,
        # 而 sqlite3.Row **没有 .get()** → AttributeError 被各自 try/except 静默吞 → 无流程成本**整功能在生产里
        # 一直不生效**(有数据时注入抛错、被吞=零注入; 因真实库 0 行而从未暴露)。各处单测都传 dict 字面量,
        # 故从未触及。改在 DAO 源头转 dict, 一处修通全链。
        return [dict(r) for r in self.db.fetchall(sql + " ORDER BY id", (org_id,))]

    def get(self, org_id: str, id: str):
        return self.db.fetchone(
            "SELECT * FROM cloud_off_process_cost WHERE org_id=? AND id=?", (org_id, id)
        )

    def upsert(
        self,
        org_id: str,
        id: str = "",
        *,
        project_name=None,
        cost_code=None,
        amount=None,
        cost_item=None,
        cost_desc=None,
        vendor_id=None,
        payee=None,
        pay_date=None,
        include_in_dynamic=None,
        project_id=None,
        raw_json=None,
    ) -> str:
        # 首次创建按内容算确定性标识; 编辑回传原 id 故冻结; 全空退回 uuid4。
        # 审计 H4: 纳入 cost_item/cost_desc → 同额无收款方两笔费用(许可费 vs 检验费)得不同 id 不互相覆盖。
        kid = (
            str(id or "").strip()
            or off_process_stable_id(
                project_id, cost_code, amount, pay_date, payee, cost_item, cost_desc
            )
            or uuid.uuid4().hex
        )
        now = str(time.time())
        raw = json.dumps(raw_json or {}, ensure_ascii=False)
        # S2 集中写入闸: 无流程成本重导内容全等 → 早返不写不入队。is_deleted 不纳入比较 —— 本 upsert 的
        # ON CONFLICT **不动** is_deleted(软删行重导也不复活, 是既有语义), 故跳过与否都不改 is_deleted。
        from .services import mirror_write

        resulting = {
            "project_name": project_name,
            "cost_code": cost_code,
            "amount": amount,
            "cost_item": cost_item,
            "cost_desc": cost_desc,
            "vendor_id": vendor_id,
            "payee": payee,
            "pay_date": pay_date,
            "include_in_dynamic": include_in_dynamic,
            "project_id": project_id,
            "raw_json": raw,
        }
        skip, chash = mirror_write.evaluate_upsert(
            self.db, "cloud_off_process_cost", "org_id=? AND id=?", (org_id, kid), resulting
        )
        if skip:
            return kid
        with self.db.transaction() as conn:
            conn.execute(
                """INSERT INTO cloud_off_process_cost (id, org_id, project_name, cost_code, amount, cost_item, cost_desc, vendor_id, payee, pay_date, include_in_dynamic, project_id, created_at, updated_at, revision, is_deleted, raw_json, content_hash)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                        project_name=excluded.project_name,
                        cost_code=excluded.cost_code,
                        amount=excluded.amount,
                        cost_item=excluded.cost_item,
                        cost_desc=excluded.cost_desc,
                        vendor_id=excluded.vendor_id,
                        payee=excluded.payee,
                        pay_date=excluded.pay_date,
                        include_in_dynamic=excluded.include_in_dynamic,
                        project_id=excluded.project_id,
                        updated_at=excluded.updated_at,
                        revision=cloud_off_process_cost.revision+1,
                        raw_json=CASE WHEN excluded.raw_json IS NOT NULL THEN excluded.raw_json ELSE cloud_off_process_cost.raw_json END,
                        content_hash=excluded.content_hash""",
                (
                    kid,
                    org_id,
                    project_name,
                    cost_code,
                    amount,
                    cost_item,
                    cost_desc,
                    vendor_id,
                    payee,
                    pay_date,
                    include_in_dynamic,
                    project_id,
                    now,
                    now,
                    1,
                    0,
                    raw,
                    chash,
                ),
            )
        return kid

    def soft_delete(self, org_id: str, id: str) -> None:
        self.db.execute(
            "UPDATE cloud_off_process_cost SET is_deleted=1, deleted_at=?, updated_at=?, revision=revision+1 "
            "WHERE org_id=? AND id=?",
            (str(time.time()), str(time.time()), org_id, id),
        )

    def restore(self, org_id: str, id: str) -> None:
        self.db.execute(
            "UPDATE cloud_off_process_cost SET is_deleted=0, deleted_at=NULL, updated_at=?, revision=revision+1 "
            "WHERE org_id=? AND id=?",
            (str(time.time()), org_id, id),
        )


class CostCodeOverrideDAO:
    """科目码级覆盖 (owner 2026-06-24 大改造)。

    主键 (org_id, project_id, cost_code, field_key)。每行 = 「某项目某科目码某字段被用户手改」。
    替代旧的 settings.analysis_overrides JSON blob(无 project_id 串错隐患)。
    活跃业务字段为 {'unincurred', 'unincurred_remark'}；历史 ``incurred`` / ``*`` 项目级记录仅供审计，
    不进入计算。unincurred 只允许标准 L1/L2/L3；每一级人工值独立锁定，向上级联由共享计算器完成，
    不删除祖先或后代覆盖。本 DAO 只做基础 CRUD。

    软删 + revision + raw_json + TEXT(epoch) 时间戳, 与其它 cloud_* 同口径。
    """

    def __init__(self, db: "Database"):
        self.db = db

    def list_for_project(
        self,
        org_id: str,
        project_id: str,
        *,
        include_deleted: bool = False,
    ) -> "List[Dict]":
        sql = "SELECT * FROM cloud_cost_code_overrides WHERE org_id=? AND project_id=?"
        params: list = [org_id, project_id]
        if not include_deleted:
            sql += " AND is_deleted=0"
        sql += " ORDER BY cost_code, field_key"
        return [dict(r) for r in self.db.fetchall(sql, tuple(params))]

    def get(self, org_id: str, project_id: str, cost_code: str, field_key: str) -> "Optional[Dict]":
        row = self.db.fetchone(
            "SELECT * FROM cloud_cost_code_overrides "
            "WHERE org_id=? AND project_id=? AND cost_code=? AND field_key=?",
            (org_id, project_id, cost_code, field_key),
        )
        return dict(row) if row else None

    def upsert(
        self,
        org_id: str,
        project_id: str,
        cost_code: str,
        field_key: str,
        *,
        override_value=None,
        default_value_at_edit=None,
        reason=None,
        raw_json=None,
    ) -> None:
        now = str(time.time())
        ov = None if override_value is None else str(override_value)
        dve = None if default_value_at_edit is None else str(default_value_at_edit)
        raw = json.dumps(raw_json or {}, ensure_ascii=False)
        # S2 集中写入闸(#50 批1): 同一覆盖重写内容全等 → 早返不写、不入队、不重盖 updated_at/revision。
        # COALESCE/keep-current 列(default_value_at_edit/reason 入参为 None 时 SQL 保留现值)→ None 时**不纳入
        # 比较**(不放进 resulting, 故跳过也不改它, 语义与 COALESCE 一致); override_value/raw_json/is_deleted
        # 每次必落 → 纳入。is_deleted=0 → 现有行若是软删态会因不等而照写复活。raw_json 入参 None 时 SQL 写 '{}'
        # (非 NULL, CASE 必落)故 resulting 恒含 raw_json=raw, 与实际落地一致。
        from .services import mirror_write

        resulting = {"override_value": ov, "raw_json": raw, "is_deleted": 0}
        if dve is not None:
            resulting["default_value_at_edit"] = dve
        if reason is not None:
            resulting["reason"] = reason
        skip, chash = mirror_write.evaluate_upsert(
            self.db,
            "cloud_cost_code_overrides",
            "org_id=? AND project_id=? AND cost_code=? AND field_key=?",
            (org_id, project_id, cost_code, field_key),
            resulting,
        )
        if skip:
            return
        with self.db.transaction() as conn:
            conn.execute(
                """INSERT INTO cloud_cost_code_overrides(
                        org_id, project_id, cost_code, field_key,
                        override_value, default_value_at_edit, reason,
                        created_at, updated_at, revision, is_deleted, raw_json, content_hash
                   ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?, ?)
                   ON CONFLICT(org_id, project_id, cost_code, field_key) DO UPDATE SET
                        override_value=excluded.override_value,
                        default_value_at_edit=COALESCE(excluded.default_value_at_edit, cloud_cost_code_overrides.default_value_at_edit),
                        reason=COALESCE(excluded.reason, cloud_cost_code_overrides.reason),
                        updated_at=excluded.updated_at,
                        revision=cloud_cost_code_overrides.revision+1,
                        is_deleted=0,
                        deleted_at=NULL,
                        raw_json=CASE WHEN excluded.raw_json IS NOT NULL THEN excluded.raw_json ELSE cloud_cost_code_overrides.raw_json END,
                        content_hash=excluded.content_hash""",
                (
                    org_id,
                    project_id,
                    cost_code,
                    field_key,
                    ov,
                    dve,
                    reason,
                    now,
                    now,
                    raw,
                    chash,
                ),
            )

    def soft_delete(self, org_id: str, project_id: str, cost_code: str, field_key: str) -> bool:
        """软删一条覆盖。返回是否真的命中并改了一行(用于父级写入时判级联是否需要)。"""
        now = str(time.time())
        cur = self.db.execute(
            "UPDATE cloud_cost_code_overrides SET is_deleted=1, deleted_at=?, updated_at=?, revision=revision+1 "
            "WHERE org_id=? AND project_id=? AND cost_code=? AND field_key=? AND is_deleted=0",
            (now, now, org_id, project_id, cost_code, field_key),
        )
        try:
            return int(cur.rowcount or 0) > 0
        except Exception:
            return False

    def soft_delete_many(
        self,
        org_id: str,
        project_id: str,
        cost_codes: "Iterable[str]",
        field_key: str,
    ) -> "List[str]":
        """批量软删一组 cost_code 的同 field_key 覆盖, 返回真正命中的 cost_code 列表。

        仅供显式批量管理或历史兼容调用。当前待发生编辑不会调用它；用户清空
        待发生会在服务边界写成活跃数字 0 锁。此 DAO 方法保留软删能力，供撤销恢复
        或非待发生字段的管理操作使用。
        """
        cleared: List[str] = []
        now = str(time.time())
        with self.db.transaction() as conn:
            for code in cost_codes:
                cur = conn.execute(
                    "UPDATE cloud_cost_code_overrides SET is_deleted=1, deleted_at=?, updated_at=?, revision=revision+1 "
                    "WHERE org_id=? AND project_id=? AND cost_code=? AND field_key=? AND is_deleted=0",
                    (now, now, org_id, project_id, code, field_key),
                )
                try:
                    if int(cur.rowcount or 0) > 0:
                        cleared.append(code)
                except Exception:
                    cleared.append(code)
        return cleared

    def by_code(
        self,
        org_id: str,
        project_id: str,
        *,
        include_deleted: bool = False,
    ) -> "Dict[str, Dict[str, str]]":
        """整项目快照, 返回 ``{cost_code: {field_key: override_value}}``。

        Presenter 一次性读, 别每格 N+1 查询。值为 ``override_value`` 字符串原样(不解析数值,
        保留 _to_float 在表现层做)。软删行不出现在结果里(LWW 已收敛)。"""
        out: Dict[str, Dict[str, str]] = {}
        for row in self.list_for_project(org_id, project_id, include_deleted=include_deleted):
            code = str(row.get("cost_code") or "")
            fk = str(row.get("field_key") or "")
            val = row.get("override_value")
            if not code or not fk:
                continue
            out.setdefault(code, {})[fk] = "" if val is None else str(val)
        return out


class AICostAnalysisDAO:
    """云端 AI 造价分析结果(待确认 / 已应用 / 已弃用) + 多机同步。

    「AI 分析流程造价」对一条流程(``record_id``)产出一份拆分建议 + 造价建议 + 警告, 落进本地表
    ``ai_cost_analysis``(同步键 ``id``, 见 MIRROR_ENTITIES['ai_cost_analysis'])。汇总窗误关后可由
    ``list_pending`` 重开; 多机由镜像同步共享(A 机分析、B 机能看)。

    与其它 ``cloud_*`` 主数据同构: ``id`` uuid 主键、软删(``is_deleted``)、``revision``、时间戳 TEXT
    (``str(time.time())`` epoch 串, 供 LWW)。``status`` ∈ {pending, applied, discarded}。
    ``rows_json`` = AI 拆分行 ``[{project, code, amount, location}]`` 序列化; ``warnings_json`` = 警告列表。

    每个写方法都 ``bump revision`` + 刷新 ``updated_at`` + ``SyncQueueDAO.enqueue``。入队是「belt &
    suspenders」: outbox 触发器(``_ensure_outbox_triggers``)在武装时也会自动入队, 两路经
    ``idx_sync_queue_pending_dedup`` 折叠成一条, 不会重复推。显式入队保证**未武装的环境(如单测)**
    也能验证「每写必入队」, 并与 ``ProjectBudgetVersionDAO`` 一致。
    """

    def __init__(self, db: "Database"):
        self.db = db
        self.sync_queue = SyncQueueDAO(db)

    def _enqueue(self, org_id: str, id: str, action: str = "upsert") -> None:
        """把单行入同步队列(主键 ``id``, payload 只带 org_id + id, 抽干时按键重读权威整行)。"""
        try:
            self.sync_queue.enqueue(
                entity_type="ai_cost_analysis",
                entity_key=str(id),
                action=action,
                payload={"org_id": org_id, "id": str(id)},
            )
        except Exception as e:  # noqa: BLE001 — 入队失败不连累本地写入
            print(f"AICostAnalysisDAO enqueue warning: {e}")

    def list_pending(self, org_id: str) -> List[sqlite3.Row]:
        """待确认(status='pending' 且未删)的分析结果, 给汇总窗重开。新→旧。"""
        return self.db.fetchall(
            "SELECT * FROM ai_cost_analysis WHERE org_id=? AND status='pending' "
            "AND COALESCE(is_deleted,0)=0 ORDER BY created_at DESC, id",
            (org_id,),
        )

    def get(self, id: str) -> Optional[sqlite3.Row]:
        return self.db.fetchone(
            "SELECT * FROM ai_cost_analysis WHERE id=?", (str(id or "").strip(),)
        )

    def upsert(
        self,
        id: str = "",
        *,
        org_id: str = "local",
        record_id: Optional[int] = None,
        project_id: Optional[str] = None,
        status: str = "pending",
        reported_total: Optional[float] = None,
        rows_json: Optional[str] = None,
        advice: Optional[str] = None,
        warnings_json: Optional[str] = None,
        created_by: Optional[str] = None,
    ) -> str:
        """新增/更新一份分析结果。回传 ``id``(空则生成 uuid4)。编辑回传原 id → 冻结主键。"""
        kid = str(id or "").strip() or uuid.uuid4().hex
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO ai_cost_analysis(
                    id, org_id, record_id, project_id, status, reported_total,
                    rows_json, advice, warnings_json, created_by,
                    created_at, updated_at, revision, is_deleted, deleted_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1,0,NULL)
                ON CONFLICT(id) DO UPDATE SET
                    record_id=excluded.record_id,
                    project_id=excluded.project_id,
                    status=excluded.status,
                    reported_total=excluded.reported_total,
                    rows_json=excluded.rows_json,
                    advice=excluded.advice,
                    warnings_json=excluded.warnings_json,
                    created_by=excluded.created_by,
                    updated_at=excluded.updated_at,
                    revision=ai_cost_analysis.revision+1,
                    is_deleted=0,
                    deleted_at=NULL
                """,
                (
                    kid,
                    org_id,
                    record_id,
                    project_id,
                    status,
                    reported_total,
                    rows_json,
                    advice,
                    warnings_json,
                    created_by,
                    now,
                    now,
                ),
            )
        self._enqueue(org_id, kid, "upsert")
        return kid

    def mark_applied(self, id: str) -> None:
        """把结果标为已应用(status='applied')。bump revision + 入队。"""
        now = str(time.time())
        kid = str(id or "").strip()
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE ai_cost_analysis SET status='applied', updated_at=?, "
                "revision=revision+1 WHERE id=?",
                (now, kid),
            )
        row = self.get(kid)
        org_id = str(row["org_id"]) if row is not None else "local"
        self._enqueue(org_id, kid, "upsert")

    def soft_delete(self, id: str) -> None:
        """弃用一份结果(status='discarded' + is_deleted=1)。bump revision + 入队(action=delete)。"""
        now = str(time.time())
        kid = str(id or "").strip()
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE ai_cost_analysis SET status='discarded', is_deleted=1, deleted_at=?, "
                "updated_at=?, revision=revision+1 WHERE id=?",
                (now, now, kid),
            )
        row = self.get(kid)
        org_id = str(row["org_id"]) if row is not None else "local"
        self._enqueue(org_id, kid, "delete")


class FilterSynonymDAO:
    """组合筛选中文搜的「中文→英文」用户同义词（动态成本大改造 II, R14）。

    与代码内置种子词典(``services.filter_synonyms.SEED_SYNONYMS``)合并使用：种子随
    版本发布、稳定；本表是用户逐步丰富的增量层。一个中文词可对多个英文词(多行)。
    软删；``(org_id, zh, en)`` 逻辑唯一(经查找去重，物理主键为 UUID ``id``)。
    """

    def __init__(self, db: "Database"):
        self.db = db

    def all_synonyms(self, org_id: str) -> "Dict[str, List[str]]":
        out: Dict[str, List[str]] = {}
        for r in self.db.fetchall(
            "SELECT zh, en FROM cloud_filter_synonyms "
            "WHERE org_id=? AND COALESCE(is_deleted,0)=0 ORDER BY zh, en",
            (org_id,),
        ):
            zh = str(r["zh"] or "").strip()
            en = str(r["en"] or "").strip()
            if not zh or not en:
                continue
            out.setdefault(zh, [])
            if en not in out[zh]:
                out[zh].append(en)
        return out

    def upsert(
        self, org_id: str, zh: str, en: str, *, weight: float = 1.0, source: str = "manual"
    ) -> str:
        import uuid

        now = str(time.time())
        z = str(zh or "").strip()
        e = str(en or "").strip()
        existing = self.db.fetchone(
            "SELECT id FROM cloud_filter_synonyms WHERE org_id=? AND zh=? AND en=?",
            (org_id, z, e),
        )
        sid = str(existing["id"]) if existing is not None else uuid.uuid4().hex
        # S2 集中写入闸(#50 批2): 同一同义词内容全等重写 → 早返不写/不入队/不重盖 + 顺手存 content_hash。
        # 业务列 = zh/en/weight/source/is_deleted(zh/en 对给定 id 恒定; is_deleted=0 → 软删态因不等而复活)。
        from .services import mirror_write

        resulting = {
            "zh": z,
            "en": e,
            "weight": float(weight),
            "source": source,
            "is_deleted": 0,
        }
        skip, chash = mirror_write.evaluate_upsert(
            self.db, "cloud_filter_synonyms", "org_id=? AND id=?", (org_id, sid), resulting
        )
        if skip:
            return sid
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO cloud_filter_synonyms(
                    id, org_id, zh, en, weight, source,
                    created_at, updated_at, revision, is_deleted, deleted_at, content_hash
                ) VALUES(?,?,?,?,?,?,?,?,1,0,NULL,?)
                ON CONFLICT(id) DO UPDATE SET
                    weight=excluded.weight,
                    source=excluded.source,
                    updated_at=excluded.updated_at,
                    revision=cloud_filter_synonyms.revision+1,
                    is_deleted=0, deleted_at=NULL, content_hash=excluded.content_hash
                """,
                (sid, org_id, z, e, float(weight), source, now, now, chash),
            )
        return sid

    def soft_delete(self, org_id: str, zh: str, en: str) -> None:
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE cloud_filter_synonyms SET is_deleted=1, deleted_at=?, updated_at=?, "
                "revision=revision+1 WHERE org_id=? AND zh=? AND en=?",
                (now, now, org_id, str(zh or "").strip(), str(en or "").strip()),
            )


# Sentinel for ``update_current`` so callers can distinguish "leave unchanged"
# (param omitted) from "set to NULL" (param passed as None) — clearing the
# 汇总行 must be able to wipe ``budget_amount`` back to empty.
_UNSET = object()


class CostSnapshotDAO:
    """成本拍照(大改造III D 批): 冻结某项目某时点的成本汇总。**不可变**——只增、只软删,
    永不改已存快照(决策3: 已生成的拍照定格不变)。``snapshot_json`` 由控制器在拍照时把
    成本汇总(逐码 预算/已发生/动态 + 合计)序列化存入; 报告据历次拍照对比生成。"""

    def __init__(self, db: "Database"):
        self.db = db

    def create_snapshot(
        self,
        org_id: str,
        *,
        project_id: str,
        snapshot_json: str,
        label: str = "",
        budget_version_id: str = "",
        author: str = "",
        total_budget: Optional[float] = None,
        total_dynamic: Optional[float] = None,
        created_at: Optional[str] = None,
    ) -> str:
        """新建一条不可变成本拍照, 返回其 id。``created_at`` 缺省取当前时间(可传入显式时间戳,
        供历次趋势排序/测试用)。"""
        import uuid

        now = str(created_at) if created_at else str(time.time())
        sid = uuid.uuid4().hex
        self.db.execute(
            """
            INSERT INTO cloud_cost_snapshots(
                id, org_id, project_id, label, snapshot_json, budget_version_id, author,
                total_budget, total_dynamic, created_at, updated_at, revision, is_deleted, deleted_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,1,0,NULL)
            """,
            (
                sid,
                org_id,
                str(project_id or ""),
                str(label or ""),
                str(snapshot_json or ""),
                str(budget_version_id or ""),
                str(author or ""),
                None if total_budget is None else float(total_budget),
                None if total_dynamic is None else float(total_dynamic),
                now,
                now,
            ),
        )
        return sid

    def list_snapshots(
        self, org_id: str, *, project_id: Optional[str] = None, include_deleted: bool = False
    ) -> List[sqlite3.Row]:
        """某 org(可限项目)的历次拍照, 最新在前。"""
        sql = "SELECT * FROM cloud_cost_snapshots WHERE org_id=?"
        params: List[object] = [org_id]
        if project_id is not None:
            sql += " AND COALESCE(project_id,'')=?"
            params.append(str(project_id))
        if not include_deleted:
            sql += " AND COALESCE(is_deleted,0)=0"
        sql += " ORDER BY created_at DESC, id DESC"
        return self.db.fetchall(sql, tuple(params))

    def get_snapshot(self, snapshot_id: str) -> Optional[sqlite3.Row]:
        rows = self.db.fetchall(
            "SELECT * FROM cloud_cost_snapshots WHERE id=?", (str(snapshot_id),)
        )
        return rows[0] if rows else None

    def soft_delete_snapshot(self, org_id: str, snapshot_id: str) -> None:
        now = str(time.time())
        self.db.execute(
            "UPDATE cloud_cost_snapshots SET is_deleted=1, deleted_at=?, updated_at=?, "
            "revision=revision+1 WHERE org_id=? AND id=?",
            (now, now, org_id, str(snapshot_id)),
        )


class ReportVersionDAO:
    """成本报告版本(大改造III 反馈6): 把生成的「动态成本报告 / 成本后评估」缓存进 cloud_report_versions
    (云端同步表 → 即「上传云端」)。存 标题/生成时间/版本/编制人 + 报告 HTML(raw_json.html)。

    与拍照一样不改已存版本——只增、只软删, 历次报告留痕可回看。"""

    def __init__(self, db: "Database"):
        self.db = db

    def create_version(
        self,
        org_id: str,
        *,
        report_type: str,
        title: str,
        html: str,
        generated_by: str = "",
        scope_type: str = "project",
        scope_key: str = "",
        period_key: str = "",
        generated_at: Optional[str] = None,
        extra: Optional[dict] = None,
    ) -> str:
        """新建一条报告版本, 返回 id。``report_type`` ∈ {"dynamic","post_eval"}; ``html`` = 报告正文
        (预览=导出零差异的单一来源); ``extra`` 合并进 raw_json(如对比的快照 id/预算版本)。"""
        import json
        import uuid

        now = str(generated_at) if generated_at else str(time.time())
        rid = uuid.uuid4().hex
        payload = {"title": str(title or ""), "html": str(html or "")}
        if extra:
            payload.update(extra)
        self.db.execute(
            """
            INSERT INTO cloud_report_versions(
                id, org_id, report_type, scope_type, scope_key, period_key,
                generated_by, generated_at, created_at, updated_at, revision, is_deleted,
                deleted_at, raw_json
            ) VALUES(?,?,?,?,?,?,?,?,?,?,1,0,NULL,?)
            """,
            (
                rid,
                org_id,
                str(report_type or ""),
                str(scope_type or ""),
                str(scope_key or ""),
                str(period_key or ""),
                str(generated_by or ""),
                now,
                now,
                now,
                json.dumps(payload, ensure_ascii=False),
            ),
        )
        return rid

    def list_versions(
        self, org_id: str, *, report_type: Optional[str] = None, include_deleted: bool = False
    ) -> List[sqlite3.Row]:
        """某 org(可限报告类型)的历次报告版本, 最新在前。"""
        sql = "SELECT * FROM cloud_report_versions WHERE org_id=?"
        params: List[object] = [org_id]
        if report_type is not None:
            sql += " AND COALESCE(report_type,'')=?"
            params.append(str(report_type))
        if not include_deleted:
            sql += " AND COALESCE(is_deleted,0)=0"
        sql += " ORDER BY generated_at DESC, id DESC"
        return self.db.fetchall(sql, tuple(params))

    def get_version(self, version_id: str) -> Optional[sqlite3.Row]:
        rows = self.db.fetchall(
            "SELECT * FROM cloud_report_versions WHERE id=?", (str(version_id),)
        )
        return rows[0] if rows else None

    def soft_delete_version(self, org_id: str, version_id: str) -> None:
        now = str(time.time())
        self.db.execute(
            "UPDATE cloud_report_versions SET is_deleted=1, deleted_at=?, updated_at=?, "
            "revision=revision+1 WHERE org_id=? AND id=?",
            (now, now, org_id, str(version_id)),
        )


class ProjectBudgetVersionDAO:
    """Per-project budget version snapshots for the 项目预算 工作簿 (Feature 2).

    Each row is one imported version of a project's budget, holding a JSON
    snapshot of the ORIGINAL sheet (rows × original columns) plus metadata
    (column-label map, header row, summary row index, per-row recognition) — rich
    enough to fully re-render any historical version. ``is_current=1`` marks the
    version shown on the tab; re-import flips the old one to history. Tabs live in
    ``cloud_project_budget_tabs`` (soft-deletable, ordered). The tested Phase-7
    ``cloud_budget_*`` tables are left untouched.
    """

    def __init__(self, db: "Database"):
        self.db = db
        self.sync_queue = SyncQueueDAO(db)  # 全量上云: 预算版本/标签镜像同步

    def _enqueue_project(self, org_id: str, project_id: str) -> None:
        """把该项目全部预算版本行 + 标签行入队镜像同步(导入/编辑/设当前/删标签 都调,
        因 set_current 等会改多行 is_current → 整项目重入队最稳)。云端未配置时队列照排, 联网后抽干。"""
        try:
            for r in self.db.fetchall(
                "SELECT version_id FROM cloud_project_budget_versions WHERE org_id=? AND project_id=?",
                (org_id, project_id),
            ):
                vid = str(r["version_id"])
                self.sync_queue.enqueue(
                    entity_type="budget_version",
                    entity_key=f"{project_id}:{vid}",
                    action="upsert",
                    payload={"org_id": org_id, "project_id": project_id, "version_id": vid},
                )
            self.sync_queue.enqueue(
                entity_type="budget_tab",
                entity_key=str(project_id),
                action="upsert",
                payload={"org_id": org_id, "project_id": project_id},
            )
        except Exception as e:  # noqa: BLE001 — 入队失败不连累本地写入
            print(f"ProjectBudgetVersionDAO enqueue warning: {e}")

    def list_tabs(self, org_id: str) -> List[sqlite3.Row]:
        return self.db.fetchall(
            "SELECT project_id, tab_alias, tab_order FROM cloud_project_budget_tabs "
            "WHERE org_id=? AND COALESCE(is_deleted,0)=0 ORDER BY tab_order, project_id",
            (org_id,),
        )

    def current_for_project(self, org_id: str, project_id: str) -> Optional[sqlite3.Row]:
        return self.db.fetchone(
            "SELECT * FROM cloud_project_budget_versions WHERE org_id=? AND project_id=? "
            "AND is_current=1 AND COALESCE(is_deleted,0)=0",
            (org_id, project_id),
        )

    def current_for_projects(self, org_id: str, project_ids) -> Dict[str, sqlite3.Row]:
        """批量取多项目「当前预算版本」(卡顿·修#9.2: 替代逐 pid ``current_for_project`` 的 N+1)。

        返回 ``{project_id: row}``; 没有当前版本 / 被软删的项目不出现在 dict 里。
        **算法等价**: WHERE 条件与 ``current_for_project`` 逐字相同(``is_current=1`` + 未软删),
        只是把 N 条单项目查询合并成 ⌈N/800⌉ 条 IN-list 查询。``is_current`` 在每个项目内唯一
        (``add_version`` 设新版本 current 时把旧版翻 history), 故同 pid 至多一行; 防御性地
        「首行优先」与 ``fetchone`` 行为一致。``COSTFLOW_BATCH_DB_PREFETCH=0`` 时逐条回退,
        与老路径逐字节相同。"""
        out: Dict[str, sqlite3.Row] = {}
        pids = [str(p) for p in (project_ids or [])]
        if not pids:
            return out
        if not _BATCH_DB_PREFETCH:
            for pid in pids:
                if pid in out:
                    continue
                r = self.current_for_project(org_id, pid)
                if r is not None:
                    out[pid] = r
            return out
        for chunk in _chunks(pids):
            placeholders = ",".join("?" * len(chunk))
            rows = self.db.fetchall(
                f"SELECT * FROM cloud_project_budget_versions WHERE org_id=? "
                f"AND project_id IN ({placeholders}) AND is_current=1 AND COALESCE(is_deleted,0)=0",
                (org_id, *chunk),
            )
            for r in rows:
                pid = str(r["project_id"])
                if pid not in out:  # 首行优先, 与 fetchone 一致(唯一性下即唯一行)
                    out[pid] = r
        return out

    def history_for_project(self, org_id: str, project_id: str) -> List[sqlite3.Row]:
        return self.db.fetchall(
            "SELECT * FROM cloud_project_budget_versions WHERE org_id=? AND project_id=? "
            "AND COALESCE(is_deleted,0)=0 ORDER BY imported_at DESC, version_id DESC",
            (org_id, project_id),
        )

    def get_version(self, org_id: str, project_id: str, version_id: str) -> Optional[sqlite3.Row]:
        return self.db.fetchone(
            "SELECT * FROM cloud_project_budget_versions "
            "WHERE org_id=? AND project_id=? AND version_id=?",
            (org_id, project_id, version_id),
        )

    def add_version(self, org_id: str, project_id: str, version: dict) -> str:
        """Insert a new version as current (old → history) and ensure the tab.

        ``version`` keys: version_id, imported_at, imported_by, budget_amount,
        source_file_name, source_sheet_name, header_row_number, summary_row_index,
        original_columns(list), snapshot(list[list]), column_label_map(dict),
        recognized(dict), tab_alias(optional)."""
        import hashlib

        now = str(time.time())
        v = version
        # 内容指纹 = 原表快照 + 列标签 + 汇总行 (与字典识别无关, 只看导入的预算本身)。
        snap_json = json.dumps(v.get("snapshot") or {}, ensure_ascii=False, sort_keys=True)
        clm_json = json.dumps(v.get("column_label_map") or {}, ensure_ascii=False, sort_keys=True)
        content_hash = hashlib.sha256(
            f"{snap_json}|{clm_json}|{v.get('summary_row_index')}".encode()
        ).hexdigest()
        # 同一项目重复导入: 预算内容与当前版本完全相同 → 不另存历史版本(owner 要求)。
        current = self.current_for_project(org_id, project_id)
        if current is not None:
            try:
                cur_meta = json.loads(current["raw_json"] or "{}")
            except (TypeError, ValueError):
                cur_meta = {}
            if isinstance(cur_meta, dict) and cur_meta.get("content_hash") == content_hash:
                return str(current["version_id"])
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE cloud_project_budget_versions SET is_current=0, updated_at=? "
                "WHERE org_id=? AND project_id=? AND is_current=1",
                (now, org_id, project_id),
            )
            conn.execute(
                """
                INSERT INTO cloud_project_budget_versions(
                    org_id, project_id, version_id, imported_at, imported_by, budget_amount,
                    source_file_name, source_sheet_name, header_row_number, summary_row_index,
                    summary_row_manual,
                    original_columns_json, snapshot_json, column_label_map_json, recognized_json,
                    is_current, created_at, updated_at, revision, is_deleted, deleted_at, raw_json
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,1,0,NULL,?)
                """,
                (
                    org_id,
                    project_id,
                    str(v["version_id"]),
                    str(v.get("imported_at") or now),
                    str(v.get("imported_by") or ""),
                    v.get("budget_amount"),
                    str(v.get("source_file_name") or ""),
                    str(v.get("source_sheet_name") or ""),
                    int(v.get("header_row_number") or 0),
                    int(v.get("summary_row_index", -1)),
                    int(bool(v.get("summary_row_manual", 0))),
                    json.dumps(v.get("original_columns") or [], ensure_ascii=False),
                    json.dumps(v.get("snapshot") or [], ensure_ascii=False),
                    json.dumps(v.get("column_label_map") or {}, ensure_ascii=False),
                    json.dumps(v.get("recognized") or {}, ensure_ascii=False),
                    now,
                    now,
                    json.dumps({"content_hash": content_hash}, ensure_ascii=False),
                ),
            )
            existing = conn.execute(
                "SELECT project_id FROM cloud_project_budget_tabs WHERE org_id=? AND project_id=?",
                (org_id, project_id),
            ).fetchone()
            alias = v.get("tab_alias")
            if existing is None:
                row = conn.execute(
                    "SELECT COALESCE(MAX(tab_order),-1)+1 AS nxt "
                    "FROM cloud_project_budget_tabs WHERE org_id=?",
                    (org_id,),
                ).fetchone()
                conn.execute(
                    "INSERT INTO cloud_project_budget_tabs(org_id, project_id, tab_alias, "
                    "tab_order, is_deleted, created_at, updated_at, revision) VALUES(?,?,?,?,0,?,?,1)",
                    (org_id, project_id, str(alias or ""), int(row["nxt"] if row else 0), now, now),
                )
            else:
                conn.execute(
                    "UPDATE cloud_project_budget_tabs SET is_deleted=0, deleted_at=NULL, "
                    "updated_at=?, revision=revision+1 WHERE org_id=? AND project_id=?",
                    (now, org_id, project_id),
                )
                if alias is not None:
                    conn.execute(
                        "UPDATE cloud_project_budget_tabs SET tab_alias=? "
                        "WHERE org_id=? AND project_id=?",
                        (str(alias), org_id, project_id),
                    )
        self._enqueue_project(org_id, project_id)
        return str(v["version_id"])

    def set_current(self, org_id: str, project_id: str, version_id: str) -> bool:
        """把某个历史版本提升为当前执行版(owner 需求5)。

        将该项目所有版本 is_current 置 0, 再把目标 version_id 置 1。下游视图
        (current_for_project / _v2_load_project_budgets_by_code 等动态成本视图)都按
        is_current=1 取数, 故设当前后其它界面自动引用这一版。目标不存在/已软删 → 返回
        False(不改动)。"""
        now = str(time.time())
        with self.db.transaction() as conn:
            target = conn.execute(
                "SELECT version_id FROM cloud_project_budget_versions "
                "WHERE org_id=? AND project_id=? AND version_id=? AND COALESCE(is_deleted,0)=0",
                (org_id, project_id, version_id),
            ).fetchone()
            if target is None:
                return False
            conn.execute(
                "UPDATE cloud_project_budget_versions SET is_current=0, updated_at=?, "
                "revision=revision+1 WHERE org_id=? AND project_id=? AND is_current=1",
                (now, org_id, project_id),
            )
            conn.execute(
                "UPDATE cloud_project_budget_versions SET is_current=1, updated_at=?, "
                "revision=revision+1 WHERE org_id=? AND project_id=? AND version_id=?",
                (now, org_id, project_id, version_id),
            )
        self._enqueue_project(org_id, project_id)
        return True

    def update_current(
        self,
        org_id: str,
        project_id: str,
        *,
        snapshot=None,
        recognized=None,
        column_label_map=None,
        summary_row_index=None,
        budget_amount=_UNSET,
        header_row_number=None,
        summary_row_manual=None,
    ) -> bool:
        """In-place edit of the CURRENT version (cell edits / label / summary-row changes).

        Editing does NOT create a new version (re-import does)."""
        cur = self.current_for_project(org_id, project_id)
        if cur is None:
            return False
        now = str(time.time())
        sets = ["updated_at=?", "revision=revision+1"]
        params: list = [now]
        if snapshot is not None:
            sets.append("snapshot_json=?")
            params.append(json.dumps(snapshot, ensure_ascii=False))
        if recognized is not None:
            sets.append("recognized_json=?")
            params.append(json.dumps(recognized, ensure_ascii=False))
        if column_label_map is not None:
            sets.append("column_label_map_json=?")
            params.append(json.dumps(column_label_map, ensure_ascii=False))
        if summary_row_index is not None:
            sets.append("summary_row_index=?")
            params.append(int(summary_row_index))
        if summary_row_manual is not None:
            sets.append("summary_row_manual=?")
            params.append(int(bool(summary_row_manual)))
        if budget_amount is not _UNSET:
            sets.append("budget_amount=?")
            params.append(budget_amount)
        if header_row_number is not None:
            sets.append("header_row_number=?")
            params.append(int(header_row_number))
        params += [org_id, project_id, str(cur["version_id"])]
        with self.db.transaction() as conn:
            conn.execute(
                f"UPDATE cloud_project_budget_versions SET {', '.join(sets)} "
                "WHERE org_id=? AND project_id=? AND version_id=?",
                params,
            )
        self._enqueue_project(org_id, project_id)
        return True

    def soft_delete_tab(self, org_id: str, project_id: str) -> None:
        """Hide a project's tab (history kept; recoverable via :meth:`restore_tab`)."""
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE cloud_project_budget_tabs SET is_deleted=1, deleted_at=?, "
                "updated_at=?, revision=revision+1 WHERE org_id=? AND project_id=?",
                (now, now, org_id, project_id),
            )
        self._enqueue_project(org_id, project_id)

    def restore_tab(self, org_id: str, project_id: str) -> None:
        """Un-hide a previously soft-deleted tab (all its versions are intact)."""
        now = str(time.time())
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE cloud_project_budget_tabs SET is_deleted=0, deleted_at=NULL, "
                "updated_at=?, revision=revision+1 WHERE org_id=? AND project_id=?",
                (now, org_id, project_id),
            )
        self._enqueue_project(org_id, project_id)

    def deleted_tabs(self, org_id: str) -> List[sqlite3.Row]:
        """Soft-deleted tabs (for the「恢复已删标签」picker)。

        ``tab_alias IS NOT NULL`` 排除 :meth:`hard_delete_tab` 留下的最小同步 tombstone(无别名、无版本),
        否则它们会被列进恢复列表、误恢复成空预算。"""
        return self.db.fetchall(
            "SELECT project_id, tab_alias, tab_order FROM cloud_project_budget_tabs "
            "WHERE org_id=? AND COALESCE(is_deleted,0)=1 AND tab_alias IS NOT NULL "
            "ORDER BY tab_order, project_id",
            (org_id,),
        )

    def hard_delete_tab(self, org_id: str, project_id: str) -> None:
        """真删除一个项目的全部预算(标签 + 所有版本快照): 本地物理删除 + **为同步留软删 tombstone**。

        与 :meth:`soft_delete_tab`(只置 is_deleted=1, 可 restore) 区别: 此处把本地行物理 ``DELETE``
        (真删除、本地不可恢复)。但若只物理删, 别机此前已 pull 到的预算会残留(删了没同步)——owner
        2026-06-21 同步验收必修: 删前捕获键+版本号, 删后为每个键插一条 ``is_deleted=1`` 的最小 tombstone
        行(触发器据此入队 delete → 别机据此删之)。tombstone 行 ``tab_alias`` 为空 → :meth:`deleted_tabs`
        恢复列表会排除它, 不会被误恢复。``revision`` 用旧版+1 赢 OCC。"""
        now = str(time.time())
        with self.db.transaction() as conn:
            vers = conn.execute(
                "SELECT version_id, revision FROM cloud_project_budget_versions "
                "WHERE org_id=? AND project_id=? AND COALESCE(is_deleted,0)=0",
                (org_id, project_id),
            ).fetchall()
            tab = conn.execute(
                "SELECT revision FROM cloud_project_budget_tabs "
                "WHERE org_id=? AND project_id=? AND COALESCE(is_deleted,0)=0",
                (org_id, project_id),
            ).fetchone()
            # cloud_budget_rows 按 project_id 存(无 version_id), 一并删 + 留 tombstone, 否则别机残留
            # 这些预算明细行(下次 pull 复活)。主键=id。
            brows = conn.execute(
                "SELECT id, revision FROM cloud_budget_rows "
                "WHERE org_id=? AND project_id=? AND COALESCE(is_deleted,0)=0",
                (org_id, project_id),
            ).fetchall()
            conn.execute(
                "DELETE FROM cloud_project_budget_versions WHERE org_id=? AND project_id=?",
                (org_id, project_id),
            )
            conn.execute(
                "DELETE FROM cloud_project_budget_tabs WHERE org_id=? AND project_id=?",
                (org_id, project_id),
            )
            conn.execute(
                "DELETE FROM cloud_budget_rows WHERE org_id=? AND project_id=?",
                (org_id, project_id),
            )
            for v in vers:  # 每个版本键留 tombstone
                conn.execute(
                    "INSERT INTO cloud_project_budget_versions"
                    "(org_id, project_id, version_id, updated_at, revision, is_deleted) "
                    "VALUES(?,?,?,?,?,1)",
                    (org_id, project_id, str(v["version_id"]), now, int(v["revision"] or 0) + 1),
                )
            if tab is not None:  # 标签键留 tombstone(无 alias → 不进恢复列表)
                conn.execute(
                    "INSERT INTO cloud_project_budget_tabs"
                    "(org_id, project_id, updated_at, revision, is_deleted) VALUES(?,?,?,?,1)",
                    (org_id, project_id, now, int(tab["revision"] or 0) + 1),
                )
            for br in brows:  # 每个预算明细行键(id)留 tombstone(scope_cost_code NOT NULL → 占位 '')
                conn.execute(
                    "INSERT INTO cloud_budget_rows"
                    "(id, org_id, project_id, scope_cost_code, updated_at, revision, is_deleted) "
                    "VALUES(?,?,?,'',?,?,1)",
                    (str(br["id"]), org_id, project_id, now, int(br["revision"] or 0) + 1),
                )

    def rename_tab(self, org_id: str, project_id: str, new_project_id: str, new_alias=None) -> bool:
        """Re-match a tab to ANOTHER project (owner decision #9: 重命名=重匹配到另一项目).

        Moves every version + the tab from ``project_id`` to ``new_project_id``. To stay
        non-destructive this is only allowed when the target has **no budget data at all**
        (you mis-matched and want to move it to the right, still-empty project); if the
        target already owns budget versions this refuses (returns ``False``) and the caller
        explains. UUID version_ids make the move collision-free.
        """
        if not new_project_id or new_project_id == project_id:
            return False
        exists = self.db.fetchone(
            "SELECT 1 FROM cloud_project_budget_versions WHERE org_id=? AND project_id=? LIMIT 1",
            (org_id, new_project_id),
        )
        if exists is not None:
            return False  # target already has budget — caller shows a message
        now = str(time.time())
        with self.db.transaction() as conn:
            # 审计 H4: 就地改主键(project_id OLD→NEW)无墓碑 → 别机旧 pid 残留孤儿(converge 只增不删, 不自愈)。
            # 先抓旧项目的版本键 + 标签版本号, 移动后为旧键留软删 tombstone。
            _old_vers = conn.execute(
                "SELECT version_id, revision FROM cloud_project_budget_versions "
                "WHERE org_id=? AND project_id=?",
                (org_id, project_id),
            ).fetchall()
            _old_tab = conn.execute(
                "SELECT revision FROM cloud_project_budget_tabs WHERE org_id=? AND project_id=?",
                (org_id, project_id),
            ).fetchone()
            # 审计 #5(2026-06-21): 占据目标 PK 的旧标签行(通常是已软删 tombstone)此前被**硬 DELETE 无墓碑**,
            # 且移动后的标签 revision=旧标签+1 可能 <= 这个 leftover 的 revision → 推上服务器被 OCC(new<=old)
            # 静默拒, 别机的目标 PK 仍是那条 is_deleted=1 旧行 → 改名后的标签在别机显示为「已删除」。修法: 先抓
            # leftover 的 revision, 让移动后的标签 revision = max(旧标签, leftover) + 1 单调越过它必赢 OCC。
            _leftover_tab = conn.execute(
                "SELECT revision FROM cloud_project_budget_tabs WHERE org_id=? AND project_id=?",
                (org_id, new_project_id),
            ).fetchone()
            _moved_tab_rev = (
                max(
                    int(_old_tab["revision"] or 0) if _old_tab is not None else 0,
                    int(_leftover_tab["revision"] or 0) if _leftover_tab is not None else 0,
                )
                + 1
            )
            # free any leftover (e.g. soft-deleted) tab row occupying the target PK
            conn.execute(
                "DELETE FROM cloud_project_budget_tabs WHERE org_id=? AND project_id=?",
                (org_id, new_project_id),
            )
            conn.execute(
                "UPDATE cloud_project_budget_versions SET project_id=?, updated_at=? "
                "WHERE org_id=? AND project_id=?",
                (new_project_id, now, org_id, project_id),
            )
            conn.execute(
                "UPDATE cloud_project_budget_tabs SET project_id=?, tab_alias=?, "
                "is_deleted=0, deleted_at=NULL, updated_at=?, revision=? "
                "WHERE org_id=? AND project_id=?",
                (new_project_id, str(new_alias or ""), now, _moved_tab_rev, org_id, project_id),
            )
            # 预算明细行(id 主键)随项目搬: 就地改 project_id, id 不变 → 触发器入队 upsert, 无孤儿(否则
            # 明细行留在旧项目、与搬走的标签脱钩)。
            conn.execute(
                "UPDATE cloud_budget_rows SET project_id=?, updated_at=?, revision=revision+1 "
                "WHERE org_id=? AND project_id=?",
                (new_project_id, now, org_id, project_id),
            )
            # 旧项目的版本/标签键留软删 tombstone(触发器入队 delete → 别机据此删旧孤儿)。
            for _v in _old_vers:
                conn.execute(
                    "INSERT INTO cloud_project_budget_versions"
                    "(org_id, project_id, version_id, updated_at, revision, is_deleted) "
                    "VALUES(?,?,?,?,?,1)",
                    (org_id, project_id, str(_v["version_id"]), now, int(_v["revision"] or 0) + 1),
                )
            if _old_tab is not None:
                conn.execute(
                    "INSERT INTO cloud_project_budget_tabs"
                    "(org_id, project_id, updated_at, revision, is_deleted) VALUES(?,?,?,?,1)",
                    (org_id, project_id, now, int(_old_tab["revision"] or 0) + 1),
                )
        # 移动后的目标项目重入队(触发器已自动入队, 这条是过渡期安全网)。
        self._enqueue_project(org_id, new_project_id)
        return True


class SyncQueueDAO:
    """Local-first queue for writes that must later sync to Supabase."""

    def __init__(self, db: Database):
        self.db = db

    def enqueue(
        self,
        *,
        entity_type: str,
        entity_key: str,
        action: str,
        payload: Dict[str, object],
    ) -> int:
        now = time.time()
        # 入队折叠: 同一 (entity_type, entity_key) 待推只留最新一条(部分唯一索引
        # idx_sync_queue_pending_dedup)。手动入队与触发器入队由此天然去重, 队列有界、不卡。
        cur = self.db.execute(
            """
            INSERT INTO sync_queue(
                entity_type, entity_key, action, payload_json, status,
                attempts, created_at, updated_at
            ) VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(entity_type, entity_key) WHERE status='pending'
            DO UPDATE SET action=excluded.action, payload_json=excluded.payload_json,
                         updated_at=excluded.updated_at, attempts=0, last_error=NULL
            """,
            (
                entity_type,
                entity_key,
                action,
                json.dumps(
                    self._payload_with_change_envelope(
                        entity_type=entity_type,
                        entity_key=entity_key,
                        action=action,
                        payload=payload,
                    ),
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                "pending",
                0,
                now,
                now,
            ),
        )
        return int(cur.lastrowid)

    @staticmethod
    def _payload_with_change_envelope(
        *,
        entity_type: str,
        entity_key: str,
        action: str,
        payload: Dict[str, object],
    ) -> Dict[str, object]:
        try:
            from costflow.services.business_edit_service import ensure_change_envelope_payload

            return ensure_change_envelope_payload(
                payload,
                entity_type=entity_type,
                entity_key=entity_key,
                action=action,
                source_module="costflow.db.SyncQueueDAO.enqueue",
            )
        except Exception:
            return dict(payload or {})

    def pending(self, *, limit: int = 100) -> List[Dict[str, object]]:
        rows = self.db.fetchall(
            """
            SELECT * FROM sync_queue
            WHERE status='pending'
            ORDER BY created_at ASC, id ASC
            LIMIT ?
            """,
            (limit,),
        )
        return [self._row_to_dict(row) for row in rows]

    def mark_failed(self, queue_id: int, error: str) -> None:
        self.db.execute(
            """
            UPDATE sync_queue SET
                attempts=attempts + 1,
                last_error=?,
                updated_at=?
            WHERE id=?
            """,
            (error, time.time(), queue_id),
        )

    def mark_done(self, queue_id: int) -> None:
        self.db.execute(
            "UPDATE sync_queue SET status='done', updated_at=? WHERE id=?",
            (time.time(), queue_id),
        )

    def mark_done_for_entity(self, entity_type: str, entity_key: str) -> int:
        """Retire pending writes for one entity key after cloud-authoritative convergence."""
        cur = self.db.execute(
            """
            UPDATE sync_queue SET status='done', updated_at=?
            WHERE entity_type=? AND entity_key=? AND status='pending'
            """,
            (time.time(), entity_type, entity_key),
        )
        return int(cur.rowcount or 0)

    def mark_dead(self, queue_id: int, error: str = "") -> None:
        """试满 MAX_ATTEMPTS 仍失败的「毒丸」项 → 终态 ``dead``(同步硬化B6)。

        否则它永远停在 ``pending``, 每个同步周期被重扫、且它那条改动**永远同步不出去**还无人知晓。
        置 dead 后离开 pending 扫描; ``dead_count`` 供管理面板报警, ``purge_terminal`` 定期清。

        ★S4(2026-06-26 审计): **保留 mark_failed 已存的真实推送错误**(RLS/FK/网络等具体 HTTP 错), 不被
        本次置 dead 的兜底泛词(如 'exceeded MAX_ATTEMPTS')覆盖 —— 否则「同步失败」面板只显无用泛词、查不到
        真因。``COALESCE(NULLIF(last_error,''), NULLIF(?,''), 'dead')``: 已有真因则留它, 否则用传入文案, 再否则
        'dead'。(毒丸项达上限前必经多次 mark_failed, 故 last_error 通常已是真因。)"""
        self.db.execute(
            "UPDATE sync_queue SET status='dead', "
            "last_error=COALESCE(NULLIF(last_error,''), NULLIF(?,''), 'dead'), "
            "updated_at=? WHERE id=?",
            (error, time.time(), queue_id),
        )

    def dead_count(self) -> int:
        """卡死(dead)的同步项数 —— 非 0 说明有改动同步不出去, 该提醒管理员。"""
        row = self.db.fetchone("SELECT COUNT(*) AS n FROM sync_queue WHERE status='dead'")
        return int(row["n"]) if row else 0

    def dead_items(self, *, limit: int = 500) -> List[Dict[str, object]]:
        """卡死项列表(给「同步失败」面板看): 位置(实体类型+键)+失败真因+尝试次数+时间。最久先列。"""
        rows = self.db.fetchall(
            """
            SELECT id, entity_type, entity_key, action, attempts, last_error, updated_at
            FROM sync_queue WHERE status='dead'
            ORDER BY updated_at ASC, id ASC LIMIT ?
            """,
            (int(limit),),
        )
        return [{key: row[key] for key in row.keys()} for row in rows]

    def retry_dead(self) -> int:
        """把全部卡死(dead)项复活成 pending(attempts 归零、清旧错), 下个同步周期重推。返回复活条数。

        S4(owner 2026-06-26 审计 H1): dead 原本永不再试 → 改动永久遗漏。提供用户「重试全部」逃生入口。"""
        cur = self.db.execute(
            "UPDATE sync_queue SET status='pending', attempts=0, last_error=NULL, updated_at=? "
            "WHERE status='dead'",
            (time.time(),),
        )
        return int(cur.rowcount or 0)

    def purge_terminal(self, *, older_than_seconds: float = 7 * 24 * 3600) -> int:
        """删掉早于 N 秒的**已完成**(done)行, 防队列无界增长。返回删除条数。

        ★S4(owner 审计 H1): **dead 不再被自动清** —— dead 代表「改动同步不出去」的真实未决问题,
        7 天清掉会连「曾有东西没传出去」的痕迹都抹了。dead 保留到用户在「同步失败」面板重试/确认。"""
        cutoff = time.time() - max(0.0, float(older_than_seconds))
        cur = self.db.execute(
            "DELETE FROM sync_queue WHERE status='done' AND updated_at < ?",
            (cutoff,),
        )
        return int(cur.rowcount or 0)

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> Dict[str, object]:
        out = {key: row[key] for key in row.keys()}
        try:
            out["payload"] = json.loads(row["payload_json"] or "{}")
        except json.JSONDecodeError:
            out["payload"] = {}
        return out


class AuditLogDAO:
    """Append-only business audit log for user and sync-visible changes."""

    def __init__(self, db: Database):
        self.db = db

    def append(
        self,
        *,
        entity_type: str,
        entity_key: str,
        action: str,
        field_key: str = "",
        old_value: str = "",
        new_value: str = "",
        source_window: str = "",
        created_by: str = "",
        project_id: str = "",
        project_name: str = "",
        payload: Optional[Dict[str, object]] = None,
    ) -> int:
        cur = self.db.execute(
            """
            INSERT INTO audit_log(
                entity_type, entity_key, field_key, old_value, new_value,
                action, source_window, created_by, created_at, payload_json,
                project_id, project_name, uid, synced
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,0)
            """,
            (
                entity_type,
                entity_key,
                field_key,
                old_value,
                new_value,
                action,
                source_window,
                created_by,
                time.time(),
                json.dumps(payload or {}, ensure_ascii=False, sort_keys=True),
                project_id,
                project_name,
                # 审计重做 Step2: 写入即生成全局唯一键(跨机汇总的 dedup 键); synced=0=待推。
                uuid.uuid4().hex,
            ),
        )
        return int(cur.lastrowid)

    def for_entity(self, entity_type: str, entity_key: str) -> List[Dict[str, object]]:
        rows = self.db.fetchall(
            """
            SELECT * FROM audit_log
            WHERE entity_type=? AND entity_key=?
            ORDER BY created_at ASC, id ASC
            """,
            (entity_type, entity_key),
        )
        return [self._row_to_dict(row) for row in rows]

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> Dict[str, object]:
        out = {key: row[key] for key in row.keys()}
        try:
            out["payload"] = json.loads(row["payload_json"] or "{}")
        except json.JSONDecodeError:
            out["payload"] = {}
        return out


#: 审计重做(owner 2026-06-16): 「数据改动」类 entity_type —— 主「修改记录」只显这些(改格子 /
#: 增删行 / 主数据增删改 / 改项目信息)。其余(user_role / permission_rule / user_project_permission /
#: account_request 等权限·角色·系统管理操作)归「管理日志」另开一页, 不糊普通用户的眼。
DATA_AUDIT_ENTITY_TYPES: tuple[str, ...] = (
    "project",
    "vendor",
    "cost_code",
    "contract",
    "contract_line",
    "worker",
    "split_row",
    "cell",
    "project_profile",
    "project_area",
    "custom_cell",
    "vendor_scope",
    "budget",
    "off_process_cost",
    "cost_code_override",
    # owner 2026-06-26: 这两类已写 audit_log 但此前被「修改记录」过滤掉看不到, 补进来。
    "project_cost_override",  # 成本汇总「待发生成本」覆盖 + 备注(project_views._upsert_override)
    "project_mapping",  # 识别项目名称映射 add/remove/auto(ProjectMapping*Service)
)


class ChangeLogDAO:
    """条23 每项目「修改记录 + 恢复被删行」—— 建在既有 append-only ``audit_log`` 之上。

    记每笔 增(insert)/改(modify)/删(delete)/恢复(restore), 支持按项目/全局查询、列出「已删
    且未恢复」可恢复项、把某条删除标记为已恢复(写 ``restored_*`` + 追加一条 restore 记录经
    ``undo_audit_id`` 指回)。**删除行的整行快照**存进 ``payload_json``(``log_delete(payload=…)``),
    恢复落地(主数据翻 ``is_deleted=0`` / 拆分行 ``upsert_one`` is_user_modified=1)在控制器据此进行。

    ``entity_type`` ∈ {project, vendor, cost_code, contract, worker, split_row}; 全局主数据
    (供应商/科目释义/工人)无项目维度 → ``project_id=""``, 在弹窗「全局主数据」区展示。
    """

    def __init__(self, db: "Database"):
        self.db = db
        self._audit = AuditLogDAO(db)

    def log_insert(
        self,
        *,
        entity_type: str,
        entity_key: str,
        project_id: str = "",
        project_name: str = "",
        created_by: str = "",
        source_window: str = "",
        payload: Optional[Dict[str, object]] = None,
    ) -> int:
        return self._audit.append(
            entity_type=entity_type,
            entity_key=entity_key,
            action="insert",
            project_id=project_id,
            project_name=project_name,
            created_by=created_by,
            source_window=source_window,
            payload=payload,
        )

    def log_modify(
        self,
        *,
        entity_type: str,
        entity_key: str,
        field_key: str = "",
        old_value: str = "",
        new_value: str = "",
        project_id: str = "",
        project_name: str = "",
        created_by: str = "",
        source_window: str = "",
    ) -> int:
        return self._audit.append(
            entity_type=entity_type,
            entity_key=entity_key,
            action="modify",
            field_key=field_key,
            old_value=old_value,
            new_value=new_value,
            project_id=project_id,
            project_name=project_name,
            created_by=created_by,
            source_window=source_window,
        )

    def log_delete(
        self,
        *,
        entity_type: str,
        entity_key: str,
        project_id: str = "",
        project_name: str = "",
        created_by: str = "",
        source_window: str = "",
        payload: Optional[Dict[str, object]] = None,
    ) -> int:
        """记一笔删除; ``payload`` = 被删行的整行快照(供恢复, 尤其硬删的拆分行)。"""
        return self._audit.append(
            entity_type=entity_type,
            entity_key=entity_key,
            action="delete",
            project_id=project_id,
            project_name=project_name,
            created_by=created_by,
            source_window=source_window,
            payload=payload,
        )

    def log_restore(self, audit_id: int, *, restored_by: str = "") -> int:
        """把某条 delete 记录标记为「已恢复」(写 ``restored_at/by``), 并追加一条 restore 记录
        经 ``undo_audit_id`` 指回它。返回新 restore 记录的 id。"""
        rec = self.get(audit_id)
        now = time.time()
        with self.db.transaction() as conn:
            # 审计重做 Step2: 顺带把这条删除记录置 synced=0 → 下次 push 带 restored_at 再上云,
            # 让别机也看到「已恢复」(audit_sync.pull 对已存在 uid 只补 restored_at, 不覆盖原值)。
            conn.execute(
                "UPDATE audit_log SET restored_at=?, restored_by=?, synced=0 WHERE id=?",
                (now, restored_by, int(audit_id)),
            )
        new_id = self._audit.append(
            entity_type=str((rec or {}).get("entity_type") or ""),
            entity_key=str((rec or {}).get("entity_key") or ""),
            action="restore",
            project_id=str((rec or {}).get("project_id") or ""),
            project_name=str((rec or {}).get("project_name") or ""),
            created_by=restored_by,
            payload={"undo_audit_id": int(audit_id)},
        )
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE audit_log SET undo_audit_id=? WHERE id=?", (int(audit_id), int(new_id))
            )
        return new_id

    def get(self, audit_id: int) -> Optional[Dict[str, object]]:
        row = self.db.fetchone("SELECT * FROM audit_log WHERE id=?", (int(audit_id),))
        return AuditLogDAO._row_to_dict(row) if row is not None else None

    @staticmethod
    def _kind_clause(kind: str) -> "tuple[str, list]":
        """``kind`` ∈ {data, admin, all} → 追加的 entity_type 过滤 SQL 片段 + 参数。

        ``data`` = 只数据改动(主修改记录默认); ``admin`` = 只管理操作(权限/角色等, 管理日志);
        ``all`` = 不过滤。列名/值来自固定 registry, 拼进 SQL 安全。"""
        if kind == "all":
            return "", []
        placeholders = ",".join("?" for _ in DATA_AUDIT_ENTITY_TYPES)
        op = "IN" if kind == "data" else "NOT IN"
        return f" AND entity_type {op} ({placeholders})", list(DATA_AUDIT_ENTITY_TYPES)

    def list_by_project(
        self, project_id: str, *, limit: int = 500, kind: str = "data"
    ) -> List[Dict[str, object]]:
        clause, params = self._kind_clause(kind)
        rows = self.db.fetchall(
            f"SELECT * FROM audit_log WHERE project_id=?{clause} "  # noqa: S608 — registry 值
            "ORDER BY created_at DESC, id DESC LIMIT ?",
            (str(project_id or ""), *params, int(limit)),
        )
        return [AuditLogDAO._row_to_dict(r) for r in rows]

    def list_global(self, *, limit: int = 500, kind: str = "data") -> List[Dict[str, object]]:
        clause, params = self._kind_clause(kind)
        rows = self.db.fetchall(
            f"SELECT * FROM audit_log WHERE 1=1{clause} "  # noqa: S608 — registry 值
            "ORDER BY created_at DESC, id DESC LIMIT ?",
            (*params, int(limit)),
        )
        return [AuditLogDAO._row_to_dict(r) for r in rows]

    def deleted_restorable(
        self, *, project_id: Optional[str] = None, limit: int = 500
    ) -> List[Dict[str, object]]:
        """action=delete 且尚未恢复(``restored_at IS NULL``)的记录 = 可恢复列表。
        ``project_id=None`` 取全部; 传值则只取该项目(全局主数据传 "")。"""
        sql = "SELECT * FROM audit_log WHERE action='delete' AND restored_at IS NULL"
        params: List[object] = []
        if project_id is not None:
            sql += " AND project_id=?"
            params.append(str(project_id))
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(int(limit))
        rows = self.db.fetchall(sql, tuple(params))
        return [AuditLogDAO._row_to_dict(r) for r in rows]


class ConflictLogDAO:
    """Local/remote conflict records resolved explicitly by sync code or users."""

    def __init__(self, db: Database):
        self.db = db

    def append(
        self,
        *,
        entity_type: str,
        entity_key: str,
        field_key: str,
        local_value: str,
        remote_value: str,
        payload: Optional[Dict[str, object]] = None,
    ) -> int:
        cur = self.db.execute(
            """
            INSERT INTO conflict_log(
                entity_type, entity_key, field_key, local_value, remote_value,
                created_at, payload_json
            ) VALUES(?,?,?,?,?,?,?)
            """,
            (
                entity_type,
                entity_key,
                field_key,
                local_value,
                remote_value,
                time.time(),
                json.dumps(payload or {}, ensure_ascii=False, sort_keys=True),
            ),
        )
        return int(cur.lastrowid)

    def unresolved(self) -> List[Dict[str, object]]:
        rows = self.db.fetchall(
            """
            SELECT * FROM conflict_log
            WHERE resolution IS NULL OR resolution=''
            ORDER BY created_at ASC, id ASC
            """
        )
        return [self._row_to_dict(row) for row in rows]

    def unresolved_count(self) -> int:
        """未处理冲突条数(给账户菜单角标/收件箱标题用, 比拉全表轻)。"""
        row = self.db.fetchone(
            "SELECT COUNT(*) AS n FROM conflict_log WHERE resolution IS NULL OR resolution=''"
        )
        return int(row["n"]) if row else 0

    def has_unresolved(self, entity_type: str, entity_key: str) -> bool:
        """该 (类型, 键) 是否已有未处理冲突。

        旧同步路径曾用它给反复重算的冲突去重; 新的云端权威同步路径应保留每次新的本地草稿。
        """
        row = self.db.fetchone(
            """
            SELECT 1 FROM conflict_log
            WHERE entity_type=? AND entity_key=? AND (resolution IS NULL OR resolution='')
            LIMIT 1
            """,
            (entity_type, entity_key),
        )
        return row is not None

    def has_unresolved_value(
        self,
        entity_type: str,
        entity_key: str,
        *,
        field_key: str = "",
        local_value: str = "",
        remote_value: str = "",
    ) -> bool:
        """Whether the exact same unresolved conflict value pair is already recorded."""
        row = self.db.fetchone(
            """
            SELECT 1 FROM conflict_log
            WHERE entity_type=? AND entity_key=? AND field_key=?
              AND local_value=? AND remote_value=?
              AND (resolution IS NULL OR resolution='')
            LIMIT 1
            """,
            (entity_type, entity_key, field_key, local_value, remote_value),
        )
        return row is not None

    def resolve(self, conflict_id: int, *, resolution: str, resolved_by: str) -> None:
        self.db.execute(
            """
            UPDATE conflict_log SET
                resolution=?,
                resolved_by=?,
                resolved_at=?
            WHERE id=?
            """,
            (resolution, resolved_by, time.time(), conflict_id),
        )

    def resolve_all(self, *, resolution: str, resolved_by: str) -> int:
        """一键把所有未处理冲突标记已处理(收件箱「全部标记已处理」)。返回处理条数。"""
        cur = self.db.execute(
            """
            UPDATE conflict_log SET resolution=?, resolved_by=?, resolved_at=?
            WHERE resolution IS NULL OR resolution=''
            """,
            (resolution, resolved_by, time.time()),
        )
        return int(cur.rowcount or 0)

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> Dict[str, object]:
        out = {key: row[key] for key in row.keys()}
        try:
            out["payload"] = json.loads(row["payload_json"] or "{}")
        except json.JSONDecodeError:
            out["payload"] = {}
        return out


class SplitCacheMetaDAO:
    """Fingerprint store for the persistent split-row cache (Phase 1.5)."""

    def __init__(self, db: Database):
        self.db = db

    def get(self, excel_path: str) -> Optional[Dict[str, object]]:
        row = self.db.fetchone(
            "SELECT * FROM split_cache_meta WHERE excel_path=?",
            (excel_path,),
        )
        if not row:
            return None
        return {
            "excel_path": row["excel_path"],
            "fingerprint": row["fingerprint"],
            "row_count": int(row["row_count"]),
            "record_count": int(row["record_count"]),
            "updated_at": float(row["updated_at"]),
        }

    def set(
        self,
        excel_path: str,
        fingerprint: str,
        row_count: int,
        record_count: int,
    ) -> None:
        self.db.execute(
            """
            INSERT OR REPLACE INTO split_cache_meta(
                excel_path, fingerprint, row_count, record_count, updated_at
            ) VALUES(?,?,?,?,?)
            """,
            (excel_path, fingerprint, row_count, record_count, time.time()),
        )

    def clear(self, excel_path: str) -> None:
        self.db.execute("DELETE FROM split_cache_meta WHERE excel_path=?", (excel_path,))


# ---------------------------------------------------------------------------
# 文档智能 / 本地 AI 本地表 DAO (大改造III F-M0, v25) —— 纯本机, 数据不出本机
# ---------------------------------------------------------------------------


class OcrTextCacheDAO:
    """附件 OCR 文字缓存(F-M1): 同一文件只 OCR 一次; 支撑全文搜索(M5)。

    ``file_hash`` = 文件指纹(由调用方算); ``record_id`` 可空(关联到哪行附件)。"""

    def __init__(self, db: Database):
        self.db = db

    def get(self, file_hash: str) -> Optional[Dict[str, object]]:
        row = self.db.fetchone("SELECT * FROM ocr_text_cache WHERE file_hash=?", (file_hash,))
        if not row:
            return None
        return {
            "file_hash": row["file_hash"],
            "file_path": row["file_path"],
            "record_id": row["record_id"],
            "ocr_text": row["ocr_text"] or "",
            "ocr_engine": row["ocr_engine"] or "",
            "line_count": int(row["line_count"] or 0),
            "updated_at": float(row["updated_at"]),
        }

    def put(
        self,
        file_hash: str,
        file_path: str,
        ocr_text: str,
        *,
        ocr_engine: str = "",
        record_id: Optional[int] = None,
        line_count: int = 0,
    ) -> None:
        self.db.execute(
            """
            INSERT OR REPLACE INTO ocr_text_cache(
                file_hash, file_path, record_id, ocr_text, ocr_engine, line_count, updated_at
            ) VALUES(?,?,?,?,?,?,?)
            """,
            (file_hash, file_path, record_id, ocr_text, ocr_engine, int(line_count), time.time()),
        )

    def search(self, query: str, *, limit: int = 50) -> List[Dict[str, object]]:
        """全文(子串)搜索 OCR 文字, 返回命中文件(M5 附件全文搜索)。"""
        q = f"%{str(query or '').strip()}%"
        rows = self.db.fetchall(
            "SELECT file_hash, file_path, record_id, line_count, updated_at "
            "FROM ocr_text_cache WHERE ocr_text LIKE ? ORDER BY updated_at DESC LIMIT ?",
            (q, int(limit)),
        )
        return [
            {
                "file_hash": r["file_hash"],
                "file_path": r["file_path"],
                "record_id": r["record_id"],
                "line_count": int(r["line_count"] or 0),
                "updated_at": float(r["updated_at"]),
            }
            for r in rows
        ]


class CostCodeEmbeddingDAO:
    """科目释义描述的嵌入向量缓存(F-M3): 字典描述算一次, 之后秒级语义匹配。

    向量以 float32 字节存 BLOB; ``text_hash`` 变了(描述被改)即失效重算。"""

    def __init__(self, db: Database):
        self.db = db

    def get(self, code: str, text_kind: str, model: str) -> Optional[Dict[str, object]]:
        row = self.db.fetchone(
            "SELECT * FROM cost_code_embeddings WHERE code=? AND text_kind=? AND model=?",
            (code, text_kind, model),
        )
        return self._row(row) if row else None

    def put(
        self,
        code: str,
        text_kind: str,
        model: str,
        *,
        dim: int,
        vector: bytes,
        text_hash: str,
        source_text: str = "",
    ) -> None:
        self.db.execute(
            """
            INSERT OR REPLACE INTO cost_code_embeddings(
                code, text_kind, model, dim, vector, text_hash, source_text, updated_at
            ) VALUES(?,?,?,?,?,?,?,?)
            """,
            (code, text_kind, model, int(dim), vector, text_hash, source_text, time.time()),
        )

    def all_for_model(self, model: str) -> List[Dict[str, object]]:
        return [
            self._row(r)
            for r in self.db.fetchall("SELECT * FROM cost_code_embeddings WHERE model=?", (model,))
        ]

    def clear_model(self, model: str) -> None:
        self.db.execute("DELETE FROM cost_code_embeddings WHERE model=?", (model,))

    @staticmethod
    def _row(r) -> Dict[str, object]:
        return {
            "code": r["code"],
            "text_kind": r["text_kind"],
            "model": r["model"],
            "dim": int(r["dim"]),
            "vector": r["vector"],
            "text_hash": r["text_hash"],
            "source_text": r["source_text"] or "",
        }


class ReconciliationResultDAO:
    """本地对账结果缓存(F-M2/M4): 每行最近一次对账(系统值/AI值/判定/建议 JSON)。

    供 req1 审阅弹窗回显 + M5 体检看板汇总; ``payload`` 是 ReconItem 列表的 JSON。"""

    def __init__(self, db: Database):
        self.db = db

    def get(self, record_id: int) -> Optional[Dict[str, object]]:
        row = self.db.fetchone(
            "SELECT * FROM reconciliation_results WHERE record_id=?", (int(record_id),)
        )
        return self._row(row) if row else None

    def put(
        self,
        record_id: int,
        *,
        status: str,
        payload: str,
        confidence: Optional[float] = None,
        source_file: str = "",
    ) -> None:
        self.db.execute(
            """
            INSERT OR REPLACE INTO reconciliation_results(
                record_id, status, confidence, payload, source_file, updated_at
            ) VALUES(?,?,?,?,?,?)
            """,
            (int(record_id), status, confidence, payload, source_file, time.time()),
        )

    def all(self) -> List[Dict[str, object]]:
        return [
            self._row(r)
            for r in self.db.fetchall(
                "SELECT * FROM reconciliation_results ORDER BY updated_at DESC"
            )
        ]

    def clear(self, record_id: int) -> None:
        self.db.execute("DELETE FROM reconciliation_results WHERE record_id=?", (int(record_id),))

    @staticmethod
    def _row(r) -> Dict[str, object]:
        return {
            "record_id": int(r["record_id"]),
            "status": r["status"],
            "confidence": float(r["confidence"]) if r["confidence"] is not None else None,
            "payload": r["payload"] or "",
            "source_file": r["source_file"] or "",
            "updated_at": float(r["updated_at"]),
        }


class KnowledgeBaseDAO:
    """本地知识库(F-M7): 对话/笔记条目, 可带嵌入向量做语义检索(RAG)。

    纯本地存储; ``embedding`` 为 float32 字节(可空, 缺则只做子串检索)。"""

    def __init__(self, db: Database):
        self.db = db

    def add(
        self,
        content: str,
        *,
        title: str = "",
        tags: str = "",
        embedding: Optional[bytes] = None,
        embed_model: str = "",
        author: str = "",
    ) -> int:
        now = time.time()
        cur = self.db.execute(
            """
            INSERT INTO knowledge_base_entries(
                title, content, tags, embedding, embed_model, author, created_at, updated_at
            ) VALUES(?,?,?,?,?,?,?,?)
            """,
            (title, content, tags, embedding, embed_model, author, now, now),
        )
        return int(cur.lastrowid)

    def all(self) -> List[Dict[str, object]]:
        return [
            self._row(r)
            for r in self.db.fetchall(
                "SELECT * FROM knowledge_base_entries ORDER BY updated_at DESC"
            )
        ]

    def search(self, query: str, *, limit: int = 20) -> List[Dict[str, object]]:
        q = f"%{str(query or '').strip()}%"
        rows = self.db.fetchall(
            "SELECT * FROM knowledge_base_entries "
            "WHERE content LIKE ? OR title LIKE ? OR tags LIKE ? "
            "ORDER BY updated_at DESC LIMIT ?",
            (q, q, q, int(limit)),
        )
        return [self._row(r) for r in rows]

    def delete(self, entry_id: int) -> None:
        self.db.execute("DELETE FROM knowledge_base_entries WHERE id=?", (int(entry_id),))

    @staticmethod
    def _row(r) -> Dict[str, object]:
        return {
            "id": int(r["id"]),
            "title": r["title"] or "",
            "content": r["content"] or "",
            "tags": r["tags"] or "",
            "embedding": r["embedding"],
            "embed_model": r["embed_model"] or "",
            "author": r["author"] or "",
            "created_at": float(r["created_at"]),
            "updated_at": float(r["updated_at"]),
        }


# ---------------------------------------------------------------------------
# Module-level singleton accessor
# ---------------------------------------------------------------------------

_db_instance: Optional[Database] = None


def open_db(path: str, *, device_settings_only: bool = False) -> Database:
    """Open (or return the cached) database for ``path``."""
    global _db_instance
    requested_device_settings_only = bool(device_settings_only)
    if (
        _db_instance is None
        or _db_instance.path != path
        or _db_instance.device_settings_only != requested_device_settings_only
    ):
        if _db_instance is not None:
            _db_instance.close()
        # Ensure parent dir exists
        parent = os.path.dirname(path)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        _db_instance = Database(
            path,
            device_settings_only=requested_device_settings_only,
        )
    return _db_instance


def default_db_path(script_dir: str) -> str:
    from .paths import db_path  # local import avoids an import cycle

    return db_path(script_dir)
