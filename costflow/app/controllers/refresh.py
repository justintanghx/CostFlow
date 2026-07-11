"""Lark / Ramp data-refresh orchestration for the main window.

Extracted verbatim from ``CostFlow.py`` as a behavior-preserving mixin (an
intermediate step toward a composed controller). ``MainWindow`` mixes
``RefreshMixin`` in, so every ``self`` reference resolves through the normal MRO
and runtime behavior is unchanged.

The actual browser automation lives in ``costflow.integrations`` (Speed/Payment
Lark + Ramp workers); this mixin only sequences those workers, wires their Qt
signals to UI state and reloads the workbook when a combined refresh finishes.
"""

from __future__ import annotations

import os

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QDialog, QMessageBox

from costflow.constants import (
    SOURCE_LABELS,
    SOURCE_PAYMENT_LARK,
    SOURCE_PROJECT,
    SOURCE_RAMP,
    SOURCE_SPEED_LARK,
)
from costflow.integrations import (
    PaymentLarkRefreshWorker,
    RampDataRefreshWorker,
    SpeedLarkRefreshWorker,
)


def format_ingest_summary(
    label, rows_imported, new_count, affected_projects,
    conflicts_logged=0, identity_migrated=0,
) -> str:
    """R13: 数据源导入/更新摘要——本次行数 + 新增条数 + 涉及项目(大概内容)。manual 与 online 共用。

    R1/R2: 另带「自动迁移改名流程的手改」与「源改∩你改过、待复核」(默认 0 → 不显示, 向后兼容)。"""
    parts = [f"{label}：本次共 {int(rows_imported or 0)} 行"]
    if new_count:
        seg = f"其中新增 {int(new_count)} 条"
        projs = list(affected_projects or [])
        if projs:
            preview = "、".join(projs[:5])
            more = f" 等 {len(projs)} 个项目" if len(projs) > 5 else ""
            seg += f"，涉及项目：{preview}{more}"
        parts.append(seg)
    if identity_migrated:
        parts.append(f"自动迁移 {int(identity_migrated)} 笔改名流程的手改")
    if conflicts_logged:
        parts.append(
            f"{int(conflicts_logged)} 笔流程源已变更且你改过、待复核（账户▾ → 同步冲突）"
        )
    return "，".join(parts)


