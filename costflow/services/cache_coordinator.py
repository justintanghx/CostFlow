"""Unified presenter / view cache with revision-based invalidation."""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, TypeVar

from ..db import Database
from .split_cache import SQLITE_FLOW_SOURCE, compute_cache_fingerprint

T = TypeVar("T")

# 修#5 (卡顿·缓存竞态根治·2026-06-24): 原 INSERT OR REPLACE INTO presenter_cache (4MB JSON) 在
# 单一全局 RLock 内执行, 阻塞所有其他 cache 读写 (实测 db.lock_wait 11650ms)。三层根治:
#   A. 释放锁后再写 (off the hot path) —— 由 per-key 锁实现: INSERT 只持本 key 锁不挡别 key;
#   B. SQLite UPSERT + WHERE excluded.built_at >= presenter_cache.built_at —— 数学消除 Race A
#      (OS 调度乱序覆盖, 老写自动 no-op, 磁盘永远最新);
#   C. per-key lockmap 替单一 RLock —— 数学消除 Race C (慢 builder 后覆盖快 builder, 同 key 串行)。
# flag=0 退回单一 RLock + INSERT OR REPLACE 老行为。

def _fine_lock_enabled() -> bool:
    """Read the coordination mode at the call boundary, not module import time."""
    return os.environ.get("COSTFLOW_PRESENTER_CACHE_FINE_LOCK", "1") != "0"


