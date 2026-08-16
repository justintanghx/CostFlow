"""Persistence, cache and local-save behavior for the CostFlow main window.

Extracted verbatim from ``CostFlow.py`` as a behavior-preserving mixin (an
intermediate step toward a fully composed controller). ``MainWindow`` mixes
this in, so every ``self`` reference resolves through the normal MRO and runtime
behavior is unchanged.

Heavier service/DAO symbols (``CellStateDAO``, ``AdjustmentLogDAO``,
``save_user_edits_to_workbook``, ``CloudClient`` ...) are imported lazily inside
the methods; only the module-level symbols below are needed here.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from costflow.services.error_guard import (
    safe_error_message as _ui_error_message,
)
from costflow.services.i18n import t as _ui_t


def _local_save_report_text(report) -> str:
    """Render a semantic local-save report without exposing backend exceptions."""

    lines = [
        _ui_t("ui.persistence.save.summary").format(
            cells=int(getattr(report, "cells_written", 0) or 0),
            records=int(getattr(report, "records_touched", 0) or 0),
        ),
        _ui_t("ui.persistence.save.target").format(
            path=str(getattr(report, "file_path", "") or "")
        ),
    ]
    backup_path = str(getattr(report, "backup_path", "") or "")
    if backup_path:
        lines.append(_ui_t("ui.persistence.save.backup").format(path=backup_path))
    errors = tuple(getattr(report, "errors", ()) or ())
    if errors:
        lines.append(_ui_t("ui.persistence.save.issues"))
    for error in errors:
        values = dict(error) if isinstance(error, dict) else {}
        reason_code = str(values.get("reason_code") or "unexpected")
        key = f"ui.persistence.save.error.{reason_code}"
        params = dict(values.get("params") or {})
        try:
            message = _ui_t(key).format(**params)
        except (KeyError, ValueError):
            message = _ui_t("ui.persistence.save.error.unexpected")
        diagnostics_id = str(values.get("diagnostics_id") or "")
        if diagnostics_id:
            message = _ui_t("error.message.with_diagnostics").format(
                message=message,
                diagnostics=_ui_t("error.detail.diagnostics_reference").format(
                    diagnostics_id=diagnostics_id
                ),
            )
        lines.append(f"  • {message}")
    return "\n".join(lines)


class PersistenceMixin:
    """DB-dirty tracking, cache snapshots, local save and cloud sync glue."""

    def _v2_mark_db_dirty(self, *, refresh_inputs: bool = True, contracts: bool = True) -> None:
        self._v2_db_generation = int(getattr(self, "_v2_db_generation", 0)) + 1
        if refresh_inputs:
            self._v2_refresh_input_cache = {}
        if contracts:
            self._v2_contracts_by_row_cache = None
        self._v2_cost_summary_cache = None
        self._v2_grid_rows_cache = {}  # C1: 每视角 base-rows 缓存(sig 已含 data_gen, 此处显式清兜底)
        cache = getattr(self, "_costflow_cache", None)
        if cache is not None and hasattr(cache, "mark_dirty"):
            try:
                cache.mark_dirty()
            except Exception as e:
                print(f"mark auto-cache dirty warning: {e}")

    def _v2_bump_data_gen(self) -> None:
        """数据改动后提升 ``_v2_db_generation`` + 清派生输入缓存(预算/合同/手改单元格等按 gen 缓存)。

        C1 防滞后: 有些改动路径只清了成本汇总缓存却没提升 data_gen → 按 gen 缓存的 ``_v2_cached_refresh_input``
        (预算/合同…)会**继续返回旧 gen 的陈旧值**, 即便重建也显示旧数(违反「编辑/同步/导入后绝不显旧数」)。
        这些路径改走本助手。与 ``_v2_mark_db_dirty`` 的区别: **不**调 ``cache.mark_dirty()``(不把拆分缓存
        标脏)——这些改动(计入动态开关/别名/字典/载入…)不改拆分行, 无需触发重拆。"""
        self._v2_db_generation = int(getattr(self, "_v2_db_generation", 0)) + 1
        self._v2_refresh_input_cache = {}
        self._v2_contracts_by_row_cache = None
        self._v2_cost_summary_cache = None
        self._v2_grid_rows_cache = {}  # C1: 每视角 base-rows 缓存(sig 已含 data_gen, 此处显式清兜底)

    def _v2_cached_refresh_input(self, key: str, loader):
        cache = getattr(self, "_v2_refresh_input_cache", None)
        if cache is None:
            cache = {}
            self._v2_refresh_input_cache = cache
        gen = int(getattr(self, "_v2_db_generation", 0))
        hit = cache.get(key)
        if hit is not None and hit[0] == gen:
            return hit[1]
        start = time.perf_counter()
        value = loader()
        cache[key] = (gen, value)
        self._v2_perf(f"refresh_input.{key}", start)
        return value

    def _v2_user_modified_cells(self):
        return self._v2_cached_refresh_input(
            "user_modified_cells", self._v2_user_modified_cells_uncached
        )

    def _v2_user_modified_cells_uncached(self):
        if self._costflow_db is None:
            return set()
        try:
            from costflow.db import CellStateDAO

            return {
                (record_id, column)
                for (record_id, column), override in CellStateDAO(self._costflow_db)
                .all_overrides()
                .items()
                if getattr(override, "is_user_modified", False)
            }
        except Exception as e:
            print(f"user modified cell lookup warning: {e}")
            return set()

    def _v2_adjustment_logs(self):
        return self._v2_cached_refresh_input("adjustment_logs", self._v2_adjustment_logs_uncached)

    def _v2_adjustment_logs_uncached(self):
        if self._costflow_db is None:
            return {}
        try:
            from costflow.db import AdjustmentLogDAO

            return AdjustmentLogDAO(self._costflow_db).effective_by_row()
        except Exception as e:
            print(f"adjustment log lookup warning: {e}")
            return {}

    def _v2_current_user_name(self) -> str:
        # Phase 1 登录: prefer the logged-in user's display name; fall back to the
        # OS account name when offline/single-machine (unchanged historical behaviour).
        sess = getattr(self, "session", None)
        if sess is not None and not sess.is_local and sess.label:
            return sess.label
        try:
            return (
                os.getlogin()
                or os.environ.get("COMPUTERNAME")
                or os.environ.get("USERNAME")
                or "?????"
            )
        except Exception:
            return os.environ.get("COMPUTERNAME") or os.environ.get("USERNAME") or "?????"

    def _v2_log_adjustment(
        self,
        *,
        record_id: int,
        row_id: str,
        column_key: str,
        original_value,
        old_value,
        new_value,
        action: str = "cell",
    ) -> None:
        if self._costflow_db is None:
            return
        try:
            from costflow.db import AdjustmentLogDAO

            AdjustmentLogDAO(self._costflow_db).append(
                record_id=int(record_id),
                row_id=row_id or str(record_id),
                column_key=str(column_key or ""),
                original_value="" if original_value is None else str(original_value),
                old_value="" if old_value is None else str(old_value),
                new_value="" if new_value is None else str(new_value),
                user_name=self._v2_current_user_name(),
                action=action,
            )
        except Exception as e:
            print(f"adjustment log append warning: {e}")
        # 审计重做(owner 2026-06-16): 单元格改动并进统一审计账 ``audit_log``(entity_type='cell')。
        # 这样 ①「查看单元格历史」改为按 (record_id, 列) 聚合 → 上云后汇总**全员**对该格的改动;
        # ②主「修改记录」与主数据增删改同表统一可读。结构性拆分操作(插入/收据拆分行)另有
        # ChangeLogDAO 独立记账(且无单元格旧→新语义), 不重复并入。
        self._v2_audit_cell_edit(
            record_id=record_id,
            row_id=row_id,
            column_key=column_key,
            old_value=old_value,
            new_value=new_value,
            action=action,
        )

    #: 结构性拆分操作的 action —— 它们没有「该格 旧→新」语义(用合成列键如 ``insert_split:<row>``),
    #: 各自经 ChangeLogDAO / 拆分持久化记账, 不并入**单元格**审计账(避免糊成一条不可读的 cell 改动)。
    #: ``ai_reconcile_split`` = AI 编辑拆分弹窗「应用(替换)」, 由 ``_v2_log_split_replace`` 专门记可读一笔。
    _STRUCTURAL_ADJUST_ACTIONS = frozenset({"insert_split", "receipt_split", "ai_reconcile_split"})

    def _v2_audit_cell_edit(
        self,
        *,
        record_id,
        row_id: str,
        column_key: str,
        old_value,
        new_value,
        action: str = "cell",
    ) -> None:
        """把一次单元格改动并进统一审计账 ``audit_log``(随 audit_log 上云、汇总全员)。

        - ``entity_type='cell'`` + ``entity_key=str(record_id)``(record_id=record_key 确定性哈希,
          跨机一致 → 各机对同一格的改动天然对得上) + ``field_key=列``。
        - ``old_value → new_value`` 用**紧邻上一次**的值(真审计链 A→B→C), 不是钉死的首值。
        - 带 ``project_id / project_name / source_window(视角)`` 供主「修改记录」可读展示与按项目过滤。
        失败只打印不抛(绝不因记账失败阻断用户编辑)。"""
        if self._costflow_db is None:
            return
        col = str(column_key or "")
        if action in self._STRUCTURAL_ADJUST_ACTIONS or col.startswith("insert_split:") or not col:
            return
        try:
            from costflow.db import ChangeLogDAO

            try:
                scope = self._v2_edit_scope_for_row(row_id or str(record_id), col)
            except Exception:
                scope = {}
            project_id = str((scope or {}).get("project_id", "") or "")
            project_name = ""
            eng = getattr(self, "_costflow_split_engine", None)
            if eng is not None and row_id:
                r = getattr(eng, "all_rows", {}).get(row_id)
                if r is not None:
                    project_name = str(
                        getattr(r, "recognized_project_name", "")
                        or getattr(r, "project_name", "")
                        or ""
                    )
            try:
                view_label = self._v2_current_view_label()
            except Exception:
                view_label = ""
            ChangeLogDAO(self._costflow_db).log_modify(
                entity_type="cell",
                entity_key=str(record_id),
                field_key=col,
                old_value="" if old_value is None else str(old_value),
                new_value="" if new_value is None else str(new_value),
                project_id=project_id,
                project_name=project_name,
                created_by=self._v2_current_user_name(),
                source_window=view_label,
            )
        except Exception as e:
            print(f"audit cell edit warning: {e}")

    def _v2_log_row_insert(
        self, *, record_id, row_id: str, kind: str = "拆分行", note: str = ""
    ) -> None:
        """审计(owner 2026-06-16): 把**新增行**(手动插入拆分行 / AI 拍照拆分)记进统一「修改记录」。

        进 ChangeLogDAO.log_insert(entity_type='split_row', action='insert') → 在修改记录里显示
        「新增·流程拆分行」, ``created_by`` = 当前登录用户(=点击/点 AI 的人, owner 要的"谁点谁负责")。
        带 project_id/项目名/视角; 随审计账上云汇总全员。失败只打印不抛(绝不阻断插行)。"""
        if self._costflow_db is None:
            return
        try:
            from costflow.db import ChangeLogDAO

            try:
                scope = self._v2_edit_scope_for_row(row_id or str(record_id))
            except Exception:
                scope = {}
            project_id = str((scope or {}).get("project_id", "") or "")
            project_name = ""
            eng = getattr(self, "_costflow_split_engine", None)
            if eng is not None and row_id:
                r = getattr(eng, "all_rows", {}).get(row_id)
                if r is not None:
                    project_name = str(
                        getattr(r, "recognized_project_name", "")
                        or getattr(r, "project_name", "")
                        or ""
                    )
            try:
                view_label = self._v2_current_view_label()
            except Exception:
                view_label = ""
            ChangeLogDAO(self._costflow_db).log_insert(
                entity_type="split_row",
                entity_key=str(row_id or record_id),
                project_id=project_id,
                project_name=project_name,
                created_by=self._v2_current_user_name(),
                source_window=view_label,
                payload={"label": kind, "note": note},
            )
        except Exception as e:
            print(f"_v2_log_row_insert warning: {e}")

    def _v2_log_split_replace(self, record_id, deleted_leaves, new_rows) -> None:
        """审计(owner 2026-06-16): AI 编辑拆分弹窗「应用(替换)」=删旧拆分→换新 → 进统一「修改记录」
        **可读一笔**(不再是糊成 "ai_reconcile_split: N行→M行" 的不可读单元格改动)。

        进 ChangeLogDAO.log_modify(entity_type='split_row', field_key='替换拆分'): ``old_value`` 逐行列出
        **被删的具体拆分**(项目/科目/金额, 手动改过的标 ⚠), ``new_value`` 列出**换成的拆分** →
        修改记录里"谁、什么时候、删了哪几行、换成哪几行"一目了然。``created_by`` = 当前登录用户(点的人)。
        失败只打印不抛(绝不阻断写回)。"""
        if self._costflow_db is None:
            return
        try:
            from costflow.db import ChangeLogDAO

            def _fmt_leaf(lf) -> str:
                try:
                    amt = float(getattr(lf, "split_amount", 0) or 0)
                except (TypeError, ValueError):
                    amt = 0.0
                mark = " ⚠手动" if getattr(lf, "is_user_modified", False) else ""
                proj = str(getattr(lf, "project_name", "") or "?")
                code = str(getattr(lf, "cost_code", "") or "?")
                return f"{proj} / {code} / ${amt:,.2f}{mark}"

            def _fmt_new(r) -> str:
                pname = str((r[1] if len(r) > 1 else "") or "?")
                code = str((r[2] if len(r) > 2 else "") or "?")
                try:
                    amt = float(r[3]) if len(r) > 3 else 0.0
                except (TypeError, ValueError):
                    amt = 0.0
                return f"{pname} / {code} / ${amt:,.2f}"

            old_desc = "；".join(_fmt_leaf(lf) for lf in (deleted_leaves or [])) or "（无）"
            new_desc = "；".join(_fmt_new(r) for r in (new_rows or [])) or "（无）"
            try:
                scope = self._v2_edit_scope_for_row(f"{record_id}-L1")
            except Exception:
                scope = {}
            project_id = str((scope or {}).get("project_id", "") or "")
            project_name = ""
            eng = getattr(self, "_costflow_split_engine", None)
            if eng is not None:
                r0 = getattr(eng, "all_rows", {}).get(f"{record_id}-L1")
                if r0 is not None:
                    project_name = str(
                        getattr(r0, "recognized_project_name", "")
                        or getattr(r0, "project_name", "")
                        or ""
                    )
            try:
                view_label = self._v2_current_view_label()
            except Exception:
                view_label = ""
            ChangeLogDAO(self._costflow_db).log_modify(
                entity_type="split_row",
                entity_key=str(record_id),
                field_key="替换拆分",
                old_value=old_desc,
                new_value=new_desc,
                project_id=project_id,
                project_name=project_name,
                created_by=self._v2_current_user_name(),
                source_window=view_label,
            )
        except Exception as e:
            print(f"_v2_log_split_replace warning: {e}")

    def _v2_log_field_edit(
        self,
        *,
        entity_type: str,
        entity_key: str,
        field_key: str,
        old_value,
        new_value,
        project_id: str = "",
        project_name: str = "",
        view_label: str = "",
    ) -> None:
        """★Bug1 修改记录补漏(owner 2026-06-24)统一助手: 把一次「字段编辑」并进 ``audit_log`` 让
        「修改记录」对话框可见。供主数据(项目信息/供应商/科目释义/合同台账/工人/无流程成本)、
        「是否计入动态」勾选、「归属合同」覆盖、项目预算工作簿等编辑路径**末端**调用。

        - ``entity_type`` 走既有词表 (``DATA_AUDIT_ENTITY_TYPES``), 不引新类型, 沿用 ``ChangeLogDialog``
          的 ``_ENTITY_ZH`` 翻译。
        - ``field_key`` 给可读列名(如「中文描述」「Cost Code」「合同金额」), 别给 raw 字段键。
        - ``project_id`` 留空="全局主数据"(供应商/科目释义/工人等无项目维度); 项目相关传 project_id。
        - ``view_label`` 不传则自动取当前视角名(``_v2_current_view_label``)。
        失败只打印不抛(绝不阻断用户编辑)。"""
        if self._costflow_db is None:
            return
        try:
            from costflow.db import ChangeLogDAO

            if not view_label:
                try:
                    view_label = self._v2_current_view_label()
                except Exception:
                    view_label = ""
            ChangeLogDAO(self._costflow_db).log_modify(
                entity_type=str(entity_type),
                entity_key=str(entity_key),
                field_key=str(field_key or ""),
                old_value="" if old_value is None else str(old_value),
                new_value="" if new_value is None else str(new_value),
                project_id=str(project_id or ""),
                project_name=str(project_name or ""),
                created_by=self._v2_current_user_name(),
                source_window=view_label,
            )
        except Exception as e:
            print(f"_v2_log_field_edit warning: {e}")

    def _v2_log_bulk_import(
        self,
        *,
        entity_type: str,
        row_count: int,
        file_name: str = "",
        project_id: str = "",
        project_name: str = "",
        view_label: str = "",
        label: str = "",
    ) -> None:
        """★Bug1 修改记录补漏(owner 2026-06-24): 批量 Excel 导入一次记**一条汇总**记录(行数+文件名),
        而非每行一条以免淹没记账本(owner 答复粒度选择)。供 ``_v2_import_*`` 在 commit 成功后调。

        action='insert'; payload={file, rows, label}; entity_key 用 ``import:<entity_type>:<时间戳>``
        防多次导入互相覆盖(audit 是 append-only, 但便于上游聚合查询)。失败只打印不抛。"""
        if self._costflow_db is None:
            return
        try:
            import time

            from costflow.db import ChangeLogDAO

            if not view_label:
                try:
                    view_label = self._v2_current_view_label()
                except Exception:
                    view_label = ""
            entity_key = f"import:{entity_type}:{int(time.time() * 1000)}"
            payload = {
                "file": str(file_name or ""),
                "rows": int(row_count or 0),
                "label": str(label or "批量导入"),
            }
            ChangeLogDAO(self._costflow_db).log_insert(
                entity_type=str(entity_type),
                entity_key=entity_key,
                project_id=str(project_id or ""),
                project_name=str(project_name or ""),
                created_by=self._v2_current_user_name(),
                source_window=view_label,
                payload=payload,
            )
        except Exception as e:
            print(f"_v2_log_bulk_import warning: {e}")

    def _v2_open_cache_folder(self) -> None:
        cache = getattr(self, "_costflow_cache", None)
        if cache is None:
            QMessageBox.information(self, _ui_t("ui.chrome.cache_management"), _ui_t("ui.chrome.cache_service_is_not_ready"))
            return
        path = cache.cache_dir_path()
        if not path or not os.path.isdir(path):
            QMessageBox.warning(self, _ui_t("ui.chrome.cache_management"), _ui_t("ui.controller.persistence.v2_open_cache_folder.message").format(path=path))
            return
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as e:
            QMessageBox.warning(self, _ui_t("ui.chrome.cache_management"), _ui_error_message('ui.cache.open_folder_failed', e, context='persistence._v2_open_cache_folder'))

    def _v2_snapshot_now(self) -> None:
        cache = getattr(self, "_costflow_cache", None)
        if cache is None:
            QMessageBox.information(self, _ui_t("ui.chrome.cache_management"), _ui_t("ui.chrome.cache_service_is_not_ready"))
            return
        try:
            if hasattr(cache, "mark_dirty"):
                cache.mark_dirty()
            cache.snapshot_async()
        except Exception as e:
            QMessageBox.warning(self, _ui_t("ui.chrome.cache_management"), _ui_error_message('ui.cache.snapshot_start_failed', e, context='persistence._v2_snapshot_now'))
            return
        QMessageBox.information(
            self, _ui_t("ui.chrome.cache_management"), _ui_t("ui.chrome.snapshot_generation_started_in_the_background_it_will_be_written_to_the_auto_cache_directory_upon_completion")
        )

    def _v2_export_latest_snapshot(self) -> None:
        cache = getattr(self, "_costflow_cache", None)
        if cache is None:
            QMessageBox.information(self, _ui_t("ui.chrome.cache_management"), _ui_t("ui.chrome.cache_service_is_not_ready"))
            return
        snaps = cache.list_snapshots()
        if not snaps:
            QMessageBox.information(
                self, _ui_t("ui.chrome.cache_management"), _ui_t("ui.chrome.no_snapshots_available_for_export_please_click_generate_snapshot_now_first")
            )
            return
        latest = snaps[-1]
        default_name = os.path.basename(latest.path)
        dest, _ = QFileDialog.getSaveFileName(
            self,
            _ui_t("ui.controller.persistence.v2_export_latest_snapshot.title"),
            default_name,
            _ui_t("file_dialog.zip_archive.filter"),
        )
        if not dest:
            return
        try:
            cache.export_snapshot(latest.path, dest)
            QMessageBox.information(self, _ui_t("ui.chrome.cache_management"), _ui_t("ui.controller.persistence.v2_export_latest_snapshot.message").format(path=dest))
        except Exception as e:
            QMessageBox.warning(self, _ui_t("ui.chrome.cache_management"), _ui_error_message('ui.cache.snapshot_export_failed', e, context='persistence._v2_export_latest_snapshot'))

    def _v2_show_protected_cells_dialog(self) -> None:
        cache = getattr(self, "_costflow_cache", None)
        if cache is None:
            QMessageBox.information(self, _ui_t("ui.chrome.cache_management"), _ui_t("ui.chrome.cache_service_is_not_ready"))
            return
        rows = cache.protected_cells_dump()
        dlg = QDialog(self)
        dlg.setWindowTitle(_ui_t("ui.chrome.protected_conflict_cells"))
        dlg.resize(900, 520)
        layout = QVBoxLayout(dlg)
        hint = QLabel(
            _ui_t("ui.controller.persistence.v2_show_protected_cells_dialog.text").format(cell_count=len(rows))
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#5f6368;background:#f1f3f4;border-radius:4px;padding:6px;")
        layout.addWidget(hint)
        table = QTableWidget(len(rows), 5, dlg)
        table.setHorizontalHeaderLabels([_ui_t('ui.protected_cells.column.record_id'), _ui_t('ui.protected_cells.column.column'), _ui_t('ui.protected_cells.column.value'), _ui_t('ui.protected_cells.column.source'), _ui_t('ui.protected_cells.column.updated_at')])
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        for i, r in enumerate(rows):
            for j, key in enumerate(("record_id", "column", "value", "source", "updated_at")):
                item = QTableWidgetItem(str(r.get(key, "") or ""))
                table.setItem(i, j, item)
        table.resizeColumnsToContents()
        layout.addWidget(table, 1)
        btns = QHBoxLayout()
        btn_export = QPushButton(_ui_t("ui.controller.persistence.v2_show_protected_cells_dialog.text_2"), dlg)
        btn_close = QPushButton(_ui_t("common.close"), dlg)

        def export_csv():
            if not rows:
                QMessageBox.information(dlg, _ui_t("common.export"), _ui_t("ui.chrome.no_data_to_export"))
                return
            dest, _ = QFileDialog.getSaveFileName(
                dlg,
                _ui_t("ui.controller.persistence.export_csv.title"),
                "protected_cells.csv",
                _ui_t("file_dialog.csv.filter"),
            )
            if not dest:
                return
            try:
                import csv as _csv

                with open(dest, "w", encoding="utf-8-sig", newline="") as f:
                    writer = _csv.writer(f)
                    writer.writerow(
                        [
                            _ui_t("ui.protected_cells.column.record_id"),
                            _ui_t("ui.protected_cells.column.column"),
                            _ui_t("ui.protected_cells.column.value"),
                            _ui_t("ui.protected_cells.column.source"),
                            _ui_t("ui.protected_cells.column.updated_at"),
                        ]
                    )
                    for r in rows:
                        writer.writerow(
                            [
                                r.get("record_id", ""),
                                r.get("column", ""),
                                r.get("value", ""),
                                r.get("source", ""),
                                r.get("updated_at", ""),
                            ]
                        )
                QMessageBox.information(dlg, _ui_t("common.export"), _ui_t("ui.controller.persistence.export_csv.message").format(path=dest))
            except Exception as e:
                QMessageBox.warning(dlg, _ui_t("common.export"), _ui_error_message('ui.protected_cells.export_failed', e, context='persistence.export_csv'))

        btn_export.clicked.connect(export_csv)
        btn_close.clicked.connect(dlg.accept)
        btns.addStretch()
        btns.addWidget(btn_export)
        btns.addWidget(btn_close)
        layout.addLayout(btns)
        dlg.exec()

    def _v2_save_local(self) -> None:
        """Persist user-modified cells back to the active workbook.

        Reads from ``cell_state`` (is_user_modified=1) and rewrites the
        matching cells in ``Lark&Ramp_total``. The source path is the same
        one the loader used (`self._costflow_excel_path`).

        Phase 4.5 — runs ``split_engine.validate_for_save`` before writing
        and refuses to save if any record has < 2 二级 / < 2 三级 rows.
        """
        excel_path = getattr(self, "_costflow_excel_path", "") or ""
        if not excel_path:
            QMessageBox.warning(
                self,
                _ui_t("tb.save.local"),
                _ui_t("ui.chrome.no_lark_ramp_file_has_been_loaded_cannot_save"),
            )
            return
        if self._costflow_db is None:
            QMessageBox.warning(self, _ui_t("tb.save.local"), _ui_t("ui.chrome.database_not_initialized"))
            return
        records = getattr(self, "_costflow_records", None) or []
        if not records:
            QMessageBox.warning(self, _ui_t("tb.save.local"), _ui_t("ui.chrome.no_records_have_been_loaded"))
            return

        # Phase 4.5 — block saves while split-row counts are invalid.
        engine = getattr(self, "_costflow_split_engine", None)
        if engine is not None:
            try:
                issues = engine.validate_for_save()
            except Exception as e:
                print(f"validate_for_save warning: {e}")
                issues = []
            if issues:
                preview = "\n".join(f"• {iss.message}" for iss in issues[:10])
                QMessageBox.warning(
                    self,
                    _ui_t("ui.chrome.repair_required_before_saving"),
                    _ui_t('ui.persistence.save.split_structure_incomplete').format(issue_preview=preview) + (_ui_t('ui.persistence.save.additional_issues').format(extra_count=len(issues) - 10) if len(issues) > 10 else ''),
                )
                return

        reply = QMessageBox.question(
            self,
            _ui_t("tb.save.local"),
            _ui_t("ui.controller.persistence.v2_save_local.message").format(path=excel_path),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            from costflow.services.local_save import save_user_edits_to_workbook
        except Exception as e:
            QMessageBox.critical(self, _ui_t("tb.save.local"), _ui_error_message('ui.persistence.save.module_unavailable', e, context='persistence._v2_save_local'))
            return

        # Heavy openpyxl roundtrip can block the UI on big files. Wrap in a
        # busy cursor so the user sees feedback.
        from PyQt6.QtCore import Qt as _Qt
        from PyQt6.QtGui import QGuiApplication

        QGuiApplication.setOverrideCursor(_Qt.CursorShape.WaitCursor)
        try:
            try:
                report = save_user_edits_to_workbook(
                    excel_path,
                    records,
                    self._costflow_db,
                )
            except Exception as error:
                QMessageBox.warning(
                    self,
                    _ui_t("ui.chrome.save_notice"),
                    _ui_error_message(
                        "ui.persistence.save.error.unexpected",
                        error,
                        context="persistence._v2_save_local",
                    ),
                )
                return
        finally:
            QGuiApplication.restoreOverrideCursor()

        summary = _local_save_report_text(report)
        if report.ok:
            QMessageBox.information(
                self, _ui_t("ui.chrome.save_successful"), summary
            )
        else:
            QMessageBox.warning(self, _ui_t("ui.chrome.save_notice"), summary)

    def _cloud_sync_action(self, *, direction: str, silent_if_logged_out: bool = False) -> None:
        """Handle ``sync.upload`` / ``sync.pull`` toolbar actions.

        Lazily builds the ``CloudClient`` from ``costflow.services.cloud``;
        prompts for login if not authenticated. The actual push / pull
        implementation lives in CloudClient — this wrapper just translates
        between PyQt widgets and the service layer.

        ``silent_if_logged_out`` (大改造III 第二验收批 item3): for *side-effect*
        syncs triggered by a local action (e.g. importing 科目释义), never pop the
        login dialog — if the user isn't already logged in, just skip silently.
        Only the explicit toolbar sync buttons should ever prompt for login.
        """
        try:
            from costflow.services.business_api_read_models import business_api_read_models_enabled

            if self._costflow_db is not None and business_api_read_models_enabled(self._costflow_db):
                try:
                    self._costflow_db.set_outbox_enabled(False)
                except Exception:
                    pass
                if not silent_if_logged_out:
                    QMessageBox.information(
                        self,
                        _ui_t('ui.chrome.cloud_sync'),
                        _ui_t('ui.cloud_sync.business_api_mode'),
                    )
                return
        except Exception:
            pass

        client = None
        try:
            from costflow.services.cloud import CloudClient

            if self._costflow_db is not None:
                client = CloudClient(self._costflow_db)
                client.restore_user_from_settings()
        except Exception as e:
            print(f"CloudClient init warning: {e}")

        # Side-effect syncs must never nag for login — bail out quietly.
        if silent_if_logged_out and (client is None or not client.is_logged_in):
            return

        # Authenticate first if needed.
        if client is None or not client.is_logged_in:
            try:
                from costflow.views.cloud_login_dialog import CloudLoginDialog

                dlg = CloudLoginDialog(client=client, parent=self)
                if dlg.exec() != QDialog.DialogCode.Accepted:
                    return
            except Exception as e:
                QMessageBox.warning(self, _ui_t("ui.chrome.cloud_sync"), _ui_error_message('ui.cloud_sync.login_dialog_unavailable', e, context='persistence._cloud_sync_action'))
                return
            if client is None or not client.is_logged_in:
                # Either supabase isn't installed (stub case) or the user
                # cancelled. The dialog already showed the appropriate hint.
                return

        # Perform the sync via the unified SyncEngine (Phase 4 M4.4): besides the
        # cell_state water-line (lane A) it also drains/pulls the cloud_* mirror
        # tables (lane B). ``direction`` 仍支持 upload / pull, 并新增 sync(双向)。
        try:
            from costflow.services.sync_engine import SyncEngine

            engine = SyncEngine(client, self._costflow_db)
            if direction == "upload":
                res = engine.push()
                pushed = (
                    int(res.get("pushed", 0))
                    + int(res.get("deleted", 0))
                    + int(res.get("cell_state", 0))
                )
                QMessageBox.information(
                    self,
                    _ui_t("ui.controller.persistence.cloud_sync_action.title"),
                    _ui_t('ui.cloud_sync.uploaded').format(change_count=pushed) if pushed else _ui_t('ui.cloud_sync.nothing_to_upload'),
                )
            elif direction == "sync":
                res = engine.sync()
                up = (
                    int(res["push"].get("pushed", 0))
                    + int(res["push"].get("deleted", 0))
                    + int(res["push"].get("cell_state", 0))
                )
                down = int(res["pull"].get("applied", 0)) + int(res["pull"].get("cell_state", 0))
                conflicts = int(res["pull"].get("conflicts", 0)) + int(
                    res["pull"].get("cell_state_conflicts", 0)
                )
                msg = _ui_t("ui.controller.persistence.cloud_sync_action.message_3").format(uploaded_count=up, downloaded_count=down)
                if conflicts:
                    msg += _ui_t("ui.cloud_sync.conflicts_resolved").format(
                        conflict_count=conflicts
                    )
                QMessageBox.information(self, _ui_t("ui.controller.persistence.cloud_sync_action.title_2"), msg)
            else:  # pull / 其它 → 拉取
                res = engine.pull()
                applied = int(res.get("applied", 0)) + int(res.get("cell_state", 0))
                conflicts = int(res.get("conflicts", 0)) + int(res.get("cell_state_conflicts", 0))
                msg = _ui_t("ui.controller.persistence.cloud_sync_action.message_4").format(applied_count=applied)
                if conflicts:
                    msg += _ui_t("ui.cloud_sync.conflicts_resolved").format(
                        conflict_count=conflicts
                    )
                QMessageBox.information(self, _ui_t("ui.controller.persistence.cloud_sync_action.title_3"), msg)
        except Exception as e:
            import traceback

            traceback.print_exc()
            QMessageBox.warning(self, _ui_t("ui.chrome.cloud_sync"), _ui_error_message('error.operation_failed.message', e, context='persistence._cloud_sync_action'))
        finally:
            # B4: 手动同步后刷新「同步冲突」角标(可能刚产生新的被覆盖记录)。
            try:
                refresh_badge = getattr(self, "_v2_refresh_conflict_badge", None)
                if refresh_badge is not None:
                    refresh_badge()
            except Exception:
                pass

    def _v2_persist_split_records(self, record_ids) -> None:
        """Persist edited split rows to the incremental split cache."""
        cache = getattr(self, "_costflow_split_cache", None)
        engine = getattr(self, "_costflow_split_engine", None)
        if cache is None or engine is None:
            return
        excel_path = getattr(self, "_costflow_excel_path", None) or getattr(self, "excel_path", "")
        if not excel_path:
            return
        ids = list(dict.fromkeys(record_ids or []))
        try:
            cache.update_for_records(excel_path, engine, ids)
        except Exception as e:
            print(f"split cache update warning: {e}")
        self._v2_enqueue_split_rows(ids)  # v28: 持久化后把这些 record 的手动拆分行入队上云

    def _v2_replace_record_rows(self, record_ids) -> None:
        """全量替换若干 record 的拆分行(删该 record 全部再插)。识别重构/撤销/返回初始 用——
        update_for_records 的安全阀只删自动行，删不掉已不在引擎里的旧用户行。"""
        cache = getattr(self, "_costflow_split_cache", None)
        engine = getattr(self, "_costflow_split_engine", None)
        if cache is None or engine is None:
            return
        ids = list(dict.fromkeys(record_ids or []))
        db = getattr(self, "_costflow_db", None)
        # ★审计 A5(2026-06-21): replace_record_rows 会**硬删**该 record 全部行(含已上云的手动行)再插自动行。
        # 被移除/改回自动的手动行若不补墓碑/不重推 → 云端孤儿(别机仍按已撤销的人工项目/CostCode/金额算 +
        # 对账假红灯 + 全量补齐时墙钟 LWW 复活已撤销的人工拆分)。故替换前快照手动行标识列, 替换后据其新状态收口。
        manual_before = []
        if db is not None and ids:
            try:
                ph = ",".join("?" for _ in ids)
                manual_before = db.fetchall(
                    f"SELECT row_id, record_id, level, sort_order FROM split_rows "
                    f"WHERE org_id='local' AND is_user_modified=1 AND COALESCE(is_deleted,0)=0 "
                    f"AND record_id IN ({ph})",  # noqa: S608 — 占位符参数化
                    tuple(int(i) for i in ids),
                )
            except Exception as e:  # noqa: BLE001
                print(f"_v2_replace_record_rows snapshot warning: {e}")
        try:
            cache.replace_record_rows(engine, ids)
        except Exception as e:
            print(f"split cache replace warning: {e}")
        self._v2_reconcile_reverted_manual_rows(manual_before)
        self._v2_enqueue_split_rows(ids)  # v28: 仍按原逻辑补推现存手动行

    def _v2_reconcile_reverted_manual_rows(self, manual_before) -> None:
        """审计 A5: 替换后, 对快照里的手动行按新状态收口云端(否则孤儿: 别机显旧人工值/对账假红灯/复活)。
        - 该 row_id 现已不在库(新增手动行被撤销)→ 补一条 ``is_deleted=1`` 墓碑 + 入队 → 别机据此删。
        - 该 row_id 现是**自动行**(编辑过的自动行被改回自动, 同确定性 row_id)→ 显式入队推自动内容覆盖云端
          旧手动孤儿(别机据此回到自动; 自动内容跨机同源, 幂等)。对账两侧均按 is_user_modified=1 口径(见
          reconcile 对称过滤), 故云端这条 is_user_modified=0 行不再造成假红灯。"""
        db = getattr(self, "_costflow_db", None)
        enq = getattr(self, "_v2_enqueue_sync", None)
        if db is None or enq is None or not manual_before:
            return
        import time as _t

        now = str(_t.time())
        for r in manual_before:
            rid = str(r["row_id"])
            try:
                cur = db.fetchone(
                    "SELECT is_user_modified FROM split_rows WHERE org_id='local' AND row_id=?",
                    (rid,),
                )
                if cur is None:  # 硬删且未以同 row_id 重插 → 补墓碑
                    db.execute(
                        "INSERT INTO split_rows(row_id, record_id, level, sort_order, "
                        "is_user_modified, updated_at, org_id, revision, is_deleted) "
                        "VALUES(?,?,?,?,1,?, 'local', 1, 1)",
                        (rid, int(r["record_id"]), int(r["level"]), int(r["sort_order"] or 0), now),
                    )
                # 无论补墓碑(canonical reread 据 is_deleted=1 推删)还是改回自动(推自动内容覆盖孤儿), 都入队。
                enq("split_row", rid, {"org_id": "local", "row_id": rid})
            except Exception as e:  # noqa: BLE001 — 单行收口失败不阻断其余
                print(f"_v2_reconcile_reverted_manual_rows warning: {e}")

    def _v2_enqueue_split_rows(self, record_ids) -> None:
        """v28 全量上云 Part 2: 把给定 record 的**手动**拆分行(is_user_modified=1, 含软删 tombstone)
        按 row_id 入队上云。自动行(is_user_modified=0)不入队 —— 它们在别机由同源数据重算, 无需同步。

        实际推送由 SyncEngine 走 ``_canonical_row`` 在 push 时重读该 row_id 的**当前**整行(含 is_deleted),
        故本方法只管把 row_id 排进队列, 删除/恢复造成的 is_deleted 变化在 push 时自然带上。
        cloud 未配置时 ``_v2_enqueue_sync`` 空转, 单机零影响。"""
        db = getattr(self, "_costflow_db", None)
        enq = getattr(self, "_v2_enqueue_sync", None)
        if db is None or enq is None:
            return
        ids = [int(r) for r in dict.fromkeys(record_ids or []) if r is not None]
        if not ids:
            return
        try:
            ph = ",".join("?" for _ in ids)
            rows = db.fetchall(
                f"SELECT row_id FROM split_rows WHERE org_id='local' AND is_user_modified=1 "
                f"AND record_id IN ({ph})",  # noqa: S608 — 占位符参数化
                tuple(ids),
            )
            for r in rows:
                rid = str(r["row_id"])
                enq("split_row", rid, {"org_id": "local", "row_id": rid})
        except Exception as e:  # noqa: BLE001 — 入队失败不阻断本地编辑
            self._v2_log_sync_warning("_v2_enqueue_split_rows", e)
