"""Download workflow and row bridge for the main window.

Extracted verbatim from ``CostFlow.py`` as a behavior-preserving mixin (an
intermediate step toward a composed controller). ``MainWindow`` mixes
``DownloadMixin`` in, so every ``self`` reference resolves through the normal MRO
and runtime behavior is unchanged.

Drives the Playwright ``DownloadWorker`` (in ``costflow.integrations``), manages
pause/resume/cancel/retry and per-row status, and adapts cloud source rows to
the dict shape that the downloader still consumes.
"""

from __future__ import annotations

import os
import time

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QFileDialog, QMessageBox

from costflow.constants import (
    SAVE_MODE_DIRECT,
    SOURCE_LABELS,
    SOURCE_PAYMENT_LARK,
    SOURCE_RAMP,
    SOURCE_SPEED_LARK,
)
from costflow.integrations import DownloadWorker
from costflow.text_utils import build_task_dir, clean_text, parse_int


def _record_value(record, *keys: str):
    for key in keys:
        if isinstance(record, dict):
            value = record.get(key)
        elif hasattr(record, "get"):
            value = record.get(key)
            if not clean_text(value):
                value = getattr(record, key, "")
        else:
            value = getattr(record, key, "")
        if clean_text(value):
            return value
    return ""


def _apply_resolved_link(record, url: str, count: str = "") -> None:
    if isinstance(record, dict):
        record["link"] = url
        record["url"] = url
        record["has_attachment"] = "Yes"
        if count:
            record["attachment_count"] = parse_int(count)
            record["attachment_count_text"] = count
        return
    effective = getattr(record, "effective", None)
    if isinstance(effective, dict):
        effective["url"] = url
        effective["has_attachment"] = "Yes"
        if count:
            effective["attachment_count"] = count