class _CoordinatorState:
    """Mutable coordination owned by one live database handle."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.memory: dict[str, tuple[str, Any, float]] = {}
        self.locks: dict[str, threading.RLock] = {}
        self.locks_guard = threading.Lock()


def _emit_perf(label: str, **fields) -> None:
    try:
        from costflow.services import perf_log as _pl

        _pl.emit(label, None, **fields)
    except Exception:
        pass


def _table_exists(db: Database, table_name: str) -> bool:
    row = db.fetchone(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    )
    return row is not None


def _presenter_namespace_revision(db: Database, namespace: str) -> str:
    """Extra revision tokens so presenter caches invalidate on non-flow edits."""
    if namespace != "cost_summary":
        return ""
    parts: list[str] = []
    # ★P1 财务单一口径(#5): 成本汇总「预算」现取自项目预算工作簿当前版本
    # (cloud_project_budget_versions, 见 project_views._budget_totals)。它必须进失效指纹, 否则
    # ①导入/切换预算版本后成本汇总缓存不失效、看不到新预算(潜伏 bug); ②本次修预算源后旧缓存
    # (budget=0)指纹不变会被继续返回。纳入后: 旧缓存因指纹多一段而 miss → 自动重算出正确预算。
    # P1 财务单一口径(#5/#7): 成本汇总「已发生」改用**承诺口径**(project_views._commitment_incurred_by_project,
    # 复用合同台账匹配)→ 它依赖合同台账(头/明细)+ 人工归属覆盖, 这三张表必须进失效指纹, 否则改了
    # 合同台账后成本汇总/状态栏的已发生不刷新(看不到新数)。
    # → _table_exists 恒 False → 指纹恒为常量 ':0:0', 永不变), 且漏了 cloud_project_profile。后果: 改
    # 「待发生成本」(cloud_project_cost_overrides)/项目类型/面积类型(cloud_project_profile)后, 成本汇总
    # 缓存指纹不变 → 界面显示旧值(连锁派生: 待发生→动态成本→预算超支→剩余应付→面积单位指标)。
    for table, has_org in (
        ("cloud_project_master", True),  # A new unique name rebinds raw-name budgets.
        ("cloud_budget_rows", True),
        ("cloud_project_budget_versions", True),
        ("cloud_project_budget_tabs", True),
        ("cloud_project_cost_overrides", True),  # 修正自不存在的 cloud_cost_overrides(待发生成本)
        # L1/L2/L3 pending locks are authoritative here.  Omitting this table
        # let Cost Summary keep an old forecast after a subject-row edit even
        # though the Cost Code view had already converged.
        ("cloud_cost_code_overrides", True),
        ("cloud_project_profile", True),  # 新增: 项目类型/面积类型经此表
        ("cloud_contract_ledger", True),
        ("cloud_contract_ledger_lines", True),
        ("cloud_contract_row_overrides", True),
    ):
        if not _table_exists(db, table):
            parts.append(f"{table}:0:0")
            continue
        where = "WHERE org_id='local'" if has_org else ""
        row = db.fetchone(
            f"SELECT COUNT(*) AS n, COALESCE(MAX(updated_at), 0) AS mx FROM {table} {where}"  # noqa: S608
        )
        if row:
            parts.append(f"{table}:{int(row['n'] or 0)}:{row['mx']}")
        else:
            parts.append(f"{table}:0:0")
    # split_rows: 成本汇总「按项目的叶子金额」直接来自拆分行。手动增/删/改拆分行(软删 tombstone
    # 也 bump updated_at, 见 editing.py)只动 split_rows、不动上面那几张表 → 不纳入指纹则成本汇总
    # 缓存不失效、改完看不到(逐视图体检 Phase 5: 软删墓碑排除后更需此项, 否则读旧缓存仍含被删行)。
    # 不按 org_id 过滤(自动行 org_id 可能为空); 自动重拆已随源指纹失效, 无额外抖动。
    if _table_exists(db, "split_rows"):
        row = db.fetchone("SELECT COUNT(*) AS n, COALESCE(MAX(updated_at), 0) AS mx FROM split_rows")
        parts.append(f"split_rows:{int(row['n'] or 0) if row else 0}:{row['mx'] if row else 0}")
    else:
        parts.append("split_rows:0:0")
    return "|".join(parts)


@dataclass(frozen=True)
class CacheKey:
    namespace: str
    key: str

    def storage_key(self) -> str:
        return f"{self.namespace}:{self.key}"


class CacheCoordinator:
    """Process-local LRU + SQLite-backed materialized presenter payloads."""

    _state_init_lock = threading.Lock()

    def __init__(self, db: Database, *, max_entries: int = 64):
        self.db = db
        self._max_entries = max(8, int(max_entries))
        with self._state_init_lock:
            state = getattr(db, "_presenter_cache_coordinator_state", None)
            if state is None:
                state = _CoordinatorState()
                db._presenter_cache_coordinator_state = state
        # 修#5-C: per-key 锁。同 cache_key 串行 (builder + 写盘), 不同 key 并行 (不再全局抢锁)。
        # _locks 不主动清理 (清理 while-held 会致同 key 两线程拿到不同锁对象 → 失去互斥, 这正是
        # 对抗审查担心的)。锁对象 ~50B, cache_key 按 namespace+内容指纹有界, 不会无限膨胀。
        self._lock = state.lock
        self._memory = state.memory
        self._revision_memo: dict[tuple[str, str], str] = {}
        self._locks = state.locks
        self._locks_guard = state.locks_guard
        self._ensure_table()

    def _key_lock(self, storage: str) -> threading.RLock:
        """取/建该 cache_key 的专属锁 (修#5-C)。"""
        with self._locks_guard:
            lk = self._locks.get(storage)
            if lk is None:
                lk = threading.RLock()
                self._locks[storage] = lk
            return lk

    def _ensure_table(self) -> None:
        # 卡顿根治: CacheCoordinator 在很多处被反复 new(每次刷新/编辑/暖缓存), 原先每次构造都跑
        # 这 2 个 CREATE(虽 IF NOT EXISTS 是 no-op, 但仍各抢一次写锁) → 与同步写挤锁等 12s。
        # 改为每库只建一次: 用 db 上的标志兜底, 之后 new 时直接跳过, 不再抢写锁。
        if getattr(self.db, "_presenter_cache_ready", False):
            return
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS presenter_cache (
                cache_key   TEXT PRIMARY KEY,
                namespace   TEXT NOT NULL,
                revision    TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                built_at    REAL NOT NULL
            )
            """
        )
        self.db.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_presenter_cache_namespace
                ON presenter_cache(namespace, built_at)
            """
        )
        try:
            self.db._presenter_cache_ready = True
        except Exception:
            pass

    def current_revision(self, namespace: str, *, source_path: str = SQLITE_FLOW_SOURCE) -> str:
        memo_key = (namespace, source_path)
        cached = self._revision_memo.get(memo_key)
        if cached is not None:
            return cached
        base = compute_cache_fingerprint(self.db, source_path)
        extra = _presenter_namespace_revision(self.db, namespace)
        revision = f"{namespace}|{base}|{extra}" if extra else f"{namespace}|{base}"
        self._revision_memo[memo_key] = revision
        return revision

    def get(
        self,
        key: CacheKey,
        builder: Callable[[], T],
        *,
        source_path: str = SQLITE_FLOW_SOURCE,
        serializer: Callable[[T], str] | None = None,
        deserializer: Callable[[str], T] | None = None,
        cached_only: bool = False,
    ) -> T | None:
        revision = self.current_revision(key.namespace, source_path=source_path)
        storage = key.storage_key()

        if not _fine_lock_enabled():
            # ── flag OFF: 老行为 (单一 RLock 整段持有 + INSERT OR REPLACE) ──
            with self._lock:
                hit = self._memory.get(storage)
                if hit and hit[0] == revision:
                    _emit_perf("cache.presenter.hit", namespace=key.namespace, layer="memory")
                    return hit[1]
                row = self.db.fetchone(
                    "SELECT revision, payload_json FROM presenter_cache WHERE cache_key=?",
                    (storage,),
                )
                if row and str(row["revision"]) == revision and deserializer is not None:
                    value = deserializer(str(row["payload_json"]))
                    self._memory[storage] = (revision, value, time.time())
                    self._trim_memory()
                    _emit_perf("cache.presenter.hit", namespace=key.namespace, layer="sqlite")
                    return value
            if cached_only:
                _emit_perf("cache.presenter.miss", namespace=key.namespace, layer="cached_only")
                return None
            _emit_perf("cache.presenter.miss", namespace=key.namespace, layer="build")
            value = builder()
            with self._lock:
                self._memory[storage] = (revision, value, time.time())
                self._trim_memory()
                if serializer is not None:
                    self.db.execute(
                        """
                        INSERT OR REPLACE INTO presenter_cache(
                            cache_key, namespace, revision, payload_json, built_at
                        ) VALUES(?,?,?,?,?)
                        """,
                        (storage, key.namespace, revision, serializer(value), time.time()),
                    )
            return value

        # ── flag ON (默认·修#5): per-key 锁 + UPSERT 守卫 ──
        # 1) 快路: 内存命中 (短锁保护 _memory dict)
        with self._lock:
            hit = self._memory.get(storage)
            if hit and hit[0] == revision:
                _emit_perf("cache.presenter.hit", namespace=key.namespace, layer="memory")
                return hit[1]
        # 2) 磁盘命中 (db.fetchone 自带连接安全; 写 _memory 用短锁)
        row = self.db.fetchone(
            "SELECT revision, payload_json FROM presenter_cache WHERE cache_key=?",
            (storage,),
        )
        if row and str(row["revision"]) == revision and deserializer is not None:
            value = deserializer(str(row["payload_json"]))
            with self._lock:
                self._memory[storage] = (revision, value, time.time())
                self._trim_memory()
            _emit_perf("cache.presenter.hit", namespace=key.namespace, layer="sqlite")
            return value
        # 卡顿根治: cached_only=True 缓存未命中不重建, 返回 None (后台暖缓存补)。
        if cached_only:
            _emit_perf("cache.presenter.miss", namespace=key.namespace, layer="cached_only")
            return None
        _emit_perf("cache.presenter.miss", namespace=key.namespace, layer="build")
        # 3) 需重建: 持本 key 专属锁 (同 key 串行 → Race C 消除; 不同 key 不挡 → off 全局热路径)。
        key_lock = self._key_lock(storage)
        with key_lock:
            # 拿到锁后再查一次内存 (可能别的线程在我等锁期间已建好同 key)
            with self._lock:
                hit = self._memory.get(storage)
                if hit and hit[0] == revision:
                    _emit_perf("cache.presenter.hit", namespace=key.namespace, layer="memory_recheck")
                    return hit[1]
            value = builder()
            built = time.time()
            with self._lock:
                self._memory[storage] = (revision, value, built)
                self._trim_memory()
            if serializer is not None:
                payload = serializer(value)
                # Wave7 instrument C: 记每个 namespace 的 payload 大小(只在重建时), 让下次卡顿回放能
                # 看出「哪个视图缓存的 JSON 有多大」—— 4MB 级 INSERT 在持锁期写就是 lock_wait 来源。
                try:
                    from costflow.services import perf_log as _pl

                    _sz = len(payload) if payload is not None else 0
                    if _sz >= 262144:  # 仅 ≥256KB 才记, 不刷屏
                        _pl.write(
                            f"[perf] cache.payload {key.namespace} {_sz / 1024:.0f}KB rev={revision}"
                        )
                except Exception:
                    pass
                # 修#5-B: UPSERT + built_at 守卫。老写 (built_at 更小) 自动 no-op, 磁盘永远最新。
                self.db.execute(
                    """
                    INSERT INTO presenter_cache(
                        cache_key, namespace, revision, payload_json, built_at
                    ) VALUES(?,?,?,?,?)
                    ON CONFLICT(cache_key) DO UPDATE SET
                        revision=excluded.revision,
                        payload_json=excluded.payload_json,
                        built_at=excluded.built_at
                    WHERE excluded.built_at >= presenter_cache.built_at
                    """,
                    (storage, key.namespace, revision, payload, built),
                )
        return value

    def invalidate(self, namespace: str | None = None) -> None:
        with self._lock:
            self._revision_memo.clear()
            if namespace is None:
                self._memory.clear()
                self.db.execute("DELETE FROM presenter_cache")
                try:
                    from .business_api_read_models import invalidate_all_read_model_caches

                    invalidate_all_read_model_caches(self.db)
                except Exception as e:
                    print(f"read-model cache invalidate(all) warning: {e}")
                _emit_perf("cache.invalidate.presenter_all")
                return
            prefix = f"{namespace}:"
            retained = {k: v for k, v in self._memory.items() if not k.startswith(prefix)}
            self._memory.clear()
            self._memory.update(retained)
            self.db.execute("DELETE FROM presenter_cache WHERE namespace=?", (namespace,))
            if namespace in {"cost_summary", "project_info"}:
                try:
                    from .business_api_read_models import invalidate_read_model_cache

                    invalidate_read_model_cache(self.db, namespace)
                except Exception as e:
                    print(f"read-model cache invalidate({namespace}) warning: {e}")
            _emit_perf(f"cache.invalidate.presenter_{namespace}")

    def warm(self, namespaces: Iterable[str], builders: dict[str, Callable[[], Any]]) -> None:
        for namespace in namespaces:
            builder = builders.get(namespace)
            if builder is None:
                continue
            key = CacheKey(namespace, "default")
            try:
                self.get(key, builder)
            except Exception as e:
                print(f"CacheCoordinator.warm({namespace}) warning: {e}")

    def _trim_memory(self) -> None:
        if len(self._memory) <= self._max_entries:
            return
        ordered = sorted(self._memory.items(), key=lambda item: item[1][2])
        for storage, _ in ordered[: len(self._memory) - self._max_entries]:
            self._memory.pop(storage, None)


def serialize_presented_view(view: Any) -> str:
    """JSON snapshot for cost-summary style views (rows as dicts)."""
    rows = []
    for row in getattr(view, "rows", ()):
        rows.append(
            {
                "row_key": getattr(row, "row_key", ""),
                "section": getattr(row, "section", ""),
                "values": dict(getattr(row, "values", {}) or {}),
            }
        )
    payload = {
        "view_key": getattr(view, "view_key", ""),
        "rows": rows,
        "hidden_columns": list(getattr(view, "hidden_columns", ()) or ()),
    }
    return json.dumps(payload, ensure_ascii=False, default=str)


def deserialize_presented_view(payload: str) -> Any:
    """Restore a cost-summary ``PresentedView`` from JSON."""
    from .project_views import PresentedRow, PresentedView

    data = json.loads(payload)
    rows = tuple(
        PresentedRow(
            row_key=str(item.get("row_key") or ""),
            section=str(item.get("section") or ""),
            values=dict(item.get("values") or {}),
        )
        for item in data.get("rows") or []
    )
    return PresentedView(
        view_key=str(data.get("view_key") or ""),
        rows=rows,
        hidden_columns=tuple(str(c) for c in (data.get("hidden_columns") or ())),
    )