class RefreshMixin:
    """Sequences Lark/Ramp refresh workers and reacts to their Qt signals."""

    def _build_flow_source_import_adapter(self):
        import_adapter = None
        business_api_mode = True
        import_adapter_error: Exception | None = None
        db = getattr(self, "_costflow_db", None)
        if db is None:
            import_adapter_error = RuntimeError("Business API source refresh requires an initialized database")
            self._mark_business_api_source_unavailable()
            return business_api_mode, import_adapter, import_adapter_error
        try:
            from costflow.services.business_api_read_models import business_api_read_models_enabled

            business_api_mode = business_api_read_models_enabled(db)
            if business_api_mode:
                from costflow.services.business_api_source_imports import (
                    BusinessApiFlowSourceImportAdapter,
                )

                import_adapter = BusinessApiFlowSourceImportAdapter(
                    db,
                    getattr(self, "_costflow_cloud", None),
                )
        except Exception as e:
            import_adapter_error = e
            print(f"source import adapter warning: {e}")
        if business_api_mode and import_adapter is None:
            self._mark_business_api_source_unavailable()
        return business_api_mode, import_adapter, import_adapter_error

    def _mark_business_api_source_unavailable(self) -> None:
        """Keep source refresh fail-closed when the cloud import boundary is unavailable."""
        marker = getattr(self, "_set_business_api_source_unavailable", None)
        if callable(marker):
            marker()

    def ask_initial_lark_refresh(self):
        """Startup data-refresh prompt (Batch B2: costflow.StartupDialog)。

        owner 2026-06-18: 开机不要再自动弹这个「启动检查/导入」窗。默认**静默加载已有数据**,
        要更新数据源走「数据 → 从 Lark/Ramp 更新数据源」菜单(ask_manual_data_refresh)。
        想开回自动弹: 设置 ``startup.show_initial_refresh_dialog`` = "1"。"""
        try:
            from costflow.db import SettingsDAO

            show = (
                SettingsDAO(self._costflow_db).get("startup.show_initial_refresh_dialog", "0")
                == "1"
            )
        except Exception:
            show = False
        if not show:
            try:
                self.load_default_excel(startup=True)  # 静默加载已有数据, 不弹窗
            except Exception as e:  # noqa: BLE001
                print(f"startup silent load warning: {e}")
            return
        try:
            from costflow.views.startup_dialog import StartupDialog

            self._manual_import_done = False
            dlg = StartupDialog(
                self,
                cloud_enabled=False,
                source_meta=self._load_source_meta(),
                on_import=self._import_source_artifact_manual,
            )
            if dlg.exec() == QDialog.DialogCode.Accepted:
                sel = set(dlg.selected())
                selected_sources = sel & {
                    SOURCE_SPEED_LARK,
                    SOURCE_PAYMENT_LARK,
                    SOURCE_RAMP,
                    SOURCE_PROJECT,
                }
                if selected_sources:
                    self.start_lark_data_refresh(sources=selected_sources)
                else:
                    self.load_default_excel(startup=True)
            else:
                self.load_default_excel(startup=True)
            return
        except Exception as e:
            import traceback

            traceback.print_exc()
            print(f"StartupDialog failed, falling back to QMessageBox: {e}")
        # Fallback if StartupDialog import/exec fails.
        box = QMessageBox(self)
        box.setWindowTitle("获取最新 Lark/Ramp 数据")
        box.setText("请选择程序启动时要更新的数据源：")
        box.setInformativeText("如果暂时只调试 Ramp，可以选择“只更新 Ramp”。")
        btn_lark = box.addButton("只更新 Lark", QMessageBox.ButtonRole.AcceptRole)
        btn_ramp = box.addButton("只更新 Ramp", QMessageBox.ButtonRole.AcceptRole)
        btn_both = box.addButton("都更新", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("暂不更新", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(btn_ramp)
        box.exec()
        clicked = box.clickedButton()
        if clicked == btn_lark:
            self.start_lark_data_refresh(update_lark=True, update_ramp=False)
        elif clicked == btn_ramp:
            self.start_lark_data_refresh(update_lark=False, update_ramp=True)
        elif clicked == btn_both:
            self.start_lark_data_refresh(update_lark=True, update_ramp=True)
        else:
            self.load_default_excel(startup=True)

    def ask_manual_data_refresh(self):
        """Manual data-refresh prompt (Batch B2: costflow.StartupDialog)."""
        try:
            from costflow.views.startup_dialog import StartupDialog

            self._manual_import_done = False
            dlg = StartupDialog(
                self,
                cloud_enabled=False,
                source_meta=self._load_source_meta(),
                on_import=self._import_source_artifact_manual,
            )
            dlg.setWindowTitle("更新 Lark/Ramp 数据源")
            accepted = dlg.exec() == QDialog.DialogCode.Accepted
            selected_sources = set()
            if accepted:
                selected_sources = set(dlg.selected()) & {
                    SOURCE_SPEED_LARK,
                    SOURCE_PAYMENT_LARK,
                    SOURCE_RAMP,
                    SOURCE_PROJECT,
                }
            if selected_sources:
                # 勾选了在线下载 → 下载完成后自动重载。
                self.start_lark_data_refresh(sources=selected_sources)
            elif getattr(self, "_manual_import_done", False):
                # 只手动导入了本地文件(没勾下载) → 直接重载展示新数据。
                self.load_default_excel(startup=False)
            return
        except Exception as e:
            import traceback

            traceback.print_exc()
            print(f"StartupDialog (manual) failed, fallback: {e}")
        # Fallback if StartupDialog import/exec fails.
        box = QMessageBox(self)
        box.setWindowTitle("更新 Lark/Ramp 数据源")
        box.setText("请选择要更新的数据源：")
        box.setInformativeText("Source files will be uploaded to cloud and the display will refresh.")
        btn_lark = box.addButton("只更新 Lark", QMessageBox.ButtonRole.AcceptRole)
        btn_ramp = box.addButton("只更新 Ramp", QMessageBox.ButtonRole.AcceptRole)
        btn_both = box.addButton("都更新", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(btn_ramp)
        box.exec()
        clicked = box.clickedButton()
        if clicked == btn_lark:
            self.start_lark_data_refresh(update_lark=True, update_ramp=False)
        elif clicked == btn_ramp:
            self.start_lark_data_refresh(update_lark=False, update_ramp=True)
        elif clicked == btn_both:
            self.start_lark_data_refresh(update_lark=True, update_ramp=True)

    def _import_source_artifact_manual(self, source_key: str) -> bool:
        """Upload a user-selected source file to business_api for cloud import.

        Browser automation may still acquire Speed Lark / Payment Lark / Ramp
        files locally, but the authoritative parse/write boundary is cloud-side
        POST /imports/files. The desktop must not locally transform and
        persist source rows as production authority.
        """
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox

        if getattr(self, "_costflow_db", None) is None:
            QMessageBox.warning(self, "导入数据源", "数据库未初始化。")
            return False
        if self.refresh_active() or getattr(self, "download_active", False):
            QMessageBox.information(self, "导入数据源", "当前有下载/刷新任务在进行，请稍后再导入。")
            return False
        label = SOURCE_LABELS.get(source_key, source_key)
        if source_key == SOURCE_RAMP:
            file_filter = "数据文件 (*.xlsx *.xlsm *.csv *.zip);;所有文件 (*.*)"
        else:
            file_filter = "Excel (*.xlsx *.xlsm);;CSV (*.csv);;所有文件 (*.*)"
        path, _ = QFileDialog.getOpenFileName(
            self, f"选择 {label} 数据文件", self.script_dir(), file_filter
        )
        if not path:
            return False
        from costflow.integrations.source_ingestion import ingest_source_artifact

        business_api_mode, import_adapter, import_adapter_error = self._build_flow_source_import_adapter()
        if business_api_mode and import_adapter is None:
            message = "cloud source import setup failed"
            if import_adapter_error is not None:
                message = f"{message}:\n{import_adapter_error}"
            QMessageBox.warning(self, "Import Data Source", message)
            return False
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            report = ingest_source_artifact(
                source_key,
                path,
                self._costflow_db,
                import_adapter=import_adapter,
            )
        except Exception as e:  # pragma: no cover - defensive
            report = None
            err = str(e)
        finally:
            QApplication.restoreOverrideCursor()
        if report is None:
            QMessageBox.warning(self, "导入失败", f"{label} 导入出错：\n{err}")
            return False
        if not report.ok:
            QMessageBox.warning(
                self, "导入失败", f"{label} 导入失败：\n" + "\n".join(report.errors)
            )
            return False
        self._manual_import_done = True
        msg = (
            format_ingest_summary(
                label, report.rows_imported, report.new_count, report.affected_projects,
                conflicts_logged=getattr(report, "conflicts_logged", 0),
                identity_migrated=getattr(report, "identity_migrated", 0),
            )
            + "。\n关闭本窗口后将自动刷新展示。"
        )
        suspicious = getattr(report, "suspicious_amounts", None) or []
        if suspicious:
            # owner 2026-06-08: 金额防呆 —— 疑似异常(门牌/邮编误拼进金额)只告警复核, 不自动改值。
            lines = "\n".join(
                f"  · 流程 {s.get('request_no', '')}: 金额 {s.get('amount', '')}（{s.get('reason', '')}）"
                for s in suspicious[:10]
            )
            extra = "" if len(suspicious) <= 10 else f"\n  …另有 {len(suspicious) - 10} 条"
            msg += (
                f"\n\n⚠ 检测到 {len(suspicious)} 条「流程金额」异常巨大(疑似门牌号/邮编误拼进金额),"
                f"请在流程视角核对并手动修正:\n{lines}{extra}"
            )
        QMessageBox.information(self, "导入成功", msg)
        return True

    def refresh_active(self):
        return (
            bool(getattr(self, "refresh_pending", set()))
            or self.lark_refresh_active
            or self.ramp_refresh_active
        )

    def _r13_all_flow_keys(self) -> set[str]:
        """全部流程 record_key(R13 online: 刷新前后 diff 出新增)。"""
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return set()
        try:
            from costflow.services.business_api_read_models import business_api_read_models_enabled

            if business_api_read_models_enabled(db):
                return {
                    str(getattr(record, "record_key", "") or "")
                    for record in getattr(self, "_costflow_records", [])
                    if str(getattr(record, "record_key", "") or "").strip()
                }
        except Exception:
            pass
        try:
            return {
                str(r["record_key"])
                for r in db.fetchall("SELECT record_key FROM flow_transactions")
            }
        except Exception:
            return set()

    def _r13_projects_for_keys(self, keys) -> list:
        """这些 record_key 涉及的项目(desc_project_addr 去重, 大概内容)。"""
        db = getattr(self, "_costflow_db", None)
        keys = list(keys or [])[:800]
        if db is None or not keys:
            return []
        try:
            from costflow.services.business_api_read_models import business_api_read_models_enabled

            if business_api_read_models_enabled(db):
                selected = set(str(key or "").strip() for key in keys if str(key or "").strip())
                out: list = []
                for record in getattr(self, "_costflow_records", []):
                    record_key = str(getattr(record, "record_key", "") or "").strip()
                    if record_key not in selected:
                        continue
                    value = str(getattr(record, "desc_project_addr", "") or "").strip()
                    if value and value not in out:
                        out.append(value)
                return out
        except Exception:
            pass
        out: list = []
        try:
            ph = ",".join("?" for _ in keys)
            rows = db.fetchall(
                f"SELECT DISTINCT desc_project_addr FROM flow_transactions WHERE record_key IN ({ph})",
                tuple(keys),
            )
            for r in rows:
                p = str(r["desc_project_addr"] or "").strip()
                if p and p not in out:
                    out.append(p)
        except Exception:
            pass
        return out

    def start_lark_data_refresh(self, update_lark=True, update_ramp=True, sources=None):
        if self.download_active:
            QMessageBox.information(
                self, "正在下载", "当前已有下载任务运行，请完成或取消后再更新数据源。"
            )
            return
        if self.excel_worker and self.excel_worker.isRunning():
            QMessageBox.information(
                self, "正在导入", "当前正在导入 Excel，请等待完成后再更新数据源。"
            )
            return
        if self.refresh_active():
            return
        selected_sources = set(sources or [])
        if not selected_sources:
            if update_lark:
                selected_sources.update({SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK})
            if update_ramp:
                selected_sources.add(SOURCE_RAMP)
        if not selected_sources:
            self.load_default_excel(startup=True)
            return

        # 刷新前先生成一份完整快照，便于事后查看保护单元格/冲突或回滚。
        try:
            cache = getattr(self, "_costflow_cache", None)
            if cache is not None:
                cache.snapshot_async()
        except Exception as e:
            print(f"pre-refresh snapshot warning: {e}")

        self.refresh_failures = []
        self.refresh_successes = []
        self.refresh_pending = set(selected_sources)
        self.refresh_results = {}
        self.source_refresh_workers = {}
        # R13: 刷新前记录流程 record_key 快照, 完成后 diff 出"新增几条/涉及项目"告知用户。
        self._r13_keys_before = self._r13_all_flow_keys()
        self.defer_excel_calculation_for_batch = len(selected_sources) > 1
        self.pending_lark_sources = [
            key for key in (SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK) if key in selected_sources
        ]
        show_lark = bool(selected_sources & {SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK})
        show_ramp = SOURCE_RAMP in selected_sources
        labels = "、".join(SOURCE_LABELS.get(s, s) for s in selected_sources)
        self.set_refresh_ui(True, f"后台更新中：{labels}", show_lark=show_lark, show_ramp=show_ramp)
        if show_lark:
            self.update_lark_refresh_stage("Speed/Payment 后台更新中", 0)
            self.set_source_refresh_progress(
                SOURCE_SPEED_LARK, "等待开始", 0, visible=SOURCE_SPEED_LARK in selected_sources
            )
            self.set_source_refresh_progress(
                SOURCE_PAYMENT_LARK, "等待开始", 0, visible=SOURCE_PAYMENT_LARK in selected_sources
            )
        else:
            self.lbl_lark_refresh_status.setText("Lark: 本次跳过")
            self.lbl_lark_refresh_status.setStyleSheet("color: #5f6368; font-weight: bold;")
            self.set_source_refresh_progress(SOURCE_SPEED_LARK, "本次跳过", 0, visible=False)
            self.set_source_refresh_progress(SOURCE_PAYMENT_LARK, "本次跳过", 0, visible=False)
        if show_ramp:
            self.update_ramp_refresh_stage("正在等待用户导出/链接", 0)
            if hasattr(self, "btn_ramp_manual_done"):
                self.btn_ramp_manual_done.setVisible(True)
                self.btn_ramp_manual_done.setEnabled(True)
        else:
            self.lbl_ramp_refresh_status.setText("Ramp: 本次跳过")
            self.lbl_ramp_refresh_status.setStyleSheet("color: #5f6368; font-weight: bold;")

        for source_key in list(selected_sources):
            if source_key in {SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK}:
                continue
            worker = self._create_source_refresh_worker(source_key)
            if worker is None:
                self.refresh_pending.discard(source_key)
                self.refresh_failures.append(
                    f"{SOURCE_LABELS.get(source_key, source_key)}: 暂未接入自动更新"
                )
                continue
            self.source_refresh_workers[source_key] = worker
            if source_key == SOURCE_RAMP:
                worker.defer_excel_calculation = self.defer_excel_calculation_for_batch
                worker.progress.connect(self.on_ramp_refresh_progress)
                worker.require_action_signal.connect(self.show_ramp_refresh_action_warning)
                worker.succeeded.connect(
                    lambda target, artifact, sk=source_key: self.on_source_refresh_succeeded(
                        sk, target, artifact
                    )
                )
                worker.failed.connect(
                    lambda error, sk=source_key: self.on_source_refresh_failed(sk, error)
                )
            else:
                worker.progress.connect(
                    lambda text, sk=source_key: self.on_lark_source_refresh_progress(sk, text)
                )
                worker.require_login_signal.connect(self.show_lark_refresh_login_warning)
                worker.succeeded.connect(self.on_source_refresh_succeeded)
                worker.failed.connect(self.on_source_refresh_failed)
            worker.start()

        self._start_next_lark_source_refresh()
        self.finish_combined_refresh_if_ready()

    def _start_next_lark_source_refresh(self):
        if not getattr(self, "pending_lark_sources", None):
            return
        if any(
            key in self.source_refresh_workers and self.source_refresh_workers[key].isRunning()
            for key in (SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK)
        ):
            return
        source_key = self.pending_lark_sources.pop(0)
        try:
            worker = self._create_source_refresh_worker(source_key)
        except Exception as e:
            self.refresh_pending.discard(source_key)
            self.refresh_failures.append(f"{SOURCE_LABELS.get(source_key, source_key)}: {e}")
            self._start_next_lark_source_refresh()
            return
        if worker is None:
            self.refresh_pending.discard(source_key)
            self.refresh_failures.append(
                f"{SOURCE_LABELS.get(source_key, source_key)}: 暂未接入自动更新"
            )
            self._start_next_lark_source_refresh()
            return
        self.source_refresh_workers[source_key] = worker
        worker.defer_excel_calculation = self.defer_excel_calculation_for_batch
        worker.progress.connect(
            lambda text, sk=source_key: self.on_lark_source_refresh_progress(sk, text)
        )
        worker.require_login_signal.connect(self.show_lark_refresh_login_warning)
        worker.succeeded.connect(self.on_source_refresh_succeeded)
        worker.failed.connect(self.on_source_refresh_failed)
        worker.start()

    def _create_source_refresh_worker(self, source_key):
        business_api_mode, import_adapter, import_adapter_error = self._build_flow_source_import_adapter()
        if business_api_mode and import_adapter is None:
            message = "cloud source refresh setup failed"
            if import_adapter_error is not None:
                message = f"{message}: {import_adapter_error}"
            raise RuntimeError(message)
        if source_key == SOURCE_SPEED_LARK:
            return SpeedLarkRefreshWorker(self.script_dir(), import_adapter=import_adapter)
        if source_key == SOURCE_PAYMENT_LARK:
            return PaymentLarkRefreshWorker(self.script_dir(), import_adapter=import_adapter)
        if source_key == SOURCE_RAMP:
            return RampDataRefreshWorker(self.script_dir(), import_adapter=import_adapter)
        return None

    def set_refresh_ui(self, refreshing, text=None, show_lark=None, show_ramp=None):
        self.btn_refresh_lark_data.setEnabled(not refreshing)
        self.btn_start.setEnabled(False if refreshing else self.btn_start.isEnabled())
        self.btn_retry_failed.setEnabled(False if refreshing else self.btn_retry_failed.isEnabled())
        self.lark_refresh_progress.setVisible(refreshing if show_lark is None else bool(show_lark))
        self.ramp_refresh_progress.setVisible(refreshing if show_ramp is None else bool(show_ramp))
        if not refreshing and hasattr(self, "btn_ramp_manual_done"):
            self.btn_ramp_manual_done.setVisible(False)
        if not refreshing:
            for key in (SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK):
                self.set_source_refresh_progress(key, "空闲", 0, visible=False)
        if text:
            self.lbl_excel_status.setText(text)
            self.lbl_excel_status.setStyleSheet("color: #174ea6; font-weight: bold;")

    def restore_after_refresh(self):
        self.btn_refresh_lark_data.setEnabled(True)
        self.check_ready()
        self.btn_retry_failed.setEnabled(len(self.failed_task_list) > 0)

    def on_lark_refresh_progress(self, text):
        if text.startswith("__STAGE__|"):
            parts = text.split("|", 2)
            if len(parts) == 3:
                try:
                    self.update_lark_refresh_stage(parts[1], int(parts[2]))
                except ValueError:
                    pass

    def update_lark_refresh_stage(self, stage, percent):
        percent = max(0, min(100, percent))
        self.lbl_lark_refresh_status.setText(f"Lark: {stage}")
        self.lbl_lark_refresh_status.setStyleSheet("color: #174ea6; font-weight: bold;")
        self.lark_refresh_progress.setVisible(True)
        self.lark_refresh_progress.setValue(percent)
        self.lark_refresh_progress.setFormat(f"{percent}%")

    def on_lark_source_refresh_progress(self, source_key, text):
        if text.startswith("__STAGE__|"):
            parts = text.split("|", 2)
            if len(parts) == 3:
                try:
                    label = SOURCE_LABELS.get(source_key, source_key)
                    self.update_lark_refresh_stage(f"{label}: {parts[1]}", int(parts[2]))
                    self.set_source_refresh_progress(
                        source_key, parts[1], int(parts[2]), visible=True
                    )
                except ValueError:
                    pass

    def set_source_refresh_progress(self, source_key, stage, percent, visible=True):
        if source_key == SOURCE_SPEED_LARK:
            label = getattr(self, "lbl_speed_refresh_status", None)
            bar = getattr(self, "speed_refresh_progress", None)
            prefix = "Speed"
        elif source_key == SOURCE_PAYMENT_LARK:
            label = getattr(self, "lbl_payment_refresh_status", None)
            bar = getattr(self, "payment_refresh_progress", None)
            prefix = "Payment"
        else:
            return
        if label is not None:
            label.setText(f"{prefix}: {stage}")
            label.setStyleSheet(
                "color: #174ea6; font-weight: bold;"
                if visible
                else "color: #5f6368; font-weight: bold;"
            )
        if bar is not None:
            bar.setVisible(bool(visible))
            bar.setValue(max(0, min(100, int(percent))))
            bar.setFormat(f"{max(0, min(100, int(percent)))}%")

    def on_ramp_refresh_progress(self, text):
        if text.startswith("__STAGE__|"):
            parts = text.split("|", 2)
            if len(parts) == 3:
                try:
                    self.update_ramp_refresh_stage(parts[1], int(parts[2]))
                except ValueError:
                    pass

    def update_ramp_refresh_stage(self, stage, percent):
        percent = max(0, min(100, percent))
        self.lbl_ramp_refresh_status.setText(f"Ramp: {stage}")
        self.lbl_ramp_refresh_status.setStyleSheet("color: #6f42c1; font-weight: bold;")
        self.ramp_refresh_progress.setVisible(True)
        self.ramp_refresh_progress.setValue(percent)
        self.ramp_refresh_progress.setFormat(f"{percent}%")

    def show_lark_refresh_login_warning(self):
        QMessageBox.information(
            self,
            "需要飞书登录",
            "系统检测到您尚未登录飞书。\n\n请在弹出的浏览器窗口中完成登录，程序会自动继续导出最新数据。",
        )

    def show_ramp_refresh_action_warning(self, message):
        self.lbl_ramp_refresh_status.setText(f"Ramp: {message}")
        self.lbl_ramp_refresh_status.setStyleSheet("color: #6f42c1; font-weight: bold;")
        if hasattr(self, "btn_ramp_manual_done") and SOURCE_RAMP in getattr(
            self, "refresh_pending", set()
        ):
            self.btn_ramp_manual_done.setVisible(True)
            self.btn_ramp_manual_done.setEnabled(True)

    def confirm_ramp_manual_download_link(self):
        worker = getattr(self, "source_refresh_workers", {}).get(SOURCE_RAMP)
        if worker is not None and hasattr(worker, "confirm_manual_download_link_sent"):
            worker.confirm_manual_download_link_sent()
            self.lbl_ramp_refresh_status.setText("Ramp: 已确认，后台等待飞书链接表")
            self.lbl_ramp_refresh_status.setStyleSheet("color: #6f42c1; font-weight: bold;")
            self.btn_ramp_manual_done.setEnabled(False)
            self.btn_ramp_manual_done.setVisible(False)

    def on_source_refresh_succeeded(self, source_key, target_path, artifact_path):
        label = SOURCE_LABELS.get(source_key, source_key)
        self.refresh_pending.discard(source_key)
        self.refresh_successes.append(label)
        self.refresh_results[source_key] = ("success", target_path, artifact_path)
        self._set_source_meta(
            source_key,
            status="success",
            detail=os.path.basename(artifact_path or target_path or ""),
            excel_path=target_path or "",
        )
        if source_key == SOURCE_RAMP:
            self.update_ramp_refresh_stage("Ramp 数据已保存", 100)
            if hasattr(self, "btn_ramp_manual_done"):
                self.btn_ramp_manual_done.setVisible(False)
        else:
            self.update_lark_refresh_stage(f"{label} 数据已保存", 100)
            self.set_source_refresh_progress(source_key, "数据已保存", 100, visible=True)
            self._start_next_lark_source_refresh()
        self.schedule_refresh_reload()
        self.finish_combined_refresh_if_ready()

    def on_source_refresh_failed(self, source_key, error):
        label = SOURCE_LABELS.get(source_key, source_key)
        self.refresh_pending.discard(source_key)
        self.refresh_failures.append(f"{label}: {error}")
        self.refresh_results[source_key] = ("failed", error)
        self._set_source_meta(source_key, status="failed", detail=str(error), excel_path="")
        if source_key == SOURCE_RAMP:
            self.lbl_ramp_refresh_status.setText("Ramp: 更新失败")
            self.lbl_ramp_refresh_status.setStyleSheet("color: #d93025; font-weight: bold;")
            if hasattr(self, "btn_ramp_manual_done"):
                self.btn_ramp_manual_done.setVisible(False)
        else:
            self.lbl_lark_refresh_status.setText(f"{label}: 更新失败")
            self.lbl_lark_refresh_status.setStyleSheet("color: #d93025; font-weight: bold;")
            self.set_source_refresh_progress(source_key, "更新失败", 100, visible=True)
            self._start_next_lark_source_refresh()
        self.finish_combined_refresh_if_ready()

    def schedule_refresh_reload(self):
        if self.refresh_reload_timer is None:
            self.refresh_reload_timer = QTimer(self)
            self.refresh_reload_timer.setSingleShot(True)
            self.refresh_reload_timer.timeout.connect(self._run_scheduled_refresh_reload)
        self.refresh_reload_timer.start(900)

    def _run_scheduled_refresh_reload(self):
        if self.excel_worker and self.excel_worker.isRunning():
            self.schedule_refresh_reload()
            return
        self.lbl_excel_status.setText("Source data uploaded to cloud; refreshing display")
        self.lbl_excel_status.setStyleSheet("color: #174ea6; font-weight: bold;")
        self.load_default_excel(startup=True, allow_during_refresh=True)

    def finish_combined_refresh_if_ready(self):
        if self.refresh_active():
            return
        self.restore_after_refresh()
        if self.refresh_failures:
            detail = "\n\n".join(self.refresh_failures)
            if self.refresh_successes:
                self.lbl_excel_status.setText("部分数据源更新失败；成功项已写入并将自动刷新")
                self.lbl_excel_status.setStyleSheet("color: #d93025; font-weight: bold;")
                self.lbl_excel_status.setToolTip(detail)
            else:
                self.lbl_excel_status.setText("数据源更新失败")
                self.lbl_excel_status.setStyleSheet("color: #d93025; font-weight: bold;")
                self.lbl_excel_status.setToolTip(detail)
            # G1(owner 2026-06-23): 把**真实失败原因**弹出来——原来只埋在状态栏 tooltip 里, 用户只看到
            # 「更新失败」无从排查。常见真因=Lark/Ramp 未登录或网络不通(浏览器自动化连不上)。
            try:
                from PyQt6.QtWidgets import QMessageBox

                box = QMessageBox(self)
                box.setIcon(QMessageBox.Icon.Warning)
                box.setWindowTitle("数据源更新失败")
                box.setText(
                    "以下数据源更新失败。常见原因: Lark/Ramp 未登录、网络不通、"
                    "或工作簿被其它程序占用。点「Show Details」看具体错误:"
                )
                box.setDetailedText(detail)
                box.exec()
            except Exception as e:  # noqa: BLE001 — 弹窗失败不应中断刷新收尾
                print(f"refresh failure dialog warning: {e}")
        else:
            updated = " 和 ".join(self.refresh_successes) if self.refresh_successes else "所选"
            label_text = f"{updated} 数据源已更新，正在自动刷新"
            tip = ""
            # R13: diff 刷新前后 record_key → 告知"新增几条 / 涉及哪些项目"。
            try:
                before = getattr(self, "_r13_keys_before", None)
                if before is not None:
                    new_keys = self._r13_all_flow_keys() - before
                    if new_keys:
                        projs = self._r13_projects_for_keys(new_keys)
                        label_text = (
                            f"{updated} 数据源已更新：新增 {len(new_keys)} 条，正在自动刷新"
                        )
                        tip = format_ingest_summary("本次更新", len(new_keys), len(new_keys), projs)
                        if hasattr(self, "_v2_set_import_flash"):
                            self._v2_set_import_flash(new_keys)  # R13: 流程视角短暂标色新增行
            except Exception as e:
                print(f"R13 online diff warning: {e}")
            self.lbl_excel_status.setText(label_text)
            self.lbl_excel_status.setStyleSheet("color: #188038; font-weight: bold;")
            self.lbl_excel_status.setToolTip(tip)
