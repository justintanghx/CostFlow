"""CostFlow desktop application window and entry point.

This is the real application module. ``MainWindow`` is a thin shell that mixes in
the per-responsibility controllers from :mod:`costflow.app.controllers` (project
resolution, persistence, editing, filtering, grid, analysis, workbook load,
refresh orchestration and downloads) and wires together the views and workers.

``main()`` builds the QApplication (guarded by the global exception handler when
available) and shows the window. The thin ``CostFlow.py`` launcher bootstraps
dependencies and then calls :func:`main`.
"""

import csv
import os
import sys
import time
import webbrowser
from datetime import datetime

import pandas as pd
from PyQt6.QtCore import QPoint, Qt, QTimer
from PyQt6.QtGui import (
    QAction,
    QIcon,
    QKeySequence,
    QShortcut,
    QUndoStack,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QTableView,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from costflow.app.controllers import (
    AnalysisMixin,
    DownloadMixin,
    EditingMixin,
    FilteringMixin,
    GridInteractionMixin,
    GridMixin,
    NavigationMixin,
    PersistenceMixin,
    ProjectResolutionMixin,
    RefreshMixin,
    WorkbookMixin,
)
from costflow.constants import (
    LARK_STATUSES,
    SAVE_MODE_COST_CODE,
    SAVE_MODE_DIRECT,
    SAVE_MODE_FLAT,
    SOURCE_LABELS,
    SOURCE_PAYMENT_LARK,
    SOURCE_RAMP,
    SOURCE_SPEED_LARK,
)
from costflow.paths import (
    asset_path,
    input_path,
    logs_dir,
    resolve_script_dir,
    scope_path,
)
from costflow.services.session import SessionContext
from costflow.text_utils import (
    attachment_display,
    clean_text,
    text_contains_term,
)
from costflow.views.app_widgets import (
    CheckableComboBox,
    CollapsiblePanel,
    ColumnFilterDialog,
    RecordTableModel,
    TableViewerDialog,
    V2GridDetachedDialog,
)
from costflow.workers import (
    TranslationWorker,
)

HEADER_FILTER_BLANK_TOKEN = "__cf_header_blank__"

# ==========================================
# 第二阶段：后台下载引擎 (Playwright 守护线程)
# ==========================================

# ==========================================
# 第三阶段：桌面交互界面 (PyQt6)
# ==========================================


class MainWindow(
    ProjectResolutionMixin,
    PersistenceMixin,
    EditingMixin,
    FilteringMixin,
    GridInteractionMixin,
    GridMixin,
    AnalysisMixin,
    WorkbookMixin,
    RefreshMixin,
    DownloadMixin,
    NavigationMixin,
    QMainWindow,
):
    NO_DOOR_VALUE = "__NO_DOOR__"

    def __init__(self):
        super().__init__()
        # 产品名(与「软件信息」about_content.APP_NAME 一致); 旧名「Lark&Ramp数据中心」已退役。
        self.setWindowTitle("CostFlow_X")
        self.resize(1600, 900)
        self.setMinimumSize(980, 620)
        self.save_dir = ""
        self.excel_path = ""
        self.all_records = []
        self.filtered_records = []
        # 修#6(卡顿·用户逃生舱·2026-06-24): 「暂停重算」状态。暂停期间只停界面重算/重画,
        # 编辑写库/入队/同步全照常(见 _v2_toggle_recompute_pause)。不持久化(重启默认 False,
        # 防忘了关)。_v2_pending_refresh 记暂停期间是否积累过刷新, 恢复时一次性算清。
        self._v2_recompute_paused = False
        self._v2_pending_refresh = False
        # 修#11(卡顿·弹窗内自动批量编辑·2026-06-24): 「上级完整行」类弹窗打开期间, 编辑只写库+入队
        # 不重算, 全部弹窗关闭时一次性刷新。计数>0 即处于批量模式(见 _v2_enter/_exit_batch_edit_dialog)。
        self._v2_batch_edit_dialog_count = 0
        self.task_list = []
        self.active_tasks_by_row = {}
        self.failed_task_list = []
        self.worker = None
        self.excel_worker = None
        self.lark_refresh_worker = None
        self.ramp_refresh_worker = None
        self.lark_refresh_active = False
        self.ramp_refresh_active = False
        self.source_refresh_workers = {}
        self.refresh_pending = set()
        self.refresh_results = {}
        self.refresh_reload_timer = None
        self.source_meta = {}
        self.pending_lark_sources = []
        self.defer_excel_calculation_for_batch = False
        self.recalculate_worker = None
        self.download_active = False
        self.refresh_failures = []
        self.refresh_successes = []
        self.download_start_time = 0
        self.auto_retries_current = 0
        # Item 16: retry up to 4 times with exponential back-off.
        self.MAX_AUTO_RETRIES = 4
        self.AUTO_RETRY_DELAYS_MS = [5000, 15000, 60000, 300000]
        self.column_filters = {}
        self.search_dialog = None
        self.pending_combo_refresh = False
        self.filter_timer = None
        self.detached_table_window = None
        self.auto_row_height_enabled = False
        self.group_by_cost_code = False
        self.silent_excel_load = False
        self.resetting_filters = False
        self.sort_columns = []
        # v2 wiring: initialise costflow SQLite + auto-cache + cost-code +
        # project indices lazily on first call to ensure_costflow().
        self._costflow_db = None
        self._costflow_cache = None
        self._costflow_cloud = None  # CloudClient (Phase 1 登录), built lazily by ensure_db_only
        self._costflow_sync_driver = (
            None  # SyncDriverService (Phase 4 M4.4), built in ensure_costflow
        )
        self._costflow_update_checker = (
            None  # UpdateCheckService (硬化 A4), built in ensure_costflow
        )
        # 硬化 A4: 非空字符串 = 因软件版本过旧进入只读(只能看不能改); None = 正常可编辑。
        self._costflow_readonly_reason = None
        self._costflow_session_readonly_reason = None
        self._costflow_update_notified = False  # 「发现新版」只提醒一次
        # Phase 1 登录: 全应用「当前操作者」单一真相源(默认 local=离线超管, 兼容测试/单机/离线)
        self.session = SessionContext()
        self._costflow_cost_codes = None
        self._costflow_projects = None
        self._costflow_vendors = None
        self._business_api_master_index_source = "local_db"
        self._business_api_master_index_snapshot_versions = {}
        self._costflow_split_engine = None
        # Batch A v2 grid state.
        self._costflow_records = []  # List[Record] from costflow.loader
        self._costflow_load_worker = None  # active LarkProLoadWorker, if any
        self._v2_filtered_ids = None  # Optional[Set[int]] from _v2_apply_filters
        self._v2_hidden_keys = {"adjustment_log"}  # column keys hidden in the grid
        self._v2_view_mode = None  # set to a real ViewMode once the Grid is built
        self._v2_undo_stack = None  # QUndoStack created in initUI
        self._v2_silent_undo = False  # guard while undo/redo writes
        self._v2_dyn_grid = None  # the new Grid widget
        self._v2_project_filter = None  # ProjectFilterWidget instance
        self._v2_top_toolbar = None  # costflow TopToolbar
        self._v2_combo_panel = None  # costflow ComboFilterPanel
        self._v2_hide_split_rows = True  # 默认隐藏被拆分父行
        self._v2_flow_group_by_cost_code = True  # 流程视角专属：按动态成本 Cost Code 展示
        self._v2_metric_mode = "unit_price"  # 指标分析：unit_price / area
        self._v2_project_info_drafts = []
        self._v2_download_status_by_record = {}  # record_id -> v2 download status dict
        self._v2_last_project_filter_signature = None
        self._v2_hidden_keys_by_mode = {}
        self._v2_frozen_count_by_mode = {}
        self._v2_header_filters_by_mode = {}
        self._v2_header_sorts_by_mode = {}
        self._v2_collapsed_groups_by_mode = {}
        self._v2_collapse_hidden_by_mode = {}  # R5/R15: 按视角记录「折叠隐藏了哪些列」(展开时精确恢复)
        self._v2_grid_header_filters = {}
        self._v2_grid_header_sorts = {}
        self._v2_project_alias_version = 0
        self._v2_project_drilldown_key = ""
        self._v2_suppress_project_default_view = False
        self._v2_summary_drilldown_active = False
        self._v2_summary_drilldown_record_ids: set = set()
        self._v2_summary_drilldown_label = ""
        self._v2_summary_flow_types = {
            "Speed Lark",
            "Ramp",
            "Payment - Project Expense (Hard Cost)",
        }
        self._v2_summary_statuses = {"Approved", "Under Review", "Ramp"}
        self._v2_summary_project_filter = None
        self._v2_cost_summary_cache = None
        self._v2_perf_enabled = True
        self._v2_refresh_input_cache = {}
        self._v2_contracts_by_row_cache = None
        self._v2_db_generation = 0
        self._v2_pending_active_filters_payload = None
        self._v2_active_filter_persist_timer = QTimer(self)
        self._v2_active_filter_persist_timer.setSingleShot(True)
        self._v2_active_filter_persist_timer.setInterval(600)
        self._v2_active_filter_persist_timer.timeout.connect(self._v2_flush_active_filters)
        self._v2_rb_cost_code = None
        self._v2_rb_contract = None
        # Phase 1.5 — split cache + precompute worker
        self._costflow_split_cache = None  # SplitCacheService
        self._split_precompute_worker = None  # SplitPrecomputeWorker, if running
        self._split_progress_dialog = None  # QProgressDialog, if shown
        self._costflow_split_fingerprint = ""  # current workbook fingerprint for lazy cache writes
        self._data_source_import_worker = None  # DataSourceImportWorker, if running
        self._data_source_import_progress = None  # QProgressDialog, if shown
        self._translation_worker = None  # TranslationWorker, if running
        self._translation_progress = None  # QProgressDialog, if shown
        # Phase 7.2 — once-only flag for applying default combo conditions
        # (流程类型 + 流程状态) on the first workbook load.
        self._v2_combo_defaults_applied = False
        # 项目1.3 — auto-resolve project addresses 输出。
        self._costflow_unmatched_addrs = []
        self._costflow_ambiguous_addrs = []
        self.initUI()
        self.apply_branding()
        # Phase 1 登录: the heavy costflow init + the startup data-update prompt are
        # scheduled by main() AFTER the login gate passes and the window is shown —
        # otherwise their QTimer.singleShot(0) callbacks fire inside the gate's modal
        # exec loop and overlap the login dialog. (Tests construct MainWindow directly
        # and call ensure_costflow() themselves; they never pump the event loop here.)

    def _current_user_id(self) -> str:
        """Current acting user id — single source of truth (Phase 1 登录).

        Defaults to ``"local"`` (offline super-admin) when no session is set, so
        every identity / audit / permission call site can move off the hardcoded
        ``"local"`` literal without changing offline or test behaviour.
        """
        try:
            sess = getattr(self, "session", None)
        except Exception:
            # A not-fully-initialised window (PyQt raises on attribute access before
            # the C++ base __init__ ran, e.g. MainWindow.__new__ test stubs) → local.
            sess = None
        return sess.user_id if (sess is not None and getattr(sess, "user_id", "")) else "local"

    def _v2_guard_edit(self, title: str, *, scope=None) -> bool:
        """粗粒度编辑权限闸 (Phase 1.5 权限闸) —— 改业务数据前先问一句「你有权改吗」。

        返回 ``True`` = 当前操作者可改; 否则弹一句友好提示并返回 ``False``(调用方据此直接 return)。

        - 离线 / 未登录 / 测试 → ``_current_user_id()`` 落到 ``"local"`` 超级管理员
          (见 :meth:`_current_user_id` 与 ``PermissionService.user_context``),所以单机
          与整套测试永远放行,行为零变化。
        - 权限层意外报错 → 按「检查失败」拦下(与原有内联闸一致,失败即关门更安全)。

        这是「粗闸」: super_admin / admin / special_editor 放行; guest / 停用 / 未授权拦下。
        editor 的「按项目」细粒度放行留到 Phase 5(届时给本闸传 ``scope`` 细化),在那之前
        editor 走粗闸会被拦——这正是「多人同步上线前先把没权限的写入口堵住」的保守取舍。
        """
        # ★硬化 A4 旧版本只读闸: 版本过旧时一切业务编辑都拦下(owner 决策: 旧版除提醒更新外只能阅读)。
        # 用 __dict__.get 而非 getattr: 测试里的 stub window 未跑 __init__, 对未设属性 getattr 会触发
        # Qt「super-class __init__ 未调用」RuntimeError(default 不生效); __dict__ 取值不碰 Qt 属性机制。
        ro = self.__dict__.get("_costflow_readonly_reason")
        if ro:
            QMessageBox.warning(
                self, title, f"软件版本过旧，已进入只读模式：\n{ro}\n\n请更新到最新版后再编辑。"
            )
            return False
        session_ro = self.__dict__.get("_costflow_session_readonly_reason")
        if session_ro:
            QMessageBox.warning(
                self, title, f"当前离线会话已进入只读模式：\n{session_ro}\n\n请联网重新登录后再编辑。"
            )
            return False
        if getattr(self, "_costflow_db", None) is None:
            return True
        try:
            from costflow.services.permissions import ACTION_EDIT_BUSINESS, PermissionService

            decision = PermissionService(self._costflow_db).check(
                self._current_user_id(),
                ACTION_EDIT_BUSINESS,
                scope=scope or {},
            )
        except Exception as e:
            QMessageBox.warning(self, title, f"权限检查失败：\n{e}")
            return False
        if not decision.allowed:
            QMessageBox.warning(self, title, f"当前用户无编辑权限：\n{decision.reason}")
            return False
        return True

    def _v2_guard_import(self, action: str, title: str = "导入") -> bool:
        """导入分项权限闸 (权限重做 Step4) —— 某类导入前先问「这个用户能导入这一项吗」。

        与 :meth:`_v2_guard_edit` 同源(离线 / 未登录 / 测试落 ``local`` 超管放行; 旧版本只读拦下;
        权限层报错保守拦下), 但检查的是**具体的 import_* 操作**(编辑者默认全部可导入, 管理员可在
        「用户管理 → 权限配置」里对某用户单独 deny 某项导入)。``action`` 取 ``ACTION_IMPORT_*``。"""
        ro = self.__dict__.get("_costflow_readonly_reason")
        if ro:
            QMessageBox.warning(
                self, title, f"软件版本过旧，已进入只读模式：\n{ro}\n\n请更新到最新版后再导入。"
            )
            return False
        session_ro = self.__dict__.get("_costflow_session_readonly_reason")
        if session_ro:
            QMessageBox.warning(
                self, title, f"当前离线会话已进入只读模式：\n{session_ro}\n\n请联网重新登录后再导入。"
            )
            return False
        if getattr(self, "_costflow_db", None) is None:
            return True
        try:
            from costflow.services.permissions import PermissionService

            decision = PermissionService(self._costflow_db).check(self._current_user_id(), action)
        except Exception as e:
            QMessageBox.warning(self, title, f"权限检查失败：\n{e}")
            return False
        if not decision.allowed:
            QMessageBox.warning(self, title, f"当前用户无该项导入权限：\n{decision.reason}")
            return False
        return True

    def _v2_enqueue_sync(
        self, entity_type: str, entity_key, payload: dict, *, action: str = "upsert"
    ) -> None:
        """Phase 4 M4.1: 业务写入成功后, 往「待同步队列」排一条(联网时 SyncEngine 抽干推云)。

        - ``payload`` 须含 ``org_id`` 与该实体的主键列(供抽干时重读本地权威整行)。
        - **仅在云端已配置时入队**(单机/未配置/测试不积压, 见风险 R12)。改名等改主键的操作,
          对「新主键」与「旧主键」各排一条即可——抽干按主键重读本地真实状态(旧的已软删→推 tombstone)。
        - 入队失败只打印、**绝不连累本地写入**(本地优先, 同步是后台尽力而为)。
        """
        try:
            cloud = getattr(self, "_costflow_cloud", None)
            if cloud is None or not cloud.is_configured or self._costflow_db is None:
                return
            from costflow.db import SyncQueueDAO

            SyncQueueDAO(self._costflow_db).enqueue(
                entity_type=entity_type,
                entity_key=str(entity_key),
                action=action,
                payload=payload,
            )
        except Exception as e:
            self._v2_log_sync_warning("_v2_enqueue_sync", e)

    def _v2_log_sync_warning(self, context: str, exc: Exception) -> None:
        """同步入队/写失败 → 记到可查错误日志(``error_<date>.log``)。

        审计 #3 残留(2026-06-26): 打包版无控制台、``print`` 无处可见, 致"业务改动没排进同步队列"这类
        失败彻底无据可查(owner 报障时拿不到日志)。改走既有 ``error_guard.log_exception``(写 APPDATA/logs)。
        绝不连累本地写入(本地优先, 同步是后台尽力而为); 记日志本身再失败也吞掉、仅兜底 print。"""
        try:
            from costflow.services.error_guard import log_exception

            log_exception(exc, context=f"sync enqueue: {context}")
        except Exception:
            print(f"{context} warning: {exc}")

    def _v2_enqueue_contract_sync(self, cid) -> None:
        """Phase 4 M4.1c: 一条合同改动牵动「合同头 + 它名下全部明细行」, 一起入队(R7)。

        合同的拆分明细随改名/范围/金额改动会**整体重建**(软删旧行 + upsert 新行), 若只入队
        合同头, 别机就看不到明细的增删 → 孤行/漏删。故这里把合同头 + 该合同所有明细行 id
        (**含已软删的**——软删行也要把 tombstone 推上云, 别机才知道删)各排一条; 抽干时按各自
        主键重读本地权威整行。仅在云端已配置时入队(同 ``_v2_enqueue_sync``)。
        """
        try:
            cid = str(cid or "").strip()
            if not cid:
                return
            cloud = getattr(self, "_costflow_cloud", None)
            if cloud is None or not cloud.is_configured or self._costflow_db is None:
                return
            self._v2_enqueue_sync("contract_ledger", cid, {"org_id": "local", "id": cid})
            rows = self._costflow_db.fetchall(
                "SELECT id FROM cloud_contract_ledger_lines WHERE org_id='local' AND contract_id=?",
                (cid,),
            )
            for r in rows:
                lid = str(r["id"])
                self._v2_enqueue_sync("contract_ledger_line", lid, {"org_id": "local", "id": lid})
        except Exception as e:
            self._v2_log_sync_warning("_v2_enqueue_contract_sync", e)

    def _v2_enqueue_master_table_full(self, entity_type: str, table: str, key_col: str) -> None:
        """Phase 4 M4.1d: 批量导入(可能含「覆盖」软删旧行)后, 把整张镜像表所有行(含已软删的)整体入队。

        覆盖式导入会软删 Excel 里没有的旧行 → 既要同步「更新/新增」也要同步「tombstone」。逐行
        diff 繁琐易漏, 而主数据表行数少(≤数百)、导入是低频手动操作, 全量重推幂等无害, 故整表
        入队最稳。``table``/``key_col`` 来自固定调用点(非用户输入)。仅在云端已配置时入队(同
        ``_v2_enqueue_sync``)。
        """
        try:
            cloud = getattr(self, "_costflow_cloud", None)
            if cloud is None or not cloud.is_configured or self._costflow_db is None:
                return
            rows = self._costflow_db.fetchall(
                f"SELECT {key_col} AS k FROM {table} WHERE org_id='local'"  # noqa: S608 — 固定 registry
            )
            for r in rows:
                kv = str(r["k"])
                self._v2_enqueue_sync(entity_type, kv, {"org_id": "local", key_col: kv})
        except Exception as e:
            self._v2_log_sync_warning("_v2_enqueue_master_table_full", e)

    # ---- Phase 2 账户菜单 ----
    def _v2_refresh_account_menu(self) -> None:
        from costflow.services.i18n import label as _lbl
        from costflow.services.i18n import t

        try:
            sess = getattr(self, "session", None)
            label = sess.label if sess is not None else "local"
            self._v2_account_header.setText(t("account.current_label").format(label=label))
        except Exception:
            pass
        try:
            static_actions = (
                (getattr(self, "_v2_cloud_jobs_action", None), t("account.cloud_jobs")),
                (getattr(self, "_v2_change_password_action", None), _lbl("修改密码…")),
                (getattr(self, "_v2_user_mgmt_action", None), _lbl("用户管理…")),
                (getattr(self, "_v2_online_action", None), _lbl("在线用户…")),
                (getattr(self, "_v2_ai_settings_action", None), _lbl("AI 设置…")),
                (getattr(self, "_v2_changelog_action", None), _lbl("修改记录…")),
                (getattr(self, "_v2_admin_log_action", None), _lbl("管理日志…")),
                (getattr(self, "_v2_local_rescue_action", None), _lbl("本地数据救援…")),
                (getattr(self, "_v2_reconcile_action", None), _lbl("数据对账…")),
                (getattr(self, "_v2_restore_action", None), _lbl("数据恢复…")),
                (getattr(self, "_v2_logout_action", None), _lbl("退出登录")),
            )
            for act, text in static_actions:
                if act is not None:
                    act.setText(text)
        except Exception:
            pass
        # 用户管理 / 在线用户 只给管理员看(local 兜底也是 super_admin)。
        # ★数据恢复(_v2_restore_action)**不**在此列 —— 决策③: 有该项目写权限者皆可用(执行恢复按项目
        # 写权限放行, 见 RestoreDialog), 故菜单入口对所有人可见, 只是非授权者点「执行恢复」会被拦。
        try:
            is_admin = self._v2_is_admin_user()
            for name in (
                "_v2_user_mgmt_action",
                "_v2_online_action",
                "_v2_reconcile_action",
                "_v2_ai_settings_action",
                "_v2_admin_log_action",
                "_v2_cloud_jobs_action",
            ):
                act = getattr(self, name, None)
                if act is not None:
                    act.setVisible(is_admin)
        except Exception:
            pass
        self._v2_refresh_conflict_badge()

    def _v2_conflict_count(self) -> int:
        """未处理同步冲突条数(读本地 conflict_log; 出错/无库时为 0)。"""
        try:
            db = getattr(self, "_costflow_db", None)
            if db is None:
                return 0
            from costflow.views.conflict_inbox_dialog import unresolved_conflict_count

            return unresolved_conflict_count(db)
        except Exception:
            return 0

    def _v2_dead_count(self) -> int:
        """卡死(同步失败)的改动条数(读本地 sync_queue status='dead'; 出错/无库时为 0)。S4。"""
        try:
            db = getattr(self, "_costflow_db", None)
            if db is None:
                return 0
            from costflow.views.dead_queue_dialog import dead_queue_count

            return dead_queue_count(db)
        except Exception:
            return 0

    def _v2_refresh_conflict_badge(self) -> None:
        """刷新账户按钮的「⚠」角标 + 同步冲突/同步失败菜单项上的条数(有未处理才显眼)。

        启动时、每次后台同步结束、打开账户菜单时各刷一次。纯本地读, 不联网, 失败静默。
        S4(owner 审计 H1): 把死队列条数也接进角标 —— 之前 dead 改动同步不出去**全软件零提示**。"""
        from costflow.services.i18n import t

        try:
            n = self._v2_conflict_count()
        except Exception:
            n = 0
        try:
            dead = self._v2_dead_count()
        except Exception:
            dead = 0
        try:
            act = getattr(self, "_v2_conflict_action", None)
            if act is not None:
                act.setText(
                    t("account.sync_conflicts_count").format(n=n)
                    if n
                    else t("account.sync_conflicts")
                )
        except Exception:
            pass
        try:
            dact = getattr(self, "_v2_dead_action", None)
            if dact is not None:
                dact.setText(
                    t("account.sync_failed_count").format(n=dead)
                    if dead
                    else t("account.sync_failed")
                )
                dact.setVisible(dead > 0)  # 没有失败时不显眼, 有就跳出来
        except Exception:
            pass
        try:
            btn = getattr(self, "_v2_account_btn", None)
            if btn is not None:
                btn.setText(t("account.button.alert") if (n or dead) else t("account.button.normal"))
        except Exception:
            pass

    def _v2_show_conflict_inbox(self) -> None:
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return
        try:
            from costflow.services.i18n import label as _lbl
            from costflow.views.conflict_inbox_dialog import ConflictInboxDialog

            who = "local"
            sess = getattr(self, "session", None)
            if sess is not None:
                who = getattr(sess, "username", None) or getattr(sess, "label", None) or "local"
            can_force_local = False
            try:
                from costflow.services.permissions import ACTION_EDIT_BUSINESS, PermissionService

                can_force_local = PermissionService(db).check(
                    self._current_user_id(),
                    ACTION_EDIT_BUSINESS,
                    scope={},
                ).allowed
            except Exception:
                can_force_local = False
            dlg = ConflictInboxDialog(
                db,
                resolved_by=str(who),
                can_force_local=can_force_local,
                parent=self,
            )
            # R3「采用源值」清了本地手改 → 主界面 recalc/刷新(纯聚合不重拆)。
            if hasattr(self, "_v2_recalc_and_refresh"):
                dlg.changed_applied.connect(self._v2_recalc_and_refresh)
            dlg.exec()
        except Exception as e:
            QMessageBox.warning(
                self,
                _lbl("同步冲突"),
                f'{_lbl("无法打开同步冲突窗口：")}\n{e}',
            )
        finally:
            self._v2_refresh_conflict_badge()

    def _v2_show_dead_queue(self) -> None:
        """打开「同步失败」面板(死队列): 列出卡死改动 + 失败真因 + 重试全部。S4。"""
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return
        try:
            from costflow.views.dead_queue_dialog import DeadQueueDialog

            DeadQueueDialog(db, parent=self).exec()
        except Exception as e:
            QMessageBox.warning(self, "同步失败", f"无法打开同步失败窗口：\n{e}")
        finally:
            self._v2_refresh_conflict_badge()

    def _v2_show_cloud_jobs(self) -> None:
        """Open the staged business-api job inventory dialog for admins."""
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return
        try:
            from costflow.services.i18n import t
            from costflow.views.cloud_jobs_dialog import CloudJobsDialog

            CloudJobsDialog(
                db,
                getattr(self, "_costflow_cloud", None),
                parent=self,
            ).exec()
        except Exception as e:
            QMessageBox.warning(
                self,
                t("dlg.cloud_jobs.title"),
                t("dlg.cloud_jobs.open_failed").format(error=e),
            )

    def _v2_show_local_rescue(self) -> None:
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return
        try:
            from costflow.views.local_rescue_dialog import LocalRescueDialog

            who = "local"
            sess = getattr(self, "session", None)
            if sess is not None:
                who = getattr(sess, "username", None) or getattr(sess, "label", None) or "local"
            LocalRescueDialog(
                db,
                current_user=str(who),
                is_admin=bool(self._v2_is_admin_user()),
                parent=self,
            ).exec()
        except Exception as e:
            QMessageBox.warning(self, "本地数据救援", f"无法打开本地数据救援窗口：\n{e}")
        finally:
            self._v2_refresh_conflict_badge()

    def _v2_source_data_fingerprint(self) -> str:
        """C0(owner 2026-06-18「云端没变也频繁后台导入卡顿」): 派生源数据的廉价内容指纹。

        = 各源 ``flow_transactions`` 的 (行数:最大updated_at) + 手动拆分行(is_user_modified=1)的
        (行数:最大updated_at)。**任何真实内容变化**(新增/改/删一行, 或某行被改时 updated_at 自增)
        都会让指纹变; 同步把**相同**的行又写一遍(开机 converge 全量重拉 / 别机 ping-pong)则指纹不变。
        后台同步完成据此判断「要不要真重导」: 指纹没变 = 跳过重导(不卡 UI); 一变立即重导(正确>快)。
        取不到 → 返回 ``""``(与上次非空指纹不同 → 照常重导, 宁可多导不可漏)。"""
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return ""
        try:
            parts = []
            for r in db.fetchall_ro(
                "SELECT source_key, COUNT(*) AS n, COALESCE(MAX(updated_at),'') AS m "
                "FROM flow_transactions GROUP BY source_key ORDER BY source_key"
            ):
                parts.append(f"{r['source_key']}:{r['n']}:{r['m']}")
            sr = db.fetchone_ro(
                "SELECT COUNT(*) AS n, COALESCE(MAX(updated_at),0) AS m "
                "FROM split_rows WHERE is_user_modified=1"
            )
            parts.append(f"split:{(sr['n'] if sr else 0)}:{(sr['m'] if sr else 0)}")
            return "|".join(parts)
        except Exception:
            return ""

    # 各类主数据 → 其镜像表(同步下来变更检测用)。
    # 修#4 A.2(对抗审查漏洞#4·2026-06-24): 'project' 必含 cloud_project_mapping(项目别名映射)。
    # 它是识别输入(split_cache._master_data_fingerprint 已计入), 但这里原先漏了 → 别机加项目别名
    # (写 cloud_project_mapping)+同 sync 拉新流程行时, master_changed 对 'project' 为空 → 走窄化重拆
    # → 受新别名影响的其余流程停在旧识别直到重启。补上后: 别名变 → master_changed 含 'project'(∈
    # recog_inputs)→ _v2_on_background_sync_finished 退回全量重拆全部按新别名重识别, 闭合滞后。
    _V2_MASTER_TABLES = {
        "project": ("cloud_project_master", "cloud_project_profile", "cloud_project_mapping"),
        "vendor": ("cloud_vendor_master", "cloud_vendor_mapping"),
        "cost_code_dict": ("cloud_cost_code_dict",),
        "contract": (
            "cloud_contract_ledger",
            "cloud_contract_ledger_lines",
            "cloud_contract_row_overrides",
        ),
        "budget": ("cloud_project_budget_versions",),
        "worker": ("cloud_worker_master",),
    }

    def _v2_master_data_fingerprints(self) -> dict:
        """C3+ Stage A(信息数据网络): 每类主数据的廉价内容指纹(count:max(updated_at))。

        供后台同步完成后判断「哪类主数据变了」→ 沿依赖链传播重识别, 关闭「别机改主数据(供应商/项目/科目/
        合同/预算/工人), 本机流程仍显旧识别直到重启」的同步滞后 bug(owner #3 红线)。取不到 → 空(与上次不同
        → 照常传播, 宁可多传不可漏)。"""
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return {}
        out = {}
        for etype, tbls in self._V2_MASTER_TABLES.items():
            parts = []
            for t in tbls:
                try:
                    r = db.fetchone_ro(
                        f"SELECT COUNT(*) AS n, COALESCE(MAX(updated_at),'') AS m FROM {t}"
                    )
                    parts.append(f"{t}:{r['n']}:{r['m']}" if r else f"{t}:0:")
                except Exception:
                    parts.append(f"{t}:err")
            out[etype] = "|".join(parts)
        return out

    def _v2_schedule_master_propagation(self, entity_types) -> None:
        """C3+ Stage A: 防抖调度「主数据变更 → 沿依赖链传播重识别」(累积类型, 停手 ~400ms 跑一次)。"""
        pending = getattr(self, "_v2_pending_master_propagation", None)
        if pending is None:
            pending = set()
            self._v2_pending_master_propagation = pending
        pending.update(entity_types or ())
        if not pending:
            return
        try:
            from PyQt6.QtCore import QTimer
        except Exception:  # 无 Qt → 直接同步跑
            self._v2_run_master_propagation()
            return
        t = getattr(self, "_v2_master_propagation_timer", None)
        if t is None:
            t = QTimer(self)
            t.setSingleShot(True)
            t.timeout.connect(self._v2_run_master_propagation)
            self._v2_master_propagation_timer = t
        t.start(400)

    def _v2_run_master_propagation(self) -> None:
        """防抖到点: 沿依赖链重算受影响的识别/匹配/rollup。**复用与「重算」完全相同的现成函数**, 故传播结果
        == 全量重算(对照校验等于, 绝不滞后/算错); 手改行沿用 #19 护栏不被覆盖。跑完更新主数据指纹防重复传播。

        Stage A 保守: 按变化的主数据类型沿其依赖链全量重识别(项目/供应商/科目→重识别未识别流程; 合同/预算/工人
        →重算聚合)。Stage C 再按具体变化点收窄受影响集。"""
        # 修#6(bug#2): 暂停期间到点也不跑(防抖 timer 可能在暂停前已起)→ **保留** _v2_pending_master_propagation
        # 不清, 解除暂停时由 _v2_unpause_recompute 补做。这是 schedule 处闸的安全网(覆盖"暂停前已起 timer")。
        if getattr(self, "_v2_recompute_paused", False):
            return
        types = set(getattr(self, "_v2_pending_master_propagation", None) or ())
        self._v2_pending_master_propagation = set()
        if not types:
            return
        try:
            # 科目字典变 → 重识别 码/合同/预算/工人(_v2_reload_cost_code_index 内部都做)。
            if "cost_code_dict" in types and hasattr(self, "_v2_reload_cost_code_index"):
                self._v2_reload_cost_code_index()
            # 项目/供应商变 → 重建索引 + 重识别未识别流程/供应商(C2 的方法, 沿依赖链到合同/成本汇总)。
            if (types & {"project", "vendor"}) and hasattr(
                self, "_v2_rerecognize_after_master_change"
            ):
                self._v2_rerecognize_after_master_change()
            # ★审计 A2(2026-06-21): 合同/工人主数据变(别机同步或本地改)→ 必须先**向合同对齐+重识别并落库**,
            # 否则流程 recognized_cost_code 停在与合同不同的兄弟码上 → 承诺与实付落两键被 max 各算一次 = 已发生
            # 双计(且明细走引擎已对齐、合计走 DB 读旧码 → 明细≠合计)。旧实现只 _v2_recalc_and_refresh 纯聚合,
            # 不重对齐 → 此双计在台账同步后悄悄出现。预算变不影响识别码, 仍只需纯聚合。
            if (types & {"contract", "worker"}) and hasattr(self, "_v2_realign_flows_to_contracts"):
                self._v2_realign_flows_to_contracts()
            # 合同/预算/工人变 → 重算聚合(合同匹配/预算/工人码在 build 时现算, 经 _v2_mark_db_dirty 失效)。
            if (types & {"contract", "budget", "worker"}) and hasattr(
                self, "_v2_recalc_and_refresh"
            ):
                self._v2_recalc_and_refresh()
        except Exception as e:  # noqa: BLE001 — 传播失败不应中断
            print(f"_v2_run_master_propagation warning: {e}")
        try:
            self._v2_loaded_master_fingerprints = self._v2_master_data_fingerprints()
        except Exception:
            pass
        if hasattr(self, "_v2_refresh_grid"):
            self._v2_refresh_grid()

    def _v2_on_background_sync_started(self) -> None:
        """A2(#11/#12): 开机自动对齐(converge)开始 → 状态栏提示「正在从云端同步数据…」。

        新机首次要拉 3 万流程+4 万拆分, 期间界面是空的; 给个明确提示, 用户不会误以为「没数据/没同步」。
        提示在 ``_v2_on_background_sync_finished`` 里清除(同步完成即换成结果或清空)。"""
        try:
            self.statusBar().showMessage("正在从云端同步数据…（首次较久，请稍候）", 0)
            self._v2_sync_status_active = True
        except Exception:
            pass

    def _v2_on_background_sync_failed(self, _msg: str = "") -> None:
        """A2: 后台同步/对齐失败也要清掉「正在从云端同步…」提示(否则卡在屏上)。"""
        if getattr(self, "_v2_sync_status_active", False):
            try:
                self.statusBar().clearMessage()
            except Exception:
                pass
            self._v2_sync_status_active = False

    @staticmethod
    def _v2_sync_count(d, *keys) -> int:
        """从 push/pull 结果里把若干计数键相加; source_applied 是 list 按长度计。容错: 缺键/非字典→0。"""
        total = 0
        if not isinstance(d, dict):
            return 0
        for k in keys:
            v = d.get(k)
            if isinstance(v, (list, tuple)):
                total += len(v)
            else:
                try:
                    total += int(v or 0)
                except (TypeError, ValueError):
                    pass
        return total

    def _v2_show_sync_direction(self, push, pull) -> None:
        """S1(报障 #3): 把「正在导入」笼统提示拆成 ⬆上传 / ⬇下载 两个方向, 短暂显示在状态栏。

        ⬆上传 = 本机改动推上云(推/删/单元格); ⬇下载 = 别人改动拉下来(应用/手改拆分行/整批源/单元格)。
        都为 0(空转, 绝大多数 tick)→ 不刷屏(保持安静)。纯展示, 不动任何同步数据。"""
        try:
            up = self._v2_sync_count(push, "pushed", "deleted", "cell_state")
            down = self._v2_sync_count(
                pull, "applied", "split_applied", "source_applied", "cell_state"
            )
            if up <= 0 and down <= 0:
                return  # 空转: 不打扰
            parts = []
            if up > 0:
                parts.append(f"⬆ 上传 {up}")
            if down > 0:
                parts.append(f"⬇ 下载 {down}")
            self.statusBar().showMessage("云端同步：" + " · ".join(parts), 5000)
        except Exception:  # noqa: BLE001 — 纯展示, 失败绝不连累同步/界面
            pass

    def _v2_on_background_sync_finished(self, result=None) -> None:
        """后台定时同步结束后回到 UI 线程: 刷新冲突角标; 若拉到他人导入的新源数据则整批重拆 + 刷新。

        M4.3: ``SyncEngine.pull`` 把别机导入的源数据整批替换进本地后, 会在结果里报 ``source_applied``
        (变了哪几个源)。派生的拆分/识别此时已过时 → 在 UI 线程触发一次 ``load_default_excel``
        (与本机导入后同款的「重拆 + 刷新」, 内部拆分走后台 worker, 不卡界面)。"""
        self._v2_refresh_conflict_badge()
        # A2: 清掉「正在从云端同步…」提示(若曾显示)。
        if getattr(self, "_v2_sync_status_active", False):
            try:
                self.statusBar().clearMessage()
            except Exception:
                pass
            self._v2_sync_status_active = False
        try:
            pull = (result.get("pull") or {}) if isinstance(result, dict) else {}
            push = (result.get("push") or {}) if isinstance(result, dict) else {}
            # S1(同步重做): 把「正在导入」这一团笼统状态**拆成上行/下行**, owner 一眼看清这轮到底在
            # ⬆上传自己的改动 还是 ⬇下载别人的改动(报障 #3)。只在真有动静时短暂提示, 空转不刷屏。
            self._v2_show_sync_direction(push, pull)
            # D3(#8 收尾): 云端同步拉到新主数据(applied>0, 含 cloud_project_master 的项目名)→ 让导航/
            # 标题的项目名缓存失效, 下次取即显最新名字(名字本就在, 失效=刷新即显, 零风险)。
            if pull.get("applied") or pull.get("source_applied") or pull.get("split_applied"):
                self._nav_pid_names_cache = None
            # C3+ Stage A(信息数据网络): 主数据(供应商/项目/科目/合同/预算/工人)**同步下来**时, 沿依赖链
            # 传播重识别 → 关闭「别机改主数据, 本机流程仍显旧识别直到重启」的同步滞后 bug(owner #3 红线)。
            # 按各类指纹比对, 变了哪类传播哪类(防抖)。首次(开机后第一次同步)只记基线不传播。
            # ★先于源重拆探测+调度: 这样即便源是 ping-pong 回写(指纹没变, 下方提前 return)主数据传播也不漏。
            master_changed: set = set()
            had_master_baseline = False
            try:
                cur_m = self._v2_master_data_fingerprints()
                prev_m = getattr(self, "_v2_loaded_master_fingerprints", None)
                if prev_m is None:
                    self._v2_loaded_master_fingerprints = cur_m  # 首次只记基线、不传播
                else:
                    had_master_baseline = True
                    master_changed = {et for et, fp in cur_m.items() if fp != prev_m.get(et)}
                    if master_changed:
                        self._v2_loaded_master_fingerprints = cur_m
                        # 修#6(bug#2·暂停重算 escape hatch): 暂停期间**不调度**主数据传播(它会重识别/重对齐/
                        # 重算 = owner 报"暂停也卡"的根)。仅累积待办类型、不起 timer; 解除暂停时由
                        # _v2_unpause_recompute 一次性补做(复用 _v2_pending_master_propagation, 不丢变更)。
                        if getattr(self, "_v2_recompute_paused", False):
                            _p = getattr(self, "_v2_pending_master_propagation", None)
                            if _p is None:
                                _p = set()
                                self._v2_pending_master_propagation = _p
                            _p.update(master_changed)
                        else:
                            self._v2_schedule_master_propagation(master_changed)
            except Exception as e:  # noqa: BLE001 — 传播探测失败不连累角标
                print(f"master propagation detect warning: {e}")

            # 审计 #9 修(B 端拉新不刷视图): off_process_cost / cost_code_override / custom_cell_value
            # 这几张表既不在 _V2_MASTER_TABLES(不走主数据传播)、也非 source/split(不走整套重导)→ 别机改了
            # 这些、本机 pull 应用后, 科目/成本汇总/报告/付款的动态成本仍显旧值, 要手动切视角/重启才更新。
            # 轻量补刷(_v2_recalc_and_refresh: 纯聚合重算, **绝不重拆**)。仅当本 tick 不会因源数据变而走整套
            # load_default_excel(那已是超集刷新)时才补, 避免双刷; 暂停重算期间不动(解除/切视角时自会算清)。
            try:
                aux_ents = set(pull.get("applied_entities") or ())
                will_reload_source = bool(pull.get("source_applied") or pull.get("split_applied"))
                if (
                    aux_ents & {"off_process_cost", "cost_code_override", "custom_cell_value"}
                    and not will_reload_source
                    and not getattr(self, "_v2_recompute_paused", False)
                    and hasattr(self, "_v2_recalc_and_refresh")
                ):
                    self._v2_recalc_and_refresh()
            except Exception as e:  # noqa: BLE001 — 辅助刷新失败不连累其余
                print(f"#9 辅助视图刷新警告: {e}")

            # v28(全量上云 Part2): 拉到别机的源数据(source_applied)或手动拆分行(split_applied)→ 都需要
            # 重载/重水合: 走与本机导入同款的 load_default_excel(cache 新鲜则只从 DB 重 hydrate 含拉来的
            # 手动行, 不重拆), 再刷新各视图。否则别机改的拆分行要重启 app 才看得到。
            applied = pull.get("source_applied") or pull.get("split_applied")
            # 修#6(用户逃生舱): 主动「暂停重算」期间, 同步拉到的新源不立即重导(那是最重的
            # load_default_excel, 整 UI 空白)。数据已落本地 DB, 只标记待办; 恢复(再点按钮 / 切视角 /
            # 立即重算)时由 _v2_run_pending_source_reload 一次性补做, 不丢任何新数据。
            if applied and getattr(self, "_v2_recompute_paused", False):
                self._v2_source_reload_pending = True
                return
            if applied and not getattr(self, "_v2_source_reload_in_progress", False):
                # ★对抗审查(2026-06-23, 红线): 更新后强制完整重算未完成前, 不立即重导同步拉来的新源——
                # 重导会替换拆分引擎、与重算 worker 半写 split_rows 打架, 还会经 _on_v2_loaded 起第二个
                # worker 抢先消费「完整重算完成」标志而提前记错版本。改为标记待办, 待重算完成/失败后
                # (_on_split_precompute_finished/_failed → _v2_run_pending_source_reload)再补一次重导。
                if getattr(self, "_v2_full_recompute_in_flight", False):
                    self._v2_source_reload_pending = True
                    return
                # C0: 同步虽报「应用了行」, 但若派生源数据指纹与「已加载」的完全一致(典型: 开机 converge
                # 全量重拉把同样的行又写一遍 / 别机 ping-pong 回写相同内容)→ 跳过重导, 不卡 UI。
                # 指纹一变(真有新增/改/删)立即重导显示最新(正确>快)。首次(prev=None)照常重导。
                fp = self._v2_source_data_fingerprint()
                prev = getattr(self, "_v2_loaded_source_fingerprint", None)
                if prev is not None and fp == prev:
                    return  # 内容没变 → 不重导(角标已刷、同步提示已清、主数据传播已在上方调度)
                # C3+ Stage B(信息数据网络): 仅当本次同步是「源流程内容变化」且**未改动识别输入主数据**
                # (项目/供应商/科目字典)、且已有主数据基线时, 设提示 → 只重拆变化来源的记录(未变来源的拆分
                # 与全量逐字节相同)。识别输入也变了 / 首次同步无基线 → 不设提示 → 退回全量重拆(全量用当前
                # 索引重识别, 不滞后)。提示由 _maybe_start_split_precompute 读后即清(一次性消费)。
                src_applied = [s for s in (pull.get("source_applied") or []) if s]
                # 审计 A2: contract/worker 也是「识别码输入」(向合同对齐 / 工种码)。若它们随本次同步变了,
                # 不能走 Stage B 窄化(只重拆变化来源), 必须全量重拆重对齐, 否则受新合同/工种影响的其余流程
                # 停在旧码 → 双计。(contract-only 无源变时本方法上方 fp 早退, 由 master 传播路径兜底。)
                recog_inputs = {"project", "vendor", "cost_code_dict", "contract", "worker"}
                if src_applied and had_master_baseline and not (master_changed & recog_inputs):
                    self._v2_sync_changed_sources = set(src_applied)
                else:
                    self._v2_sync_changed_sources = None
                self._v2_source_reload_in_progress = True
                try:
                    self.load_default_excel(startup=True, allow_during_refresh=True)
                    self._v2_loaded_source_fingerprint = self._v2_source_data_fingerprint()
                finally:
                    self._v2_source_reload_in_progress = False
        except Exception as e:  # noqa: BLE001 — 重载失败不连累角标刷新
            print(f"M4.3 源数据重载警告: {e}")

    # ---- 修#6: 暂停重算 用户逃生舱 ----
    def _v2_toggle_recompute_pause(self) -> None:
        """切换「暂停重算」。暂停=只停界面重算/重画(_v2_refresh_grid / _v2_refresh_all_views /
        同步重导 全短路); 编辑写库 + sync_queue 入队 + 推/拉云端 + 审计 全照常。恢复=一次性把
        暂停期间积累的同步重导 + 视图刷新算清, 看到当前 DB 最新真实状态。数据 100% 安全(只暂停显示层)。"""
        if getattr(self, "_v2_recompute_paused", False):
            self._v2_unpause_recompute(do_refresh=True)
        else:
            self._v2_recompute_paused = True
            self._v2_update_pause_ui()

    def _v2_force_recompute_now(self) -> None:
        """「立即重算」菜单: 解除暂停(若在暂停)并强制把当前数据完整算一遍刷新一次。
        非暂停时也可用作「手动强制刷新」。"""
        self._v2_unpause_recompute(do_refresh=True)

    def _v2_unpause_recompute(self, do_refresh: bool = True) -> None:
        """解除暂停的单一入口(供按钮 / 立即重算 / 切视角 共用)。

        先补做暂停期间被推迟的「同步拉到新源」的重导(它内部会重拆 + 刷新, 不丢新数据),
        再按需做一次完整视图刷新。``do_refresh=False`` 给「切视角」用——切换流程本身随后会刷新新视角,
        不必在这里多刷一次。"""
        self._v2_recompute_paused = False
        self._v2_update_pause_ui()
        # 修#6(bug#2): 补做暂停期间累积的主数据传播(重识别/重对齐/重算)。复用 schedule(起防抖 timer,
        # 与正常路径同款 → 结果与从不暂停逐字节一致, 幂等)。源重导在下方另行补做; 两者皆 gen 守卫幂等。
        try:
            _pend_master = set(getattr(self, "_v2_pending_master_propagation", None) or ())
            if _pend_master:
                self._v2_schedule_master_propagation(_pend_master)
        except Exception as e:  # noqa: BLE001 — 补传播失败不连累恢复
            print(f"resume master propagation warning: {e}")
        reloaded = False
        try:
            if getattr(self, "_v2_source_reload_pending", False) and hasattr(
                self, "_v2_run_pending_source_reload"
            ):
                self._v2_run_pending_source_reload()  # 内部 load_default_excel → 重拆 + 刷新
                reloaded = True
        except Exception as e:  # noqa: BLE001 — 补重导失败不连累恢复
            print(f"resume recompute reload warning: {e}")
        pending = bool(getattr(self, "_v2_pending_refresh", False))
        self._v2_pending_refresh = False
        if do_refresh and not reloaded and pending:
            try:
                # 无参 = 与所有正常编辑路径同款(让 _v2_refresh_grid 用当前 v2 记录源重建);
                # 不传 self.filtered_records(那是 v1 旧属性, v2 下为空 → 主网格会被清空)。
                self._v2_refresh_all_views()
            except Exception as e:  # noqa: BLE001
                print(f"resume recompute refresh warning: {e}")

    # ---- 修#11: 「上级完整行」弹窗内自动批量编辑 ----
    def _v2_enter_batch_edit_dialog(self, dlg) -> None:
        """登记一个「上级完整行」类弹窗进入批量编辑模式。

        期间(计数>0)用户在弹窗里改任何一格: 正常写库 + 入 sync_queue + 推拉云端, 但 _v2_refresh_all_views
        短路只记 pending(不重算主网格/其它弹窗/本弹窗)。弹窗 ``finished`` 时递减计数, 全关(归零)且这期间
        有积累改动 → 一次性完整刷新一次。flag COSTFLOW_BATCH_EDIT_DIALOG_PAUSE=0 时是 no-op(退回老行为:
        每次编辑都全量 refresh)。``finished`` 在已有「从列表移除」槽之后连接, 故刷新时本弹窗已不在列表。"""
        import os as _os

        if _os.environ.get("COSTFLOW_BATCH_EDIT_DIALOG_PAUSE", "1") == "0":
            return
        self._v2_batch_edit_dialog_count = getattr(self, "_v2_batch_edit_dialog_count", 0) + 1
        try:
            dlg.finished.connect(lambda _=None: self._v2_exit_batch_edit_dialog())
        except Exception as e:  # noqa: BLE001 — 连接失败不影响弹窗本身
            print(f"batch-edit dialog register warning: {e}")

    def _v2_exit_batch_edit_dialog(self) -> None:
        """弹窗关闭: 递减批量编辑计数; 归零且期间有积累改动 → 一次性完整刷新。"""
        self._v2_batch_edit_dialog_count = max(
            0, getattr(self, "_v2_batch_edit_dialog_count", 0) - 1
        )
        if self._v2_batch_edit_dialog_count == 0 and getattr(self, "_v2_pending_refresh", False):
            self._v2_pending_refresh = False
            try:
                # 无参 = 与所有正常编辑路径同款(v2 记录源); 不传 self.filtered_records(v1 旧属性, v2 空)。
                self._v2_refresh_all_views()
            except Exception as e:  # noqa: BLE001 — 收尾刷新失败不连累关窗
                print(f"batch-edit dialog flush refresh warning: {e}")

    def _v2_update_pause_ui(self) -> None:
        """同步「暂停重算」按钮外观 + 状态栏常驻提示。"""
        paused = getattr(self, "_v2_recompute_paused", False)
        btn = getattr(self, "_v2_pause_btn", None)
        if btn is not None:
            btn.setText("🟠 已暂停重算" if paused else "暂停重算")
            btn.setStyleSheet(
                "QToolButton{background:#F59E0B;color:white;font-weight:bold;"
                "border-radius:4px;padding:2px 8px;}"
                if paused
                else ""
            )
            btn.setToolTip(
                "已暂停界面重算 — 改动照常保存和同步, 视图停在暂停那一刻。点这里或切换视角即恢复并一次性算清。"
                if paused
                else "暂停界面重算/重画(数据照常保存和同步)。卡住时点一下界面立刻不卡; "
                "再点一下或切换视角即恢复并把这期间的改动一次性算清。"
            )
        try:
            if paused:
                self.statusBar().showMessage(
                    "🟠 已暂停重算 — 改动正常保存和同步, 视图是陈旧的; 点「已暂停重算」或切视角即重算"
                )
            elif getattr(self, "_v2_pause_status_active", False):
                self.statusBar().clearMessage()
        except Exception:
            pass
        self._v2_pause_status_active = paused

    def _v2_show_restore_preview(self) -> None:
        """§5.5 数据恢复: 选项目 + 时间点(本地快照)→ 预览会改哪些行 → 勾选 + 输项目名确认 → 执行恢复
        (经集中闸前向写 + 入队 LWW 传播)。执行恢复按**项目写权限**放行(决策③)。"""
        from costflow.services.i18n import label as _lbl

        db = getattr(self, "_costflow_db", None)
        if db is None:
            return
        try:
            import os

            from costflow.paths import state_dir
            from costflow.views.restore_dialog import RestoreDialog

            cache_dir = os.path.join(state_dir(self.script_dir()), "auto_cache")
            dlg = RestoreDialog(
                db, cache_dir, user_id=self._current_user_id(), parent=self
            )
            dlg.restored.connect(self._v2_recalc_and_refresh)  # 恢复改了数据 → 刷新主界面
            dlg.exec()
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(
                self,
                _lbl("数据恢复"),
                f'{_lbl("无法打开数据恢复窗口：")}\n{e}',
            )

    def _v2_show_reconcile(self) -> None:
        """C 数据对账: 本机 vs 云端逐表行数体检(仅管理员)。"""
        from costflow.services.i18n import label as _lbl

        cloud = getattr(self, "_costflow_cloud", None)
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return
        if cloud is None or not getattr(cloud, "is_configured", False):
            QMessageBox.information(self, _lbl("数据对账"), _lbl("尚未连接服务器，无法对账。"))
            return
        if not getattr(cloud, "is_logged_in", False):
            QMessageBox.information(self, _lbl("数据对账"), _lbl("请先登录云端账号再对账。"))
            return
        try:
            from costflow.views.reconcile_dialog import ReconcileDialog

            ReconcileDialog(cloud, db, parent=self).exec()
        except Exception as e:
            QMessageBox.warning(
                self,
                _lbl("数据对账"),
                f'{_lbl("无法打开对账窗口：")}\n{e}',
            )

    def _v2_on_update_check(self, info) -> None:
        """硬化 A4: 后台更新检查结果回 UI 线程。版本过旧 → 切只读 + 提示; 有新版 → 提醒一次。"""
        try:
            supported = getattr(info, "supported", True)
            latest = getattr(info, "latest_version", "") or ""
            current = getattr(info, "current_version", "") or ""
            floor = getattr(info, "min_supported_version", "") or ""
            available = getattr(info, "available", False)
            grace_expired = getattr(info, "offline_grace_expired", False)
        except Exception:
            return
        # ★离线宽限期已过(owner 2026-06-23: 7天): 强制只读 + 弹窗带「重试」按钮。这种情况通常是
        # 网长期不通(出差/网断), 拿不到最新版信息也判不出受不受支持 → 退回只读, 等用户联网再放开。
        # 对抗 review H3: 加 Retry 按钮(原来只 OK), 让用户接入网后无需重启即可解锁。
        if grace_expired:
            from PyQt6.QtWidgets import QMessageBox

            self._costflow_readonly_reason = "已超过 7 天未连接更新服务器，无法确认版本是否最新。"
            try:
                self.setWindowTitle(self.windowTitle().split("  —")[0] + "  —（只读·离线超期）")
            except Exception:
                pass
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle("请联网")
            box.setText(
                "已超过 7 天未能连上更新服务器，无法确认您的版本是否为最新。\n\n"
                "已进入只读模式：可以查看，但无法编辑或保存。\n"
                "请接入网络后点「重试」，或稍后会每 4 小时自动重试。"
            )
            btn_retry = box.addButton("重试", QMessageBox.ButtonRole.AcceptRole)
            box.addButton("我知道了", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_retry)
            box.exec()
            if box.clickedButton() is btn_retry:
                # 用户点重试 → 立刻再跑一遍 check_async; 成功(联网)→ 周期 timer 那条同样会清 readonly。
                try:
                    chk = getattr(self, "_costflow_update_checker", None)
                    if chk is not None:
                        chk.check_async()
                except Exception:
                    pass
            return
        if not supported:
            # ★强制更新闸(owner 2026-06-23): 版本低于服务器要求的最低版(min_supported)→ 旧版本可能用
            # 错误的旧逻辑计算, 故**强制更新才能继续使用**。但**带只读兜底, 绝不把人锁死在财务数据外**:
            # 无可用更新包 / 更新下载失败 / 换码失败 → 退回只读(可看不可改)。触发由 owner 控制: 发改了
            # 计算逻辑的版本时在 manifest 设 min_supported_version; 平时不设=不强制。
            self._v2_force_update_or_readonly(info)
            return
        # 受支持: 解除可能存在的旧只读态(用户更新后重开/服务器降低门槛/网恢复后周期复检通过)。
        self._costflow_readonly_reason = None
        # 同时清掉窗口标题里残留的「(只读·...)」后缀(grace_expired 那条会设)。
        try:
            self.setWindowTitle(self.windowTitle().split("  —（只读")[0])
        except Exception:
            pass
        if available and not self._costflow_update_notified:
            self._costflow_update_notified = True
            notes = getattr(info, "notes", "") or ""
            extra = f"\n\n更新内容：\n{notes}" if notes else ""
            reply = QMessageBox.question(
                self,
                "发现新版本",
                f"发现新版本 {latest}（当前 {current}）。是否立即更新？\n"
                "（只下载更新的代码，约几十 MB；不会重下翻译模型，也不会动你的数据。"
                "更新完成后软件会自动重启。）" + extra,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self._v2_start_update_download(info)

    def _v2_on_update_check_failed(self, msg: str) -> None:
        """更新检查失败(读不到清单/离线/没配地址)→ 安静降级, 绝不锁只读、不打扰。"""
        print(f"update check skipped: {msg}")

    def _v2_enter_readonly_old_version(self, current: str, floor: str) -> None:
        """兜底: 进入只读模式(可看不可改)。用于「强制更新」但更新不可行时, 绝不把人锁死在数据外。"""
        self._costflow_readonly_reason = f"当前版本 {current}，服务器要求至少 {floor}。"
        try:
            self.setWindowTitle(self.windowTitle().split("  —")[0] + "  —（只读·版本过旧）")
        except Exception:
            pass

    def _v2_force_update_or_readonly(self, info) -> None:
        """★强制更新闸(owner 2026-06-23): 版本过旧(低于 min_supported)→ 必须更新才能继续使用,
        否则退出; 但**带只读兜底**, 任一更新不可行的情形都退回只读, 绝不彻底锁死。"""
        import sys as _sys

        from PyQt6.QtWidgets import QApplication, QMessageBox

        current = getattr(info, "current_version", "") or ""
        floor = getattr(info, "min_supported_version", "") or ""
        latest = getattr(info, "latest_version", "") or ""
        has_pkg = bool(getattr(info, "url", "") and getattr(info, "sha256", ""))
        # 兜底①: 非打包(源码)运行无法换码 / 清单没给可用更新包 → 退回只读, 不锁死。
        if not getattr(_sys, "frozen", False) or not has_pkg:
            self._v2_enter_readonly_old_version(current, floor)
            QMessageBox.warning(
                self,
                "软件版本过旧",
                f"您的版本（{current}）过旧（服务器要求至少 {floor}），且暂无可用的自动更新包。\n\n"
                "已进入只读模式：可以查看，但无法编辑或保存。请尽快更新到最新版。",
            )
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("必须更新")
        box.setText(
            f"您的版本（{current}）过旧，可能使用了已被修正的旧计算逻辑。\n"
            f"必须更新到最新版（{latest}）才能继续使用。\n\n"
            "现在更新吗？（选「退出软件」将关闭；若更新失败会自动退回只读模式，绝不会锁住您的数据。）"
        )
        btn_update = box.addButton("立即更新", QMessageBox.ButtonRole.AcceptRole)
        btn_exit = box.addButton("退出软件", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(btn_update)
        box.exec()
        if box.clickedButton() is btn_exit:
            QApplication.quit()
            return
        self._v2_start_forced_update(info)

    def _v2_log_update_apply_shutdown(self, msg: str) -> None:
        try:
            from costflow.services.velopack_bridge import log_update_phase

            log_update_phase(msg)
        except Exception:
            pass

    def _v2_stop_worker_for_update_apply(self, worker, label: str, *, wait_ms: int = 1500) -> None:
        if worker is None:
            return
        for method_name in ("stop", "cancel", "request_abort", "requestInterruption"):
            method = getattr(worker, method_name, None)
            if not callable(method):
                continue
            try:
                method()
            except Exception as e:  # noqa: BLE001
                self._v2_log_update_apply_shutdown(
                    f"update_shutdown {label}.{method_name}_failed {type(e).__name__}: {e}"
                )
        wait = getattr(worker, "wait", None)
        if not callable(wait):
            return
        try:
            is_running = getattr(worker, "isRunning", None)
            should_wait = True
            if callable(is_running):
                should_wait = bool(is_running())
            if should_wait:
                wait(int(wait_ms))
            if callable(is_running) and is_running():
                self._v2_log_update_apply_shutdown(f"update_shutdown {label}_still_running")
            else:
                self._v2_log_update_apply_shutdown(f"update_shutdown {label}_stopped")
        except Exception as e:  # noqa: BLE001
            self._v2_log_update_apply_shutdown(f"update_shutdown {label}.wait_failed {type(e).__name__}: {e}")

    def _v2_prepare_for_update_apply(self, phase: str) -> None:
        phase = str(phase or "update")
        self._v2_log_update_apply_shutdown(f"update_shutdown start ({phase})")
        try:
            self._v2_stop_presence()
        except Exception:
            pass
        try:
            timer = getattr(self, "refresh_reload_timer", None)
            if timer is not None and hasattr(timer, "stop"):
                timer.stop()
        except Exception:
            pass
        try:
            driver = getattr(self, "_costflow_sync_driver", None)
            if driver is not None:
                driver.stop()
                from costflow.services.business_api_read_models import (
                    business_api_read_models_enabled,
                )

                if not (
                    self._costflow_db is not None
                    and business_api_read_models_enabled(self._costflow_db)
                ):
                    driver.push_now_bounded()
        except Exception as e:  # noqa: BLE001
            self._v2_log_update_apply_shutdown(f"update_shutdown sync_failed {type(e).__name__}: {e}")
        try:
            self._v2_flush_active_filters()
            cache = getattr(self, "_costflow_cache", None)
            if cache is not None:
                cache.snapshot()
                cache.stop()
        except Exception as e:  # noqa: BLE001
            self._v2_log_update_apply_shutdown(f"update_shutdown cache_failed {type(e).__name__}: {e}")
        for attr in ("download_active", "lark_refresh_active", "ramp_refresh_active"):
            try:
                setattr(self, attr, False)
            except Exception:
                pass
        try:
            self.refresh_pending = set()
        except Exception:
            pass
        for attr_name in (
            "worker",
            "excel_worker",
            "lark_refresh_worker",
            "ramp_refresh_worker",
            "recalculate_worker",
            "_costflow_load_worker",
            "_split_precompute_worker",
            "_data_source_import_worker",
            "_translation_worker",
            "_v2_ai_cost_worker",
            "_v2_ai_cost_batch_worker",
            "_v2_grid_build_worker",
            "_v2_footer_warm_worker",
        ):
            self._v2_stop_worker_for_update_apply(getattr(self, attr_name, None), attr_name)
        try:
            for source_key, source_worker in list((getattr(self, "source_refresh_workers", None) or {}).items()):
                self._v2_stop_worker_for_update_apply(
                    source_worker,
                    f"source_refresh_workers[{source_key}]",
                )
            self.source_refresh_workers = {}
        except Exception as e:  # noqa: BLE001
            self._v2_log_update_apply_shutdown(f"update_shutdown source_refresh_failed {type(e).__name__}: {e}")
        try:
            from costflow.services.ollama_runtime import stop_engine

            stop_engine()
        except Exception:
            pass
        try:
            self._v2_stop_running_qthreads_for_close()
        except Exception:
            pass
        try:
            db = getattr(self, "_costflow_db", None)
            if db is not None:
                db.checkpoint(truncate=True)
        except Exception as e:  # noqa: BLE001
            self._v2_log_update_apply_shutdown(f"update_shutdown checkpoint_failed {type(e).__name__}: {e}")
        self._v2_log_update_apply_shutdown(f"update_shutdown done ({phase})")

    def _v2_stop_running_qthreads_for_close(self) -> None:
        for attr_name in (
            "worker",
            "excel_worker",
            "lark_refresh_worker",
            "ramp_refresh_worker",
            "recalculate_worker",
            "_costflow_load_worker",
            "_data_source_import_worker",
            "_translation_worker",
            "_v2_ai_cost_worker",
            "_v2_ai_cost_batch_worker",
            "_v2_grid_build_worker",
            "_v2_footer_warm_worker",
        ):
            self._v2_stop_worker_for_update_apply(
                getattr(self, attr_name, None),
                f"close.{attr_name}",
                wait_ms=3000,
            )
        for source_key, source_worker in list(
            (getattr(self, "source_refresh_workers", None) or {}).items()
        ):
            self._v2_stop_worker_for_update_apply(
                source_worker,
                f"close.source_refresh_workers[{source_key}]",
                wait_ms=3000,
            )
        self.source_refresh_workers = {}

    def _v2_start_forced_update(self, info) -> None:
        """模态下载+换码(强制更新路径)。成功→推同步+退出让助手换码重启; 失败→退回只读(兜底)。"""
        from PyQt6.QtWidgets import QMessageBox, QProgressDialog

        from costflow.services.update_checker import UpdateDownloadWorker

        current = getattr(info, "current_version", "") or ""
        floor = getattr(info, "min_supported_version", "") or ""
        dlg = QProgressDialog("正在下载更新…", None, 0, 100, self)  # 无取消按钮: 强制
        dlg.setWindowTitle("必须更新")
        dlg.setWindowModality(Qt.WindowModality.ApplicationModal)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.setMinimumDuration(0)
        dlg.setValue(0)

        worker = UpdateDownloadWorker(info, self)
        self._costflow_update_worker = worker  # 保活

        def on_progress(done: int, total: int) -> None:
            if total > 0:
                dlg.setMaximum(100)
                dlg.setValue(int(done * 100 / total))
                dlg.setLabelText(f"正在下载更新… {done // (1 << 20)} / {total // (1 << 20)} MB")
            else:
                dlg.setMaximum(0)

        def on_finished(payload: str) -> None:
            # ★2026-06-25 升级"全程可见"根治(强制更新路径): 同 manual 路径 — 复用下载进度框 dlg,
            # 改文案"正在安装更新…"+不确定转圈, 一直显示到 os._exit; 退出瞬间 Velopack apply 窗
            # (--waitPid 已让它先画好)接管换码。失败退回只读(绝不锁死)。
            import os

            from costflow.services.velopack_bridge import log_update_phase

            dlg.setLabelText("正在安装更新，请稍候，完成后会自动重启，无需任何操作…")
            dlg.setRange(0, 0)  # 不确定模式: 持续转圈
            QApplication.processEvents()  # 让新文案立刻刷出来
            log_update_phase("on_finished installing_shown (forced)")
            self._v2_prepare_for_update_apply("forced")
            log_update_phase("on_finished sync_done (forced)")
            try:
                if getattr(worker, "is_velopack", False):
                    # Velopack 路径: spawn apply(本身不退出), 由下面 QTimer 延迟 os._exit
                    from costflow.services.velopack_bridge import vp_spawn_apply

                    vp_spawn_apply(payload, wait_pid=os.getpid(), silent=False)
                    log_update_phase("on_finished apply_spawned (forced)")
                else:
                    # ★必须 else: 拆开 spawn/exit 后不加 else 会让 Velopack 用户误走 Inno 老路。
                    from costflow.services.update_apply import (
                        current_exe_name,
                        current_install_dir,
                        stage_and_relaunch,
                    )

                    stage_and_relaunch(payload, current_install_dir(), current_exe_name())
            except Exception as e:  # noqa: BLE001 — 启动助手失败 → 退回只读(不锁死)
                dlg.close()
                self._v2_enter_readonly_old_version(current, floor)
                QMessageBox.warning(
                    self,
                    "更新失败",
                    f"启动更新助手失败：\n{e}\n\n已退回只读模式：可以查看，但无法编辑或保存。",
                )
                return

            # 固定 dwell: 下载框继续举着"正在安装更新…"几秒盖住 Velopack 进度窗启动, 再硬退出。
            def _do_exit() -> None:
                log_update_phase("on_finished os_exit (forced)")
                os._exit(0)  # 秒死本进程 → Update.exe 换码并重启到新版

            QTimer.singleShot(3500, _do_exit)

        def on_failed(msg: str) -> None:
            # ★兜底: 更新失败 → 退回只读(绝不锁死)。
            dlg.close()
            self._v2_enter_readonly_old_version(current, floor)
            QMessageBox.warning(
                self,
                "更新失败",
                f"更新未能完成：\n{msg}\n\n已退回只读模式：可以查看，但无法编辑或保存。"
                "请稍后重试更新（网络好时重开软件即会再次提示）。",
            )

        worker.progress.connect(on_progress)
        worker.finished.connect(on_finished)
        worker.failed.connect(on_failed)
        worker.start()
        dlg.exec()  # 模态阻塞, 跑本地事件循环让下载/信号进行

    def _v2_start_update_download(self, info) -> None:
        """一键更新: 下载更新包→校验→换码→重启(Phase 6)。仅打包(冻结)版可用。"""
        import sys as _sys

        from PyQt6.QtWidgets import QProgressDialog

        if not getattr(_sys, "frozen", False):
            QMessageBox.information(
                self,
                "自动更新",
                "自动更新仅在打包版（EXE）中可用；当前是源码运行。",
            )
            return
        from costflow.services.update_checker import UpdateDownloadWorker

        dlg = QProgressDialog("正在下载更新…", "取消", 0, 100, self)
        dlg.setWindowTitle("软件更新")
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.setMinimumDuration(0)
        dlg.setValue(0)

        worker = UpdateDownloadWorker(info, self)
        self._costflow_update_worker = worker  # 保活, 防被 GC

        def on_progress(done: int, total: int) -> None:
            if total > 0:
                dlg.setMaximum(100)
                dlg.setValue(int(done * 100 / total))
                dlg.setLabelText(f"正在下载更新… {done // (1 << 20)} / {total // (1 << 20)} MB")
            else:
                dlg.setMaximum(0)  # 不确定进度

        def on_finished(payload: str) -> None:
            # ★2026-06-25 升级"全程可见"根治: owner 报障"老版突然关闭, 没弹窗告知在更新, 空白十几秒"。
            # 不再弹"点确定后关闭"的 QMessageBox(它是空窗根因: 用户点确定到 os._exit 之间桌面裸露),
            # 也不新建窗口 —— 直接复用本就在屏的下载进度框 dlg: 改文案"正在安装更新…"+不确定转圈,
            # 一直显示到 os._exit。退出瞬间 Velopack apply 进度窗(--waitPid 已让它先画好)接管换码,
            # 新版起来由 PyInstaller 闪屏盖冷启动 → 全程零空窗。
            import os

            from costflow.services.velopack_bridge import log_update_phase

            dlg.setCancelButton(None)  # 安装阶段不可取消
            dlg.setLabelText("正在安装更新，请稍候，完成后会自动重启，无需任何操作…")
            dlg.setRange(0, 0)  # 不确定模式: 持续转圈, 不卡进度
            QApplication.processEvents()  # 让新文案立刻刷出来
            log_update_phase("on_finished installing_shown (manual)")
            self._v2_prepare_for_update_apply("manual")
            log_update_phase("on_finished sync_done (manual)")
            try:
                if getattr(worker, "is_velopack", False):
                    # Velopack 路径: spawn apply(本身不退出), 由下面 QTimer 延迟 os._exit
                    from costflow.services.velopack_bridge import vp_spawn_apply

                    vp_spawn_apply(payload, wait_pid=os.getpid(), silent=False)
                    log_update_phase("on_finished apply_spawned (manual)")
                else:
                    # ★必须 else: 拆开 spawn/exit 后 vp_spawn_apply 不再"永不返回",
                    # 不加 else 会让 Velopack 用户接着误走 Inno 老路 stage_and_relaunch。
                    from costflow.services.update_apply import (
                        current_exe_name,
                        current_install_dir,
                        stage_and_relaunch,
                    )

                    stage_and_relaunch(payload, current_install_dir(), current_exe_name())
            except Exception as e:  # noqa: BLE001 — 启动助手失败则提示并不退出, 数据安全
                dlg.close()
                QMessageBox.warning(self, "软件更新失败", f"启动更新助手失败：\n{e}")
                return

            # 固定 dwell: 下载框继续举着"正在安装更新…"几秒, 盖住 Velopack 进度窗启动+画窗,
            # 然后硬退出。退出瞬间 --waitPid 满足 → Velopack 窗已在屏并接管换码 → 零空窗。
            def _do_exit() -> None:
                log_update_phase("on_finished os_exit (manual)")
                os._exit(0)  # 秒死本进程 → Update.exe 换码并重启到新版

            QTimer.singleShot(3500, _do_exit)

        def on_failed(msg: str) -> None:
            dlg.close()
            QMessageBox.warning(self, "软件更新失败", f"更新未完成：\n{msg}")

        worker.progress.connect(on_progress)
        worker.finished.connect(on_finished)
        worker.failed.connect(on_failed)
        dlg.canceled.connect(dlg.close)  # 取消只关进度框(下载在后台线程, 尽力而为)
        worker.start()

    def _v2_manual_check_update(self) -> None:
        """手动「检查更新…」: 取清单地址(超管可现场填并存)→ 后台检查 → 复用 _v2_on_update_check。"""
        from costflow import __version__ as _ver
        from costflow.services.update_checker import UpdateCheckService, resolve_manifest_url

        url = resolve_manifest_url(self._costflow_db)
        if not url:
            is_admin = False
            try:
                is_admin = bool(self._v2_is_admin_user())
            except Exception:
                is_admin = False
            if not is_admin:
                QMessageBox.information(
                    self, "检查更新", "尚未配置更新服务器地址。请联系管理员设置。"
                )
                return
            from PyQt6.QtWidgets import QInputDialog

            text, ok = QInputDialog.getText(
                self,
                "检查更新",
                "请输入更新清单地址（manifest.json，放在你服务器上的）：",
            )
            if not ok or not str(text).strip():
                return
            url = str(text).strip()
            try:
                from costflow.db import SettingsDAO

                SettingsDAO(self._costflow_db).set("update.manifest_url", url)
            except Exception as e:  # noqa: BLE001
                print(f"save manifest url warning: {e}")

        self._costflow_update_notified = False  # 允许再次弹「发现新版」
        # ★手动检查也用 db 缓存路径(同启动检查), 离线 7 天宽限期共用一套缓存。
        svc = UpdateCheckService(str(_ver), url, parent=self, db=self._costflow_db)
        svc.checkFinished.connect(self._v2_on_update_check)
        svc.checkFinished.connect(
            lambda info: (
                None
                if getattr(info, "available", False)
                else QMessageBox.information(self, "检查更新", "已是最新版本（或服务器暂无更新）。")
            )
        )
        svc.checkFailed.connect(
            lambda m: QMessageBox.information(self, "检查更新", f"无法读取更新信息：\n{m}")
        )
        self._costflow_manual_update_checker = svc  # 保活
        svc.check_async()

    def _v2_user_management(self) -> None:
        from costflow.services.i18n import label as _lbl

        client = getattr(self, "_costflow_cloud", None)
        if client is None or not client.is_configured:
            QMessageBox.information(self, _lbl("用户管理"), _lbl("尚未连接服务器，无法管理用户。"))
            return
        from costflow.services.cloud_ai import build_gateway_client, load_gateway_url
        from costflow.views.user_management_dialog import UserManagementDialog

        gw = None
        if load_gateway_url(self._costflow_db):
            gw = build_gateway_client(self._costflow_db, lambda: client._access_token())
        UserManagementDialog(client, parent=self, gateway_client=gw).exec()

    def _v2_ai_gateway_admin(self) -> None:
        """超管「AI 设置」: 换供应商/模型 + 输入各家 key(只存服务器/打码) + 看默认额度。

        经网关 super-admin 端点; 客户端只挡个大概(显隐), 服务器再按 super_admin 校验(非超管回 403)。"""
        from costflow.services.cloud_ai import build_gateway_client, load_gateway_url
        from costflow.services.i18n import label as _lbl

        if not load_gateway_url(self._costflow_db):
            QMessageBox.information(
                self,
                _lbl("AI 设置"),
                _lbl("尚未配置 AI 网关地址（请先在设置里填网关地址）。"),
            )
            return
        cloud = getattr(self, "_costflow_cloud", None)
        token_provider = (lambda: cloud._access_token()) if cloud is not None else None
        client = build_gateway_client(self._costflow_db, token_provider)
        from costflow.views.ai_gateway_admin_dialog import AiGatewayAdminDialog

        AiGatewayAdminDialog(client, parent=self).exec()

    def _v2_online_sessions(self) -> None:
        from costflow.services.i18n import label as _lbl

        client = getattr(self, "_costflow_cloud", None)
        if client is None or not client.is_configured:
            QMessageBox.information(self, _lbl("在线用户"), _lbl("尚未连接服务器，无法查看在线用户。"))
            return
        from costflow.views.online_sessions_dialog import OnlineSessionsDialog

        OnlineSessionsDialog(client, parent=self).exec()

    # ---- Phase 3 在线会话心跳 ----
    def _v2_start_presence(self) -> None:
        """Begin heartbeating this session to the server (so admins see who's online).

        Only when logged in online (a token exists). Offline / pytest / unconfigured
        do nothing. Idempotent."""
        import os

        if os.environ.get("PYTEST_CURRENT_TEST"):
            return
        cloud = getattr(self, "_costflow_cloud", None)
        sess = getattr(self, "session", None)
        if cloud is None or not cloud.is_configured or not cloud.is_logged_in:
            return
        if sess is not None and getattr(sess, "is_offline", False):
            return  # offline session has no token to heartbeat with
        if getattr(self, "_v2_presence_timer", None) is not None:
            return
        self._v2_presence_warned = False
        self._v2_pending_warning = None
        self._v2_heartbeat_tick()  # immediate first beat
        timer = QTimer(self)
        timer.setInterval(60_000)
        timer.timeout.connect(self._v2_heartbeat_tick)
        timer.start()
        self._v2_presence_timer = timer

    def _v2_flush_presence_warning(self) -> None:
        """Show a pending multi-login reminder (always called on the UI thread)."""
        pend = getattr(self, "_v2_pending_warning", None)
        if pend and not getattr(self, "_v2_presence_warned", False):
            self._v2_presence_warned = True
            self._v2_pending_warning = None
            try:
                self.statusBar().showMessage(
                    f"提醒：你的账号此刻也在「{pend}」登录着（多处登录）。", 12_000
                )
            except Exception:
                pass

    def _v2_heartbeat_tick(self) -> None:
        self._v2_flush_presence_warning()
        cloud = getattr(self, "_costflow_cloud", None)
        if cloud is None:
            return
        import threading

        def _beat():
            try:
                r = cloud.session_heartbeat()
            except Exception:
                return
            try:
                others = int(r.get("others_online", 0) or 0)
            except Exception:
                others = 0
            if others > 0 and not getattr(self, "_v2_presence_warned", False):
                devices = [d for d in (r.get("other_devices") or []) if d]
                self._v2_pending_warning = "、".join(devices) or "其它设备"

        threading.Thread(target=_beat, daemon=True).start()
        QTimer.singleShot(4_000, self._v2_flush_presence_warning)

    def _v2_stop_presence(self) -> None:
        """Stop the heartbeat and drop this session (logout / close). Best-effort."""
        timer = getattr(self, "_v2_presence_timer", None)
        if timer is not None:
            try:
                timer.stop()
            except Exception:
                pass
            self._v2_presence_timer = None
        cloud = getattr(self, "_costflow_cloud", None)
        if cloud is not None and cloud.is_logged_in:
            try:
                cloud.session_end()
            except Exception:
                pass

    def _v2_change_password(self) -> None:
        from costflow.services.i18n import label as _lbl

        client = getattr(self, "_costflow_cloud", None)
        if client is None or not client.is_logged_in:
            QMessageBox.information(self, _lbl("修改密码"), _lbl("请先登录后再修改密码。"))
            return
        from costflow.views.account_dialogs import ChangePasswordDialog

        ChangePasswordDialog(client, parent=self).exec()

    def _v2_logout(self) -> None:
        from costflow.services.i18n import label as _lbl

        if (
            QMessageBox.question(
                self,
                _lbl("退出登录"),
                _lbl("退出后需要重新登录才能继续使用。确定退出吗？"),
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        self._v2_stop_presence()  # drop this online session before the token is gone
        try:
            client = getattr(self, "_costflow_cloud", None)
            if client is not None:
                client.logout()  # clears session + remember flag → no auto re-admit
        except Exception as e:
            print(f"logout warning: {e}")
        try:
            self.session.reset_local()
        except Exception:
            pass
        # Lock the app: re-run the login gate. Logging in again resumes with the
        # new identity; cancelling closes the program — you can't keep operating
        # while logged out. (Offline/unconfigured builds have no real login, so
        # the gate auto-passes and the app simply stays open.)
        try:
            from costflow.views.cloud_login_dialog import run_login_gate

            relogged = run_login_gate(self)
        except Exception as e:
            print(f"re-login gate warning: {e}")
            relogged = False  # fail closed: don't leave a logged-out window usable
        if relogged:
            self._v2_refresh_account_menu()
        else:
            self.close()

    def _v2_perf(self, label: str, start: float, **fields) -> None:
        if not getattr(self, "_v2_perf_enabled", False):
            return
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        try:
            from costflow.services import perf_log

            perf_log.emit(label, elapsed_ms, **fields)
        except Exception:
            detail = " ".join(f"{k}={v}" for k, v in fields.items())
            print(f"[perf] {label} {elapsed_ms:.1f}ms" + (f" {detail}" if detail else ""))

    def _v2_on_toggle_fast_path(self, on: bool) -> None:
        """切换「编辑提速(后台重算)」: 写本地设置 perf.fast_path + 即时更新缓存(下次刷新按新值)。

        注: 若设了环境变量 COSTFLOW_FAST_PATH, 以 env 为准, 此切换不覆盖它(开发/排障优先级最高)。"""
        try:
            from costflow.db import SettingsDAO

            if self._costflow_db is not None:
                SettingsDAO(self._costflow_db).set("perf.fast_path", "1" if on else "0")
        except Exception as e:
            print(f"toggle fast_path warning: {e}")
        self._v2_fast_path_cache = bool(on)  # 即时生效

    def _load_source_meta(self):
        self.source_meta = {}
        if self._costflow_db is None:
            return {}
        try:
            from costflow.db import DataSourceMetaDAO

            self.source_meta = DataSourceMetaDAO(self._costflow_db).all()
            try:
                from costflow.services.business_api_read_models import (
                    business_api_read_models_enabled,
                    load_external_costs_for_desktop,
                )

                if business_api_read_models_enabled(self._costflow_db):
                    external_costs = load_external_costs_for_desktop(
                        self._costflow_db,
                        getattr(self, "_costflow_cloud", None),
                        source_key="scope.dynamic_cost",
                    )
                    if external_costs.source_meta:
                        self.source_meta["scope.dynamic_cost"] = dict(
                            external_costs.source_meta
                        )
            except Exception as e:
                print(f"load external cost source meta warning: {e}")
        except Exception as e:
            print(f"load source meta warning: {e}")
            self.source_meta = {}
        self._update_source_meta_label()
        return self.source_meta

    def _set_source_meta(self, source_key, *, status, detail="", excel_path=""):
        if self._costflow_db is None:
            return
        try:
            from costflow.db import DataSourceMetaDAO

            DataSourceMetaDAO(self._costflow_db).set(
                source_key,
                status=status,
                detail=detail,
                excel_path=excel_path,
            )
            self._load_source_meta()
        except Exception as e:
            print(f"set source meta warning: {e}")

    def _format_source_meta_text(self):
        self._load_source_meta()
        parts = []
        for key in (SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK, SOURCE_RAMP, "scope.dynamic_cost"):
            meta = self.source_meta.get(key) or {}
            ts = meta.get("updated_at")
            if ts:
                label = SOURCE_LABELS.get(key, key)
                parts.append(
                    f"{label}: {datetime.fromtimestamp(float(ts)).strftime('%Y-%m-%d %H:%M')}"
                )
        return " | ".join(parts)

    def _update_source_meta_label(self):
        label = getattr(self, "lbl_source_meta_status", None)
        if label is None:
            return
        parts = []
        for key in (SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK, SOURCE_RAMP, "scope.dynamic_cost"):
            meta = self.source_meta.get(key) or {}
            ts = meta.get("updated_at")
            if ts:
                parts.append(
                    f"{SOURCE_LABELS.get(key, key)} {datetime.fromtimestamp(float(ts)).strftime('%m-%d %H:%M')}"
                )
        label.setText("上次更新：" + (" | ".join(parts) if parts else "暂无记录"))

    def _v2_sync_status_snapshot(self) -> dict:
        try:
            db = getattr(self, "_costflow_db", None)
            if db is None:
                return {"pending_count": 0, "dead_count": 0, "conflict_count": 0}
            from costflow.services.repository_adapters import SQLiteSyncStatusAdapter
            from costflow.services.use_cases import SyncStatusUseCase

            return SyncStatusUseCase(sync_status=SQLiteSyncStatusAdapter(db)).load().diagnostics
        except Exception:
            return {"pending_count": 0, "dead_count": 0, "conflict_count": 0}

    def _v2_conflict_count(self) -> int:
        return int(self._v2_sync_status_snapshot().get("conflict_count", 0) or 0)

    def _v2_dead_count(self) -> int:
        return int(self._v2_sync_status_snapshot().get("dead_count", 0) or 0)

    def _v2_pending_sync_count(self) -> int:
        return int(self._v2_sync_status_snapshot().get("pending_count", 0) or 0)

    def closeEvent(self, event):
        # D2(#15, owner 2026-06-18): 点右上角叉不直接关 —— 先弹确认; 若有未推云端的改动, 明确告知,
        # 让用户别误关丢了「还没上传」的改动。pytest 下不弹(conftest 会调 close 收尾, 不能卡住)。
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            pending = self._v2_pending_sync_count()
            if pending > 0:
                msg = (
                    f"还有 {pending} 条本地改动尚未上传云端。\n"
                    "关闭时会尽力上传一次; 若此刻网络不通, 余下的会在下次开机自动补传(不会丢)。\n\n"
                    "确定要关闭吗？"
                )
            else:
                msg = "改动均已上传云端。确定要关闭 CostFlow 吗？"
            try:
                reply = QMessageBox.question(
                    self,
                    "关闭确认",
                    msg,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
            except Exception:
                reply = QMessageBox.StandardButton.Yes  # 弹窗异常不该挡住关闭
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        try:
            self._v2_stop_presence()  # mark this session offline (best-effort)
        except Exception:
            pass
        # Phase 4 M4.4: 关软件前停同步驱动 + 有界收尾 push(只推不拉, 网络卡住也不拖住退出, R5)。
        # 放在缓存快照之前, 让未推的改动尽量上云; 推不完的下次开机补传(队列幂等)。
        try:
            driver = getattr(self, "_costflow_sync_driver", None)
            if driver is not None:
                driver.stop()
                from costflow.services.business_api_read_models import (
                    business_api_read_models_enabled,
                )

                if not (
                    self._costflow_db is not None
                    and business_api_read_models_enabled(self._costflow_db)
                ):
                    driver.push_now_bounded()
        except Exception:
            pass
        try:
            self._v2_flush_active_filters()
            if self._costflow_cache is not None:
                self._costflow_cache.snapshot()
                self._costflow_cache.stop()
        except Exception:
            pass
        # 关掉内置 Ollama 翻译引擎(若拉起过)，避免遗留后台进程。
        try:
            from costflow.services.ollama_runtime import stop_engine

            stop_engine()
        except Exception:
            pass
        # ★对抗审查(2026-06-23): 关机前请运行中的重拆 worker 中止并有界等待, 避免 QThread 在运行中
        # 随进程销毁(Qt 告警)+ 让出它持有的库连接, 好让下面 WAL TRUNCATE 更可能成功。重拆是派生缓存,
        # 中断只留半成品(版本号未记 → 下次启动按指纹失配自动重拆自愈), 不丢任何源数据。
        try:
            self._v2_stop_running_qthreads_for_close()
            w = getattr(self, "_split_precompute_worker", None)
            if w is not None and w.isRunning():
                if hasattr(w, "request_abort"):
                    w.request_abort()
                w.wait(3000)  # 有界等待, 最多 3 秒, 不拖死退出
        except Exception:
            pass
        # ★WAL 维护(2026-06-23 事故根治): 关机前把预写日志(WAL)落盘并截断, 回收长期使用 + 偶发并发写
        # 堆积出的 -wal 文件(本机实测见过 206MB)。best-effort: 同步守护线程/后台 worker 若仍持读连接,
        # TRUNCATE 会因 SQLITE_BUSY 退化为不截断(不报错、不丢数据, 只是这次没缩成最小, 下次关机再试)。
        try:
            db = getattr(self, "_costflow_db", None)
            if db is not None:
                db.checkpoint(truncate=True)
        except Exception:
            pass
        super().closeEvent(event)

    def script_dir(self):
        return resolve_script_dir()

    def initUI(self):
        # 大改造 Part1 Phase1: 全局样式集中到 costflow.views.shell.theme（绿+黑+白令牌）。
        # 单元格语义色仍由 ui_colors 独家定义（铁律），theme 只管 chrome。
        from costflow.views.shell import theme as _shell_theme

        self.setStyleSheet(_shell_theme.app_qss())

        central = QWidget()
        self.setCentralWidget(central)
        # 大改造 Part1 Phase3: 外层 = [左侧主侧边栏 | 数据列]。后续所有控件仍加进 ``root``
        # (= 数据列的纵向布局), 故下方既有装配代码无需改动。
        shell_h = QHBoxLayout(central)
        # Phase6 视觉统一(owner: FreshCart 式浮起圆角面板): 第一侧边栏带间距浮在画布上(左/上/下
        # 留白 + 与数据区之间留白); 右=0 让数据区贴窗右(数据卡片自带内边距)。数据区底色=画布,
        # 故其侧的留白无缝。级联浮层(第二/窄菜单)也据此对齐浮起。
        shell_h.setContentsMargins(10, 10, 0, 10)
        shell_h.setSpacing(10)
        self._v2_primary_sidebar = self._nav_build_sidebar()
        shell_h.addWidget(self._v2_primary_sidebar)
        from costflow.views.shell.canvas_area import CanvasArea

        data_col = CanvasArea(central)  # Phase3c premium: 浅灰画布 + 手绘卡片柔和阴影
        shell_h.addWidget(data_col, 1)
        root = QVBoxLayout(data_col)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(8)

        # Batch B1: costflow TopToolbar with the 4 dropdown buttons + view
        # toggle + undo/redo + columns dialog + hide-splits + AI / translate.
        # Inserted above the legacy status row so users see all primary
        # actions in one place.
        try:
            from costflow.views.toolbar import TopToolbar

            self._v2_top_toolbar = TopToolbar(self, show_view_buttons=False)
            self._v2_top_toolbar.triggered.connect(self._v2_on_toolbar_action)
        except Exception as e:
            import traceback

            traceback.print_exc()
            print(f"TopToolbar init failed: {e}")
            self._v2_top_toolbar = None

        top = QHBoxLayout()
        from costflow.services.i18n import label as _lbl  # 条4: 顶部静态按钮随语言

        self.btn_auto_excel = QPushButton(_lbl("自动读取 Lark&Ramp动态数据"))
        self.btn_refresh_lark_data = QPushButton(_lbl("从 Lark/Ramp 更新数据源"))
        self.btn_select_excel = QPushButton(_lbl("选择 Excel 文件"))
        self.btn_excel_help = QPushButton(_lbl("格式说明"))
        self.btn_info = QPushButton(_lbl("软件信息"))
        self.lbl_excel_status = QLabel("尚未导入 Excel")
        # 闲置态用柔和灰(非刺眼红); 成功/失败的动态着色在加载流程里仍会覆盖。
        self.lbl_excel_status.setStyleSheet("color: #8A94A6; font-weight: 600;")
        self.lbl_source_meta_status = QLabel("上次更新：暂无记录")
        self.lbl_source_meta_status.setStyleSheet("color: #5f6368;")
        self.lbl_lark_refresh_status = QLabel("Lark: 空闲")
        self.lbl_lark_refresh_status.setStyleSheet("color: #5f6368; font-weight: bold;")
        self.lbl_speed_refresh_status = QLabel("Speed: 空闲")
        self.lbl_speed_refresh_status.setStyleSheet("color: #5f6368; font-weight: bold;")
        self.speed_refresh_progress = QProgressBar()
        self.speed_refresh_progress.setRange(0, 100)
        self.speed_refresh_progress.setValue(0)
        self.speed_refresh_progress.setTextVisible(True)
        self.speed_refresh_progress.setFixedWidth(120)
        self.speed_refresh_progress.setVisible(False)
        self.speed_refresh_progress.setStyleSheet(
            "QProgressBar { border: 1px solid #c9d6ea; border-radius: 7px; height: 16px; "
            "background: #eef3fb; text-align: center; color: #174ea6; font-weight: bold; }"
            "QProgressBar::chunk { border-radius: 6px; background: #1a73e8; }"
        )
        self.lbl_payment_refresh_status = QLabel("Payment: 空闲")
        self.lbl_payment_refresh_status.setStyleSheet("color: #5f6368; font-weight: bold;")
        self.payment_refresh_progress = QProgressBar()
        self.payment_refresh_progress.setRange(0, 100)
        self.payment_refresh_progress.setValue(0)
        self.payment_refresh_progress.setTextVisible(True)
        self.payment_refresh_progress.setFixedWidth(120)
        self.payment_refresh_progress.setVisible(False)
        self.payment_refresh_progress.setStyleSheet(
            "QProgressBar { border: 1px solid #c9d6ea; border-radius: 7px; height: 16px; "
            "background: #eef3fb; text-align: center; color: #174ea6; font-weight: bold; }"
            "QProgressBar::chunk { border-radius: 6px; background: #1a73e8; }"
        )
        self.lark_refresh_progress = QProgressBar()
        self.lark_refresh_progress.setRange(0, 100)
        self.lark_refresh_progress.setValue(0)
        self.lark_refresh_progress.setTextVisible(True)
        self.lark_refresh_progress.setFixedWidth(150)
        self.lark_refresh_progress.setVisible(False)
        self.lark_refresh_progress.setStyleSheet(
            "QProgressBar { border: 1px solid #c9d6ea; border-radius: 7px; height: 16px; "
            "background: #eef3fb; text-align: center; color: #174ea6; font-weight: bold; }"
            "QProgressBar::chunk { border-radius: 6px; background: #1a73e8; }"
        )
        self.lbl_ramp_refresh_status = QLabel("Ramp: 空闲")
        self.lbl_ramp_refresh_status.setStyleSheet("color: #5f6368; font-weight: bold;")
        self.btn_ramp_manual_done = QPushButton("已手动发送下载链接，程序继续操作")
        self.btn_ramp_manual_done.setVisible(False)
        self.btn_ramp_manual_done.clicked.connect(self.confirm_ramp_manual_download_link)
        self.ramp_refresh_progress = QProgressBar()
        self.ramp_refresh_progress.setRange(0, 100)
        self.ramp_refresh_progress.setValue(0)
        self.ramp_refresh_progress.setTextVisible(True)
        self.ramp_refresh_progress.setFixedWidth(150)
        self.ramp_refresh_progress.setVisible(False)
        self.ramp_refresh_progress.setStyleSheet(
            "QProgressBar { border: 1px solid #d7c6ea; border-radius: 7px; height: 16px; "
            "background: #f5eefb; text-align: center; color: #6f42c1; font-weight: bold; }"
            "QProgressBar::chunk { border-radius: 6px; background: #8e44ad; }"
        )
        # 条 14: 「自动读取 Lark&Ramp 动态数据」按钮已移除(它只是从本地库重载已下载数据,
        # 并非联网; 启动仍内部调 load_default_excel 自动载入)。保留对象供 set_loading_state 引用。
        # 大改造 Part1 Phase3b: 刷新进度 / 数据状态 移到窗口底部状态栏(数据区上方不再占一行)。
        from PyQt6.QtWidgets import QStatusBar

        self._v2_status_bar = QStatusBar(self)
        self.setStatusBar(self._v2_status_bar)
        # Phase6 视觉统一(owner: 底部状态栏别突兀): 干净的卡片式底栏——白底 + 顶部细分隔线,
        # 去掉默认 item 之间的竖分隔与右下尺寸抓手, 进度条做成细圆角绿条, 文字统一柔和灰。
        self._v2_status_bar.setSizeGripEnabled(False)
        self._v2_status_bar.setStyleSheet(
            f"""
            QStatusBar {{ background: {_shell_theme.SURFACE};
                          border-top: 1px solid {_shell_theme.LINE}; }}
            QStatusBar::item {{ border: none; }}
            QStatusBar QLabel {{ color: {_shell_theme.INK_MUTED}; font-size: 12px; padding: 0 4px; }}
            QStatusBar QProgressBar {{ border: none; background: {_shell_theme.RAISED};
                          border-radius: 5px; max-height: 10px; max-width: 120px;
                          text-align: center; color: {_shell_theme.INK_MUTED}; font-size: 10px; }}
            QStatusBar QProgressBar::chunk {{ background: {_shell_theme.ACCENT};
                          border-radius: 5px; }}
            QStatusBar QPushButton {{ padding: 3px 9px; font-size: 11px; }}
            """
        )
        self.btn_refresh_lark_data.setVisible(False)  # 已在「数据」菜单, 状态栏不重复
        self._v2_status_bar.addWidget(self.lbl_excel_status, 1)
        for _w in (
            self.lbl_lark_refresh_status,
            self.lark_refresh_progress,
            self.lbl_speed_refresh_status,
            self.speed_refresh_progress,
            self.lbl_payment_refresh_status,
            self.payment_refresh_progress,
            self.lbl_ramp_refresh_status,
            self.btn_ramp_manual_done,
            self.ramp_refresh_progress,
        ):
            self._v2_status_bar.addWidget(_w)
        self._v2_status_bar.addPermanentWidget(self.lbl_source_meta_status)
        # 视角内缩放指示(Excel 式, owner 2026-06-20): 右下角显示当前 %; 点击复位 100%。
        # 实际缩放由 Grid.wheelEvent(Ctrl+滚轮)/快捷键(Ctrl±、Ctrl0)驱动, 本标签订阅 zoomChanged 更新。
        self.lbl_zoom = QLabel("缩放 100%")
        self.lbl_zoom.setStyleSheet("color:#5f6368; padding:0 10px;")
        self.lbl_zoom.setToolTip(
            "视角内缩放: Ctrl+滚轮 或 Ctrl+加号/减号 放大缩小, Ctrl+0 复位。点此复位 100%。"
        )
        self.lbl_zoom.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lbl_zoom.mousePressEvent = lambda _e: self._v2_reset_zoom()
        self._v2_status_bar.addPermanentWidget(self.lbl_zoom)
        # btn_info → 菜单栏右上角 corner(build_top_menu_bar 移走), 不入状态栏。``top`` 不再使用。
        # Phase3: 横排「常用视角」栏由左侧主侧边栏取代。仍构建它(供 _v2_home_view_buttons 状态
        # 同步 / 语言按钮存活)但不入布局、隐藏; 清理阶段(Phase6)再决定删除。
        self._v2_home_view_bar = self._build_v2_home_view_bar()
        self._v2_home_view_bar.setVisible(False)

        self.btn_auto_excel.clicked.connect(self.load_default_excel)
        self.btn_refresh_lark_data.clicked.connect(self.ask_manual_data_refresh)
        self.btn_select_excel.clicked.connect(self.select_excel_file)
        self.btn_excel_help.clicked.connect(self.show_excel_requirements)
        self.btn_info.clicked.connect(self.show_about)

        controls = QWidget()
        self.controls_container = controls
        self.controls_layout = QVBoxLayout(controls)
        self.controls_layout.setContentsMargins(0, 0, 0, 0)
        self.controls_layout.setSpacing(2)
        self._v2_ribbon = None
        try:
            from costflow.views.ribbon import ExcelRibbon

            self._v2_ribbon = ExcelRibbon(self)
        except Exception as e:
            import traceback

            traceback.print_exc()
            print(f"ExcelRibbon init failed: {e}")
        self.function_tabs = None
        self.function_panel = None
        if self._v2_ribbon is None:
            self.function_tabs = QTabWidget()
            self.function_tabs.setDocumentMode(True)
            self.function_panel = CollapsiblePanel(
                "功能区：项目+数据源 / 组合筛选 / 下载（点击展开）",
                self.function_tabs,
                self,
                expanded=False,
            )
            self.function_panel.toggled.connect(self.adjust_controls_splitter_height)
            self.controls_layout.addWidget(self.function_panel)
        root.addWidget(controls, 0)
        # Phase3b: 旧 Ribbon(项目+数据源/组合筛选/下载)默认隐藏 → 数据区只剩一条细工具条。
        # 数据源已进「数据」菜单; 组合筛选/批量下载 经「工具」菜单开关(_v2_toggle_legacy_panels)按需召出。
        controls.setVisible(False)

        self.filter_tab = QWidget()
        self.filter_tab_layout = QVBoxLayout(self.filter_tab)
        self.filter_tab_layout.setContentsMargins(8, 8, 8, 8)
        self.filter_tab_layout.setSpacing(8)
        self.combo_tab = QWidget()
        self.combo_tab_layout = QVBoxLayout(self.combo_tab)
        self.combo_tab_layout.setContentsMargins(8, 8, 8, 8)
        self.combo_tab_layout.setSpacing(8)
        self.download_tab = QWidget()
        self.download_tab_layout = QVBoxLayout(self.download_tab)
        self.download_tab_layout.setContentsMargins(8, 8, 8, 8)
        self.download_tab_layout.setSpacing(8)
        # Phase 7.3 — 3 fixed tabs. In the v2 UI these pages are hosted by the
        # Excel-style ribbon; legacy mode keeps the old QTabWidget host.
        if self.function_tabs is not None:
            self.function_tabs.addTab(self.filter_tab, "项目 + 数据源")
            self.function_tabs.addTab(self.combo_tab, "组合筛选")
            self.function_tabs.addTab(self.download_tab, "下载")

        # 项目1: 项目门牌号筛选已删除；改为单一 Project 工作表精确筛选。
        # 数据源筛选改为 6 类流程类型（项目2）。
        self.source_box = QGroupBox()
        source_layout = QGridLayout(self.source_box)
        source_layout.setHorizontalSpacing(8)
        # owner ①: 横向宽度保持原样(组合框撑满对齐), 只压缩纵向高度(去掉多余上下留白)。
        source_layout.setVerticalSpacing(2)
        source_layout.setContentsMargins(8, 2, 8, 2)
        source_layout.setColumnStretch(1, 1)
        source_layout.setColumnStretch(3, 1)
        self.source_box.setFlat(True)
        self.source_box.setMaximumHeight(72)
        # 项目2: 数据源 → 6 类 DISPLAY_FLOW_TYPES。映射 record["display_type"]。
        from costflow.schema import (
            DISPLAY_FLOW_TYPES as _LP_DISPLAY_FLOW_TYPES,
        )

        # owner 2026-06-24: 数据源/状态筛选默认**全部勾选**——进项目后流程视角显示该项目全部流程
        # (不分类型/状态)。保留筛选栏供用户手动临时缩小; 全勾时 selected_sources/selected_statuses
        # 返回空集(=不过滤, 连列表外的新状态也放行)。老用户的旧窄筛选由 _v2_restore_active_filters
        # 的一次性迁移(show_all_flows_migrated_v1)重置为全勾。
        self.cmb_source_filter = CheckableComboBox("筛选流程类型 (映射流程类型列)")
        for ft in _LP_DISPLAY_FLOW_TYPES:
            self.cmb_source_filter.add_check_item(ft, ft, True)
        self.cmb_status_filter = CheckableComboBox("筛选流程状态")
        for status in list(LARK_STATUSES) + ["Ramp"]:
            self.cmb_status_filter.add_check_item(status, status, True)
        # 数据源筛选改为“确认筛选”按钮触发：勾选数据源/状态时只暂存改动，
        # 显示“有待确认改动”提示，点击按钮才真正应用，避免每勾选一行就重新筛选。
        from costflow.views import CONFIRM_FILTER_BTN_LABEL, CONFIRM_FILTER_BTN_STYLE

        self.btn_apply_source_filter = QPushButton(CONFIRM_FILTER_BTN_LABEL)
        self.btn_apply_source_filter.setStyleSheet(CONFIRM_FILTER_BTN_STYLE)
        self.btn_apply_source_filter.setToolTip("勾选/取消勾选数据源后点击此按钮才会应用筛选")
        self.lbl_source_filter_pending = QLabel("")
        self.lbl_source_filter_pending.setStyleSheet("color:#d93025;font-weight:bold;")
        source_layout.addWidget(QLabel("数据源 (流程类型)"), 0, 0)
        source_layout.addWidget(self.cmb_source_filter, 0, 1)
        source_layout.addWidget(QLabel("流程状态"), 0, 2)
        source_layout.addWidget(self.cmb_status_filter, 0, 3)
        source_layout.addWidget(self.btn_apply_source_filter, 0, 4)
        source_layout.addWidget(self.lbl_source_filter_pending, 1, 0, 1, 5)
        self.filter_tab_layout.addWidget(QLabel("数据源筛选栏"))
        self.filter_tab_layout.addWidget(self.source_box)

        # 项目1: 项目筛选 — 单一 ProjectFilterWidget，下拉选项=Project 表 ID+Name。
        try:
            from costflow.views.project_filter import ProjectFilterWidget

            self._v2_project_filter = ProjectFilterWidget(self)
            self._v2_project_filter.setMinimumHeight(300)
            self._v2_project_filter.filterChanged.connect(self._v2_apply_filters)
            self._v2_project_filter.listExpandChanged.connect(self._v2_on_project_filter_expand)
            self.filter_tab_layout.addWidget(QLabel("项目筛选"))
            self.filter_tab_layout.addWidget(self._v2_project_filter, 1)
        except Exception as e:
            print(f"ProjectFilterWidget init warning: {e}")

        # 不再在末尾加 addStretch(): 让项目筛选(stretch=1)吃满剩余高度, 滚动区更大(owner ①)。

        # 项目3: 旧组合条件检索栏（ComboConditionRow + combo_box）已删除。
        # combo_tab 现在只承载 v2 ComboFilterPanel。filter_fields 保留供兼容代码读取。
        self.filter_fields = {
            "display_type": "A 类型",
            "process_id": "B 编号/支付时间",
            "status_text": "C 类型/状态",
            "name": "D 项目/费用名称",
            "has_attachment": "E 是否有附件",
            "link": "F 链接",
            "attachment_count_text": "G 附件数量",
            "reason": "H 支付原因",
            "detail": "I 支付明细",
            "cost_code": "K 动态成本Cost Code",
            "payer": "L 付款单位",
            "payee": "M 收款单位",
            "amount": "N 金额",
            "door_numbers": "Q/R 门牌号",
        }
        try:
            from costflow.views.combo_filter import ComboFilterPanel
            from costflow.views.grid_columns import COLUMNS as _V2_COLUMNS

            field_items = [(c.key, c.label) for c in _V2_COLUMNS]
            self._v2_combo_panel = ComboFilterPanel(
                field_items,
                date_field_key="request_no",
                parent=self,
            )
            self._v2_combo_panel.filterChanged.connect(self._v2_apply_filters)
            self.combo_tab_layout.addWidget(QLabel("组合筛选"))
            self.combo_tab_layout.addWidget(self._v2_combo_panel, 1)
        except Exception as e:
            import traceback

            traceback.print_exc()
            print(f"ComboFilterPanel init failed: {e}")
            self._v2_combo_panel = None
        self.combo_tab_layout.addStretch()

        data_widget = QWidget()
        data_widget.setObjectName("DataCard")  # Phase3c premium: 白色圆角卡片(描边), 浮在画布上
        data_layout = QVBoxLayout(data_widget)
        data_layout.setContentsMargins(16, 12, 16, 14)
        data_layout.setSpacing(8)
        # 内容页眉: 当前视角标题 + 副标题(随视角变化, 见 _nav_update_header)。
        self._v2_content_title = QLabel("成本汇总", data_widget)
        self._v2_content_title.setObjectName("ContentTitle")
        self._v2_content_subtitle = QLabel("跨项目成本大盘", data_widget)
        self._v2_content_subtitle.setObjectName("ContentSubtitle")
        _hdr = QVBoxLayout()
        _hdr.setContentsMargins(2, 0, 0, 0)
        _hdr.setSpacing(1)
        _hdr.addWidget(self._v2_content_title)
        _hdr.addWidget(self._v2_content_subtitle)
        data_layout.addLayout(_hdr)
        toolbar = QHBoxLayout()
        from costflow.services.i18n import t as _t

        self.btn_columns = QPushButton(_t("tb.data_columns"))
        self.btn_group_cost = QPushButton(_t("tb.group_cost.show"))
        self.btn_export_excel = QPushButton(_t("tb.export_excel"))
        self.btn_export_csv = QPushButton(_t("tb.export_csv"))
        self.btn_find = QPushButton(_t("tb.search_window"))
        self.btn_detach_table = QPushButton(_t("tb.detach_window"))
        # 条 9: 自动调整行高 / 返回默认行高 合并为一个切换按钮(默认 / 自动)。
        self.btn_row_height = QPushButton(_t("tb.row_height.default"))
        self.btn_row_height.setCheckable(True)
        self.btn_row_height.setToolTip(_t("tb.row_height.tip_detail"))
        self.btn_row_height.toggled.connect(self._toggle_row_height)
        # 条 7 + owner 2026-06-26 WPS 式多步撤销: 撤销/重做改 QToolButton(主体=单步撤/重做,
        # 箭头=最近修改历史下拉, 可一次撤/重做到某一步)。导入格式从「开始」菜单栏移到数据工具条。
        self.btn_undo_tb = QToolButton()
        self.btn_undo_tb.setText(_t("tb.undo"))
        self.btn_undo_tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.btn_undo_tb.setToolTip(_t("tb.undo.tip_detail"))
        self.btn_undo_tb.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.btn_undo_tb.clicked.connect(lambda: self._v2_undo_stack.undo())
        self.btn_redo_tb = QToolButton()
        self.btn_redo_tb.setText(_t("tb.redo"))
        self.btn_redo_tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.btn_redo_tb.setToolTip(_t("tb.redo.tip_detail"))
        self.btn_redo_tb.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.btn_redo_tb.clicked.connect(lambda: self._v2_undo_stack.redo())
        self.btn_import_format_tb = QPushButton(_t("tb.import_help"))
        self.btn_import_format_tb.setToolTip(_t("tb.import_help.main_tip"))
        self.btn_import_format_tb.clicked.connect(
            lambda: self._v2_on_toolbar_action("manual_import.format_help", {})
        )
        self.lbl_summary = QLabel(
            _t("status.data_summary.full").format(
                loaded=0,
                filtered=0,
                visible=0,
                pending_note="",
                lark=0,
                ramp=0,
                payers=0,
                payees=0,
                total=0.0,
                lark_amount=0.0,
                ramp_amount=0.0,
            )
        )
        self.lbl_summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_summary.setWordWrap(True)
        self.lbl_summary.setStyleSheet(
            "font-size: 14px; font-weight: bold; color: #174ea6; "
            "background: #eef3fb; border: 1px solid #c9d6ea; border-radius: 8px; padding: 7px;"
        )
        toolbar.addWidget(self.btn_columns)
        toolbar.addWidget(self.btn_group_cost)
        toolbar.addWidget(self.btn_export_excel)
        toolbar.addWidget(self.btn_export_csv)
        toolbar.addWidget(self.btn_find)
        toolbar.addWidget(self.btn_row_height)
        toolbar.addWidget(self.btn_undo_tb)
        toolbar.addWidget(self.btn_redo_tb)
        toolbar.addWidget(self.btn_import_format_tb)
        # Phase 9.1 — when the v2 grid is active, TopToolbar already provides
        # 列显示/隐藏 + 导出 + 按成本代码分组 (科目视角). Hide the duplicates
        # here so the user sees one canonical button per action.
        self.btn_columns.setVisible(False)
        self.btn_group_cost.setVisible(False)
        self.btn_export_excel.setVisible(False)
        self.btn_export_csv.setVisible(False)
        self.lbl_table_hint = QLabel(
            "提示：双击链接列打开链接；点击表头可选择排序/筛选，右键表格可单个下载或翻译。"
        )
        self.lbl_table_hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_table_hint.setStyleSheet("color: #d93025; font-weight: bold;")
        # Phase3b: 提示移到底部状态栏(灰色不抢眼); toolbar 不单独入布局, 下面与 grid_bar 合并成一条。
        self.lbl_table_hint.setStyleSheet("color:#8a93a3;")
        self._v2_status_bar.addPermanentWidget(self.lbl_table_hint)
        self.lbl_summary.setVisible(False)

        # 条 10: 「科目释义与预算」那行 7 个在线表格按钮已按 owner 要求整行移除。
        # (各表导入/查看已在对应视角内；线上表格链接不再放在主界面。)

        # Batch B1 + Fix 2: freeze-column controls. View toggle / undo / redo
        # / columns dialog now live on TopToolbar, so this bar is dedicated
        # to grid-display actions.
        grid_bar = QHBoxLayout()
        grid_bar.setSpacing(8)
        grid_bar.addWidget(QLabel("冻结列："))
        # 条 3: 冻结/取消冻结合并为一个切换按钮——未冻结时显「冻结到当前列」, 已冻结时显
        # 「取消冻结（前 N 列）」; 去掉单独的「当前未冻结」状态标签。文案由 _v2_update_freeze_status 维护。
        self._v2_freeze_btn = QPushButton("冻结到当前列")
        self._v2_freeze_btn.setToolTip(
            "把表格当前选中列以左的所有列固定在左侧不随横向滚动；已冻结时点此取消冻结"
        )
        self._v2_freeze_btn.clicked.connect(self._v2_toggle_freeze)
        grid_bar.addWidget(self._v2_freeze_btn)
        grid_bar.addSpacing(16)
        # #16a: 指标分析专属「筛选范围」按钮(默认全部, 可按项目类型/成本经办人/批量项目缩)。
        self._v2_metrics_scope_pids = None  # None = 全部项目
        self._v2_metrics_scope_btn = QPushButton("筛选范围：全部 ▾")
        self._v2_metrics_scope_btn.setToolTip(
            "指标分析专属：默认显示全部项目；可按项目类型 / 成本经办人 / 批量项目缩小范围"
        )
        self._v2_metrics_scope_btn.clicked.connect(self._v2_open_metrics_scope_menu)
        self._v2_metrics_scope_btn.setVisible(False)
        grid_bar.addWidget(self._v2_metrics_scope_btn)
        self._v2_flow_group_cost_btn = QPushButton(_t("tb.flow_group_cost"))
        self._v2_flow_group_cost_btn.setCheckable(True)
        self._v2_flow_group_cost_btn.setToolTip(_t("tb.flow_group_cost.tip"))
        self._v2_flow_group_cost_btn.toggled.connect(self._v2_on_flow_group_cost_toggled)
        self._v2_flow_group_cost_btn.setVisible(False)
        grid_bar.addWidget(self._v2_flow_group_cost_btn)
        # 条 11: 「列显示」按钮(原在「开始」菜单栏)移到这里——即原「隐藏非关键列」的位置。
        # 列显隐选择已持久化(_v2_persist_hidden_keys), 重开软件自动恢复。
        self._v2_columns_btn = QPushButton(_t("tb.columns_dialog"))
        self._v2_columns_btn.setToolTip(_t("tb.columns_dialog.tip"))
        self._v2_columns_btn.clicked.connect(self._v2_open_column_dialog)
        grid_bar.addWidget(self._v2_columns_btn)
        self._v2_metric_mode_btn = None
        self._v2_summary_filter_btn = self._v2_create_summary_filter_button(self)
        self._v2_summary_filter_btn.setVisible(False)
        grid_bar.addWidget(self._v2_summary_filter_btn)
        # 条28: 合并下拉/汇总钮的中英映射(__init__ 建一次 → 在 _v2_retranslate_ui 据此重设文字)。
        from costflow.services.i18n import t as _t

        self._v2_menu_i18n = []  # [(QToolButton|QAction, i18n_key)]
        self._v2_menu_i18n.append((self._v2_summary_filter_btn, "menu.cost_summary_filter"))
        self._v2_summary_project_btn = QToolButton(self)
        self._v2_summary_project_btn.setText(_t("menu.summary_filter"))
        self._v2_menu_i18n.append((self._v2_summary_project_btn, "menu.summary_filter"))
        self._v2_summary_project_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._v2_summary_project_btn.setVisible(False)
        self._v2_rebuild_summary_project_menu()
        grid_bar.addWidget(self._v2_summary_project_btn)
        self._v2_project_info_btn = QToolButton(self)
        from costflow.services.i18n import label as _lbl_pi

        self._v2_project_info_btn.setText(_lbl_pi("项目信息列 ▾"))
        self._v2_project_info_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._v2_project_info_btn.setVisible(False)
        self._v2_rebuild_project_info_menu()
        grid_bar.addWidget(self._v2_project_info_btn)

        # 筛选 / 排序 状态：只读摘要标签。
        self._v2_filter_status = QLabel("筛选：无")
        self._v2_filter_status.setStyleSheet("color:#5f6368;")
        self._v2_filter_status.setToolTip(
            "当前视角活跃筛选摘要。点「筛选/排序 ▾」查看完整条件或清空。"
        )
        grid_bar.addWidget(self._v2_filter_status)
        self._v2_sort_status = QLabel("排序：无")
        self._v2_sort_status.setStyleSheet("color:#5f6368;")
        self._v2_sort_status.setToolTip("当前视角多级排序摘要。点「筛选/排序 ▾」清空排序。")
        grid_bar.addWidget(self._v2_sort_status)
        # 条 12: 查看筛选 / 清空全部筛选 / 清空表头筛选 / 清空排序 合并为一个「筛选/排序 ▾」下拉。
        # 保留下面 4 个按钮对象(供测试与原槽函数复用)但不单独摆出, 改由下拉菜单触发同样动作。
        self._v2_view_filters_btn = QPushButton("查看筛选")
        self._v2_view_filters_btn.clicked.connect(self._v2_show_view_filters_dialog)
        self._v2_clear_filters_btn = QPushButton("清空全部筛选")
        self._v2_clear_filters_btn.clicked.connect(self._v2_clear_all_view_filters)
        self._v2_clear_header_filters_btn = QPushButton("清空表头筛选")
        self._v2_clear_header_filters_btn.clicked.connect(self._v2_clear_all_header_filters)
        self._v2_clear_sorts_btn = QPushButton("清空排序")
        self._v2_clear_sorts_btn.clicked.connect(self._v2_clear_all_header_sorts)
        self._v2_filter_menu_btn = QToolButton(self)
        self._v2_filter_menu_btn.setText(_t("menu.filter_sort"))
        self._v2_menu_i18n.append((self._v2_filter_menu_btn, "menu.filter_sort"))
        self._v2_filter_menu_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        _filter_menu = QMenu(self._v2_filter_menu_btn)
        self._v2_menu_i18n.append(
            (
                _filter_menu.addAction(_t("menu.view_filters"), self._v2_show_view_filters_dialog),
                "menu.view_filters",
            )
        )
        _filter_menu.addSeparator()
        self._v2_menu_i18n.append(
            (
                _filter_menu.addAction(
                    _t("menu.clear_all_filters"), self._v2_clear_all_view_filters
                ),
                "menu.clear_all_filters",
            )
        )
        self._v2_menu_i18n.append(
            (
                _filter_menu.addAction(
                    _t("menu.clear_header_filters"), self._v2_clear_all_header_filters
                ),
                "menu.clear_header_filters",
            )
        )
        self._v2_menu_i18n.append(
            (
                _filter_menu.addAction(_t("menu.clear_sorts"), self._v2_clear_all_header_sorts),
                "menu.clear_sorts",
            )
        )
        self._v2_filter_menu_btn.setMenu(_filter_menu)
        grid_bar.addWidget(self._v2_filter_menu_btn)
        grid_bar.addSpacing(8)

        # 多项目矩阵功能已按 owner 要求移除 (2026-06-06)，工具栏不再有矩阵入口。

        # 条 13: 「保存至本地 + 生成快照 + 导出快照 + 缓存」合并为一个「保存/备份 ▾」下拉。
        # 区别(下拉里也有提示): 保存至本地=把改动写回本地数据库; 生成快照=存一个可回滚备份点;
        # 导出备份=把最近的快照导成一个文件。
        self._v2_cache_btn = QToolButton(self)
        self._v2_cache_btn.setText(_t("menu.save_backup"))
        self._v2_menu_i18n.append((self._v2_cache_btn, "menu.save_backup"))
        self._v2_cache_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        cache_menu = QMenu(self._v2_cache_btn)
        _act_save = cache_menu.addAction(
            _t("menu.save_local"), lambda: self._v2_on_toolbar_action("save.local", {})
        )
        _act_save.setToolTip("把你改动的数据写回本地数据库，避免丢失。")
        self._v2_menu_i18n.append((_act_save, "menu.save_local"))
        cache_menu.addSeparator()
        self._v2_menu_i18n.append(
            (
                cache_menu.addAction(_t("menu.snapshot_now"), self._v2_snapshot_now),
                "menu.snapshot_now",
            )
        )
        self._v2_menu_i18n.append(
            (
                cache_menu.addAction(_t("menu.export_snapshot"), self._v2_export_latest_snapshot),
                "menu.export_snapshot",
            )
        )
        cache_menu.addSeparator()
        self._v2_menu_i18n.append(
            (
                cache_menu.addAction(_t("menu.open_cache"), self._v2_open_cache_folder),
                "menu.open_cache",
            )
        )
        self._v2_menu_i18n.append(
            (
                cache_menu.addAction(
                    _t("menu.protected_cells"), self._v2_show_protected_cells_dialog
                ),
                "menu.protected_cells",
            )
        )
        # 卡顿根治: 后台重算提速开关(可勾选)。默认出厂安装版开; 这里让你随时切换并立即生效。
        cache_menu.addSeparator()
        self._v2_fast_path_act = cache_menu.addAction("编辑提速(后台重算·实验)")
        self._v2_fast_path_act.setCheckable(True)
        try:
            self._v2_fast_path_act.setChecked(self._v2_fast_path_enabled())
        except Exception:
            pass
        self._v2_fast_path_act.setToolTip(
            "开启后: 改/增/删时, 重算放到后台线程, 界面不冻(统计稍后跟上)。"
            "数字由正确性裁判保证不变; 如遇异常可在此关闭回到同步。"
        )
        self._v2_fast_path_act.toggled.connect(self._v2_on_toggle_fast_path)
        # 修#6: 「立即重算」—— 暂停期间(或任何时候)手动强制把当前数据完整算一遍并显示最新。
        if os.environ.get("COSTFLOW_PAUSE_RECOMPUTE_BUTTON", "1") != "0":
            _act_recompute = cache_menu.addAction("立即重算", self._v2_force_recompute_now)
            _act_recompute.setToolTip(
                "立刻把当前数据完整重算一遍并刷新视图(暂停期间用它一次性看最新)。"
            )
        self._v2_cache_btn.setMenu(cache_menu)
        grid_bar.addWidget(self._v2_cache_btn)

        # 修#6(卡顿·用户逃生舱): 「暂停重算」按钮 —— 即使所有提速修都失效, 用户也能一键跳出「被卡」
        # 状态。点击=只暂停界面重算/重画, 编辑/同步照常; 再点或切视角即恢复并一次性算清。flag
        # COSTFLOW_PAUSE_RECOMPUTE_BUTTON=0 时不出现(退回零按钮老行为)。
        self._v2_pause_btn = None
        if os.environ.get("COSTFLOW_PAUSE_RECOMPUTE_BUTTON", "1") != "0":
            self._v2_pause_btn = QToolButton(self)
            self._v2_pause_btn.setText("暂停重算")
            self._v2_pause_btn.setToolTip(
                "暂停界面重算/重画(数据照常保存和同步)。卡住时点一下界面立刻不卡; "
                "再点一下或切换视角即恢复并把这期间的改动一次性算清。"
            )
            self._v2_pause_btn.clicked.connect(self._v2_toggle_recompute_pause)
            grid_bar.addWidget(self._v2_pause_btn)

        # Phase3b: 去掉这里的 stretch —— grid_bar 要与 toolbar 合并成一条左对齐工具条。
        # Phase 2 账户菜单(右上角): 修改密码 / 用户管理(仅管理员) / 退出登录
        from costflow.services.i18n import label as _lbl
        from costflow.services.i18n import t as _t

        self._v2_account_btn = QToolButton(self)
        self._v2_account_btn.setText(_t("account.button.normal"))
        self._v2_account_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        account_menu = QMenu(self._v2_account_btn)
        self._v2_account_header = account_menu.addAction(
            _t("account.current_label").format(label="local")
        )
        self._v2_account_header.setEnabled(False)
        account_menu.addSeparator()
        self._v2_change_password_action = account_menu.addAction(
            _lbl("修改密码…"), self._v2_change_password
        )
        # 用户管理 / 在线用户 仅管理员可见(在 aboutToShow 里按角色显隐)。
        self._v2_user_mgmt_action = account_menu.addAction(
            _lbl("用户管理…"), self._v2_user_management
        )
        self._v2_online_action = account_menu.addAction(
            _lbl("在线用户…"), self._v2_online_sessions
        )
        # AI 设置(换模型/输入 key/默认额度) 仅超级管理员(服务器端再校验 super_admin)。
        self._v2_ai_settings_action = account_menu.addAction(
            _lbl("AI 设置…"), self._v2_ai_gateway_admin
        )
        # ★Bug2 修改记录入口可见性根治(owner 2026-06-24): 旧版「查看修改记录…」按钮藏在主数据工具条,
        # owner 在 科目/流程视角根本找不到 → 在账户▾下加入口(所有用户可见, 与「管理日志…」并列)。
        # 智能 scope: 顶部项目筛选单选时自动按该项目过滤, 否则全局; 对话框内可手动「项目↔全部」切换。
        self._v2_changelog_action = account_menu.addAction(
            _lbl("修改记录…"), self._v2_show_change_log_smart
        )
        # 审计重做 Step3: 管理日志(权限/角色/账号 等管理操作)另开一页, 仅管理员可见。
        # 数据改动(改格子/增删行)在主数据工具条「查看修改记录…」, 两者分离不互相糊。
        self._v2_admin_log_action = account_menu.addAction(
            _lbl("管理日志…"), self._v2_show_admin_log
        )
        account_menu.addSeparator()
        # B4 同步冲突收件箱: 把「被覆盖 / 与云端不一致」的记录列出来给用户看(谁都能看自己的)。
        self._v2_conflict_action = account_menu.addAction(
            _t("account.sync_conflicts"), self._v2_show_conflict_inbox
        )
        # S4(审计 H1): 同步失败(死队列)面板 —— 列出推送失败卡死的改动+真因+重试全部。默认隐藏, 有 dead 才显。
        self._v2_dead_action = account_menu.addAction(
            _t("account.sync_failed"), self._v2_show_dead_queue
        )
        self._v2_dead_action.setVisible(False)
        self._v2_cloud_jobs_action = account_menu.addAction(
            _t("account.cloud_jobs"), self._v2_show_cloud_jobs
        )
        self._v2_cloud_jobs_action.setVisible(False)
        self._v2_local_rescue_action = account_menu.addAction(
            _lbl("本地数据救援…"), self._v2_show_local_rescue
        )
        # C 数据对账: 本机 vs 云端逐表行数体检(仅管理员, 在 aboutToShow 里按角色显隐)。
        self._v2_reconcile_action = account_menu.addAction(
            _lbl("数据对账…"), self._v2_show_reconcile
        )
        # §5.5 数据恢复·只读预览: 选项目+时间点看会改哪些行(仅管理员; 写回待 owner 5 决策)。
        self._v2_restore_action = account_menu.addAction(
            _lbl("数据恢复…"), self._v2_show_restore_preview
        )
        account_menu.addSeparator()
        self._v2_logout_action = account_menu.addAction(_lbl("退出登录"), self._v2_logout)
        account_menu.aboutToShow.connect(self._v2_refresh_account_menu)
        self._v2_account_btn.setMenu(account_menu)
        grid_bar.addWidget(self._v2_account_btn)
        # Phase3b: 网格控件(grid_bar: 冻结/列/筛选排序/cache) + 显示工具条(toolbar: 查找/行高/
        # 撤销重做/导入格式) 合并成数据区上方「一条细工具条」。账户▾ 随后被菜单栏移到右上角 corner。
        ctx_toolbar = QHBoxLayout()
        ctx_toolbar.setContentsMargins(0, 0, 0, 2)
        ctx_toolbar.setSpacing(6)
        ctx_toolbar.addLayout(grid_bar)
        ctx_toolbar.addLayout(toolbar)
        ctx_toolbar.addStretch(1)
        ctx_widget = QWidget()
        ctx_widget.setObjectName("CtxToolbar")  # Phase3c premium: 药丸式按钮
        ctx_widget.setLayout(ctx_toolbar)
        data_layout.addWidget(ctx_widget)
        # Phase6 指标卡条(FreshCart 式): 仅成本汇总顶部显示一排 KPI 卡, 默认隐藏。
        try:
            from costflow.views.shell.metric_cards import MetricCardStrip

            self._v2_metric_strip = MetricCardStrip(data_widget)
            self._v2_metric_strip.setVisible(False)
            data_layout.addWidget(self._v2_metric_strip)
        except Exception as e:
            print(f"metric strip init warning: {e}")
            self._v2_metric_strip = None
        # Compat shims so existing code that references the old radio /
        # button attributes keeps working. The TopToolbar drives the
        # actual UI; these objects just track / mirror state.
        self._v2_rb_contract = None
        self._v2_rb_cost_code = None
        self._v2_view_group = None
        self._v2_undo_btn = None
        self._v2_redo_btn = None

        self.table_model = RecordTableModel(self)
        self.table = QTableView()
        self.table.setModel(self.table_model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setSortingEnabled(False)
        self.table.setAlternatingRowColors(True)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.verticalHeader().setDefaultSectionSize(28)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().sectionClicked.connect(self.show_header_menu)
        self.table.doubleClicked.connect(self.handle_table_double_click)
        self.table.customContextMenuRequested.connect(self.show_table_context_menu)
        self.table.selectionModel().selectionChanged.connect(self.update_selection_stats)
        # Hide the legacy QTableView entirely. Keeping the instance alive
        # preserves all the legacy code paths (selection_stats, copy_selection,
        # downloads, etc.) that still wire into self.table, but the user only
        # sees the new Grid.
        self.table.setVisible(False)
        data_layout.addWidget(self.table)

        # Batch A2: the new costflow Grid widget.
        self._v2_center_stack = None
        self._v2_budget_workbook = None
        self._v2_payment_widget = None  # 付款视角复合控件(大改造III C, 栈页)
        self._v2_metrics_widget = None  # 指标分析复合控件(大改造III C2, 栈页)
        self._v2_cost_report_widget = None  # 成本报告复合控件(大改造III D, 栈页)
        # 指标分析基准指标的逐码/逐合同用户选择(大改造III C2h, 默认建筑面积)。
        self._v2_metrics_benchmark_by_code = {}
        self._v2_metrics_benchmark_by_contract = {}
        try:
            from costflow.views.grid import Grid
            from costflow.views.grid_columns import ViewMode

            self._v2_view_mode = ViewMode.FLOW
            self._v2_dyn_grid = Grid(dropdown_provider=self._dropdown_options, parent=self)
            # ② 管理员放开数据列编辑：local 用户为 admin/super_admin 时开启
            # （完整权限模块以后单独做；现阶段管理员可改所有数据列，计算列仍只读）。
            self._v2_dyn_grid.set_admin_edit_all(self._v2_is_admin_user())
            self._v2_dyn_grid.cellEdited.connect(self._v2_on_cell_edited)
            self._v2_dyn_grid.zoomChanged.connect(self._v2_on_zoom_changed)  # 状态栏缩放 % 同步
            self._v2_dyn_grid.rowClicked.connect(self._v2_on_row_clicked)
            self._v2_dyn_grid.rowDoubleClicked.connect(self._v2_on_row_double_clicked)
            self._v2_dyn_grid.contextRequest.connect(self._v2_grid_context_stub)
            # Phase 8.2 — Excel-like header menu on section click.
            self._v2_dyn_grid.headerMenuRequested.connect(self._v2_show_grid_header_menu)
            # Excel-like 列组 +/- 折叠/展开
            self._v2_dyn_grid.groupToggleRequested.connect(self._v2_on_group_toggle)
            # 大改造III Step4/5: 科目视角左上角 Excel 格子 行/列 级别 + 自定义列集 持久化(SettingsDAO)。
            self._v2_wire_cost_code_levels()
            # Phase 8.5 — live selection statistics on the bottom-right
            # label. selectionChanged fires every time the user changes
            # selection (drag, click, Shift+click, Ctrl+arrow, etc.).
            try:
                sm = self._v2_dyn_grid.selectionModel()
                if sm is not None:
                    sm.selectionChanged.connect(lambda *_: self._v2_update_selection_stats())
            except Exception as e:
                print(f"v2 selection signal wire warning: {e}")
            # 项目预算视角是 Excel 式多标签工作簿(非单 Grid), 用 QStackedWidget 承载:
            # page0 = 普通单 Grid(含科目释义等所有常规视角); page1 = 项目预算工作簿。
            from PyQt6.QtWidgets import QStackedWidget

            from costflow.views.budget_workbook import ProjectBudgetWorkbookWidget

            self._v2_center_stack = QStackedWidget(self)
            self._v2_center_stack.addWidget(self._v2_dyn_grid)
            try:
                self._v2_budget_workbook = ProjectBudgetWorkbookWidget(window=self)
                self._v2_center_stack.addWidget(self._v2_budget_workbook)
            except Exception as e:
                print(f"budget workbook init warning: {e}")
                self._v2_budget_workbook = None
            try:
                from costflow.views.payment_widget import PaymentViewWidget

                self._v2_payment_widget = PaymentViewWidget(self)
                # 时间粒度切换 → 按新粒度重新聚合付款时间轴。
                self._v2_payment_widget.granularity_changed.connect(
                    lambda _g: self._v2_load_payment_view()
                )
                self._v2_center_stack.addWidget(self._v2_payment_widget)
            except Exception as e:
                print(f"payment view init warning: {e}")
                self._v2_payment_widget = None
            try:
                from costflow.views.metrics_widget import MetricsViewWidget

                self._v2_metrics_widget = MetricsViewWidget(self)
                self._v2_metrics_widget.edited.connect(self._v2_on_metrics_edited)
                # 条 5: 指标合同单方右键「打开该合同涉及流程」→ 复用 _v2_show_contract_processes。
                self._v2_metrics_widget.contractProcessesRequested.connect(
                    self._v2_show_contract_processes
                )
                # #16: 指标分析冻结状态变化(切子标签/冻结/取消)→ 刷新工具条「冻结」按钮文案。
                self._v2_metrics_widget.freezeStateChanged.connect(
                    lambda: self._v2_update_freeze_status(0)
                )
                self._v2_metrics_widget.contractFilterChanged.connect(
                    lambda: self._v2_load_metrics_view()
                )
                self._v2_center_stack.addWidget(self._v2_metrics_widget)
            except Exception as e:
                print(f"metrics view init warning: {e}")
                self._v2_metrics_widget = None
            try:
                from costflow.views.cost_report_widget import CostReportWidget

                self._v2_cost_report_widget = CostReportWidget(self)
                self._v2_cost_report_widget.snapshot_requested.connect(
                    self._v2_on_cost_report_capture
                )
                self._v2_cost_report_widget.snapshot_selected.connect(
                    self._v2_on_cost_report_snapshot_selected
                )
                self._v2_cost_report_widget.snapshot_delete_requested.connect(
                    self._v2_on_cost_report_delete_snapshot
                )
                self._v2_cost_report_widget.report_requested.connect(
                    self._v2_on_cost_report_generate
                )
                self._v2_cost_report_widget.export_requested.connect(self._v2_on_cost_report_export)
                self._v2_cost_report_widget.history_requested.connect(
                    self._v2_on_cost_report_history
                )
                self._v2_center_stack.addWidget(self._v2_cost_report_widget)
            except Exception as e:
                print(f"cost report view init warning: {e}")
                self._v2_cost_report_widget = None
            data_layout.addWidget(self._v2_center_stack, 1)
            if self._v2_top_toolbar is not None:
                self._v2_top_toolbar.set_view_mode(ViewMode.FLOW.value)
            self._v2_set_home_view_mode(ViewMode.FLOW.value)
            self._v2_update_subject_group_buttons()
        except Exception as e:
            import traceback

            traceback.print_exc()
            print(f"v2 Grid init failed, falling back to legacy table: {e}")
            self._v2_dyn_grid = None
            # Fall back to the legacy table since the new grid did not
            # appear: restore stretch and make it visible again.
            self.table.setMaximumHeight(16777215)
            self.table.setVisible(True)

        self._v2_grid_summary_bar = QLabel(
            _t("status.grid_summary.default").format(flows=0, lark=0, ramp=0)
            + _t("status.grid_summary.amounts").format(flow_total=0.0, split_total=0.0)
        )
        self._v2_grid_summary_bar.setObjectName("v2_grid_summary_bar")
        self._v2_grid_summary_bar.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self._v2_grid_summary_bar.setStyleSheet(
            "font-size: 13px; font-weight: 600; color: #0f5132; background: transparent;"
        )
        # owner: 与下方「选区」合并成一条底栏, 此处不单独入布局(见 _v2_bottom_bar)。

        # Batch A5: undo/redo stack for cell edits. The TopToolbar buttons
        # are toggled via the canUndoChanged / canRedoChanged signals.
        self._v2_undo_stack = QUndoStack(self)
        # owner 2026-06-26: 撤销历史限 10 步(下拉最多显示最近 10 个, 控制内存; 含深快照命令)。
        # 必须在栈为空(clean)时设, 此处刚构造未 push, 满足 Qt 要求。
        self._v2_undo_stack.setUndoLimit(10)
        if self._v2_top_toolbar is not None:
            self._v2_undo_stack.canUndoChanged.connect(self._v2_top_toolbar.btn_undo.setEnabled)
            self._v2_undo_stack.canRedoChanged.connect(self._v2_top_toolbar.btn_redo.setEnabled)
            self._v2_top_toolbar.btn_undo.setEnabled(False)
            self._v2_top_toolbar.btn_redo.setEnabled(False)
        # 条 7: 数据工具条上的撤销/重做按钮同样跟随撤销栈可用状态。
        self._v2_undo_stack.canUndoChanged.connect(self.btn_undo_tb.setEnabled)
        self._v2_undo_stack.canRedoChanged.connect(self.btn_redo_tb.setEnabled)
        self.btn_undo_tb.setEnabled(False)
        self.btn_redo_tb.setEnabled(False)
        # owner 2026-06-26 WPS 式多步撤销: 给两个按钮挂「最近修改历史」下拉 + 撤销位置变化跳转高亮。
        try:
            from costflow.views.undo_history_menu import UndoHistoryMenu

            self.btn_undo_tb.setMenu(UndoHistoryMenu(self._v2_undo_stack, "undo", self.btn_undo_tb))
            self.btn_redo_tb.setMenu(UndoHistoryMenu(self._v2_undo_stack, "redo", self.btn_redo_tb))
        except Exception as e:  # pragma: no cover - defensive
            print(f"undo history menu init warning: {e}")
        self._v2_undo_prev_index = self._v2_undo_stack.index()
        self._v2_undo_stack.indexChanged.connect(self._v2_on_undo_index_changed)
        QShortcut(QKeySequence("Ctrl+Z"), self, activated=self._v2_undo_stack.undo)
        QShortcut(QKeySequence("Ctrl+Y"), self, activated=self._v2_undo_stack.redo)
        QShortcut(QKeySequence("Ctrl+Shift+Z"), self, activated=self._v2_undo_stack.redo)

        self.lbl_selection_stats = QLabel(
            _t("status.selection.full").format(
                count=0,
                total=0.0,
                average=0.0,
                minimum=0.0,
                maximum=0.0,
            )
        )
        self.lbl_selection_stats.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.lbl_selection_stats.setStyleSheet(
            "font-size: 13px; font-weight: bold; color: #188038; background: transparent;"
        )
        # owner: 把「当前展示…」与「选区…」合并成一条底栏(左=当前展示 / 右=选区), 视觉更统一。
        self._v2_bottom_bar = QWidget(data_widget)
        self._v2_bottom_bar.setObjectName("v2_bottom_bar")
        self._v2_bottom_bar.setStyleSheet(
            "#v2_bottom_bar { background: #e9f5ee; border: 1px solid #b7dfc4; border-radius: 8px; }"
        )
        _bb = QHBoxLayout(self._v2_bottom_bar)
        _bb.setContentsMargins(12, 5, 12, 5)
        _bb.setSpacing(14)
        _bb.addWidget(self._v2_grid_summary_bar, 1)
        _bb.addWidget(self.lbl_selection_stats, 0)
        data_layout.addWidget(self._v2_bottom_bar)
        # 条 16: 底部「高级功能」提示条已按 owner 要求移除。
        self.budget_box = QGroupBox()
        budget_layout = QHBoxLayout(self.budget_box)
        budget_layout.setContentsMargins(8, 8, 8, 8)
        self.btn_scope_excel = QPushButton("打开科目释义 Excel")
        self.btn_al_budget = QPushButton("AL Homes Budget")
        self.btn_alera_budget = QPushButton("Alera Home Budget")
        self.btn_dynamic_cost = QPushButton("线上动态成本")
        budget_layout.addWidget(QLabel("科目释义与预算栏"))
        budget_layout.addWidget(self.btn_scope_excel)
        budget_layout.addWidget(self.btn_al_budget)
        budget_layout.addWidget(self.btn_alera_budget)
        budget_layout.addWidget(self.btn_dynamic_cost)
        budget_layout.addStretch()
        self.budget_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.data_panel = data_widget
        root.addWidget(data_widget, 1)
        data_col.set_card(data_widget)  # 让画布在卡片几何后绘柔和阴影

        # 大改造 Part1 Phase3/Phase6: 顶部菜单栏(全局操作) + 右上角账户/软件信息。
        # Phase6 视觉统一: 用与侧边栏同系的【深色磨玻璃顶栏】(setMenuWidget)替代白色 QMenuBar,
        # 消除「侧栏深 / 菜单栏白」的割裂; 菜单做成 图标+文字 按钮, 悬停放大上浮(Apple-dock 感)。
        # 账户(_v2_account_btn)/软件信息(btn_info) 已在前面建好, 顶栏把它们移到右侧并深色化。
        # 零新逻辑: 动作 action_id 完全不变(与 build_top_menu_bar 共用 build_menus)。
        try:
            from costflow.views.shell.top_bar import build_top_bar

            self.setMenuWidget(build_top_bar(self))
        except Exception as e:
            import traceback

            traceback.print_exc()
            print(f"top bar init failed: {e}")

        self.download_box = QGroupBox()
        download_layout = QGridLayout(self.download_box)
        self.btn_select_dir = QPushButton("选择保存地址")
        self.lbl_dir_status = QLabel("尚未选择保存路径")
        self.lbl_dir_status.setStyleSheet("color: #d93025; font-weight: bold;")
        self.cmb_save_mode = QComboBox()
        self.cmb_save_mode.addItem("按Lark流程归类保存", SAVE_MODE_DIRECT)
        self.cmb_save_mode.addItem("按成本代码归类后再按Lark流程归类保存", SAVE_MODE_COST_CODE)
        self.cmb_save_mode.addItem("直接保存到所选地址", SAVE_MODE_FLAT)
        self.chk_show_browser = QCheckBox("显示下载浏览器窗口")
        self.btn_start = QPushButton("开始下载筛选出的附件")
        self.btn_pause = QPushButton("暂停下载")
        self.btn_resume = QPushButton("继续下载")
        self.btn_cancel = QPushButton("取消下载")
        self.btn_retry_failed = QPushButton("手动重试失败任务")
        self.lbl_download_hint = QLabel(
            "批量下载：选择保存地址和保存方式后点击开始。单个下载：在数据展示栏某一行右键选择下载。翻译：右键单元格选择翻译，需联网。"
        )
        self.lbl_download_hint.setWordWrap(True)
        self.lbl_task_stats = QLabel("数量：总0 已下载0 剩余0 成功0 失败0")
        self.lbl_file_stats = QLabel("文件：成功0")
        self.lbl_time_stats = QLabel("时间：预测总时间00:00:00 已用00:00:00 剩余00:00:00")
        self.btn_start.setEnabled(False)
        self.btn_pause.setEnabled(False)
        self.btn_resume.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        self.btn_retry_failed.setEnabled(False)
        download_layout.addWidget(self.btn_select_dir, 0, 0)
        download_layout.addWidget(self.lbl_dir_status, 0, 1, 1, 2)
        download_layout.addWidget(QLabel("保存方式"), 0, 3)
        download_layout.addWidget(self.cmb_save_mode, 0, 4)
        download_layout.addWidget(self.chk_show_browser, 0, 5)
        download_layout.addWidget(self.btn_start, 1, 0)
        download_layout.addWidget(self.btn_pause, 1, 1)
        download_layout.addWidget(self.btn_resume, 1, 2)
        download_layout.addWidget(self.btn_cancel, 1, 3)
        download_layout.addWidget(self.btn_retry_failed, 1, 4)
        download_layout.addWidget(self.lbl_download_hint, 2, 0, 1, 6)
        download_layout.addWidget(self.lbl_task_stats, 3, 0, 1, 2)
        download_layout.addWidget(self.lbl_file_stats, 3, 2)
        download_layout.addWidget(self.lbl_time_stats, 3, 3, 1, 3)
        self.download_tab_layout.addWidget(QLabel("下载功能栏"))
        self.download_tab_layout.addWidget(self.download_box)
        # Phase 7.3 — budget_box surface is provided by the scope toolbar above
        # the grid, so the legacy copy in this tab stays hidden.
        self.budget_box.setVisible(False)
        self.download_tab_layout.addStretch()
        if self._v2_ribbon is not None:
            if self._v2_top_toolbar is not None:
                self._v2_ribbon.add_page("开始", self._v2_top_toolbar)
            self._v2_ribbon.add_page("数据源", self.filter_tab)
            self._v2_ribbon.add_page("组合筛选", self.combo_tab)
            self._v2_ribbon.add_page("下载", self.download_tab)
            self.controls_layout.addWidget(self._v2_ribbon)
        QTimer.singleShot(0, self.adjust_controls_splitter_height)

        self.filter_timer = QTimer(self)
        self.filter_timer.setSingleShot(True)
        self.filter_timer.setInterval(250)
        self.filter_timer.timeout.connect(self.apply_filters)
        # 项目1: 不再连接 cmb_door_filter 的信号（控件已删除）。
        # 数据源/状态筛选改为只标记“待确认”，不自动重新筛选；
        # 真正应用由 btn_apply_source_filter 触发。
        self.cmb_source_filter.checkedChanged.connect(self._on_source_filter_pending)
        self.cmb_status_filter.checkedChanged.connect(self._on_source_filter_pending)
        self.btn_apply_source_filter.clicked.connect(self._on_source_filter_confirmed)
        # 项目3: 旧组合筛选按钮已删除，不再连接。
        self.btn_columns.clicked.connect(self.show_column_menu)
        self.btn_group_cost.clicked.connect(self.toggle_cost_grouping)
        self.btn_export_excel.clicked.connect(lambda: self.export_data("excel"))
        self.btn_export_csv.clicked.connect(lambda: self.export_data("csv"))
        self.btn_find.clicked.connect(self.show_search_dialog)
        self.btn_detach_table.clicked.connect(self.show_detached_table)
        # 条 9: 行高切换按钮(btn_row_height)已在创建时绑定 _toggle_row_height。
        self.btn_select_dir.clicked.connect(self.select_directory)
        self.btn_start.clicked.connect(self.start_download_initial)
        self.btn_pause.clicked.connect(self.pause_download)
        self.btn_resume.clicked.connect(self.resume_download)
        self.btn_cancel.clicked.connect(self.cancel_download)
        self.btn_retry_failed.clicked.connect(self.retry_failed_tasks)
        self.btn_scope_excel.clicked.connect(self.open_scope_excel)
        self.btn_al_budget.clicked.connect(
            lambda: webbrowser.open(
                "https://z1wxnr4c1l.sg.larksuite.com/sheets/Qm6qsfHvbhUhR6tpHN8uBtlfsjf?sheet=xmx1Vp"
            )
        )
        self.btn_alera_budget.clicked.connect(
            lambda: webbrowser.open(
                "https://z1wxnr4c1l.sg.larksuite.com/sheets/DwCjscL0ZhSqkBtnCbflN0VMg0c?sheet=0MzXBe"
            )
        )
        self.btn_dynamic_cost.clicked.connect(
            lambda: webbrowser.open(
                "https://z1wxnr4c1l.sg.larksuite.com/wiki/QYb2wbE04igkHhkplqrlpkp0gqg?table=tblgPRgxFv8UiQQe&view=vew3ukw5NP"
            )
        )

        QShortcut(QKeySequence.StandardKey.Copy, self.table, self.copy_selection)
        QShortcut(QKeySequence("Ctrl+F"), self, self.show_search_dialog)

    def apply_branding(self):
        icon_path = asset_path("logo.png")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

    def excel_requirements_text(self):
        return (
            "请选择 Lark&Ramp 动态数据 Excel 文件，程序按固定格式识别：\n\n"
            "1. 工作表名称必须是：Lark&Ramp_total。\n"
            "2. 程序按固定物理列读取，Q/R 的 D门牌号、FG门牌号可以隐藏但不能删除。\n"
            "3. 必需列：A 流程类型、B Request No.、C Status、D 流程描述PROJECT、E 是否有附件、F URL、"
            "G 附件数量、H Reason for payment、I Details、J 流程描述COST CODE、K 软件分析COST CODE、"
            "L 付款人、M 收款人、N Amount、O 流程拆分Amount、P 软件拆分Amount、Q D门牌号、R FG门牌号、"
            "S 流程描述项目地址、T 软件分析项目地址、U 流程拆分行、V 拆分金额依据、W 备注。\n"
            "4. A 列类型支持 Speed Request1/2/3、Payment - Entity Expense、Payment - Project Expense、"
            "Payment - Project Expense (Hard Cost)、Payment - Project Expense (Soft Cost)、Ramp。\n"
            "5. C 列必须是 Ramp，或 Lark 流程状态：Approved、Recalled、Rejected、Under Review。\n"
            "6. 前端可编辑列只写回软件分析COST CODE、软件分析项目地址、软件拆分Amount和备注；"
            "流程描述、付款信息、状态编号和隐藏缓存列保持只读。"
        )

    def show_excel_requirements(self):
        QMessageBox.information(self, "Excel 文件格式说明", self.excel_requirements_text())

    # 项目3: 旧组合筛选 ComboConditionRow 已删除；保留以下方法的空实现，
    # 供仍调用它们的兼容代码使用（v2 ComboFilterPanel 已接管真实筛选逻辑）。
    def add_combo_condition_row(self):
        return None

    def remove_combo_condition_row(self, row):
        return None

    def combo_conditions(self):
        return []

    def _v2_on_project_filter_expand(self, expanded: bool):
        """项目筛选浮层下拉开/关时, 抑制/恢复 ribbon "点外部自动收起"。

        候选区已改为独立顶层浮层窗(高度按屏幕算, 不受 ribbon/控件区高度限制)。
        浮层在网格上方, 点它属于"ribbon 外部"会触发 ribbon 自动收起、连带隐藏内联
        搜索框 → 打开浮层期间抑制该自动收起; 关闭后恢复。
        """
        ribbon = getattr(self, "_v2_ribbon", None)
        if ribbon is not None and hasattr(ribbon, "set_autocollapse_suppressed"):
            ribbon.set_autocollapse_suppressed(expanded)

    def adjust_controls_splitter_height(self):
        if not hasattr(self, "controls_container"):
            return
        max_controls_height = max(360, int(max(self.height(), 620) * 0.45))
        if getattr(self, "_v2_ribbon", None) is not None:
            self.controls_container.setMaximumHeight(max_controls_height)
            self.controls_container.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
            )
            return
        controls_height = min(self.controls_layout.sizeHint().height() + 8, max_controls_height)
        self.controls_container.setMaximumHeight(controls_height)
        self.controls_container.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )

    def show_detached_table(self):
        # Phase 12 — prefer the v2 grid clone when the new UI is enabled so
        # the detached window reflects the same column groupings, hidden
        # columns, freeze settings, and split-row colors as the main grid.
        if self._v2_dyn_grid is not None:
            dlg = V2GridDetachedDialog(self)
            dlg.show()
            dlg.raise_()
            dlg.activateWindow()
            # Keep a reference so the GC doesn't kill the window.
            if not hasattr(self, "_v2_detached_dialogs"):
                self._v2_detached_dialogs = []
            self._v2_detached_dialogs.append(dlg)
            dlg.finished.connect(
                lambda _=None, d=dlg: (
                    self._v2_detached_dialogs.remove(d) if d in self._v2_detached_dialogs else None
                )
            )
            return
        if self.detached_table_window is None:
            self.detached_table_window = TableViewerDialog(self)
            self.detached_table_window.finished.connect(
                lambda _=None: setattr(self, "detached_table_window", None)
            )
        self.detached_table_window.show()
        self.detached_table_window.raise_()
        self.detached_table_window.activateWindow()
        self.detached_table_window.refresh_row_height()

    def _toggle_row_height(self, checked: bool):
        # 条 9: 合并后的行高切换按钮。勾选=自动(按内容换行), 取消=默认(紧凑)。
        from costflow.services.i18n import t

        self.btn_row_height.setText(t("tb.row_height.auto") if checked else t("tb.row_height.default"))
        if checked:
            self.apply_auto_row_height()
        else:
            self.reset_row_height()

    def apply_auto_row_height(self):
        self.auto_row_height_enabled = True
        if self._v2_dyn_grid is not None:
            self._v2_dyn_grid.setWordWrap(True)
            self._v2_dyn_grid.verticalHeader().setSectionResizeMode(
                QHeaderView.ResizeMode.ResizeToContents
            )
            self._v2_dyn_grid.resizeRowsToContents()
            return
        self.table.setWordWrap(True)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.resizeRowsToContents()
        if self.detached_table_window:
            self.detached_table_window.apply_auto_row_height()

    def reset_row_height(self):
        self.auto_row_height_enabled = False
        if self._v2_dyn_grid is not None:
            self._v2_dyn_grid.verticalHeader().setSectionResizeMode(
                QHeaderView.ResizeMode.Interactive
            )
            self._v2_dyn_grid.verticalHeader().setDefaultSectionSize(22)
            for row in range(self._v2_dyn_grid.model().rowCount()):
                self._v2_dyn_grid.setRowHeight(row, 22)
            return
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.verticalHeader().setDefaultSectionSize(28)
        for row in range(self.table_model.rowCount()):
            self.table.setRowHeight(row, 28)
        if self.detached_table_window:
            self.detached_table_window.reset_row_height()

    def set_table_sorting_enabled(self, enabled):
        self.table.horizontalHeader().setEnabled(enabled)
        if self.detached_table_window:
            self.detached_table_window.table.horizontalHeader().setEnabled(enabled)

    def refresh_table_row_heights(self):
        if self.auto_row_height_enabled:
            self.table.resizeRowsToContents()
        else:
            self.table.verticalHeader().setDefaultSectionSize(28)
        if self.detached_table_window:
            self.detached_table_window.refresh_row_height()

    # ------------------------------------------------------------------
    # Batch A — v2 data pipeline + grid integration
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Phase 1.5 — split-row precompute + persistent cache
    # ------------------------------------------------------------------

    # Phase 1.5 — the persistent split cache makes the previous 2,000-record
    # truncation unnecessary; QTableView is fully virtualised by Qt. We keep a
    # soft warning threshold so the user notices when filters are too wide.
    V2_GRID_WARN_RECORD_COUNT = 10000

    # ---- 多项目矩阵视角 ----------------------------------------------------
    # ---- 矩阵开关 / 批量展开折叠 / 自定义明细列 -----------------------------
    # ---- per-user filter persistence ---------------------------------------
    # ---- cache / conflict management ---------------------------------------
    # ---- Freeze column controls (Fix 2) -----------------------------------
    # ---- TopToolbar action dispatcher (Batch B1) --------------------------
    # ------------------------------------------------------------------
    # Phase 8.5 — v2 grid selection statistics
    # ------------------------------------------------------------------

    # owner 2026-06-26 (560 报障 Bug2): 选区合计原靠写死白名单, 漏了全部 subject_* 金额列(已发生/待发生/
    # 动态/超支/结余等) → 科目视角选任何成本列都显 0, 看着像全坏。改判 GridColumn.is_amount, 自动覆盖
    # 现有 + 将来所有金额列(每个金额列定义即带 is_amount=True), 永不再漏。白名单已退役。

    def _v2_wire_widget_tables(self, widget) -> None:
        """owner 2026-06-26 (560 后续): 给 widget 视图(付款/项目预算/指标)内所有 QTableView 接选区合计。
        findChildren 找全部内表(标签页 / 汇总+明细表等), 逐个接(已接的 selectionModel 自动跳过)。每次切到
        该视图、数据加载后调一次 → 覆盖重建的表。cost report 无表则 findChildren 返空, 无副作用。"""
        try:
            from PyQt6.QtWidgets import QTableView

            for t in widget.findChildren(QTableView) if widget is not None else []:
                self._v2_wire_selection_stats(t)
        except Exception as e:  # noqa: BLE001
            print(f"_v2_wire_widget_tables warning: {e}")

    def _v2_wire_selection_stats(self, table) -> None:
        """owner 2026-06-26 (560 后续): 给任意 QTableView 接选区合计 —— 选区变化即更新底部
        lbl_selection_stats。供 widget 视图(付款/项目预算/指标)的内表接入(主网格在创建时已接)。
        setModel 会换 selectionModel, 故每次(重)建/换模型后调用本方法重接。失败静默。"""
        try:
            sm = table.selectionModel() if table is not None else None
            if sm is None:
                return
            # 防重复接(同一 selectionModel 接一次即可); 标记挂在 selectionModel 对象上。
            if getattr(sm, "_v2_sel_stats_wired", False):
                return
            sm._v2_sel_stats_wired = True
            sm.selectionChanged.connect(lambda *_: self._v2_update_selection_stats(table))
        except Exception as e:  # noqa: BLE001
            print(f"_v2_wire_selection_stats warning: {e}")

    @staticmethod
    def _selection_amount_values(model, indexes, cols, grid=None) -> list:
        """选中单元格的数值列表(选区合计纯逻辑, 易测): ``cols`` 非 None(主网格 GridModel) 只取
        ``is_amount`` 金额列; ``cols`` None(widget QStandardItemModel 无列元数据) 取**任何能解析成数字**
        的单元格(Excel 式, 文本/非数字自然跳过)。去千分位/货币/百分号符号后 float。"""
        from PyQt6.QtCore import Qt as _Qt

        span_origin = {}
        if grid is not None and hasattr(grid, "span_origin_map"):
            try:
                span_origin = grid.span_origin_map() or {}
            except Exception:  # noqa: BLE001
                span_origin = {}
        counted_cells: set[tuple[int, int]] = set()
        vals: list = []
        for ix in indexes:
            if not ix.isValid():
                continue
            row = ix.row()
            col_idx = ix.column()
            if grid is not None:
                try:
                    if grid.isRowHidden(row) or grid.isColumnHidden(col_idx):
                        continue
                except Exception:  # noqa: BLE001
                    pass
            row, col_idx = span_origin.get((row, col_idx), (row, col_idx))
            cell_key = (row, col_idx)
            if cell_key in counted_cells:
                continue
            counted_cells.add(cell_key)
            if cols is not None:
                col = cols[col_idx] if 0 <= col_idx < len(cols) else None
                if col is None or not getattr(col, "is_amount", False):
                    continue
            data_ix = model.index(row, col_idx) if (row, col_idx) != (ix.row(), ix.column()) else ix
            raw = model.data(data_ix, _Qt.ItemDataRole.DisplayRole) or ""
            text = str(raw).replace(",", "").replace("$", "").replace("%", "").strip()
            if not text or text in {"-", "—"}:
                continue
            try:
                vals.append(float(text))
            except ValueError:
                continue
        return vals

    def _v2_update_selection_stats(self, grid=None) -> None:
        """Recompute and display selection-amount statistics for ``grid`` (默认主网格)。

        owner 2026-06-26 (560 后续): 全视角通用 —— 主网格(GridModel)按 ``GridColumn.is_amount`` 只合计
        金额列(避开工程量/比率); widget 视图(QStandardItemModel 无 is_amount)则合计**任何能解析成数字**
        的选中单元格(Excel 式)。底部 ``lbl_selection_stats`` 就地更新。
        """
        grid = grid if grid is not None else self._v2_dyn_grid
        if grid is None or not hasattr(self, "lbl_selection_stats"):
            return
        try:
            sm = grid.selectionModel()
            if sm is None:
                return
            model = grid.grid_model() if hasattr(grid, "grid_model") else grid.model()
            if model is None:
                return
            cols = model.columns() if hasattr(model, "columns") else None
            values = self._selection_amount_values(model, sm.selectedIndexes(), cols, grid)
            count = len(values)
            if count == 0:
                self.lbl_selection_stats.setText(
                    "选区：金额数量 0 合计 0.00 平均 0.00 最小 0.00 最大 0.00"
                )
                return
            total = sum(values)
            avg = total / count
            mn = min(values)
            mx = max(values)
            self.lbl_selection_stats.setText(
                f"选区：金额数量 {count} 合计 {total:,.2f} 平均 {avg:,.2f} "
                f"最小 {mn:,.2f} 最大 {mx:,.2f}"
            )
        except Exception as e:
            # Never let stats updates crash the grid signal flow.
            print(f"_v2_update_selection_stats warning: {e}")

    # ------------------------------------------------------------------
    # Phase 7.2 — default combo conditions
    # ------------------------------------------------------------------

    def _apply_default_combo_conditions(self) -> None:
        """Seed the v2 ComboFilterPanel with the user's preferred defaults.

        Per the spec (item 1.⑦ + Phase 7.2):
            * 流程类型 should default to Speed Lark / Ramp / Payment Hard Cost
            * 流程状态 should default to Approved / Under Review / Ramp

        The implementation uses an "include keywords" condition because the
        existing ``ComboFilterPanel`` data model supports exactly that.
        """
        panel = self._v2_combo_panel
        if panel is None:
            return
        try:
            from costflow.schema import DEFAULT_FLOW_TYPE_FILTER, DEFAULT_STATUS_FILTER
            from costflow.views.combo_filter import ComboCondition

            defaults = [
                ComboCondition(
                    keys=["flow_type"],
                    exclude=False,
                    all_fields=False,
                    terms=list(DEFAULT_FLOW_TYPE_FILTER),
                ),
                ComboCondition(
                    keys=["flow_status"],
                    exclude=False,
                    all_fields=False,
                    terms=list(DEFAULT_STATUS_FILTER),
                ),
            ]
            panel.apply_default_conditions(defaults)
        except Exception as e:
            print(f"_apply_default_combo_conditions warning: {e}")

    # ------------------------------------------------------------------
    # Phase 9.2 — Scope/Budget toolbar (warm-color row above the v2 grid)
    # ------------------------------------------------------------------

    def _scope_bar_action(self, action_id: str) -> None:
        """Open the Excel file backing the clicked scope-bar button."""
        import subprocess

        # 项目 7 — 在线表格菜单从顶栏迁到此处后，由本方法统一调度。
        if action_id.startswith("online.") or action_id in {
            "scope.budget_alhomes",
            "scope.budget_alera",
            "scope.dynamic_cost",
        }:
            try:
                from costflow.services.embed_browser import ONLINE_LINKS
            except Exception:
                ONLINE_LINKS = {}
            item = ONLINE_LINKS.get(action_id)
            url = item[1] if item else ""
            if not url:
                return
            try:
                webbrowser.open(url)
            except Exception as e:
                QMessageBox.warning(self, "在线表格", f"无法打开链接：{e}")
            return
        targets = {
            "scope.explanation": "Explanation of Scope 中英文.xlsx",
        }
        fname = targets.get(action_id)
        if not fname:
            return
        path = input_path(fname, self.script_dir())
        if not os.path.isfile(path):
            QMessageBox.information(
                self,
                "未找到文件",
                f"未找到「{fname}」。\n请放置该文件到程序目录后再点击此按钮。",
            )
            return
        try:
            if os.name == "nt":
                os.startfile(path)
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as e:
            QMessageBox.warning(self, "打开失败", f"无法打开文件:\n{e}")

    # ------------------------------------------------------------------
    # Phase 8.2 — Excel-like header menu
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Phase 16 — Explanation-of-Scope file import (copies into script dir)
    # ------------------------------------------------------------------

    def _show_scope_file_menu(self, button, pos) -> None:
        menu = QMenu(self)
        menu.addAction("打开当前版本", self.open_scope_excel)
        menu.addAction("更换科目释义版本…", self._v2_import_scope_file)
        menu.exec(button.mapToGlobal(pos))

    # ------------------------------------------------------------------
    # Phase 6.2 — Budget file import
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Phase 5 — Contract engine bridge for the presenter
    # ------------------------------------------------------------------

    def _v2_build_contracts_by_row(
        self, split_engine, records=None, hide_split_row_ids=None
    ) -> dict:
        """Return a ``row_id -> contract dict`` mapping the presenter accepts.

        Each contract dict has keys consumed by ``presenter._populate``:
        ``name``, ``total_amount``, ``amount``, ``kind``,
        ``standalone_change``, ``paid``, ``cum_ratio``, ``remaining``,
        ``overpaid``, ``amount_confirmed``.
        """
        out: dict = {}
        from costflow.views import presenter as _presenter

        if self._costflow_db is None or split_engine is None:
            _presenter.set_contract_match_context()
            return out
        # ★owner 关切「改了识别/台账/导入/预算… 是否都会重算」: 这里**不缓存**, 每次刷新都按当前
        # 台账 + 当前识别结果**现算**合同匹配 —— 任何改动(识别下拉换码/换项目/换收款单位、合同台账
        # 增删改导、主数据变化…)下次刷新立刻反映, 绝不出现旧数据。match_contracts 已索引化, 整段
        # ~265ms 可接受(此前卡 73 秒是 O(叶子×合同) 的旧匹配, 已修)。如需更快再加按输入指纹的缓存。
        result = self._v2_compute_contract_match(split_engine)
        if result is None:
            _presenter.set_contract_match_context()
            return out
        all_out = result.contracts_by_row
        if records is not None:
            # ★大改造III(owner 2026-06-13, 850 合同金额虚高 bug): 多项目流程的子行跨项目, 项目
            # 筛选已**叶子级隐藏**别项目子行(``hide_split_row_ids``); 这里原先遍历**全部**子行取
            # 在册项目 → 把别项目(如 S0054)的合同台账也聚进来(850 自身无合同台账, 却显示 3212 万)。
            # 修复=跳过被隐藏的子行, 在册项目集只含可见叶子的项目, 与预算/动态列同口径。缺省(无
            # 筛选)时 hide 为空 → 行为不变。
            hide = hide_split_row_ids or set()
            visible_ids = set()
            inscope_projects = set()
            for rec in records:
                for sr in split_engine.rows_by_record.get(rec.record_id, []) or []:
                    if hide and getattr(sr, "row_id", None) in hide:
                        continue
                    visible_ids.add(sr.row_id)
                    pj = str(getattr(sr, "recognized_project_name", "") or "").strip().casefold()
                    if pj:
                        inscope_projects.add(pj)
            # 本批5: 科目视角「合同范围/合同金额」只取当前在册项目的合同台账聚合(按项目分桶),
            # 不再全局聚合(否则 560 会冒出别项目的 SWPPP 合同 + 金额离谱)。
            # ★Owner 2026-06-24: scope_dicts 多带回合同 dict 列表(含 vendor/method/total_amount),
            # 供 presenter 无流程合同分支显完整 metadata。
            scoped_names, scoped_amt, scoped_dicts = self._v2_scoped_contract_maps(
                result, inscope_projects
            )
            _presenter.set_contract_match_context(
                scoped_names,
                result.ambiguous_row_ids,
                scoped_amt,
                commitment_by_code=self._v2_commitment_by_code(inscope_projects),
                dicts_by_code=scoped_dicts,
            )
            return {rid: all_out[rid] for rid in visible_ids if rid in all_out}
        # 无 records 限定(全量) → 用全局聚合。
        # ★Owner 2026-06-24: 全量分支同款带 dicts_by_code(由 _v2_scoped_contract_maps 空 inscope 分支
        # 跨项目按 contract_id 去重合并; 不直接用 result.dicts_by_project_code 因为它键是 (proj,code))。
        _, _, _scope_dicts_global = self._v2_scoped_contract_maps(result, set())
        _presenter.set_contract_match_context(
            result.contract_names_by_code,
            result.ambiguous_row_ids,
            result.incurred_by_code,  # R6: 科目视角「合同金额」列(各码台账拆分承诺额)
            commitment_by_code=self._v2_commitment_by_code(None),  # 全量: 所有项目承诺
            dicts_by_code=_scope_dicts_global,
        )
        return dict(all_out)

    def _v2_commitment_by_code(self, inscope_projects):
        """v18 承诺口径(owner 2026-06-20): 当前范围每叶子码「已签合同承诺额」, 供 presenter 各视角逐码
        已发生 = max(承诺,实付)、无流程合同码也显示(Stucco)。``inscope_projects`` = 归一项目名集合
        (None=全量所有项目)。台账无变化时与 cost_summary 的 _commitment_incurred_by_project 同口径 →
        科目/费用类别明细 == 合计 == 状态栏。索引建不出 → None(presenter 回退旧口径)。"""
        ci = (
            self._v2_build_commitment_index()
            if hasattr(self, "_v2_build_commitment_index")
            else None
        )
        if ci is None:
            return None
        out: dict = {}
        if inscope_projects is None:
            for (_proj, code), amt in ci.commitment_by_project_code.items():
                out[code] = round(out.get(code, 0.0) + amt, 2)
        else:
            for proj in inscope_projects:
                for code, amt in ci.commitment_for_project(proj).items():
                    out[code] = round(out.get(code, 0.0) + amt, 2)
        return out

    # ---- 视角内缩放(owner 2026-06-20): 状态栏缩放 % 指示 + 复位 -----------------------
    def _v2_on_zoom_changed(self, z: float) -> None:
        """主网格缩放倍率变化 → 状态栏显示 %(Excel 式)。"""
        lbl = getattr(self, "lbl_zoom", None)
        if lbl is not None:
            try:
                lbl.setText(f"缩放 {round(float(z) * 100)}%")
            except RuntimeError:
                pass

    def _v2_reset_zoom(self) -> None:
        """点状态栏缩放标签 / 工具菜单 → 主网格复位 100%。"""
        g = getattr(self, "_v2_dyn_grid", None)
        if g is not None and hasattr(g, "reset_zoom"):
            try:
                g.reset_zoom()
            except RuntimeError:
                pass

    def _v2_toggle_frameless(self, on: bool) -> None:
        """切换无边框窗口(owner 2026-06-20, **默认关**)。开 → 既有深色顶栏(menuWidget)当标题栏
        (拖动/双击最大化/四角缩放/最小化·最大化·关闭按钮); 关 → 还原原生带框窗口。"""
        try:
            from costflow.views.shell import frameless as _f

            if on:
                _f.enable_frameless(self, self.menuWidget())
            else:
                _f.disable_frameless(self)
        except Exception as e:  # noqa: BLE001 — 切换失败不应崩主窗
            print(f"_v2_toggle_frameless warning: {e}")

    def _v2_scoped_contract_maps(self, result, inscope_projects):
        """本批5: 把合同匹配结果的「按(项目,码)」聚合, 收敛成当前在册项目的「按码」聚合。

        ``inscope_projects`` = 归一化(strip+casefold)的项目名集合(取自可见叶子的 recognized
        project)。返回 (names_by_code, amount_by_code, dicts_by_code), 只含这些项目的合同。空集合(无可
        识别项目)时回退全局, 避免误清空。

        ★Owner 2026-06-24 加 dicts_by_code: presenter Branch B 显无流程合同 metadata 用; 全局
        ContractMatchResult.dicts_by_project_code 在此按 inscope_projects 收敛, 同合同(name)只一份。"""
        from collections import defaultdict

        if not inscope_projects:
            # 全局: dicts_by_code 由 dicts_by_project_code 跨项目去重(按 contract_id) 合并。
            dicts: dict = defaultdict(list)
            seen: dict = defaultdict(set)
            for (proj, code), ds in (result.dicts_by_project_code or {}).items():
                for d in ds:
                    cid = str(d.get("contract_id") or "")
                    if cid and cid not in seen[code]:
                        seen[code].add(cid)
                        dicts[code].append(d)
            return (
                dict(result.contract_names_by_code),
                dict(result.incurred_by_code),
                dict(dicts),
            )
        names: dict = defaultdict(list)
        amt: dict = defaultdict(float)
        dicts: dict = defaultdict(list)
        seen: dict = defaultdict(set)
        for (proj, code), v in (result.incurred_by_project_code or {}).items():
            if proj in inscope_projects:
                amt[code] += v
        for (proj, code), nms in (result.names_by_project_code or {}).items():
            if proj in inscope_projects:
                for n in nms:
                    if n not in names[code]:
                        names[code].append(n)
        for (proj, code), ds in (result.dicts_by_project_code or {}).items():
            if proj in inscope_projects:
                for d in ds:
                    cid = str(d.get("contract_id") or "")
                    if cid and cid not in seen[code]:
                        seen[code].add(cid)
                        dicts[code].append(d)
        return (
            dict(names),
            {k: round(v, 2) for k, v in amt.items()},
            dict(dicts),
        )

    def _v2_contract_match_fingerprint(self, split_engine) -> tuple:
        """修#1 (卡顿·合同匹配缓存·2026-06-24): match_contracts 全部输入的廉价指纹。

        match_contracts 是纯函数, 输出仅依赖 (leaves, contracts, overrides)。本指纹 over-key 覆盖
        全部输入维度, 任一变即重算 (owner 铁律: 宁可多重建, 绝不命中陈旧):
          1-3. 合同台账 / 科目字典 / 主数据(含别名映射表)指纹 —— 含 sync 拉来的台账/字典/主数据变化
          4. override 指纹 COUNT+MAX(updated_at)+SUM(revision) —— ★对抗审查漏洞#3: 15ms 时钟分辨率下
             清空+重选同 row_id 两次 UPDATE 可能同 updated_at, COUNT 也没变 → 加 SUM(revision) 严格单调
          5. _v2_db_generation —— ★对抗审查漏洞#1/#2: 项目别名(settings)/单格识别码 等编辑路径都 bump 它,
             而它们不动 cloud_* 表 → 只靠表指纹会漏 (settings 表没 updated_at 列)
          6. _v2_project_alias_version —— 别名 belt-and-suspenders
          7. _v2_grid_content_fp() —— flow+split 内容指纹, 捕获叶子 (split_rows) 变化含 sync 拉来的拆分行
        """
        db = self._costflow_db
        ledger_fp = dict_fp = master_fp = ""
        try:
            from costflow.services.split_cache import (
                _contract_ledger_fingerprint,
                _cost_code_dict_fingerprint,
                _master_data_fingerprint,
            )

            ledger_fp = _contract_ledger_fingerprint(db)
            dict_fp = _cost_code_dict_fingerprint(db)
            master_fp = _master_data_fingerprint(db)
        except Exception:
            pass
        override_fp = ""
        try:
            row = db.fetchone_ro(
                "SELECT COUNT(*) AS n, COALESCE(MAX(updated_at),'') AS mx, "
                "COALESCE(SUM(revision),0) AS sr FROM cloud_contract_row_overrides "
                "WHERE org_id='local' AND COALESCE(is_deleted,0)=0"
            )
            if row is not None:
                override_fp = f"{int(row['n'] or 0)}:{row['mx']}:{int(row['sr'] or 0)}"
        except Exception:
            pass
        return (
            ledger_fp,
            dict_fp,
            master_fp,
            override_fp,
            int(getattr(self, "_v2_db_generation", 0)),
            int(getattr(self, "_v2_project_alias_version", 0)),
            self._v2_grid_content_fp() if hasattr(self, "_v2_grid_content_fp") else "",
        )

    def _v2_compute_contract_match(self, split_engine):
        """重算合同匹配(重活, 仅缓存失效时调用)。取全部叶子 + 全部合同 → match_contracts。

        修#1: 按 7 段输入指纹缓存 (落实 owner line 2716 自己的 TODO「如需更快再加按输入指纹的缓存」)。
        命中返回上次 ContractMatchResult (frozen dataclass, 无可变状态, 多次取出值字节相等)。
        flag COSTFLOW_CONTRACT_MATCH_CACHE=0 退回每次现算。"""
        import os as _os

        from costflow.views import presenter as _presenter  # noqa: F401 (上层已设上下文)

        _cache_on = _os.environ.get("COSTFLOW_CONTRACT_MATCH_CACHE", "1") != "0"
        _fp = None
        if _cache_on and split_engine is not None and self._costflow_db is not None:
            try:
                _fp = self._v2_contract_match_fingerprint(split_engine)
                _cached = getattr(self, "_v2_contract_match_cache", None)
                if _cached is not None and _cached[0] == _fp:
                    return _cached[1]
            except Exception:
                _fp = None

        try:
            import time as _t_mod  # Wave7 instrument A: 合同匹配 4 段计时(仅缓存失效=真算时)

            from costflow.db import ContractRowOverrideDAO
            from costflow.services.contract_matching import LeafKey, match_contracts

            _t0 = _t_mod.perf_counter()
            rec_by_id = {r.record_id: r for r in (self._costflow_records or [])}
            # 第二验收批·本批3/5: 合同台账 project_id 文本规范成主数据项目名(去 "S0042 " 前缀等),
            # 与叶子的 recognized_project_name 同口径, 让匹配 + 按项目 scoped 聚合对得上。
            _resolver = self._v2_project_resolver()

            def _canon_project(tok: str) -> str:
                raw = str(tok or "").strip()
                if not raw or _resolver is None:
                    return raw
                try:
                    res = _resolver.resolve_token(raw)
                    return res.project_name or raw
                except Exception:
                    return raw

            leaves = []
            for sr in (getattr(split_engine, "all_rows", {}) or {}).values():
                if getattr(sr, "level", None) not in (0, 3):
                    continue
                # 无流程成本合成行无合同, 不参与合同匹配(否则虚增科目视角的合同范围/合同金额)。
                if getattr(sr, "is_off_process", False):
                    continue
                rec = rec_by_id.get(getattr(sr, "record_id", None))
                derived = (getattr(rec, "derived", None) or {}) if rec is not None else {}
                vendor = str(
                    derived.get("recognized_vendor_name")
                    or (rec.get("payee") if rec is not None else "")
                    or ""
                )
                detail = (
                    " ".join(str(rec.get(k) or "") for k in ("desc_details", "desc_reason"))
                    if rec is not None
                    else ""
                )
                leaves.append(
                    LeafKey(
                        row_id=sr.row_id,
                        code=(
                            getattr(sr, "recognized_cost_code", "")
                            or getattr(sr, "cost_code", "")
                            or ""
                        ),
                        project=str(getattr(sr, "recognized_project_name", "") or ""),
                        vendor=vendor,
                        amount=float(getattr(sr, "split_amount", 0.0) or 0.0),
                        detail=detail,
                    )
                )
            # owner 2026-06-21: 合同金额/归属合同也走去重(同一合同两种项目名拼写不再翻倍; 顺带消除
            # 重复合同导致的归属歧义)。台账装配+归一(_canon_project)+去重统一走 load_ledger_contracts。
            from costflow.services.contract_index import load_ledger_contracts

            _t_leaves = _t_mod.perf_counter()
            contracts = load_ledger_contracts(self._costflow_db, "local", _canon_project)
            _t_ledger = _t_mod.perf_counter()
            overrides = ContractRowOverrideDAO(self._costflow_db).all_overrides("local")
            _t_ov = _t_mod.perf_counter()
            result = match_contracts(leaves, contracts, overrides)
            _t_match = _t_mod.perf_counter()
            # Wave7 instrument A: 把 25s/次 的合同匹配拆 4 段写 perf.log, 下次卡顿一回放即知瓶颈在
            # 收叶子 / 读台账 / 读 override / 匹配本体哪段。0 行为变化, 仅缓存失效真算时记一行。
            try:
                from costflow.services import perf_log as _pl

                _pl.write(
                    f"[perf] contract_match.breakdown "
                    f"leaves={(_t_leaves - _t0) * 1000:.0f}ms "
                    f"ledger={(_t_ledger - _t_leaves) * 1000:.0f}ms "
                    f"overrides={(_t_ov - _t_ledger) * 1000:.0f}ms "
                    f"match={(_t_match - _t_ov) * 1000:.0f}ms "
                    f"n_leaves={len(leaves)} n_contracts={len(contracts)}"
                )
            except Exception:
                pass
            # 修#1: 存缓存 (指纹在函数顶部已算好); 失败/未算指纹时不存, 退回每次现算。
            if _cache_on and _fp is not None and result is not None:
                self._v2_contract_match_cache = (_fp, result)
            return result
        except Exception as e:
            print(f"_v2_compute_contract_match warning: {e}")
            return None

    # ------------------------------------------------------------------
    # Phase 14.1 — Legacy save-back helper
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Phase 19 — Cloud sync UI bridge (stub)
    # ------------------------------------------------------------------

    def _v2_on_row_clicked(self, row_id, col_key):
        return

    def _v2_on_row_double_clicked(self, row_id, col_key):
        """Placeholder double-click handler (Batch B will wire this up
        properly through the toolbar + context-menu dispatch)."""
        if str(row_id or "").startswith("summary-"):
            if col_key == "summary_project_name":
                self._v2_open_scoped_project_window(row_id)
            return
        # owner 2026-06-27: 科目视角双击「合同范围」(subject_contract_names, 只读列) → 打开该合同**预览链接**。
        # 不给「归属合同」(attributed_contract, 可编辑下拉)加双击分支, 保留其编辑行为。
        if col_key == "subject_contract_names":
            self._v2_open_contract_links(self._v2_dyn_grid, row_id, col_key, "preview_url")
            return
        rec_id = self._v2_row_id_to_record_id(row_id)
        if rec_id < 0:
            return
        rec = self._record_by_id(rec_id)
        if rec is None:
            return
        # The "attachment" column opens the URL — a small but useful early win
        # so the new grid behaves like the legacy one in this respect.
        if col_key in {"attachment", "request_no"}:
            url = self._v2_resolve_record_link(rec)
            if not url:
                QMessageBox.information(self, "打开链接", "该流程没有链接。")
                return
            try:
                webbrowser.open(url)
            except Exception as e:
                print(f"open url failed: {e}")

    def _v2_grid_row_by_id(self, row_id):
        try:
            model = self._v2_dyn_grid.grid_model() if self._v2_dyn_grid is not None else None
            if model is None:
                return None
            return next((r for r in model.rows() if r.row_id == row_id), None)
        except Exception:
            return None

    def _v2_open_cost_summary_project(self, row_id: str) -> None:
        """双击成本汇总某行 → 严格按照该 bucket 的 record_ids 钻取展示。

        新语义 (用户最新需求): 跳转后展示的数据 = 该 summary 行映射的所有
        record_id 集合所对应的 record, 不再走"按项目名字符串模糊匹配"。
        这样既能保证子集严格正确, 也能让"映射项目"编辑后的结果立刻在钻取
        时生效。
        """
        row = self._v2_grid_row_by_id(row_id)
        if row is None:
            return
        filter_names = list(
            row.raw_cells.get("filter_names") or row.raw_cells.get("raw_tokens") or []
        )
        record_ids = set(row.raw_cells.get("record_ids") or [])
        if not record_ids and not filter_names:
            return
        try:
            from costflow.views.grid_columns import ViewMode

            self._v2_project_drilldown_key = ""
            self._v2_summary_drilldown_active = True
            self._v2_summary_drilldown_record_ids = set(record_ids)
            self._v2_summary_drilldown_label = str(
                row.cells.get("summary_project_name") or row.raw_cells.get("project_name") or ""
            )
            self._v2_suppress_project_default_view = True
            self._v2_filtered_ids = None
            self._v2_base_grid_rows = []
            self._v2_last_project_filter_signature = None
            # 仍设置 project_filter 以便页面顶部显示当前钻取的项目名称; 真正
            # 的过滤靠 record_ids。
            if self._v2_project_filter is not None and filter_names:
                self._v2_project_filter.set_confirmed_names(
                    filter_names,
                    emit=False,
                    group_label=self._v2_summary_drilldown_label or "成本汇总钻取",
                )
            self._v2_on_view_mode_changed(ViewMode.COST_CODE)
            try:
                self._v2_apply_filters()
                QApplication.processEvents()
            finally:
                self._v2_suppress_project_default_view = False
        except Exception as e:
            print(f"_v2_open_cost_summary_project warning: {e}")

    # ---- 成本汇总「映射项目」token 级别 override -----------------------------
    def _v2_get_cost_summary_token_overrides(self) -> dict:
        """读取 token → 目标 bucket project_key 的映射 override。

        持久化在 AutoCacheService 的 user_prefs 里, key = ``cost_summary_token_overrides``。
        值为空字符串表示"排除该 token";否则为 project_key (Project ID 或
        ``raw:xxx``)。
        """
        try:
            cache = getattr(self, "_costflow_cache", None)
            if cache is None:
                return {}
            data = cache.get_user_pref("cost_summary_token_overrides", {})
            if isinstance(data, dict):
                return {
                    str(k).strip().casefold(): str(v or "")
                    for k, v in data.items()
                    if str(k).strip()
                }
        except Exception as e:
            print(f"_v2_get_cost_summary_token_overrides warning: {e}")
        return {}

    def _v2_set_cost_summary_token_overrides(self, mapping: dict) -> None:
        try:
            cache = getattr(self, "_costflow_cache", None)
            if cache is None:
                return
            cleaned = {
                str(k).strip().casefold(): str(v or "")
                for k, v in (mapping or {}).items()
                if str(k).strip()
            }
            cache.set_user_pref("cost_summary_token_overrides", cleaned)
        except Exception as e:
            print(f"_v2_set_cost_summary_token_overrides warning: {e}")

    def _v2_commit_project_mapping_service_changes(
        self,
        target_key: str,
        key_to_token: dict,
        old_overrides: dict,
        new_overrides: dict,
    ) -> list[str]:
        """Persist mapping-editor changes through the redesign service layer.

        The existing cost-summary grid still uses user-pref overrides for instant
        local rerouting. This service call is the durable business write:
        project_mapping, flow recognition cache, audit_log and sync_queue.
        """
        if self._costflow_db is None:
            return []
        warnings: list[str] = []
        try:
            service = self._v2_project_mapping_service()
        except Exception as e:
            return [f"项目映射服务不可用：{e}"]

        all_keys = set(old_overrides or {}) | set(new_overrides or {})
        target_key = str(target_key or "")
        for key in sorted(all_keys):
            old_target = str((old_overrides or {}).get(key, "__default__"))
            new_target = str((new_overrides or {}).get(key, "__default__"))
            if old_target == new_target:
                continue
            token = str((key_to_token or {}).get(key) or key).strip()
            if not token:
                continue
            try:
                if new_target == target_key and target_key and not target_key.startswith("raw:"):
                    service.add_token_to_project(token, target_key, user_id=self._current_user_id())
                elif new_target == "":
                    service.remove_token_from_project(token, user_id=self._current_user_id())
                elif old_target == target_key:
                    service.restore_automatic_recognition(token, user_id=self._current_user_id())
            except Exception as e:
                warnings.append(f"{token}: {e}")
        return warnings

    def _v2_project_mapping_service(self):
        """Build the project mapping service with live auto-recognition support."""
        if self._costflow_db is None:
            raise RuntimeError("数据库未初始化。")
        from costflow.services.project_views import ProjectMappingService

        recognition_service = None
        try:
            if self._costflow_projects is not None and self._costflow_vendors is not None:
                from costflow.master_data_sync import FlowRecognitionService

                recognition_service = FlowRecognitionService.from_indexes(
                    self._costflow_projects,
                    self._costflow_vendors,
                    project_aliases=self._v2_project_aliases(),
                    project_ignores=self._v2_project_alias_ignores(),
                    vendor_aliases=self._v2_vendor_aliases(),
                )
        except Exception as e:
            print(f"_v2_project_mapping_service recognition warning: {e}")
        return ProjectMappingService(
            self._costflow_db,
            recognition_service=recognition_service,
        )

    def _v2_project_mapping_metadata(self) -> dict:
        if self._costflow_db is None:
            return {}
        rows = self._costflow_db.fetchall(
            """
            SELECT source_project_token, project_id, mapping_state, mapping_method,
                   confidence, flow_count, split_amount_total
            FROM cloud_project_mapping
            WHERE org_id='local' AND is_deleted=0
            """
        )
        return {
            str(row["source_project_token"] or "").strip().casefold(): {
                key: row[key] for key in row.keys()
            }
            for row in rows
            if str(row["source_project_token"] or "").strip()
        }

    def _v2_project_mapping_item_text(self, token: str, *, bucket_label: str = "") -> str:
        from costflow.services.i18n import t as _t

        metadata = self._v2_project_mapping_metadata().get(str(token or "").strip().casefold(), {})
        state = str(metadata.get("mapping_state") or "unmatched")
        method = str(metadata.get("mapping_method") or "system")
        confidence = metadata.get("confidence")
        flow_count = metadata.get("flow_count") or 0
        amount = metadata.get("split_amount_total") or 0
        prefix = f"{token}"
        bucket_text = ""
        if bucket_label:
            bucket_text = _t("dlg.project_mapping.bucket_prefix").format(bucket=bucket_label)
        try:
            confidence_text = f"{float(confidence):.2f}" if confidence is not None else ""
        except (TypeError, ValueError):
            confidence_text = str(confidence or "")
        try:
            amount_text = f"{float(amount):,.2f}"
        except (TypeError, ValueError):
            amount_text = str(amount or "")
        return _t("dlg.project_mapping.item").format(
            token=prefix,
            bucket=bucket_text,
            state=state,
            method=method,
            confidence=confidence_text,
            flow_count=flow_count,
            amount=amount_text,
        )

    def _v2_open_mapping_editor(self, row_id: str) -> None:
        """成本汇总「映射项目」列双击 → 弹窗编辑该 bucket 的 token 映射。

        允许用户:
          - 从当前 bucket 移除一个 token (它会被路由回 resolver 默认结果,
            或在"排除"勾选时彻底从所有 bucket 中去掉)
          - 把别的 bucket 里的 token 重路由到当前 bucket
        保存后立刻刷新 grid。
        """
        from PyQt6.QtWidgets import (
            QDialog,
            QHBoxLayout,
            QLabel,
            QLineEdit,
            QListWidget,
            QListWidgetItem,
            QPushButton,
            QVBoxLayout,
        )

        from costflow.services.i18n import label as _lbl
        from costflow.services.i18n import t as _t

        row = self._v2_grid_row_by_id(row_id)
        if row is None:
            return
        target_key = str(row.raw_cells.get("project_key") or row.raw_cells.get("project_id") or "")
        if not target_key:
            return
        if not self._v2_cost_summary_mapping_allowed(target_key):
            return
        target_name = str(
            row.cells.get("summary_project_name") or row.raw_cells.get("project_name") or target_key
        )
        # 收集所有 summary 行的 token + 对应当前 bucket project_key (用于 UI 候选区)
        model = self._v2_dyn_grid.grid_model() if self._v2_dyn_grid is not None else None
        all_rows = list(model.rows()) if model is not None else []
        token_to_bucket: dict = {}  # token_casefold -> (display_token, current_bucket_key, bucket_label)
        own_tokens: list = []
        for r in all_rows:
            if not str(r.row_id or "").startswith("summary-"):
                continue
            bucket_key = str(r.raw_cells.get("project_key") or r.raw_cells.get("project_id") or "")
            bucket_label = str(
                r.cells.get("summary_project_name") or r.raw_cells.get("project_name") or bucket_key
            )
            tokens = list(r.raw_cells.get("filter_names") or r.raw_cells.get("raw_tokens") or [])
            for t in tokens:
                if not t:
                    continue
                key = str(t).strip().casefold()
                if key not in token_to_bucket:
                    token_to_bucket[key] = (str(t).strip(), bucket_key, bucket_label)
                if bucket_key == target_key:
                    own_tokens.append((str(t).strip(), key))
        overrides = dict(self._v2_get_cost_summary_token_overrides())
        key_to_token = {k: v[0] for k, v in token_to_bucket.items()}
        # 弹窗本体
        dlg = QDialog(self)
        dlg.setWindowTitle(_t("dlg.project_mapping.title").format(project=target_name))
        dlg.resize(640, 500)
        v = QVBoxLayout(dlg)
        v.addWidget(
            QLabel(
                _t("dlg.project_mapping.summary").format(
                    project=target_name,
                    count=len(own_tokens),
                ),
            )
        )
        search = QLineEdit(dlg)
        search.setPlaceholderText(_lbl("搜索 token (支持中英文片段)…"))
        v.addWidget(search)
        # 上半: 本 bucket 的 token (默认勾选)
        v.addWidget(QLabel(_lbl("本项目当前包含的 token (取消勾选 = 从本项目剔除):")))
        own_list = QListWidget(dlg)
        for tok, key in sorted(set(own_tokens), key=lambda x: x[0].casefold()):
            it = QListWidgetItem(self._v2_project_mapping_item_text(tok))
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            override = overrides.get(key)
            checked = override is None or override == target_key
            it.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            it.setData(Qt.ItemDataRole.UserRole, key)
            own_list.addItem(it)
        v.addWidget(own_list, 2)
        # 下半: 其他 bucket 的 token (默认不勾选)
        v.addWidget(QLabel(_lbl("其他项目的 token (勾选 = 重路由到本项目):")))
        other_list = QListWidget(dlg)
        own_keys = {k for _, k in own_tokens}
        other_tokens = [
            (t, k, label)
            for k, (t, bk, label) in token_to_bucket.items()
            if k not in own_keys and bk != target_key
        ]
        for tok, key, label in sorted(other_tokens, key=lambda x: x[0].casefold()):
            it = QListWidgetItem(self._v2_project_mapping_item_text(tok, bucket_label=label))
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            override = overrides.get(key)
            checked = override == target_key
            it.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            it.setData(Qt.ItemDataRole.UserRole, key)
            other_list.addItem(it)
        v.addWidget(other_list, 3)

        def _do_search(q: str):
            q = (q or "").strip().casefold()
            for lst in (own_list, other_list):
                for i in range(lst.count()):
                    item = lst.item(i)
                    text = item.text().casefold()
                    item.setHidden(bool(q) and q not in text)

        search.textChanged.connect(_do_search)

        btn_row = QHBoxLayout()
        btn_unmatched = QPushButton(_lbl("只看未匹配 token"), dlg)
        btn_low_conf = QPushButton(_lbl("只看低置信度 token"), dlg)
        btn_affected = QPushButton(_lbl("查看受影响流程明细"), dlg)
        btn_restore = QPushButton(_lbl("恢复系统自动识别"), dlg)
        btn_row.addWidget(btn_unmatched)
        btn_row.addWidget(btn_low_conf)
        btn_row.addWidget(btn_affected)
        btn_row.addWidget(btn_restore)
        btn_row.addStretch()
        btn_cancel = QPushButton(_lbl("取消"), dlg)
        btn_save = QPushButton(_lbl("应用并刷新"), dlg)
        btn_save.setStyleSheet("font-weight: bold;")
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_save)
        v.addLayout(btn_row)
        btn_cancel.clicked.connect(dlg.reject)

        def _metadata_for_item(item):
            key = item.data(Qt.ItemDataRole.UserRole)
            token = key_to_token.get(key, key)
            return self._v2_project_mapping_metadata().get(str(token or "").strip().casefold(), {})

        def _filter_items(kind: str):
            for lst in (own_list, other_list):
                for i in range(lst.count()):
                    item = lst.item(i)
                    meta = _metadata_for_item(item)
                    if kind == "unmatched":
                        hidden = str(meta.get("mapping_state") or "unmatched") not in {
                            "unmatched",
                            "ambiguous",
                            "",
                        }
                    else:
                        try:
                            hidden = float(meta.get("confidence") or 0.0) >= 0.8
                        except (TypeError, ValueError):
                            hidden = False
                    item.setHidden(hidden)

        def _selected_mapping_tokens() -> list[str]:
            tokens = []
            for lst in (own_list, other_list):
                for item in lst.selectedItems():
                    key = item.data(Qt.ItemDataRole.UserRole)
                    tokens.append(key_to_token.get(key, key))
            return [str(token) for token in tokens if str(token).strip()]

        def _show_affected():
            tokens = _selected_mapping_tokens()
            if not tokens:
                QMessageBox.information(dlg, _lbl("受影响流程"), _lbl("请先选中一个 token。"))
                return
            token = tokens[0].strip().casefold()
            rows = [
                row
                for row in self._costflow_db.fetchall("SELECT * FROM flow_transactions")
                if token
                and token
                in " ".join(
                    str(row[key] or "").casefold()
                    for key in ("sw_project_addr", "desc_project_addr", "desc_project")
                    if key in row.keys()
                )
            ]
            preview = "\n".join(
                f"{row['record_key']} | {row['request_no']} | {row['amount']}" for row in rows[:30]
            )
            QMessageBox.information(dlg, _lbl("受影响流程"), preview or _lbl("未找到受影响流程。"))

        def _restore_selected():
            tokens = _selected_mapping_tokens()
            if not tokens:
                QMessageBox.information(
                    dlg,
                    _lbl("恢复系统自动识别"),
                    _lbl("请先选中一个 token。"),
                )
                return
            service = self._v2_project_mapping_service()
            warnings = []
            for token in tokens:
                try:
                    service.restore_automatic_recognition(token, user_id=self._current_user_id())
                except Exception as e:
                    warnings.append(f"{token}: {e}")
            if warnings:
                QMessageBox.warning(dlg, _lbl("恢复系统自动识别"), "\n".join(warnings[:8]))
            # 恢复自动识别 = 改了项目识别。提升 data_gen + 清派生输入缓存(防切视角滞后)。
            self._v2_bump_data_gen()
            self._v2_refresh_grid()

        btn_unmatched.clicked.connect(lambda: _filter_items("unmatched"))
        btn_low_conf.clicked.connect(lambda: _filter_items("low_conf"))
        btn_affected.clicked.connect(_show_affected)
        btn_restore.clicked.connect(_restore_selected)

        def _on_save():
            new_overrides = dict(overrides)
            # 处理本 bucket 取消勾选的 token (移除 / 排除)
            for i in range(own_list.count()):
                it = own_list.item(i)
                key = it.data(Qt.ItemDataRole.UserRole)
                if it.checkState() == Qt.CheckState.Checked:
                    if new_overrides.get(key) == target_key:
                        # 还原成 resolver 默认 → 删除 override
                        del new_overrides[key]
                else:
                    # 用户主动剔除 → 排除该 token (用空字符串值)
                    new_overrides[key] = ""
            # 处理其他 bucket 勾选的 token (重路由)
            for i in range(other_list.count()):
                it = other_list.item(i)
                key = it.data(Qt.ItemDataRole.UserRole)
                if it.checkState() == Qt.CheckState.Checked:
                    new_overrides[key] = target_key
                else:
                    # 之前重路由过来现在取消 → 还原成默认
                    if new_overrides.get(key) == target_key:
                        del new_overrides[key]
            service_warnings = self._v2_commit_project_mapping_service_changes(
                target_key,
                key_to_token,
                overrides,
                new_overrides,
            )
            self._v2_set_cost_summary_token_overrides(new_overrides)
            # 改了项目映射覆盖 = 识别变了。提升 data_gen + 清派生输入缓存(防切视角滞后)+ 刷新。
            self._v2_bump_data_gen()
            try:
                self._v2_refresh_grid()
            except Exception as e:
                print(f"refresh after mapping edit failed: {e}")
            if service_warnings:
                QMessageBox.warning(
                    self,
                    _lbl("项目映射"),
                    _t("dlg.project_mapping.partial_write_failed").format(
                        warnings="\n".join(service_warnings[:5])
                    ),
                )
            dlg.accept()

        btn_save.clicked.connect(_on_save)
        dlg.exec()

    def _v2_cost_summary_mapping_allowed(self, project_id: str) -> bool:
        if self._costflow_db is None:
            return False
        try:
            from costflow.services.permissions import ACTION_EDIT_MAPPING, PermissionService

            decision = PermissionService(self._costflow_db).check(
                self._current_user_id(),
                ACTION_EDIT_MAPPING,
                scope={"project_id": str(project_id or "")},
            )
            if decision.allowed:
                return True
            QMessageBox.warning(
                self,
                _lbl("项目映射"),
                _t("dlg.project_mapping.permission_denied").format(reason=decision.reason),
            )
            return False
        except Exception as e:
            QMessageBox.warning(
                self,
                _lbl("项目映射"),
                _t("dlg.project_mapping.permission_failed").format(error=e),
            )
            return False

    def _v2_grid_row_values_for_context(self, row_id: str, grid=None) -> dict:
        target_grid = grid if grid is not None else self._v2_dyn_grid
        if target_grid is None:
            return {}
        try:
            model = target_grid.grid_model()
            for row in model.rows():
                if row.row_id == row_id:
                    values = dict(row.raw_cells or {})
                    values.update(row.cells or {})
                    return values
        except Exception:
            return {}
        return {}

    def _v2_record_id_for_grid_row(self, grid, row_id: str) -> int:
        if grid is not None:
            try:
                for row in grid.grid_model().rows():
                    if row.row_id == row_id:
                        return int(row.record_id)
            except Exception:
                pass
        return self._v2_row_id_to_record_id(row_id)

    def _v2_selection_context_for_action_service(
        self,
        row_id: str,
        col_key: str,
        *,
        grid=None,
        view_mode=None,
    ):
        from costflow.services.right_click_actions import (
            SelectionCell,
            SelectionContext,
            SelectionRow,
        )

        rec_id = self._v2_record_id_for_grid_row(grid, row_id)
        rec = self._record_by_id(rec_id) if rec_id >= 0 else None
        values = self._v2_grid_row_values_for_context(row_id, grid=grid)
        display_text = str(values.get(col_key) or "")
        record_key = str((rec or {}).get("record_key") or values.get("record_key") or "")
        source_key = str((rec or {}).get("source_key") or values.get("source_key") or "")
        request_no = str((rec or {}).get("request_no") or values.get("request_no") or "")
        project_id = str(values.get("summary_project_id") or values.get("project_id") or "")
        flow_url = str((rec or {}).get("flow_url") or (rec or {}).get("attachment") or "")
        cell = SelectionCell(
            row_id=str(row_id),
            record_id=rec_id,
            field_key=str(col_key),
            display_text=display_text,
            record_key=record_key,
            source_key=source_key,
            request_no=request_no,
            project_id=project_id,
            flow_url=flow_url,
            trace_metadata=values,
            lineage=(values.get("lineage") or {}).get(col_key, {})
            if isinstance(values.get("lineage"), dict)
            else {},
        )
        row = SelectionRow(
            row_id=str(row_id),
            record_id=rec_id,
            record_key=record_key,
            source_key=source_key,
            request_no=request_no,
            project_id=project_id,
            flow_url=flow_url,
            values=values,
        )
        active_mode = view_mode if view_mode is not None else self._v2_view_mode
        return SelectionContext(
            view_key=str(getattr(active_mode, "value", active_mode)),
            cells=(cell,),
            rows=(row,),
            anchor=cell,
        )

    def _v2_right_click_service_actions(
        self, row_id: str, col_key: str, *, grid=None, view_mode=None
    ):
        target_grid = grid if grid is not None else self._v2_dyn_grid
        if target_grid is not None:
            return self._v2_right_click_service_actions_from_grid(
                target_grid,
                row_id,
                col_key,
                view_mode=view_mode,
            )
        if self._costflow_db is None:
            return ()
        from costflow.services.right_click_actions import RightClickActionService

        context = self._v2_selection_context_for_action_service(
            row_id,
            col_key,
            grid=grid,
            view_mode=view_mode,
        )
        return RightClickActionService(self._costflow_db).available_actions(context)

    def _v2_show_right_click_details(
        self,
        row_id: str,
        col_key: str,
        *,
        grid=None,
        view_mode=None,
        context=None,
    ) -> None:
        if self._costflow_db is None:
            return
        from costflow.services.right_click_actions import RightClickActionService

        target_grid = grid if grid is not None else self._v2_dyn_grid
        if context is None:
            if target_grid is not None:
                context = self._v2_selection_context_from_grid(
                    target_grid,
                    row_id,
                    col_key,
                    view_mode=view_mode,
                )
            else:
                context = self._v2_selection_context_for_action_service(
                    row_id,
                    col_key,
                    grid=grid,
                    view_mode=view_mode,
                )
        result = RightClickActionService(self._costflow_db).modify_details(context)
        QMessageBox.information(
            self,
            "单元格详情",
            self._v2_format_modify_details_payload(result.payload)
            if result.allowed
            else result.reason,
        )

    def _v2_format_modify_details_payload(self, payload) -> str:
        details = (payload or {}).get("details") if isinstance(payload, dict) else None
        if not isinstance(details, dict):
            return str(payload or "")
        kind = details.get("kind", "")
        field_key = details.get("field_key", "")
        lines = [f"字段：{field_key}", f"类型：{kind or 'unknown'}"]
        if kind == "formula":
            lineage = details.get("lineage") or {}
            formula = getattr(lineage, "formula", None) or getattr(lineage, "expression", None)
            result = getattr(lineage, "value", None)
            inputs = getattr(lineage, "inputs", None)
            warnings = getattr(lineage, "warnings", None)
            lines.append(f"公式：{formula or lineage}")
            if result not in (None, ""):
                lines.append(f"结果：{result}")
            if inputs:
                lines.append(f"输入：{inputs}")
            for attr, label in (
                ("included_record_keys", "参与流程"),
                ("included_split_row_ids", "参与拆分行"),
                ("included_budget_row_ids", "参与预算行"),
                ("included_contract_ids", "参与合同"),
                ("included_override_ids", "参与覆盖记录"),
            ):
                values = getattr(lineage, attr, None)
                if values:
                    lines.append(f"{label}：{', '.join(map(str, values))}")
            if warnings:
                lines.append(f"异常说明：{'; '.join(map(str, warnings))}")
        elif kind == "override":
            lines.append(f"默认值：{details.get('default_value', '')}")
            lines.append(f"覆盖值：{details.get('override_value', '')}")
            if details.get("reason"):
                lines.append(f"原因：{details.get('reason')}")
        else:
            lines.append(f"当前值：{details.get('current_value', '')}")
        audit = details.get("audit_history") or ()
        if audit:
            lines.append("")
            lines.append("修改历史：")
            for row in list(audit)[:8]:
                if isinstance(row, dict):
                    lines.append(
                        f"- {row.get('created_at', '')} {row.get('created_by', '')}: "
                        f"{row.get('old_value', '')} -> {row.get('new_value', '')}"
                    )
                else:
                    lines.append(f"- {row}")
        conflicts = details.get("conflicts") or ()
        if conflicts:
            lines.append("")
            lines.append(f"冲突记录：{len(conflicts)} 条")
        return "\n".join(lines)

    def _v2_show_cost_code_explanation_for_grid(self, grid, row_id, col_key):
        if grid is None or self._costflow_cost_codes is None:
            return
        try:
            model = grid.grid_model()
            for row in model.rows():
                if row.row_id != row_id:
                    continue
                code = (
                    row.cells.get(col_key)
                    or row.cells.get("sw_cost_code")
                    or row.cells.get("cc_code")
                )
                if not code:
                    return
                en, zh = self._costflow_cost_codes.explain(code)
                if not en and not zh:
                    QMessageBox.information(
                        self, "科目解释", f"未找到 Cost Code「{code}」对应的释义。"
                    )
                    return
                QMessageBox.information(
                    self, f"科目解释 — {code}", f"English:\n{en}\n\n中文:\n{zh}"
                )
                return
        except Exception as e:
            print(f"_v2_show_cost_code_explanation_for_grid warning: {e}")

    def _v2_show_contract_for_row(self, grid, row_id: str, col_key: str) -> None:
        """第二验收批·本批5: 科目视角右键「查看该笔合同」→ 弹只读窗看该合同台账内容。

        从被点单元格(合同范围 / 合同 / 归属合同列)取合同名(可能 ' | ' 多个), 按名在台账查头+明细。"""
        if grid is None or self._costflow_db is None:
            return
        try:
            from costflow.views.contract_view_dialog import (
                ContractViewDialog,
                lookup_contracts_by_name,
            )

            cell = ""
            for row in grid.grid_model().rows():
                if row.row_id == row_id:
                    cell = str(row.cells.get(col_key) or "")
                    break
            names = [t.strip() for t in cell.split("|") if t.strip()]
            contracts = lookup_contracts_by_name(self._costflow_db, names)
            if not contracts:
                QMessageBox.information(self, "查看合同", "该单元格没有对应的合同台账记录。")
                return
            ContractViewDialog(contracts, parent=self).exec()
        except Exception as e:  # noqa: BLE001
            print(f"_v2_show_contract_for_row warning: {e}")

    def _v2_open_contract_links(self, grid, row_id: str, col_key: str, url_field: str) -> None:
        """owner 2026-06-27: 科目视角双击「合同范围」/右键 → 打开该格对应合同的预览/下载链接(可多合同各开一个)。

        被点格(合同范围)是多行 metadata 文本(**非 ' | ' 分隔**, lookup_contracts_by_name 的精确名匹配对它失效),
        故用**子串匹配**: 凡台账 contract_name 非空且是该格文本子串者命中, 取其 ``url_field``
        (preview_url/download_url)非空者 ``webbrowser.open``。A 名是 B 子串时可能多开一个(数据不错, 可接受);
        全空则一句提示。``url_field`` 列对刚迁移老行可能 NULL/缺列 → try/except 兜。"""
        if grid is None or self._costflow_db is None:
            return
        try:
            cell = ""
            for row in grid.grid_model().rows():
                if row.row_id == row_id:
                    cell = str(row.cells.get(col_key) or "")
                    break
            if not cell.strip():
                return
            from costflow.db import ContractLedgerDAO

            urls: list[str] = []
            for head, _lines in ContractLedgerDAO(self._costflow_db).list_with_lines("local"):
                name = str(head["contract_name"] or "").strip()
                if not name or name not in cell:
                    continue
                try:
                    u = str(head[url_field] or "").strip()
                except (KeyError, IndexError):
                    u = ""
                if u and u not in urls:
                    urls.append(u)
            if not urls:
                label = "预览链接" if url_field == "preview_url" else "下载链接"
                QMessageBox.information(self, "打开链接", f"该单元格对应的合同没有{label}。")
                return
            for u in urls:
                try:
                    webbrowser.open(u)
                except Exception as e:  # noqa: BLE001
                    print(f"open contract link failed: {e}")
        except Exception as e:  # noqa: BLE001
            print(f"_v2_open_contract_links warning: {e}")

    def _v2_show_budget_detail_for_code(self, grid, row_id: str):
        """科目视角重做 Step 3: 右键「查看该码预算明细」→ 只读弹窗。

        Step 2 把科目视角收成一行一码, 该码全部预算清单明细由 presenter 存到小计行
        ``raw_cells["__budget_detail"]``; 这里取出该列表弹 :class:`BudgetDetailDialog`。"""
        if grid is None:
            return
        try:
            from costflow.views.budget_detail_dialog import BudgetDetailDialog

            detail = None
            code = ""
            desc = ""
            for row in grid.grid_model().rows():
                if row.row_id == row_id:
                    detail = row.raw_cells.get("__budget_detail")
                    code = str(row.raw_cells.get("cc_code") or row.cells.get("cc_code") or "")
                    desc = str(row.cells.get("cc_desc") or "")
                    break
            if not detail:
                QMessageBox.information(self, "预算明细", "该 Cost Code 没有项目预算工作簿明细。")
                return
            BudgetDetailDialog(code, desc, detail, parent=self).exec()
        except Exception as e:  # noqa: BLE001
            print(f"_v2_show_budget_detail_for_code warning: {e}")

    def _v2_open_scoped_project_window(self, row_id: str):
        values = self._v2_grid_row_values_for_context(row_id)
        project_id = str(
            values.get("summary_project_id")
            or values.get("project_info_project_id")
            or values.get("project_id")
            or ""
        ).strip()
        if not project_id and str(row_id).startswith("summary-"):
            project_id = str(row_id)[len("summary-") :].strip()
        if not project_id:
            QMessageBox.information(self, "独立项目窗口", "当前行没有可用 Project ID。")
            return None
        return self._v2_open_scoped_cost_summary_window("project_id", project_id)

    def _v2_scoped_summary_rows(self, scope_type: str, scope_key: str, scope_keys=None):
        from costflow.services.project_views import CostSummaryFilter
        from costflow.services.scoped_views import Scope, ScopedViewService
        from costflow.views.grid import GridRow
        from costflow.views.presenter import build_cost_summary_rows
        from costflow.views.scoped_workbench_dialog import _scoped_confirmed_summary_rows

        if self._costflow_db is None:
            return []
        keys = tuple(
            str(value).strip() for value in (scope_keys or (scope_key,)) if str(value).strip()
        )
        scope = Scope(scope_type, keys[0] if keys else str(scope_key or ""), keys)
        if not scope.keys():
            if scope_type == "project_id":
                return self._v2_main_grid_cost_summary_rows_for_scope(
                    scope,
                    scope_key_fallback=str(scope_key or ""),
                )
            return []
        try:
            filters = CostSummaryFilter(
                cost_owners=frozenset(scope.keys()) if scope.scope_type == "cost_owner" else frozenset(),
                project_types=(
                    frozenset(scope.keys()) if scope.scope_type == "project_type" else frozenset()
                ),
                project_ids=frozenset(scope.keys()) if scope.scope_type == "project_id" else frozenset(),
            )
            api_view = self._v2_scoped_cost_summary_api_view(scope, filters=filters)
            if api_view is not None:
                rows = _scoped_confirmed_summary_rows(
                    build_cost_summary_rows(
                        self._costflow_db,
                        filters=filters,
                        user_id=self._current_user_id(),
                        include_unconfirmed=False,
                        presented_view=api_view,
                    )
                )
                if rows:
                    return rows
        except Exception as e:
            print(f"_v2_scoped_summary_rows api warning: {e}")
        view = ScopedViewService(self._costflow_db).cost_summary(scope)
        rows = []
        for row in view.rows:
            cells = {key: "" if value is None else str(value) for key, value in row.values.items()}
            rows.append(
                GridRow(
                    row_id=f"summary-{row.row_key}",
                    record_id=-1,
                    level=0,
                    cells=cells,
                    raw_cells=dict(row.values),
                )
            )
        if rows:
            return rows
        return self._v2_main_grid_cost_summary_rows_for_scope(
            scope,
            scope_key_fallback=str(scope_key or ""),
        )

    def _v2_scoped_cost_summary_api_view(self, scope, *, filters=None):
        from costflow.services.business_api_read_models import (
            load_cost_summary_view_for_desktop,
        )
        from costflow.services.project_views import CostSummaryFilter

        if self._costflow_db is None:
            return None
        filters = filters or CostSummaryFilter(
            cost_owners=frozenset(scope.keys()) if scope.scope_type == "cost_owner" else frozenset(),
            project_types=(
                frozenset(scope.keys()) if scope.scope_type == "project_type" else frozenset()
            ),
            project_ids=frozenset(scope.keys()) if scope.scope_type == "project_id" else frozenset(),
        )
        return load_cost_summary_view_for_desktop(
            self._costflow_db,
            getattr(self, "_costflow_cloud", None),
            filters=filters,
            user_id=self._current_user_id(),
            include_unconfirmed=False,
        ).view

    def _v2_scoped_project_info_rows(self, scope) -> list:
        from costflow.services.scoped_views import ScopedViewService
        from costflow.views.presenter import build_project_info_rows

        if self._costflow_db is None:
            return []
        project_ids = ScopedViewService(self._costflow_db).project_ids_for_scope(scope)
        if not project_ids:
            return []
        try:
            from costflow.services.business_api_read_models import (
                load_project_info_view_for_desktop,
            )

            api_view = load_project_info_view_for_desktop(
                self._costflow_db,
                getattr(self, "_costflow_cloud", None),
            ).view
            rows = build_project_info_rows(
                self._costflow_db,
                presented_view=api_view,
            )
        except Exception as e:
            print(f"_v2_scoped_project_info_rows api warning: {e}")
            rows = build_project_info_rows(self._costflow_db)
        return [
            row
            for row in rows
            if str(row.raw_cells.get("project_id") or "") in project_ids
        ]

    def _v2_scoped_metrics_rows(self, scope) -> list:
        from costflow.services.analysis_views import (
            UnifiedAnalysisPresenter,
            build_cost_metrics_analysis_view,
        )
        from costflow.services.scoped_views import ScopedViewService
        from costflow.views.grid_columns import ViewMode
        from costflow.views.scoped_workbench_dialog import (
            _analysis_to_grid_row,
            _flatten_analysis_rows,
        )

        if self._costflow_db is None:
            return []
        try:
            api_view = self._v2_scoped_cost_summary_api_view(scope)
            if api_view is not None:
                view = build_cost_metrics_analysis_view(api_view)
                return [
                    _analysis_to_grid_row(row, ViewMode.METRICS)
                    for row in _flatten_analysis_rows(view.rows)
                ]
        except Exception as e:
            print(f"_v2_scoped_metrics_rows api warning: {e}")
        presenter = UnifiedAnalysisPresenter(self._costflow_db, self._costflow_cost_codes)
        view = ScopedViewService(self._costflow_db).analysis_view(
            scope,
            presenter,
            "build_cost_metrics_view",
        )
        return [_analysis_to_grid_row(row, ViewMode.METRICS) for row in _flatten_analysis_rows(view.rows)]

    def _v2_main_grid_cost_summary_rows_for_scope(self, scope, *, scope_key_fallback: str = ""):
        from costflow.views.grid import GridRow

        if self._v2_dyn_grid is None:
            return []
        field_by_type = {
            "cost_owner": "summary_cost_owner",
            "project_type": "summary_project_type",
            "project_id": "summary_project_id",
        }
        field = field_by_type.get(scope.scope_type)
        if field is None:
            return []
        allowed = set(scope.keys())
        if not allowed and scope.scope_type == "project_id":
            fallback = str(scope_key_fallback or "").strip()
            if fallback:
                allowed = {fallback}
        rows = []
        try:
            for row in self._v2_dyn_grid.grid_model().rows():
                if not str(row.row_id).startswith("summary-"):
                    continue
                values = dict(row.raw_cells or {})
                values.update(row.cells or {})
                cell_value = str(values.get(field) or "")
                row_key = (
                    str(row.row_id)[len("summary-") :]
                    if str(row.row_id).startswith("summary-")
                    else ""
                )
                if scope.scope_type == "project_id":
                    if cell_value not in allowed and row_key not in allowed:
                        continue
                elif cell_value not in allowed:
                    continue
                rows.append(
                    GridRow(
                        row_id=row.row_id,
                        record_id=row.record_id,
                        level=row.level,
                        cells=dict(row.cells),
                        raw_cells=values,
                    )
                )
        except Exception:
            pass
        return rows

    def _v2_record_ids_matching_scope(self, scope) -> set[int]:
        if self._costflow_db is None:
            return set()
        try:
            from costflow.schema import record_id_for_key
            from costflow.services.scoped_views import ScopedViewService

            project_ids = ScopedViewService(self._costflow_db).project_ids_for_scope(scope)
            if not project_ids:
                return set()
            placeholders = ",".join("?" for _ in project_ids)
            rows = self._costflow_db.fetchall(
                f"""
                SELECT DISTINCT record_key FROM flow_transactions
                WHERE recognized_project_id IN ({placeholders})
                """,
                list(sorted(project_ids)),
            )
            out: set[int] = set()
            for row in rows:
                rid = record_id_for_key(str(row["record_key"] or ""))
                if rid > 0:
                    out.add(rid)
            return out
        except Exception as e:
            print(f"_v2_record_ids_matching_scope warning: {e}")
            return set()

    def _v2_resolve_project_id_for_token(self, token: str, project_ids: set[str]) -> str:
        text = str(token or "").strip()
        if not text:
            return ""
        if text in project_ids:
            return text
        resolver = self._v2_project_resolver()
        if resolver is None:
            return ""
        resolution = resolver.resolve_token(text)
        project_id = str(resolution.project_id or "").strip()
        if not project_id or project_id not in project_ids:
            return ""
        if resolution.state in {"confirmed", "suggested", "manual_override"}:
            return project_id
        return ""

    def _v2_record_ids_from_engine_for_scope(
        self, scope, engine
    ) -> tuple[set[int], dict[int, str]]:
        if scope is None or engine is None or self._costflow_db is None:
            return set(), {}
        try:
            from costflow.services.scoped_views import ScopedViewService

            project_ids = ScopedViewService(self._costflow_db).project_ids_for_scope(scope)
            if not project_ids:
                return set(), {}
            records_by_id = {
                int(rec.record_id): rec for rec in (getattr(self, "_costflow_records", None) or [])
            }
            record_ids: set[int] = set()
            project_id_by_record: dict[int, str] = {}
            for record_id, rows in engine.rows_by_record.items():
                parent_ids = {str(row.parent_row_id) for row in rows if row.parent_row_id}
                matched_project_id = ""
                for split_row in rows:
                    if str(split_row.row_id) in parent_ids:
                        continue
                    project_id = self._v2_resolve_project_id_for_token(
                        split_row.project_name,
                        project_ids,
                    )
                    if project_id:
                        matched_project_id = project_id
                        break
                if not matched_project_id:
                    record = records_by_id.get(int(record_id))
                    if record is not None:
                        for field in ("sw_project_addr", "desc_project_addr"):
                            project_id = self._v2_resolve_project_id_for_token(
                                record.get(field),
                                project_ids,
                            )
                            if project_id:
                                matched_project_id = project_id
                                break
                if matched_project_id:
                    record_ids.add(int(record_id))
                    project_id_by_record[int(record_id)] = matched_project_id
            return record_ids, project_id_by_record
        except Exception as e:
            print(f"_v2_record_ids_from_engine_for_scope warning: {e}")
            return set(), {}

    def _v2_sync_flow_recognition_for_scope(
        self,
        scope,
        record_ids: set[int],
        project_id_by_record: dict[int, str] | None = None,
    ) -> None:
        if not record_ids or self._costflow_db is None or scope is None:
            return
        try:
            from costflow.db import FlowTransactionDAO
            from costflow.services.project_views import _flow_rows_by_record_id
            from costflow.services.scoped_views import ScopedViewService

            project_ids = ScopedViewService(self._costflow_db).project_ids_for_scope(scope)
            project_id_by_record = dict(project_id_by_record or {})
            flow_by_record = _flow_rows_by_record_id(self._costflow_db)
            index = getattr(self, "_costflow_projects", None)
            dao = FlowTransactionDAO(self._costflow_db)
            for record_id in sorted(record_ids):
                flow = flow_by_record.get(int(record_id), {})
                project_id = str(project_id_by_record.get(int(record_id)) or "").strip()
                if not project_id:
                    project_id = str(flow.get("recognized_project_id") or "").strip()
                if not project_id or project_id not in project_ids:
                    continue
                record_key = str(flow.get("record_key") or record_id)
                project_name = project_id
                if index is not None:
                    project = index.by_id.get(project_id.upper()) or index.by_id.get(project_id)
                    if project is not None:
                        project_name = project.name
                dao.update_project_recognition(
                    record_key,
                    project_id=project_id,
                    project_name=project_name,
                    state="confirmed",
                    method="scoped_open",
                    score=1.0,
                )
        except Exception as e:
            print(f"_v2_sync_flow_recognition_for_scope warning: {e}")

    def _v2_prepare_scoped_workbench_data(self, scope=None) -> None:
        """Persist in-memory split rows so scoped analysis presenters can read SQLite."""
        records = getattr(self, "_costflow_records", None) or []
        engine = getattr(self, "_costflow_split_engine", None)
        if engine is None:
            return

        scope_record_ids: set[int] = set()
        project_id_by_record: dict[int, str] = {}
        if scope is not None:
            scope_record_ids = self._v2_record_ids_matching_scope(scope)
            engine_ids, project_id_by_record = self._v2_record_ids_from_engine_for_scope(
                scope,
                engine,
            )
            scope_record_ids |= engine_ids

        target_ids = sorted(scope_record_ids) if scope_record_ids else None
        if records and hasattr(self, "_v2_ensure_splits_for_records"):
            if scope_record_ids:
                scoped_records = [rec for rec in records if int(rec.record_id) in scope_record_ids]
            else:
                scoped_records = list(records)
            missing = [rec for rec in scoped_records if rec.record_id not in engine.rows_by_record]
            if missing:
                self._v2_ensure_splits_for_records(missing)

        if scope is not None and scope_record_ids:
            self._v2_sync_flow_recognition_for_scope(
                scope,
                scope_record_ids,
                project_id_by_record,
            )

        cache = getattr(self, "_costflow_split_cache", None)
        excel_path = getattr(self, "_costflow_excel_path", None) or getattr(self, "excel_path", "")
        try:
            if cache is not None and excel_path:
                persist_target = target_ids or list(engine.rows_by_record.keys())
                if persist_target:
                    cache.update_for_records(excel_path, engine, persist_target)
                return
            if self._costflow_db is not None:
                from costflow.services.split_cache import persist_engine_splits

                persist_engine_splits(self._costflow_db, engine, target_ids)
        except Exception as e:
            print(f"_v2_prepare_scoped_workbench_data warning: {e}")

    def _v2_open_scoped_cost_summary_window(self, scope_type: str, scope_key: str, scope_keys=None):
        from costflow.services.scoped_views import Scope
        from costflow.views.scoped_workbench_dialog import ScopedWorkbenchDialog

        if self._costflow_db is None:
            QMessageBox.warning(self, "独立作用域窗口", "数据库未初始化。")
            return None
        keys = tuple(
            str(value).strip() for value in (scope_keys or (scope_key,)) if str(value).strip()
        )
        if not keys:
            QMessageBox.information(self, "独立作用域窗口", "请先选择至少一个作用域。")
            return None
        scope = Scope(scope_type, keys[0], keys)
        self._v2_prepare_scoped_workbench_data(scope)

        def module_action(action_id: str) -> None:
            self._v2_on_toolbar_action(action_id, {})

        dlg = ScopedWorkbenchDialog(
            self._costflow_db,
            scope,
            cost_codes=self._costflow_cost_codes,
            dropdown_provider=getattr(self, "_dropdown_options", None),
            summary_rows_provider=lambda active_scope: self._v2_scoped_summary_rows(
                active_scope.scope_type,
                active_scope.scope_key,
                active_scope.keys(),
            ),
            project_info_rows_provider=self._v2_scoped_project_info_rows,
            metrics_rows_provider=self._v2_scoped_metrics_rows,
            fallback_summary_rows=lambda active_scope: self._v2_scoped_summary_rows(
                active_scope.scope_type,
                active_scope.scope_key,
                active_scope.keys(),
            ),
            on_cell_edited=self._v2_on_cell_edited,
            on_module_action=module_action,
            parent=self,
        )

        def _scoped_context(rid, ck, pos):
            self._v2_scoped_grid_context_stub(dlg, rid, ck, pos)

        def _scoped_header(col_key, global_pos):
            self._v2_show_grid_header_menu(
                col_key,
                global_pos,
                grid=dlg.grid,
                state_owner=dlg,
            )

        dlg._on_context_request = _scoped_context
        dlg._on_header_menu_request = _scoped_header
        scoped_dialogs = getattr(self, "_v2_scoped_dialogs", [])
        scoped_dialogs.append(dlg)
        self._v2_scoped_dialogs = scoped_dialogs
        dlg.show()
        return dlg

    def _v2_hide_selected_columns(self, fallback_col_key: str) -> None:
        if self._v2_dyn_grid is None:
            return
        try:
            model = self._v2_dyn_grid.grid_model()
            selected = self._v2_dyn_grid.selectionModel().selectedIndexes()
            keys = {
                model.columns()[ix.column()].key
                for ix in selected
                if ix.isValid() and 0 <= ix.column() < len(model.columns())
            }
            if not keys and fallback_col_key:
                keys = {fallback_col_key}
            if not keys:
                return
            self._v2_hidden_keys.update(keys)
            self._v2_refresh_grid()
            self._v2_persist_hidden_keys()
        except Exception as e:
            print(f"_v2_hide_selected_columns warning: {e}")

    def _v2_show_cost_code_explanation(self, row_id, col_key):
        """Popup the English + Chinese explanation for the cell's cost code."""
        if self._v2_dyn_grid is None or self._costflow_cost_codes is None:
            return
        try:
            model = self._v2_dyn_grid.grid_model()
            rows = model.rows()
            for r in rows:
                if r.row_id == row_id:
                    code = (
                        r.cells.get(col_key)
                        or r.cells.get("sw_cost_code")
                        or r.cells.get("cc_code")
                    )
                    if not code:
                        return
                    en, zh = self._costflow_cost_codes.explain(code)
                    if not en and not zh:
                        QMessageBox.information(
                            self, "科目解释", f"未找到 Cost Code「{code}」对应的释义。"
                        )
                        return
                    QMessageBox.information(
                        self, f"科目解释 — {code}", f"English:\n{en}\n\n中文:\n{zh}"
                    )
                    return
        except Exception as e:
            print(f"_v2_show_cost_code_explanation error: {e}")

    def _v2_is_admin_user(self) -> bool:
        """当前操作者是否 admin/super_admin（放开数据列编辑 + 管理员菜单可见性）。

        用真实操作者(``_current_user_id()``): 离线/未登录/测试落到 ``local`` → 默认即
        super_admin(见 permissions.user_context)→ 行为零变化; 登录后按真实角色判定,
        让 guest/editor 看不到管理员菜单、网格回到只读。无 db / 异常时回退 True(本地兜底)。
        """
        if self.__dict__.get("_costflow_session_readonly_reason"):
            return False
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return True
        try:
            from costflow.services.permissions import (
                ROLE_ADMIN,
                ROLE_SUPER_ADMIN,
                PermissionService,
            )

            roles = PermissionService(db).user_context(self._current_user_id()).roles
            return bool(roles & {ROLE_ADMIN, ROLE_SUPER_ADMIN})
        except Exception:
            return True

    def _v2_show_parent_row_content(self, row_id: str) -> None:
        """条 1/15: 「上级行完整内容」弹窗——流程(父)行排第一, 其下按 cost code 顺序排各拆分
        科目行(一个流程只一行, 不裂成多组); 支持 +/- 折叠 / Ctrl+F 检索 / 选区拖动求和。
        """
        eng = getattr(self, "_costflow_split_engine", None)
        if eng is None or row_id not in eng.all_rows:
            return
        sr = eng.all_rows[row_id]
        parent_id = getattr(sr, "parent_row_id", None)
        parent = eng.all_rows.get(parent_id) if parent_id else None
        while parent is not None and getattr(parent, "parent_row_id", None):
            ancestor = eng.all_rows.get(parent.parent_row_id)
            if ancestor is None:
                break
            parent = ancestor
        if parent is None:
            QMessageBox.information(self, "上级行内容", "当前行没有可展示的上级行。")
            return
        rec = self._record_by_id(parent.record_id)
        if rec is None:
            QMessageBox.information(self, "上级行内容", "未找到上级行对应的流程数据。")
            return
        cost_codes = getattr(self, "_costflow_cost_codes", None)
        if cost_codes is None:
            QMessageBox.information(self, "上级行内容", "成本科目索引尚未加载，无法展示。")
            return

        # 展示「目标父行 + 其全部下级」子树, 隐藏该 record 下其它无关行。
        subtree_ids = eng.subtree_row_ids(parent.row_id)
        sibling_ids = {
            r.row_id
            for r in eng.rows_by_record.get(parent.record_id, [])
            if r.row_id not in subtree_ids
        }

        def build(show_all_columns: bool):
            from costflow.views.presenter import build_rows

            hidden = set() if show_all_columns else set(self._v2_hidden_keys or set())
            try:
                rows = build_rows(
                    [rec],
                    eng,
                    cost_codes,
                    view_mode=self._v2_view_mode,
                    contracts_by_row=self._v2_build_contracts_by_row(eng),
                    budgets=self._v2_load_budgets(),
                    external_costs=self._v2_load_external_costs(),
                    download_status=getattr(self, "_v2_download_status_by_record", {}),
                    hide_split_row_ids=sibling_ids,
                    flow_group_by_cost_code=False,  # 条 1: 一个流程只一行, 不按成本码裂成多组
                    user_modified_cells=self._v2_user_modified_cells(),
                    adjustment_logs=self._v2_adjustment_logs(),
                    analysis_overrides=self._v2_analysis_overrides(),
                    metric_mode=getattr(self, "_v2_metric_mode", "unit_price"),
                    project_resolver=self._v2_project_resolver(),
                    vendor_resolver=self._v2_vendor_resolver(),
                )
            except Exception as e:
                print(f"_v2_show_parent_row_content build_rows error: {e}")
                rows = []
            rows = [r for r in rows if getattr(r, "row_id", "") in subtree_ids]

            # 条 1: 父(流程)行置顶, 子(拆分)行按 cost code 顺序; 条 15: 设大纲层级使 +/- 折叠可用。
            def _cc(r):
                s = eng.all_rows.get(getattr(r, "row_id", ""))
                return str(getattr(s, "cost_code", "") or "")

            prow = [r for r in rows if getattr(r, "row_id", "") == parent.row_id]
            crow = sorted((r for r in rows if getattr(r, "row_id", "") != parent.row_id), key=_cc)
            for r in prow:
                r.cost_code_level = 1
            for r in crow:
                r.cost_code_level = 2
            return prow + crow, self._v2_view_mode, hidden

        hint_text = (
            f"上级行：{parent.level_label} / {clean_text(parent.project_name)} / "
            f"{clean_text(parent.cost_code) or '(无 Cost Code)'}"
        )
        title = f"上级行完整内容 — {clean_text(parent.project_name) or parent.row_id}"
        self._v2_open_rowset_dialog(title=title, hint_text=hint_text, build_rows_fn=build)

    def _v2_open_rowset_dialog(self, *, title: str, hint_text: str, build_rows_fn):
        """条 1/5/15: 可复用「行集」弹窗。``build_rows_fn(show_all_columns)`` 返回
        ``(rows, view_mode, hidden_keys)``。提供: 显示全部列切换 / Ctrl+F 检索 / 选区拖动求和 /
        +/- 折叠(行级 cost_code_level) / 单元格编辑联动 / 双击打开附件链接。条 1 与条 5 共用。"""
        from PyQt6.QtWidgets import QLineEdit

        from costflow.views.grid import Grid

        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        dlg.resize(1400, 720)
        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(4)

        if hint_text:
            hint = QLabel(hint_text)
            hint.setWordWrap(True)
            hint.setStyleSheet(
                "color:#5f6368;background:#f1f3f4;border-radius:4px;padding:4px 8px;"
            )
            layout.addWidget(hint)

        grid = Grid(dropdown_provider=self._dropdown_options, parent=dlg)
        dlg.grid = grid
        state = {"show_all_columns": False, "sel_wired": False}

        tools = QHBoxLayout()
        btn_toggle = QPushButton("显示全部列", dlg)
        btn_toggle.setCheckable(True)
        search_edit = QLineEdit(dlg)
        search_edit.setObjectName("rowset_search_edit")
        search_edit.setPlaceholderText("Ctrl+F 在本窗内检索…")
        search_edit.setClearButtonEnabled(True)
        tools.addWidget(btn_toggle)
        tools.addWidget(search_edit, 1)
        layout.addLayout(tools)
        layout.addWidget(grid, 1)

        sum_label = QLabel("选区：金额数量 0 合计 0.00 平均 0.00", dlg)
        sum_label.setObjectName("rowset_sum_label")
        sum_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        sum_label.setStyleSheet("font-weight:bold;color:#188038;padding:4px;")
        layout.addWidget(sum_label)

        def _apply_search(text: str = "") -> None:
            needle = str(text or "").strip().lower()
            model = grid.grid_model()
            for i, r in enumerate(model.rows()):
                hit = not needle or any(needle in str(v).lower() for v in (r.cells or {}).values())
                grid.setRowHidden(i, not hit)

        def _update_sum() -> None:
            try:
                sm = grid.selectionModel()
                model = grid.grid_model()
                cols = model.columns()
                vals: list = []
                for ix in sm.selectedIndexes() if sm is not None else []:
                    if not ix.isValid():
                        continue
                    col = cols[ix.column()] if 0 <= ix.column() < len(cols) else None
                    if col is None or col.key not in self._AMOUNT_COLUMN_KEYS:
                        continue
                    t = (
                        str(model.data(ix, Qt.ItemDataRole.DisplayRole) or "")
                        .replace(",", "")
                        .replace("$", "")
                        .strip()
                    )
                    if not t or t in {"-", "—"}:
                        continue
                    try:
                        vals.append(float(t))
                    except ValueError:
                        continue
                if not vals:
                    sum_label.setText("选区：金额数量 0 合计 0.00 平均 0.00")
                else:
                    tot = sum(vals)
                    sum_label.setText(
                        f"选区：金额数量 {len(vals)} 合计 {tot:,.2f} 平均 {tot / len(vals):,.2f}"
                    )
            except Exception:
                pass

        def render() -> None:
            rows, view_mode, hidden_keys = build_rows_fn(state["show_all_columns"])
            grid.set_view_mode(view_mode, hidden_keys=hidden_keys)
            grid.set_rows(rows)
            _apply_search(search_edit.text())
            if not state["sel_wired"]:
                sm = grid.selectionModel()
                if sm is not None:
                    sm.selectionChanged.connect(lambda *_: _update_sum())
                    state["sel_wired"] = True

        def on_toggle(checked: bool) -> None:
            state["show_all_columns"] = bool(checked)
            btn_toggle.setText("仅显示当前视角列" if checked else "显示全部列")
            render()

        btn_toggle.toggled.connect(on_toggle)
        search_edit.textChanged.connect(_apply_search)
        render()

        QShortcut(QKeySequence("Ctrl+F"), dlg, activated=search_edit.setFocus)

        # 编辑联动: 弹窗里改单元格写回单一数据源并广播刷新所有窗口。
        dlg._v2_refresh = render
        grid.cellEdited.connect(self._v2_on_cell_edited)
        try:
            grid.contextRequest.connect(self._v2_grid_context_stub)
        except Exception:
            pass
        try:
            grid.headerMenuRequested.connect(self._v2_show_grid_header_menu)
        except Exception:
            pass
        try:
            grid.rowDoubleClicked.connect(self._v2_on_row_double_clicked)
        except Exception:
            pass

        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        if not hasattr(self, "_v2_parent_row_dialogs"):
            self._v2_parent_row_dialogs = []
        self._v2_parent_row_dialogs.append(dlg)
        dlg.finished.connect(
            lambda _=None, d=dlg: (
                self._v2_parent_row_dialogs.remove(d) if d in self._v2_parent_row_dialogs else None
            )
        )
        # 修#11: 弹窗打开期间编辑只写库不重算, 关窗一次性刷新(在「移除列表」槽之后连接, 刷新时已不含本窗)。
        self._v2_enter_batch_edit_dialog(dlg)
        return dlg

    def _v2_show_contract_processes(self, contract_id: str, contract_label: str = "") -> None:
        """条 5: 弹窗展示某合同涉及的全部流程(及其拆分行), 按 流程→cost code 顺序平铺,
        支持 +/- 折叠 / Ctrl+F 检索 / 选区拖动求和 / 打开附件链接。合同台账右键调用。

        反查: 合同匹配引擎给出的 contracts_by_row(row_id→合同), 收集 contract_id 命中的拆分行,
        连带其父流程行, 跨涉及的 record 用流程视角列重建展示。
        """
        cid = str(contract_id or "").strip()
        if not cid:
            QMessageBox.information(self, "合同涉及流程", "未指定合同，无法展示。")
            return
        # owner 2026-06-26 报障: 合同台账视角(只读 DB 台账、不建 split engine)右键此项时
        # _costflow_split_engine 可能为 None → 旧守卫误报「数据尚未加载或合同无效」。这里诚实区分:
        # cost_codes 缺则懒加载(复用 _v2_reload_cost_code_index 同款 load_cost_codes_from_db);
        # 引擎缺则明示「流程数据尚未加载」(无流程数据无法反查合同涉及流程, 引导先加载/同步数据源)。
        cost_codes = getattr(self, "_costflow_cost_codes", None)
        if cost_codes is None and getattr(self, "_costflow_db", None) is not None:
            try:
                from costflow.cost_code import load_cost_codes_from_db

                cost_codes = load_cost_codes_from_db(self._costflow_db)
                self._costflow_cost_codes = cost_codes
            except Exception as e:  # noqa: BLE001 — 懒加载失败不崩, 走下方诚实提示
                print(f"_v2_show_contract_processes load cost_codes warning: {e}")
        eng = getattr(self, "_costflow_split_engine", None)
        if eng is None:
            QMessageBox.information(
                self,
                "合同涉及流程",
                "流程数据尚未加载（请先加载/同步数据源后再查看该合同涉及的流程）。",
            )
            return
        if cost_codes is None:
            QMessageBox.information(self, "合同涉及流程", "科目字典尚未加载，无法展示。")
            return
        contracts_by_row = self._v2_build_contracts_by_row(eng)
        matched_leaf_ids = {
            rid
            for rid, c in (contracts_by_row or {}).items()
            if str((c or {}).get("contract_id") or "") == cid
        }
        if not matched_leaf_ids:
            QMessageBox.information(self, "合同涉及流程", "该合同暂未匹配到任何流程拆分行。")
            return
        record_ids: set = set()
        keep_row_ids: set = set()
        for rid in matched_leaf_ids:
            srow = eng.all_rows.get(rid)
            if srow is None:
                continue
            record_ids.add(srow.record_id)
            keep_row_ids.add(rid)
            pid = getattr(srow, "parent_row_id", None)
            while pid and pid in eng.all_rows:
                keep_row_ids.add(pid)
                pid = getattr(eng.all_rows[pid], "parent_row_id", None)
        records = [r for r in (self._costflow_records or []) if r.record_id in record_ids]
        if not records:
            QMessageBox.information(self, "合同涉及流程", "未找到该合同涉及的流程数据。")
            return

        def build(show_all_columns: bool):
            from costflow.views.grid_columns import ViewMode
            from costflow.views.presenter import build_rows

            hidden = set() if show_all_columns else set(self._v2_hidden_keys or set())
            try:
                rows = build_rows(
                    records,
                    eng,
                    cost_codes,
                    view_mode=ViewMode.FLOW,
                    contracts_by_row=contracts_by_row,
                    budgets=self._v2_load_budgets(),
                    external_costs=self._v2_load_external_costs(),
                    download_status=getattr(self, "_v2_download_status_by_record", {}),
                    flow_group_by_cost_code=False,
                    user_modified_cells=self._v2_user_modified_cells(),
                    adjustment_logs=self._v2_adjustment_logs(),
                    analysis_overrides=self._v2_analysis_overrides(),
                    metric_mode=getattr(self, "_v2_metric_mode", "unit_price"),
                    project_resolver=self._v2_project_resolver(),
                    vendor_resolver=self._v2_vendor_resolver(),
                )
            except Exception as e:
                print(f"_v2_show_contract_processes build_rows error: {e}")
                rows = []
            rows = [r for r in rows if getattr(r, "row_id", "") in keep_row_ids]

            def _sort_key(r):
                s = eng.all_rows.get(getattr(r, "row_id", ""))
                rec_id = getattr(s, "record_id", 0) if s else 0
                is_child = 1 if (s and getattr(s, "parent_row_id", None)) else 0
                cc = str(getattr(s, "cost_code", "") or "")
                return (rec_id, is_child, cc)

            rows.sort(key=_sort_key)
            for r in rows:
                s = eng.all_rows.get(getattr(r, "row_id", ""))
                r.cost_code_level = 2 if (s and getattr(s, "parent_row_id", None)) else 1
            return rows, ViewMode.FLOW, hidden

        title = f"合同涉及流程 — {contract_label or cid}"
        hint = (
            f"合同「{contract_label or cid}」涉及 {len(record_ids)} 个流程、"
            f"{len(matched_leaf_ids)} 笔拆分。可在此查看并打开各流程附件链接。"
        )
        self._v2_open_rowset_dialog(title=title, hint_text=hint, build_rows_fn=build)

    # 项目1: 门牌号筛选已删除，refresh_door_filter_options 改为 no-op。
    def refresh_door_filter_options(self):
        return

    def selected_sources(self):
        return self._checked_or_unrestricted(self.cmb_source_filter)

    def selected_statuses(self):
        return self._checked_or_unrestricted(self.cmb_status_filter)

    @staticmethod
    def _checked_or_unrestricted(box):
        """勾选的数据集; 全部勾选 → 空集(accepts_primary_filters 视空集为不过滤)。

        owner 2026-06-24: 默认全勾=显示全部流程。返回空集而非全量集, 既是不过滤, 又能放行**列表外**
        的新类型/状态(否则只勾已知项仍会挡掉未登记的状态, 漏流程)。部分勾选时照常按勾选集过滤。
        """
        checked = set(box.checked_data())
        if len(checked) >= box.model().rowCount():
            return set()
        return checked

    def selected_combo_fields(self):
        return []

    # 项目3: 旧组合筛选清理逻辑改为重置 v2 ComboFilterPanel。
    def clear_combo_filter(self):
        self.resetting_filters = True
        try:
            if getattr(self, "_v2_combo_panel", None) is not None:
                self._v2_combo_panel.clear()
        finally:
            self.resetting_filters = False
        self.apply_filters_from_user()

    # 项目1: 项目筛选变化时只走重置 + 重新筛选，不再触碰已删除的门牌号控件。
    def on_project_filter_changed(self):
        if self.resetting_filters:
            return
        self.reset_dependent_filters()
        self.apply_filters_from_user()

    def reset_dependent_filters(self):
        self.resetting_filters = True
        try:
            self.save_dir = ""
            if hasattr(self, "lbl_dir_status"):
                self.lbl_dir_status.setText("尚未选择保存路径")
                self.lbl_dir_status.setStyleSheet("color: #d93025; font-weight: bold;")
            self.column_filters = {}
            self.refresh_header_filter_styles()
        finally:
            self.resetting_filters = False

    def apply_filters_from_user(self):
        if self.resetting_filters:
            return
        if self.download_active and not self.confirm_cancel_for_refilter():
            return
        if self.filter_timer:
            self.filter_timer.start()
        else:
            self.apply_filters()

    def _on_source_filter_pending(self):
        """勾选数据源/状态时只显示“有待确认改动”，不立即重新筛选。"""
        if self.resetting_filters:
            return
        lbl = getattr(self, "lbl_source_filter_pending", None)
        if lbl is not None:
            lbl.setText("有待确认的筛选改动，点击右侧『确认筛选』后生效。")

    def _on_source_filter_confirmed(self):
        """点击数据源/状态的『确认筛选』后真正应用筛选。"""
        lbl = getattr(self, "lbl_source_filter_pending", None)
        if lbl is not None:
            lbl.setText("")
        self.apply_filters_from_user()

    def records_with_cost_subtotals(self, records):
        display_records = []
        current_key = None
        group_records = []

        def flush_group():
            if not group_records:
                return
            display_records.extend(group_records)
            display_records.append(self.cost_subtotal_record(current_key, group_records))

        for record in records:
            key = clean_text(record.get("cost_code", "")) or "未填写成本代码"
            if current_key is None:
                current_key = key
            if key != current_key:
                flush_group()
                group_records = []
                current_key = key
            group_records.append(record)
        flush_group()
        return display_records

    def cost_subtotal_record(self, cost_code, records):
        total_count = len(records)
        lark_count = sum(1 for record in records if record.get("source_type") == "Lark")
        ramp_count = sum(1 for record in records if record.get("source_type") == "Ramp")
        total_amount = sum(record.get("amount_value", 0.0) for record in records)
        return {
            "_row_type": "cost_subtotal",
            "_tooltip": f"{cost_code} 小计：{total_count} 行，Lark {lark_count}，Ramp {ramp_count}，金额 {total_amount:,.2f}",
            "source_type": "小计",
            "display_type": "小计",
            "status_text": f"{cost_code} 小计",
            "process_id": f"{total_count} 行",
            "name": f"Lark {lark_count} / Ramp {ramp_count}",
            "door_numbers": "",
            "reason": "成本代码小计",
            "detail": f"数据行数 {total_count}；Lark {lark_count}；Ramp {ramp_count}",
            "cost_code": cost_code,
            "payer": "",
            "payee": "",
            "amount": f"{total_amount:,.2f}",
            "amount_value": total_amount,
            "attachment_display": "",
            "web_count_text": "",
            "actual_count_text": "",
            "validation_text": "",
            "progress_text": "",
            "task_status_text": "小计行，不参与下载",
            "link": "",
        }

    def sort_value_for_record(self, record, field):
        if field == "amount":
            return record.get("amount_value", 0.0)
        if field == "process_id":
            return (
                record.get("payment_date") or datetime.min.date(),
                clean_text(record.get(field, "")),
            )
        return clean_text(record.get(field, "")).casefold()

    def apply_sort_columns(self, records):
        for field, order in reversed(self.sort_columns):
            records.sort(
                key=lambda record, f=field: self.sort_value_for_record(record, f),
                reverse=order == Qt.SortOrder.DescendingOrder,
            )

    # 项目1+2+3+5: 已移除门牌号 / 旧组合筛选；新结构基于 6 类 display_type + 状态。
    def current_filter_context(self):
        return {
            "sources": self.selected_sources(),  # 选中的 6 类 display_type
            "statuses": self.selected_statuses(),  # 选中的状态（含 Ramp）
        }

    def accepts_primary_filters(self, record, context=None):
        context = context or self.current_filter_context()
        sources = context["sources"]
        statuses = context["statuses"]
        # 项目2: sources 现在比对 record["display_type"]（6 类细分），而不是 source_type。
        if sources:
            display_type = record.get("display_type", "")
            if display_type not in sources:
                return False
        # 状态过滤：Ramp 走 status_text="Ramp"，Lark 走 lark_status。
        if statuses:
            if record["source_type"] == "Lark":
                if record.get("lark_status", "") not in statuses:
                    return False
            else:
                # Ramp / 其他源 → 用 status_text 比对（默认 status_text="Ramp"）。
                if record.get("status_text", "") not in statuses:
                    return False
        # 项目5: 不再要求门牌号必选。已删除门牌号筛选硬约束。
        return True

    def record_matches_combo_condition(self, record, condition):
        if condition.get("date_mode") != "none" and not self.record_matches_date_condition(
            record, condition
        ):
            return False
        fields = condition.get("fields") or []
        terms = condition.get("terms") or []
        if not terms or not fields:
            return True
        field_matches = []
        for field in fields:
            text = clean_text(record.get(field, ""))
            matches_terms = any(text_contains_term(text, term) for term in terms)
            if condition.get("match") == "exclude":
                matches_terms = not matches_terms
            field_matches.append(matches_terms)
        if condition.get("field_logic") == "all":
            return all(field_matches)
        return any(field_matches)

    def record_matches_date_condition(self, record, condition):
        payment_date = record.get("payment_date")
        if not payment_date:
            return False
        start = condition.get("date_from")
        end = condition.get("date_to")
        mode = condition.get("date_mode")
        if mode == "year":
            return payment_date.year == start.year
        if mode == "month":
            return payment_date.year == start.year and payment_date.month == start.month
        if mode == "day":
            return payment_date == start
        if mode == "range":
            if start and end and start > end:
                start, end = end, start
            return (start is None or payment_date >= start) and (end is None or payment_date <= end)
        return True

    def accepts_column_filters(self, record, skip_field=None):
        for field, payload in self.column_filters.items():
            if field == skip_field:
                continue
            if payload is None:
                continue
            if not isinstance(payload, dict):
                payload = {
                    "allowed": payload,
                    "include_terms": [],
                    "exclude_terms": [],
                    "date_mode": "none",
                }
            payload = self._v2_normalize_header_filter_payload(payload)
            value = clean_text(record.get(field, ""))
            display = self._v2_header_filter_payload_value(value)
            allowed = payload.get("allowed")
            if allowed is not None and display not in allowed:
                return False
            include_terms = payload.get("include_terms") or []
            exclude_terms = payload.get("exclude_terms") or []
            if include_terms and not any(text_contains_term(value, term) for term in include_terms):
                return False
            if exclude_terms and any(text_contains_term(value, term) for term in exclude_terms):
                return False
            if field == "process_id" and payload.get("date_mode") != "none":
                if not self.record_matches_date_condition(record, payload):
                    return False
        return True

    def header_filter_source_records(self, skip_field):
        context = self.current_filter_context()
        return [
            record
            for record in self.all_records
            if self.accepts_primary_filters(record, context)
            and self.accepts_column_filters(record, skip_field=skip_field)
        ]

    def _v2_header_filter_blank_label(self) -> str:
        from costflow.services.i18n import t
        return t("common.blank_value")

    def _v2_header_filter_blank_variants(self) -> set[str]:
        from costflow.services.i18n import t_for_language
        return {
            HEADER_FILTER_BLANK_TOKEN,
            "(\u7a7a\u767d)",
            "(Blank)",
            t_for_language("common.blank_value", "zh"),
            t_for_language("common.blank_value", "en"),
        }

    def _v2_header_filter_payload_value(self, value) -> str:
        text = clean_text(value or "")
        return text if text else HEADER_FILTER_BLANK_TOKEN

    def _v2_normalize_header_filter_payload(self, payload):
        if not isinstance(payload, dict):
            return payload
        normalized = payload.copy()
        allowed = normalized.get("allowed")
        if allowed is None:
            return normalized
        blank_variants = self._v2_header_filter_blank_variants()
        normalized["allowed"] = {
            HEADER_FILTER_BLANK_TOKEN if str(value) in blank_variants else str(value)
            for value in allowed
        }
        return normalized

    def update_selected_doors_label(self):        return

    def refresh_header_filter_styles(self):
        last_col = self.table_model.columnCount() - 1
        if last_col >= 0:
            self.table_model.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, last_col)

    def _v2_widget_view_summary_bar(self) -> bool:
        """Clear the main-grid "当前展示" text for widget-backed views."""
        bar = getattr(self, "_v2_grid_summary_bar", None)
        if bar is None:
            return False
        try:
            from costflow.views.grid_columns import ViewMode

            mode = getattr(self, "_v2_view_mode", None)
            if mode in {
                ViewMode.PAYMENT,
                ViewMode.METRICS,
                ViewMode.COST_REPORT,
                ViewMode.PROJECT_BUDGET,
            }:
                bar.setText("")
                return True
        except Exception:
            return False
        return False

    def _v2_update_metric_strip(self, rows=None, footer=None):
        """Phase6: 成本汇总顶部 KPI 指标卡条。数值取自合计行(footer)口径, 与表底合计一致。

        非成本汇总视角 → 隐藏。项目数 = 非分组/非空白行数。金额从 footer 的对应列解析(去 $ 和逗号)。
        """
        strip = getattr(self, "_v2_metric_strip", None)
        if strip is None:
            return
        try:
            from costflow.views.grid_columns import ViewMode

            is_summary = self._v2_view_mode == ViewMode.COST_SUMMARY
        except Exception:
            is_summary = False
        if not is_summary or footer is None:
            strip.setVisible(False)
            return
        from costflow.views.shell import theme

        def _num(key: str) -> float:
            s = str((footer.cells.get(key) if footer is not None else "") or "")
            s = s.replace("$", "").replace(",", "").replace(" ", "").strip()
            try:
                return float(s)
            except ValueError:
                return 0.0

        def _money(v: float) -> str:
            return f"${v:,.0f}"

        n_proj = sum(
            1
            for r in (rows or [])
            if not getattr(r, "is_group", False)
            and not (getattr(r, "raw_cells", {}) or {}).get("is_blank_add")
        )
        cards = [
            ("项目数", f"{n_proj:,}", theme.ACCENT),
            ("预算合计", _money(_num("summary_budget_amount")), "#2F6FED"),
            ("动态成本", _money(_num("summary_dynamic_cost")), "#16A34A"),
            ("已发生", _money(_num("summary_incurred_cost")), "#0E9F8E"),
            ("待发生", _money(_num("summary_pending_cost")), "#D9941F"),
            ("累计已付", _money(_num("summary_paid_amount")), "#6366F1"),
        ]
        try:
            strip.set_cards(cards)
            strip.setVisible(True)
        except Exception as e:  # noqa: BLE001
            print(f"_v2_update_metric_strip warning: {e}")
            strip.setVisible(False)

    def _v2_scope_cost_totals(self):
        """F2改(#18, owner 2026-06-18): 当前范围(nav 级联范围; 全局=全部项目)的 预算/已发生/待发生/动态
        4 个汇总数, 供底部「当前展示」状态栏。复用 CostSummaryPresenter(带缓存, 与成本汇总/科目视角同源,
        重复调用走缓存不卡)。待发生/动态按合计口径与科目视角合计一致: 待发生=max(0,预算−已发生),
        动态=已发生+待发生。取不到 → None(状态栏不显这 4 项)。"""
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return None
        scope = getattr(self, "_nav_scope", None)
        scope_ids = None
        if scope is not None:
            try:
                scope_ids = self._nav_resolve_project_ids(scope) or None
            except Exception:
                scope_ids = None
        try:
            from costflow.services.business_api_read_models import (
                load_cost_summary_view_for_desktop,
            )

            # 卡顿根治: **只取缓存, 不在 UI 线程同步重建**。结构性编辑(改项目名/cost code)使成本汇总
            # 缓存失效后, 原先这里同步重建整表卡 18.9s(只为底部状态栏一行金额)。改 cached_only=True:
            # 缓存冷 → 返回 None → 状态栏暂不显示这几项金额; 后台暖缓存(_warm_presenter_caches_async)
            # 重建好后, 下次刷新即显示。绝不为状态栏卡界面。
            read_result = load_cost_summary_view_for_desktop(
                db,
                getattr(self, "_costflow_cloud", None),
                include_unconfirmed=False,
                cached_only=True,
            )
            view = read_result.view
        except Exception:
            return None
        if view is None:
            return None

        def _f(x):
            try:
                return float(str(x or 0).replace(",", ""))
            except (TypeError, ValueError):
                return 0.0

        budget = incurred = unincurred = 0.0
        for r in getattr(view, "rows", ()) or ():
            pid = str(getattr(r, "row_key", "") or "")
            if scope_ids is not None and pid not in scope_ids:
                continue
            v = getattr(r, "values", None) or {}
            budget += _f(v.get("summary_budget_amount"))
            incurred += _f(v.get("summary_incurred_cost"))
            # owner 2026-06-26 (560 报障): 待发生 = Σ 各项目 summary_pending_cost(现已是该项目 Σ二级,
            # 见 _summary_row level_three), 取代旧 max(0, 总预算−总已发生)——整体超支项目会被夹成 0。
            unincurred += _f(v.get("summary_pending_cost"))
        unincurred = round(unincurred, 2)
        return budget, incurred, unincurred, round(incurred + unincurred, 2)

    def _v2_cost_totals_note_from_footer(self, rows, footer=None) -> str:
        """owner 2026-06-26 (560 报障): 科目/费用类别视角 状态栏 预算/已发生/待发生/动态 直接取**已算好的
        合计行**(= Σ二级, 与界面合计行逐字一致), 不再用 CostSummaryPresenter 的项目总额
        ``max(0, 总预算−总已发生)`` —— 那会把整体超支(已发生 > 预算)的项目待发生夹成 0(560 报障根因)。
        合计行是 build_footer_row 现成产物(零额外计算, 不违卡顿根治)。其它视角返回 "" → 回退 scope 口径。"""
        from costflow.views.grid_columns import ViewMode

        mode = getattr(self, "_v2_view_mode", None)
        if mode == ViewMode.COST_CODE:
            keys = (
                "bg_amount",
                "subject_incurred_dynamic_cost",
                "subject_unincurred_dynamic_cost",
                "subject_dynamic_cost",
            )
        elif mode == ViewMode.FEE_CATEGORY:
            keys = (
                "fee_budget_amount",
                "fee_incurred_dynamic_cost",
                "fee_unincurred_dynamic_cost",
                "fee_dynamic_cost",
            )
        else:
            return ""
        if footer is None:
            footer = next(
                (r for r in (rows or []) if str(getattr(r, "row_id", "")) == "__totals__"),
                None,
            )
        if footer is None:
            return ""

        def _f(k):
            try:
                return float(str(footer.cells.get(k) or 0).replace(",", "").replace("$", ""))
            except (TypeError, ValueError):
                return 0.0

        from costflow.services.i18n import t

        b, i, u, d = _f(keys[0]), _f(keys[1]), _f(keys[2]), _f(keys[3])
        return t("status.cost_totals").format(budget=b, dynamic=d, incurred=i, pending=u)

    def _v2_cost_totals_note(self) -> str:
        """状态栏「当前展示」尾部的 预算/已发生/待发生/动态 文本(取不到则空串)。"""
        from costflow.services.i18n import t

        try:
            totals = self._v2_scope_cost_totals()
        except Exception:
            totals = None
        if not totals:
            return ""
        b, i, u, d = totals
        return t("status.cost_totals").format(budget=b, dynamic=d, incurred=i, pending=u)

    def _v2_update_grid_summary_bar(self, records=None, rows=None, footer=None):
        from costflow.services.i18n import t

        if not hasattr(self, "_v2_grid_summary_bar") or self._v2_grid_summary_bar is None:
            return
        try:
            from costflow.views.grid_columns import ViewMode

            if self._v2_view_mode not in {ViewMode.COST_CODE, ViewMode.FLOW}:
                self._v2_grid_summary_bar.setText("")
                return
        except Exception:
            pass
        # widget 视图(付款/指标/成本报告/项目预算)不走主 Grid → 主网格 rows 为空会显示误导性
        # 「流程 0/...」(owner 反馈2)。这里给出各 widget 视角自己的汇总, 不再读主网格。
        if self._v2_widget_view_summary_bar():
            return
        try:
            if rows is None and self._v2_dyn_grid is not None:
                rows = self._v2_dyn_grid.grid_model().rows()
            rows = list(rows or [])
            visible_rows = [
                r
                for r in rows
                if not getattr(r, "is_group", False) and getattr(r, "record_id", -1) >= 0
            ]
            record_ids = {r.record_id for r in visible_rows}
            records_by_id = {}
            if records is not None:
                records_by_id.update({r.record_id: r for r in records})
            for rid in record_ids:
                if rid not in records_by_id:
                    rec = self._record_by_id(rid)
                    if rec is not None:
                        records_by_id[rid] = rec

            lark_count = 0
            ramp_count = 0
            flow_total = 0.0
            for rec in records_by_id.values():
                if (
                    getattr(rec, "flow_type_group", "") == "Ramp"
                    or getattr(rec, "display_flow_type", "") == "Ramp"
                ):
                    ramp_count += 1
                else:
                    lark_count += 1
                try:
                    flow_total += float(str(rec.get("amount") or 0.0).replace(",", ""))
                except (TypeError, ValueError):
                    pass

            split_total = 0.0
            seen_row_ids = set()
            visible_row_ids = {r.row_id for r in visible_rows}
            engine = getattr(self, "_costflow_split_engine", None)
            parent_row_ids = set()
            if engine is not None:
                for r in visible_rows:
                    sr = getattr(engine, "all_rows", {}).get(r.row_id)
                    parent_id = getattr(sr, "parent_row_id", None) if sr is not None else None
                    if parent_id in visible_row_ids:
                        parent_row_ids.add(parent_id)
            for r in visible_rows:
                if r.row_id in seen_row_ids:
                    continue
                seen_row_ids.add(r.row_id)
                if r.row_id in parent_row_ids:
                    continue
                try:
                    split_total += float(r.raw_cells.get("split_amount") or 0.0)
                except (TypeError, ValueError):
                    pass

            download_note = ""
            if getattr(self, "download_active", False):
                total = len(getattr(self, "active_tasks_by_row", {}) or {})
                status_values = list(
                    (getattr(self, "_v2_download_status_by_record", {}) or {}).values()
                )
                success = sum(
                    1
                    for st in status_values
                    if "完成" in str(st.get("status", "")) or "✅" in str(st.get("status", ""))
                )
                failed = sum(
                    1
                    for st in status_values
                    if "失败" in str(st.get("status", "")) or "❌" in str(st.get("status", ""))
                )
                skipped = sum(1 for st in status_values if "跳过" in str(st.get("status", "")))
                done = min(total, success + failed + skipped)
                progress = f"{done}/{total}" if total else "0/0"
                download_note = t("status.download_progress").format(
                    progress=progress,
                    success=success,
                    failed=failed,
                    skipped=skipped,
                )
            # owner 2026-06-26 (560 报障): 科目/费用类别视角优先取合计行(Σ二级, 待发生不再被夹成 0);
            # 其它视角回退 scope 口径(CostSummaryPresenter 缓存)。
            cost_note = self._v2_cost_totals_note_from_footer(rows, footer) or self._v2_cost_totals_note()
            text = t("status.grid_summary.default").format(
                flows=len(record_ids),
                lark=lark_count,
                ramp=ramp_count,
            )
            if self._v2_view_mode == ViewMode.COST_CODE:
                text = f"{text}{cost_note}{download_note}"
            else:
                text = (
                    text
                    + t("status.grid_summary.amounts").format(
                        flow_total=flow_total,
                        split_total=split_total,
                    )
                    + cost_note
                    + download_note
                )
            self._v2_grid_summary_bar.setText(text)
        except Exception as e:
            print(f"_v2_update_grid_summary_bar warning: {e}")

    def update_data_stats(self):
        from costflow.services.i18n import t

        if self._v2_dyn_grid is not None:
            if hasattr(self, "lbl_summary"):
                self.lbl_summary.setVisible(False)
            self._v2_update_grid_summary_bar()
            return
        stats_records = list(self.filtered_records)
        if self._v2_dyn_grid is not None:
            try:
                proj_state = self._v2_project_filter.state() if self._v2_project_filter else None
                if proj_state and not proj_state.is_empty() and self._v2_filtered_ids is not None:
                    ids = set(self._v2_filtered_ids)
                    stats_records = [
                        record for record in self.filtered_records if record.get("record_id") in ids
                    ]
            except Exception:
                stats_records = list(self.filtered_records)
        total_lark = sum(1 for record in stats_records if record["source_type"] == "Lark")
        total_ramp = len(stats_records) - total_lark
        payers = {record.get("payer") for record in stats_records if record.get("payer")}
        payees = {record.get("payee") for record in stats_records if record.get("payee")}
        total_amount = sum(record.get("amount_value", 0.0) for record in stats_records)
        lark_amount = sum(
            record.get("amount_value", 0.0)
            for record in stats_records
            if record["source_type"] == "Lark"
        )
        ramp_amount = sum(
            record.get("amount_value", 0.0)
            for record in stats_records
            if record["source_type"] == "Ramp"
        )
        loaded_count = (
            len(self.all_records) if hasattr(self, "all_records") else len(self.filtered_records)
        )
        visible_count = len(self.filtered_records)
        proj_pending = False
        if self._v2_dyn_grid is not None:
            proj_state = self._v2_project_filter.state() if self._v2_project_filter else None
            if proj_state and proj_state.is_empty():
                visible_count = 0
                proj_pending = True
            else:
                try:
                    grid_rows = self._v2_dyn_grid.grid_model().rows()
                    visible_count = max(
                        0,
                        len(grid_rows)
                        - (1 if grid_rows and grid_rows[-1].row_id == "__totals__" else 0),
                    )
                except Exception:
                    visible_count = len(self._v2_filtered_ids or [])
        else:
            try:
                visible_count = self.table_model.rowCount()
            except Exception:
                visible_count = len(self.filtered_records)
        pending_note = t("status.data_summary.pending") if proj_pending else ""
        self.lbl_summary.setText(
            t("status.data_summary.full").format(
                loaded=loaded_count,
                filtered=len(stats_records),
                visible=visible_count,
                pending_note=pending_note,
                lark=total_lark,
                ramp=total_ramp,
                payers=len(payers),
                payees=len(payees),
                total=total_amount,
                lark_amount=lark_amount,
                ramp_amount=ramp_amount,
            )
        )

    def update_selection_stats(self):
        if not hasattr(self, "lbl_selection_stats"):
            return
        self.lbl_selection_stats.setText(self.selection_stats_text(self.table))

    def selection_stats_text(self, table):
        from costflow.services.i18n import t

        amount_col = next(
            (idx for idx, (key, _) in enumerate(self.table_model.COLUMNS) if key == "amount"), -1
        )
        selected_amount_rows = set()
        for index in table.selectedIndexes():
            if index.column() == amount_col:
                selected_amount_rows.add(index.row())
        values = []
        for row in selected_amount_rows:
            record = self.record_at_model_row(row)
            if record:
                values.append(record.get("amount_value", 0.0))
        count = len(values)
        total = sum(values)
        average = total / count if count else 0.0
        minimum = min(values) if values else 0.0
        maximum = max(values) if values else 0.0
        return t("status.selection.full").format(
            count=count,
            total=total,
            average=average,
            minimum=minimum,
            maximum=maximum,
        )

    def show_column_menu(self):
        menu = QMenu(self)
        for col, (_, label) in enumerate(self.table_model.COLUMNS):
            action = QAction(label, self, checkable=True)
            action.setChecked(not self.table.isColumnHidden(col))
            action.triggered.connect(
                lambda checked, c=col: self.table.setColumnHidden(c, not checked)
            )
            menu.addAction(action)
        menu.exec(self.btn_columns.mapToGlobal(self.btn_columns.rect().bottomLeft()))

    def toggle_cost_grouping(self):
        from costflow.services.i18n import t

        self.group_by_cost_code = not self.group_by_cost_code
        self.btn_group_cost.setText(
            t("tb.group_cost.hide") if self.group_by_cost_code else t("tb.group_cost.show")
        )
        self.apply_filters()

    def record_at_model_row(self, row):
        if 0 <= row < len(self.table_model.records):
            record = self.table_model.records[row]
            if record.get("_row_type") == "cost_subtotal":
                return None
            return record
        return None

    def open_scope_excel(self):
        path = scope_path(self.script_dir())
        if not os.path.exists(path):
            QMessageBox.warning(self, "未找到文件", f"未找到：\n{path}")
            return
        os.startfile(path)

    def show_header_menu(self, section, table=None):
        from costflow.services.i18n import label, t
        table = table or self.table
        field = self.table_model.column_key(section)
        label_text = label(self.table_model.column_label(section))
        if field in {"attachment_display", "link_action", "folder_action"}:
            return
        menu = QMenu(self)
        action_asc = menu.addAction(t("menu.header.sort_asc").format(label=label_text))
        action_desc = menu.addAction(t("menu.header.sort_desc").format(label=label_text))
        action_clear_sort = menu.addAction(t("menu.header.clear_sort"))
        action_clear_sort.setEnabled(any(item[0] == field for item in self.sort_columns))
        action_clear_all_sorts = menu.addAction(t("menu.header.clear_all_sorts"))
        action_clear_all_sorts.setEnabled(bool(self.sort_columns))
        menu.addSeparator()
        action_filter = menu.addAction(t("menu.header.filter").format(label=label_text))
        action_clear = menu.addAction(t("menu.header.clear_filter"))
        action_clear.setEnabled(field in self.column_filters)
        header = table.horizontalHeader()
        global_pos = header.mapToGlobal(
            QPoint(header.sectionViewportPosition(section), header.height())
        )
        action = menu.exec(global_pos)
        if action == action_asc:
            self.sort_table_by_column(section, Qt.SortOrder.AscendingOrder)
        elif action == action_desc:
            self.sort_table_by_column(section, Qt.SortOrder.DescendingOrder)
        elif action == action_clear_sort:
            self.clear_sort_for_column(section)
        elif action == action_clear_all_sorts:
            self.clear_all_sorts()
        elif action == action_filter:
            self.show_header_filter_dialog(section)
        elif action == action_clear:
            self.column_filters.pop(field, None)
            self.refresh_header_filter_styles()
            self.apply_filters()

    def sort_table_by_column(self, section, order):
        field = self.table_model.column_key(section)
        self.sort_columns = [item for item in self.sort_columns if item[0] != field]
        self.sort_columns.append((field, order))
        self.apply_filters()
        self.refresh_sort_indicators()
        self.update_selection_stats()

    def clear_sort_for_column(self, section):
        field = self.table_model.column_key(section)
        self.sort_columns = [item for item in self.sort_columns if item[0] != field]
        self.apply_filters()
        self.refresh_sort_indicators()

    def clear_all_sorts(self):
        self.sort_columns = []
        self.apply_filters()
        self.refresh_sort_indicators()

    def refresh_sort_indicators(self):
        self.refresh_header_filter_styles()
        if not self.sort_columns:
            self.table.horizontalHeader().setSortIndicatorShown(False)
            if self.detached_table_window:
                self.detached_table_window.table.horizontalHeader().setSortIndicatorShown(False)
            return
        field, order = self.sort_columns[0]
        section = next(
            (idx for idx, (key, _) in enumerate(self.table_model.COLUMNS) if key == field), 0
        )
        self.table.horizontalHeader().setSortIndicatorShown(True)
        self.table.horizontalHeader().setSortIndicator(section, order)
        if self.detached_table_window:
            self.detached_table_window.table.horizontalHeader().setSortIndicatorShown(True)
            self.detached_table_window.table.horizontalHeader().setSortIndicator(section, order)

    def show_header_filter_dialog(self, section):
        from costflow.services.i18n import label, t
        field = self.table_model.column_key(section)
        if field in {"attachment_display", "link_action", "folder_action"}:
            return
        source_records = self.header_filter_source_records(field)
        payload_values = {
            self._v2_header_filter_payload_value(record.get(field, "")) for record in source_records
        }
        if not payload_values:
            return
        values = sorted(
            [
                (
                    self._v2_header_filter_blank_label()
                    if value == HEADER_FILTER_BLANK_TOKEN
                    else value,
                    value,
                )
                for value in payload_values
            ],
            key=lambda item: item[0].lower(),
        )
        current = self.column_filters.get(field)
        if current is None:
            current = {}
        elif not isinstance(current, dict):
            current = {
                "allowed": current,
                "include_terms": [],
                "exclude_terms": [],
                "date_mode": "none",
            }
        current = self._v2_normalize_header_filter_payload(current)
        current_allowed = current.get("allowed")
        if current_allowed is not None:
            current["allowed"] = {
                self._v2_header_filter_blank_label() if value == HEADER_FILTER_BLANK_TOKEN else value
                for value in current_allowed
            }
        dialog = ColumnFilterDialog(
            t("menu.header.filter_dialog_title").format(
                label=label(self.table_model.column_label(section))
            ),
            values,
            current,
            field,
            self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        selected_values = dialog.selected_values()
        selected_allowed = selected_values.get("allowed")
        if selected_allowed is not None:
            selected_values["allowed"] = {
                self._v2_header_filter_payload_value(value) for value in selected_allowed
            }
        if not self.column_filter_is_active(selected_values, values):
            self.column_filters.pop(field, None)
        else:
            self.column_filters[field] = selected_values
        self.refresh_header_filter_styles()
        self.apply_filters()

    def column_filter_is_active(self, payload, values):
        allowed = payload.get("allowed")
        all_values_selected = allowed is None or len(allowed) == len(values)
        has_terms = bool(payload.get("include_terms") or payload.get("exclude_terms"))
        has_date = payload.get("date_mode") not in (None, "none")
        if all_values_selected:
            payload["allowed"] = None
        return (not all_values_selected) or has_terms or has_date

    def handle_table_double_click(self, index):
        if not index.isValid():
            return
        key = self.table_model.column_key(index.column())
        if key == "link_action":
            self.open_link(index.row())
        elif key == "folder_action":
            self.open_task_folder(index.row())

    def show_table_context_menu(self, pos, table=None):
        from costflow.services.i18n import t
        table = table or self.table
        index = table.indexAt(pos)
        if not index.isValid():
            return
        row = index.row()
        col = index.column()
        record = self.record_at_model_row(row)
        if not record:
            return
        display = clean_text(self.table_model.data(index, Qt.ItemDataRole.DisplayRole))
        menu = QMenu(self)
        action_copy = menu.addAction(t("menu.table.copy_cell"))
        action_translate = menu.addAction(t("menu.table.translate_cell"))
        menu.addSeparator()
        action_download = menu.addAction(t("menu.table.download_row_attachments"))
        action_open_link = menu.addAction(t("menu.table.open_row_link"))
        action_open_folder = menu.addAction(t("menu.table.open_row_folder"))
        if not record.get("link") and not self._v2_can_resolve_record_link(record):
            action_open_link.setEnabled(False)
        action = menu.exec(table.viewport().mapToGlobal(pos))
        if action == action_copy:
            QApplication.clipboard().setText(display)
        elif action == action_translate:
            self.translate_selected_legacy_cells(table, fallback_index=index)
        elif action == action_download:
            self.download_single_record(row, record)
        elif action == action_open_link:
            self.open_link(row)
        elif action == action_open_folder:
            self.open_task_folder(row)

    def copy_selection(self):
        self.copy_selection_from_table(self.table)

    def copy_selection_from_table(self, table):
        indexes = table.selectedIndexes()
        if not indexes:
            return
        indexes = sorted(indexes, key=lambda idx: (idx.row(), idx.column()))
        rows = sorted({idx.row() for idx in indexes})
        cols = sorted({idx.column() for idx in indexes})
        selected = {(idx.row(), idx.column()): idx for idx in indexes}
        lines = []
        for row in rows:
            values = []
            for col in cols:
                idx = selected.get((row, col))
                values.append(
                    clean_text(self.table_model.data(idx, Qt.ItemDataRole.DisplayRole))
                    if idx
                    else ""
                )
            lines.append("\t".join(values))
        QApplication.clipboard().setText("\n".join(lines))

    def _v2_current_view_label(self, language: str | None = None) -> str:
        """当前视图的中文名(给导出 sheet 命名); 取不到时回退"数据"。"""
        from costflow.services.i18n import current_language, label_for_language

        labels = {
            "cost_summary": "成本汇总",
            "project_info": "项目信息",
            "flow": "流程视角",
            "contract_ledger": "合同台账",
            "worker_roster": "工人名单",
            "cost_code": "科目视角",
            "supplier": "供应商视角",
            "metrics": "指标分析",
            "fee_category": "费用类别",
            "cost_code_dict": "科目释义",
            "payment": "付款视角",
            "cost_report": "成本报告",
            "project_budget": "项目预算",
            "off_process_cost": "无流程成本",
        }
        try:
            mode = self._v2_dyn_grid._model._mode.value
        except AttributeError:
            mode = ""
        raw = labels.get(mode)
        return label_for_language(raw or "数据", language or current_language())

    def _v2_export_project_profiles_for_picker(self, names):
        """[{pid,name,project_type,cost_owner}] 供 ProjectPickerDialog(它按类型/经办人二级筛选)。"""
        db = getattr(self, "_costflow_db", None)
        prof = {}
        if db is not None:
            try:
                for r in db.fetchall(
                    "SELECT project_id, project_type, cost_owner FROM cloud_project_profile "
                    "WHERE org_id='local' AND COALESCE(is_deleted,0)=0"
                ):
                    prof[str(r["project_id"])] = (
                        str(r["project_type"] or ""),
                        str(r["cost_owner"] or ""),
                    )
            except Exception as e:  # noqa: BLE001 — 取不到 profile 不阻断, 退到只有名字
                print(f"export picker profiles warning: {e}")
        out = []
        for pid, name in sorted(names.items(), key=lambda kv: str(kv[1])):
            pt, co = prof.get(pid, ("", ""))
            out.append({"pid": pid, "name": name, "project_type": pt, "cost_owner": co})
        return out

    def _v2_export_resolve_pids(self, mode, names):
        """解析要导出的项目: 'selected'=弹 ProjectPickerDialog 让用户选(预选当前筛选的项目);
        'all'=全部项目(多则二次确认, 防误导出几百个文件)。"""
        from costflow.services.i18n import t

        if mode == "all":
            pids = sorted(names.keys())
            if not pids:
                QMessageBox.information(
                    self,
                    t("export.projects.all_title"),
                    t("export.projects.none"),
                )
                return []
            if len(pids) > 20:
                reply = QMessageBox.question(
                    self,
                    t("export.projects.all_title"),
                    t("export.projects.all_confirm").format(count=len(pids)),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return []
            return pids
        # selected: 弹选择器(默认勾上当前项目筛选选中的项目)。
        from costflow.views.project_picker_dialog import ProjectPickerDialog

        preselect = set()
        pf = getattr(self, "_v2_project_filter", None)
        if pf is not None:
            try:
                sel_names = set(getattr(pf.state(), "selected_names", None) or [])
                name_to_pid = {v: k for k, v in names.items()}  # 项目名是唯一索引
                preselect = {name_to_pid.get(n, n) for n in sel_names} & set(names)
            except Exception:
                preselect = set()
        dlg = ProjectPickerDialog(
            self._v2_export_project_profiles_for_picker(names),
            multi=True,
            title=t("export.projects.pick_title"),
            parent=self,
        )
        try:
            if preselect and hasattr(dlg, "set_checked"):
                dlg.set_checked(preselect)
        except Exception:
            pass
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return []
        return [p for p in dlg.selected_ids() if p in names]

    # owner 2026-06-19 指定顺序 + kind: grid=主表格(export_snapshot 所见即所得) / budget=项目预算工作簿 /
    # payment=付款控件。成本报告 owner 决定**跳过**(富文本非表格, 不进 Excel)。
    _V2_EXPORT_VIEWS = (
        ("grid", "cost_summary", "成本汇总"),
        ("grid", "project_info", "项目信息"),
        ("budget", "", "项目预算"),
        ("grid", "cost_code", "科目视角"),
        ("grid", "contract_ledger", "合同台账"),
        ("grid", "flow", "流程视角"),
        ("grid", "off_process_cost", "无流程付款"),
        ("grid", "supplier", "供应商视角"),
        ("grid", "fee_category", "费用类别视角"),
        ("payment", "", "付款视角"),
        ("grid", "worker_roster", "工人名单"),
    )

    def _v2_export_grid_view_specs(self):
        """供选列对话框/测试: 走主 grid 的视角 (ViewMode, 名)。"""
        from costflow.views.grid_columns import ViewMode

        out = []
        for kind, val, name in self._V2_EXPORT_VIEWS:
            if kind != "grid":
                continue
            try:
                out.append((ViewMode(val), name))
            except Exception:
                pass
        return out

    def _v2_pick_export_language(self, default: str | None = None) -> str | None:
        from costflow.services.i18n import current_language, t

        base = default or current_language()
        labels = [
            t("export.lang.zh_option"),
            t("export.lang.en_option"),
        ]
        choice, ok = QInputDialog.getItem(
            self,
            t("export.lang.title"),
            t("export.lang.prompt"),
            labels,
            0 if base == "zh" else 1,
            False,
        )
        if not ok:
            return None
        return "zh" if choice == labels[0] else "en"

    def _v2_apply_export_ui_language(self, language: str | None) -> str:
        from costflow.services.i18n import current_language, normalize_language, set_language

        previous = current_language()
        target = normalize_language(language)
        if target != previous:
            set_language(target)
            self._v2_retranslate_ui()
        return previous

    def _v2_restore_export_ui_language(self, previous: str) -> None:
        from costflow.services.i18n import current_language, set_language

        if current_language() != previous:
            set_language(previous)
            self._v2_retranslate_ui()

    def _v2_export_project_hierarchy(self, mode):
        """#15: 每个选中项目导出一个多-sheet Excel(各视角, **所见即所得**)。mode='selected'|'all'。

        owner 2026-06-19: 必须与「导出当前显示页」完全一致(真实合并单元格/样式/折叠都要)。做法 = 把
        live grid scope 到每个项目、逐视角渲染, 再 ``self._v2_dyn_grid.export_snapshot()``——与「导出
        当前页」**完全同一路径**。同步驱动(不 processEvents)→ 用户看不到中间切换, 完后 finally 还原原
        视角/范围。接现有「导出」菜单(非新建按钮)。"""
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QApplication

        from costflow.services.i18n import t
        from costflow.services.project_export import safe_filename

        db = getattr(self, "_costflow_db", None)
        if db is None or self._v2_dyn_grid is None:
            QMessageBox.information(
                self,
                t("export.hierarchy.title"),
                t("export.hierarchy.not_ready"),
            )
            return
        names = self._nav_project_names()  # {pid: name}
        pids = self._v2_export_resolve_pids(mode, names)
        if not pids:
            return
        export_language = self._v2_pick_export_language()
        if export_language is None:
            return
        from costflow.views.grid_columns import ViewMode

        grid_views = self._v2_export_grid_view_specs()
        # owner #4: 导出前让用户按视角取消勾选不想要的列(默认全选)→ {view_value: set(去掉的列)} 或 None(取消)。
        drop_cols = self._v2_export_pick_columns(grid_views)
        if drop_cols is None:
            return
        out_dir = QFileDialog.getExistingDirectory(
            self, t("export.hierarchy.dir_title"), self.script_dir()
        )
        if not out_dir:
            return

        saved = self._v2_export_capture_state()
        previous_export_language = None
        # ★导出期间先清掉主表格的冻结列(还原时按原视角重应用)。否则离屏驱动主表格切视角时, 冻结叠加层
        # (第二个表格)会被反复 churn 乱 → 白色裂缝 + 可能令 export_snapshot/写盘失败(owner 报障根因)。
        try:
            self._v2_dyn_grid.set_frozen_count(0)
        except Exception:
            pass
        from costflow.services.error_guard import log_exception

        written = []
        errors = []  # 收集真实错误(写日志 + 失败时弹给 owner 看, 不再只 print 到看不见的 stdout)。

        def _record_err(where, exc):
            try:
                log_exception(exc, context=f"导出 {where}")
            except Exception:
                pass
            errors.append(f"{where}：{type(exc).__name__}: {exc}")

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        previous_export_language = self._v2_apply_export_ui_language(export_language)
        try:
            # 导出期间强制网格同步刷新(见 grid_controller._v2_grid_should_async): 否则 data-grid 视角
            # (流程/科目/供应商/费用类别/工人名单)走异步快路径, export_snapshot 读到未重建的旧网格 →
            # 流程不全 + 供应商/工人/费用类别 sheet 空。finally 还原前清掉, 让还原刷新回正常异步路径。
            self._v2_export_in_progress = True
            for pid in pids:
                try:
                    self._v2_export_scope_to_project(pid, names.get(pid, pid))
                    sheets = []
                    for kind, view_val, name in self._V2_EXPORT_VIEWS:
                        try:
                            if kind == "grid":
                                self._v2_export_render_view(
                                    ViewMode(view_val), drop_cols.get(view_val, set())
                                )
                                sheets.append(
                                    self._v2_dyn_grid.export_snapshot(
                                        name,
                                        language=export_language,
                                    )
                                )
                            elif kind == "budget":
                                s = self._v2_export_budget_sheet(pid, export_language)
                                if s is not None:
                                    sheets.append(s)
                            elif kind == "payment":
                                s = self._v2_export_payment_sheet(export_language)
                                if s is not None:
                                    sheets.append(s)
                        except Exception as e:  # noqa: BLE001 — 单 sheet 失败不连累整本
                            _record_err(f"{name}({pid})", e)
                    if sheets:
                        base = f"{safe_filename(pid)}_{safe_filename(names.get(pid, pid))}"
                        try:
                            written.append(self._v2_export_write_workbook(sheets, out_dir, base))
                        except PermissionError as e:
                            _record_err(
                                f"写文件 {base}.xlsx 无写入权限——多半是同名 Excel 正开着, "
                                f"或目录是只读/OneDrive 同步中。请关掉已打开的 Excel、或换个普通文件夹",
                                e,
                            )
                        except Exception as e:  # noqa: BLE001 — 写盘失败(openpyxl): 单独记, 别误归视角
                            _record_err(f"写文件 {base}.xlsx", e)
                except Exception as e:  # noqa: BLE001 — 单项目失败不连累其余
                    _record_err(f"项目 {pid}", e)
        finally:
            self._v2_export_in_progress = False  # 还原刷新走正常(异步)路径
            QApplication.restoreOverrideCursor()
            if previous_export_language is not None:
                self._v2_restore_export_ui_language(previous_export_language)
            self._v2_export_restore_state(saved)
        if written:
            tip = t("export.hierarchy.success").format(count=len(written), path=out_dir)
            if errors:
                tip += t("export.hierarchy.partial").format(count=len(errors))
            QMessageBox.information(self, t("export.generic.success_title"), tip)
            return

        detail = "\n".join(errors[:6]) if errors else t("export.hierarchy.failed_detail_empty")
        more = (
            t("export.hierarchy.more").format(count=len(errors) - 6)
            if len(errors) > 6
            else ""
        )
        QMessageBox.warning(
            self,
            t("export.hierarchy.title"),
            t("export.hierarchy.failed").format(detail=detail, more=more),
        )

    def _v2_export_write_workbook(self, sheets, out_dir, base):
        """写一个项目的多-sheet xlsx; 同名文件被占用(多半在 Excel 里开着)→ 自动加 (1)/(2)… 后缀重试,
        不让一个锁住的文件毁掉整次导出。返回实际写出的文件名。全失败(如目录只读)→ 抛 PermissionError。"""
        import os

        from costflow.services.excel_workbook_export import export_views

        last = None
        for i in range(20):
            fname = f"{base}.xlsx" if i == 0 else f"{base}({i}).xlsx"
            try:
                export_views(sheets, os.path.join(out_dir, fname))
                return fname
            except PermissionError as e:  # 同名被占用 → 换名再试
                last = e
                continue
        raise last or PermissionError("write failed")

    # ---- #15 导出: live grid 驱动(所见即所得)的范围/视角/列控制 + 状态保存还原 ----
    def _v2_export_capture_state(self):
        pf = getattr(self, "_v2_project_filter", None)
        bw = getattr(self, "_v2_budget_workbook", None)
        return {
            "view": self._v2_view_mode,
            "nav_scope": getattr(self, "_nav_scope", None),
            "names": sorted(pf.state().selected_names) if pf is not None else [],
            "suppress": getattr(self, "_v2_suppress_project_default_view", False),
            "summary_filter": getattr(self, "_v2_summary_display_filter", None),
            "budget_scope": getattr(bw, "_scope_pids", None) if bw is not None else None,
        }

    def _v2_export_restore_state(self, saved):
        self._v2_suppress_project_default_view = saved.get("suppress", False)
        self._nav_scope = saved.get("nav_scope")
        self._v2_summary_display_filter = saved.get("summary_filter")
        pf = getattr(self, "_v2_project_filter", None)
        bw = getattr(self, "_v2_budget_workbook", None)
        if bw is not None and hasattr(bw, "set_project_scope"):
            try:
                bw.set_project_scope(saved.get("budget_scope"))  # 还原预算工作簿范围
            except Exception:
                pass
        try:
            if pf is not None:
                pf.set_confirmed_names(saved.get("names") or [], emit=False)
            self._v2_apply_filters(immediate=True)
            view = saved.get("view")
            if view is not None:
                # 强制按原视角重渲染(不靠 _v2_on_view_mode_changed 同 mode 提前 return), 再重应用该视角
                # 冻结列 → 导出前是冻着的、导出后原样冻回, 用户全程无感。
                self._v2_view_mode = view
                self._v2_hidden_keys = self._v2_hidden_keys_for_mode(view)
                try:
                    self._v2_load_header_state_for_mode(view)
                except Exception:
                    pass
                self._v2_refresh_grid()
                try:
                    self._v2_apply_frozen_count_for_mode()
                except Exception:
                    pass
        except Exception as e:  # noqa: BLE001 — 还原失败不应崩溃(已导完)
            print(f"export restore warning: {e}")

    def _v2_export_scope_to_project(self, pid, name):
        """把 live grid scope 到单个项目(与级联下钻同一口径): nav_scope + 项目筛选 + 成本汇总维度。"""
        from costflow.services.scoped_views import SCOPE_PROJECT_ID_KEY, Scope

        self._v2_suppress_project_default_view = True  # 防项目筛选变化强切流程视角
        self._nav_scope = Scope(SCOPE_PROJECT_ID_KEY, str(pid))
        pf = getattr(self, "_v2_project_filter", None)
        if pf is not None and hasattr(pf, "set_confirmed_names"):
            pf.set_confirmed_names([name], emit=False)
        if hasattr(self, "_v2_apply_summary_display_filter"):
            try:
                self._v2_apply_summary_display_filter(project_ids={str(pid)}, persist=False)
            except Exception:
                pass
        try:
            self._v2_apply_filters(immediate=True)
        except Exception as e:  # noqa: BLE001
            print(f"export scope warning ({pid}): {e}")

    def _v2_export_render_view(self, view_mode, drop_columns):
        """切到该视角并渲染进 live grid(供 export_snapshot 读真实合并/样式)。``drop_columns`` = 本视角
        导出时额外隐藏的列(owner #4 取消勾选的); grid 按可见列自动重算合并 → 导出含正确合并。"""
        self._v2_view_mode = view_mode
        try:
            self._v2_load_header_state_for_mode(view_mode)
        except Exception:
            pass
        self._v2_hidden_keys = set(self._v2_hidden_keys_for_mode(view_mode)) | set(
            drop_columns or set()
        )
        self._v2_refresh_grid()

    def _v2_export_budget_sheet(self, pid, language: str | None = None):
        """项目预算 sheet(所见即所得): 把预算工作簿 scope 到该项目、重载, 取当前预算版本表(BudgetSheetWidget
        的 QTableView, 含合并/样式)做通用快照。该项目无预算 → None。"""
        from costflow.services.project_export import qtableview_to_export_sheet
        from costflow.views.budget_sheet import BudgetSheetWidget

        bw = getattr(self, "_v2_budget_workbook", None)
        if bw is None:
            return None
        try:
            bw.set_project_scope({str(pid)})
            bw.reload()
        except Exception as e:  # noqa: BLE001
            print(f"budget export scope warning ({pid}): {e}")
            return None
        tabs = getattr(bw, "tabs", None)
        if tabs is None:
            return None
        sheet_w = tabs.currentWidget()
        if not isinstance(sheet_w, BudgetSheetWidget):  # 跳过 summary tab, 找首个预算表
            sheet_w = next(
                (
                    tabs.widget(i)
                    for i in range(tabs.count())
                    if isinstance(tabs.widget(i), BudgetSheetWidget)
                ),
                None,
            )
        if sheet_w is None:
            return None  # 该项目无导入预算
        return qtableview_to_export_sheet(
            getattr(sheet_w, "table", None),
            "项目预算",
            language=language,
        )

    def _v2_export_payment_sheet(self, language: str | None = None):
        """付款视角 sheet(所见即所得): 已 scope 到该项目, 切到付款视角(载入付款控件)再用其自身
        ``export_sheets()`` 导出。单项目→取该项目 sheet(非汇总), 重命名「付款视角」。无数据返回 None。"""
        from costflow.services.excel_workbook_export import ExportSheet
        from costflow.services.i18n import current_language, label_for_language, t_for_language
        from costflow.views.grid_columns import ViewMode

        pw = getattr(self, "_v2_payment_widget", None)
        if pw is None:
            return None
        lang = language or current_language()
        self._v2_view_mode = ViewMode.PAYMENT
        self._v2_refresh_grid()  # PAYMENT 分支 → _v2_load_payment_view(已 scope 到该项目)
        try:
            summary_name = t_for_language("wd.payment.summary_tab", lang)
            sheets = pw.export_sheets(language=lang)
        except Exception as e:  # noqa: BLE001
            print(f"payment export_sheets warning: {e}")
            return None
        if not sheets:
            return None
        proj = [s for s in sheets if s.name != summary_name] or sheets
        src = proj[-1]
        return ExportSheet(
            name=label_for_language("付款视角", lang),
            columns=src.columns,
            rows=src.rows,
            freeze_header_rows=getattr(src, "freeze_header_rows", 1),
            merges=getattr(src, "merges", []),
            outline_levels=getattr(src, "outline_levels", []),
            collapsed_rows=getattr(src, "collapsed_rows", []),
            charts=getattr(src, "charts", []),  # 原生 Excel 柱状+折线图(随表带出)
        )

    def _v2_export_pick_columns(self, grid_views):
        """owner #4(2026-06-19): 导出前按视角选列(默认全选, 取消勾选=不导该列, 尤其科目视角)。

        返回 ``{view_value: set(取消勾选的列 key)}``; 用户取消对话框 → ``None``。"""
        from PyQt6.QtWidgets import (
            QCheckBox,
            QDialog,
            QDialogButtonBox,
            QLabel,
            QScrollArea,
            QVBoxLayout,
            QWidget,
        )

        from costflow.services.i18n import label, t
        from costflow.views.grid_columns import visible_columns

        dlg = QDialog(self)
        dlg.setWindowTitle(t("export.columns.title"))
        dlg.resize(460, 600)
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel(t("export.columns.prompt")))
        scroll = QScrollArea(dlg)
        scroll.setWidgetResizable(True)
        inner = QWidget()
        il = QVBoxLayout(inner)
        boxes = {}  # (view_value, col_key) -> QCheckBox
        for vm, name in grid_views:
            header = QLabel(f"【{label(name)}】")
            header.setStyleSheet("font-weight:bold; color:#107c41; margin-top:6px;")
            il.addWidget(header)
            for c in visible_columns(vm):
                cb = QCheckBox(label(str(getattr(c, "label", "") or getattr(c, "key", ""))))
                cb.setChecked(True)
                il.addWidget(cb)
                boxes[(getattr(vm, "value", ""), str(getattr(c, "key", "")))] = cb
        il.addStretch(1)
        scroll.setWidget(inner)
        lay.addWidget(scroll, 1)
        bb = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=dlg,
        )
        bb.button(QDialogButtonBox.StandardButton.Ok).setText(t("common.ok"))
        bb.button(QDialogButtonBox.StandardButton.Cancel).setText(t("common.cancel"))
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        drop = {}
        for (view_value, key), cb in boxes.items():
            if not cb.isChecked():
                drop.setdefault(view_value, set()).add(key)
        return drop

    def export_data(self, mode):
        from costflow.services.i18n import t
        # 付款视角(大改造III C, req6): 当前是付款视角 → 导出复合控件各标签为多 sheet 带样式工作簿。
        try:
            from costflow.views.grid_columns import ViewMode as _VMExp

            _is_payment = self._v2_view_mode == _VMExp.PAYMENT
        except Exception:
            _is_payment = False
        pw = getattr(self, "_v2_payment_widget", None)
        if _is_payment and pw is not None:
            if mode != "excel":
                QMessageBox.information(
                    self,
                    t("export.generic.title"),
                    t("export.payment.csv_unsupported"),
                )
                return
            export_language = self._v2_pick_export_language()
            if export_language is None:
                return
            sheets = pw.export_sheets(language=export_language)
            if not sheets:
                QMessageBox.information(self, t("export.generic.title"), t("export.payment.none"))
                return
            path, _ = QFileDialog.getSaveFileName(
                self, t("export.payment.excel_title"), self.script_dir(), "Excel Files (*.xlsx)"
            )
            if not path:
                return
            from costflow.services.excel_workbook_export import export_views

            export_views(sheets, path)
            QMessageBox.information(
                self, t("export.generic.success_title"), t("export.generic.success").format(path=path)
            )
            return
        # Phase 15 — prefer the v2 grid as the export source when it's active.
        try:
            from costflow.views.grid_columns import ViewMode as _VMExp

            _is_metrics = self._v2_view_mode == _VMExp.METRICS
        except Exception:
            _is_metrics = False
        mw = getattr(self, "_v2_metrics_widget", None)
        if _is_metrics and mw is not None:
            export_language = None
            if mode == "excel":
                export_language = self._v2_pick_export_language()
                if export_language is None:
                    return
            sheets = mw.export_current_sheet(language=export_language)
            if not sheets:
                QMessageBox.information(self, t("export.generic.title"), t("export.metrics.none"))
                return
            sheet = sheets[0]
            if mode == "excel":
                path, _ = QFileDialog.getSaveFileName(
                    self, t("export.metrics.excel_title"), self.script_dir(), "Excel Files (*.xlsx)"
                )
                if not path:
                    return
                from costflow.services.excel_workbook_export import export_views

                export_views(sheets, path)
            else:
                path, _ = QFileDialog.getSaveFileName(
                    self, t("export.metrics.csv_title"), self.script_dir(), "CSV Files (*.csv)"
                )
                if not path:
                    return
                with open(path, "w", newline="", encoding="utf-8-sig") as f:
                    writer = csv.writer(f)
                    writer.writerow([c.label for c in sheet.columns])
                    for row in sheet.rows:
                        writer.writerow([cell.value for cell in row])
            QMessageBox.information(
                self, t("export.generic.success_title"), t("export.generic.success").format(path=path)
            )
            return
        # That way the user gets exactly the columns/rows/formatted text shown
        # on screen (hidden columns excluded, splits respected, "$1,234.50"
        # style formatting preserved).
        if self._v2_dyn_grid is not None:
            v2_rows = self._v2_grid_export_rows()
            if v2_rows:
                if mode == "excel":
                    export_language = self._v2_pick_export_language()
                    if export_language is None:
                        return
                    path, _ = QFileDialog.getSaveFileName(
                        self,
                        t("export.current.excel_title"),
                        self.script_dir(),
                        "Excel Files (*.xlsx)",
                    )
                    if not path:
                        return
                    # 大改造III B2b: 走带样式导出(背景/粗体/合并/折叠层级/超链接), 不再是零样式 pandas。
                    from costflow.services.excel_workbook_export import export_views

                    previous_export_language = self._v2_apply_export_ui_language(export_language)
                    try:
                        sheet = self._v2_dyn_grid.export_snapshot(
                            self._v2_current_view_label(export_language),
                            language=export_language,
                        )
                        export_views([sheet], path)
                    finally:
                        self._v2_restore_export_ui_language(previous_export_language)
                else:
                    path, _ = QFileDialog.getSaveFileName(
                        self,
                        t("export.current.csv_title"),
                        self.script_dir(),
                        "CSV Files (*.csv)",
                    )
                    if not path:
                        return
                    with open(path, "w", newline="", encoding="utf-8-sig") as f:
                        writer = csv.DictWriter(f, fieldnames=list(v2_rows[0].keys()))
                        writer.writeheader()
                        writer.writerows(v2_rows)
                QMessageBox.information(
                    self, t("export.generic.success_title"), t("export.generic.success").format(path=path)
                )
                return

        # Legacy fallback (used when v2 grid is disabled or has no rows).
        if not self.filtered_records:
            QMessageBox.information(self, t("export.generic.title"), t("export.generic.none"))
            return
        if mode == "excel":
            path, _ = QFileDialog.getSaveFileName(
                self, t("export.legacy.excel_title"), self.script_dir(), "Excel Files (*.xlsx)"
            )
            if not path:
                return
            rows = self.export_rows()
            pd.DataFrame(rows).to_excel(path, index=False)
        else:
            path, _ = QFileDialog.getSaveFileName(
                self, t("export.legacy.csv_title"), self.script_dir(), "CSV Files (*.csv)"
            )
            if not path:
                return
            rows = self.export_rows()
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                writer.writeheader()
                writer.writerows(rows)
        QMessageBox.information(
            self, t("export.generic.success_title"), t("export.generic.success").format(path=path)
        )

    def _v2_grid_export_rows(self):
        """Build dict-rows for a WYSIWYG export from the active v2 grid.

        Iterates the QAbstractTableModel using the same DisplayRole the UI
        sees, then skips:
          * hidden columns (queried from the grid's horizontalHeader)
          * hidden rows (queried via ``isRowHidden``)
        """
        grid = self._v2_dyn_grid
        if grid is None:
            return []
        model = grid.model()
        if model is None:
            return []
        if not hasattr(model, "columns"):
            return []

        cols = model.columns()
        # Hidden-column preferences are already applied by GridModel.columns().
        # Do not consult QHeaderView hidden state here: frozen columns are
        # implemented by hiding sections in the main view and showing them in
        # the frozen overlay, but they are still visible to the user.
        visible_cols = list(enumerate(cols))
        # Disambiguate duplicate Chinese labels by suffixing with column key.
        label_index = {}
        labels = []
        for _, c in visible_cols:
            base = c.label or c.key
            if base in label_index:
                label_index[base] += 1
                labels.append(f"{base} ({c.key})")
            else:
                label_index[base] = 1
                labels.append(base)

        out = []
        row_count = model.rowCount()
        from PyQt6.QtCore import Qt as _Qt

        # 条10: CSV 无合并 → 被合并覆盖的格逐格读会是空白(值只在合并左上角)。用 span_origin_map
        # 把覆盖格取成左上角的值, 与界面所见一致(Excel 导出走真合并不需要)。
        origin_map = grid.span_origin_map() if hasattr(grid, "span_origin_map") else {}
        for r in range(row_count):
            if grid.isRowHidden(r):
                continue
            row_dict = {}
            for (i, _), label in zip(visible_cols, labels, strict=False):
                rr, cc = origin_map.get((r, i), (r, i))
                val = model.data(model.index(rr, cc), _Qt.ItemDataRole.DisplayRole)
                row_dict[label] = "" if val is None else str(val)
            out.append(row_dict)
        return out

    def export_rows(self):
        rows = []
        source_records = (
            self.table_model.records if self.group_by_cost_code else self.filtered_records
        )
        for record in source_records:
            row = {}
            for key, label in self.table_model.COLUMNS:
                if key == "attachment_display":
                    if record.get("_row_type") == "cost_subtotal":
                        row[label] = record.get("attachment_display", "")
                    else:
                        row[label] = attachment_display(
                            record.get("has_attachment"), record.get("attachment_count")
                        )
                elif key == "link_action":
                    row[label] = record.get("link", "")
                elif key == "folder_action":
                    row[label] = ""
                else:
                    row[label] = record.get(key, "")
            rows.append(row)
        return rows

    def translate_selected_legacy_cells(self, table=None, fallback_index=None):
        table = table or self.table
        try:
            indexes = table.selectionModel().selectedIndexes() if table.selectionModel() else []
            if not indexes and fallback_index is not None and fallback_index.isValid():
                indexes = [fallback_index]
            indexes = sorted(
                (ix for ix in indexes if ix.isValid()),
                key=lambda ix: (ix.row(), ix.column()),
            )
            items = []
            for ix in indexes:
                label = self.table_model.column_label(ix.column())
                text = clean_text(self.table_model.data(ix, Qt.ItemDataRole.DisplayRole))
                if text:
                    items.append((ix.row() + 1, label, text))
            self.translate_cell_texts(items)
        except Exception as e:
            QMessageBox.warning(self, "翻译失败", f"读取选区失败：\n{e}")

    def translate_cell_text(self, text):
        self.translate_cell_texts([(1, "当前单元格", clean_text(text))])

    def translate_cell_texts(self, items):
        items = [
            (row, label, clean_text(text)) for row, label, text in (items or []) if clean_text(text)
        ]
        if not items:
            QMessageBox.information(self, "翻译", "所选单元格没有可翻译内容。")
            return
        if self._translation_worker is not None and self._translation_worker.isRunning():
            return
        worker = TranslationWorker(
            items, db=getattr(self, "_costflow_db", None), timeout_seconds=15, parent=self
        )
        self._translation_worker = worker
        self._translation_progress = None
        worker.finished_ok.connect(self._on_translation_finished)
        worker.failed.connect(self._on_translation_failed)
        worker.finished.connect(lambda: setattr(self, "_translation_worker", None))
        worker.start()

    def _on_translation_finished(self, translated, source_text, item_count):
        msg = QMessageBox(self)
        msg.setWindowTitle("翻译结果")
        msg.setText(translated)
        msg.setDetailedText(f"原文（{item_count} 个单元格，本地模型 Hy-MT2）：\n{source_text}")
        copy_button = msg.addButton("复制译文", QMessageBox.ButtonRole.ActionRole)
        msg.addButton("关闭", QMessageBox.ButtonRole.RejectRole)
        msg.exec()
        if msg.clickedButton() == copy_button:
            QApplication.clipboard().setText(translated)

    def _on_translation_failed(self, error):
        msg = QMessageBox(self)
        msg.setWindowTitle("翻译失败")
        msg.setIcon(QMessageBox.Icon.Warning)
        msg.setText(str(error))
        msg.setInformativeText(
            "单元格翻译走本机本地模型（Hy-MT2），无需联网或 API Key。请确认：\n"
            "① 已安装并启动 Ollama；② 已运行 ollama pull maternion/hy-mt2:1.8b。"
        )
        msg.addButton("关闭", QMessageBox.ButtonRole.RejectRole)
        msg.exec()

    def show_about(self):
        # 「软件信息」内容(中英双版)集中在 costflow.about_content; 语言跟随界面 EN/中 切换
        # (对话框模态, 按打开时的语言取词——切语言后重开即见对应语言)。版本号随 schema 走。
        from PyQt6.QtWidgets import QTextBrowser

        from costflow.about_content import about_html
        from costflow.services import i18n

        # 「当前版本」同时显示 数据结构版本(V{schema})+ 软件版本(semver __version__)。semver 随每次
        # 代码发布自动反映(不靠手改); schema 版变化时 about_content 的版本演进表须补一行(见 docs 发布清单)。
        try:
            from costflow import __version__ as _semver
            from costflow.db import SCHEMA_VERSION

            version_label = f"V{int(SCHEMA_VERSION)} · {_semver}"
        except Exception:
            try:
                from costflow import __version__ as _semver

                version_label = _semver
            except Exception:
                version_label = "V28"
        is_en = i18n.is_english()

        dialog = QDialog(self)
        dialog.setWindowTitle(i18n.t("about.title", "软件信息"))
        dialog.resize(660, 700)
        layout = QVBoxLayout(dialog)

        view = QTextBrowser(dialog)
        view.setOpenExternalLinks(False)
        view.setHtml(about_html(is_en, version_label))
        layout.addWidget(view)

        actions = QHBoxLayout()
        btn_close = QPushButton(i18n.t("about.close", "关闭"))
        actions.addStretch()
        actions.addWidget(btn_close)
        layout.addLayout(actions)

        btn_close.clicked.connect(dialog.accept)
        dialog.exec()


def _write_boot_log() -> None:
    """每次启动写一行到 %APPDATA%\\CostFlow\\boot.log: 时间+版本+sys.executable+install_dir+
    update marker 状态. 这是 app 自记录的诊断历史 — 任何更新失败都能从这查到准确证据,
    不再依赖外部 diag 工具 / 不再要 owner 告诉我"装在哪"。

    owner 2026-06-24: "你见其他软件更新的时候还需要用户告诉它软件存在哪个地址吗？" — 对的, 不该问。
    """
    try:
        import sys
        import time
        from datetime import datetime

        appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
        log_dir = os.path.join(appdata, "CostFlow")
        os.makedirs(log_dir, exist_ok=True)
        log_path = os.path.join(log_dir, "boot.log")
        from costflow import __version__ as _ver

        exe = os.path.abspath(sys.executable)
        install_dir = os.path.dirname(exe)
        frozen = bool(getattr(sys, "frozen", False))
        # 读 _internal/_baked_version.txt 看 dist 实际烤进版本(若 != __version__ 说明换码后旧 dist 残留)
        baked = "(no _baked_version.txt)"
        baked_path = os.path.join(install_dir, "_internal", "_baked_version.txt")
        if os.path.isfile(baked_path):
            try:
                with open(baked_path, encoding="utf-8", errors="replace") as fh:
                    baked = fh.read().strip()
            except Exception:  # noqa: BLE001
                baked = "(read error)"
        # update marker 状态 — 让任何故障留痕
        try:
            from costflow.services.update_apply import (
                SWAP_STATE_ALIVE,
                SWAP_STATE_DIR_REL,
                SWAP_STATE_FAILED,
                SWAP_STATE_OK,
            )

            la = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
            mdir = os.path.join(la, SWAP_STATE_DIR_REL)
            markers = []
            for name in (SWAP_STATE_OK, SWAP_STATE_FAILED, SWAP_STATE_ALIVE):
                if os.path.isfile(os.path.join(mdir, name)):
                    markers.append(name)
            marker_str = ",".join(markers) if markers else "none"
        except Exception:  # noqa: BLE001
            marker_str = "(error)"
        # ★2026-06-24 Velopack 迁移: 加 vp_status 让 boot.log 区分 Velopack vs Inno Setup 安装路径
        try:
            from costflow.services.velopack_bridge import velopack_status_str

            vp_str = velopack_status_str()
        except Exception:  # noqa: BLE001
            vp_str = "(error)"
        line = (
            f"{datetime.now().isoformat(timespec='seconds')} "
            f"ver={_ver} frozen={frozen} pid={os.getpid()} "
            f"exe={exe} install={install_dir} baked={baked} markers={marker_str} "
            f"vp={vp_str}\n"
        )
        # rotate: 超过 256KB 就截到尾 64KB 保持小文件
        try:
            if os.path.isfile(log_path) and os.path.getsize(log_path) > 256 * 1024:
                with open(log_path, "rb") as fh:
                    fh.seek(-64 * 1024, 2)
                    tail = fh.read()
                with open(log_path, "wb") as fh:
                    fh.write(b"[rotated " + str(int(time.time())).encode() + b"]\n")
                    fh.write(tail)
        except Exception:  # noqa: BLE001
            pass
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(line)
    except Exception:  # noqa: BLE001 — 自记录绝不能炸 app 启动
        pass


def _close_splash() -> None:
    """关闭 PyInstaller 启动闪屏 (pyi_splash). 永不抛 — 源码运行/无闪屏时静默跳过。

    ★2026-06-25: PyInstaller Splash 在 bootloader 阶段就显示 (进程启动最早的视觉反馈),
    盖住 Python 解释器加载 + Qt 初始化 + MainWindow 构造的全部冷启动时间, 尤其是升级后
    首次启动新文件未缓存的那几秒。app 在第一个窗口就绪时调本函数关掉它。
    """
    try:
        import pyi_splash  # 仅 PyInstaller 打包 + 配了 Splash 时存在

        pyi_splash.close()
    except Exception:  # noqa: BLE001 — 源码运行 import 失败 / 闪屏已关, 都无所谓
        pass


def main():
    # ★2026-06-25 Velopack hook 处理: Velopack 装/升级后会用 --veloapp-install <ver> /
    # --veloapp-updated <ver> / --veloapp-obsoleted <ver> / --veloapp-firstrun 启动一次 app
    # 让 app 跑 health check, Velopack 等它退. CostFlow GUI 启动后不会自动退, hook 30 秒
    # 超时 → "安装部分成功" 误警告. 看到这些参数立刻退出, 让 hook 秒收到 0 退码.
    # 详见 https://docs.velopack.io/integrating/hooks
    for arg in sys.argv[1:]:
        if arg.startswith("--veloapp-"):
            _close_splash()  # hook 进程也会触发 bootloader 闪屏, 立刻关掉免残留
            _write_boot_log()  # 仍记录这次 hook 启动 (含 vp_hook=install/updated/...)
            sys.exit(0)
    # ★boot.log 自记录(2026-06-24 owner 反馈"正经软件不会问用户装哪") — 每次启动留痕,
    # 任何更新失败都能从 %APPDATA%\CostFlow\boot.log 查到准确历史。
    _write_boot_log()
    try:
        from costflow.services.error_guard import (
            build_safe_application_class,
            install_crash_forensics,
            install_global_exception_guard,
        )

        install_global_exception_guard(logs_dir())
        # ★闪退取证(2026-06-28): faulthandler + Qt 消息钩子 → crash.log。捕获
        # sys.excepthook 接不住的 C++ 级致命崩溃(Qt6Core.dll 0xc0000409), 让下次"突然关闭"留栈。
        install_crash_forensics(logs_dir())
        QApplicationClass = build_safe_application_class(QApplication)
    except Exception:
        QApplicationClass = QApplication
    app = QApplicationClass(sys.argv)
    app.setStyle("Fusion")
    # ★单实例锁(2026-06-23 事故根治): 软件启动偶尔慢一下(如版本升级后一次性重拆), 用户看着像
    # 卡死就反复双击图标 → 每点一下就多开一个进程, 全都对同一个 SQLite 库同时同步+重拆, 抢同一把
    # 写锁、撑爆 WAL、互相让缓存失效, 整机卡几分钟(owner 实测 6 分钟内开了 3 个实例打架)。这道闸
    # 让第 2 个及以后的启动发现已有活实例后直接退出, 只提示一句, 绝不加入混战。纯前置门, 不碰
    # 任何数据/同步/计算。详见 services/single_instance.py。设 COSTFLOW_ALLOW_MULTI_INSTANCE=1 可绕过。
    try:
        from costflow.services.single_instance import (
            SingleInstanceGuard,
            activate_existing_window,
        )

        _si_guard = SingleInstanceGuard("CostFlow")
        if not _si_guard.try_acquire():
            # 像微信/Chrome: 直接把已开着的窗口拉到前台(最小化则还原), 不弹框、不再多开。
            # 万一定位不到老窗口(极端情况)再回退到提示框, 至少告诉用户它已在运行。
            if not activate_existing_window(_si_guard.holder_pid()):
                from PyQt6.QtWidgets import QMessageBox

                QMessageBox.information(
                    None,
                    "CostFlow",
                    "CostFlow 已经在运行。\n请使用任务栏里已打开的窗口，不要重复打开。",
                )
            return
        # 挂到 app 上, 锁随进程存活, 进程退出/对象析构时自动释放。
        app._costflow_single_instance = _si_guard
    except Exception as e:  # noqa: BLE001 - guard must never block legit startup
        print(f"single-instance guard warning: {e}")
    # 全量 app i18n: 安装全局界面英译挂钩(QMessageBox/标题/标签/按钮/动作/工具提示经 i18n.label()
    # 反查英文)。零风险——中文界面或未登记串原样返回, 仅英文界面命中已登记中文才换英文。必须在
    # 建任何窗口前装好, 让后续一切控件文本落地都过这层。详见 services/uitext.py。
    try:
        from costflow.services.uitext import install_global_ui_translation

        install_global_ui_translation()
    except Exception as e:  # noqa: BLE001
        print(f"global ui i18n hook warning: {e}")
    # Phase6 字体整体设计(owner): 全局企业级字体(Segoe UI Variable + 雅黑回退), 让原生
    # 菜单/对话框/表头也统一(不只 QSS 命中的控件)。
    try:
        from costflow.views.shell import theme as _shell_theme

        _shell_theme.apply_global_font(app)
    except Exception as e:
        print(f"global font warning: {e}")
    window = MainWindow()
    # ★2026-06-25 关闭启动闪屏(owner 报障"升级后空白几秒像没重启"): 主窗口已构造完(最重的
    # import + UI 都就绪), 登录界面/主界面马上显示, 此刻关掉 PyInstaller 闪屏无缝衔接。闪屏盖住了
    # 进程启动→窗口就绪之间的所有空白(尤其升级后首次启动新文件未缓存的那几秒)。
    _close_splash()
    # Phase 1 登录: open the DB and run the login gate BEFORE showing the window.
    # No-op offline / when the server is unconfigured / under pytest — see
    # run_login_gate; a remembered user is auto-admitted, otherwise the modal
    # gate is shown and 取消/退出 ends the program without showing the window.
    try:
        window.ensure_db_only()
        from costflow.views.cloud_login_dialog import run_login_gate

        if not run_login_gate(window):
            return
    except Exception as e:
        print(f"login gate warning: {e}")
    window.show()
    # Deferred startup work — scheduled only now (post-login, post-show) so it never
    # runs inside the login gate's modal loop (see MainWindow.__init__).
    QTimer.singleShot(0, window.ensure_costflow)
    QTimer.singleShot(0, window.ask_initial_lark_refresh)
    QTimer.singleShot(0, window._v2_start_presence)  # Phase 3 在线心跳
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
