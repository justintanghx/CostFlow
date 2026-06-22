"""Bulk auto-split + cache-persist worker for the v2 pipeline."""

from __future__ import annotations

import time

from PyQt6.QtCore import QThread, pyqtSignal


class SplitPrecomputeWorker(QThread):
    """Phase 1.5 — bulk auto-split + persist to SQLite off the UI thread.

    Inputs:
        records         : iterable of costflow.schema.Record
        engine          : costflow.split_engine.SplitEngine (mutable; rows
                          are written into it directly)
        cache_service   : costflow.services.split_cache.SplitCacheService
        excel_path      : workbook path (used for fingerprint metadata)
        fingerprint     : pre-computed fingerprint to persist together with
                          the rows
        batch_size      : how often progress is emitted

    Signals:
        progress(done, total, message)  — for QProgressDialog wiring
        finished_ok(record_count, row_count)
        failed(error_text)
    """

    progress = pyqtSignal(int, int, str)
    finished_ok = pyqtSignal(int, int)
    failed = pyqtSignal(str)

    def __init__(
        self,
        records,
        engine,
        cache_service,
        excel_path,
        fingerprint,
        batch_size=200,
        *,
        incremental=False,
        parent=None,
    ):
        super().__init__(parent)
        self._records = list(records or [])
        self._engine = engine
        self._cache = cache_service
        self._excel_path = excel_path
        self._fingerprint = fingerprint
        self._batch_size = max(1, int(batch_size))
        self._incremental = bool(incremental)
        self._abort = False

    def request_abort(self):
        self._abort = True

    def _record_is_user_modified_now(self, rec) -> bool:
        """★数据安全(#19 离线丢改动根治): 后台重拆**启动后**, 用户随时可能正好手改了某条记录的
        拆分行。启动时拍的"冻结快照"(``user_modified_record_ids``)不含它, 所以这条仍在待重拆列表里。
        若照旧自动重拆就会把用户刚改的行**覆盖**掉(切视角后显示成自动结果 = 改动丢失)。

        这里在真正重拆每一条**之前**, 对引擎里这条记录的当前行**实时**复查 ``is_user_modified``——
        只要有一行是用户手改的, 就跳过这条、绝不用自动结果覆盖。纯本地竞态, 与联不联网无关。
        (读引擎 dict/list 在 CPython GIL 下是原子的; 读到旧/新列表都安全: 读到含手改的新行即跳过。)
        """
        try:
            rid = getattr(rec, "record_id", None)
            rows = self._engine.rows_by_record.get(rid)
            return bool(rows) and any(getattr(r, "is_user_modified", False) for r in rows)
        except Exception:
            return False

    def run(self):
        try:
            total = len(self._records)
            if total == 0:
                self.finished_ok.emit(0, 0)
                return

            # First pass — auto_split with progress emission every batch_size
            t_split = time.perf_counter()
            skipped_user = 0
            for i, rec in enumerate(self._records, 1):
                if self._abort:
                    self.failed.emit("用户取消")
                    return
                # ★见 _record_is_user_modified_now: 跳过运行期间被用户手改的记录, 防覆盖丢数据。
                if self._record_is_user_modified_now(rec):
                    skipped_user += 1
                    if i % self._batch_size == 0 or i == total:
                        self.progress.emit(i, total, f"正在拆分 {i:,} / {total:,}")
                    continue
                try:
                    self._engine.auto_split(rec)
                except Exception as inner:
                    # One bad record must not halt the whole precompute;
                    # log and continue. The row will be missing from the
                    # cache so the next launch will retry it.
                    print(f"auto_split failed for record_id={rec.record_id}: {inner}")
                # P2/性能根治: auto_split 是 CPU-bound Python, 持 GIL 会让 UI"未响应"。每 ~40 条
                # 让出一小段真实时间片(非 sleep(0)——那不保证主线程拿到 GIL), 使界面在重拆期间保持
                # 响应(可点/可滚/进度更新)。识别已 27x 提速, 全量重拆约 ~2 分钟, 让步开销可忽略。
                if i % 40 == 0:
                    time.sleep(0.001)
                if i % self._batch_size == 0 or i == total:
                    self.progress.emit(i, total, f"正在拆分 {i:,} / {total:,}")
            try:
                from costflow.services import perf_log

                perf_log.write(
                    f"[perf] split_worker.split {(time.perf_counter() - t_split) * 1000:.0f}ms "
                    f"records={total} skipped_user_modified={skipped_user} incremental={self._incremental}"
                )
            except Exception:
                pass

            # Second pass — persist (split_cache 内部分批事务+让锁, 不再长时间锁死 UI)
            self.progress.emit(total, total, "正在写入缓存数据库…")
            t_persist = time.perf_counter()
            if self._incremental:
                changed_ids = [rec.record_id for rec in self._records]
                row_count = self._cache.update_for_records(
                    self._excel_path, self._engine, changed_ids
                )
                self._cache.finalize_incremental(
                    self._excel_path, self._fingerprint, self._engine
                )
            else:
                row_count = self._cache.store_all(
                    self._excel_path, self._fingerprint, self._engine
                )
            try:
                from costflow.services import perf_log

                perf_log.write(
                    f"[perf] split_worker.persist {(time.perf_counter() - t_persist) * 1000:.0f}ms "
                    f"rows={row_count}"
                )
            except Exception:
                pass
            self.finished_ok.emit(len(self._engine.rows_by_record), row_count)
        except Exception as e:
            import traceback

            traceback.print_exc()
            self.failed.emit(str(e))