class DownloadMixin:
    """Attachment download orchestration and legacy-table row bridging."""

    def _record_to_legacy_dict(self, rec):
        """Map a costflow ``Record`` to the legacy dict shape expected by
        ``DownloadWorker`` / ``RecordTableModel`` / the legacy filters.
        """
        from costflow.app.legacy_adapter import record_to_legacy_dict

        return record_to_legacy_dict(rec)

    def _v2_can_resolve_record_link(self, record) -> bool:
        from costflow.services.link_opening import normalize_authoritative_url

        return bool(normalize_authoritative_url(_record_value(record, "url", "link")))

    def _v2_record_link_lookup_fields(self, record) -> tuple[str, str, str, str, str]:
        source_key = clean_text(_record_value(record, "source_key"))
        artifact_path = clean_text(_record_value(record, "source_artifact_path"))
        request_no = clean_text(_record_value(record, "request_no", "process_id"))
        db_url = ""
        db_count = ""
        if source_key and artifact_path and request_no:
            return source_key, artifact_path, request_no, db_url, db_count
        return source_key, artifact_path, request_no, db_url, db_count

    def _v2_resolve_record_link(self, record) -> str:
        """Legacy batch-download resolver; never called by the link-opening entry."""

        url = clean_text(_record_value(record, "url", "link"))
        if url:
            return url
        source_key, artifact_path, request_no, db_url, db_count = (
            self._v2_record_link_lookup_fields(record)
        )
        if db_url:
            _apply_resolved_link(record, db_url, db_count)
            return db_url
        if (
            source_key not in {SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK}
            or not artifact_path
            or not request_no
        ):
            return ""
        cache_key = (source_key, artifact_path, request_no)
        cache = getattr(self, "_v2_lark_attachment_link_cache", None)
        if cache is None:
            cache = {}
            self._v2_lark_attachment_link_cache = cache
        if cache_key not in cache:
            try:
                from costflow.integrations.source_ingestion import (
                    resolve_lark_attachment_for_request,
                )

                cache[cache_key] = resolve_lark_attachment_for_request(
                    source_key, artifact_path, request_no
                )
            except Exception as exc:  # noqa: BLE001
                print(f"resolve lark attachment link failed request={request_no}: {exc}")
                cache[cache_key] = {}
        attachment = cache.get(cache_key) or {}
        url = clean_text(attachment.get("url"))
        if not url:
            return ""
        count = clean_text(attachment.get("attachment_count"))
        _apply_resolved_link(record, url, count)
        self._v2_persist_resolved_record_link(record, url, count)
        return url

    def _v2_authoritative_record_link(self, record) -> str:
        from costflow.services.link_opening import normalize_authoritative_url

        return normalize_authoritative_url(_record_value(record, "url", "link"))

    def _v2_open_authoritative_record_link(self, record) -> bool:
        from costflow.services.i18n import t
        from costflow.services.link_opening import (
            dispatch_authoritative_links,
            link_dispatch_message_key,
        )

        url = self._v2_authoritative_record_link(record)
        try:
            self.statusBar().showMessage(t("link.opening"), 1500)
        except (AttributeError, RuntimeError):
            pass
        result = dispatch_authoritative_links([url])
        if result.ok:
            return True
        QMessageBox.information(
            self,
            t("link.title"),
            t(link_dispatch_message_key(result.error_code)),
        )
        return False

    def _v2_download_authoritative_selection(self, context) -> None:
        """Download verified cloud-row links without consulting local business DAOs."""
        from costflow.services.link_opening import normalize_authoritative_url

        if self.download_active:
            QMessageBox.information(
                self,
                "正在下载",
                "当前已有下载任务运行，请完成或取消后再下载所选行。",
            )
            return

        target_dir = str(getattr(self, "save_dir", "") or "").strip()
        if not target_dir:
            target_dir = QFileDialog.getExistingDirectory(
                self,
                "选择所选行附件保存文件夹",
            )
            if not target_dir:
                return

        try:
            save_mode = self.cmb_save_mode.currentData()
        except (AttributeError, RuntimeError):
            save_mode = SAVE_MODE_DIRECT
        try:
            show_browser = bool(self.chk_show_browser.isChecked())
        except (AttributeError, RuntimeError):
            show_browser = False

        supported_sources = {SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK, SOURCE_RAMP}
        worker_data = []
        seen_urls: set[str] = set()
        rejected = 0
        for row in tuple(getattr(context, "rows", ()) or ()):
            source_key = clean_text(getattr(row, "source_key", ""))
            url = normalize_authoritative_url(getattr(row, "flow_url", ""))
            if source_key not in supported_sources or not url:
                rejected += 1
                continue
            if url in seen_urls:
                continue
            seen_urls.add(url)
            values = dict(getattr(row, "values", {}) or {})
            request_no = clean_text(getattr(row, "request_no", ""))
            record_key = clean_text(getattr(row, "record_key", ""))
            task = {
                "record_id": getattr(row, "record_id", -1),
                "record_key": record_key,
                "source_key": source_key,
                "request_no": request_no,
                "process_id": request_no or record_key,
                "source_type": "Ramp" if source_key == SOURCE_RAMP else "Lark",
                "display_type": SOURCE_LABELS[source_key],
                "link": url,
                "url": url,
                "attachment_count": parse_int(
                    getattr(row, "attachment_count", "")
                ),
                "payer": clean_text(
                    values.get("payer")
                    or values.get("merchant_name")
                    or values.get("vendor_name")
                ),
                "payee": clean_text(
                    values.get("payee")
                    or values.get("merchant_name")
                    or values.get("vendor_name")
                ),
                "cost_code": clean_text(
                    values.get("cost_code") or values.get("cost_code_name")
                ),
                "row_idx": len(worker_data),
                "save_mode": save_mode or SAVE_MODE_DIRECT,
            }
            worker_data.append(task)

        if not worker_data:
            QMessageBox.information(
                self,
                "无法下载",
                "所选权威行没有受支持且有效的下载链接。",
            )
            return
        if rejected:
            QMessageBox.warning(
                self,
                "部分行无法下载",
                f"{rejected} 行缺少有效权威链接或来源类型不受支持，已跳过。",
            )

        worker = DownloadWorker(worker_data, target_dir, show_browser)
        self.download_active = True
        self.worker = worker
        self._v2_authoritative_download_worker = worker
        try:
            self.btn_start.setEnabled(False)
            self.btn_cancel.setEnabled(True)
        except (AttributeError, RuntimeError):
            pass
        worker.require_login_signal.connect(
            self._v2_show_authoritative_download_login_warning
        )
        worker.log_msg.connect(self._v2_show_authoritative_download_status)
        worker.finished_signal.connect(
            lambda active=worker: self._v2_on_authoritative_download_finished(active)
        )
        worker.start()

    def _v2_show_authoritative_download_login_warning(self) -> None:
        QMessageBox.information(
            self,
            "需要授权",
            "请在弹出的浏览器窗口中完成对应服务登录，程序会自动继续下载。",
        )

    def _v2_show_authoritative_download_status(self, message: str) -> None:
        try:
            self.statusBar().showMessage(str(message or ""), 5000)
        except (AttributeError, RuntimeError):
            pass

    def _v2_on_authoritative_download_finished(self, worker) -> None:
        if self.__dict__.get("_v2_authoritative_download_worker") is not worker:
            return
        self._v2_authoritative_download_worker = None
        if self.__dict__.get("worker") is worker:
            self.worker = None
        self.download_active = False
        try:
            self.btn_cancel.setEnabled(False)
            self.check_ready()
        except (AttributeError, RuntimeError):
            pass
        failed = int(getattr(worker, "failed_tasks", 0) or 0)
        if failed:
            QMessageBox.warning(
                self,
                "部分任务未完成",
                f"{failed} 个权威链接未能完整下载，请查看状态消息中的失败原因。",
            )
            return
        QMessageBox.information(self, "完成", "所选权威行的附件下载已完成。")

    def _v2_persist_resolved_record_link(self, record, url: str, count: str = "") -> None:
        return

    def _v2_download_single_row(self, record_id: int) -> None:
        """Right-click "下载此行附件" — delegate to the legacy single-row downloader.

        条 6 修复: v2 的 ``record_id`` 是 record_key 的 63-bit 哈希(大整数), 不是 ``all_records``
        的位置下标。旧代码 ``record_id >= len(self.all_records)`` 恒为真 → 静默 return, 导致点击
        「下载此行附件」毫无反应。改为按 id 取真实 Record, 转成下载器需要的 legacy dict 再下载。
        """
        rec = self._record_by_id(record_id) if hasattr(self, "_record_by_id") else None
        if rec is None:
            QMessageBox.information(self, "下载", "未找到该行对应的流程数据，无法下载。")
            return
        try:
            legacy = self._record_to_legacy_dict(rec)
            self.download_single_record(record_id, legacy)
        except Exception as e:
            QMessageBox.warning(self, "下载", f"无法启动下载:\n{e}")

    def _v2_open_row_folder(self, record_id: int) -> None:
        """右键「打开下载文件夹」—— 打开该行附件所在的文件夹。

        旧 bug(同「下载此行附件 / AI 分析此行」一族, 早先只修了下载没修这里): v2 的 ``record_id`` 是
        record_key 的 63-bit 哈希、**不是 all_records 的下标** → ``record_id >= len(self.all_records)``
        恒真 → 静默 return → **点了没反应**。修: 按 id 取真实 Record; 复用「AI 分析此行」同一套找附件
        逻辑(先查 downloads_index 取最新、再扫下载文件夹), 打开文件所在目录; 没扫到具体文件再用下载器
        同款 dict 复算该行下载目录兜底。"""
        rec = self._record_by_id(record_id) if hasattr(self, "_record_by_id") else None
        if rec is None:
            QMessageBox.information(self, "打开文件夹", "未找到该行对应的流程数据。")
            return
        try:
            import subprocess

            di = None
            if getattr(self, "_costflow_db", None) is not None:
                from costflow.db import DownloadsIndexDAO

                di = DownloadsIndexDAO(self._costflow_db)
            # 先用与「AI 分析此行」同一套逻辑找到附件文件, 取其所在目录(最可靠, 且跟着最新一次下载)。
            path = self._v2_attachment_path_for(rec, di)
            folder = os.path.dirname(path) if path else None
            # 兜底: 没扫到文件, 也试着用下载器同款 dict 复算该行下载目录(可能是空文件夹)。
            if not folder:
                base = getattr(self, "save_dir", "") or ""
                if base:
                    legacy = self._record_to_legacy_dict(rec)
                    try:
                        legacy["save_mode"] = self.cmb_save_mode.currentData()
                    except Exception:  # noqa: BLE001
                        pass
                    cand = build_task_dir(base, legacy)
                    if cand and os.path.isdir(cand):
                        folder = cand
            if not folder or not os.path.isdir(folder):
                if not getattr(self, "save_dir", ""):
                    QMessageBox.information(self, "打开文件夹", "请先选择文件保存主目录。")
                else:
                    QMessageBox.information(
                        self, "打开文件夹", "该流程的下载文件夹不存在或尚未下载。"
                    )
                return
            if os.name == "nt":
                os.startfile(folder)
            else:
                subprocess.Popen(["xdg-open", folder])
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "打开文件夹", f"无法打开:\n{e}")

    def select_directory(self):
        dir_path = QFileDialog.getExistingDirectory(self, "选择文件保存主目录")
        if dir_path:
            self.save_dir = dir_path
            self.lbl_dir_status.setText(f"已选择: {self.save_dir}")
            self.lbl_dir_status.setStyleSheet("color: #188038; font-weight: bold;")
            self.check_ready()

    def check_ready(self):
        records = self._download_source_records()
        downloadable = any(record.get("link") for record in records)
        ready = bool(
            self.save_dir
            and downloadable
            and not self.download_active
            and not self.refresh_active()
        )
        self.btn_start.setEnabled(ready)
        self.btn_start.setStyleSheet(
            "background-color: #1a73e8; color: white; font-weight: bold;" if ready else ""
        )

    def _download_source_records(self):
        if self._v2_dyn_grid is not None:
            return self._v2_download_records_from_grid()
        return list(self.filtered_records)

    def _v2_download_records_from_grid(self):
        # 卡顿根治 修#3 (owner 2026-06-24): 原 next((r for r in self.filtered_records ...)) 在
        # 40k 网格行 × 25k records 时跑 ~2800ms (实测 ready_ms=2831), 改为预建 dict.get() 后 ~30ms。
        # filtered_records 来自 apply_filters 的 filtered.append(record), 每 record 至多一次 →
        # "首个匹配" ≡ "唯一匹配" ≡ "dict 取值", 行为完全等价。dict 在 filtering.py:1054
        # filtered_records=filtered 后立即重建。flag: COSTFLOW_DOWNLOAD_DICT_LOOKUP=0 退回老路。
        try:
            rows = self._v2_dyn_grid.grid_model().rows()
        except Exception:
            rows = []
        seen = set()
        out = []
        use_dict = os.environ.get("COSTFLOW_DOWNLOAD_DICT_LOOKUP", "1") != "0"
        by_id = getattr(self, "_download_records_by_id", None) if use_dict else None
        if use_dict and by_id is None:
            # 首次/失效后 lazy 重建 (apply_filters 应已重建; 这里兜底防 None)
            by_id = {r.get("record_id"): r for r in self.filtered_records}
            self._download_records_by_id = by_id
        for grow in rows:
            if getattr(grow, "is_group", False) or getattr(grow, "record_id", -1) < 0:
                continue
            rid = grow.record_id
            if rid in seen:
                continue
            seen.add(rid)
            if use_dict:
                rec = by_id.get(rid)
            else:
                rec = next((r for r in self.filtered_records if r.get("record_id") == rid), None)
            if rec is None:
                source = self._record_by_id(rid)
                rec = self._record_to_legacy_dict(source) if source is not None else None
            if rec is not None:
                out.append(rec)
        return out

    def build_worker_data(self, source_records):
        worker_data = []
        save_mode = self.cmb_save_mode.currentData()
        for row, record in enumerate(source_records):
            if not clean_text(record.get("link")):
                self._v2_resolve_record_link(record)
            if not clean_text(record.get("link")):
                continue
            task = record.copy()
            task["row_idx"] = row
            task["save_mode"] = save_mode
            worker_data.append(task)
        return worker_data

    def connect_download_worker(self):
        self.worker.update_task_status.connect(self.update_row_status)
        self.worker.update_file_count.connect(self.update_row_file_count)
        self.worker.update_actual_count.connect(self.update_row_actual_count)
        self.worker.update_validation.connect(self.update_row_validation)
        self.worker.update_task_progress.connect(self.update_row_progress)
        self.worker.update_global_stats.connect(self.update_global_dash)
        self.worker.require_login_signal.connect(self.show_login_warning)
        self.worker.finished_signal.connect(self.on_download_finished)

    def prepare_download_ui(self, worker_data):
        self.download_active = True
        self.download_start_time = time.time()
        self.btn_start.setEnabled(False)
        self.btn_pause.setEnabled(True)
        self.btn_resume.setEnabled(False)
        self.btn_cancel.setEnabled(True)
        self.btn_retry_failed.setEnabled(False)
        self.btn_refresh_lark_data.setEnabled(False)
        self.btn_select_dir.setEnabled(False)
        self.cmb_save_mode.setEnabled(False)
        self.set_table_sorting_enabled(False)
        self.failed_task_list = []
        self.task_list = [task.copy() for task in worker_data]
        self.active_tasks_by_row = {task["row_idx"]: task.copy() for task in worker_data}
        self._v2_download_status_by_record = {}
        for task in worker_data:
            rid = task.get("record_id")
            if rid is None:
                continue
            self._v2_download_status_by_record[rid] = {
                "actual": 0,
                "expected": parse_int(task.get("attachment_count", 0)) or "?",
                "status": "等待中",
                "validation": "等待校验",
                "progress": "0%",
            }
        self.lbl_task_stats.setText(
            f"数量：总{len(worker_data)} 已下载0 剩余{len(worker_data)} 成功0 失败0"
        )
        self.lbl_file_stats.setText("文件：成功0")
        self._v2_refresh_download_cells()

    def start_download_initial(self):
        self.auto_retries_current = 0
        self.start_download()

    def start_download(self):
        if self.refresh_active():
            QMessageBox.information(
                self, "正在更新", "当前正在更新 Lark/Ramp 数据源，请等待完成后再下载。"
            )
            return
        worker_data = self.build_worker_data(self._download_source_records())
        if not worker_data:
            QMessageBox.information(self, "无可下载任务", "当前筛选结果没有可下载链接。")
            return
        self.prepare_download_ui(worker_data)
        self.worker = DownloadWorker(worker_data, self.save_dir, self.chk_show_browser.isChecked())
        self.connect_download_worker()
        self.worker.emit_global_stats()
        self.worker.start()

    def download_single_record(self, row, record):
        # Item 18 fix: support single-row right-click downloads correctly.
        # Previously this always prompted for a folder + used SAVE_MODE_FLAT
        # which dumped files directly into the chosen dir with no per-task
        # subfolder, so the download_index couldn't distinguish multiple
        # single-row downloads. We now reuse the configured save_dir +
        # save_mode by default and only prompt as a last resort.
        if self.download_active:
            QMessageBox.information(
                self, "正在下载", "当前已有下载任务运行，请完成或取消后再执行单个下载。"
            )
            return
        if not record.get("link"):
            QMessageBox.information(self, "无法下载", "该流程没有可下载链接。")
            return
        target_dir = self.save_dir
        save_mode = self.cmb_save_mode.currentData() if self.save_dir else None
        if not target_dir:
            target_dir = QFileDialog.getExistingDirectory(self, "选择此行附件保存文件夹")
            if not target_dir:
                return
            save_mode = SAVE_MODE_DIRECT  # always create a named sub-folder
        task = record.copy()
        # row_idx must reference the *active* filtered_records list so the
        # worker callbacks land on the right row even after subsequent
        # filtering. Resolve via record_id to be safe.
        rid = record.get("record_id")
        try:
            actual_row = next(
                i for i, r in enumerate(self.filtered_records) if r.get("record_id") == rid
            )
        except StopIteration:
            actual_row = row
        task["row_idx"] = actual_row
        task["save_mode"] = save_mode or SAVE_MODE_DIRECT
        worker_data = [task]
        self.prepare_download_ui(worker_data)
        self.worker = DownloadWorker(worker_data, target_dir, self.chk_show_browser.isChecked())
        self.connect_download_worker()
        self.worker.emit_global_stats()
        self.worker.start()

    def pause_download(self):
        if self.worker:
            self.worker.pause()
            self.btn_pause.setEnabled(False)
            self.btn_resume.setEnabled(True)
            self.lbl_task_stats.setText(self.lbl_task_stats.text() + " | 已暂停")

    def resume_download(self):
        if self.worker:
            self.worker.resume()
            self.btn_pause.setEnabled(True)
            self.btn_resume.setEnabled(False)

    def cancel_download(self, silent=False):
        authoritative_worker = self.__dict__.get("_v2_authoritative_download_worker")
        if authoritative_worker is not None and self.__dict__.get("worker") is authoritative_worker:
            self._v2_authoritative_download_worker = None
        if self.worker:
            self.worker.stop()
        if self.__dict__.get("worker") is authoritative_worker:
            self.worker = None
        self.download_active = False
        self.btn_pause.setEnabled(False)
        self.btn_resume.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        self.btn_refresh_lark_data.setEnabled(True)
        self.btn_select_dir.setEnabled(True)
        self.cmb_save_mode.setEnabled(True)
        self.set_table_sorting_enabled(True)
        self.check_ready()
        if not silent:
            QMessageBox.information(
                self, "已取消", "当前下载任务已请求取消。正在处理的浏览器动作会尽快停止。"
            )

    def confirm_cancel_for_refilter(self):
        reply = QMessageBox.question(
            self,
            "正在下载",
            "当前正在下载。如果重新筛选，下载将自动取消。\n\n是否取消下载并继续筛选？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.cancel_download(silent=True)
            return True
        return False

    def show_login_warning(self):
        QMessageBox.information(
            self,
            "需要授权",
            "系统检测到您尚未登录飞书。\n\n请在刚刚弹出的浏览器窗口中完成登录，程序会自动识别并继续执行接下来的下载任务。",
        )

    def _v2_record_downloaded_files(self) -> None:
        """下载完成后, 把每个任务**实际存到的**附件回填进 ``downloads_index`` 表。

        owner 决策(A, 2026-06-17): 让「AI 分析此行 / 打开下载文件夹」永远取到**最新一次**下载的文件,
        哪怕同一流程先后下到不同保存目录也对 —— 按主键 ``(record_id, link_hash)`` 覆盖成最新路径+时间,
        ``DownloadsIndexDAO.first_existing_path`` 按时间倒序取最新仍存在的那份。用任务自己的 dict 复算
        文件夹(与下载存盘**同一个** ``build_task_dir``), 扫到文件即记。整段吞异常: 记账失败绝不影响下载。"""
        worker = getattr(self, "worker", None)
        if worker is None or getattr(self, "_costflow_db", None) is None:
            return
        try:
            from costflow.db import DownloadsIndexDAO
            from costflow.services.right_click_actions import _link_hash

            di = DownloadsIndexDAO(self._costflow_db)
            base = getattr(worker, "save_base_dir", "") or ""
            for task in getattr(worker, "task_data", []) or []:
                try:
                    rid = task.get("record_id")
                    if rid is None:
                        continue
                    folder = build_task_dir(base, task)
                    if not folder or not os.path.isdir(folder):
                        continue
                    newest, newest_m = None, -1.0
                    for n in os.listdir(folder):
                        fp = os.path.join(folder, n)
                        if os.path.isfile(fp):
                            m = os.path.getmtime(fp)
                            if m > newest_m:
                                newest, newest_m = fp, m
                    if newest:
                        di.mark_downloaded(int(rid), _link_hash(task.get("link") or ""), newest)
                except Exception:  # noqa: BLE001 — 单条记账失败不影响其它任务/下载流程
                    continue
        except Exception as e:  # noqa: BLE001
            print(f"record downloaded files warning: {e}")

    def on_download_finished(self):
        self.download_active = False
        # owner(A): 下载成功 → 回填 downloads_index, AI 分析此行/打开文件夹永远取最新那份(多地址也对)。
        self._v2_record_downloaded_files()
        if self.failed_task_list and self.auto_retries_current < self.MAX_AUTO_RETRIES:
            # Item 16: exponential back-off (5s / 15s / 60s / 300s).
            delay_idx = min(self.auto_retries_current, len(self.AUTO_RETRY_DELAYS_MS) - 1)
            delay = self.AUTO_RETRY_DELAYS_MS[delay_idx]
            self.auto_retries_current += 1
            self.lbl_task_stats.setText(
                self.lbl_task_stats.text()
                + f" | 第 {self.auto_retries_current}/{self.MAX_AUTO_RETRIES} 次自动重试（{delay // 1000}秒后开始）"
            )
            QTimer.singleShot(delay, self.auto_execute_retry)
            return
        self.btn_refresh_lark_data.setEnabled(True)
        self.btn_select_dir.setEnabled(True)
        self.cmb_save_mode.setEnabled(True)
        self.set_table_sorting_enabled(True)
        self.btn_pause.setEnabled(False)
        self.btn_resume.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        self.check_ready()
        self.btn_retry_failed.setEnabled(len(self.failed_task_list) > 0)
        if self.failed_task_list:
            QMessageBox.warning(
                self,
                "部分任务未完成",
                f"经过 {self.auto_retries_current} 次自动重试后，仍有 {len(self.failed_task_list)} 个任务未能下载完整。\n\n请查阅表格中的错误原因，可继续手动重试。",
            )
        else:
            QMessageBox.information(self, "完成", "筛选出的附件已按照数量校验规则执行完毕。")

    def auto_execute_retry(self):
        # Auto-retry: do NOT touch the filter view; just re-enqueue the
        # currently-failed tasks (item 16).
        if not self.failed_task_list:
            return
        # Use the same retry path as the manual button.
        self.retry_failed_tasks()

    def retry_failed_tasks(self):
        # Item 16 fix: previously this replaced filtered_records with just the
        # failed ones, which destroyed the user's current filter view. Now we
        # keep the display intact, paint the failed rows yellow, and enqueue
        # only the failed tasks for re-download.
        if not self.failed_task_list:
            QMessageBox.information(self, "提示", "当前没有失败任务可重试。")
            return
        failed_ids = {item.get("record_id") for item in self.failed_task_list}
        # Highlight failed rows yellow (will be cleared as they succeed).
        if hasattr(self.table_model, "set_retry_highlight"):
            try:
                self.table_model.set_retry_highlight(failed_ids)
            except Exception:
                pass
        # Phase 13.2 — also highlight failed L1 rows in the v2 grid.
        if self._v2_dyn_grid is not None:
            try:
                # v2 grid keys rows by composite row_id (e.g. "42-L1"); map
                # failed record_ids to all of their split rows so children
                # are highlighted too.
                row_ids = set()
                eng = self._costflow_split_engine
                if eng is not None:
                    for rid in failed_ids:
                        for r in eng.rows_by_record.get(rid, []):
                            row_ids.add(r.row_id)
                if row_ids:
                    self._v2_dyn_grid.mark_retry(row_ids)
            except Exception as e:
                print(f"v2 mark_retry warning: {e}")
        # Build worker data from the failed tasks without changing filter view.
        worker_data = []
        for item in self.failed_task_list:
            task = item.copy()
            rid = task.get("record_id")
            try:
                task["row_idx"] = next(
                    i for i, r in enumerate(self.filtered_records) if r.get("record_id") == rid
                )
            except StopIteration:
                pass
            worker_data.append(task)
        self.failed_task_list = []
        self.btn_retry_failed.setEnabled(False)
        if not worker_data:
            return
        self.prepare_download_ui(worker_data)
        self.worker = DownloadWorker(worker_data, self.save_dir, self.chk_show_browser.isChecked())
        self.connect_download_worker()
        self.worker.emit_global_stats()
        self.worker.start()

    def open_link(self, row):
        record = self.record_at_model_row(row)
        if not record:
            return
        self._v2_open_authoritative_record_link(record)

    def open_task_folder(self, row):
        record = self.record_at_model_row(row)
        if not record:
            return
        if not self.save_dir:
            QMessageBox.information(self, "提示", "请先选择保存地址。")
            return
        record = record.copy()
        record["save_mode"] = self.cmb_save_mode.currentData()
        folder_path = build_task_dir(self.save_dir, record)
        if not os.path.isdir(folder_path):
            QMessageBox.information(self, "提示", f"该任务文件夹还不存在：\n{folder_path}")
            return
        os.startfile(folder_path)

    def update_row_status(self, row, text):
        self._update_v2_download_status(row, status=text)
        if row < len(self.filtered_records):
            self.filtered_records[row]["task_status_text"] = text
        self.table_model.update_record(row, {"task_status_text": text})
        if row in self.active_tasks_by_row:
            task_copy = self.active_tasks_by_row[row].copy()
            task_copy["task_status_text"] = text
            if any(
                mark in text
                for mark in ["失败", "超时", "未定位到下载入口", "未捕获下载", "❌", "数量不符"]
            ):
                if not any(
                    item.get("record_id") == task_copy.get("record_id")
                    for item in self.failed_task_list
                ):
                    self.failed_task_list.append(task_copy)
                    self.btn_retry_failed.setEnabled(True)

    def update_row_file_count(self, row, count):
        value = f"{count} 个文件"
        self._update_v2_download_status(row, expected=count)
        if row < len(self.filtered_records):
            self.filtered_records[row]["web_count_text"] = value
        self.table_model.update_record(row, {"web_count_text": value})

    def update_row_actual_count(self, row, count):
        value = f"{count}"
        self._update_v2_download_status(row, actual=count)
        if row < len(self.filtered_records):
            self.filtered_records[row]["actual_count_text"] = value
        self.table_model.update_record(row, {"actual_count_text": value})

    def update_row_validation(self, row, text):
        self._update_v2_download_status(row, validation=text)
        if row < len(self.filtered_records):
            self.filtered_records[row]["validation_text"] = text
        self.table_model.update_record(row, {"validation_text": text})

    def update_row_progress(self, row, downloaded, total):
        text = f"已下 {downloaded}/{total}" if total else "0%"
        self._update_v2_download_status(row, actual=downloaded, expected=total, progress=text)
        if row < len(self.filtered_records):
            self.filtered_records[row]["progress_text"] = text
        self.table_model.update_record(row, {"progress_text": text})

    def _update_v2_download_status(self, row, **updates):
        task = (getattr(self, "active_tasks_by_row", {}) or {}).get(row)
        if not task:
            return
        rid = task.get("record_id")
        if rid is None:
            return
        status = self._v2_download_status_by_record.setdefault(rid, {})
        status.update({k: v for k, v in updates.items() if v is not None})
        if "validation" in updates:
            status.setdefault("status", task.get("task_status_text", ""))
        task.update(
            {
                "task_status_text": status.get("status", task.get("task_status_text", "")),
                "web_count_text": f"{status.get('expected', '?')} 个文件",
                "actual_count_text": str(status.get("actual", 0)),
                "validation_text": status.get("validation", ""),
                "progress_text": status.get("progress", ""),
            }
        )
        self.active_tasks_by_row[row] = task
        self._v2_refresh_download_cells(record_id=rid)

    def _v2_refresh_download_cells(self, record_id=None):
        if self._v2_dyn_grid is None:
            return
        try:
            model = self._v2_dyn_grid.grid_model()
            rows = model._rows
            cols = model._cols
            col_idx = next((i for i, c in enumerate(cols) if c.key == "download_info"), -1)
            changed_rows = []
            for idx, grow in enumerate(rows):
                if record_id is not None and grow.record_id != record_id:
                    continue
                st = self._v2_download_status_by_record.get(grow.record_id)
                if not st:
                    continue
                actual = st.get("actual", 0)
                expected = st.get("expected", "?")
                status = st.get("status", "")
                progress = st.get("progress", "")
                validation = st.get("validation", "")
                grow.cells["download_info"] = (
                    f"{actual}/{expected} {progress} {status} {validation}".strip()
                )
                changed_rows.append(idx)
            if changed_rows and col_idx >= 0:
                for idx in changed_rows:
                    model.dataChanged.emit(model.index(idx, col_idx), model.index(idx, col_idx))
            self._v2_update_grid_summary_bar()
        except Exception as e:
            print(f"_v2_refresh_download_cells warning: {e}")

    def update_global_dash(
        self,
        total_success,
        completed_tasks,
        failed_tasks,
        skipped_tasks,
        remaining_tasks,
        elapsed_sec,
    ):
        total_tasks = completed_tasks + failed_tasks + skipped_tasks + remaining_tasks
        done = completed_tasks + failed_tasks + skipped_tasks
        avg = elapsed_sec / done if done else 0
        estimated_total = avg * total_tasks if done else 0
        remaining_sec = max(estimated_total - elapsed_sec, 0)
        self.lbl_task_stats.setText(
            f"数量：总{total_tasks} 已下载{done} 剩余{remaining_tasks} 成功{completed_tasks} 失败{failed_tasks} 跳过{skipped_tasks}"
        )
        self.lbl_file_stats.setText(f"文件：成功{total_success}")
        self.lbl_time_stats.setText(
            f"时间：预测总时间{self.format_seconds(estimated_total)} 已用{self.format_seconds(elapsed_sec)} 剩余{self.format_seconds(remaining_sec)}"
        )

    def format_seconds(self, seconds):
        m, s = divmod(int(seconds), 60)
        h, m = divmod(m, 60)
        return f"{h:02d}:{m:02d}:{s:02d}"
