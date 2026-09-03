"""Cell-editing, split-row, contract and undo behavior for the main window.

Extracted verbatim from ``CostFlow.py`` as a behavior-preserving mixin (an
intermediate step toward a fully composed controller). ``MainWindow`` mixes
``EditingMixin`` in, so every ``self`` reference resolves through the normal MRO
and runtime behavior is unchanged. ``CellEditCommand`` lives here too because it
is the undo command paired with these edits; it talks to the window purely via
the ``window`` reference passed at construction (no import back into the shell).

Heavier engines/DAOs (``SplitEngine``/``ContractEngine``/``CellStateDAO`` ...)
are imported lazily inside the methods.
"""

from __future__ import annotations

import os
import uuid

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeySequence, QShortcut, QUndoCommand
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from costflow.services.error_guard import (
    safe_error_message as _ui_error_message,
)
from costflow.services.error_guard import (
    safe_permission_detail as _ui_permission_detail,
)
from costflow.services.i18n import t as _ui_t
from costflow.services.i18n import translator as _ui_translator
from costflow.text_utils import clean_text, parse_amount
from costflow.views.app_widgets import SearchDialog

#: bug#4 修复闸(owner 2026-06-27 铁律「整个软件用户改过的单元格永不被重算覆盖, 无论拆分行还是父行」):
#: 自动重识别 ``_v2_recognize_all_contract_scopes``(由 重算/切视角 触发)**跳过"用户碰过的合同"**——任一
#: 明细行 ``raw_json {"user_edited":true}``(含改码/清空/删除墓碑)即视为用户管理, 不再从合同名重识别覆盖。
#: 复用既有 user_edited 标记、不新增按钮/机制。**用户主动改合同头(金额/项目/名)仍走 _v2_regenerate_contract_lines
#: 正常重算**(test_edit_line_marks_user_edited_and_survives_amount_regen 保持绿)。默认开; 置
#: ``COSTFLOW_FREEZE_USER_CONTRACT=0`` 应急回退旧行为。
_FREEZE_USER_EDITED_CONTRACTS = os.environ.get("COSTFLOW_FREEZE_USER_CONTRACT", "1") != "0"


def _use_case_failure_message(result, fallback_key: str) -> str:
    """Render a stable use-case reason without exposing backend wording."""
    diagnostics = getattr(result, "diagnostics", None)
    if not isinstance(diagnostics, dict):
        return _ui_t(fallback_key)
    reason_code = str(diagnostics.get("reason_code") or "").strip()
    message_key = f"ui.edit.reason.{reason_code}"
    if not reason_code or not _ui_translator().has(message_key):
        return _ui_t(fallback_key)
    params = diagnostics.get("reason_params")
    return _ui_t(message_key).format(**(params if isinstance(params, dict) else {}))


class CellEditCommand(QUndoCommand):
    """Single-cell edit command for the v2 grid (item 9 — undo/redo).

    Persists the new value through ``CellStateDAO`` with source='user' and
    asks the parent ``MainWindow`` to refresh the grid row. ``undo()`` writes
    the original value back the same way so a Ctrl+Z fully reverses the edit.
    """

    def __init__(self, window, record_id, col_key, old_value, new_value, row_id=None, label=""):
        super().__init__(label or f"编辑 {col_key}")
        self.window = window
        self.record_id = int(record_id)
        self.row_id = row_id
        self.col_key = col_key
        self.old_value = "" if old_value is None else str(old_value)
        self.new_value = "" if new_value is None else str(new_value)

    def redo(self):
        self.window._v2_write_cell(
            self.record_id,
            self.col_key,
            self.new_value,
            row_id=self.row_id,
            old_value=self.old_value,
        )

    def undo(self):
        self.window._v2_write_cell(
            self.record_id,
            self.col_key,
            self.old_value,
            row_id=self.row_id,
            old_value=self.new_value,
        )

    def target(self):
        """撤销/重做后跳转高亮的目标格 (row_id, col_key)。"""
        return (self.row_id, self.col_key)


class SplitRestructureCommand(QUndoCommand):
    """识别项目名称多选重构(item #4 S2/S3)的可撤销命令。

    结构会变(增/删拆分行)，无法靠写回旧值还原 → 用深快照：
      redo: 首次先深快照该流程当前所有拆分行，再走 ``_v2_write_cell`` 应用重构。
      undo: 把深快照恢复回引擎并全量替换持久化。
    挂在现有 ``_v2_undo_stack`` 上，所以工具栏「撤销」/Ctrl+Z/右键「返回上一步」通用。
    """

    def __init__(self, window, record_id, row_id, col_key, new_value, old_value, label="拆分重构"):
        super().__init__(label)
        self.window = window
        self.record_id = int(record_id)
        self.row_id = row_id
        self.col_key = col_key
        self.new_value = "" if new_value is None else str(new_value)
        self.old_value = "" if old_value is None else str(old_value)
        self._before = None  # 深快照: List[SplitRow]

    def redo(self):
        import copy

        eng = getattr(self.window, "_costflow_split_engine", None)
        if eng is None:
            return
        if self._before is None:
            self._before = copy.deepcopy(eng.rows_by_record.get(self.record_id, []))
        self.window._v2_write_cell(
            self.record_id,
            self.col_key,
            self.new_value,
            row_id=self.row_id,
            old_value=self.old_value,
        )

    def undo(self):
        self.window._v2_restore_record_rows(self.record_id, self._before)

    def target(self):
        return (self.row_id, self.col_key)


class ResetSplitCommand(QUndoCommand):
    """返回初始(item #4 S3)：把一条流程的拆分重置为系统自动拆分(可撤销)。

    redo: 深快照该流程当前拆分行 → reset_record_to_auto → 全量替换持久化 + 刷新。
    undo: 恢复快照。同样挂在 ``_v2_undo_stack`` 上。
    """

    def __init__(self, window, record_id, label="返回初始"):
        super().__init__(label)
        self.window = window
        self.record_id = int(record_id)
        self._before = None

    def redo(self):
        import copy

        eng = getattr(self.window, "_costflow_split_engine", None)
        if eng is None:
            return
        if self._before is None:
            self._before = copy.deepcopy(eng.rows_by_record.get(self.record_id, []))
        rec = self.window._record_by_id(self.record_id)
        if rec is None:
            return
        eng.reset_record_to_auto(rec)
        self.window._v2_replace_record_rows([self.record_id])
        self.window._v2_mark_db_dirty(refresh_inputs=True, contracts=True)
        self.window._v2_refresh_all_views()

    def undo(self):
        self.window._v2_restore_record_rows(self.record_id, self._before)


class FieldEditCommand(QUndoCommand):
    """全量可撤销(owner 2026-06-26): 承接所有原本「直接保存后 return、不进撤销栈」的
    主数据/附表字段编辑(供应商/科目字典/合同台账/工人/无流程成本/项目信息/归属合同/
    是否计入动态/analysis 覆盖/合同拆分行等)。

    redo 重做新值、undo 重做旧值, 都走同一条保存派发 ``_v2_apply_cell_edit`` →
    与用户亲手再改一次完全等价(同样落库 + 同步入队 + 进「修改记录」)。首次 push() 触发的
    redo() 为 no-op, 因为这次真实编辑的保存已由 ``_v2_on_cell_edited`` 先跑过(含校验/拒绝),
    避免重复保存、并保证校验弹窗只在用户那次按键时出现。"""

    def __init__(self, window, row_id, col_key, old_value, new_value, label=""):
        super().__init__(label or f"编辑 {col_key}")
        self.window = window
        self.row_id = row_id
        self.col_key = col_key
        self.old_value = "" if old_value is None else str(old_value)
        self.new_value = "" if new_value is None else str(new_value)
        self._first = True

    def redo(self):
        if self._first:
            self._first = False
            return
        self.window._v2_apply_cell_edit(self.row_id, self.col_key, self.new_value, self.old_value)

    def undo(self):
        self.window._v2_apply_cell_edit(self.row_id, self.col_key, self.old_value, self.new_value)

    def target(self):
        return (self.row_id, self.col_key)


class SnapshotOverrideEditCommand(QUndoCommand):
    """科目码级覆盖(待发生/备注)的可撤销命令(owner 2026-06-26)。

    L1/L2/L3 待发生锁彼此独立；保存和清空都只改变目标格。这里保留项目级快照式 undo，
    让一次撤销能够原样恢复目标 revision、软删状态及同项目其它独立锁，而不靠当前页面
    重新推导：
      redo: 首次 no-op(保存已在 _v2_on_cell_edited 跑过); 再 redo 重跑目标保存。
      undo: service.restore_project(project_id, before) 把快照原样写回 + 刷新。
    project_id 在构造时锁定(撤销时不依赖当前导航 scope)。"""

    def __init__(self, window, row_id, col_key, old_value, new_value, label, project_id, before):
        super().__init__(label or f"编辑 {col_key}")
        self.window = window
        self.row_id = row_id
        self.col_key = col_key
        self.old_value = "" if old_value is None else str(old_value)
        self.new_value = "" if new_value is None else str(new_value)
        self.project_id = project_id
        self._before = before  # list[dict]: 编辑前该项目所有覆盖行(含软删态)
        self._first = True

    def redo(self):
        if self._first:
            self._first = False
            return
        self.window._v2_apply_cell_edit(self.row_id, self.col_key, self.new_value, self.old_value)

    def undo(self):
        service = self.window._v2_cost_code_override_service()
        if service is not None and self.project_id:
            try:
                service.restore_project(self.project_id, self._before)
            except Exception as e:  # pragma: no cover - defensive
                print(f"SnapshotOverrideEditCommand undo warning: {e}")
        self.window._v2_refresh_grid()

    def target(self):
        return (self.row_id, self.col_key)


class EditingMixin:
    def _v2_restore_record_rows(self, record_id, rows) -> None:
        """把某流程的拆分行深快照恢复回引擎 + 全量替换持久化 + 刷新所有视图。
        识别重构撤销 / 返回初始 用。"""
        import copy

        eng = getattr(self, "_costflow_split_engine", None)
        if eng is None:
            return
        eng._install(int(record_id), copy.deepcopy(rows or []))
        self._v2_replace_record_rows([int(record_id)])
        self._v2_mark_db_dirty(refresh_inputs=True, contracts=True)
        self._v2_refresh_all_views()

    def _v2_reset_record_split(self, row_id) -> None:
        """右键「返回初始」：确认后把该流程拆分重置为系统自动拆分(经撤销栈，可再撤销)。"""
        from PyQt6.QtWidgets import QMessageBox

        record_id = self._v2_row_id_to_record_id(row_id)
        if record_id < 0:
            return
        ans = QMessageBox.question(
            self,
            _ui_t("ui.chrome.reset_to_start"),
            _ui_t("ui.chrome.return_to_initial_will_discard_manual_splits_recognition_for_this_workflow_and_restore_automatic_splits_continue"),
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        if self._v2_undo_stack is None:
            ResetSplitCommand(self, record_id).redo()
        else:
            self._v2_push_undo(ResetSplitCommand(self, record_id))

    def _v2_split_cell_value(self, split_row, col_key: str) -> str:
        if split_row is None:
            return ""
        if col_key == "split_amount":
            try:
                return f"{float(split_row.split_amount or 0.0):.2f}"
            except Exception:
                return str(split_row.split_amount or "")
        if col_key == "project_name":
            return str(getattr(split_row, "project_name", "") or "")
        if col_key == "sw_cost_code":
            return str(getattr(split_row, "cost_code", "") or "")
        if col_key == "recognized_cost_code":
            return str(getattr(split_row, "recognized_cost_code", "") or "")
        return ""

    def _v2_ensure_splits_for_records(self, records) -> None:
        """Compute and persist split rows only for the currently visible records."""
        engine = self._costflow_split_engine
        if engine is None or not records:
            return
        missing = [r for r in records if r.record_id not in engine.rows_by_record]
        if not missing:
            return
        if len(missing) >= 50:
            self._v2_schedule_lazy_split_precompute(missing)
            return
        changed_ids = self._v2_auto_split_records(missing, engine)
        self._v2_persist_lazy_split_changes(changed_ids, engine)

    def _v2_auto_split_records(self, records, engine) -> list[int]:
        changed_ids: list[int] = []
        for rec in records:
            try:
                engine.auto_split(rec)
                changed_ids.append(rec.record_id)
            except Exception as e:
                print(f"lazy auto_split failed for record_id={rec.record_id}: {e}")
        return changed_ids

    def _v2_persist_lazy_split_changes(self, changed_ids: list[int], engine) -> None:
        if not changed_ids:
            return
        cache = self._costflow_split_cache
        excel_path = getattr(self, "_costflow_excel_path", None) or getattr(self, "excel_path", "")
        if cache is None or not excel_path:
            return
        try:
            fingerprint = self._costflow_split_fingerprint
            if not fingerprint:
                status = cache.status(excel_path)
                fingerprint = status.fingerprint
                self._costflow_split_fingerprint = fingerprint
            if fingerprint:
                cache.update_for_records(excel_path, engine, changed_ids)
        except Exception as e:
            print(f"lazy split cache write warning: {e}")

    def _v2_schedule_lazy_split_precompute(self, records) -> None:
        """Background split for large visible sets — non-blocking UI."""
        try:
            import traceback

            from costflow.services import perf_log

            caller = " | ".join(
                ln.strip() for ln in traceback.format_stack(limit=5)[:-1] if "File" in ln
            )[-320:]
            perf_log.mark("SPLIT-PRECOMPUTE-SCHEDULED", records=len(records or []), caller=caller)
        except Exception:
            pass
        worker = getattr(self, "_split_precompute_worker", None)
        if worker is not None and worker.isRunning():
            return
        engine = self._costflow_split_engine
        cache = self._costflow_split_cache
        excel_path = getattr(self, "_costflow_excel_path", None) or getattr(self, "excel_path", "")
        if engine is None or cache is None or not excel_path:
            return
        try:
            from costflow.workers import SplitPrecomputeWorker

            status = cache.status(excel_path)
            self._costflow_split_fingerprint = status.fingerprint
            precompute_worker = SplitPrecomputeWorker(
                records, engine, cache, excel_path, status.fingerprint, parent=self
            )
            precompute_worker.progress.connect(self._on_split_precompute_progress)
            precompute_worker.finished_ok.connect(self._on_split_precompute_finished)
            precompute_worker.failed.connect(self._on_split_precompute_failed)
            precompute_worker.finished.connect(
                lambda: setattr(self, "_split_precompute_worker", None)
            )
            self._split_precompute_worker = precompute_worker
            self._show_split_precompute_status(len(records), len(self._costflow_records or records))
            precompute_worker.start()
        except Exception as e:
            print(f"lazy split precompute schedule warning: {e}")

    def _v2_edit_scope_for_row(self, row_id, col_key=None) -> dict:
        """权限重做 Step4: 解析被编辑行的项目上下文(供编辑范围闸按项目 / 类型判定)。

        能确定单一项目的行(流程记录行 / 项目信息行 / 成本汇总行)→ 返回 ``{"project_id": pid}``;
        主数据 / 全局行(供应商 / 科目字典 / 合同台账 / 工人 / 合同拆分行)无单一项目 → 返回 ``{}``
        (引擎对「无项目上下文」不按范围限制, 与设计一致)。项目类型由引擎按 ``project_id`` 就地查,
        无需在此带上。永不抛错(失败按「无上下文」处理, 绝不挡正常编辑)。"""
        try:
            rid = str(row_id or "")
            if rid.startswith("project-info-"):
                pid = rid.removeprefix("project-info-")
                return {"project_id": pid} if pid else {}
            if rid.startswith(
                (
                    "supplier-",
                    "cost-code-dict-",
                    "ledger-",
                    "worker-",
                    "contractsplit-",
                    "contract-",
                )
            ):
                return {}
            if rid.startswith("summary-"):
                pid = rid[len("summary-") :]
                return {"project_id": pid} if pid and not pid.startswith("unconfirmed") else {}
            record_id = self._v2_row_id_to_record_id(row_id)
            if record_id is not None and record_id >= 0:
                rec = self._record_by_id(record_id)
                if rec is not None:
                    if hasattr(rec, "get"):
                        pid = rec.get("recognized_project_id") or rec.get("sw_project_addr") or ""
                    else:
                        pid = getattr(rec, "recognized_project_id", "") or getattr(
                            rec, "sw_project_addr", ""
                        )
                    return {"project_id": str(pid)} if pid else {}
        except Exception as e:
            print(f"_v2_edit_scope_for_row warning: {e}")
        return {}

    def _v2_optimistic_three_cols_patch(self, row_id, col_key, new) -> None:
        """Immediately repaint the edited scope, unlocked ancestors and footer.

        Every manual L1/L2/L3 pending value is a sticky lock.  Reusing the
        shared calculator here gives the optimistic frame exactly the same
        upward-only behavior as the authoritative rebuild: descendants may
        change an unlocked parent, but can never overwrite a locked parent.
        """
        try:
            from costflow.cost_rollup import code_level, three_cols_by_level
            from costflow.views.grid_columns import ViewMode, visible_columns
            from costflow.views.presenter import _fmt_amount, _to_float, build_footer_row

            if getattr(self, "_v2_view_mode", None) != ViewMode.COST_CODE:
                return
            if str(col_key) != "subject_unincurred_dynamic_cost" or self._v2_dyn_grid is None:
                return
            rid = str(row_id or "")
            if not rid.startswith("cc-"):
                return
            code = rid[3:]
            if code_level(code) not in {1, 2, 3}:
                return
            model = self._v2_dyn_grid.grid_model()
            by_code = {}
            for r in model.rows():
                c = str((getattr(r, "raw_cells", None) or {}).get("cc_code") or "")
                if c and getattr(r, "is_group", False) and c not in by_code:
                    by_code[c] = r
            edited = by_code.get(code)
            if edited is None:
                return
            # Product contract: clearing pending cost means an explicit zero
            # lock.  Keep the cell visually blank via the amount formatter,
            # but never make the optimistic frame briefly restore a formula.
            new_ov = "0" if new is None or (isinstance(new, str) and not new.strip()) else new

            budgets = {}
            incurred = {}
            budget_presence = {}
            pending_overrides = {}
            for current_code, row in by_code.items():
                if code_level(current_code) not in {1, 2, 3}:
                    continue
                budget_text = row.cells.get("bg_amount")
                budgets[current_code] = _to_float(budget_text)
                incurred[current_code] = _to_float(
                    row.cells.get("subject_incurred_dynamic_cost")
                )
                budget_presence[current_code] = bool(str(budget_text or "").strip())
                locked = (getattr(row, "raw_cells", None) or {}).get(
                    "pending_override_value"
                )
                if locked is not None and str(locked).strip() != "":
                    pending_overrides[current_code] = locked

            pending_overrides[code] = new_ov
            edited.raw_cells["pending_override_value"] = new_ov

            calculated = three_cols_by_level(
                incurred,
                budgets,
                budget_presence_by_code=budget_presence,
                unincurred_override_by_code=pending_overrides,
                target_codes=by_code,
            )

            def _disp(un, over, sur, dyn):
                return {
                    "subject_unincurred_dynamic_cost": _fmt_amount(un),
                    "subject_budget_overrun": _fmt_amount(over) if over is not None else "",
                    "subject_budget_surplus": _fmt_amount(sur) if sur is not None else "",
                    "subject_dynamic_cost": _fmt_amount(dyn),
                }

            updates: dict[str, dict[str, str]] = {}
            for current_code, row in by_code.items():
                level = code_level(current_code)
                if level not in {1, 2, 3}:
                    continue
                un, over, sur, dyn = calculated.get(
                    current_code,
                    (None, None, None, incurred.get(current_code, 0.0)),
                )
                updates[str(row.row_id)] = _disp(un, over, sur, dyn)
                footer_own = (getattr(row, "raw_cells", None) or {}).get("__footer_own")
                if isinstance(footer_own, dict):
                    owner_pending = float(un or 0.0) if level == 1 else 0.0
                    footer_own["subject_unincurred_dynamic_cost"] = round(owner_pending, 2)
                    footer_own["subject_budget_overrun"] = (
                        round(float(over or 0.0), 2) if level == 1 else 0.0
                    )
                    footer_own["subject_budget_surplus"] = (
                        round(float(sur or 0.0), 2) if level == 1 else 0.0
                    )
                    own_incurred = _to_float(
                        footer_own.get("subject_incurred_dynamic_cost")
                    )
                    footer_own["subject_dynamic_cost"] = round(
                        own_incurred + owner_pending, 2
                    )
            model.patch_cells(updates)

            # The pinned footer and fixed left summary are separate models;
            # repaint them from the same patched rows so the user never sees
            # a transient old total while the asynchronous rebuild runs.
            current_rows = model.rows()
            footer = build_footer_row(
                current_rows,
                visible_columns(ViewMode.COST_CODE, getattr(self, "_v2_hidden_keys", None)),
                ViewMode.COST_CODE,
            )
            self._v2_dyn_grid.set_footer_row(footer)
            update_summary = getattr(self, "_v2_update_grid_summary_bar", None)
            if callable(update_summary):
                update_summary(None, current_rows, footer=footer)
        except Exception as e:
            print(f"_v2_optimistic_three_cols_patch warning: {e}")

    def _v2_on_cell_edited(self, row_id, col_key, old, new):
        """Grid.cellEdited 桥接 + **改格计时包装**(owner 2026-06-28「改单元格也卡, 加日志便于查」)。

        记 ``EDIT-START`` + 同步段总耗时 ``edit.sync``: 同步段 = 主线程阻塞部分(保存/入队/乐观补丁/
        派发), 是"改格手感卡"的直接来源; 异步重建另由 ``grid_build_worker`` / ``v2_refresh.*`` 计时。
        两者对照即可判定改格卡在"存"(edit.sync 大)还是"重建"(grid_build_worker 大)。perf_log 默认开、
        微秒级开销, 不引入卡顿。"""
        if self._v2_silent_undo:
            return
        # Cloud-authoritative rows never enter CellStateDAO, split-engine,
        # local override or sync-queue branches.  The server confirms the
        # mutation first; repaint then comes from a new validated snapshot.
        if (
            hasattr(self, "_v2_cloud_authority_active")
            and self._v2_cloud_authority_active()
        ):
            submitted = self._v2_submit_authoritative_cell_edit(
                row_id, col_key, old, new
            )
            if not submitted:
                self._v2_reject_local_business_authority(
                    {"message_key": "status.cloud.session_edit_rejected"}
                )
            return
        import time as _t

        _edit_t0 = _t.perf_counter()
        try:
            from costflow.services import perf_log

            perf_log.mark(
                "EDIT-START",
                col=col_key,
                row=str(row_id)[:48],
                view=getattr(self._v2_view_mode, "value", "?"),
            )
        except Exception:
            pass
        try:
            self._v2_on_cell_edited_impl(row_id, col_key, old, new)
        finally:
            try:
                from costflow.services import perf_log

                perf_log.write(
                    f"[perf] edit.sync {(_t.perf_counter() - _edit_t0) * 1000:.0f}ms "
                    f"col={col_key} view={getattr(self._v2_view_mode, 'value', '?')}"
                )
            except Exception:
                pass

    def _v2_on_cell_edited_impl(self, row_id, col_key, old, new):
        """Bridge from Grid.cellEdited to QUndoStack + CellStateDAO.

        owner 2026-06-26「全量可撤销」: 三类路由——
          ① 结构性编辑(识别项目名称 / 流程 Cost Code)→ SplitRestructureCommand(深快照);
          ② 所有主数据 / 附表 / 覆盖字段编辑 → FieldEditCommand(回写旧值)/ 覆盖父级用
             SnapshotOverrideEditCommand(快照恢复); 原先这些分支直接保存后 return、不进撤销栈
             (=owner 报的「改了某格点撤销没反应」), 现一律纳入;
          ③ 主网格引擎拆分值格(拆分金额 / 项目名称)→ CellEditCommand。
        """
        # Phase 1.5 + 权限重做 Step4 权限闸: 所有单元格编辑的统一总闸(无权限者改不动任何业务列)。
        # 传该行的项目上下文 scope → 编辑者的「编辑范围」按项目 / 类型生效(范围外只读);
        # local/super_admin 永远放行; 主数据 / 全局行无项目上下文不受范围约束。
        if not self._v2_guard_edit("编辑", scope=self._v2_edit_scope_for_row(row_id, col_key)):
            return
        record_id = self._v2_row_id_to_record_id(row_id)
        eng = getattr(self, "_costflow_split_engine", None)
        lvl = (
            eng.all_rows[row_id].level
            if (eng is not None and row_id in getattr(eng, "all_rows", {}))
            else None
        )
        # ① 结构性编辑(识别项目名称 L0/L1/L3; 流程Cost Code L0/L3)走可撤销命令(深快照/恢复)。
        # (含 level 2 兼容遗留三层用户行。)只对主网格引擎行成立; 主数据行 lvl=None 不命中。
        structural = lvl is not None and (
            (col_key == "recognized_project_name" and lvl in (0, 1, 2, 3))
            or (col_key == "sw_cost_code" and lvl in (0, 2, 3))
            or (col_key == "recognized_cost_code" and lvl in (0, 2, 3))
        )
        if structural:
            if self._v2_undo_stack is None:
                self._v2_write_cell(record_id, col_key, new, row_id=row_id, old_value=old)
            else:
                self._v2_push_undo(
                    SplitRestructureCommand(self, record_id, row_id, col_key, new, old)
                )
            return
        # ② 主数据 / 附表 / 覆盖 字段编辑 → 全量可撤销。
        branch = self._v2_field_edit_branch(row_id, col_key, record_id)
        if branch is not None:
            label = self._v2_edit_command_label(row_id, col_key)
            if branch == "override":
                # 科目码级覆盖: 单项目 scope 走独立的 L1/L2/L3 锁表；编辑前快照使 undo
                # 能精确恢复目标 revision/软删态，同时保留其它层级锁；
                # 跨项目 scope 回退旧 analysis_overrides blob(单值 JSON 合并)→ 回写旧值即可还原。
                project_id = self._v2_active_scope_single_project_id()
                service = self._v2_cost_code_override_service() if project_id else None
                if project_id and service is not None and self._v2_undo_stack is not None:
                    before = None
                    try:
                        before = service.export_project(project_id)
                    except Exception as e:  # pragma: no cover - defensive
                        print(f"override snapshot warning: {e}")
                    self._v2_apply_cell_edit(row_id, col_key, new, old)
                    if before is not None:
                        self._v2_push_undo(
                            SnapshotOverrideEditCommand(
                                self, row_id, col_key, old, new, label, project_id, before
                            )
                        )
                    else:
                        self._v2_push_undo(FieldEditCommand(self, row_id, col_key, old, new, label))
                    return
                self._v2_apply_cell_edit(row_id, col_key, new, old)
                if self._v2_undo_stack is not None:
                    self._v2_push_undo(FieldEditCommand(self, row_id, col_key, old, new, label))
                return
            # branch == "field": 普通字段编辑, 回写旧值可还原。
            self._v2_apply_cell_edit(row_id, col_key, new, old)
            if self._v2_undo_stack is not None:
                self._v2_push_undo(FieldEditCommand(self, row_id, col_key, old, new, label))
            return
        # ③ 主网格引擎拆分值格(拆分金额 / 项目名称)走 CellEditCommand(回写旧值)。
        if record_id < 0:
            return
        if self._v2_undo_stack is None:
            self._v2_write_cell(record_id, col_key, new, row_id=row_id, old_value=old)
            return
        cmd = CellEditCommand(
            self,
            record_id,
            col_key,
            old,
            new,
            row_id=row_id,
            label=self._v2_edit_command_label(row_id, col_key),
        )
        # push() calls redo() once which writes the value.
        self._v2_push_undo(cmd)

    def _v2_cost_code_override_edit_allowed(self, row_id, col_key) -> bool:
        """Allow pending only on standard L1/L2/L3 cost-code headers."""
        key = str(col_key or "")
        if key == "subject_incurred_dynamic_cost":
            return False
        if key == "subject_unincurred_remark":
            return True
        if key != "subject_unincurred_dynamic_cost":
            return False
        rid = str(row_id or "")
        if not rid.startswith("cc-"):
            return False
        try:
            from costflow.cost_rollup import code_level

            if code_level(rid[3:]) not in {1, 2, 3}:
                return False
            return bool(self._v2_active_scope_single_project_id())
        except Exception:
            return False

    def _v2_apply_cost_code_pending_edit_scope(self, rows) -> None:
        """Expose pending edits only when one project owns the target fact."""
        try:
            from costflow.cost_rollup import code_level
            from costflow.views.grid_columns import ViewMode

            if getattr(self, "_v2_view_mode", None) != ViewMode.COST_CODE:
                return
            editable = bool(self._v2_active_scope_single_project_id())
            tooltip = _ui_t("ui.edit.pending.single_project_required")
            for row in rows or ():
                code = str((getattr(row, "raw_cells", None) or {}).get("cc_code") or "")
                if not getattr(row, "is_group", False) or code_level(code) not in {1, 2, 3}:
                    continue
                key = "subject_unincurred_dynamic_cost"
                if editable:
                    row.readonly_override.discard(key)
                    row.editable_override.add(key)
                    if row.tooltips.get(key) == tooltip:
                        row.tooltips.pop(key, None)
                else:
                    row.editable_override.discard(key)
                    row.readonly_override.add(key)
                    row.tooltips[key] = tooltip
        except Exception as e:
            print(f"_v2_apply_cost_code_pending_edit_scope warning: {e}")

    def _v2_reject_cost_code_override_edit(self, row_id, col_key, old_value) -> None:
        """Restore the visible cell and show a sanitized, actionable failure."""
        try:
            model = self._v2_dyn_grid.grid_model() if self._v2_dyn_grid is not None else None
            if model is not None:
                model.patch_cells({str(row_id): {str(col_key): str(old_value or "")}})
        except Exception as e:
            print(f"_v2_reject_cost_code_override_edit repaint warning: {e}")
        reason = str(
            getattr(self, "_v2_last_cost_code_override_error", "")
            or "single_project_required"
        )
        message_key = (
            "ui.edit.pending.single_project_required"
            if reason == "single_project_required"
            else "ui.edit.pending.save_failed"
        )
        try:
            QMessageBox.warning(
                self,
                _ui_t("ui.edit.pending.title"),
                _ui_t(message_key),
            )
        except Exception as e:
            print(f"_v2_reject_cost_code_override_edit message warning: {e}")

    def _v2_field_edit_branch(self, row_id, col_key, record_id):
        """把一次非结构性、非引擎拆分值的编辑归类(撤销路由用), 与 ``_v2_apply_cell_edit`` 的
        派发一一对应:
          "override" — 科目码级覆盖格(待发生/已发生/备注), 可能需快照;
          "field"    — 其余主数据/附表/归属合同/计入动态/metric 覆盖等, 用 FieldEditCommand;
          None       — 不是字段分支(=主网格引擎拆分值格, 走 CellEditCommand)。
        """
        rid = str(row_id or "")
        if rid.startswith("summary-") and str(col_key) == "summary_pending_cost":
            return None
        if rid.startswith(
            (
                "project-info-",
                "summary-",
                "contractsplit-",
                "supplier-",
                "cost-code-dict-",
                "ledger-",
                "worker-",
                "offproc-",
            )
        ):
            return "field"
        from costflow.services.off_process_cost import OFF_PROCESS_KEY_PREFIX

        if rid.startswith(OFF_PROCESS_KEY_PREFIX):
            # 科目视角合成「无流程成本」行: 只有「是否计入动态」可改并路由回本表; 其余列今天无操作。
            return "field" if str(col_key) == "include_in_dynamic" else None
        if str(col_key) == "attributed_contract":
            return "field"
        if str(col_key) == "include_in_dynamic" and record_id is not None and record_id >= 0:
            return "field"
        if record_id is not None and record_id < 0:
            if col_key in {
                "subject_incurred_dynamic_cost",
                "subject_unincurred_dynamic_cost",
                "subject_unincurred_remark",
            } and self._v2_cost_code_override_edit_allowed(row_id, col_key):
                return "override"
            if col_key in {"metric_qty", "metric_unit", "metric_area_type", "metric_area"}:
                return "field"
            return None
        return None

    def _v2_apply_cell_edit(self, row_id, col_key, value, prev_value):
        """执行一次字段编辑的保存 + 刷新, **不碰撤销栈**(FieldEditCommand /
        SnapshotOverrideEditCommand 的 redo/undo 都调它, 撤销=拿旧值再走一遍保存)。

        ``value`` = 要写入的值; ``prev_value`` = 被它替换掉的旧值(供需要 old/new 的保存函数
        正确记「修改记录」)。派发逻辑与 ``_v2_on_cell_edited`` 历史上各主数据/覆盖分支保持
        逐字一致(只把 old→prev_value, new→value)。"""
        if (
            hasattr(self, "_v2_cloud_authority_active")
            and self._v2_cloud_authority_active()
        ):
            self._v2_reject_local_business_authority(
                {"message_key": "status.cloud.legacy_undo_edit_rejected"}
            )
            return
        rid = str(row_id or "")
        if rid.startswith("project-info-"):
            if rid.startswith("project-info-draft-"):
                self._v2_save_project_info_draft_field(row_id, col_key, prev_value, value)
                return
            if col_key in {
                "project_info_project_id",
                "project_info_project_name",
                "project_info_is_sub_row",
            }:
                self._v2_save_project_master_field(row_id, col_key, prev_value, value)
                return
            self._v2_save_project_info_field(row_id, col_key, value)
            self._v2_refresh_grid()
            return
        if rid.startswith("summary-"):
            if str(col_key) == "summary_pending_cost":
                return
            self._v2_save_cost_summary_field(row_id, col_key, value)
            self._v2_refresh_grid()
            return
        if rid.startswith("contractsplit-"):
            self._v2_save_contract_split_row(row_id, col_key, prev_value, value)
            self._v2_refresh_grid()
            return
        if rid.startswith("supplier-"):
            self._v2_save_vendor_master_field(row_id, col_key, prev_value, value)
            return
        if rid.startswith("cost-code-dict-"):
            self._v2_save_cost_code_dict_field(row_id, col_key, prev_value, value)
            return
        if rid.startswith("ledger-"):
            self._v2_save_contract_ledger_field(row_id, col_key, prev_value, value)
            return
        if rid.startswith("worker-"):
            self._v2_save_worker_roster_field(row_id, col_key, prev_value, value)
            return
        if rid.startswith("offproc-"):
            self._v2_save_off_process_field(row_id, col_key, prev_value, value)
            return
        from costflow.services.off_process_cost import OFF_PROCESS_KEY_PREFIX

        if rid.startswith(OFF_PROCESS_KEY_PREFIX):
            if str(col_key) == "include_in_dynamic":
                oid = rid.removeprefix(OFF_PROCESS_KEY_PREFIX).removesuffix("-L0")
                self._v2_save_off_process_field(
                    f"offproc-{oid}", "op_include_dynamic", prev_value, value
                )
            return
        if str(col_key) == "attributed_contract":
            self._v2_save_attributed_contract(row_id, value)
            return
        record_id = self._v2_row_id_to_record_id(row_id)
        if str(col_key) == "include_in_dynamic" and record_id >= 0:
            self._v2_set_include_in_dynamic(record_id, value)
            return
        if record_id < 0:
            if col_key in {
                "subject_incurred_dynamic_cost",
                "subject_unincurred_dynamic_cost",
                "subject_unincurred_remark",
            }:
                if not self._v2_cost_code_override_edit_allowed(row_id, col_key):
                    if str(col_key) == "subject_unincurred_dynamic_cost":
                        self._v2_last_cost_code_override_error = "single_project_required"
                        self._v2_reject_cost_code_override_edit(
                            row_id, col_key, prev_value
                        )
                    return
                saved = self._v2_save_cost_code_override(row_id, col_key, value)
                # Numeric financial edits require an unambiguous project scope;
                # never fall back to the old project-less JSON blob.
                if not saved and str(col_key) == "subject_unincurred_remark":
                    self._v2_save_analysis_override(row_id, col_key, value)
                if not saved and str(col_key) != "subject_unincurred_remark":
                    self._v2_reject_cost_code_override_edit(
                        row_id, col_key, prev_value
                    )
                    return
                # bug#3(perf·正确性·owner 2026-06-27 删待发生): 科目码覆盖(待发生/已发生/备注)写后**必 bump
                # data_gen**, 否则 grid_sig 不变(内容指纹 grid_controller.py:1844 只含 flow/split, **不含**
                # cloud_cost_code_overrides 表)→ _v2_refresh_grid 命中 base-rows 缓存 → 返回旧行**盖掉乐观补丁**
                # = 清空/改了又显旧(=待发生"删了又还原"的显示根)。_v2_bump_data_gen 不调 mark_dirty(覆盖不改
                # 拆分行→不触发重拆, 零额外卡顿; EXE 重建走 fast-path 异步不冻 UI)。与场景2 honor-empty 修配合:
                # 清空既算空白又真重建显示。
                self._v2_bump_data_gen()
                # Bug6(560 报障): 父级行像 Excel 般**瞬间**跟随求和(乐观更新), 不等异步重建。
                self._v2_optimistic_three_cols_patch(row_id, col_key, value)
                self._v2_refresh_grid()
                return
            if col_key in {"metric_qty", "metric_unit", "metric_area_type", "metric_area"}:
                self._v2_save_analysis_override(row_id, col_key, value)
                self._v2_refresh_grid()
            return

    # ---- 撤销/重做下拉 + 跳转高亮 辅助 (owner 2026-06-26) -----------------
    def _v2_column_label_for(self, col_key) -> str:
        """col_key → 列中文标题(撤销步骤名用), 查不到回退裸 key。"""
        try:
            from costflow.views.grid_columns import COLUMN_BY_KEY

            col = COLUMN_BY_KEY.get(str(col_key))
            if col is not None and getattr(col, "label", ""):
                return str(col.label)
        except Exception:
            pass
        return str(col_key)

    def _v2_row_context_label(self, row_id) -> str:
        """row_id → 该格所属表/区的短名(撤销步骤名前缀), 如「供应商」「合同台账」。"""
        rid = str(row_id or "")
        for pre, name in (
            ("project-info-", "项目信息"),
            ("summary-", "成本汇总"),
            ("contractsplit-", "合同金额拆分"),
            ("supplier-", "供应商"),
            ("cost-code-dict-", "科目释义"),
            ("ledger-", "合同台账"),
            ("worker-", "工人名单"),
            ("offproc-", "无流程成本"),
            ("cc-", "科目"),
        ):
            if rid.startswith(pre):
                return name
        try:
            from costflow.services.off_process_cost import OFF_PROCESS_KEY_PREFIX

            if rid.startswith(OFF_PROCESS_KEY_PREFIX):
                return "无流程成本"
        except Exception:
            pass
        return ""

    def _v2_edit_command_label(self, row_id, col_key) -> str:
        """撤销下拉里显示的可读步骤名, 如「供应商：电话」「合同台账：备注」。"""
        try:
            col_label = self._v2_column_label_for(col_key)
            ctx = self._v2_row_context_label(row_id)
            return f"{ctx}：{col_label}" if ctx else f"编辑 {col_label}"
        except Exception:
            return f"编辑 {col_key}"

    def _v2_view_mode_for_row_id(self, row_id):
        """按 row_id 前缀映射到该格所属视图(撤销跨表跳转用)。无法确定 → None(不强切表)。"""
        try:
            from costflow.views.grid_columns import ViewMode
        except Exception:
            return None
        rid = str(row_id or "")
        for pre, mode in (
            ("project-info-", ViewMode.PROJECT_INFO),
            ("summary-", ViewMode.COST_SUMMARY),
            ("supplier-", ViewMode.SUPPLIER),
            ("cost-code-dict-", ViewMode.COST_CODE_DICT),
            ("ledger-", ViewMode.CONTRACT_LEDGER),
            ("worker-", ViewMode.WORKER_ROSTER),
            ("offproc-", ViewMode.OFF_PROCESS_COST),
            ("cc-", ViewMode.COST_CODE),
        ):
            if rid.startswith(pre):
                return mode
        try:
            from costflow.services.off_process_cost import OFF_PROCESS_KEY_PREFIX

            if rid.startswith(OFF_PROCESS_KEY_PREFIX):
                return ViewMode.COST_CODE  # 科目视角里的「无流程成本」合成行
        except Exception:
            pass
        return None

    def _v2_jump_and_highlight(self, row_id, col_key) -> None:
        """撤销/重做后跳到被改的那一格并亮色高亮(WPS 式)。跨表自动切到该格所属视图;
        行被筛掉/找不到则静默降级。任何失败都不抛——撤销本身已发生, 跳转只为定位。"""
        try:
            from PyQt6.QtCore import QTimer
            from PyQt6.QtWidgets import QAbstractItemView

            if not row_id:
                return
            target_mode = self._v2_view_mode_for_row_id(row_id)
            if (
                target_mode is not None
                and getattr(self, "_v2_view_mode", None) is not None
                and target_mode != self._v2_view_mode
            ):
                self._v2_on_view_mode_changed(target_mode)
            grid = getattr(self, "_v2_dyn_grid", None)
            if grid is None:
                return
            model = grid.grid_model()
            if model is None:
                return
            row_idx = model.row_for_id(row_id)
            if row_idx is None:
                return
            cols = model.columns()
            col_idx = next((i for i, c in enumerate(cols) if c.key == col_key), None)
            if col_idx is None:
                col_idx = 0
            index = model.index(row_idx, col_idx)
            grid.setCurrentIndex(index)
            grid.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtCenter)
            model.set_highlight_cell(row_id, col_key)
            QTimer.singleShot(
                1800, lambda m=model, r=row_id, c=col_key: m.clear_highlight_cell(r, c)
            )
        except Exception as e:  # pragma: no cover - defensive
            print(f"_v2_jump_and_highlight warning: {e}")

    def _v2_push_undo(self, cmd) -> None:
        """把一条命令压入撤销栈, 期间置 ``_v2_pushing`` 真——这样 ``_v2_on_undo_index_changed``
        能区分「新编辑(push)」与「撤销/重做导航」: 只在导航时跳转高亮, 新编辑不打扰。"""
        if self._v2_undo_stack is None:
            return
        self._v2_pushing = True
        try:
            self._v2_undo_stack.push(cmd)
        finally:
            self._v2_pushing = False

    def _v2_on_undo_index_changed(self, new_index) -> None:
        """撤销栈位置变化(撤销/重做/下拉多步)→ 高亮落点那一步改的格。
        ``QUndoStack.indexChanged`` 对一次 setIndex(多步) 只发一次, 故此处只处理边界那条命令。
        新编辑(push)也会发 indexChanged, 但那不是导航, 不跳转高亮(靠 ``_v2_pushing`` 区分)。"""
        try:
            if getattr(self, "_v2_pushing", False):
                self._v2_undo_prev_index = new_index
                return
            prev = getattr(self, "_v2_undo_prev_index", new_index)
            stack = self._v2_undo_stack
            if stack is None:
                self._v2_undo_prev_index = new_index
                return
            cmd = None
            if new_index > prev:  # 重做: 刚重做的是 command(new_index-1)
                cmd = stack.command(new_index - 1)
            elif new_index < prev:  # 撤销: 刚撤销的是 command(new_index)
                cmd = stack.command(new_index)
            self._v2_undo_prev_index = new_index
            if cmd is not None and hasattr(cmd, "target"):
                tgt = cmd.target()
                if tgt and tgt[0]:
                    self._v2_jump_and_highlight(tgt[0], tgt[1])
        except Exception as e:  # pragma: no cover - defensive
            print(f"_v2_on_undo_index_changed warning: {e}")

    def _v2_save_project_info_draft_field(self, row_id: str, col_key: str, old, new) -> None:
        if self._costflow_db is None:
            return
        try:
            idx = int(str(row_id or "").removeprefix("project-info-draft-"))
        except ValueError:
            self._v2_refresh_grid()
            return
        drafts = getattr(self, "_v2_project_info_drafts", None)
        if drafts is None:
            self._v2_project_info_drafts = []
            drafts = self._v2_project_info_drafts
        while len(drafts) <= idx:
            drafts.append({})
        draft = drafts[idx]
        field_by_col = {
            "project_info_project_id": "project_number",
            "project_info_project_name": "project_name",
            "project_info_is_sub_row": "is_sub_row",
            "project_info_project_type": "project_type",
            "project_info_cost_owner": "cost_owner",
            "project_info_latest_progress": "latest_progress",
            "project_info_area_type": "area_type",
            "project_info_house_type": "house_type",
            "project_info_floor_count": "floor_count",
            "project_info_plot_area": "plot_area",
            "project_info_main_living_area": "main_living_area",
            "project_info_main_floor_1_area": "main_floor_1_area",
            "project_info_main_floor_2_area": "main_floor_2_area",
            "project_info_main_floor_3_area": "main_floor_3_area",
            "project_info_main_garage_area": "main_garage_area",
            "project_info_main_porch_area": "main_porch_area",
            "project_info_main_balcony_deck_area": "main_balcony_deck_area",
            "project_info_main_exterior_wall_area": "main_exterior_wall_area",
            "project_info_main_roof_area": "main_roof_area",
            "project_info_adu_living_area": "adu_living_area",
            "project_info_adu_garage_area": "adu_garage_area",
            "project_info_adu_porch_area": "adu_porch_area",
            "project_info_adu_balcony_deck_area": "adu_balcony_deck_area",
            "project_info_adu_exterior_wall_area": "adu_exterior_wall_area",
            "project_info_adu_roof_area": "adu_roof_area",
            "project_info_show_in_cost_summary": "show_in_cost_summary",
        }
        field_key = field_by_col.get(str(col_key or ""))
        if not field_key:
            return
        draft[field_key] = str(new or "").strip()
        project_id = str(draft.get("project_id") or "").strip()
        project_number = str(draft.get("project_number") or "").strip()
        project_name = str(draft.get("project_name") or "").strip()
        if not project_name:
            self._v2_refresh_grid()
            return
        try:
            from costflow.db import MasterDataMirrorDAO
            from costflow.master_data_sync import LOCAL_ORG_ID
            from costflow.services.master_data_edit import name_conflict
            from costflow.services.project_views import (
                PROFILE_EDITABLE_FIELDS,
                ProjectProfileService,
            )

            dao = MasterDataMirrorDAO(self._costflow_db)
            rows = list(dao.list_projects(LOCAL_ORG_ID))
            if project_number and any(
                str(r["project_number"] or "") == project_number for r in rows
            ):
                QMessageBox.warning(self, _ui_t("ui.chrome.project_info"), _ui_t("ui.controller.editing.v2_save_project_info_draft_field.message").format(project_id=project_id))
                self._v2_refresh_grid()
                return
            if name_conflict(project_name, [str(r["project_name"] or "") for r in rows]):
                QMessageBox.warning(self, _ui_t("ui.chrome.project_info"), _ui_t("ui.controller.editing.v2_save_project_info_draft_field.message_2").format(project_name=project_name))
                self._v2_refresh_grid()
                return
            is_sub_row = str(draft.get("is_sub_row") or "").strip() == "子行"
            if not project_id:
                project_id = f"project-{uuid.uuid4().hex}"
                draft["project_id"] = project_id
            dao.upsert_project(
                LOCAL_ORG_ID,
                project_id,
                project_name,
                None,
                project_number=project_number,
            )
            dao.set_project_sub_row(LOCAL_ORG_ID, project_id, is_sub_row)
            profile = ProjectProfileService(self._costflow_db)
            for key, val in list(draft.items()):
                if (
                    key in {"project_id", "project_number", "project_name", "is_sub_row"}
                    or key not in PROFILE_EDITABLE_FIELDS
                ):
                    continue
                if str(val or "").strip():
                    profile.update_field(
                        project_id,
                        key,
                        val,
                        user_id=self._current_user_id(),
                        source_window="project_info",
                    )
            drafts.pop(idx)
            self._v2_enqueue_sync(
                "project_master", project_id, {"org_id": LOCAL_ORG_ID, "project_id": project_id}
            )
            self._v2_after_master_data_changed()
        except Exception as e:
            QMessageBox.warning(self, _ui_t("ui.chrome.project_info"), _ui_error_message('ui.edit.project.create_failed', e, context='editing._v2_save_project_info_draft_field'))
            self._v2_refresh_grid()

    def _v2_save_project_info_field(self, row_id: str, col_key: str, value) -> None:
        project_id = str(row_id or "").removeprefix("project-info-")
        if not project_id or self._costflow_db is None:
            return
        try:
            from costflow.services.permission_contract import ACTION_EDIT_BUSINESS

            decision = self._v2_permission_decision(
                ACTION_EDIT_BUSINESS,
                scope={"project_id": project_id},
            )
            if not decision.allowed:
                QMessageBox.warning(self, _ui_t("ui.chrome.project_info"), _ui_permission_detail(decision.reason, context='editing._v2_save_project_info_field'))
                return
        except Exception as e:
            QMessageBox.warning(self, _ui_t("ui.chrome.project_info"), _ui_error_message('ui.edit.permission.check_failed', e, context='editing._v2_save_project_info_field'))
            return
        from costflow.services.business_api_read_models import business_api_read_models_enabled

        if str(col_key).startswith("custom_") and business_api_read_models_enabled(
            self._costflow_db
        ):
            try:
                from costflow.services.business_api_master_mutations import (
                    BusinessApiCustomCellMutationAdapter,
                )

                BusinessApiCustomCellMutationAdapter(
                    self._costflow_db,
                    getattr(self, "_costflow_cloud", None),
                ).save_value(
                    view_key="project_info",
                    row_key=project_id,
                    column_key=str(col_key),
                    value=value,
                    project_uid=project_id,
                    source_window="project_info",
                )
            except Exception as e:
                QMessageBox.warning(self, _ui_t('ui.chrome.project_info'), _ui_error_message('ui.edit.custom_column.save_failed', e, context='editing._v2_save_project_info_field'))
            return
        if str(col_key).startswith("custom_"):
            try:
                import time

                now = str(time.time())
                self._costflow_db.execute(
                    """
                    INSERT INTO cloud_custom_cell_values(
                        org_id, view_key, row_key, column_key, value, created_at, updated_at
                    ) VALUES('local', 'project_info', ?, ?, ?, ?, ?)
                    ON CONFLICT(org_id, view_key, row_key, column_key) DO UPDATE SET
                        value=excluded.value,
                        updated_at=excluded.updated_at,
                        revision=cloud_custom_cell_values.revision+1,
                        is_deleted=0,
                        deleted_at=NULL
                    """,
                    (project_id, str(col_key), str(value or ""), now, now),
                )
                self._v2_enqueue_sync(
                    "custom_cell_value",
                    f"project_info:{project_id}:{col_key}",
                    {
                        "org_id": "local",
                        "view_key": "project_info",
                        "row_key": project_id,
                        "column_key": str(col_key),
                    },
                )
            except Exception as e:
                QMessageBox.warning(self, _ui_t("ui.chrome.project_info"), _ui_error_message('ui.edit.custom_column.save_failed', e, context='editing._v2_save_project_info_field'))
            return
        field_by_col = {
            "project_info_project_type": "project_type",
            "project_info_cost_owner": "cost_owner",
            "project_info_latest_progress": "latest_progress",
            "project_info_area_type": "area_type",
            "project_info_house_type": "house_type",
            "project_info_floor_count": "floor_count",
            "project_info_construction_type": "construction_type",
            "project_info_zone": "zone",
            "project_info_occupancy_group": "occupancy_group",
            "project_info_plot_area": "plot_area",
            "project_info_main_living_area": "main_living_area",
            "project_info_main_floor_1_area": "main_floor_1_area",
            "project_info_main_floor_2_area": "main_floor_2_area",
            "project_info_main_floor_3_area": "main_floor_3_area",
            "project_info_main_garage_area": "main_garage_area",
            "project_info_main_porch_area": "main_porch_area",
            "project_info_main_balcony_deck_area": "main_balcony_deck_area",
            "project_info_main_exterior_wall_area": "main_exterior_wall_area",
            "project_info_main_roof_area": "main_roof_area",
            "project_info_adu_living_area": "adu_living_area",
            "project_info_adu_garage_area": "adu_garage_area",
            "project_info_adu_porch_area": "adu_porch_area",
            "project_info_adu_balcony_deck_area": "adu_balcony_deck_area",
            "project_info_adu_exterior_wall_area": "adu_exterior_wall_area",
            "project_info_adu_roof_area": "adu_roof_area",
            "project_info_show_in_cost_summary": "show_in_cost_summary",
        }
        field_key = field_by_col.get(str(col_key or ""))
        if not field_key:
            return
        try:
            from costflow.services.business_api_master_mutations import (
                BusinessApiProjectProfileMutationAdapter,
            )
            from costflow.services.project_views import ProjectProfileService

            if business_api_read_models_enabled(self._costflow_db):
                BusinessApiProjectProfileMutationAdapter(
                    self._costflow_db,
                    getattr(self, "_costflow_cloud", None),
                ).update_field(
                    project_uid=project_id,
                    field_key=field_key,
                    value=value,
                    source_window="project_info",
                )
            else:
                ProjectProfileService(self._costflow_db).update_field(
                    project_id,
                    field_key,
                    value,
                    user_id=self._current_user_id(),
                    source_window="project_info",
                )
        except Exception as e:
            QMessageBox.warning(self, _ui_t("ui.chrome.project_info"), _ui_error_message('ui.edit.project_field.save_failed', e, context='editing._v2_save_project_info_field'))

    def _v2_save_project_master_field(self, row_id: str, col_key: str, old, new) -> None:
        """编辑项目信息视角里的标准项目主数据列(编号 / 名称 / 是否为子行)。

        owner 数据模型: 名称是识别关联的核心键(名称唯一、强阻同名); 项目编号只是附庸标签。
        名称变化会触发重识别 + 刷新。编号变化只更新 ``project_number`` 显示字段,
        不迁移 hidden ``project_id``、面积资料或自定义单元格。失败/被拒则刷新还原显示。
        """
        import json

        project_id = str(row_id or "").removeprefix("project-info-")
        if not project_id or self._costflow_db is None:
            self._v2_refresh_grid()
            return
        try:
            from costflow.services.permission_contract import ACTION_EDIT_BUSINESS

            decision = self._v2_permission_decision(
                ACTION_EDIT_BUSINESS,
                scope={"project_id": project_id},
            )
            if not decision.allowed:
                QMessageBox.warning(self, _ui_t("ui.chrome.project_info"), _ui_permission_detail(decision.reason, context='editing._v2_save_project_master_field'))
                self._v2_refresh_grid()
                return
        except Exception as e:
            QMessageBox.warning(self, _ui_t("ui.chrome.project_info"), _ui_error_message('ui.edit.permission.check_failed', e, context='editing._v2_save_project_master_field'))
            self._v2_refresh_grid()
            return

        from costflow.db import MasterDataMirrorDAO
        from costflow.master_data_sync import LOCAL_ORG_ID
        from costflow.services.master_data_edit import name_conflict

        dao = MasterDataMirrorDAO(self._costflow_db)
        rows = list(dao.list_projects(LOCAL_ORG_ID))
        current = next((r for r in rows if str(r["project_id"]) == project_id), None)
        if current is None:
            self._v2_refresh_grid()
            return
        cur_name = str(current["project_name"] or "")
        cur_number = str(
            current["project_number"] if current["project_number"] is not None else project_id
        ).strip()
        explicit_parent = None
        try:
            raw = json.loads(current["raw_json"] or "{}")
            if isinstance(raw, dict) and "parent_id" in raw:
                explicit_parent = str(raw.get("parent_id") or "")
        except (TypeError, ValueError, KeyError):
            explicit_parent = None

        try:
            if col_key == "project_info_project_name":
                new_name = str(new or "").strip()
                others = [
                    str(r["project_name"] or "") for r in rows if str(r["project_id"]) != project_id
                ]
                if name_conflict(new_name, others):
                    QMessageBox.warning(
                        self, _ui_t("ui.chrome.project_info"), _ui_t("ui.controller.editing.v2_save_project_master_field.message_4").format(project_name=new_name)
                    )
                    self._v2_refresh_grid()
                    return
                dao.upsert_project(LOCAL_ORG_ID, project_id, new_name, explicit_parent)
            elif col_key == "project_info_is_sub_row":
                is_child = str(new or "").strip() == "子行"
                dao.set_project_sub_row(LOCAL_ORG_ID, project_id, is_child)
            elif col_key == "project_info_project_id":
                new_number = str(new or "").strip()
                if new_number == cur_number:
                    self._v2_refresh_grid()
                    return
                if new_number and any(
                    str(r["project_number"] or "") == new_number
                    for r in rows
                    if str(r["project_id"]) != project_id
                ):
                    QMessageBox.warning(
                        self, _ui_t('ui.chrome.project_info'), _ui_t('ui.edit.project_number.exists').format(project_number=new_number)
                    )
                    self._v2_refresh_grid()
                    return
                dao.update_project_number(LOCAL_ORG_ID, project_id, new_number)
                self._v2_enqueue_sync(
                    "project_master", project_id, {"org_id": LOCAL_ORG_ID, "project_id": project_id}
                )
                if hasattr(self, "_v2_reload_master_indexes"):
                    self._v2_reload_master_indexes()
                self._v2_grid_rows_cache = {}
                self._v2_refresh_grid()
                self._v2_log_field_edit(
                    entity_type="project_profile",
                    entity_key=project_id,
                    field_key=col_key,
                    old_value=old,
                    new_value=new,
                    project_id=project_id,
                    project_name=cur_name,
                )
                return
            else:
                self._v2_refresh_grid()
                return
        except Exception as e:
            QMessageBox.warning(self, _ui_t("ui.chrome.project_info"), _ui_error_message('ui.edit.project_master.save_failed', e, context='editing._v2_save_project_master_field'))
            self._v2_refresh_grid()
            return
        self._v2_enqueue_sync(
            "project_master", project_id, {"org_id": LOCAL_ORG_ID, "project_id": project_id}
        )
        self._v2_after_master_data_changed()
        # ★Bug1 修改记录补漏(owner 2026-06-24): 项目信息主数据编辑进「修改记录」。改编号 = entity_key 用
        # 新编号(实体已迁); 其余 = 原 project_id; project_id/name 双写以便对话框可读。
        _entity_key = (
            str(new or "").strip()
            if col_key == "project_info_project_id" and str(new or "").strip()
            else project_id
        )
        _new_name = str(new or "").strip() if col_key == "project_info_project_name" else cur_name
        self._v2_log_field_edit(
            entity_type="project_profile",
            entity_key=_entity_key,
            field_key=col_key,
            old_value=old,
            new_value=new,
            project_id=_entity_key if _entity_key else project_id,
            project_name=_new_name,
        )

    def _v2_save_vendor_master_field(self, row_id: str, col_key: str, old, new) -> None:
        """编辑供应商视角里的标准供应商主数据列(Vendor ID / 收款单位)。

        owner: 名称是关联核心(名称唯一、强阻同名); Vendor ID 只是附庸标签。
        「无法对应」/「空收款单位」行只展示流程原始收款单位, 只读、不可改成主数据
        (如要成为标准供应商请用「新增行」)。编号变化只更新 ``vendor_number``,
        不迁移 hidden ``vendor_id`` 或软删旧编号。
        """
        if self._costflow_db is None:
            return
        row = self._v2_grid_row_by_id(row_id) if hasattr(self, "_v2_grid_row_by_id") else None
        if row is None:
            self._v2_refresh_grid()
            return
        if row.raw_cells.get("is_unmatched") or not row.raw_cells.get("is_master"):
            QMessageBox.information(
                self,
                _ui_t("view.supplier"),
                _ui_t("ui.chrome.unmatched_no_payee_rows_display_the_workflow_s_original_payee_information_and_are_read_only_to_create_a_standard_vendor_use_add_row"),
            )
            self._v2_refresh_grid()
            return
        try:
            from costflow.services.permission_contract import ACTION_EDIT_BUSINESS

            decision = self._v2_permission_decision(ACTION_EDIT_BUSINESS)
            if not decision.allowed:
                QMessageBox.warning(self, _ui_t("view.supplier"), _ui_permission_detail(decision.reason, context='editing._v2_save_vendor_master_field'))
                self._v2_refresh_grid()
                return
        except Exception as e:
            QMessageBox.warning(self, _ui_t("view.supplier"), _ui_error_message('ui.edit.permission.check_failed', e, context='editing._v2_save_vendor_master_field'))
            self._v2_refresh_grid()
            return

        from costflow.db import MasterDataMirrorDAO
        from costflow.master_data_sync import LOCAL_ORG_ID
        from costflow.services.master_data_edit import name_conflict

        vendor_id = str(row.raw_cells.get("vendor_id") or "")
        row_cells = getattr(row, "cells", {}) or {}
        cur_number = str(row.raw_cells.get("vendor_number") or row_cells.get("vendor_id") or "")
        cur_name = str(row.raw_cells.get("supplier_name") or "")
        dao = MasterDataMirrorDAO(self._costflow_db)
        rows = list(dao.list_vendors(LOCAL_ORG_ID))
        if not vendor_id and col_key in {"vendor_id", "supplier_name"}:
            new_vendor_id = f"vendor-{uuid.uuid4().hex}"
            if col_key == "vendor_id":
                new_number = str(new or "").strip()
                if not new_number:
                    self._v2_refresh_grid()
                    return
                if any(str(r["vendor_number"] or "") == new_number for r in rows):
                    QMessageBox.warning(
                        self, _ui_t('ui.edit.vendor.title'), _ui_t('ui.edit.vendor_number.exists').format(vendor_number=new_number)
                    )
                    self._v2_refresh_grid()
                    return
                dao.upsert_vendor(LOCAL_ORG_ID, new_vendor_id, "", vendor_number=new_number)
                logged_name = ""
            else:
                new_name = str(new or "").strip()
                if not new_name:
                    self._v2_refresh_grid()
                    return
                if name_conflict(new_name, [str(r["vendor_name"] or "") for r in rows]):
                    QMessageBox.warning(self, _ui_t('ui.edit.vendor.title'), _ui_t('ui.edit.vendor_name.exists').format(vendor_name=new_name))
                    self._v2_refresh_grid()
                    return
                dao.upsert_vendor(LOCAL_ORG_ID, new_vendor_id, new_name, vendor_number=cur_number)
                logged_name = new_name
            self._v2_enqueue_sync(
                "vendor_master",
                new_vendor_id,
                {"org_id": LOCAL_ORG_ID, "vendor_id": new_vendor_id},
            )
            self._v2_after_master_data_changed()
            self._v2_log_field_edit(
                entity_type="vendor",
                entity_key=new_vendor_id,
                field_key=col_key,
                old_value=old,
                new_value=new,
                project_id="",
                project_name=logged_name,
            )
            return
        if not vendor_id and col_key != "vendor_id":
            # 条8: 末尾空白新增行 → 必须先填 Vendor ID 才能落库; 先填名称/范围给提示。
            if str(new or "").strip():
                QMessageBox.information(
                    self, _ui_t("view.supplier"), _ui_t("ui.chrome.please_fill_in_the_vendor_id_first_then_add_the_name_scope_of_work")
                )
            self._v2_refresh_grid()
            return
        try:
            if col_key == "supplier_name":
                new_name = str(new or "").strip()
                others = [
                    str(r["vendor_name"] or "") for r in rows if str(r["vendor_id"]) != vendor_id
                ]
                if name_conflict(new_name, others):
                    QMessageBox.warning(
                        self, _ui_t("view.supplier"), _ui_t("ui.controller.editing.v2_save_vendor_master_field.message_4").format(vendor_name=new_name)
                    )
                    self._v2_refresh_grid()
                    return
                dao.upsert_vendor(LOCAL_ORG_ID, vendor_id, new_name)
            elif col_key == "vendor_id":
                new_number = str(new or "").strip()
                if new_number == cur_number:
                    self._v2_refresh_grid()
                    return
                if new_number and any(
                    str(r["vendor_number"] or "") == new_number
                    for r in rows
                    if str(r["vendor_id"]) != vendor_id
                ):
                    QMessageBox.warning(
                        self, _ui_t('ui.edit.vendor.title'), _ui_t('ui.edit.vendor_number.exists').format(vendor_number=new_number)
                    )
                    self._v2_refresh_grid()
                    return
                dao.update_vendor_number(LOCAL_ORG_ID, vendor_id, new_number)
                self._v2_enqueue_sync(
                    "vendor_master", vendor_id, {"org_id": LOCAL_ORG_ID, "vendor_id": vendor_id}
                )
                if hasattr(self, "_v2_reload_master_indexes"):
                    self._v2_reload_master_indexes()
                self._v2_grid_rows_cache = {}
                self._v2_refresh_grid()
                self._v2_log_field_edit(
                    entity_type="vendor",
                    entity_key=vendor_id,
                    field_key=col_key,
                    old_value=old,
                    new_value=new,
                    project_id="",
                    project_name=cur_name,
                )
                return
            elif col_key == "vendor_scope_of_work":
                # R3: 承包范围只改该供应商的 scope_of_work, 不动名称/编号。
                if vendor_id:
                    dao.set_vendor_scope(LOCAL_ORG_ID, vendor_id, str(new or "").strip())
            else:
                self._v2_refresh_grid()
                return
        except Exception as e:
            QMessageBox.warning(self, _ui_t("view.supplier"), _ui_error_message('ui.edit.vendor_master.save_failed', e, context='editing._v2_save_vendor_master_field'))
            self._v2_refresh_grid()
            return
        self._v2_enqueue_sync(
            "vendor_master", vendor_id, {"org_id": LOCAL_ORG_ID, "vendor_id": vendor_id}
        )
        self._v2_after_master_data_changed()
        # ★Bug1 修改记录补漏(owner 2026-06-24): 供应商主数据编辑进「修改记录」。改编号 = entity_key 用
        # 新编号(实体已迁); 其余 = 原 vendor_id; 主数据是全局, project_id 留空(对话框显「全局主数据」)。
        _v_entity_key = (
            str(new or "").strip()
            if col_key == "vendor_id" and str(new or "").strip()
            else vendor_id
        )
        _v_name = str(new or "").strip() if col_key == "supplier_name" else cur_name
        self._v2_log_field_edit(
            entity_type="vendor",
            entity_key=_v_entity_key,
            field_key=col_key,
            old_value=old,
            new_value=new,
            project_id="",
            project_name=_v_name,
        )

    def _v2_apply_master_edit_refresh_hint(self, refresh_hint: str, *, changed: bool) -> None:
        db = getattr(self, "_costflow_db", None)
        if db is not None:
            try:
                from costflow.services.business_api_read_models import (
                    invalidate_read_model_caches_for_refresh_hint,
                )

                invalidate_read_model_caches_for_refresh_hint(
                    db,
                    refresh_hint,
                    changed=changed,
                )
            except Exception as e:
                print(f"_v2_apply_master_edit_refresh_hint invalidate warning: {e}")
        if refresh_hint == "master_data_changed":
            if changed:
                self._v2_after_master_data_changed()
            else:
                self._v2_refresh_grid()
            return
        if changed and hasattr(self, "_v2_reload_master_indexes"):
            self._v2_reload_master_indexes()
        self._v2_grid_rows_cache = {}
        self._v2_refresh_grid()

    def _v2_save_project_master_field(self, row_id: str, col_key: str, old, new) -> None:
        project_uid = str(row_id or "").removeprefix("project-info-")
        if not project_uid or self._costflow_db is None:
            self._v2_refresh_grid()
            return
        try:
            from costflow.services.business_api_master_mutations import (
                BusinessApiPermissionReadAdapter,
                BusinessApiProjectRepositoryAdapter,
                NoopBusinessMutationAdapter,
            )
            from costflow.services.repository_adapters import (
                RecordingCacheStatusAdapter,
                SQLiteBusinessMutationAdapter,
                SQLitePermissionReadAdapter,
                SQLiteProjectRepositoryAdapter,
            )
            from costflow.services.use_cases import (
                ProjectMasterEditCommand,
                ProjectMasterEditUseCase,
            )

            if self._v2_business_api_mode():
                from costflow.services.permission_contract import ACTION_EDIT_MAPPING

                repo = BusinessApiProjectRepositoryAdapter(
                    self._costflow_db,
                    getattr(self, "_costflow_cloud", None),
                )
                permissions = BusinessApiPermissionReadAdapter(
                    lambda project_id: self._v2_permission_decision(
                        ACTION_EDIT_MAPPING,
                        scope={"project_id": project_id},
                    )
                )
                business = NoopBusinessMutationAdapter()
            else:
                repo = SQLiteProjectRepositoryAdapter(self._costflow_db)
                permissions = SQLitePermissionReadAdapter(self._costflow_db)
                business = SQLiteBusinessMutationAdapter(self._costflow_db)
            result = ProjectMasterEditUseCase(
                projects=repo,
                mutations=repo,
                permissions=permissions,
                business=business,
                cache=RecordingCacheStatusAdapter(),
            ).execute(
                ProjectMasterEditCommand(
                    actor_user_id=self._current_user_id(),
                    project_uid=project_uid,
                    field_key=col_key,
                    old_value="" if old is None else str(old),
                    new_value="" if new is None else str(new),
                )
            )
        except Exception as e:
            diagnostic_id = uuid.uuid4().hex
            QMessageBox.warning(
                self,
                _ui_t('ui.chrome.project_info'),
                _ui_error_message('ui.edit.cloud_project.save_failed', e, context='editing._v2_save_project_master_field', correlation_id=diagnostic_id, diagnostic_id=diagnostic_id),
            )
            self._v2_refresh_grid()
            return
        if not result.ok:
            if result.message:
                QMessageBox.warning(
                    self,
                    _ui_t('ui.chrome.project_info'),
                    _use_case_failure_message(result, "ui.edit.project_master.save_failed"),
                )
            self._v2_refresh_grid()
            return
        self._v2_apply_master_edit_refresh_hint(result.refresh_hint, changed=result.changed)

    def _v2_save_vendor_master_field(self, row_id: str, col_key: str, old, new) -> None:
        if self._costflow_db is None:
            return
        row = self._v2_grid_row_by_id(row_id) if hasattr(self, "_v2_grid_row_by_id") else None
        if row is None:
            self._v2_refresh_grid()
            return
        if row.raw_cells.get("is_unmatched") or not row.raw_cells.get("is_master"):
            QMessageBox.information(
                self,
                _ui_t('ui.edit.vendor.title'),
                _ui_t('ui.edit.vendor.unmatched_read_only'),
            )
            self._v2_refresh_grid()
            return
        row_cells = getattr(row, "cells", {}) or {}
        try:
            from costflow.services.business_api_master_mutations import (
                BusinessApiPermissionReadAdapter,
                BusinessApiVendorRepositoryAdapter,
                NoopBusinessMutationAdapter,
            )
            from costflow.services.repository_adapters import (
                RecordingCacheStatusAdapter,
                SQLiteBusinessMutationAdapter,
                SQLitePermissionReadAdapter,
                SQLiteVendorRepositoryAdapter,
            )
            from costflow.services.use_cases import VendorMasterEditCommand, VendorMasterEditUseCase

            if self._v2_business_api_mode():
                from costflow.services.permission_contract import ACTION_EDIT_MAPPING

                repo = BusinessApiVendorRepositoryAdapter(
                    self._costflow_db,
                    getattr(self, "_costflow_cloud", None),
                )
                permissions = BusinessApiPermissionReadAdapter(
                    lambda _project_id: self._v2_permission_decision(
                        ACTION_EDIT_MAPPING,
                        scope={},
                    )
                )
                business = NoopBusinessMutationAdapter()
            else:
                repo = SQLiteVendorRepositoryAdapter(self._costflow_db)
                permissions = SQLitePermissionReadAdapter(self._costflow_db)
                business = SQLiteBusinessMutationAdapter(self._costflow_db)
            result = VendorMasterEditUseCase(
                vendors=repo,
                mutations=repo,
                permissions=permissions,
                business=business,
                cache=RecordingCacheStatusAdapter(),
            ).execute(
                VendorMasterEditCommand(
                    actor_user_id=self._current_user_id(),
                    vendor_uid=str(row.raw_cells.get("vendor_id") or ""),
                    vendor_number=str(
                        row.raw_cells.get("vendor_number") or row_cells.get("vendor_id") or ""
                    ),
                    vendor_name=str(row.raw_cells.get("supplier_name") or ""),
                    field_key=col_key,
                    old_value="" if old is None else str(old),
                    new_value="" if new is None else str(new),
                )
            )
        except Exception as e:
            diagnostic_id = uuid.uuid4().hex
            QMessageBox.warning(
                self,
                _ui_t('ui.edit.vendor.title'),
                _ui_error_message('ui.edit.cloud_vendor.save_failed', e, context='editing._v2_save_vendor_master_field', correlation_id=diagnostic_id, diagnostic_id=diagnostic_id),
            )
            self._v2_refresh_grid()
            return
        if not result.ok:
            if result.message:
                reason_code = str((result.diagnostics or {}).get("reason_code") or "")
                box = QMessageBox.information if reason_code == "vendor_id_required" else QMessageBox.warning
                box(
                    self,
                    _ui_t("view.supplier"),
                    _use_case_failure_message(result, "ui.edit.vendor_master.save_failed"),
                )
            self._v2_refresh_grid()
            return
        self._v2_apply_master_edit_refresh_hint(result.refresh_hint, changed=result.changed)

    def _v2_save_cost_code_dict_field(self, row_id: str, col_key: str, old, new) -> None:
        """编辑科目释义字典(cloud_cost_code_dict)的单元格。

        ``code`` 是唯一键(识别查表的 key): 改 code = 用新 code upsert(沿用其余字段) + 软删旧 code。
        其余四列直接写回。保存后调 _v2_reload_cost_code_index 重建 CostCodeIndex/SplitEngine
        并失效缓存 + 刷新, 让费用类别识别 + cost_code 下拉 + 项目预算科目识别立即跟随。
        """
        from costflow.db import CostCodeDictDAO

        if self._costflow_db is None:
            self._v2_refresh_grid()
            return
        dao = CostCodeDictDAO(self._costflow_db)
        code = str(row_id or "").removeprefix("cost-code-dict-")
        if not code:
            # 条8: 末尾空白行 → 在「Cost Code」列填入编号即新建一条科目释义(去弹窗)。
            new_code = str(new or "").strip() if col_key == "ccd_code" else ""
            if not new_code:
                if str(new or "").strip():  # 用户在空白行先填了别的列
                    QMessageBox.information(
                        self, _ui_t("view.cost_code_dict"), _ui_t("ui.chrome.please_fill_in_the_cost_code_first_then_add_other_fields")
                    )
                self._v2_refresh_grid()
                return
            if dao.get("local", new_code) is not None:
                QMessageBox.warning(
                    self, _ui_t("view.cost_code_dict"), _ui_t("ui.controller.editing.v2_save_cost_code_dict_field.message").format(cost_code=new_code)
                )
                self._v2_refresh_grid()
                return
            from costflow.cost_code import classify_level

            try:
                dao.upsert(
                    "local",
                    new_code,
                    description="",
                    level=classify_level(new_code),
                    source="manual",
                )
            except Exception as e:
                QMessageBox.warning(self, _ui_t("view.cost_code_dict"), _ui_error_message('ui.edit.cost_code_dictionary.create_failed', e, context='editing._v2_save_cost_code_dict_field'))
                self._v2_refresh_grid()
                return
            self._v2_enqueue_sync("cost_code_dict", new_code, {"org_id": "local", "code": new_code})
            self._v2_reload_cost_code_index()
            # ★Bug1 修改记录补漏(owner 2026-06-24): 在末尾空白行填 Cost Code 等于新建一条科目释义 →
            # 进「修改记录」(insert·科目释义), 与其它主数据增行一致(沿用 _v2_log_master_change)。
            try:
                self._v2_log_master_change(
                    action="insert",
                    entity_type="cost_code",
                    entity_key=new_code,
                    label=new_code,
                )
            except Exception as _e:  # noqa: BLE001
                print(f"cost_code insert log warning: {_e}")
            return
        cur = dao.get("local", code)
        if cur is None:
            self._v2_refresh_grid()
            return
        field_by_col = {
            "ccd_desc": "description",
            "ccd_desc_zh": "desc_zh",
            "ccd_scope_en": "scope_en",
            "ccd_scope_zh": "scope_zh",
        }
        try:
            if col_key == "ccd_code":
                new_code = str(new or "").strip()
                if not new_code or new_code == code:
                    self._v2_refresh_grid()
                    return
                if dao.get("local", new_code) is not None:
                    QMessageBox.warning(
                        self, _ui_t("view.cost_code_dict"), _ui_t("ui.controller.editing.v2_save_cost_code_dict_field.message_4").format(cost_code=new_code)
                    )
                    self._v2_refresh_grid()
                    return
                from costflow.cost_code import classify_level

                dao.upsert(
                    "local",
                    new_code,
                    description=str(cur["description"] or ""),
                    desc_zh=str(cur["desc_zh"] or ""),
                    scope_en=str(cur["scope_en"] or ""),
                    scope_zh=str(cur["scope_zh"] or ""),
                    level=classify_level(new_code),
                    sort_index=int(cur["sort_index"] or 0),
                    source="manual",
                )
                dao.soft_delete("local", code)
                self._v2_enqueue_sync(
                    "cost_code_dict", new_code, {"org_id": "local", "code": new_code}
                )
            else:
                field = field_by_col.get(str(col_key or ""))
                if not field:
                    self._v2_refresh_grid()
                    return
                kwargs = {
                    "description": str(cur["description"] or ""),
                    "desc_zh": str(cur["desc_zh"] or ""),
                    "scope_en": str(cur["scope_en"] or ""),
                    "scope_zh": str(cur["scope_zh"] or ""),
                }
                kwargs[field] = str(new if new is not None else "")
                dao.upsert("local", code, source="manual", **kwargs)
        except Exception as e:
            QMessageBox.warning(self, _ui_t("view.cost_code_dict"), _ui_error_message('ui.edit.cost_code_dictionary.save_failed', e, context='editing._v2_save_cost_code_dict_field'))
            self._v2_refresh_grid()
            return
        self._v2_enqueue_sync("cost_code_dict", code, {"org_id": "local", "code": code})
        self._v2_reload_cost_code_index()
        # ★Bug1 修改记录补漏(owner 2026-06-24): 科目释义字段编辑进「修改记录」。改 code = entity_key 用
        # 新 code(实体已迁); 其余 = 原 code; 科目释义是全局字典, project_id 留空。
        _cc_entity_key = (
            str(new or "").strip() if col_key == "ccd_code" and str(new or "").strip() else code
        )
        self._v2_log_field_edit(
            entity_type="cost_code",
            entity_key=_cc_entity_key,
            field_key=col_key,
            old_value=old,
            new_value=new,
            project_id="",
            project_name="",
        )

    def _v2_save_contract_ledger_field(self, row_id: str, col_key: str, old, new) -> None:
        """编辑合同台账单元格（动态成本大改造 II, R1: 两层嵌套）。

        ``row_id`` = ``ledger-{contract_id}::{line_id}``。
        - **头列**(项目名称/合同范围/供应商/承包方式/金额/日期/备注)改写合同; 其中
          项目名称(多选)/合同范围/合同金额 改完触发明细重新生成(项目×识别码, 平均预填,
          保留用户改过的行)——见 ``_v2_regenerate_contract_lines``。
        - **明细列**(拆分项目/Cost Code/拆分金额)改写明细行并标记 ``user_edited``(抗重算);
          ``line_id`` 为空=尾部「插入行」→ 新建一条(归属项目取所填拆分项目, 缺省=合同首项目)。
        Cost Code 选项是 "code␠desc" → 存裸码; 项目/供应商存所选显示文本。"""
        import json

        from costflow.db import ContractLedgerDAO
        from costflow.views.presenter import contract_project_ids

        if self._costflow_db is None:
            self._v2_refresh_grid()
            return
        body = str(row_id or "").removeprefix("ledger-")
        cid, _, lid = body.partition("::")
        cid, lid = cid.strip(), lid.strip()
        if not cid:
            self._v2_refresh_grid()
            return

        def _amt(v):
            s = str(v or "").replace(",", "").strip()
            try:
                return float(s) if s else None
            except ValueError:
                return None

        def _peel(v):
            idx = getattr(self, "_costflow_cost_codes", None)
            ent = idx.get(str(v or "")) if idx is not None else None
            return ent.code if ent is not None else str(v or "").strip()

        dao = ContractLedgerDAO(self._costflow_db)
        val = "" if new is None else str(new)
        # 头列(改完不重算): 供应商/承包方式/日期/备注。
        header_simple = {
            "led_vendor_name": "vendor_name",
            "led_contracting_method": "contracting_method",
            "led_award_status": "award_status",  # owner #6 投标状态(可手改)
            "led_signed_date": "signed_date",
            "led_remark": "remark",
        }
        regen_fields = {"led_projects", "led_scope", "led_contract_amount"}
        line_fields = {"led_split_project", "led_scope_code", "led_scope_split_amount"}
        cur = next((c for c in dao.list_contracts("local") if str(c["id"]) == cid), None)
        if cur is None:
            self._v2_refresh_grid()
            return

        def _cur_get(key, default=""):
            try:
                return cur[key]
            except (KeyError, IndexError):
                return default

        _saved_ok = False
        _is_line_edit = False
        _recognized_vendor_sync = None
        try:
            if col_key == "led_recognized_vendor":
                requested_name = val.strip()
                vendors = list(
                    getattr(getattr(self, "_costflow_vendors", None), "all", []) or []
                )
                vendors_by_id = {
                    str(getattr(vendor, "vendor_id", "") or "").strip(): vendor
                    for vendor in vendors
                    if str(getattr(vendor, "vendor_id", "") or "").strip()
                }
                matches = [
                    vendor
                    for vendor in vendors
                    if str(getattr(vendor, "name", "") or "").strip().casefold()
                    == requested_name.casefold()
                ]
                import time

                now = str(time.time())
                source_vendor_name = str(_cur_get("vendor_name") or "").strip()
                imported_vendor_id = str(_cur_get("vendor_id") or "").strip()
                automatic_name = source_vendor_name
                imported_vendor = vendors_by_id.get(imported_vendor_id)
                if imported_vendor is not None:
                    automatic_name = str(
                        getattr(imported_vendor, "name", "") or source_vendor_name
                    ).strip()
                else:
                    exact_source_matches = [
                        vendor
                        for vendor in vendors
                        if str(getattr(vendor, "name", "") or "").strip().casefold()
                        == source_vendor_name.casefold()
                    ]
                    if len(exact_source_matches) == 1:
                        automatic_name = str(
                            getattr(exact_source_matches[0], "name", "")
                            or source_vendor_name
                        ).strip()
                    elif source_vendor_name and hasattr(self, "_v2_vendor_resolver"):
                        resolver = self._v2_vendor_resolver()
                        resolution = (
                            resolver.resolve(source_vendor_name)
                            if resolver is not None
                            else None
                        )
                        if (
                            getattr(resolution, "state", "")
                            in {"confirmed", "suggested"}
                            and str(getattr(resolution, "vendor_name", "") or "").strip()
                        ):
                            automatic_name = str(resolution.vendor_name).strip()

                existing_override = self._costflow_db.fetchone(
                    """SELECT is_deleted FROM cloud_custom_cell_values
                    WHERE org_id='local' AND view_key='contract_ledger'
                      AND row_key=? AND column_key='recognized_vendor_id'""",
                    (cid,),
                )
                restoring_automatic = requested_name.casefold() == automatic_name.casefold()
                if restoring_automatic:
                    # Undoing the first manual selection must restore the
                    # automatic/raw value, not create a second manual override.
                    if existing_override is not None and not bool(existing_override["is_deleted"]):
                        raw_json = json.dumps(
                            {
                                "contract_id": cid,
                                "recognized_vendor_id": "",
                                "recognized_vendor_name": automatic_name,
                                "source_vendor_name": source_vendor_name,
                                "cleared": True,
                            },
                            ensure_ascii=False,
                            sort_keys=True,
                        )
                        self._costflow_db.execute(
                            """UPDATE cloud_custom_cell_values SET
                                updated_at=?,revision=revision+1,is_deleted=1,
                                deleted_at=?,raw_json=?
                            WHERE org_id='local' AND view_key='contract_ledger'
                              AND row_key=? AND column_key='recognized_vendor_id'""",
                            (now, now, raw_json, cid),
                        )
                        _recognized_vendor_sync = {
                            "org_id": "local",
                            "view_key": "contract_ledger",
                            "row_key": cid,
                            "column_key": "recognized_vendor_id",
                        }
                else:
                    if len(matches) != 1:
                        raise ValueError(
                            "recognized supplier must be selected from vendor master"
                        )
                    vendor_id = str(
                        getattr(matches[0], "vendor_id", "") or ""
                    ).strip()
                    vendor_name = str(getattr(matches[0], "name", "") or "").strip()
                    if not vendor_id or not vendor_name:
                        raise ValueError("recognized supplier master identity is incomplete")
                    raw_json = json.dumps(
                        {
                            "contract_id": cid,
                            "recognized_vendor_id": vendor_id,
                            "recognized_vendor_name": vendor_name,
                            "source_vendor_name": source_vendor_name,
                        },
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                    self._costflow_db.execute(
                        """
                        INSERT INTO cloud_custom_cell_values(
                            org_id,view_key,row_key,column_key,value,created_at,updated_at,
                            revision,is_deleted,deleted_at,raw_json
                        ) VALUES('local','contract_ledger',?,'recognized_vendor_id',?,?,?,1,0,NULL,?)
                        ON CONFLICT(org_id,view_key,row_key,column_key) DO UPDATE SET
                            value=excluded.value,updated_at=excluded.updated_at,
                            revision=cloud_custom_cell_values.revision+1,is_deleted=0,
                            deleted_at=NULL,raw_json=excluded.raw_json
                        """,
                        (cid, vendor_id, now, now, raw_json),
                    )
                    _recognized_vendor_sync = {
                        "org_id": "local",
                        "view_key": "contract_ledger",
                        "row_key": cid,
                        "column_key": "recognized_vendor_id",
                    }
                _saved_ok = True
            elif col_key in header_simple or col_key in regen_fields:
                pids = contract_project_ids(cur)
                kwargs = dict(
                    contract_no=str(cur["contract_no"] or ""),
                    contract_name=str(cur["contract_name"] or ""),
                    vendor_id=str(cur["vendor_id"] or ""),
                    vendor_name=str(cur["vendor_name"] or ""),
                    contract_amount=cur["contract_amount"],
                    signed_date=str(cur["signed_date"] or ""),
                    project_id=str(cur["project_id"] or ""),
                    remark=str(cur["remark"] or ""),
                    contract_kind=str(cur["contract_kind"] or ""),
                    contracting_method=str(cur["contracting_method"] or ""),
                    award_status=str(_cur_get("award_status") or ""),  # 保留, 改其它头列不丢
                )
                if col_key == "led_projects":
                    pids = [t.strip() for t in val.split("|") if t.strip()]
                    kwargs["project_id"] = pids[0] if pids else ""
                elif col_key == "led_scope":
                    kwargs["contract_name"] = val
                elif col_key == "led_contract_amount":
                    kwargs["contract_amount"] = _amt(val)
                elif col_key in header_simple:
                    kwargs[header_simple[col_key]] = val
                kwargs["raw_json"] = json.dumps({"project_ids": pids})
                dao.upsert_contract("local", cid, **kwargs)
                if col_key in regen_fields:
                    self._v2_regenerate_contract_lines(cid)
                _saved_ok = True
            elif col_key in line_fields:
                cur_line = (
                    next((ln for ln in dao.lines_for(cid) if str(ln["id"]) == lid), None)
                    if lid
                    else None
                )
                project = str(cur_line["project_id"] or "") if cur_line is not None else ""
                scope = str(cur_line["scope_cost_code"] or "") if cur_line is not None else ""
                split = cur_line["split_amount"] if cur_line is not None else None
                if not project:
                    pids = contract_project_ids(cur)
                    project = pids[0] if pids else ""
                if col_key == "led_split_project":
                    project = val.strip()
                elif col_key == "led_scope_code":
                    scope = _peel(val)
                else:
                    split = _amt(val)
                dao.upsert_line(
                    "local",
                    cid,
                    line_id=(lid or None),
                    scope_cost_code=scope,
                    split_amount=split,
                    project_id=project,
                    raw_json=json.dumps({"user_edited": True}),
                )
                _saved_ok = True
                _is_line_edit = True
        except Exception as e:
            from PyQt6.QtWidgets import QMessageBox

            QMessageBox.warning(self, _ui_t("dlg.conflict.entity.contract_ledger"), _ui_error_message('ui.edit.contract_ledger.save_failed', e, context='editing._v2_save_contract_ledger_field'))
        if _saved_ok and _recognized_vendor_sync is not None:
            self._v2_enqueue_sync(
                "custom_cell_value",
                f"contract_ledger:{cid}:recognized_vendor_id",
                _recognized_vendor_sync,
            )
        elif _saved_ok:
            self._v2_enqueue_contract_sync(cid)  # M4.1c: 合同头 + 其全部明细一起入队
        # R10: 合同改动影响科目动态成本及费用类别已发生等成本视图 → 重算刷新所有视角。
        self._v2_recalc_and_refresh()
        # ★Bug1 修改记录补漏(owner 2026-06-24): 合同台账编辑(头列/明细列)进「修改记录」。多项目合同的
        # project_id 取首项目(对话框能在该项目本项目视图里见到一次, 全局视图始终能看到)。仅保存成功才记。
        if _saved_ok:
            _first_pid = ""
            try:
                _pids = contract_project_ids(cur)
                _first_pid = str(_pids[0]) if _pids else ""
            except Exception:
                _first_pid = ""
            self._v2_log_field_edit(
                entity_type="contract_line" if _is_line_edit else "contract",
                entity_key=(f"{cid}::{lid}" if _is_line_edit and lid else cid),
                field_key=col_key,
                old_value=old,
                new_value=new,
                project_id=_first_pid,
                project_name=str(cur["contract_name"] or ""),
            )

    def _v2_ledger_add_line(self, row_id: str) -> None:
        """合同台账右键「新增明细行」(反馈4a): 给该合同插入一条空明细(归属合同首项目), 供手填码/金额。

        标 ``user_edited`` 使其不被项目/范围改动触发的自动重建清掉。"""
        import json
        import uuid

        from costflow.db import ContractLedgerDAO
        from costflow.views.presenter import contract_project_ids

        if self._costflow_db is None:
            return
        if not self._v2_guard_edit("合同台账"):
            return
        body = str(row_id or "").removeprefix("ledger-")
        if body.startswith("ct-"):
            body = body[3:]
        cid, _sep, clicked_line_id = body.partition("::")
        cid = cid.strip()
        clicked_line_id = clicked_line_id.strip()
        if not cid:
            return
        if self._v2_cloud_authority_active():
            new_line_id = uuid.uuid4().hex
            clicked = self._v2_cloud_row_payload(row_id)
            self._v2_submit_authoritative_action(
                operation="upsert",
                entity_type="contract_ledger_line",
                entity_id=new_line_id,
                metadata_row_id=row_id,
                create=True,
                payload={
                    "id": new_line_id,
                    "contract_id": cid,
                    "project_id": str(clicked.get("project_id") or ""),
                    "scope_cost_code": "",
                    "split_amount": None,
                    "raw_json": {"user_edited": True},
                },
            )
            return
        dao = ContractLedgerDAO(self._costflow_db)
        cur = next((c for c in dao.list_contracts("local") if str(c["id"]) == cid), None)
        if cur is None:
            try:
                from costflow.services import perf_log

                perf_log.write(f"[ledger] add_line_miss row_id={row_id!r} cid={cid!r}")
            except Exception:
                pass
            from PyQt6.QtWidgets import QMessageBox

            QMessageBox.information(
                self, _ui_t("dlg.conflict.entity.contract_ledger"), _ui_t("ui.controller.editing.v2_ledger_add_line.message")
            )
            self._v2_recalc_and_refresh()
            return
        pids = contract_project_ids(cur)
        clicked_project_id = ""
        if clicked_line_id:
            existing_line = self._costflow_db.fetchone(
                "SELECT project_id FROM cloud_contract_ledger_lines "
                "WHERE org_id='local' AND id=? AND contract_id=? AND COALESCE(is_deleted,0)=0",
                (clicked_line_id, cid),
            )
            if existing_line is not None:
                clicked_project_id = str(existing_line["project_id"] or "").strip()
        try:
            new_line_id = dao.upsert_line(
                "local",
                cid,
                line_id=uuid.uuid4().hex,
                scope_cost_code="",
                split_amount=None,
                project_id=(clicked_project_id or (pids[0] if pids else "")),
                raw_json=json.dumps({"user_edited": True}),
            )
            try:
                from costflow.services import perf_log

                perf_log.write(
                    "[ledger] add_line_inserted "
                    f"row_id={row_id!r} cid={cid!r} new_lid={new_line_id!r}"
                )
            except Exception:
                pass
        except Exception as e:
            from PyQt6.QtWidgets import QMessageBox

            QMessageBox.warning(self, _ui_t("dlg.conflict.entity.contract_ledger"), _ui_error_message('ui.edit.contract_ledger.add_line_failed', e, context='editing._v2_ledger_add_line'))
            return
        self._v2_ledger_mark_just_added(cid)  # 条 26: 新明细行绕过当前列筛选显示
        self._v2_enqueue_contract_sync(cid)  # M4.1c
        self._v2_recalc_and_refresh()

    def _v2_ledger_delete_line(self, row_id: str) -> None:
        """合同台账右键「删除明细行」(bug#4 4d): 软删该明细 + 置 ``user_edited`` 墓碑 → 该合同被"碰过"
        冻结(场景1 ``_v2_recognize_all_contract_scopes`` 跳过它)→ **删除持久**, 重算/切视角的重识别不再
        把它补回(=owner 报的"删了又还原"根)。复用既有 ``is_deleted`` 软删 + ``user_edited`` 标记,
        **不新增机制/对话框**。直接 UPDATE(绕过 S2 no-op 闸——``is_deleted`` 变是真改动): DB 级 outbox
        触发器自动入队同步, 再显式入队合同保险。"""
        import json
        import time as _t

        if self._costflow_db is None:
            return
        if not self._v2_guard_edit("合同台账"):
            return
        body = str(row_id or "").removeprefix("ledger-")
        if body.startswith("ct-"):
            body = body[3:]
        cid, _sep, lid = body.partition("::")
        cid, lid = cid.strip(), lid.strip()
        if self._v2_cloud_authority_active() and cid and lid:
            current = self._v2_cloud_row_payload(row_id)
            self._v2_submit_authoritative_action(
                operation="delete",
                entity_type="contract_ledger_line",
                entity_id=lid,
                metadata_row_id=row_id,
                payload={
                    "id": lid,
                    "contract_id": cid,
                    "project_id": str(current.get("project_id") or ""),
                    "scope_cost_code": str(current.get("scope_cost_code") or ""),
                    "split_amount": current.get("split_amount"),
                    "raw_json": current.get("raw_json"),
                },
            )
            return
        if not cid or not lid:
            return  # 只删具体明细行(合同头行无 lid)
        try:
            existing = self._costflow_db.fetchone(
                "SELECT contract_id, is_deleted FROM cloud_contract_ledger_lines "
                "WHERE org_id='local' AND id=?",
                (lid,),
            )
            if existing is not None:
                cid = str(existing["contract_id"] or cid).strip() or cid
            now = str(_t.time())
            cur = self._costflow_db.execute(
                "UPDATE cloud_contract_ledger_lines SET is_deleted=1, deleted_at=?, "
                "raw_json=?, updated_at=?, revision=revision+1 WHERE org_id='local' AND id=?",
                (now, json.dumps({"user_edited": True}), now, lid),
            )
            if int(getattr(cur, "rowcount", 0) or 0) <= 0:
                try:
                    from costflow.services import perf_log

                    perf_log.write(
                        f"[ledger] delete_line_miss row_id={row_id!r} cid={cid!r} lid={lid!r}"
                    )
                except Exception:
                    pass
                from PyQt6.QtWidgets import QMessageBox

                if existing is None:
                    QMessageBox.information(
                        self,
                        _ui_t("dlg.conflict.entity.contract_ledger"),
                        _ui_t("ui.controller.editing.v2_ledger_delete_line.message_2"),
                    )
                else:
                    QMessageBox.information(self, _ui_t("dlg.conflict.entity.contract_ledger"), _ui_t("ui.controller.editing.v2_ledger_delete_line.message_3"))
                self._v2_recalc_and_refresh()
                return
        except Exception as e:
            from PyQt6.QtWidgets import QMessageBox

            QMessageBox.warning(self, _ui_t("dlg.conflict.entity.contract_ledger"), _ui_error_message('ui.edit.contract_ledger.delete_line_failed', e, context='editing._v2_ledger_delete_line'))
            return
        self._v2_ledger_mark_just_added(cid)  # 删后该合同块仍显示, 用户即时看到该行已消失
        self._v2_enqueue_contract_sync(cid)
        self._v2_recalc_and_refresh()

    def _v2_contract_area_by_project(self, pids) -> dict:
        """合同各项目(地址名)→ 建筑面积; 供按面积比例拆分合同金额(反馈4 决策①)。

        合同 project_id 存的是地址名 → 经 resolve_project_key 解析成主数据编码 → 取 project_info
        建筑面积。缺失/解析不出 → 0(area_weighted_amounts 会退回平均)。"""
        out: dict = {}
        try:
            from costflow.cost_logic import area_value
            from costflow.services.indicator_views import build_name_to_code, resolve_project_key

            db = self._costflow_db
            if db is None:
                return out
            # 批量重识别(item10)时一次性建面积上下文复用, 否则每合同重建 ProjectInfoPresenter=O(N²)卡死。
            ctx = getattr(self, "_v2_bulk_area_ctx", None)
            if ctx is not None:
                n2c, known, areas_by_code = ctx
            else:
                pm_rows = db.fetchall(
                    "SELECT project_id, project_name FROM cloud_project_master "
                    "WHERE org_id='local' AND COALESCE(is_deleted,0)=0"
                )
                n2c = build_name_to_code(pm_rows)
                known = {str(r["project_id"]).strip() for r in pm_rows}
                areas_by_code, _names = self._v2_metrics_areas_and_names()
            for p in pids or []:
                code = resolve_project_key(p, n2c, known)
                info = areas_by_code.get(code) or {}
                out[str(p)] = float(area_value(info, "建筑面积") or 0.0)
        except Exception as e:  # noqa: BLE001 — 取面积失败 → 空 dict, 退回平均拆分
            print(f"_v2_contract_area_by_project warning: {e}")
        return out

    def _v2_user_edited_contract_ids(self) -> set:
        """**一次**查出所有"用户碰过"的 ``contract_id`` 集合 → 自动重识别据此整单跳过(owner 铁律)。

        ★卡顿铁律: 单查全表一次 + Python 建集, **绝不**在合同循环里逐合同查(避免 N+1)。复用既有
        ``raw_json {"user_edited":true}`` 标记(改码/清空金额或码/未来「删除明细行」墓碑都置它),
        **不新增机制/按钮**。扫**含软删**的行: 改/清空行 active; 用户删除留 ``is_deleted=1 +
        user_edited=true`` 墓碑(同样冻结, 使删除持久)。读失败保守返空集(不冻结, 退回旧行为, 绝不误伤全新合同)。"""
        import json

        db = self._costflow_db
        if db is None:
            return set()
        try:
            rows = db.fetchall(
                "SELECT contract_id, raw_json FROM cloud_contract_ledger_lines WHERE org_id='local'"
            )
        except Exception:  # noqa: BLE001
            return set()
        out: set = set()
        for r in rows:
            try:
                if json.loads(r["raw_json"] or "{}").get("user_edited"):
                    out.add(str(r["contract_id"]))
            except (ValueError, TypeError, AttributeError, KeyError, IndexError):
                continue
        return out

    def _v2_recognize_all_contract_scopes(self) -> int:
        """用当前字典重识别**所有合同**的「合同范围→Cost Code」并重建明细(item10: 导入科目释义后
        合同拆分 Cost Code 自动重算)。``rebuild_contract_lines`` 保留 user_edited 行(手改不丢)。
        一次性建面积上下文 ``_v2_bulk_area_ctx`` 复用, 避免每合同重建 ProjectInfoPresenter(O(N²)卡死)。
        返回处理的合同数。"""
        db = self._costflow_db
        if db is None:
            return 0
        try:
            from costflow.db import ContractLedgerDAO
            from costflow.services.indicator_views import build_name_to_code

            cids = [str(c["id"]) for c in ContractLedgerDAO(db).list_contracts("local")]
        except Exception as e:  # noqa: BLE001
            print(f"_v2_recognize_all_contract_scopes list warning: {e}")
            return 0
        try:
            pm_rows = db.fetchall(
                "SELECT project_id, project_name FROM cloud_project_master "
                "WHERE org_id='local' AND COALESCE(is_deleted,0)=0"
            )
            n2c = build_name_to_code(pm_rows)
            known = {str(r["project_id"]).strip() for r in pm_rows}
            areas_by_code, _ = self._v2_metrics_areas_and_names()
            self._v2_bulk_area_ctx = (n2c, known, areas_by_code)
        except Exception as e:  # noqa: BLE001
            print(f"_v2_recognize_all_contract_scopes area-ctx warning: {e}")
            self._v2_bulk_area_ctx = None
        # bug#4(owner 铁律): 用户碰过的合同 → 自动重识别一律跳过(不覆盖手改/清空/删除)。
        # ★卡顿铁律: **一次**查出全部"用户碰过"的合同集(O(1) 集合判), 绝不在合同循环里逐合同查(N+1 卡顿)。
        # 且跳过用户合同还**省掉**其昂贵的 recognize_contract_scope+rebuild → 净更快, 不增卡顿。
        touched = self._v2_user_edited_contract_ids() if _FREEZE_USER_EDITED_CONTRACTS else set()
        n = 0
        try:
            for cid in cids:
                try:
                    if cid in touched:
                        continue
                    self._v2_regenerate_contract_lines(cid)
                    self._v2_enqueue_contract_sync(cid)  # M4.1c: 批量重识别后同步各合同明细
                    n += 1
                except Exception as e:  # noqa: BLE001 — 单合同失败不影响其余
                    print(f"  contract rerecognize {cid} warning: {e}")
        finally:
            self._v2_bulk_area_ctx = None
        return n

    def _v2_recognize_all_budgets(self) -> int:
        """用当前字典重识别**所有 current 预算版本**的 Cost Code(item5/owner: 导入科目释义/完整重算后
        预算自动重新匹配 → item4 修复[字典没有的码留空]才会落到 existing 预算)。

        ``recompute_recognition`` 只重算非 override 行、保留用户手选(override=True)行。返回处理版本数。"""
        import json

        db = self._costflow_db
        idx = getattr(self, "_costflow_cost_codes", None)
        if db is None or idx is None:
            return 0
        try:
            from costflow.db import ProjectBudgetVersionDAO
            from costflow.services.project_budget_workbook import recompute_recognition

            dao = ProjectBudgetVersionDAO(db)
            pids = [
                str(r["project_id"])
                for r in db.fetchall(
                    "SELECT DISTINCT project_id FROM cloud_project_budget_versions "
                    "WHERE org_id='local' AND is_current=1 AND COALESCE(is_deleted,0)=0"
                )
            ]
        except Exception as e:  # noqa: BLE001
            print(f"_v2_recognize_all_budgets list warning: {e}")
            return 0
        n = 0
        for pid in pids:
            try:
                ver = dao.current_for_project("local", pid)
                if ver is None:
                    continue
                grid = json.loads(ver["snapshot_json"] or "{}")
                label_map = json.loads(ver["column_label_map_json"] or "{}")
                prior = json.loads(ver["recognized_json"] or "{}")
                recognized, merges = recompute_recognition(
                    grid,
                    label_map,
                    ver["header_row_number"],
                    ver["summary_row_index"],
                    idx,
                    prior=prior,
                )
                grid["recog_merges"] = merges
                dao.update_current("local", pid, recognized=recognized, snapshot=grid)
                n += 1
            except Exception as e:  # noqa: BLE001 — 单项目失败不影响其余
                print(f"  budget rerecognize {pid} warning: {e}")
        return n

    def _v2_recognize_all_workers(self) -> int:
        """重算(#3, owner 2026-06-18): 用当前科目释义字典批量重识别**工人名单**的 Cost Code(工种→码)。

        旧重算只重识别了预算/合同/流程拆分, **唯独漏了工人名单**(代码里没有这一步)→ 工人视角的
        「工人对应 Cost Code」直接读 ``worker_master.scope_cost_code``, 空就一直空, 重算也不填(owner 报障
        「工人名单重算后 Cost Code 还是空白」)。

        ★只补**空白**码, 已有码(手改或导入自带)一律不动——与导入口径(``analysis`` 工人导入: ``if not code``)
        完全一致, 绝不覆盖用户手改(工人表没有「手改」标记字段, 故以"非空即保留"安全兜底)。返回新填的行数。"""
        db = getattr(self, "_costflow_db", None)
        index = getattr(self, "_costflow_cost_codes", None)
        if db is None or index is None:
            return 0
        try:
            from costflow.db import WorkerRosterDAO
            from costflow.services.worker_trade_codes import recognize_worker_code

            dao = WorkerRosterDAO(db)
            rows = dao.list("local")
        except Exception as e:  # noqa: BLE001
            print(f"_v2_recognize_all_workers list warning: {e}")
            return 0
        changed = 0
        for r in rows:
            if str(r["scope_cost_code"] or "").strip():
                continue  # 已有码 → 保留(可能是手改/导入自带), 只补空白
            trade = str(r["labor_trade"] or "").strip()
            if not trade:
                continue
            try:
                code = recognize_worker_code(trade, index)
            except Exception:  # noqa: BLE001 — 单行识别失败不影响其余
                code = ""
            if not code:
                continue
            try:
                dao.upsert(
                    "local",
                    str(r["id"]),
                    worker_name=str(r["worker_name"] or ""),
                    labor_trade=str(r["labor_trade"] or ""),
                    scope_cost_code=code,
                    day_rate=r["day_rate"],
                    hour_rate=r["hour_rate"],
                )
                changed += 1
            except Exception as e:  # noqa: BLE001
                print(f"  worker rerecognize {r['id']} warning: {e}")
        return changed

    def _v2_regenerate_contract_lines(self, cid: str) -> None:
        """按 项目×合同范围识别码 重建一份合同的明细(R1)。

        平均预填、复用既有自动行 id、保留 ``user_edited`` 行(其项目仍被选中时); 取消项目则
        连带其行一起删除。与 DB 现有明细做差异: 结果未覆盖的旧行软删, 其余 upsert。"""
        import json

        from costflow.db import ContractLedgerDAO
        from costflow.services.budget_recognition import recognize_contract_scope
        from costflow.services.contract_ledger_split import rebuild_contract_lines
        from costflow.views.presenter import contract_project_ids

        dao = ContractLedgerDAO(self._costflow_db)
        cur = next((c for c in dao.list_contracts("local") if str(c["id"]) == cid), None)
        if cur is None:
            return
        pids = contract_project_ids(cur)
        scope = str(cur["contract_name"] or "")
        vendor = str(cur["vendor_name"] or "").strip()
        amount = cur["contract_amount"]
        index = getattr(self, "_costflow_cost_codes", None)
        allow_auto = bool(pids and scope.strip() and vendor and amount is not None)
        recognized = (
            recognize_contract_scope(scope, index) if allow_auto and index is not None else []
        )
        codes = [c for c, _ in recognized]
        fallback = pids[0] if pids else ""
        existing = []
        for ln in dao.lines_for(cid):
            try:
                ue = bool(json.loads(ln["raw_json"] or "{}").get("user_edited"))
            except (ValueError, TypeError, AttributeError):
                ue = False
            existing.append(
                {
                    "id": str(ln["id"]),
                    "project_id": str(ln["project_id"] or "") or fallback,
                    "scope_cost_code": str(ln["scope_cost_code"] or ""),
                    "split_amount": ln["split_amount"],
                    "user_edited": ue,
                }
            )
        # 各项目建筑面积(按地址→编码→project_info), 供按面积比例拆分(反馈4 决策①)。
        area_by_project = self._v2_contract_area_by_project(pids)
        specs = rebuild_contract_lines(
            pids,
            codes,
            amount,
            existing,
            area_by_project=area_by_project,
            allow_auto=allow_auto,
        )
        keep_ids = {s.line_id for s in specs if s.line_id}
        for ln in dao.lines_for(cid):
            if str(ln["id"]) not in keep_ids:
                dao.soft_delete_line("local", str(ln["id"]))
        for s in specs:
            dao.upsert_line(
                "local",
                cid,
                line_id=(s.line_id or None),
                scope_cost_code=s.scope_cost_code,
                split_amount=s.split_amount,
                project_id=s.project_id,
                raw_json=json.dumps({"user_edited": s.user_edited}),
            )

    def _v2_save_worker_roster_field(self, row_id: str, col_key: str, old, new) -> None:
        """编辑工人名单单元格（动态成本大改造 II, R2）。

        ``row_id`` = ``worker-{id}``(id 空=尾部「新增工人」行→新建)。改「工种」自动据其重识别
        「工人对应Cost Code」(识别得到才覆盖); 「工人对应Cost Code」手改是单选, 存裸码。
        「识别工人名称」手改(vendors 下拉) → 存 raw_json 覆盖(条11-3, 空=清覆盖回自动归一)。
        「已申请支付金额」只读(流程实时算)。"""
        from costflow.db import WorkerRosterDAO
        from costflow.services.worker_trade_codes import recognize_worker_code

        if self._costflow_db is None:
            self._v2_refresh_grid()
            return
        wid = str(row_id or "").removeprefix("worker-").strip()
        val = "" if new is None else str(new)
        dao = WorkerRosterDAO(self._costflow_db)
        cur = dao.get("local", wid) if wid else None
        name = str(cur["worker_name"] or "") if cur is not None else ""
        trade = str(cur["labor_trade"] or "") if cur is not None else ""
        code = str(cur["scope_cost_code"] or "") if cur is not None else ""

        def _peel(v):
            idx = getattr(self, "_costflow_cost_codes", None)
            ent = idx.get(str(v or "")) if idx is not None else None
            return ent.code if ent is not None else str(v or "").strip()

        recognized_override = None  # None=不动既有覆盖(改名/工种/码不该清掉识别工人名称)
        try:
            if col_key == "wk_name":
                name = val
            elif col_key == "wk_recognized_name":
                recognized_override = val  # 识别工人名称人工覆盖(条11-3); 空字符串=清覆盖回自动
            elif col_key == "wk_trade":
                trade = val
                index = getattr(self, "_costflow_cost_codes", None)
                if trade and index is not None:
                    # 条11-2: 工种对照表优先, 字典模糊兜底; 识别得到才覆盖。
                    c = recognize_worker_code(trade, index)
                    if c:
                        code = c
            elif col_key == "wk_cost_code":
                code = _peel(val)
            else:
                self._v2_refresh_grid()
                return
            if not (name or trade or code or recognized_override):
                self._v2_refresh_grid()
                return
            saved_wid = dao.upsert(
                "local",
                (wid or None),
                worker_name=name,
                labor_trade=trade,
                scope_cost_code=code,
                recognized_name=recognized_override,
            )
            self._v2_enqueue_sync("worker_master", saved_wid, {"org_id": "local", "id": saved_wid})
            _wk_saved_ok = True
        except Exception as e:
            from PyQt6.QtWidgets import QMessageBox

            QMessageBox.warning(self, _ui_t("dlg.conflict.entity.worker_master"), _ui_error_message('ui.edit.worker_roster.save_failed', e, context='editing._v2_save_worker_roster_field'))
            _wk_saved_ok = False
            saved_wid = wid
        # R10: 工人 Cost Code 改动影响科目视角 R4 归位 → 重算刷新所有视角。
        self._v2_recalc_and_refresh()
        # ★Bug1 修改记录补漏(owner 2026-06-24): 工人名单字段编辑进「修改记录」。工人名单是全局主数据,
        # project_id 留空; entity_key 用 saved_wid(新建行也带 id)。
        if _wk_saved_ok:
            self._v2_log_field_edit(
                entity_type="worker",
                entity_key=str(saved_wid or wid or ""),
                field_key=col_key,
                old_value=old,
                new_value=new,
                project_id="",
                project_name=name,
            )

    def _v2_save_off_process_field(self, row_id: str, col_key: str, old, new) -> None:
        """编辑无流程成本单元格(``row_id`` = ``offproc-{id}``, id 空=尾部「新增」行→新建)。

        项目/Cost Code/收款单位是下拉单选 → 解析回 id(项目/供应商)或裸码(Cost Code)随名一起存;
        支付时间校验 8 位 YYYYMMDD(不合格弹窗拒绝, 还原)。保存=三件一起: 写 DAO + 入同步队列 + 记审计。
        改动后重算刷新 → 科目/供应商/费用类别/付款/工人 即时跟随(删除/改否同理由刷新自愈)。"""
        from PyQt6.QtWidgets import QMessageBox

        from costflow.services.business_api_read_models import business_api_read_models_enabled
        from costflow.services.off_process_cost import normalised_in_dynamic
        from costflow.services.payment_timeline import parse_payment_date

        if self._costflow_db is None:
            self._v2_refresh_grid()
            return
        oid = str(row_id or "").removeprefix("offproc-").strip()
        val = "" if new is None else str(new).strip()
        if not business_api_read_models_enabled(self._costflow_db):
            QMessageBox.warning(
                self,
                _ui_t("grid.group.off_process_band"),
                _ui_t("ui.controller.editing.v2_save_off_process_field.message"),
            )
            self._v2_refresh_grid()
            return
        from costflow.services.business_api_master_mutations import (
            BusinessApiOffProcessCostMutationAdapter,
        )

        adapter = BusinessApiOffProcessCostMutationAdapter(
            self._costflow_db,
            getattr(self, "_costflow_cloud", None),
        )
        cur = adapter.current_row(oid) if oid else None

        def _f(key, default=""):
            return str(cur.get(key) or "") if cur is not None else default

        fields = {
            "project_id": _f("project_id"),
            "project_name": _f("project_name"),
            "cost_code": _f("cost_code"),
            "amount": _f("amount"),
            "cost_item": _f("cost_item"),
            "cost_desc": _f("cost_desc"),
            "vendor_id": _f("vendor_id"),
            "payee": _f("payee"),
            "pay_date": _f("pay_date"),
            "include_in_dynamic": _f("include_in_dynamic") or "是",
        }
        try:
            if col_key == "op_project":
                fields["project_name"] = val
                resolver = self._v2_project_resolver()
                res = resolver.resolve_token(val) if (resolver and val) else None
                fields["project_id"] = getattr(res, "project_id", "") if res else ""
                if res and getattr(res, "project_name", ""):
                    fields["project_name"] = res.project_name
            elif col_key == "op_cost_code":
                idx = getattr(self, "_costflow_cost_codes", None)
                ent = idx.get(val) if (idx is not None and val) else None
                fields["cost_code"] = ent.code if ent is not None else val
            elif col_key == "op_payee":
                fields["payee"] = val
                vres = self._v2_vendor_resolver()
                r = vres.resolve_one(val) if (vres and val) else None
                fields["vendor_id"] = getattr(r, "vendor_id", "") if r else ""
                if r and getattr(r, "vendor_name", ""):
                    fields["payee"] = r.vendor_name
            elif col_key == "op_amount":
                fields["amount"] = val
            elif col_key == "op_cost_item":
                fields["cost_item"] = val
            elif col_key == "op_cost_desc":
                fields["cost_desc"] = val
            elif col_key == "op_pay_date":
                if val and parse_payment_date(val) is None:
                    QMessageBox.warning(
                        self,
                        _ui_t("grid.group.off_process_band"),
                        _ui_t("ui.chrome.payment_date_must_be_8_digits_yyyymmdd_e_g_20241015_the_payment_view_groups_data_by_month_based_on_this"),
                    )
                    self._v2_refresh_grid()  # 还原非法输入
                    return
                fields["pay_date"] = val
            elif col_key == "op_include_dynamic":
                fields["include_in_dynamic"] = normalised_in_dynamic(val)
            else:
                self._v2_refresh_grid()
                return
            # 新建(空 id)且整行仍空 → 不创建空记录。
            if not oid and not any(
                fields[k]
                for k in (
                    "project_name",
                    "cost_code",
                    "amount",
                    "cost_item",
                    "cost_desc",
                    "payee",
                    "pay_date",
                )
            ):
                self._v2_refresh_grid()
                return
            adapter.save_row(
                row_id=oid,
                fields=fields,
                source_window="off_process_cost",
            )
            self._v2_recalc_and_refresh()
            return
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, _ui_t("grid.group.off_process_band"), _ui_error_message('ui.edit.off_process_cost.save_failed', e, context='editing._v2_save_off_process_field'))
            self._v2_refresh_grid()
            return
        # 改动影响成本事实 → 重算刷新所有视角；费用类别只跟随预算/已发生。
        self._v2_recalc_and_refresh()

    def _v2_contract_options_for_project(self, project_id):
        """归属合同下拉(bug5): 当前项目台账合同 → ``[(label, contract_id)]``。

        ``label`` = 「拆分项目名称 ｜ 合同范围 ｜ 供应商 ｜ 合同金额」, 便于挑选。仅含**本项目**的
        合同(合同头项目集 contract_project_ids 命中本项目, 或任一明细行 project_id 命中本项目)。
        provider 取 label 列、save 用同一函数把 label 映回 contract_id —— 同源保证可逆且唯一。"""
        out: list = []
        db = getattr(self, "_costflow_db", None)
        pid = str(project_id or "").strip()
        if db is None or not pid:
            return out
        try:
            from costflow.db import ContractLedgerDAO
            from costflow.views.presenter import contract_project_ids

            dao = ContractLedgerDAO(db)
            resolver = (
                self._v2_project_resolver() if hasattr(self, "_v2_project_resolver") else None
            )

            def _to_id(tok):
                t = str(tok or "").strip()
                if not t or resolver is None:
                    return t
                try:
                    return str(getattr(resolver.resolve_token(t), "project_id", "") or "") or t
                except Exception:
                    return t

            def _to_name(tok):
                t = str(tok or "").strip()
                if not t or resolver is None:
                    return t
                try:
                    return str(getattr(resolver.resolve_token(t), "project_name", "") or "") or t
                except Exception:
                    return t

            proj_name = _to_name(pid)
            for c in dao.list_contracts("local"):
                cids = {_to_id(p) for p in contract_project_ids(c)}
                hit = pid in cids
                if not hit:
                    for ln in dao.lines_for(str(c["id"])):
                        if _to_id(ln["project_id"]) == pid:
                            hit = True
                            break
                if not hit:
                    continue
                scope = str(c["contract_name"] or "").strip()
                vendor = str(c["vendor_name"] or "").strip()
                amt = c["contract_amount"]
                amt_s = f"${float(amt):,.2f}" if amt is not None else ""
                parts = [p for p in (proj_name, scope, vendor, amt_s) if p]
                label = " ｜ ".join(parts) or scope or str(c["id"])
                out.append((label, str(c["id"])))
        except Exception as e:  # noqa: BLE001 — 取数失败不应崩下拉
            print(f"_v2_contract_options_for_project warning: {e}")
        return out

    def _v2_row_project_id(self, row_id) -> str:
        """取「归属合同」所在拆分行的项目编码: 识别项目 id 优先, 回退项目名解析。"""
        eng = getattr(self, "_costflow_split_engine", None)
        sr = (
            eng.all_rows.get(str(row_id))
            if (eng is not None and hasattr(eng, "all_rows"))
            else None
        )
        if sr is None:
            return ""
        pid = str(getattr(sr, "recognized_project_id", "") or "").strip()
        if pid:
            return pid
        name = str(getattr(sr, "project_name", "") or "").strip()
        if name and hasattr(self, "_v2_project_resolver"):
            try:
                res = self._v2_project_resolver().resolve_token(name)
                return str(getattr(res, "project_id", "") or "")
            except Exception:
                return ""
        return ""

    def _v2_save_attributed_contract(self, row_id, value) -> None:
        """人工指定/清除某条流程的「归属合同」（动态成本大改造 M5 + bug2/bug5 改造）。

        - 选中下拉某合同(bug5 富标签「拆分项目 ｜ 合同范围 ｜ 供应商 ｜ 金额」) → 用同源函数解析回
          contract id, 写 ``cloud_contract_row_overrides``(覆盖优先、抗重算)。
        - 清空(Delete / 清空选项 → value 空) → **强制空覆盖** ``[]``: 该行明确**无**归属合同,
          软件**不再自动识别填回**(bug2: 用户能删掉软件的错误归属识别; 旧版 clear=恢复自动→删了又冒出来)。
        下次刷新匹配引擎读覆盖即生效(空列表→强制空, 见 services.contract_matching)。"""
        if self._costflow_db is None:
            self._v2_refresh_grid()
            return
        name = str(value or "").strip()
        from costflow.services.business_api_read_models import business_api_read_models_enabled

        if business_api_read_models_enabled(self._costflow_db):
            try:
                from costflow.db import ContractLedgerDAO
                from costflow.services.business_api_master_mutations import (
                    BusinessApiContractRowOverrideMutationAdapter,
                )

                project_uid = str(self._v2_row_project_id(row_id) or "").strip()
                contract_ids: list[str] = []
                if name:
                    cid = next(
                        (
                            c
                            for label, c in self._v2_contract_options_for_project(project_uid)
                            if label == name
                        ),
                        "",
                    )
                    if not cid:
                        cid = next(
                            (
                                str(c["id"])
                                for c in ContractLedgerDAO(self._costflow_db).list_contracts(
                                    "local"
                                )
                                if str(c["contract_name"] or "").strip() == name
                            ),
                            "",
                        )
                    if cid:
                        contract_ids = [str(cid)]
                BusinessApiContractRowOverrideMutationAdapter(
                    self._costflow_db,
                    getattr(self, "_costflow_cloud", None),
                ).save_override(
                    row_id=str(row_id),
                    project_uid=project_uid,
                    contract_ids=contract_ids,
                    source_window="flow",
                )
            except Exception as e:
                QMessageBox.warning(self, _ui_t("column.attributed_contract"), _ui_error_message('ui.edit.attributed_contract.save_failed', e, context='editing._v2_save_attributed_contract'))
                self._v2_refresh_grid()
                return
            self._v2_refresh_grid()
            return

        from costflow.db import ContractLedgerDAO, ContractRowOverrideDAO

        # ★Bug1 修改记录补漏(owner 2026-06-24): 抓旧值(已有归属合同的可读 label) → 审计可读。
        _old_label = ""
        try:
            import json as _json

            _r = self._costflow_db.fetchone(
                "SELECT contract_ids_json FROM cloud_contract_row_overrides "
                "WHERE org_id='local' AND row_id=? AND COALESCE(is_deleted,0)=0",
                (str(row_id),),
            )
            _ids = _json.loads(_r["contract_ids_json"] or "[]") if _r is not None else []
            if _ids:
                _c = next(
                    (
                        c
                        for c in ContractLedgerDAO(self._costflow_db).list_contracts("local")
                        if str(c["id"]) == str(_ids[0])
                    ),
                    None,
                )
                if _c is not None:
                    _old_label = str(_c["contract_name"] or "") or str(_c["id"])
        except Exception:
            _old_label = ""
        ov = ContractRowOverrideDAO(self._costflow_db)
        _saved_ok = False
        try:
            if not name:
                ov.set("local", str(row_id), [])  # bug2: 强制空(而非 clear=恢复自动)
            else:
                pid = self._v2_row_project_id(row_id)
                cid = next(
                    (c for label, c in self._v2_contract_options_for_project(pid) if label == name),
                    "",
                )
                if not cid:
                    # 兜底: 旧口径按合同范围(contract_name)精确匹配(兼容历史/非富标签值)。
                    cid = next(
                        (
                            str(c["id"])
                            for c in ContractLedgerDAO(self._costflow_db).list_contracts("local")
                            if str(c["contract_name"] or "").strip() == name
                        ),
                        "",
                    )
                ov.set("local", str(row_id), [cid] if cid else [])
            _saved_ok = True
        except Exception as e:
            print(f"_v2_save_attributed_contract warning: {e}")
        self._v2_enqueue_sync(  # 全量上云: 合同人工归属覆盖镜像同步(增改/清空[软删]都同步)
            "contract_row_override", str(row_id), {"org_id": "local", "row_id": str(row_id)}
        )
        self._v2_refresh_grid()
        # ★Bug1 修改记录补漏(owner 2026-06-24): 「归属合同」覆盖进「修改记录」, entity_type='cell',
        # field 用可读名「归属合同」; 项目上下文按所在拆分行解析(全局合同也能见)。
        if _saved_ok:
            try:
                _rec_id = (
                    self._v2_row_id_to_record_id(str(row_id))
                    if hasattr(self, "_v2_row_id_to_record_id")
                    else -1
                )
            except Exception:
                _rec_id = -1
            _proj_id = ""
            _proj_name = ""
            try:
                _proj_id = self._v2_row_project_id(row_id) or ""
                _eng = getattr(self, "_costflow_split_engine", None)
                if _eng is not None:
                    _r = getattr(_eng, "all_rows", {}).get(str(row_id))
                    if _r is not None:
                        _proj_name = str(
                            getattr(_r, "recognized_project_name", "")
                            or getattr(_r, "project_name", "")
                            or ""
                        )
            except Exception:
                pass
            self._v2_log_field_edit(
                entity_type="cell",
                entity_key=str(_rec_id) if _rec_id and int(_rec_id) >= 0 else str(row_id),
                field_key="归属合同",
                old_value=_old_label,
                new_value=name,
                project_id=_proj_id,
                project_name=_proj_name,
            )

    def _v2_set_include_in_dynamic(self, record_id: int, value) -> None:
        """用户改某流程「是否计入动态」: 存 cell_state(受保护) + 同步内存 + 失效成本汇总缓存 + 刷新所有视图。

        owner 2026-06-07: 三个流程级视角(流程/科目/合约)联动, 成本汇总/供应商视角合计同步重算。
        """
        if self._costflow_db is None or record_id < 0:
            return
        flag = "是" if str(value or "").strip() == "是" else "否"
        # ★Bug1 修改记录补漏(owner 2026-06-24): 编辑前抓旧值(cell_state 直查, DAO 无 get) 让审计可读。
        _old_flag = ""
        try:
            _row = self._costflow_db.fetchone(
                "SELECT value FROM cell_state WHERE record_id=? AND column=?",
                (record_id, "include_in_dynamic"),
            )
            if _row is not None:
                _old_flag = str(_row["value"] or "")
        except Exception:
            _old_flag = ""
        try:
            from costflow.db import CellStateDAO
            from costflow.dynamic_cost import INCLUDE_IN_DYNAMIC_COL

            CellStateDAO(self._costflow_db).upsert(
                record_id, INCLUDE_IN_DYNAMIC_COL, flag, source="user"
            )
        except Exception as e:
            QMessageBox.warning(self, _ui_t("column.include_in_dynamic"), _ui_error_message('ui.edit.include_in_dynamic.save_failed', e, context='editing._v2_set_include_in_dynamic'))
            return
        # 内存记录同步, 让流程/科目/合约三视角立即一致。
        rec = self._record_by_id(record_id) if hasattr(self, "_record_by_id") else None
        if rec is not None:
            from costflow.dynamic_cost import INCLUDE_IN_DYNAMIC_COL

            d = getattr(rec, "derived", None)
            if not isinstance(d, dict):
                d = {}
                rec.derived = d
            d[INCLUDE_IN_DYNAMIC_COL] = flag
        # cell_state 改了「计入动态」→ 影响金额。提升 data_gen + 清派生输入缓存(否则切视角用旧 gen
        # 缓存的预算/合同/手改单元格 → 滞后)。C1 防滞后铁律。
        self._v2_bump_data_gen()
        try:
            from costflow.services.cache_coordinator import CacheCoordinator

            CacheCoordinator(self._costflow_db).invalidate("cost_summary")
        except Exception as e:  # pragma: no cover - defensive
            print(f"include_in_dynamic cache invalidate warning: {e}")
        self._v2_refresh_all_views()
        # ★Bug1 修改记录补漏(owner 2026-06-24): 「是否计入动态」勾选进「修改记录」, 与流水其它 cell
        # 编辑同 entity_type='cell', field_key 用可读名「计入动态」便于看记录就懂。
        _proj_id = ""
        _proj_name = ""
        if rec is not None:
            _proj_id = str(
                getattr(rec, "recognized_project_id", "")
                or getattr(rec, "sw_project_addr", "")
                or ""
            )
            _proj_name = str(
                getattr(rec, "recognized_project_name", "")
                or getattr(rec, "project_name", "")
                or ""
            )
        self._v2_log_field_edit(
            entity_type="cell",
            entity_key=str(record_id),
            field_key="计入动态",
            old_value=_old_flag,
            new_value=flag,
            project_id=_proj_id,
            project_name=_proj_name,
        )

    def _v2_save_cost_summary_field(self, row_id: str, col_key: str, value) -> None:
        # Pending amounts belong to L1 cost-code rows.  Cost summary is a
        # formula projection and cannot persist a project-level amount override.
        if str(col_key) == "summary_pending_cost":
            return
        if self._costflow_db is None:
            return
        row = self._v2_grid_row_by_id(row_id) if hasattr(self, "_v2_grid_row_by_id") else None
        project_id = ""
        if row is not None:
            project_id = str(
                row.raw_cells.get("project_id") or row.raw_cells.get("summary_project_id") or ""
            )
        if not project_id and str(row_id or "").startswith("summary-"):
            project_id = str(row_id)[len("summary-") :]
        if not project_id or project_id.startswith("unconfirmed"):
            return
        try:
            from costflow.services.permission_contract import ACTION_EDIT_BUSINESS

            decision = self._v2_permission_decision(
                ACTION_EDIT_BUSINESS,
                scope={"project_id": project_id},
            )
            if not decision.allowed:
                QMessageBox.warning(self, _ui_t("grid.group.summary_cost_band"), _ui_permission_detail(decision.reason, context='editing._v2_save_cost_summary_field'))
                return
        except Exception as e:
            QMessageBox.warning(self, _ui_t("grid.group.summary_cost_band"), _ui_error_message('ui.edit.permission.check_failed', e, context='editing._v2_save_cost_summary_field'))
            return
        profile_field_by_col = {
            "summary_project_type": "project_type",
            "summary_cost_owner": "cost_owner",
            "summary_latest_progress": "latest_progress",
            "summary_area_type": "area_type",
        }
        saved = False
        try:
            from costflow.services.business_api_master_mutations import (
                BusinessApiCustomCellMutationAdapter,
                BusinessApiProjectCostOverrideMutationAdapter,
                BusinessApiProjectProfileMutationAdapter,
            )
            from costflow.services.business_api_read_models import (
                business_api_read_models_enabled,
            )
            from costflow.services.project_views import ProjectProfileService

            business_api_mode = business_api_read_models_enabled(self._costflow_db)
            if str(col_key).startswith("custom_"):
                row_key = project_id
                if row is not None:
                    row_key = str(row.raw_cells.get("row_key") or project_id)
                if business_api_mode:
                    BusinessApiCustomCellMutationAdapter(
                        self._costflow_db,
                        getattr(self, "_costflow_cloud", None),
                    ).save_value(
                        view_key="cost_summary",
                        row_key=row_key,
                        column_key=str(col_key),
                        value=value,
                        project_uid=project_id,
                        source_window="cost_summary",
                    )
                else:
                    import time

                    now = str(time.time())
                    self._costflow_db.execute(
                        """
                        INSERT INTO cloud_custom_cell_values(
                            org_id, view_key, row_key, column_key, value, created_at, updated_at
                        ) VALUES('local', 'cost_summary', ?, ?, ?, ?, ?)
                        ON CONFLICT(org_id, view_key, row_key, column_key) DO UPDATE SET
                            value=excluded.value,
                            updated_at=excluded.updated_at,
                            revision=cloud_custom_cell_values.revision+1,
                            is_deleted=0,
                            deleted_at=NULL
                        """,
                        (row_key, col_key, str(value or ""), now, now),
                    )
                saved = True
            else:
                service = None if business_api_mode else ProjectProfileService(self._costflow_db)
                if col_key in profile_field_by_col:
                    if business_api_mode:
                        BusinessApiProjectProfileMutationAdapter(
                            self._costflow_db,
                            getattr(self, "_costflow_cloud", None),
                        ).update_field(
                            project_uid=project_id,
                            field_key=profile_field_by_col[col_key],
                            value=value,
                            source_window="cost_summary",
                        )
                    else:
                        service.update_field(
                            project_id,
                            profile_field_by_col[col_key],
                            value,
                            user_id=self._current_user_id(),
                            source_window="cost_summary",
                        )
                    saved = True
                elif col_key == "summary_pending_cost_note":
                    if business_api_mode:
                        BusinessApiProjectCostOverrideMutationAdapter(
                            self._costflow_db,
                            getattr(self, "_costflow_cloud", None),
                        ).set_pending_cost_note(
                            project_uid=project_id,
                            note=str(value or ""),
                            source_window="cost_summary",
                        )
                    else:
                        service.set_pending_cost_note(
                            project_id, str(value or ""), user_id=self._current_user_id()
                        )
                    saved = True
        except Exception as e:
            QMessageBox.warning(self, _ui_t("grid.group.summary_cost_band"), _ui_error_message('ui.edit.cost_summary.save_failed', e, context='editing._v2_save_cost_summary_field'))
            return
        # ★审计 A1(2026-06-21): 成功落库后必须失效成本汇总缓存——否则 _revision_memo 记旧版 + 持久
        # presenter_cache 留旧值 → 改「待发生成本」/项目类型/面积类型后界面仍显示旧值(连锁派生列全旧)。
        # 与 include_in_dynamic / 字典 reload 两处既有做法一致。
        if saved:
            try:
                from costflow.services.cache_coordinator import CacheCoordinator

                CacheCoordinator(self._costflow_db).invalidate("cost_summary")
            except Exception as e:  # pragma: no cover - defensive
                print(f"cost_summary cache invalidate warning: {e}")

    def _v2_record_has_manual_split_tree(self, record_id) -> bool:
        """Return whether an active manual split row freezes this record's tree.

        Check both the live engine and persisted cache.  The latter matters when
        a recovery snapshot has not hydrated every record into the current view:
        changing the flow total must still leave its authoritative manual tree
        byte-for-byte alone.
        """
        try:
            rid = int(record_id)
        except (TypeError, ValueError):
            return False
        engine = getattr(self, "_costflow_split_engine", None)
        if engine is not None and any(
            bool(getattr(row, "is_user_modified", False))
            for row in (getattr(engine, "rows_by_record", {}) or {}).get(rid, ())
        ):
            return True
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return False
        try:
            return (
                db.fetchone_ro(
                    "SELECT 1 FROM split_rows WHERE record_id=? "
                    "AND is_user_modified=1 AND COALESCE(is_deleted,0)=0 LIMIT 1",
                    (rid,),
                )
                is not None
            )
        except Exception as e:
            print(f"manual split tree lookup failed for record {rid}: {e}")
            # Fail closed: an uncertain cache state must never authorize a
            # destructive automatic replacement of a potentially manual tree.
            return True

    def _v2_write_cell(self, record_id, col_key, value, row_id=None, old_value=None):
        """Persist a single cell value and refresh the affected row.

        Called from ``CellEditCommand.redo()`` / ``undo()``. Only persists
        through ``CellStateDAO`` when the column is one of the costflow schema
        keys; otherwise the value lives only in the in-memory grid (e.g.
        contract_name will move to a dedicated table in Batch C).
        """
        from costflow.schema import EDITABLE_KEYS

        # ② 管理员放开的额外数据列（schema 名）。走与 EDITABLE_KEYS 相同的持久化分支
        # （CellStateDAO override + 标记 user-modified；amount 仅在没有人工拆分树时触发重算）。
        # 不直接改 schema.EDITABLE_KEYS，避免波及 local_save 等其它消费方。
        admin_data_schema_keys = {"amount"}

        rec = self._record_by_id(record_id)
        if rec is None:
            return
        from costflow.views.grid_columns import SOURCE_AUTHORITY_READONLY_GRID_KEYS

        # 页面列配置是第一道闸，此处是不可绕过的业务闸。过期快照、
        # undo command 或直接调用 controller 也不得改写原始流程事实。
        if str(col_key or "") in SOURCE_AUTHORITY_READONLY_GRID_KEYS:
            print(f"ignored source-authority grid write: {col_key}")
            return
        split_col_to_engine = {
            "split_amount": "split_amount",
        }
        # 管理员放开的「流程金额」列映射到唯一允许的 source override。
        col_key_to_schema = {
            "split_amount": "sw_split_amount",
            "flow_amount": "amount",
        }
        schema_key = col_key_to_schema.get(col_key, col_key)
        if schema_key in admin_data_schema_keys:
            admin_check = getattr(self, "_v2_is_admin_user", None)
            try:
                is_admin = callable(admin_check) and bool(admin_check())
            except Exception:
                is_admin = False
            if not is_admin:
                # The model flag is presentation only. Re-check at the write
                # boundary so a stale role, undo command, or direct callback
                # cannot persist the administrator-only amount override.
                print(f"ignored administrator-only grid write: {col_key}")
                refresh = getattr(self, "_v2_refresh_grid", None)
                if callable(refresh):
                    refresh()
                return
        self._v2_cost_summary_cache = None
        self._v2_silent_undo = True
        try:
            eng = getattr(self, "_costflow_split_engine", None)
            if col_key == "recognized_vendor_name":
                # ② 识别供应商名称人工确认/修改(per-flow): 解析标准供应商→冻结+刷新所有窗口。
                original_value = str(
                    (getattr(rec, "derived", None) or {}).get("recognized_vendor_name") or ""
                )
                self._v2_set_recognized_vendor(rec, value)
                self._v2_log_adjustment(
                    record_id=record_id,
                    row_id=row_id or str(record_id),
                    column_key=col_key,
                    original_value=original_value,
                    old_value=old_value,
                    new_value=value,
                )
            elif (
                eng is not None
                and row_id in getattr(eng, "all_rows", {})
                and col_key == "recognized_project_name"
            ):
                # 方案甲: 识别项目名称编辑 → apply_recognized_projects 统一分派(L0/L1 多选重构,
                # L2 单选改本分支项目, L3 no-op)。结构会变 → 全量替换持久化(绕开安全阀残留)。
                try:
                    target = eng.all_rows.get(row_id)
                    original_value = getattr(target, "recognized_project_name", "") or ""
                    eng.apply_recognized_projects(row_id, str(value).split("|"), record=rec)
                    self._v2_replace_record_rows([record_id])
                    self._v2_log_adjustment(
                        record_id=record_id,
                        row_id=row_id,
                        column_key=col_key,
                        original_value=original_value,
                        old_value=old_value,
                        new_value=value,
                        action="recognized_restructure",
                    )
                except Exception as e:
                    print(f"recognized project write failed for {row_id}/{col_key}: {e}")
            elif (
                eng is not None
                and row_id in getattr(eng, "all_rows", {})
                and col_key == "recognized_cost_code"
            ):
                # 动态成本大改造 M1b: 识别Cost Code 编辑 → apply_recognized_cost_codes
                # (单选只重贴识别码不动 raw; 多选按码拆行+盖章 user)。结构可能变 → 全量替换。
                try:
                    target = eng.all_rows.get(row_id)
                    original_value = str(getattr(target, "recognized_cost_code", "") or "")
                    eng.apply_recognized_cost_codes(row_id, str(value).split("|"), record=rec)
                    self._v2_replace_record_rows([record_id])
                    self._v2_log_adjustment(
                        record_id=record_id,
                        row_id=row_id,
                        column_key=col_key,
                        original_value=original_value,
                        old_value=old_value,
                        new_value=value,
                        action="recognized_cost_code_restructure",
                    )
                except Exception as e:
                    print(f"recognized cost code write failed for {row_id}/{col_key}: {e}")
            elif (
                eng is not None
                and row_id in getattr(eng, "all_rows", {})
                and col_key in split_col_to_engine
            ):
                try:
                    split_row = eng.all_rows.get(row_id)
                    original_value = self._v2_split_cell_value(split_row, col_key)
                    propagations = eng.on_cell_changed(
                        row_id,
                        split_col_to_engine[col_key],
                        "" if old_value is None else str(old_value),
                        value,
                    )
                    self._v2_persist_split_records([record_id])
                    self._v2_log_adjustment(
                        record_id=record_id,
                        row_id=row_id,
                        column_key=col_key,
                        original_value=original_value,
                        old_value=old_value,
                        new_value=value,
                    )
                    for p in propagations or []:
                        if getattr(p, "op", "") == "warn" and getattr(p, "message", ""):
                            message_key = str(getattr(p, "message_key", "") or "")
                            params = getattr(p, "message_params", {})
                            message = (
                                _ui_t(message_key).format(
                                    **(params if isinstance(params, dict) else {})
                                )
                                if message_key and _ui_translator().has(message_key)
                                else _ui_t("ui.edit.split.warning")
                            )
                            QMessageBox.warning(
                                self,
                                _ui_t("ui.chrome.split_row_adjustment"),
                                message,
                            )
                except Exception as e:
                    print(f"split row write failed for {row_id}/{col_key}: {e}")
            elif schema_key in EDITABLE_KEYS or schema_key in admin_data_schema_keys:
                original_value = (
                    rec.raw_get(schema_key) if hasattr(rec, "raw_get") else rec.get(schema_key)
                )
                # Update the in-memory Record and persist the override.
                rec.effective[schema_key] = value
                try:
                    from costflow.db import CellStateDAO

                    CellStateDAO(self._costflow_db).upsert(
                        record_id, schema_key, value, source="user"
                    )
                except Exception as e:
                    print(f"CellStateDAO.upsert failed for {schema_key}: {e}")
                # Mirror to the legacy dict so downloads / legacy table reflect
                # the edit too.
                self._mirror_record_to_legacy(rec)
                # The administrator amount exception changes the effective
                # amount used by automatic split calculation.  Any active
                # user-modified row freezes the whole split tree: only the flow
                # total override changes in that case.
                if (
                    schema_key == "amount"
                    and self._costflow_split_engine is not None
                    and not self._v2_record_has_manual_split_tree(record_id)
                ):
                    try:
                        self._costflow_split_engine.auto_split(rec)
                        if self._costflow_split_cache is not None:
                            excel_path = getattr(self, "_costflow_excel_path", None) or getattr(
                                self, "excel_path", ""
                            )
                            if excel_path:
                                self._costflow_split_cache.update_for_records(
                                    excel_path, self._costflow_split_engine, [record_id]
                                )
                    except Exception as e:
                        print(f"auto_split/cache refresh failed: {e}")
                self._v2_log_adjustment(
                    record_id=record_id,
                    row_id=row_id or str(record_id),
                    column_key=col_key,
                    original_value=original_value,
                    old_value=old_value,
                    new_value=value,
                )
            elif schema_key in {
                "desc_cost_code",
                "desc_project_addr",
                "desc_reason",
                "desc_details",
                "flow_split_amount",
                "flow_type",
                "request_no",
                "status",
                "payer",
                "payee",
                "has_attachment",
                "url",
                "attachment_count",
                "d_door_numbers",
                "fg_door_numbers",
                "split_row_type",
                "split_basis",
            }:
                print(f"ignored read-only grid write: {col_key} -> {schema_key}")
            # 项目 8.5: contract_planned 编辑回写到 ContractEngine。
            elif col_key == "contract_planned":
                self._v2_save_contract_planned(record_id, value)
                self._v2_log_adjustment(
                    record_id=record_id,
                    row_id=row_id or str(record_id),
                    column_key=col_key,
                    original_value="" if old_value is None else old_value,
                    old_value=old_value,
                    new_value=value,
                )
            elif col_key in {"contract_planned_no", "contract_planned_name"}:
                self._v2_save_contract_planned_text(record_id, col_key, value, row_id=row_id)
                self._v2_log_adjustment(
                    record_id=record_id,
                    row_id=row_id or str(record_id),
                    column_key=col_key,
                    original_value="" if old_value is None else old_value,
                    old_value=old_value,
                    new_value=value,
                )
            elif col_key == "contract_name":
                self._v2_save_contract_name(record_id, value, row_id=row_id)
                self._v2_log_adjustment(
                    record_id=record_id,
                    row_id=row_id or str(record_id),
                    column_key=col_key,
                    original_value="" if old_value is None else old_value,
                    old_value=old_value,
                    new_value=value,
                )
            elif col_key == "contract_amount":
                self._v2_save_contract_amount(record_id, value, row_id=row_id)
                self._v2_log_adjustment(
                    record_id=record_id,
                    row_id=row_id or str(record_id),
                    column_key=col_key,
                    original_value="" if old_value is None else old_value,
                    old_value=old_value,
                    new_value=value,
                )
            elif col_key in {"contract_split_subject", "contract_split_amount"}:
                self._v2_save_contract_split(record_id, col_key, value, row_id=row_id)
                self._v2_log_adjustment(
                    record_id=record_id,
                    row_id=row_id or str(record_id),
                    column_key=col_key,
                    original_value="" if old_value is None else old_value,
                    old_value=old_value,
                    new_value=value,
                )
            elif col_key in {"contract_kind", "contract_standalone"}:
                self._v2_save_contract_flags(record_id, col_key, value, row_id=row_id)
                self._v2_log_adjustment(
                    record_id=record_id,
                    row_id=row_id or str(record_id),
                    column_key=col_key,
                    original_value="" if old_value is None else old_value,
                    old_value=old_value,
                    new_value=value,
                )
            # Always refresh the grid so the displayed cell value matches.
            # ① 编辑联动地基：刷新主网格 + 所有已打开子窗口（单一数据源、所见即所得）。
            self._v2_mark_db_dirty(refresh_inputs=True, contracts=True)
            self._v2_refresh_all_views()
        finally:
            self._v2_silent_undo = False

    def _v2_set_recognized_vendor(self, rec, value) -> None:
        """② 人工确认/修改一条流程的识别供应商名称(per-flow)。

        解析到标准供应商 → 冻结 recognized_vendor_id/name (state=user); 解析不到 → 存字面名
        (id 空, state=user); 写回 Record.derived + flow_transactions, 供所有视角(含供应商视角
        统计)使用。供应商识别是 per-flow 的,改一处该流程所有叶子行随刷新统一显示。
        """
        name = clean_text(value)
        vid, vname, state = "", name, "user"
        if name:
            resolver = self._v2_vendor_resolver()
            if resolver is not None:
                try:
                    res = resolver.resolve(name)
                    if getattr(res, "vendor_id", "") and getattr(res, "vendor_name", ""):
                        vid, vname = res.vendor_id, res.vendor_name
                except Exception as e:
                    print(f"_v2_set_recognized_vendor resolve warning: {e}")
        derived = getattr(rec, "derived", None)
        if derived is None:
            derived = {}
            rec.derived = derived
        derived["recognized_vendor_id"] = vid
        derived["recognized_vendor_name"] = vname
        derived["recognized_vendor_state"] = state
        try:
            from costflow.db import FlowTransactionDAO

            rk = getattr(rec, "record_key", "") or ""
            if rk and self._costflow_db is not None:
                FlowTransactionDAO(self._costflow_db).update_vendor_recognition(
                    rk, vendor_id=vid, vendor_name=vname, state=state, method="manual", score=1.0
                )
        except Exception as e:
            print(f"_v2_set_recognized_vendor persist warning: {e}")
        # 全量上云 Part3-A: 识别供应商名称是 per-flow 识别(record 级), 存在 flow_transactions 的识别列里,
        # 而那些列不上云(源数据只同步原始列, 识别本地重算)。把**手动改的**识别供应商额外写进 cell_state
        # (record_id, recognized_vendor_id/name) —— cell_state 走车道A同步且 source='user' 即 is_user_modified=1。
        # loader 加载时若有该覆盖则盖过自动识别(见 loader.py)。已解析好 id+name, 别机直接套用无需重解析。
        try:
            from costflow.db import CellStateDAO

            record_id = int(getattr(rec, "record_id", -1) or -1)
            if record_id > 0 and self._costflow_db is not None:
                dao = CellStateDAO(self._costflow_db)
                dao.upsert(record_id, "recognized_vendor_id", vid)
                dao.upsert(record_id, "recognized_vendor_name", vname)
        except Exception as e:
            self._v2_log_sync_warning("_v2_set_recognized_vendor cell_state", e)

    def _v2_open_current_project_split_parents(self) -> None:
        """Open a live editable window for split parent rows in current filters."""
        if self._v2_dyn_grid is None:
            return
        engine = getattr(self, "_costflow_split_engine", None)
        cost_codes = getattr(self, "_costflow_cost_codes", None)
        if engine is None or cost_codes is None:
            return
        if self._v2_filtered_ids is None:
            records = list(getattr(self, "_costflow_records", []) or [])
        else:
            ids = set(self._v2_filtered_ids)
            records = [r for r in self._costflow_records if r.record_id in ids]
        if not records:
            QMessageBox.information(
                self,
                _ui_t("ui.chrome.split_page"),
                _ui_t("ui.chrome.no_data_to_display_under_current_filter"),
            )
            return
        self._v2_ensure_splits_for_records(records)

        allowed = set()
        for rec in records:
            rows = engine.rows_by_record.get(rec.record_id, [])
            child_parent_ids = {r.parent_row_id for r in rows if getattr(r, "parent_row_id", None)}
            if not child_parent_ids:
                continue
            frontier = list(child_parent_ids)
            allowed.update(child_parent_ids)
            while frontier:
                parent_id = frontier.pop()
                for r in rows:
                    if r.parent_row_id == parent_id and r.row_id not in allowed:
                        allowed.add(r.row_id)
                        frontier.append(r.row_id)
        if not allowed:
            QMessageBox.information(
                self,
                _ui_t("ui.chrome.split_page"),
                _ui_t("ui.chrome.current_filtered_projects_have_no_split_rows"),
            )
            return

        dlg = QDialog(self)
        dlg.setWindowTitle(_ui_t("ui.chrome.all_split_rows_for_current_project"))
        dlg.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        dlg.resize(1400, 820)
        layout = QVBoxLayout(dlg)
        hint = QLabel(
            _ui_t("ui.controller.editing.v2_open_current_project_split_parents.text")
        )
        hint.setStyleSheet("color:#5f6368;background:#f1f3f4;border-radius:4px;padding:4px 8px;")
        layout.addWidget(hint)
        tools = QHBoxLayout()
        btn_find = QPushButton(_ui_t("ui.controller.editing.v2_open_current_project_split_parents.text_2"), dlg)
        tools.addWidget(btn_find)
        btn_translate = QPushButton(_ui_t("menu.table.translate_cell"), dlg)
        btn_translate.clicked.connect(lambda: self._v2_on_toolbar_action("translate.cell", {}))
        tools.addWidget(btn_translate)
        btn_columns = QPushButton(_ui_t("ui.controller.editing.v2_open_current_project_split_parents.text_4"), dlg)
        btn_columns.clicked.connect(self._v2_open_column_dialog)
        tools.addWidget(btn_columns)
        tools.addStretch()
        layout.addLayout(tools)
        from costflow.views.grid import Grid

        grid = Grid(dropdown_provider=self._dropdown_options, parent=dlg)
        layout.addWidget(grid, 1)
        dlg.grid = grid

        def open_local_search():
            sd = getattr(dlg, "_search_dialog", None)
            if sd is None:
                sd = SearchDialog(dlg, target_grid=grid)
                dlg._search_dialog = sd
            sd.show()
            sd.raise_()
            sd.activateWindow()

        btn_find.clicked.connect(open_local_search)
        QShortcut(QKeySequence("Ctrl+F"), dlg, open_local_search)

        def refresh_rows():
            try:
                from costflow.views.presenter import build_rows

                all_ids = {
                    sr.row_id
                    for rec in records
                    for sr in engine.rows_by_record.get(rec.record_id, [])
                }
                hide_ids = all_ids - allowed
                rows = build_rows(
                    records,
                    engine,
                    cost_codes,
                    view_mode=self._v2_view_mode,
                    contracts_by_row=self._v2_build_contracts_by_row(engine),
                    budgets=self._v2_load_budgets(),
                    hide_split_row_ids=hide_ids,
                    flow_group_by_cost_code=self._v2_flow_group_by_cost_code,
                    user_modified_cells=self._v2_user_modified_cells(),
                    adjustment_logs=self._v2_adjustment_logs(),
                    analysis_overrides=self._v2_analysis_overrides(),
                    metric_mode=getattr(self, "_v2_metric_mode", "unit_price"),
                )
                grid.set_view_mode(self._v2_view_mode, hidden_keys=self._v2_hidden_keys)
                grid.set_rows(rows)
            except Exception as e:
                print(f"split parent dialog refresh warning: {e}")

        def retranslate() -> None:
            dlg.setWindowTitle(_ui_t("ui.chrome.all_split_rows_for_current_project"))
            hint.setText(
                _ui_t("ui.controller.editing.v2_open_current_project_split_parents.text")
            )
            btn_find.setText(
                _ui_t("ui.controller.editing.v2_open_current_project_split_parents.text_2")
            )
            btn_translate.setText(_ui_t("menu.table.translate_cell"))
            btn_columns.setText(
                _ui_t("ui.controller.editing.v2_open_current_project_split_parents.text_4")
            )
            grid.retranslate_headers()
            search_dialog = getattr(dlg, "_search_dialog", None)
            if search_dialog is not None and hasattr(search_dialog, "retranslate"):
                search_dialog.retranslate()

        # ① 编辑联动地基：写回中枢 _v2_write_cell 会广播刷新所有窗口（含本弹窗），
        # 故这里直接接 _v2_on_cell_edited，并注册本弹窗的刷新回调供广播调用。
        dlg._v2_refresh = refresh_rows
        dlg.retranslate = retranslate
        grid.cellEdited.connect(self._v2_on_cell_edited)
        grid.contextRequest.connect(self._v2_grid_context_stub)
        grid.headerMenuRequested.connect(self._v2_show_grid_header_menu)
        grid.rowDoubleClicked.connect(self._v2_on_row_double_clicked)
        refresh_rows()
        retranslate()
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        if not hasattr(self, "_v2_split_parent_dialogs"):
            self._v2_split_parent_dialogs = []
        self._v2_split_parent_dialogs.append(dlg)
        dlg.finished.connect(
            lambda _=None, d=dlg: (
                self._v2_split_parent_dialogs.remove(d)
                if d in self._v2_split_parent_dialogs
                else None
            )
        )
        # 修#11: 弹窗打开期间编辑只写库不重算, 关窗一次性刷新(在「移除列表」槽之后连接, 刷新时已不含本窗)。
        self._v2_enter_batch_edit_dialog(dlg)

    def _v2_save_contract_name(self, record_id, value, row_id=None):
        """Persist 合同名称 edits to ContractEngine so refresh keeps the value."""
        try:
            engine = getattr(self, "_costflow_contract_engine", None)
            if engine is None:
                return
            split_engine = self._costflow_split_engine
            if split_engine is None:
                return
            target_row_ids = []
            if row_id and row_id in split_engine.all_rows:
                target_row_ids = [row_id]
            else:
                target_row_ids = [
                    sr.row_id for sr in split_engine.rows_by_record.get(record_id, [])
                ]
            if not target_row_ids:
                return
            name = clean_text(value)
            if name:
                engine.assign(target_row_ids, name)
            else:
                engine.unassign(target_row_ids)
        except Exception as e:
            print(f"_v2_save_contract_name warning: {e}")

    def _v2_save_contract_planned(self, record_id, value):
        """项目 8.5 — 把「合约规划金额」写回 ContractEngine.set_planned_amount。"""
        try:
            engine = getattr(self, "_costflow_contract_engine", None)
            if engine is None:
                return
            split_engine = self._costflow_split_engine
            if split_engine is None:
                return
            # 找该 record 的任一 split row 关联的合同。
            target_meta = None
            try:
                rows = split_engine.rows_by_record.get(record_id) or []
                for sr in rows:
                    meta = engine.contract_for(sr.row_id)
                    if meta is not None:
                        target_meta = meta
                        break
            except Exception:
                pass
            if target_meta is None:
                return
            try:
                amount = float(value) if str(value).strip() else None
            except (TypeError, ValueError):
                amount = None
            engine.set_planned_amount(target_meta.contract_id, amount)
        except Exception as e:
            print(f"_v2_save_contract_planned warning: {e}")

    def _v2_save_contract_planned_text(self, record_id, col_key, value, row_id=None):
        try:
            engine = getattr(self, "_costflow_contract_engine", None)
            meta = self._v2_contract_meta_for_row(record_id, row_id=row_id)
            if engine is None or meta is None:
                return
            text = clean_text(value)
            if col_key == "contract_planned_no":
                engine.set_planned_no(meta.contract_id, text)
            else:
                engine.set_planned_name(meta.contract_id, text)
        except Exception as e:
            print(f"_v2_save_contract_planned_text warning: {e}")

    def _v2_contract_meta_for_row(self, record_id, row_id=None):
        engine = getattr(self, "_costflow_contract_engine", None)
        split_engine = getattr(self, "_costflow_split_engine", None)
        if engine is None or split_engine is None:
            return None
        if row_id and row_id in split_engine.all_rows:
            meta = engine.contract_for(row_id)
            if meta is not None:
                return meta
        for sr in split_engine.rows_by_record.get(record_id, []) or []:
            meta = engine.contract_for(sr.row_id)
            if meta is not None:
                return meta
        return None

    def _v2_save_contract_amount(self, record_id, value, row_id=None):
        try:
            engine = getattr(self, "_costflow_contract_engine", None)
            meta = self._v2_contract_meta_for_row(record_id, row_id=row_id)
            if engine is None or meta is None:
                return
            try:
                amount = float(str(value).replace(",", "")) if str(value).strip() else None
            except (TypeError, ValueError):
                QMessageBox.warning(self, _ui_t("column.fee_contract_amount"), _ui_t("ui.chrome.please_enter_a_valid_number"))
                return
            engine.set_amount_override(meta.contract_id, amount)
        except Exception as e:
            print(f"_v2_save_contract_amount warning: {e}")

    def _v2_save_contract_split(self, record_id, col_key, value, row_id=None):
        try:
            engine = getattr(self, "_costflow_contract_engine", None)
            meta = self._v2_contract_meta_for_row(record_id, row_id=row_id)
            if engine is None or meta is None:
                return
            subject = ""
            amount = None
            if col_key == "contract_split_subject":
                subject = clean_text(value)
            else:
                try:
                    amount = float(str(value).replace(",", "")) if str(value).strip() else None
                except (TypeError, ValueError):
                    QMessageBox.warning(self, _ui_t("column.contract_split_amount"), _ui_t("ui.chrome.please_enter_a_valid_number"))
                    return
            # Preserve the other half of the split row when editing one cell.
            try:
                splits = getattr(engine, "splits_by_contract", {}).get(meta.contract_id) or []
                if splits:
                    old_subject, old_amount = splits[0]
                    if col_key != "contract_split_subject":
                        subject = old_subject
                    if col_key != "contract_split_amount":
                        amount = old_amount
            except Exception:
                pass
            split_rows = []
            for old_subject, old_amount in (
                getattr(engine, "splits_by_contract", {}).get(meta.contract_id, []) or []
            ):
                if old_subject != subject:
                    split_rows.append((old_subject, old_amount))
            if subject:
                split_rows.append((subject, amount))
            split_total = sum(parse_amount(a) for _, a in split_rows if a is not None)
            contract_limit = meta.amount_override
            if contract_limit is None:
                try:
                    aggs = engine.aggregate(getattr(self._costflow_split_engine, "all_rows", {}))
                    match = next((a for a in aggs if a.contract_id == meta.contract_id), None)
                    contract_limit = match.primary_change_amount if match is not None else None
                except Exception:
                    contract_limit = None
            if contract_limit is not None and split_total > float(contract_limit) + 0.01:
                QMessageBox.warning(
                    self,
                    _ui_t("column.contract_split_amount"),
                    _ui_t("ui.controller.editing.v2_save_contract_split.message").format(split_total=split_total, contract_limit=float(contract_limit)),
                )
                return
            engine.set_split(meta.contract_id, subject, amount)
        except Exception as e:
            print(f"_v2_save_contract_split warning: {e}")

    def _v2_save_contract_split_row(self, row_id: str, col_key: str, old_value, value) -> None:
        if col_key not in {"contract_split_subject", "contract_split_amount"}:
            return
        try:
            engine = getattr(self, "_costflow_contract_engine", None)
            if engine is None:
                return
            rest = str(row_id).replace("contractsplit-", "", 1)
            contract_id, _idx = rest.rsplit("-", 1)
            model = self._v2_dyn_grid.grid_model() if self._v2_dyn_grid is not None else None
            row = (
                next((r for r in model.rows() if r.row_id == row_id), None)
                if model is not None
                else None
            )
            old_subject = clean_text(
                (row.cells.get("contract_split_subject") if row else "") or old_value
            )
            if col_key == "contract_split_subject":
                new_subject = clean_text(value)
                old_amount = (
                    parse_amount(row.cells.get("contract_split_amount", "")) if row else None
                )
                if old_subject and old_subject != new_subject and hasattr(engine, "delete_split"):
                    engine.delete_split(contract_id, old_subject)
                if new_subject:
                    engine.set_split(contract_id, new_subject, old_amount)
            else:
                subject = old_subject
                amount = float(str(value).replace(",", "")) if str(value).strip() else None
                if subject:
                    meta = engine.meta_by_id.get(contract_id)
                    split_total = 0.0
                    for split_subject, split_amount in (
                        getattr(engine, "splits_by_contract", {}).get(contract_id, []) or []
                    ):
                        split_total += (
                            amount if split_subject == subject else parse_amount(split_amount)
                        )
                    contract_limit = meta.amount_override if meta is not None else None
                    if contract_limit is None:
                        try:
                            aggs = engine.aggregate(
                                getattr(self._costflow_split_engine, "all_rows", {})
                            )
                            match = next((a for a in aggs if a.contract_id == contract_id), None)
                            contract_limit = (
                                match.primary_change_amount if match is not None else None
                            )
                        except Exception:
                            contract_limit = None
                    if contract_limit is not None and split_total > float(contract_limit) + 0.01:
                        QMessageBox.warning(
                            self,
                            _ui_t("column.contract_split_amount"),
                            _ui_t("ui.controller.editing.v2_save_contract_split_row.message").format(split_total=split_total, contract_limit=float(contract_limit)),
                        )
                        return
                    engine.set_split(contract_id, subject, amount)
        except Exception as e:
            print(f"_v2_save_contract_split_row warning: {e}")

    def _v2_insert_contract_split_row(self, row_id: str) -> None:
        try:
            if not self._v2_guard_edit("合同拆分行"):
                return
            engine = getattr(self, "_costflow_contract_engine", None)
            if engine is None:
                return
            meta = None
            if str(row_id or "").startswith("contractsplit-"):
                rest = str(row_id).replace("contractsplit-", "", 1)
                contract_id, _idx = rest.rsplit("-", 1)
                meta = engine.meta_by_id.get(contract_id)
            elif str(row_id or "").startswith("contract-"):
                contract_name = str(row_id).replace("contract-", "", 1)
                meta = next(
                    (
                        m
                        for m in getattr(engine, "meta_by_id", {}).values()
                        if m.name == contract_name
                    ),
                    None,
                )
            else:
                record_id = self._v2_row_id_to_record_id(row_id)
                meta = self._v2_contract_meta_for_row(record_id, row_id=row_id)
            if meta is None:
                QMessageBox.information(self, _ui_t("ui.chrome.contract_split_row"), _ui_t("ui.chrome.please_fill_in_or_select_a_contract_name_for_this_row_first"))
                return
            existing = {
                s
                for s, _ in getattr(engine, "splits_by_contract", {}).get(meta.contract_id, [])
                or []
            }
            idx = len(existing) + 1
            subject = f"未填写科目{idx}"
            while subject in existing:
                idx += 1
                subject = f"未填写科目{idx}"
            engine.set_split(meta.contract_id, subject, None)
            self._v2_mark_db_dirty(refresh_inputs=False, contracts=True)
            self._v2_refresh_grid()
        except Exception as e:
            print(f"_v2_insert_contract_split_row warning: {e}")

    def _v2_save_contract_flags(self, record_id, col_key, value, row_id=None):
        try:
            engine = getattr(self, "_costflow_contract_engine", None)
            meta = self._v2_contract_meta_for_row(record_id, row_id=row_id)
            if engine is None or meta is None:
                return
            if col_key == "contract_kind":
                engine.set_kind(meta.contract_id, clean_text(value) or "主合同")
            elif col_key == "contract_standalone":
                engine.set_standalone(meta.contract_id, clean_text(value) == "是")
        except Exception as e:
            print(f"_v2_save_contract_flags warning: {e}")

    def _v2_row_id_to_record_id(self, row_id):
        """Map a SplitRow row_id (e.g. "42-L1", "42-L2-0", "cc-…", "contract-…")
        to the underlying record_id, or -1 if it's a group header row.
        """
        try:
            if not row_id:
                return -1
            if row_id.startswith("cc-") or row_id.startswith("contract-"):
                return -1
            head = row_id.split("-", 1)[0]
            return int(head)
        except (ValueError, AttributeError):
            return -1

    def _record_by_id(self, record_id):
        # record_id is a globally-unique 63-bit HASH (schema.record_id_for_key)
        # since the Q1 fix — NOT a 0..N list index. The old index lookup
        # (`record_id >= len(records)`) therefore always failed, breaking the
        # parent-row popup (⑥) and the summary bar's Lark/Ramp/流程金额 (⑦).
        records = self._costflow_records or []
        cache = getattr(self, "_v2_record_by_id_cache", None)
        if cache is None or cache[0] is not records:
            cache = (records, {r.record_id: r for r in records})
            self._v2_record_by_id_cache = cache
        rec = cache[1].get(record_id)
        if rec is None and records:
            # 兜底(owner 真机报障 2026-06-26「未找到该行对应的流程数据」+ 多代理工作流定位):
            # 实库取证证目标 record 恒在 _costflow_records(整体重赋值不就地改、id 是 record_key 稳定哈希),
            # 故缓存 dict 偶发 miss **不是记录没了**, 而是缓存键的**类型/时刻态失配**(如后台同步重载重绑
            # _costflow_records + 事件循环被泵动期间, 读到与建缓存不同刻的态; 或 id 运行态类型 int↔其它差)。
            # 缓存未命中时按值(int 归一)线性扫一遍现网记录——只在 miss(罕见)走, O(N)≈1ms, 命中即返回,
            # 让全部调用方(AI分析/下载此行/打开文件夹/父行弹窗/汇总栏…)都不再死在这种偶发取数失败上。
            try:
                target = int(record_id)
                for r in records:
                    if int(getattr(r, "record_id", -1)) == target:
                        return r
            except (TypeError, ValueError):
                pass
        return rec

    def _mirror_record_to_legacy(self, rec):
        """After an in-memory edit, refresh the matching legacy dict in
        ``self.all_records`` / ``self.filtered_records`` so downloads, the old
        QTableView, etc. reflect the user edit immediately.
        """
        try:
            new_legacy = self._record_to_legacy_dict(rec)
            for i, leg in enumerate(self.all_records):
                if leg.get("record_id") == rec.record_id:
                    self.all_records[i].update(new_legacy)
                    break
            for i, leg in enumerate(self.filtered_records):
                if leg.get("record_id") == rec.record_id:
                    self.filtered_records[i].update(new_legacy)
                    break
            # Refresh the visible legacy model row.
            if hasattr(self, "table_model"):
                self.table_model.layoutChanged.emit()
        except Exception as e:
            print(f"_mirror_record_to_legacy error: {e}")

    def _v2_insert_split_child(self, parent_row_id: str) -> None:
        if self._v2_cloud_authority_active():
            import uuid

            if not self._v2_guard_edit(
                "split row insertion", scope=self._v2_edit_scope_for_row(parent_row_id)
            ):
                return
            parent = self._v2_cloud_row_payload(parent_row_id)
            new_row_id = f"manual-{uuid.uuid4().hex}"
            self._v2_submit_authoritative_action(
                operation="insert",
                entity_type="split_row",
                entity_id=new_row_id,
                metadata_row_id=parent_row_id,
                create=True,
                payload={
                    "row_id": new_row_id,
                    "record_id": int(parent.get("record_id") or -1),
                    "parent_row_id": str(parent_row_id),
                    "level": int(parent.get("level") or 0) + 1,
                    "sort_order": int(parent.get("sort_order") or 0) + 1,
                    "project_name": str(parent.get("project_name") or ""),
                    "cost_code": "",
                    "split_amount": None,
                    "split_basis": "",
                    "warning_flags": [],
                    "is_user_modified": True,
                    "recognized_project_id": str(
                        parent.get("recognized_project_id") or ""
                    ),
                    "recognized_project_state": str(
                        parent.get("recognized_project_state") or ""
                    ),
                    "recognized_project_name": str(
                        parent.get("recognized_project_name") or ""
                    ),
                    "recognized_cost_code": "",
                    "recognized_cost_code_state": "",
                    "recognized_cost_code_desc": "",
                },
            )
            return
        if not self._v2_guard_edit("插入拆分行", scope=self._v2_edit_scope_for_row(parent_row_id)):
            return
        eng = getattr(self, "_costflow_split_engine", None)
        if eng is None:
            return
        new_row = eng.insert_child(parent_row_id)
        if new_row is None:
            QMessageBox.information(
                self,
                _ui_t("ui.chrome.insert_split_row"),
                _ui_t("ui.chrome.unable_to_insert_maximum_three_level_row_limit_reached"),
            )
            return
        self._v2_persist_split_records([new_row.record_id])
        self._v2_log_adjustment(
            record_id=new_row.record_id,
            row_id=parent_row_id,
            column_key=f"insert_split:{new_row.row_id}",
            original_value="",
            old_value="",
            new_value=new_row.row_id,
            action="insert_split",
        )
        # 审计(owner 2026-06-16): 手动新增拆分行 → 进统一「修改记录」(谁=当前登录用户)。
        self._v2_log_row_insert(record_id=new_row.record_id, row_id=new_row.row_id, kind="拆分行")
        self._v2_refresh_grid()

    def _v2_delete_split_row(self, row_id: str) -> None:
        if self._v2_cloud_authority_active():
            if not self._v2_guard_edit(
                "split row deletion", scope=self._v2_edit_scope_for_row(row_id)
            ):
                return
            reply = QMessageBox.question(
                self,
                _ui_t('ui.edit.split_row.delete_title'),
                _ui_t('ui.edit.split_row.delete_confirm'),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            current = self._v2_cloud_row_payload(row_id)
            self._v2_submit_authoritative_action(
                operation="delete",
                entity_type="split_row",
                entity_id=str(row_id),
                metadata_row_id=row_id,
                payload={
                    "row_id": str(row_id),
                    "record_id": int(current.get("record_id") or -1),
                    "parent_row_id": str(current.get("parent_row_id") or ""),
                    "level": int(current.get("level") or 0),
                    "sort_order": int(current.get("sort_order") or 0),
                    "project_name": str(current.get("project_name") or ""),
                    "cost_code": str(current.get("cost_code") or ""),
                    "split_amount": current.get("split_amount"),
                    "split_basis": str(current.get("split_basis") or ""),
                    "warning_flags": list(current.get("warning_flags") or []),
                    "is_user_modified": True,
                    "recognized_project_id": str(
                        current.get("recognized_project_id") or ""
                    ),
                    "recognized_project_state": str(
                        current.get("recognized_project_state") or ""
                    ),
                    "recognized_project_name": str(
                        current.get("recognized_project_name") or ""
                    ),
                    "recognized_cost_code": str(
                        current.get("recognized_cost_code") or ""
                    ),
                    "recognized_cost_code_state": str(
                        current.get("recognized_cost_code_state") or ""
                    ),
                    "recognized_cost_code_desc": str(
                        current.get("recognized_cost_code_desc") or ""
                    ),
                },
            )
            return
        if not self._v2_guard_edit("删除拆分行", scope=self._v2_edit_scope_for_row(row_id)):
            return
        eng = getattr(self, "_costflow_split_engine", None)
        if eng is None:
            return
        row = eng.all_rows.get(row_id)
        parent_row_id = getattr(row, "parent_row_id", "") if row is not None else ""
        record_id = self._v2_row_id_to_record_id(row_id)
        reply = QMessageBox.question(
            self,
            _ui_t("ui.chrome.delete_split_row"),
            _ui_t("ui.chrome.confirm_deletion_of_this_split_row_and_all_its_sub_rows"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        # \u676123: \u62c6\u5206\u884c\u662f\u552f\u4e00\u786c\u5220\u6570\u636e \u2192 \u5220\u524d\u5feb\u7167\u6574\u5b50\u6811, \u8bb0\u4e00\u7b14\u53ef\u6062\u590d\u7684\u5220\u9664\u8bb0\u5f55\u3002
        snapshot = eng.snapshot_subtree(row_id)
        if snapshot and getattr(self, "_costflow_db", None) is not None:
            try:
                from costflow.db import ChangeLogDAO

                label = ""
                if row is not None:
                    label = str(
                        getattr(row, "cost_code", "") or getattr(row, "project_name", "") or row_id
                    )
                ChangeLogDAO(self._costflow_db).log_delete(
                    entity_type="split_row",
                    entity_key=str(row_id),
                    project_id=str(getattr(row, "recognized_project_id", "") or "")
                    if row is not None
                    else "",
                    project_name=str(
                        getattr(row, "recognized_project_name", "")
                        or getattr(row, "project_name", "")
                        or ""
                    )
                    if row is not None
                    else "",
                    created_by=self._v2_current_author(),
                    payload={"rows": snapshot, "label": label},
                )
            except Exception as e:  # noqa: BLE001 \u2014 \u8bb0\u5f55\u5931\u8d25\u4e0d\u963b\u65ad\u5220\u9664
                print(f"split delete changelog warning: {e}")
        deleted_ids = [str(d.get("row_id")) for d in (snapshot or []) if d.get("row_id")]
        warnings = eng.delete_row(row_id)
        for w in warnings:
            QMessageBox.warning(self, _ui_t("ui.chrome.delete_split_row"), w)
        self._v2_persist_split_records([record_id])
        # v28 \u5168\u91cf\u4e0a\u4e91 Part 2: \u624b\u52a8\u884c\u6539\u300c\u8f6f\u5220\u9664\u300d(tombstone)\u624d\u80fd\u628a\u5220\u9664\u540c\u6b65\u5230\u522b\u673a\u3002\u88ab\u5220\u5b50\u6811\u91cc**\u624b\u52a8\u884c**
        # (is_user_modified=1, \u7ecf\u4e0a\u9762 persist \u540e\u4ecd\u7559\u5728 DB)\u6807 is_deleted=1; \u81ea\u52a8\u540e\u4ee3\u5df2\u88ab update_for_records
        # \u786c\u5220(\u5b83\u4eec\u5728\u522b\u673a\u7531\u540c\u6e90\u91cd\u7b97)\u3002hydrate \u8df3\u8fc7 tombstone(\u89c1 SplitRowDAO.all_rows/for_record), \u6545\u4e0d\u518d\u663e\u793a\u3002
        if deleted_ids and getattr(self, "_costflow_db", None) is not None:
            try:
                import time as _t

                ph = ",".join("?" for _ in deleted_ids)
                self._costflow_db.execute(
                    f"UPDATE split_rows SET is_deleted=1, revision=revision+1, updated_at=? "
                    f"WHERE org_id='local' AND is_user_modified=1 AND row_id IN ({ph})",  # noqa: S608
                    (str(_t.time()), *deleted_ids),
                )
                self._v2_enqueue_split_rows(
                    [record_id]
                )  # tombstone \u4ee5\u6700\u65b0\u6001\u518d\u5165\u961f\u4e0a\u4e91
            except Exception as e:  # noqa: BLE001 \u2014 \u8f6f\u5220/\u5165\u961f\u5931\u8d25\u4e0d\u963b\u65ad\u672c\u5730\u5220\u9664
                self._v2_log_sync_warning("split soft-delete", e)
        if parent_row_id:
            self._v2_log_adjustment(
                record_id=record_id,
                row_id=parent_row_id,
                column_key=f"insert_split:{row_id}",
                original_value="",
                old_value=row_id,
                new_value="",
                action="insert_split",
            )
        self._v2_refresh_grid()

    def _v2_open_batch_replace(self, col_key: str) -> None:
        """Phase 3.5 — minimal batch-replace dialog scoped to one column."""
        from PyQt6.QtWidgets import QInputDialog

        if self._v2_dyn_grid is None:
            return
        old, ok = QInputDialog.getText(self, _ui_t("ui.chrome.batch_replace"), _ui_t("ui.controller.editing.v2_open_batch_replace.prompt").format(column_key=col_key))
        if not ok or not old:
            return
        new, ok = QInputDialog.getText(self, _ui_t("ui.chrome.batch_replace"), _ui_t("ui.controller.editing.v2_open_batch_replace.prompt_2"))
        if not ok:
            return
        model = self._v2_dyn_grid.grid_model()
        rows = model.rows()
        cols = model.columns()
        try:
            col_idx = next(i for i, c in enumerate(cols) if c.key == col_key)
        except StopIteration:
            return
        if not cols[col_idx].editable:
            QMessageBox.information(self, _ui_t("ui.chrome.batch_replace"), _ui_t("ui.chrome.this_column_is_read_only_and_cannot_be_replaced"))
            return
        n_replaced = 0
        for r_idx, row in enumerate(rows):
            cell = row.cells.get(col_key, "")
            if old not in cell:
                continue
            new_value = cell.replace(old, new)
            ix = model.index(r_idx, col_idx)
            try:
                model.setData(ix, new_value, Qt.ItemDataRole.EditRole)
                n_replaced += 1
            except Exception as e:
                print(f"batch replace setData failed at row {r_idx}: {e}")
        QMessageBox.information(
            self,
            _ui_t("ui.chrome.batch_replace"),
            _ui_t("ui.controller.editing.v2_open_batch_replace.message").format(replaced_count=n_replaced),
        )
