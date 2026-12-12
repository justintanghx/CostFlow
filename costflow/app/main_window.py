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
from datetime import datetime
from functools import cached_property

import pandas as pd
from PyQt6.QtCore import QPoint, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QAction,
    QIcon,
    QKeySequence,
    QShortcut,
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
    AuthorityAccessMixin,
    CloudAuthorityMixin,
    DownloadMixin,
    EditingMixin,
    FilteringMixin,
    GridInteractionMixin,
    GridMixin,
    NavigationMixin,
    PersistenceMixin,
    ProjectMappingMixin,
    ProjectResolutionMixin,
    RefreshMixin,
    SourceDataMixin,
    WorkbookMixin,
)
from costflow.constants import (
    LARK_STATUSES,
    SAVE_MODE_COST_CODE,
    SAVE_MODE_DIRECT,
    SAVE_MODE_FLAT,
    SAVE_MODE_SUPPLIER,
)
from costflow.paths import (
    asset_path,
    input_path,
    logs_dir,
    resolve_script_dir,
    scope_path,
)
from costflow.services.error_guard import (
    safe_error_message as _ui_error_message,
)
from costflow.services.grid_amounts import (
    parse_amount_decimal,
    selected_business_amount_decimals,
)
from costflow.services.i18n import t as _ui_t
from costflow.services.i18n import t_for_language as _ui_t_for_language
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

HEADER_FILTER_BLANK_TOKEN = "__cf_header_blank__"

# ==========================================
# 第二阶段：后台下载引擎 (Playwright 守护线程)
# ==========================================

# ==========================================
# 第三阶段：桌面交互界面 (PyQt6)
# ==========================================


class MainWindow(
    AuthorityAccessMixin,
    ProjectMappingMixin,
    CloudAuthorityMixin,
    ProjectResolutionMixin,
    PersistenceMixin,
    EditingMixin,
    FilteringMixin,
    GridInteractionMixin,
    GridMixin,
    AnalysisMixin,
    WorkbookMixin,
    RefreshMixin,
    SourceDataMixin,
    DownloadMixin,
    NavigationMixin,
    QMainWindow,
):
    NO_DOOR_VALUE = "__NO_DOOR__"
    _v2_session_loss_signal = pyqtSignal()
    _v2_session_boundary_signal = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        if QApplication.platformName() == "windows":
            # This unowned, nonmodal raster window uses normal desktop controls.
            # Qt's Windows backend otherwise enumerates graphics adapters for a
            # first top-level OpenGL window even when all content is QWidget.
            flag = Qt.WindowType
            self.setWindowFlags(
                flag.Dialog | flag.WindowTitleHint | flag.WindowSystemMenuHint
                | flag.WindowMinimizeButtonHint | flag.WindowMaximizeButtonHint
                | flag.WindowCloseButtonHint
            )
        self._v2_session_loss_signal.connect(
            self._v2_flush_presence_warning,
            Qt.ConnectionType.QueuedConnection,
        )
        self._v2_session_boundary_signal.connect(
            self._v2_on_cloud_session_boundary,
            Qt.ConnectionType.QueuedConnection,
        )
        # 产品名(与「软件信息」about_content.APP_NAME 一致); 旧名「Lark&Ramp数据中心」已退役。
        self._v2_readonly_chrome_state = "normal"
        self._v2_readonly_reason_params: dict[str, str] = {}
        self.setWindowTitle(_ui_t("app.window_title"))
        self.resize(1600, 900)
        self.setMinimumSize(980, 620)
        self.save_dir = ""
        self.excel_path = ""
        self.all_records = []
        self.filtered_records = []
        # 弹窗内批量编辑期间累积刷新, 全部相关弹窗关闭后一次性刷新。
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
        # 2.2.2 authoritative runtime is attached only after session-ready.  Until
        # then every business view remains empty/read-only; controllers never
        # infer a local fallback from this placeholder.
        self._v2_cloud_runtime = None
        self._costflow_sync_driver = (
            None  # SyncDriverService (Phase 4 M4.4), built in ensure_costflow
        )
        self._costflow_update_checker = (
            None  # UpdateCheckService (硬化 A4), built in ensure_costflow
        )
        # 硬化 A4: 非空字符串 = 因软件版本过旧进入只读(只能看不能改); None = 正常可编辑。
        self._costflow_readonly_reason = None
        self._costflow_session_readonly_reason = None
        self._v2_pending_session_loss = None
        self._costflow_update_notified = False  # 「发现新版」只提醒一次
        # Phase 1 登录: 全应用「当前操作者」单一真相源(默认 local=离线超管, 兼容测试/单机/离线)
        self.session = SessionContext()
        self._costflow_cost_codes = None
        self._costflow_projects = None
        self._costflow_vendors = None
        self._business_api_master_index_source = "local_db"
        self._business_api_master_index_snapshot_versions = {}
        self._business_api_flow_projection_state = "idle"
        self._business_api_flow_projection_result = None
        self._business_api_flow_projection_read_only = True
        self._business_api_flow_projection_error = ""
        self._business_api_flow_projection_worker = None
        self._business_api_flow_projection_guard = None
        self._business_api_analysis_projection_state = "idle"
        self._business_api_analysis_projection_result = None
        self._business_api_analysis_projection_view_key = ""
        self._business_api_analysis_projection_read_only = True
        self._business_api_analysis_projection_error = ""
        self._business_api_analysis_projection_worker = None
        self._business_api_analysis_projection_guard = None
        self._business_api_analysis_projection_workers = []
        self._costflow_split_engine = None
        # Batch A v2 grid state.
        self._costflow_records = []  # List[Record] from costflow.loader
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
        self._data_source_import_active = False
        self._data_source_import_progress = None  # retained for old-session cleanup only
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

    def _v2_enqueue_sync(
        self, entity_type: str, entity_key, payload: dict, *, action: str = "upsert"
    ) -> None:
        """Retired compatibility seam; 2.2.2 never creates a local sync item."""
        del entity_type, entity_key, payload, action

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
                (getattr(self, "_v2_change_password_action", None), _ui_t("ui.chrome.change_password")),
                (getattr(self, "_v2_user_mgmt_action", None), _ui_t("ui.chrome.user_management")),
                (getattr(self, "_v2_online_action", None), _ui_t("ui.chrome.online_users")),
                (getattr(self, "_v2_ai_settings_action", None), _ui_t("ui.chrome.ai_settings_c452b744")),
                (getattr(self, "_v2_changelog_action", None), _ui_t("ui.chrome.change_log")),
                (getattr(self, "_v2_admin_log_action", None), _ui_t("ui.chrome.admin_logs")),
                (getattr(self, "_v2_logout_action", None), _ui_t("ui.chrome.logout")),
            )
            for act, text in static_actions:
                if act is not None:
                    act.setText(text)
            client = getattr(self, "_costflow_cloud", None)
            password_action = getattr(self, "_v2_change_password_action", None)
            if password_action is not None:
                password_action.setVisible(not bool(getattr(client, "is_lark_session", False)))
        except Exception:
            pass
        # 用户管理 / 在线用户 只给管理员看(local 兜底也是 super_admin)。
        try:
            is_admin = self._v2_is_admin_user()
            for name in (
                "_v2_user_mgmt_action",
                "_v2_online_action",
                "_v2_ai_settings_action",
                "_v2_admin_log_action",
                "_v2_cloud_jobs_action",
            ):
                act = getattr(self, name, None)
                if act is not None:
                    act.setVisible(is_admin)
        except Exception:
            pass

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
                _ui_error_message('dlg.cloud_jobs.open_failed', e, context='main_window._v2_show_cloud_jobs'),
            )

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
            from costflow.services.business_api_read_models import business_api_read_models_enabled

            if business_api_read_models_enabled(db):
                return ""
        except Exception:
            pass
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

    def _v2_on_update_check(self, info) -> None:
        """硬化 A4: 后台更新检查结果回 UI 线程。版本过旧 → 切只读 + 提示; 有新版 → 提醒一次。"""
        try:
            supported = getattr(info, "supported", True)
            latest = getattr(info, "latest_version", "") or ""
            current = getattr(info, "current_version", "") or ""
            available = getattr(info, "available", False)
            grace_expired = getattr(info, "offline_grace_expired", False)
        except Exception:
            return
        # ★离线宽限期已过(owner 2026-06-23: 7天): 强制只读 + 弹窗带「重试」按钮。这种情况通常是
        # 网长期不通(出差/网断), 拿不到最新版信息也判不出受不受支持 → 退回只读, 等用户联网再放开。
        # 对抗 review H3: 加 Retry 按钮(原来只 OK), 让用户接入网后无需重启即可解锁。
        if grace_expired:
            from PyQt6.QtWidgets import QMessageBox

            self._v2_readonly_chrome_state = "offline"
            self._v2_readonly_reason_params = {}
            self._v2_render_readonly_chrome()
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle(_ui_t("ui.update.network_required.title"))
            box.setText(
                _ui_t("ui.update.offline_expired_readonly.message")
            )
            btn_retry = box.addButton(_ui_t('common.retry'), QMessageBox.ButtonRole.AcceptRole)
            box.addButton(_ui_t('common.acknowledge'), QMessageBox.ButtonRole.RejectRole)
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
        self._v2_readonly_chrome_state = "normal"
        self._v2_readonly_reason_params = {}
        self._v2_render_readonly_chrome()
        if available and not self._costflow_update_notified:
            self._costflow_update_notified = True
            notes = getattr(info, "notes", "") or ""
            extra = (
                _ui_t("update.available.notes_section").format(notes=notes)
                if notes
                else ""
            )
            reply = QMessageBox.question(
                self,
                _ui_t("ui.update.available.title"),
                _ui_t("update.available.prompt").format(
                    latest=latest,
                    current=current,
                    notes_section=extra,
                ),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self._v2_start_update_download(info)

    def _v2_on_update_check_failed(self, msg: str) -> None:
        """更新检查失败(读不到清单/离线/没配地址)→ 安静降级, 绝不锁只读、不打扰。"""
        print(f"update check skipped: {msg}")

    def _v2_enter_readonly_old_version(self, current: str, floor: str) -> None:
        """兜底: 进入只读模式(可看不可改)。用于「强制更新」但更新不可行时, 绝不把人锁死在数据外。"""
        self._v2_readonly_chrome_state = "version"
        self._v2_readonly_reason_params = {"current": str(current), "floor": str(floor)}
        self._v2_render_readonly_chrome()

    def _v2_render_readonly_chrome(self) -> None:
        """Render the structured read-only state in the active UI language."""
        state = str(getattr(self, "_v2_readonly_chrome_state", "normal") or "normal")
        params = dict(getattr(self, "_v2_readonly_reason_params", {}) or {})
        if state == "offline":
            title_key = "app.window_title.readonly_offline"
            reason_key = "update.readonly.offline_reason"
        elif state == "version":
            title_key = "app.window_title.readonly_version"
            reason_key = "update.readonly.version_reason"
        else:
            self._costflow_readonly_reason = None
            self.setWindowTitle(_ui_t("app.window_title"))
            return
        self._costflow_readonly_reason = _ui_t(reason_key).format(**params)
        self.setWindowTitle(_ui_t(title_key))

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
                _ui_t("ui.chrome.software_version_outdated"),
                _ui_t("ui.update.package_unavailable_readonly.message").format(current=current, floor=floor),
            )
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(_ui_t("ui.update.required.title"))
        box.setText(
            _ui_t("ui.update.required.prompt").format(current=current, latest=latest)
        )
        btn_update = box.addButton(_ui_t('update.action.update_now'), QMessageBox.ButtonRole.AcceptRole)
        btn_exit = box.addButton(_ui_t('update.action.exit'), QMessageBox.ButtonRole.RejectRole)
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

    def _v2_stop_worker_for_update_apply(
        self,
        worker,
        label: str,
        *,
        wait_ms: int = 1500,
    ) -> bool:
        if worker is None:
            return True
        try:
            # A deleted Qt wrapper can raise during method lookup, not only calls.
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
            is_running = getattr(worker, "isRunning", None)
            should_wait = True
            if callable(is_running):
                should_wait = bool(is_running())
            wait = getattr(worker, "wait", None)
            if should_wait and callable(wait):
                wait(int(wait_ms))
            if callable(is_running) and is_running():
                self._v2_log_update_apply_shutdown(f"update_shutdown {label}_still_running")
                return False
            self._v2_log_update_apply_shutdown(f"update_shutdown {label}_stopped")
            return True
        except Exception as e:  # noqa: BLE001
            if (
                isinstance(e, RuntimeError)
                and "wrapped c/c++ object" in str(e).casefold()
                and "has been deleted" in str(e).casefold()
            ):
                self._v2_log_update_apply_shutdown(
                    f"update_shutdown {label}_already_deleted"
                )
                return True
            self._v2_log_update_apply_shutdown(f"update_shutdown {label}.wait_failed {type(e).__name__}: {e}")
            return False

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
            "_v2_ai_cost_worker",
            "_v2_ai_cost_batch_worker",
            "_v2_grid_build_worker",
            "_v2_footer_warm_worker",
            "_resource_retirement_worker",
            "_business_api_source_read_worker",
            "_business_api_flow_projection_worker",
            "_business_api_analysis_projection_worker",
            "_v2_cloud_change_worker",
            "_v2_permission_snapshot_worker",
            "_v2_project_mapping_read_worker",
            "_v2_project_mapping_mutation_worker",
        ):
            self._v2_stop_worker_for_update_apply(getattr(self, attr_name, None), attr_name)
        current_analysis_worker = getattr(
            self, "_business_api_analysis_projection_worker", None
        )
        for index, analysis_worker in enumerate(
            list(getattr(self, "_business_api_analysis_projection_workers", ()) or ())
        ):
            if analysis_worker is current_analysis_worker:
                continue
            self._v2_stop_worker_for_update_apply(
                analysis_worker,
                f"_business_api_analysis_projection_workers[{index}]",
            )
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

    def _v2_stop_running_qthreads_for_close(self, *, wait_ms: int = 3000) -> bool:
        permission_workers_stopped = True
        try:
            from costflow.views.user_management_dialog import (
                drain_detached_permission_workers,
            )

            if not self.__dict__.get("_v2_view_owner"):
                permission_workers_stopped = drain_detached_permission_workers(
                    wait_ms=wait_ms
                )
            if not permission_workers_stopped:
                self._v2_log_update_apply_shutdown(
                    "permission worker shutdown timed out"
                )
        except Exception as exc:  # noqa: BLE001 - close path is best-effort
            permission_workers_stopped = False
            self._v2_log_update_apply_shutdown(
                "permission worker shutdown failed "
                f"{type(exc).__name__}: {exc}"
            )
        cloud_workers = list(
            getattr(self, "_v2_close_pending_workers", ()) or ()
        )
        # Parent ownership is authoritative too: previews can hold a QThread
        # without registering it in the main cloud-worker list.
        from PyQt6.QtCore import QThread

        find_children = getattr(self, "findChildren", None)
        if callable(find_children):
            cloud_workers.extend(find_children(QThread))
        if not self.__dict__.get("_v2_view_owner"):
            from costflow.views.cloud_login_dialog import pending_login_workers

            cloud_workers.extend(pending_login_workers())
        cloud_workers.extend(list(getattr(self, "_v2_cloud_workers", ()) or ()))
        cloud_workers.extend(
            worker
            for worker in (
                self.__dict__.get("_v2_permission_snapshot_worker"),
                self.__dict__.get("_v2_project_mapping_read_worker"),
                self.__dict__.get("_v2_project_mapping_mutation_worker"),
                *(
                    self.__dict__.get("_v2_scoped_bundle_workers") or {}
                ).values(),
            )
            if worker is not None
        )
        try:
            self._v2_on_cloud_session_lost("Window closed")
        except Exception:
            pass
        for attr_name in (
            "worker",
            "excel_worker",
            "lark_refresh_worker",
            "ramp_refresh_worker",
            "recalculate_worker",
            "_costflow_load_worker",
            "_v2_ai_cost_worker",
            "_v2_ai_cost_batch_worker",
            "_v2_grid_build_worker",
            "_v2_footer_warm_worker",
            "_split_precompute_worker",
            "_manual_source_import_worker",
            "_v2_business_import_worker",
            "_v2_edit_history_worker",
            "_v2_financial_ledger_worker",
            "_resource_retirement_worker",
            "_business_api_source_read_worker",
            "_business_api_flow_projection_worker",
            "_business_api_analysis_projection_worker",
        ):
            worker = getattr(self, attr_name, None)
            if worker is not None:
                cloud_workers.append(worker)
        current_analysis_worker = getattr(
            self, "_business_api_analysis_projection_worker", None
        )
        cloud_workers.extend(
            analysis_worker
            for analysis_worker in list(
                getattr(
                    self,
                    "_business_api_analysis_projection_workers",
                    (),
                )
                or ()
            )
            if analysis_worker is not current_analysis_worker
        )
        cloud_workers.extend(
            source_worker
            for source_worker in (
                getattr(self, "source_refresh_workers", None) or {}
            ).values()
        )
        self.source_refresh_workers = {}

        pending_workers = []
        seen_cloud_workers: set[int] = set()
        for index, cloud_worker in enumerate(cloud_workers):
            identity = id(cloud_worker)
            if identity in seen_cloud_workers:
                continue
            seen_cloud_workers.add(identity)
            if not self._v2_stop_worker_for_update_apply(
                cloud_worker,
                f"close._v2_cloud_workers[{index}]",
                wait_ms=wait_ms,
            ):
                pending_workers.append(cloud_worker)
        self._v2_close_pending_workers = tuple(pending_workers)
        return permission_workers_stopped and not pending_workers

    def _v2_schedule_close_after_workers_stop(self) -> None:
        if bool(getattr(self, "_v2_close_retry_scheduled", False)):
            return
        self._v2_close_retry_scheduled = True
        if not self.__dict__.get("_v2_view_owner"):
            self.show()
            self.lbl_table_hint.setText(_ui_t("app.closing_pending_work"))
            self.statusBar().showMessage(_ui_t("app.closing_pending_work"))
        QTimer.singleShot(250, self._v2_retry_close_after_workers_stop)

    def _v2_retry_close_after_workers_stop(self) -> None:
        self._v2_close_retry_scheduled = False
        # The first close attempt may fail transiently. Retry the transport before
        # polling workers so an HTTP call blocked inside one of them can wake up
        # and reach its own terminal without force-terminating the thread.
        self._v2_close_cloud_runtime_transport()
        workers_stopped = self._v2_stop_running_qthreads_for_close(wait_ms=0)
        if workers_stopped:
            self.close()
            return
        self._v2_schedule_close_after_workers_stop()

    def _v2_close_cloud_runtime_transport(self) -> None:
        """Close the final cloud transport once so blocked HTTP workers wake up."""

        if bool(getattr(self, "_v2_cloud_transport_closed_for_exit", False)):
            return
        runtime = self.__dict__.get("_v2_cloud_runtime")
        close = getattr(runtime, "close", None)
        if not callable(close):
            self._v2_cloud_transport_closed_for_exit = True
            return
        try:
            close()
        except Exception as exc:  # noqa: BLE001 - final shutdown is best-effort
            self._v2_log_update_apply_shutdown(
                f"close cloud_transport_failed {type(exc).__name__}"
            )
            return
        self._v2_cloud_transport_closed_for_exit = True

    def _v2_start_forced_update(self, info) -> None:
        """模态下载+换码(强制更新路径)。成功→推同步+退出让助手换码重启; 失败→退回只读(兜底)。"""
        from PyQt6.QtWidgets import QMessageBox, QProgressDialog

        from costflow.services.update_checker import UpdateDownloadWorker

        current = getattr(info, "current_version", "") or ""
        floor = getattr(info, "min_supported_version", "") or ""
        dlg = QProgressDialog(_ui_t("ui.update.download.in_progress"), None, 0, 100, self)  # 无取消按钮: 强制
        dlg.setWindowTitle(_ui_t("ui.update.required.title"))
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
                dlg.setLabelText(_ui_t("ui.update.download.progress_mb").format(downloaded_mb=done // (1 << 20), total_mb=total // (1 << 20)))
            else:
                dlg.setMaximum(0)

        def on_finished(payload: str) -> None:
            # ★2026-06-25 升级"全程可见"根治(强制更新路径): 同 manual 路径 — 复用下载进度框 dlg,
            # 改文案"正在安装更新…"+不确定转圈, 一直显示到 os._exit; 退出瞬间 Velopack apply 窗
            # (--waitPid 已让它先画好)接管换码。失败退回只读(绝不锁死)。
            import os

            from costflow.services.velopack_bridge import log_update_phase

            dlg.setLabelText(_ui_t("ui.update.install.in_progress"))
            dlg.setRange(0, 0)  # 不确定模式: 持续转圈
            QApplication.processEvents()  # 让新文案立刻刷出来
            log_update_phase("on_finished installing_shown (forced)")
            from costflow.views.close_confirmation import UnsavedUpdateExitGuard

            exit_guard = UnsavedUpdateExitGuard(self)
            if not exit_guard.confirm():
                dlg.close()
                self._v2_enter_readonly_old_version(current, floor)
                return
            self._v2_prepare_for_update_apply("forced")
            log_update_phase("on_finished sync_done (forced)")
            if not exit_guard.confirm():
                dlg.close()
                self._v2_enter_readonly_old_version(current, floor)
                return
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
                    _ui_t("ui.chrome.update_failed"),
                    _ui_error_message('ui.update.helper_launch_failed_readonly.message', e, context='main_window.on_finished'),
                )
                return

            # 固定 dwell: 下载框继续举着"正在安装更新…"几秒盖住 Velopack 进度窗启动, 再硬退出。
            def _do_exit() -> None:
                if not exit_guard.confirm():
                    dlg.close()
                    self._v2_enter_readonly_old_version(current, floor)
                    return
                log_update_phase("on_finished os_exit (forced)")
                os._exit(0)  # 秒死本进程 → Update.exe 换码并重启到新版

            QTimer.singleShot(3500, _do_exit)

        def on_failed(failure: object) -> None:
            # ★兜底: 更新失败 → 退回只读(绝不锁死)。
            from costflow.services.update_apply import update_failure_message

            dlg.close()
            self._v2_enter_readonly_old_version(current, floor)
            QMessageBox.warning(
                self,
                _ui_t("ui.chrome.update_failed"),
                _ui_t("ui.update.failed_readonly.message").format(
                    reason=update_failure_message(failure)
                ),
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
                _ui_t("ui.update.automatic.title"),
                _ui_t("ui.update.packaged_only.message"),
            )
            return
        from costflow.services.update_checker import UpdateDownloadWorker

        dlg = QProgressDialog(_ui_t("ui.update.download.in_progress"), _ui_t("common.cancel"), 0, 100, self)
        dlg.setWindowTitle(_ui_t("ui.update.software.title"))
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
                dlg.setLabelText(_ui_t("ui.update.download.progress_mb").format(downloaded_mb=done // (1 << 20), total_mb=total // (1 << 20)))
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
            dlg.setLabelText(_ui_t("ui.update.install.in_progress"))
            dlg.setRange(0, 0)  # 不确定模式: 持续转圈, 不卡进度
            QApplication.processEvents()  # 让新文案立刻刷出来
            log_update_phase("on_finished installing_shown (manual)")
            from costflow.views.close_confirmation import UnsavedUpdateExitGuard

            exit_guard = UnsavedUpdateExitGuard(self)
            if not exit_guard.confirm():
                dlg.close()
                return
            self._v2_prepare_for_update_apply("manual")
            log_update_phase("on_finished sync_done (manual)")
            if not exit_guard.confirm():
                dlg.close()
                return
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
                QMessageBox.warning(self, _ui_t("ui.update.failed.title"), _ui_error_message('ui.update.helper_launch_failed.message', e, context='main_window.on_finished'))
                return

            # 固定 dwell: 下载框继续举着"正在安装更新…"几秒, 盖住 Velopack 进度窗启动+画窗,
            # 然后硬退出。退出瞬间 --waitPid 满足 → Velopack 窗已在屏并接管换码 → 零空窗。
            def _do_exit() -> None:
                if not exit_guard.confirm():
                    dlg.close()
                    return
                log_update_phase("on_finished os_exit (manual)")
                os._exit(0)  # 秒死本进程 → Update.exe 换码并重启到新版

            QTimer.singleShot(3500, _do_exit)

        def on_failed(failure: object) -> None:
            from costflow.services.update_apply import update_failure_message

            dlg.close()
            QMessageBox.warning(
                self,
                _ui_t("ui.update.failed.title"),
                _ui_t("ui.update.failed.message").format(
                    reason=update_failure_message(failure)
                ),
            )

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
                    self, _ui_t("ui.update.check.title"), _ui_t("ui.update.feed_not_configured.message")
                )
                return
            from PyQt6.QtWidgets import QInputDialog

            text, ok = QInputDialog.getText(
                self,
                _ui_t("ui.update.check.title"),
                _ui_t("ui.update.feed_url.prompt"),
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
                else QMessageBox.information(self, _ui_t("ui.update.check.title"), _ui_t("ui.update.already_latest.message"))
            )
        )
        svc.checkFailed.connect(
            lambda m: QMessageBox.information(self, _ui_t("ui.update.check.title"), _ui_t("ui.update.read_failed.message").format(reason=m))
        )
        self._costflow_manual_update_checker = svc  # 保活
        svc.check_async()

    def _v2_user_management(self) -> None:

        client = getattr(self, "_costflow_cloud", None)
        if client is None or not client.is_configured:
            QMessageBox.information(self, _ui_t("dlg.user_mgmt.title"), _ui_t("ui.chrome.server_not_connected_user_management_unavailable"))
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

        if not load_gateway_url(self._costflow_db):
            QMessageBox.information(
                self,
                _ui_t("ui.chrome.ai_settings"),
                _ui_t("ui.chrome.the_ai_gateway_url_is_not_configured_configure_it_in_settings_first"),
            )
            return
        cloud = getattr(self, "_costflow_cloud", None)
        token_provider = (lambda: cloud._access_token()) if cloud is not None else None
        client = build_gateway_client(self._costflow_db, token_provider)
        from costflow.views.ai_gateway_admin_dialog import AiGatewayAdminDialog

        AiGatewayAdminDialog(client, parent=self).exec()

    def _v2_online_sessions(self) -> None:

        client = getattr(self, "_costflow_cloud", None)
        if client is None or not client.is_configured:
            QMessageBox.information(self, _ui_t("dlg.online_sessions.title"), _ui_t("ui.chrome.server_not_connected_unable_to_view_online_users"))
            return
        from costflow.views.online_sessions_dialog import OnlineSessionsDialog

        OnlineSessionsDialog(client, parent=self).exec()

    def _v2_change_password(self) -> None:

        client = getattr(self, "_costflow_cloud", None)
        if client is None or not client.is_logged_in:
            QMessageBox.information(self, _ui_t("dlg.account.change_password.title"), _ui_t("ui.chrome.please_log_in_before_changing_your_password"))
            return
        if bool(getattr(client, "is_lark_session", False)):
            return
        from costflow.views.account_dialogs import ChangePasswordDialog

        ChangePasswordDialog(client, parent=self).exec()

    def _v2_logout(self) -> None:

        if (
            QMessageBox.question(
                self,
                _ui_t("ui.chrome.logout"),
                _ui_t("ui.chrome.you_will_need_to_log_in_again_to_continue_using_the_app_confirm_logout"),
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        self._v2_on_cloud_session_lost("session_closed")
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
        # while logged out. The gate is fail-closed: an active configured cloud
        # session is required before the normal window can be restored.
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





    def closeEvent(self, event):
        # Production asks explicitly before exit. The default pytest fixture close stays
        # non-blocking; the close-entry regression opts back into this branch.
        if not bool(getattr(self, "_v2_close_confirmation_granted", False)) and not os.environ.get(
            "PYTEST_CURRENT_TEST"
        ):
            try:
                from costflow.views.close_confirmation import confirm_application_close

                should_close = confirm_application_close(self)
            except Exception:
                should_close = True
            if not should_close:
                event.ignore()
                return
        self._v2_close_confirmation_granted = True
        self._v2_close_requested = True
        if not self._v2_close_independent_views():
            self._v2_schedule_close_after_workers_stop()
            event.ignore()
            return
        if bool(getattr(self, "_v2_close_retry_scheduled", False)):
            event.ignore()
            return
        try:
            self._v2_stop_presence(
                wait_for_server=False
            )  # mark this session offline without blocking the Qt UI thread
        except Exception:
            pass
        # Stop the compatibility sync driver before local runtime cleanup. Cloud-authority
        # mode never promises a local retry or flushes local pending business writes here.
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
        except Exception:
            pass
        # ★对抗审查(2026-06-23): 关机前请运行中的重拆 worker 中止并有界等待, 避免 QThread 在运行中
        # 随进程销毁(Qt 告警)+ 让出它持有的库连接, 好让下面 WAL TRUNCATE 更可能成功。重拆是派生缓存,
        # 中断只留半成品(版本号未记 → 下次启动按指纹失配自动重拆自愈), 不丢任何源数据。
        try:
            workers_stopped = self._v2_stop_running_qthreads_for_close(wait_ms=0)
            self._v2_close_cloud_runtime_transport()
            if not workers_stopped:
                self._v2_schedule_close_after_workers_stop()
                event.ignore()
                return
        except Exception:
            self._v2_schedule_close_after_workers_stop()
            event.ignore()
            return
        # ★WAL 维护(2026-06-23 事故根治): 关机前把预写日志(WAL)落盘并截断, 回收长期使用 + 偶发并发写
        # 堆积出的 -wal 文件(本机实测见过 206MB)。best-effort: 同步守护线程/后台 worker 若仍持读连接,
        # TRUNCATE 会因 SQLITE_BUSY 退化为不截断(不报错、不丢数据, 只是这次没缩成最小, 下次关机再试)。
        try:
            db = getattr(self, "_costflow_db", None)
            if db is not None and not self.__dict__.get("_v2_view_owner"):
                db.checkpoint(truncate=True)
        except Exception:
            pass
        super().closeEvent(event)

    def script_dir(self):
        return resolve_script_dir()

    def _v2_attach_center_page(self, name, page):
        stack = self._v2_center_stack
        slot = self._v2_center_page_slots[name]
        selected = stack.currentWidget() is slot
        stack.insertWidget(stack.indexOf(slot), page)
        stack.removeWidget(slot)
        slot.deleteLater()
        del self._v2_center_page_slots[name]
        if selected:
            stack.setCurrentWidget(page)

    @cached_property
    def _v2_payment_widget(self):
        try:
            from costflow.views.payment_widget import PaymentViewWidget

            page = PaymentViewWidget(self)
            # 时间粒度切换 → 按新粒度重新聚合付款时间轴。
            page.granularity_changed.connect(
                self._v2_on_payment_granularity_changed
            )
            self._v2_attach_center_page("payment_widget", page)
            return page
        except Exception as e:
            print(f"payment view init warning: {e}")
            return None

    @cached_property
    def _v2_metrics_widget(self):
        try:
            from costflow.views.metrics_widget import MetricsViewWidget

            page = MetricsViewWidget(self)
            page.edited.connect(self._v2_on_metrics_edited)
            # 条 5: 指标合同单方右键「打开该合同涉及流程」→ 复用 _v2_show_contract_processes。
            page.contractProcessesRequested.connect(
                self._v2_show_contract_processes
            )
            # #16: 指标分析冻结状态变化(切子标签/冻结/取消)→ 刷新工具条「冻结」按钮文案。
            page.freezeStateChanged.connect(
                lambda: self._v2_update_freeze_status(0)
            )
            page.contractFilterChanged.connect(
                lambda: self._v2_load_metrics_view()
            )
            self._v2_attach_center_page("metrics_widget", page)
            return page
        except Exception as e:
            print(f"metrics view init warning: {e}")
            return None

    @cached_property
    def _v2_cost_report_widget(self):
        try:
            from costflow.views.cost_report_widget import CostReportWidget

            page = CostReportWidget(self)
            page.snapshot_requested.connect(
                self._v2_on_cost_report_capture
            )
            page.snapshot_selected.connect(
                self._v2_on_cost_report_snapshot_selected
            )
            page.snapshot_delete_requested.connect(
                self._v2_on_cost_report_delete_snapshot
            )
            page.report_requested.connect(
                self._v2_on_cost_report_generate
            )
            page.export_requested.connect(self._v2_on_cost_report_export)
            page.history_requested.connect(
                self._v2_on_cost_report_history
            )
            self._v2_attach_center_page("cost_report_widget", page)
            return page
        except Exception as e:
            print(f"cost report view init warning: {e}")
            return None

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


        self.btn_refresh_lark_data = QPushButton(_ui_t("menu.refresh_source"))
        self.btn_info = QPushButton(_ui_t("about.title"))
        self.lbl_excel_status = QLabel(_ui_t("status.cloud.not_refreshed"))
        # 闲置态用柔和灰(非刺眼红); 成功/失败的动态着色在加载流程里仍会覆盖。
        self.lbl_excel_status.setStyleSheet("color: #8A94A6; font-weight: 600;")
        self.lbl_speed_refresh_status = QLabel("Speed Lark: --")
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
        self.lbl_payment_refresh_status = QLabel("Payment Lark: --")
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
        self.lbl_ramp_refresh_status = QLabel("Ramp: --")
        self.lbl_ramp_refresh_status.setStyleSheet("color: #5f6368; font-weight: bold;")
        self.btn_ramp_manual_done = QPushButton(_ui_t("status.download.manual_link_sent"))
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
            self.lark_refresh_progress,
            self.speed_refresh_progress,
            self.payment_refresh_progress,
            self.btn_ramp_manual_done,
            self.ramp_refresh_progress,
        ):
            self._v2_status_bar.addWidget(_w)
        for label in (self.lbl_speed_refresh_status, self.lbl_payment_refresh_status, self.lbl_ramp_refresh_status):
            self._v2_status_bar.addPermanentWidget(label)
        # 视角内缩放指示(Excel 式, owner 2026-06-20): 右下角显示当前 %; 点击复位 100%。
        # 实际缩放由 Grid.wheelEvent(Ctrl+滚轮)/快捷键(Ctrl±、Ctrl0)驱动, 本标签订阅 zoomChanged 更新。
        self.lbl_zoom = QLabel(_ui_t("status.zoom.percent_100"))
        self.lbl_zoom.setStyleSheet("color:#5f6368; padding:0 10px;")
        self.lbl_zoom.setToolTip(
            _ui_t("tooltip.view_zoom_controls")
        )
        self.lbl_zoom.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lbl_zoom.mousePressEvent = lambda _e: self._v2_reset_zoom()
        self._v2_status_bar.addPermanentWidget(self.lbl_zoom)
        # btn_info → 菜单栏右上角 corner(build_top_menu_bar 移走), 不入状态栏。``top`` 不再使用。
        # Phase3: 横排「常用视角」栏由左侧主侧边栏取代。仍构建它(供 _v2_home_view_buttons 状态
        # 同步 / 语言按钮存活)但不入布局、隐藏; 清理阶段(Phase6)再决定删除。
        self._v2_home_view_bar = self._build_v2_home_view_bar()
        self._v2_home_view_bar.setVisible(False)

        self.btn_refresh_lark_data.clicked.connect(self.ask_manual_data_refresh)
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
                _ui_t("ribbon.legacy.panel"),
                self.function_tabs,
                self,
                expanded=False,
            )
            self.function_panel.toggled.connect(self.adjust_controls_splitter_height)
            self.controls_layout.addWidget(self.function_panel)
        root.addWidget(controls, 0)
        # Phase3b: 旧 Ribbon(项目+数据源/组合筛选/下载)默认隐藏 → 数据区只剩一条细工具条。
        # 数据源在「数据」菜单；组合筛选经「工具」打开；下载经顶部「下载」直接展开对应面板。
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
            self.function_tabs.addTab(
                self.filter_tab,
                _ui_t("ribbon.legacy.project_sources"),
            )
            self.function_tabs.addTab(
                self.combo_tab,
                _ui_t("ribbon.tab.combined_filter"),
            )
            self.function_tabs.addTab(
                self.download_tab,
                _ui_t("ribbon.tab.download"),
            )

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
        self.cmb_source_filter = CheckableComboBox(
            _ui_t("filter.source.flow_type.placeholder")
        )
        for ft in _LP_DISPLAY_FLOW_TYPES:
            self.cmb_source_filter.add_check_item(ft, ft, True)
        self.cmb_status_filter = CheckableComboBox(
            _ui_t("filter.source.status.placeholder")
        )
        for status in list(LARK_STATUSES) + ["Ramp"]:
            self.cmb_status_filter.add_check_item(status, status, True)
        # 数据源筛选改为“确认筛选”按钮触发：勾选数据源/状态时只暂存改动，
        # 显示“有待确认改动”提示，点击按钮才真正应用，避免每勾选一行就重新筛选。
        from costflow.views import CONFIRM_FILTER_BTN_STYLE

        self.btn_apply_source_filter = QPushButton(_ui_t("filter.apply"))
        self.btn_apply_source_filter.setStyleSheet(CONFIRM_FILTER_BTN_STYLE)
        self.btn_apply_source_filter.setToolTip(_ui_t("ui.chrome.click_this_button_after_checking_unchecking_data_sources_to_apply_the_filter"))
        self.lbl_source_filter_pending = QLabel("")
        self._v2_source_filter_pending = False
        self._v2_capture_source_filter_selection()
        self.lbl_source_filter_pending.setStyleSheet("color:#d93025;font-weight:bold;")
        self.lbl_source_flow_type = QLabel(_ui_t("filter.source.flow_type"))
        source_layout.addWidget(self.lbl_source_flow_type, 0, 0)
        source_layout.addWidget(self.cmb_source_filter, 0, 1)
        self.lbl_source_flow_status = QLabel(_ui_t("grid.column.flow_status"))
        source_layout.addWidget(self.lbl_source_flow_status, 0, 2)
        source_layout.addWidget(self.cmb_status_filter, 0, 3)
        source_layout.addWidget(self.btn_apply_source_filter, 0, 4)
        source_layout.addWidget(self.lbl_source_filter_pending, 1, 0, 1, 5)
        self.lbl_source_filter_toolbar = QLabel(_ui_t("filter.source.toolbar"))
        self.filter_tab_layout.addWidget(self.lbl_source_filter_toolbar)
        self.filter_tab_layout.addWidget(self.source_box)

        # 项目1: 项目筛选 — 单一 ProjectFilterWidget，下拉选项=Project 表 ID+Name。
        try:
            from costflow.views.project_filter import ProjectFilterWidget

            self._v2_project_filter = ProjectFilterWidget(self)
            self._v2_project_filter.setMinimumHeight(300)
            self._v2_project_filter.filterChanged.connect(self._v2_apply_filters)
            self._v2_project_filter.listExpandChanged.connect(self._v2_on_project_filter_expand)
            self.lbl_project_filter_title = QLabel(_ui_t("filter.project.title"))
            self.filter_tab_layout.addWidget(self.lbl_project_filter_title)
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
            self._v2_combo_panel.btn_apply.clicked.connect(self._v2_finish_confirmed_combo_filter)
            self._v2_combo_panel.btn_clear.clicked.connect(self._v2_finish_confirmed_combo_filter)
            self._v2_combo_filter_tab_label = QLabel(
                _ui_t("ribbon.tab.combined_filter")
            )
            self.combo_tab_layout.addWidget(self._v2_combo_filter_tab_label)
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
        self._v2_content_title = QLabel(_ui_t("view.cost_summary"), data_widget)
        self._v2_content_title.setObjectName("ContentTitle")
        self._v2_content_subtitle = QLabel(_ui_t("view_subtitle.cost_summary"), data_widget)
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
        # Phase 9.1 — when the v2 grid is active, TopToolbar already provides
        # 列显示/隐藏 + 导出 + 按成本代码分组 (科目视角). Hide the duplicates
        # here so the user sees one canonical button per action.
        self.btn_columns.setVisible(False)
        self.btn_group_cost.setVisible(False)
        self.btn_export_excel.setVisible(False)
        self.btn_export_csv.setVisible(False)
        self.lbl_table_hint = QLabel(
            _ui_t("grid.user_actions.hint")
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
        self._v2_freeze_label = QLabel(_ui_t("grid.freeze.label"))
        grid_bar.addWidget(self._v2_freeze_label)
        # 条 3: 冻结/取消冻结合并为一个切换按钮——未冻结时显「冻结到当前列」, 已冻结时显
        # 「取消冻结（前 N 列）」; 去掉单独的「当前未冻结」状态标签。文案由 _v2_update_freeze_status 维护。
        self._v2_freeze_btn = QPushButton(_ui_t("ui.chrome.freeze_to_current_column"))
        self._v2_freeze_btn.setToolTip(
            _ui_t("ui.chrome.fix_all_columns_left_of_the_currently_selected_column_click_again_to_unfreeze")
        )
        self._v2_freeze_btn.clicked.connect(self._v2_toggle_freeze)
        grid_bar.addWidget(self._v2_freeze_btn)
        grid_bar.addSpacing(16)
        # #16a: 指标分析专属「筛选范围」按钮(默认全部, 可按项目类型/成本经办人/批量项目缩)。
        self._v2_metrics_scope_pids = None  # None = 全部项目
        self._v2_metrics_scope_btn = QPushButton(_ui_t("status.metrics_scope.all"))
        self._v2_metrics_scope_btn.setToolTip(
            _ui_t("metrics.scope.tooltip")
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

        self._v2_project_info_btn.setText(_ui_t("ui.chrome.project_info_columns"))
        self._v2_project_info_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._v2_project_info_btn.setVisible(False)
        self._v2_rebuild_project_info_menu()
        grid_bar.addWidget(self._v2_project_info_btn)

        # 筛选 / 排序 状态：只读摘要标签。
        self._v2_filter_status = QLabel(_ui_t("dlg.scoped.filter.none"))
        self._v2_filter_status.setStyleSheet("color:#5f6368;")
        self._v2_filter_status.setToolTip(
            _ui_t("ui.chrome.active_filter_summary_for_current_view_click_filter_sort_to_view_complete_conditions_or_clear")
        )
        grid_bar.addWidget(self._v2_filter_status)
        self._v2_sort_status = QLabel(_ui_t("dlg.scoped.sort.none"))
        self._v2_sort_status.setStyleSheet("color:#5f6368;")
        self._v2_sort_status.setToolTip(_ui_t("ui.chrome.multi_level_sort_summary_for_current_view_click_filter_sort_to_clear_sorting"))
        grid_bar.addWidget(self._v2_sort_status)
        # 条 12: 查看筛选 / 清空全部筛选 / 清空表头筛选 / 清空排序 合并为一个「筛选/排序 ▾」下拉。
        # 保留下面 4 个按钮对象(供测试与原槽函数复用)但不单独摆出, 改由下拉菜单触发同样动作。
        self._v2_view_filters_btn = QPushButton(_ui_t("dlg.scoped.btn.view_filters"))
        self._v2_view_filters_btn.clicked.connect(self._v2_show_view_filters_dialog)
        self._v2_clear_filters_btn = QPushButton(_ui_t("menu.clear_all_filters"))
        self._v2_clear_filters_btn.clicked.connect(self._v2_clear_all_view_filters)
        self._v2_clear_header_filters_btn = QPushButton(_ui_t("menu.clear_header_filters"))
        self._v2_clear_header_filters_btn.clicked.connect(self._v2_clear_all_header_filters)
        self._v2_clear_sorts_btn = QPushButton(_ui_t("dlg.scoped.btn.clear_sorts"))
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

        # 云端权威版只保留快照、导出和诊断入口；不再暴露旧“保存到本地”或本地重算控制。
        # Phase3b: 去掉这里的 stretch —— grid_bar 要与 toolbar 合并成一条左对齐工具条。
        # Phase 2 账户菜单(右上角): 修改密码 / 用户管理(仅管理员) / 退出登录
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
            _ui_t("ui.chrome.change_password"), self._v2_change_password
        )
        # 用户管理 / 在线用户 仅管理员可见(在 aboutToShow 里按角色显隐)。
        self._v2_user_mgmt_action = account_menu.addAction(
            _ui_t("ui.chrome.user_management"), self._v2_user_management
        )
        self._v2_online_action = account_menu.addAction(
            _ui_t("ui.chrome.online_users"), self._v2_online_sessions
        )
        # AI 设置(换模型/输入 key/默认额度) 仅超级管理员(服务器端再校验 super_admin)。
        self._v2_ai_settings_action = account_menu.addAction(
            _ui_t("ui.chrome.ai_settings_c452b744"), self._v2_ai_gateway_admin
        )
        # ★Bug2 修改记录入口可见性根治(owner 2026-06-24): 旧版「查看修改记录…」按钮藏在主数据工具条,
        # owner 在 科目/流程视角根本找不到 → 在账户▾下加入口(所有用户可见, 与「管理日志…」并列)。
        # 智能 scope: 顶部项目筛选单选时自动按该项目过滤, 否则全局; 对话框内可手动「项目↔全部」切换。
        self._v2_changelog_action = account_menu.addAction(
            _ui_t("ui.chrome.change_log"), self._v2_show_change_log_smart
        )
        # 审计重做 Step3: 管理日志(权限/角色/账号 等管理操作)另开一页, 仅管理员可见。
        # 数据改动(改格子/增删行)在主数据工具条「查看修改记录…」, 两者分离不互相糊。
        self._v2_admin_log_action = account_menu.addAction(
            _ui_t("ui.chrome.admin_logs"), self._v2_show_admin_log
        )
        self._v2_cloud_jobs_action = account_menu.addAction(
            _t("account.cloud_jobs"), self._v2_show_cloud_jobs
        )
        self._v2_cloud_jobs_action.setVisible(False)
        account_menu.addSeparator()
        self._v2_logout_action = account_menu.addAction(_ui_t("ui.chrome.logout"), self._v2_logout)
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

        self._v2_data_state_banner_container = QWidget(data_widget)
        self._v2_data_state_banner_container.setObjectName("DataStateBannerContainer")
        banner_layout = QHBoxLayout(self._v2_data_state_banner_container)
        banner_layout.setContentsMargins(0, 0, 0, 0)
        banner_layout.setSpacing(4)
        self._v2_data_state_banner = QLabel("", self._v2_data_state_banner_container)
        self._v2_data_state_banner.setObjectName("DataStateBanner")
        self._v2_data_state_banner.setWordWrap(True)
        self._v2_data_state_banner.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
        self._v2_data_state_banner.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self._v2_data_state_banner.setVisible(False)
        banner_layout.addWidget(self._v2_data_state_banner, 1)
        self._v2_data_state_banner_dismiss_btn = QToolButton(
            self._v2_data_state_banner_container
        )
        self._v2_data_state_banner_dismiss_btn.setObjectName("DataStateBannerDismiss")
        self._v2_data_state_banner_dismiss_btn.setText(_ui_t("common.close"))
        self._v2_data_state_banner_dismiss_btn.setToolTip(_ui_t("common.close"))
        self._v2_data_state_banner_dismiss_btn.setAccessibleName(_ui_t("common.close"))
        self._v2_data_state_banner_dismiss_btn.clicked.connect(
            self._v2_dismiss_data_state_banner
        )
        self._v2_data_state_banner_dismiss_btn.setVisible(False)
        banner_layout.addWidget(self._v2_data_state_banner_dismiss_btn, 0)
        self._v2_data_state_banner_container.setVisible(False)
        data_layout.addWidget(self._v2_data_state_banner_container)
        self._v2_data_state_progress = QProgressBar(data_widget)
        self._v2_data_state_progress.setObjectName("DataStateProgress")
        self._v2_data_state_progress.setRange(0, 0)
        self._v2_data_state_progress.setTextVisible(False)
        self._v2_data_state_progress.setFixedHeight(4)
        self._v2_data_state_progress.setVisible(False)
        data_layout.addWidget(self._v2_data_state_progress)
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
        # 指标分析基准指标的逐码/逐合同用户选择(大改造III C2h, 默认建筑面积)。
        self._v2_metrics_benchmark_by_code = {}
        self._v2_metrics_benchmark_by_contract = {}
        try:
            from costflow.views.grid import Grid
            from costflow.views.grid_columns import ViewMode

            self._v2_view_mode = ViewMode.COST_SUMMARY
            self._v2_dyn_grid = Grid(dropdown_provider=self._dropdown_options, parent=self)
            # ② 管理员放开数据列编辑：local 用户为 admin/super_admin 时开启
            # （完整权限模块以后单独做；现阶段管理员可改所有数据列，计算列仍只读）。
            self._v2_dyn_grid.set_admin_edit_all(self._v2_is_admin_user())
            self._v2_dyn_grid.cellEdited.connect(self._v2_on_cell_edited)
            self._v2_dyn_grid.cellsEdited.connect(self._v2_on_cells_edited)
            self._v2_dyn_grid.zoomChanged.connect(self._v2_on_zoom_changed)  # 状态栏缩放 % 同步
            self._v2_dyn_grid.rowClicked.connect(self._v2_on_row_clicked)
            self._v2_dyn_grid.rowDoubleClicked.connect(lambda row_id, key, g=self._v2_dyn_grid: self._v2_on_row_double_clicked(row_id, key, grid=g))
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
                self._v2_budget_workbook = ProjectBudgetWorkbookWidget(
                    window=self,
                    autoload=False,
                )
                self._v2_center_stack.addWidget(self._v2_budget_workbook)
            except Exception as e:
                print(f"budget workbook init warning: {e}")
                self._v2_budget_workbook = None
            self._v2_center_page_slots = {}
            for name in ("payment_widget", "metrics_widget", "cost_report_widget"):
                slot = QWidget(self._v2_center_stack)
                self._v2_center_stack.addWidget(slot)
                self._v2_center_page_slots[name] = slot
            data_layout.addWidget(self._v2_center_stack, 1)
            if self._v2_top_toolbar is not None:
                self._v2_top_toolbar.set_view_mode(ViewMode.COST_SUMMARY.value)
            self._v2_set_home_view_mode(ViewMode.COST_SUMMARY.value)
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

        # The personal history controller supplies the existing toolbar/menu
        # interface; cloud edits move only after the server acknowledges them.
        from costflow.app.controllers.edit_history import PersonalEditHistory

        self._v2_undo_stack = PersonalEditHistory(self)
        # Local draft history shares the same ten-step limit as cloud history.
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
        self.btn_select_dir = QPushButton(_ui_t("download.destination.choose"))
        self.lbl_dir_status = QLabel(_ui_t("ui.chrome.save_path_not_selected_yet"))
        self.lbl_dir_status.setStyleSheet("color: #d93025; font-weight: bold;")
        self.cmb_save_mode = QComboBox()
        self.cmb_save_mode.addItem(_ui_t("download.layout.by_lark_flow"), SAVE_MODE_DIRECT)
        self.cmb_save_mode.addItem(_ui_t("download.layout.by_cost_code_then_lark_flow"), SAVE_MODE_COST_CODE)
        self.cmb_save_mode.addItem(_ui_t("download.layout.flat"), SAVE_MODE_FLAT)
        self.cmb_save_mode.addItem(_ui_t("download.layout.by_supplier"), SAVE_MODE_SUPPLIER)
        self.chk_show_browser = QCheckBox(_ui_t("download.browser.show"))
        self.btn_start = QPushButton(_ui_t("download.filtered.start"))
        self.btn_pause = QPushButton(_ui_t("download.pause"))
        self.btn_resume = QPushButton(_ui_t("download.resume"))
        self.btn_cancel = QPushButton(_ui_t("download.cancel"))
        self.btn_retry_failed = QPushButton(_ui_t("download.failed.retry"))
        self.btn_retry_copies = QPushButton(_ui_t("download.copy.retry"))
        self.btn_retry_copies.setEnabled(False)
        self.btn_retry_copies.clicked.connect(self._v2_retry_download_copies)
        self.lbl_download_hint = QLabel(
            _ui_t("download.usage.hint")
        )
        self.lbl_download_hint.setWordWrap(True)
        self.lbl_task_stats = QLabel(_ui_t("download.stats.initial"))
        self.lbl_file_stats = QLabel(_ui_t("ui.chrome.files_success_0"))
        self.lbl_time_stats = QLabel(_ui_t("download.time.initial"))
        self.btn_start.setEnabled(False)
        self.btn_pause.setEnabled(False)
        self.btn_resume.setEnabled(False)
        self.btn_cancel.setEnabled(False)
        self.btn_retry_failed.setEnabled(False)
        download_layout.addWidget(self.btn_select_dir, 0, 0)
        download_layout.addWidget(self.lbl_dir_status, 0, 1, 1, 2)
        self._v2_download_layout_label = QLabel(_ui_t("download.layout.label"))
        download_layout.addWidget(self._v2_download_layout_label, 0, 3)
        download_layout.addWidget(self.cmb_save_mode, 0, 4)
        download_layout.addWidget(self.chk_show_browser, 0, 5)
        download_layout.addWidget(self.btn_start, 1, 0)
        download_layout.addWidget(self.btn_pause, 1, 1)
        download_layout.addWidget(self.btn_resume, 1, 2)
        download_layout.addWidget(self.btn_cancel, 1, 3)
        download_layout.addWidget(self.btn_retry_failed, 1, 4)
        download_layout.addWidget(self.btn_retry_copies, 1, 5)
        download_layout.addWidget(self.lbl_download_hint, 2, 0, 1, 6)
        download_layout.addWidget(self.lbl_task_stats, 3, 0, 1, 2)
        download_layout.addWidget(self.lbl_file_stats, 3, 2)
        download_layout.addWidget(self.lbl_time_stats, 3, 3, 1, 3)
        self._v2_download_toolbar_label = QLabel(_ui_t("download.toolbar.title"))
        self.download_tab_layout.addWidget(self._v2_download_toolbar_label)
        selection_tools = QHBoxLayout()
        for attr, key, callback in (
            ("btn_download_all", "download.selection.all", self._v2_select_all_download_rows),
            ("btn_download_clear", "download.selection.clear", self._v2_clear_download_selection),
            ("btn_download_invert", "download.selection.invert", self._v2_invert_download_selection),
            ("btn_download_exit", "download.selection.exit", self._v2_exit_download_mode),
        ):
            button = QPushButton(_ui_t(key))
            button.clicked.connect(callback)
            setattr(self, attr, button)
            selection_tools.addWidget(button)
        self.lbl_download_selection = QLabel(_ui_t("download.selection.count").format(count=0))
        selection_tools.addWidget(self.lbl_download_selection)
        selection_tools.addStretch(1)
        self.download_tab_layout.addLayout(selection_tools)
        self.download_tab_layout.addWidget(self.download_box)
        self.download_tab_layout.addStretch()
        if self._v2_ribbon is not None:
            if self._v2_top_toolbar is not None:
                self._v2_ribbon.add_page("ribbon.tab.start", self._v2_top_toolbar)
            self._v2_ribbon.add_page("ribbon.tab.sources", self.filter_tab)
            self._v2_ribbon.add_page("ribbon.tab.combined_filter", self.combo_tab)
            self._v2_ribbon.add_page("ribbon.tab.download", self.download_tab)
            self.controls_layout.addWidget(self._v2_ribbon)
            self._v2_ribbon.set_command_host(self.controls_container)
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
        QShortcut(QKeySequence.StandardKey.Copy, self.table, self.copy_selection)
        QShortcut(QKeySequence("Ctrl+F"), self, self.show_search_dialog)

    def apply_branding(self):
        icon_path = asset_path("logo.png")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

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
        """Return the literal sum inputs for selected visible numeric cells.

        Main-grid columns are supplied directly.  Payment/metrics widgets put
        the same row/column metadata on their source model; proxy indexes are
        mapped back to that source before the shared reducer runs.  Generic
        models without business metadata retain Excel-like numeric selection.
        """
        from PyQt6.QtCore import Qt as _Qt

        span_origin = {}
        if grid is not None and hasattr(grid, "span_origin_map"):
            try:
                span_origin = grid.span_origin_map() or {}
            except Exception:  # noqa: BLE001
                span_origin = {}
        selected_cells: list[tuple[int, int, object, object]] = []
        counted_cells: set[tuple[int, int]] = set()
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
            data_ix = model.index(row, col_idx) if (row, col_idx) != (ix.row(), ix.column()) else ix
            data_model = model
            while hasattr(data_model, "sourceModel"):
                source = data_model.sourceModel()
                if source is None:
                    break
                mapper = getattr(data_model, "mapToSource", None)
                if not callable(mapper):
                    break
                data_ix = mapper(data_ix)
                data_model = source
            selected_cells.append((data_ix.row(), data_ix.column(), data_ix, data_model))

        source_model = selected_cells[0][3] if selected_cells else model
        effective_cols = cols
        if effective_cols is None:
            effective_cols = getattr(source_model, "_costflow_columns", None)
        grid_rows = list(getattr(source_model, "_costflow_rows", ()) or ())
        if not grid_rows and effective_cols is not None and hasattr(source_model, "rows"):
            try:
                grid_rows = source_model.row_snapshot() if hasattr(source_model, "row_snapshot") else list(source_model.rows() or ())
            except Exception:  # noqa: BLE001
                grid_rows = []
        amount_cells = []
        vals: list = []
        for row, col_idx, data_ix, data_model in selected_cells:
            column = (
                effective_cols[col_idx]
                if effective_cols is not None and 0 <= col_idx < len(effective_cols)
                else None
            )
            raw = data_model.data(data_ix, _Qt.ItemDataRole.DisplayRole)
            if effective_cols is None or not (0 <= row < len(grid_rows)):
                parsed = parse_amount_decimal(raw)
                if parsed is not None:
                    vals.append(float(parsed))
                continue
            amount_cells.append(
                (grid_rows[row], str(getattr(column, "key", "") or ""), raw)
            )
        if amount_cells:
            mode = getattr(source_model, "_mode", "")
            view_key = str(
                getattr(source_model, "_costflow_view_key", "")
                or getattr(mode, "value", mode)
                or ""
            )
            vals.extend(
                float(value)
                for value in selected_business_amount_decimals(
                    amount_cells,
                    all_rows=grid_rows,
                    view_key=view_key,
                    filter_scope=getattr(
                        source_model, "_costflow_filter_scope", None
                    ),
                )
            )
        return vals

    @staticmethod
    def _grid_selection_numbers(grid, model, selection):
        """Read a single selected column without allocating one Qt index per row."""
        from costflow.services.download_selection import DOWNLOAD_CHECK_KEY
        from costflow.views.grid import GridModel

        if type(model) is not GridModel or not selection:
            return None
        column = selection[0].left()
        ranges = []
        for area in selection:
            if area.left() != column or area.right() != column:
                return None
            ranges.append((area.top(), area.bottom()))
        if sum(end - start + 1 for start, end in ranges) < 1000:
            return None
        if grid.isColumnHidden(column):
            return []
        rows, columns = model.row_snapshot(), model.columns()
        key = columns[column].key
        origins = grid.span_origin_map()
        if not origins and key == DOWNLOAD_CHECK_KEY:
            return []
        from costflow.services.flow_ready_grid import FlowGroupedRows

        read_cell = rows.selection_cell_reader(key) if isinstance(rows, FlowGroupedRows) and not origins else None
        has_hidden_rows = grid.verticalHeader().sectionsHidden()
        # Common status labels recur thousands of times in a selected column.
        # Cache only this reduction. No value survives a data, language or selection change.
        parsed_text = {}
        seen_origins = set()
        values = []
        last = -1
        for start, end in sorted(ranges):
            for i in range(max(last + 1, start), end + 1):
                if has_hidden_rows and grid.isRowHidden(i):
                    continue
                if origins:
                    origin = origins.get((i, column), (i, column))
                    if origin in seen_origins:
                        continue
                    seen_origins.add(origin)
                    r, c = origin
                    cell_key = columns[c].key
                else:
                    r, cell_key = i, key
                if cell_key == DOWNLOAD_CHECK_KEY:
                    continue
                value = read_cell(r) if read_cell is not None else rows[r].cells.get(cell_key, "")
                if isinstance(value, str):
                    if value in parsed_text:
                        number = parsed_text[value]
                    else:
                        # Decimal rejects an alphabetic prefix (including its
                        # non-finite specials, which our parser also rejects).
                        if value.isascii() and value.isdigit():
                            number = float(value)
                        else:
                            number = None if value[:1].isalpha() else parse_amount_decimal(value)
                        if len(parsed_text) < 1024:
                            parsed_text[value] = number
                else:
                    number = parse_amount_decimal(value)
                if number is not None:
                    values.append(float(number))
            last = max(end, last)
        return values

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
            selection = sm.selection()
            saved_stats = None
            scope_key = None
            projection = self.__dict__.get("_v2_flow_display_projection")
            entry = None
            restoring = self.__dict__.get("_v2_flow_restoring_selection")
            if restoring is not None:
                candidate, snapshot, key = restoring
                if self._v2_flow_projection_reuse_key(snapshot) == key:
                    entry = candidate
            elif (projection is not None and not projection.get("dirty_row_ids")
                    and self._v2_flow_projection_reuse_key(projection["snapshot"]) == projection["key"]):
                entry = projection.get("complete_projection")
                if entry is None or entry["rows"] is not projection["rows"]:
                    entry = projection["filtered_projections"].get(projection["key"][-1])
            if (entry is not None and grid is self.__dict__.get("_v2_dyn_grid") and selection
                    and model.rowCount() >= 1000 and not grid.verticalHeader().sectionsHidden()
                    and not grid.span_origin_map() and model.has_row_sequence(entry["rows"])):
                column = selection[0].left()
                if (not grid.isColumnHidden(column)
                        and all(area.left() == column == area.right() for area in selection)):
                    saved_stats = entry.setdefault("selection_stats", {})
                    scope_key = (cols[column].key, tuple((area.top(), area.bottom()) for area in selection))
                    if scope_key in saved_stats:
                        self.lbl_selection_stats.setText(saved_stats[scope_key])
                        return
            values = self._grid_selection_numbers(grid, model, selection)
            if values is None:
                values = self._selection_amount_values(model, sm.selectedIndexes(), cols, grid)
            count = len(values)
            if count:
                total = sum(values)
                label = _ui_t("grid.selection.amount_stats").format(
                    count=count, total=total, average=total / count, minimum=min(values), maximum=max(values))
            else:
                label = _ui_t("grid.selection.amount_stats_empty")
            self.lbl_selection_stats.setText(label)
            if saved_stats is not None:
                if len(saved_stats) >= 6 and scope_key not in saved_stats:
                    del saved_stats[next(iter(saved_stats))]
                saved_stats[scope_key] = label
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

        # Retired Phase 9A online table links.
        if action_id.startswith("online.") or action_id in {
            "scope.budget_alhomes",
            "scope.budget_alera",
        }:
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
                _ui_t("ui.chrome.file_not_found"),
                _ui_t("scope_file.missing.message").format(filename=fname),
            )
            return
        try:
            if os.name == "nt":
                os.startfile(path)
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as e:
            QMessageBox.warning(self, _ui_t("ui.chrome.failed_to_open"), _ui_error_message('scope_file.open_failed.message', e, context='main_window._scope_bar_action'))

    # ------------------------------------------------------------------
    # Phase 8.2 — Excel-like header menu
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Phase 16 — Explanation-of-Scope file import (copies into script dir)
    # ------------------------------------------------------------------

    def _show_scope_file_menu(self, button, pos) -> None:
        menu = QMenu(self)
        menu.addAction(_ui_t("scope_file.open_current"), self.open_scope_excel)
        menu.addAction(_ui_t("scope_file.change_dictionary_version"), self._v2_import_scope_file)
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
        # ★Owner 2026-06-24: 全量分支同款带 dicts_by_code(由 _v2_scoped_contract_maps 的 None 全局分支
        # 跨项目按 contract_id 去重合并; 不直接用 result.dicts_by_project_code 因为它键是 (proj,code))。
        _, _, _scope_dicts_global = self._v2_scoped_contract_maps(result, None)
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
                lbl.setText(_ui_t("status.zoom.percent").format(percent=round(float(z) * 100)))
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
        project)。返回 (names_by_code, amount_by_code, dicts_by_code), 只含这些项目的合同。
        ``None`` 才表示显式全局；空集合表示当前项目范围已验证为空，必须返回空映射，不能退回全库。

        ★Owner 2026-06-24 加 dicts_by_code: presenter Branch B 显无流程合同 metadata 用; 全局
        ContractMatchResult.dicts_by_project_code 在此按 inscope_projects 收敛, 同合同(name)只一份。"""
        from collections import defaultdict

        if inscope_projects is None:
            # 全局: dicts_by_code 由 dicts_by_project_code 跨项目去重(按 contract_id) 合并。
            dicts: dict = defaultdict(list)
            seen: dict = defaultdict(set)
            for (_proj, code), ds in (result.dicts_by_project_code or {}).items():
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

        def refresh_pending_warnings():
            from costflow.db import ContractRowOverrideDAO
            from costflow.services.contract_override_state import contract_restore_warning_flags

            pending = ContractRowOverrideDAO(self._costflow_db).pending_restores("local")
            for row in (getattr(split_engine, "all_rows", {}) or {}).values():
                row.warning_flags = list(contract_restore_warning_flags(
                    row.warning_flags or [], {"contract_rebuild": pending.get(row.row_id)}))

        _cache_on = _os.environ.get("COSTFLOW_CONTRACT_MATCH_CACHE", "1") != "0"
        _fp = None
        if _cache_on and split_engine is not None and self._costflow_db is not None:
            try:
                _fp = self._v2_contract_match_fingerprint(split_engine)
                _cached = getattr(self, "_v2_contract_match_cache", None)
                if _cached is not None and _cached[0] == _fp:
                    refresh_pending_warnings()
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
                vendor = str(derived.get("recognized_vendor_name") or "")
                if (not vendor and rec is not None and derived.get("recognized_vendor_method") != "invalid_payee"
                        and derived.get("vendor_recognition_schema_version") not in ("vendor_names.v8", "vendor_names.v9")):
                    vendor = str(rec.get("payee") or "")
                detail = (
                    " ".join(str(rec.get(k) or "") for k in ("desc_details", "desc_reason"))
                    if rec is not None
                    else ""
                )
                if "source_currency_unsupported_or_ambiguous" in (getattr(sr, "warning_flags", None) or []):
                    continue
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
                        project_id=str(getattr(sr, "recognized_project_id", "") or ""),
                        vendor_id=str(derived.get("recognized_vendor_id") or "") if derived.get("recognized_vendor_state") == "user" else str((sr.contract_allocation or {}).get("supplier_key") or (derived.get("recognized_vendor_id") if derived.get("recognized_vendor_state") == "confirmed" else "") or ""),
                        vendor_is_manual=derived.get("recognized_vendor_state") == "user",
                        contract_allocation=dict(sr.contract_allocation),
                    )
                )
            # owner 2026-06-21: 合同金额/归属合同也走去重(同一合同两种项目名拼写不再翻倍; 顺带消除
            # 重复合同导致的归属歧义)。台账装配+归一(_canon_project)+去重统一走 load_ledger_contracts。
            from costflow.services.contract_index import load_ledger_contracts

            _t_leaves = _t_mod.perf_counter()
            contracts = load_ledger_contracts(self._costflow_db, "local", _canon_project)
            _t_ledger = _t_mod.perf_counter()
            overrides = ContractRowOverrideDAO(self._costflow_db).all_overrides("local")
            refresh_pending_warnings()
            _t_ov = _t_mod.perf_counter()
            result = match_contracts(leaves, contracts, overrides,
                cost_code_dictionary=frozenset(self._costflow_cost_codes.by_code))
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

    def _v2_on_row_double_clicked(self, row_id, col_key, *, grid=None):
        """Open cached links from the grid that received the user gesture."""
        target_grid = grid if grid is not None else self._v2_dyn_grid
        if col_key == "summary_project_name" and self._v2_cloud_authority_active():
            self._nav_open_project_row(row_id, grid=target_grid)
            return
        if (
            str(row_id or "").startswith("offproc-")
            and row_id != "offproc-"
            and col_key == "op_paid_amount"
        ):
            self._v2_show_off_process_payment_details(target_grid, row_id)
            return
        if str(row_id or "").startswith("summary-"):
            if col_key == "summary_project_name":
                self._v2_open_scoped_project_window(row_id)
            return
        # owner 2026-06-27: 科目视角双击「合同范围」(subject_contract_names, 只读列) → 打开该合同**预览链接**。
        # 不给「归属合同」(attributed_contract, 可编辑下拉)加双击分支, 保留其编辑行为。
        if col_key == "subject_contract_names":
            self._v2_open_contract_links(target_grid, row_id, col_key, "preview_url")
            return
        if col_key not in {"attachment", "request_no", "flow_url"}:
            return
        if self._v2_cloud_authority_active():
            values = self._v2_grid_row_values_for_context(row_id, grid=target_grid)
            if not values:
                QMessageBox.information(
                    self,
                    _ui_t("link.title"),
                    _ui_t("link.authoritative_row_stale.message"),
                )
                return
            authoritative_row = dict(values)
            authoritative_row["url"] = str(
                values.get("flow_url")
                or values.get("url")
                or values.get("link")
                or values.get("attachment")
                or ""
            )
            if not authoritative_row["url"].strip():
                QMessageBox.information(
                    self,
                    _ui_t("link.title"),
                    _ui_t("link.authoritative_row_missing.message"),
                )
                return
            self._v2_open_authoritative_record_link(authoritative_row)
            return
        rec_id = self._v2_row_id_to_record_id(row_id)
        if rec_id < 0:
            return
        rec = self._record_by_id(rec_id)
        if rec is None:
            return
        # The "attachment" column opens the URL — a small but useful early win
        # so the new grid behaves like the legacy one in this respect.
        self._v2_open_authoritative_record_link(rec)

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
                    # The visible project-number column reuses this key. Context
                    # actions must retain the authoritative project identity.
                    if "summary_project_id" in (row.raw_cells or {}):
                        values["summary_project_id"] = row.raw_cells["summary_project_id"]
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
        if self._v2_cloud_authority_active():
            return self._v2_cloud_right_click_actions(context)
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
        if self._v2_cloud_authority_active():
            self._v2_show_cloud_right_click_details(context)
            return
        if self._costflow_db is None:
            return
        from costflow.services.right_click_actions import RightClickActionService

        result = RightClickActionService(self._costflow_db).modify_details(context)
        QMessageBox.information(
            self,
            _ui_t("ui.chrome.cell_details"),
            self._v2_format_modify_details_payload(result.payload)
            if result.allowed
            else _ui_t("right_click.details_unavailable"),
        )

    def _v2_format_modify_details_payload(self, payload) -> str:
        from collections.abc import Mapping

        from costflow.views.grid_columns import COLUMN_BY_KEY, column_title

        details = (payload or {}).get("details") if isinstance(payload, dict) else None
        if not isinstance(details, dict):
            return _ui_t("right_click.details_unavailable")
        kind = str(details.get("kind") or "")
        field_key = str(details.get("field_key") or "")
        column = COLUMN_BY_KEY.get(field_key)
        field_label = (
            column_title(column.key, column.label)
            if column is not None
            else str(details.get("field_label") or "")
            or _ui_t("ui.modify_details.unknown_field")
        )
        kind_label = _ui_t(
            {
                "formula": "ui.modify_details.kind.formula",
                "override": "ui.modify_details.kind.override",
                "authoritative": "ui.modify_details.kind.authoritative",
            }.get(kind, "ui.modify_details.kind.unknown")
        )
        lines = [
            _ui_t("ui.modify_details.field").format(field=field_label),
            _ui_t("ui.modify_details.kind").format(kind=kind_label),
        ]

        def lineage_value(lineage, name, default=None):
            if isinstance(lineage, Mapping):
                return lineage.get(name, default)
            return getattr(lineage, name, default)

        if kind == "formula":
            lineage = details.get("lineage") or {}
            formula = lineage_value(lineage, "formula") or lineage_value(
                lineage, "expression"
            )
            result = lineage_value(lineage, "value")
            inputs = lineage_value(lineage, "inputs")
            warnings = lineage_value(lineage, "warnings")
            lines.append(
                _ui_t("ui.modify_details.formula").format(
                    formula=formula or _ui_t("ui.modify_details.formula_unavailable")
                )
            )
            if result not in (None, ""):
                lines.append(_ui_t("ui.modify_details.result").format(result=result))
            if inputs:
                lines.append(_ui_t("ui.modify_details.inputs").format(inputs=inputs))
            for attr, label_key in (
                ("included_record_keys", "ui.modify_details.included_records"),
                ("included_split_row_ids", "ui.modify_details.included_split_rows"),
                ("included_budget_row_ids", "ui.modify_details.included_budget_rows"),
                ("included_contract_ids", "ui.modify_details.included_contracts"),
                ("included_override_ids", "ui.modify_details.included_overrides"),
            ):
                values = lineage_value(lineage, attr)
                if values:
                    lines.append(
                        _ui_t(label_key).format(values=", ".join(map(str, values)))
                    )
            if warnings:
                lines.append(
                    _ui_t("ui.modify_details.warnings").format(
                        warnings="; ".join(map(str, warnings))
                    )
                )
        elif kind == "override":
            lines.append(
                _ui_t("ui.modify_details.default_value").format(
                    value=details.get("default_value", "")
                )
            )
            lines.append(
                _ui_t("ui.modify_details.override_value").format(
                    value=details.get("override_value", "")
                )
            )
            if details.get("reason"):
                lines.append(
                    _ui_t("ui.modify_details.reason").format(
                        reason=details.get("reason")
                    )
                )
        else:
            if details.get("message_key"):
                lines.append(_ui_t(str(details["message_key"])))
            lines.append(
                _ui_t("ui.modify_details.current_value").format(
                    value=details.get("current_value", "")
                )
            )
        audit = details.get("audit_history") or ()
        if audit:
            lines.append("")
            lines.append(_ui_t("ui.modify_details.audit_history"))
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
            lines.append(
                _ui_t("ui.modify_details.conflict_count").format(count=len(conflicts))
            )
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
                        self, _ui_t("cost_code.explanation.title"), _ui_t("cost_code.explanation.not_found.message").format(code=code)
                    )
                    return
                QMessageBox.information(
                    self, _ui_t("cost_code.explanation.code_title").format(code=code), _ui_t("cost_code.explanation.bilingual_body").format(english=en, chinese=zh)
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
                QMessageBox.information(self, _ui_t("ui.chrome.view_contract"), _ui_t("ui.chrome.no_contract_ledger_record_for_this_cell"))
                return
            ContractViewDialog(contracts, parent=self).exec()
        except Exception as e:  # noqa: BLE001
            print(f"_v2_show_contract_for_row warning: {e}")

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
                QMessageBox.information(self, _ui_t("ui.chrome.budget_details"), _ui_t("ui.chrome.no_budget_details_for_this_cost_code_in_the_project_budget_workbook"))
                return
            BudgetDetailDialog(code, desc, detail, parent=self).exec()
        except Exception as e:  # noqa: BLE001
            print(f"_v2_show_budget_detail_for_code warning: {e}")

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

    def _v2_record_ids_matching_scope(self, scope) -> set[int] | None:
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return None
        from costflow.recovery.runtime_mode import local_flow_recovery_explicitly_enabled

        if local_flow_recovery_explicitly_enabled(db):
            from costflow.recovery.legacy_flow_runtime import record_ids_matching_scope

            try:
                return record_ids_matching_scope(self, scope)
            except Exception as exc:
                from costflow.services.error_guard import record_error_diagnostic

                self._v2_last_scope_diagnostics_id = record_error_diagnostic(
                    exc,
                    context="main_window._v2_record_ids_matching_scope.recovery",
                )
                return None
        try:
            from costflow.schema import record_id_for_key
            from costflow.services.scoped_views import ScopedViewService

            project_ids = ScopedViewService(db).project_ids_for_scope(scope)
            if not project_ids:
                return set()
            rows, _state = self._v2_cloud_projection_rows_for_runtime()
            if rows is None:
                return None
            out: set[int] = set()
            for row in rows:
                is_leaf = row.get("is_leaf")
                if is_leaf is not None and str(is_leaf).strip().casefold() in {
                    "0",
                    "false",
                    "no",
                    "off",
                }:
                    continue
                if is_leaf is None and str(row.get("is_group") or "").strip().casefold() in {
                    "1",
                    "true",
                    "yes",
                    "on",
                }:
                    continue
                projected_project_id = str(row.get("recognized_project_id") or "").strip()
                leaf_project_id = self._v2_resolve_project_id_for_token(
                    str(
                        row.get("recognized_project_name")
                        or row.get("project_name")
                        or ""
                    ),
                    project_ids,
                )
                if projected_project_id not in project_ids and not leaf_project_id:
                    continue
                rid = record_id_for_key(str(row["record_key"] or ""))
                if rid > 0:
                    out.add(rid)
            return out
        except Exception as e:
            from costflow.services.error_guard import record_error_diagnostic

            self._v2_last_scope_diagnostics_id = record_error_diagnostic(
                e,
                context="main_window._v2_record_ids_matching_scope",
            )
            return None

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
        from costflow.recovery.runtime_mode import local_flow_recovery_explicitly_enabled

        if not local_flow_recovery_explicitly_enabled(self._costflow_db):
            self._business_api_flow_projection_read_only = True
            return
        try:
            from costflow.recovery.legacy_flow_runtime import sync_flow_recognition_for_scope

            sync_flow_recognition_for_scope(
                self,
                scope,
                record_ids,
                project_id_by_record,
            )
        except Exception as e:
            print(f"_v2_sync_flow_recognition_for_scope warning: {e}")

    def _v2_prepare_scoped_workbench_data(self, scope=None) -> None:
        """Persist in-memory split rows so scoped analysis presenters can read SQLite."""
        db = getattr(self, "_costflow_db", None)
        if db is not None:
            from costflow.recovery.runtime_mode import local_flow_recovery_explicitly_enabled

            if not local_flow_recovery_explicitly_enabled(db):
                matched_ids = (
                    self._v2_record_ids_matching_scope(scope) if scope is not None else set()
                )
                self._v2_scoped_workbench_scope_state = (
                    "unavailable"
                    if matched_ids is None
                    else ("verified_empty" if not matched_ids else "ready")
                )
                self._v2_scoped_workbench_record_ids = set(matched_ids or ())
                return
        records = getattr(self, "_costflow_records", None) or []
        engine = getattr(self, "_costflow_split_engine", None)
        if engine is None:
            return

        scope_record_ids: set[int] = set()
        project_id_by_record: dict[int, str] = {}
        if scope is not None:
            matched_ids = self._v2_record_ids_matching_scope(scope)
            if matched_ids is None:
                self._v2_scoped_workbench_scope_state = "unavailable"
                return
            scope_record_ids = matched_ids
            engine_ids, project_id_by_record = self._v2_record_ids_from_engine_for_scope(
                scope,
                engine,
            )
            scope_record_ids |= engine_ids

        target_ids = None if scope is None else sorted(scope_record_ids)
        if records and hasattr(self, "_v2_ensure_splits_for_records"):
            if scope is not None:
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
                persist_target = (
                    list(engine.rows_by_record.keys())
                    if target_ids is None
                    else target_ids
                )
                if persist_target:
                    cache.update_for_records(excel_path, engine, persist_target)
                return
            if self._costflow_db is not None:
                from costflow.services.split_cache import persist_engine_splits

                persist_engine_splits(self._costflow_db, engine, target_ids)
        except Exception as e:
            print(f"_v2_prepare_scoped_workbench_data warning: {e}")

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
            if not self._v2_apply_grid_column_state_only():
                return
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
                            self, _ui_t("cost_code.explanation.title"), _ui_t("cost_code.explanation.not_found.message").format(code=code)
                        )
                        return
                    QMessageBox.information(
                        self, _ui_t("cost_code.explanation.code_title").format(code=code), _ui_t("cost_code.explanation.bilingual_body").format(english=en, chinese=zh)
                    )
                    return
        except Exception as e:
            print(f"_v2_show_cost_code_explanation error: {e}")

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
            QMessageBox.information(self, _ui_t("ui.chrome.parent_row_content"), _ui_t("ui.chrome.no_parent_row_available_for_current_row"))
            return
        rec = self._record_by_id(parent.record_id)
        if rec is None:
            QMessageBox.information(self, _ui_t("ui.chrome.parent_row_content"), _ui_t("ui.chrome.no_flow_data_found_for_parent_row"))
            return
        cost_codes = getattr(self, "_costflow_cost_codes", None)
        if cost_codes is None:
            QMessageBox.information(self, _ui_t("ui.chrome.parent_row_content"), _ui_t("ui.chrome.cost_code_index_not_loaded_cannot_display"))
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

        level_key = {
            0: "split.level.none",
            1: "split.level.1",
            2: "split.level.2",
            3: "split.level.3",
        }.get(parent.level, "split.level.3")
        project_display = clean_text(parent.project_name)
        cost_code_display = clean_text(parent.cost_code)

        def chrome_text() -> tuple[str, str]:
            return (
                _ui_t("rowset.parent.title").format(
                    project=project_display or parent.row_id
                ),
                _ui_t("rowset.parent.hint").format(
                    level=_ui_t(level_key),
                    project=project_display,
                    cost_code=cost_code_display or _ui_t("rowset.parent.no_cost_code"),
                ),
            )

        title, hint_text = chrome_text()
        self._v2_open_rowset_dialog(
            title=title,
            hint_text=hint_text,
            build_rows_fn=build,
            chrome_text_factory=chrome_text,
        )

    def _v2_open_rowset_dialog(
        self,
        *,
        title: str,
        hint_text: str,
        build_rows_fn,
        chrome_text_factory=None,
    ):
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

        hint_label = None
        if hint_text:
            hint_label = QLabel(hint_text)
            hint_label.setWordWrap(True)
            hint_label.setStyleSheet(
                "color:#5f6368;background:#f1f3f4;border-radius:4px;padding:4px 8px;"
            )
            layout.addWidget(hint_label)

        grid = Grid(dropdown_provider=self._dropdown_options, parent=dlg)
        dlg.grid = grid
        state = {"show_all_columns": False, "sel_wired": False}

        tools = QHBoxLayout()
        btn_toggle = QPushButton(_ui_t("grid.columns.show_all"), dlg)
        btn_toggle.setCheckable(True)
        search_edit = QLineEdit(dlg)
        search_edit.setObjectName("rowset_search_edit")
        search_edit.setPlaceholderText(_ui_t("ui.chrome.ctrl_f_search_in_this_window"))
        search_edit.setClearButtonEnabled(True)
        tools.addWidget(btn_toggle)
        tools.addWidget(search_edit, 1)
        layout.addLayout(tools)
        layout.addWidget(grid, 1)

        sum_label = QLabel(_ui_t("ui.chrome.selection_amount_count_0_total_0_00_average_0_00"), dlg)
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
                    sum_label.setText(_ui_t("ui.chrome.selection_amount_count_0_total_0_00_average_0_00"))
                else:
                    tot = sum(vals)
                    sum_label.setText(
                        _ui_t("grid.selection.amount_stats_compact").format(count=len(vals), total=tot, average=tot / len(vals))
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
            btn_toggle.setText(_ui_t('grid.columns.show_current_view_only') if checked else _ui_t('grid.columns.show_all'))
            render()

        def retranslate() -> None:
            localized_title, localized_hint = (
                chrome_text_factory()
                if callable(chrome_text_factory)
                else (title, hint_text)
            )
            dlg.setWindowTitle(localized_title)
            if hint_label is not None:
                hint_label.setText(localized_hint)
            btn_toggle.setText(
                _ui_t("grid.columns.show_current_view_only")
                if state["show_all_columns"]
                else _ui_t("grid.columns.show_all")
            )
            search_edit.setPlaceholderText(
                _ui_t("ui.chrome.ctrl_f_search_in_this_window")
            )
            if hasattr(grid, "retranslate_headers"):
                grid.retranslate_headers()
            _update_sum()

        btn_toggle.toggled.connect(on_toggle)
        search_edit.textChanged.connect(_apply_search)
        render()
        dlg.retranslate = retranslate
        retranslate()

        QShortcut(QKeySequence("Ctrl+F"), dlg, activated=search_edit.setFocus)

        # 编辑联动: 弹窗里改单元格写回单一数据源并广播刷新所有窗口。
        dlg._v2_refresh = render
        grid.cellEdited.connect(self._v2_on_cell_edited)
        grid.cellsEdited.connect(self._v2_on_cells_edited)
        try:
            grid.contextRequest.connect(self._v2_grid_context_stub)
        except Exception:
            pass
        try:
            grid.headerMenuRequested.connect(self._v2_show_grid_header_menu)
        except Exception:
            pass
        try:
            grid.rowDoubleClicked.connect(lambda row_id, key, g=grid: self._v2_on_row_double_clicked(row_id, key, grid=g))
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
            QMessageBox.information(self, _ui_t("ui.chrome.contract_flow"), _ui_t("contract.processes.contract_required.message"))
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
                _ui_t("ui.chrome.contract_flow"),
                _ui_t("contract.processes.source_not_loaded.message"),
            )
            return
        if cost_codes is None:
            QMessageBox.information(self, _ui_t("ui.chrome.contract_flow"), _ui_t("contract.processes.dictionary_not_loaded.message"))
            return
        contracts_by_row = self._v2_build_contracts_by_row(eng)
        matched_leaf_ids = {
            rid
            for rid, c in (contracts_by_row or {}).items()
            if str((c or {}).get("contract_id") or "") == cid
        }
        if not matched_leaf_ids:
            QMessageBox.information(self, _ui_t("ui.chrome.contract_flow"), _ui_t("ui.chrome.no_flow_split_rows_matched_for_this_contract_yet"))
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
            QMessageBox.information(self, _ui_t("ui.chrome.contract_flow"), _ui_t("ui.chrome.no_flow_data_found_for_this_contract"))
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

        contract_display = contract_label or cid

        def chrome_text() -> tuple[str, str]:
            return (
                _ui_t("contract.processes.title").format(contract=contract_display),
                _ui_t("contract.processes.hint").format(
                    contract=contract_display,
                    record_count=len(record_ids),
                    split_count=len(matched_leaf_ids),
                ),
            )

        title, hint = chrome_text()
        self._v2_open_rowset_dialog(
            title=title,
            hint_text=hint,
            build_rows_fn=build,
            chrome_text_factory=chrome_text,
        )

    # 项目1: 门牌号筛选已删除，refresh_door_filter_options 改为 no-op。
    def refresh_door_filter_options(self):
        return

    def selected_sources(self):
        if getattr(self, "_v2_source_filter_pending", False):
            return set(self._v2_applied_source_values[0])
        return self._checked_or_unrestricted(self.cmb_source_filter)

    def selected_statuses(self):
        if getattr(self, "_v2_source_filter_pending", False):
            return set(self._v2_applied_source_values[1])
        return self._checked_or_unrestricted(self.cmb_status_filter)

    def _v2_capture_source_filter_selection(self):
        self._v2_applied_source_values = (
            self._checked_or_unrestricted(self.cmb_source_filter),
            self._checked_or_unrestricted(self.cmb_status_filter),
        )
        self._v2_applied_source_filter_payload = {
            "flow_types": list(self.cmb_source_filter.checked_data()),
            "statuses": list(self.cmb_status_filter.checked_data()),
        }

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
                self.lbl_dir_status.setText(_ui_t("ui.chrome.save_path_not_selected_yet"))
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
        self._v2_source_filter_pending = True
        lbl = getattr(self, "lbl_source_filter_pending", None)
        if lbl is not None:
            lbl.setText(_ui_t("ui.chrome.pending_filter_changes_click_confirm_filter_on_the_right_to_apply"))

    def _on_source_filter_confirmed(self):
        """点击数据源/状态的『确认筛选』后真正应用筛选。"""
        self._v2_source_filter_pending = False
        self._v2_capture_source_filter_selection()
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
                scope_ids = set(self._nav_resolve_project_ids(scope))
            except Exception:
                return None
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
            # 每个项目的 summary_pending_cost 已只合计独立 L1 权威事实一次；
            # L2/L3 是重叠范围，不能再次进入项目合计。
            unincurred += _f(v.get("summary_pending_cost"))
        unincurred = round(unincurred, 2)
        return budget, incurred, unincurred, round(incurred + unincurred, 2)

    def _v2_cost_totals_note_from_footer(self, rows, footer=None) -> str:
        """科目/费用类别视角状态栏直接取已经绑定权威范围的固定合计行。

        科目合计只消费独立 L1 事实一次；L2/L3 是重叠的完整范围，不能相加。不得再用项目总额
        ``max(0, 总预算−总已发生)`` 重算，否则会丢失逐 L1 人工锁及独立超支/结余。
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
            if footer is None:
                footer = next(
                    (r for r in (rows or []) if str(getattr(r, "row_id", "")) == "__totals__"),
                    None,
                )
            if footer is None:
                return ""

            def _fee_value(key):
                try:
                    return float(
                        str(footer.cells.get(key) or 0)
                        .replace(",", "")
                        .replace("$", "")
                    )
                except (TypeError, ValueError):
                    return 0.0

            from costflow.services.i18n import t

            return t("status.fee_cost_totals").format(
                budget=_fee_value("fee_budget_amount"),
                incurred=_fee_value("fee_incurred_dynamic_cost"),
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
        if self.__dict__.get("_v2_cloud_runtime") is not None:
            display = self.__dict__.get("_v2_cloud_financial_display")
            current_view = str(getattr(getattr(self, "_v2_view_mode", None), "value", "") or "")
            display_view = str(getattr(display, "view_key", "") or "")
            from costflow.services.cloud_financial_display import cloud_fixed_scope_summary_text
            from costflow.services.i18n import current_language

            fixed_text = ""
            if display is not None and display_view == current_view:
                flow_count = getattr(display, "scope_flow_count", None)
                if flow_count is not None:
                    metrics = display.project_metrics
                    fixed_text = cloud_fixed_scope_summary_text(
                        flow_count=flow_count,
                        budget=float(metrics.get("budget_amount", 0.0)),
                        dynamic=float(metrics.get("dynamic_cost", 0.0)),
                        language=current_language(),
                        financial_available=bool(getattr(display, "financial_available", True)),
                    )
            self._v2_grid_summary_bar.setText(fixed_text)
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
                state = self._v2_download_state()
                total = int(state.get("total_tasks", 0) or 0)
                success = int(state.get("succeeded_tasks", 0) or 0)
                failed = int(state.get("failed_tasks", 0) or 0)
                skipped = int(state.get("skipped_tasks", 0) or 0)
                done = min(
                    total,
                    int(state.get("downloaded_tasks", success + failed + skipped) or 0),
                )
                progress = f"{done}/{total}" if total else "0/0"
                download_note = t("status.download_progress").format(
                    progress=progress,
                    success=success,
                    failed=failed,
                    skipped=skipped,
                )
            # 科目/费用类别视角优先取已经绑定范围的固定合计行；其它视角
            # 回退同一 CostSummaryPresenter scope 事实。
            if self.__dict__.get("_v2_cloud_runtime") is not None:
                # Cloud mode is fail-closed: only the scope/view-bound financial
                # contract may populate totals.  A missing or stale cloud
                # contract must never expose the legacy local presenter as if it
                # were authoritative for the selected project.
                cost_note = self._v2_cloud_cost_totals_note()
            else:
                cost_note = self._v2_cost_totals_note_from_footer(
                    rows, footer
                ) or self._v2_cost_totals_note()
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
            QMessageBox.warning(self, _ui_t("ui.chrome.file_not_found"), _ui_t("scope_file.missing_path.message").format(path=path))
            return
        os.startfile(path)

    def show_header_menu(self, section, table=None):
        from costflow.services.i18n import current_language, t

        table = table or self.table
        field = self.table_model.column_key(section)
        label_text = self.table_model.column_label(
            section,
            language=current_language(),
        )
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
        from costflow.services.i18n import current_language, t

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
                label=self.table_model.column_label(
                    section,
                    language=current_language(),
                )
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
        record = self.record_at_model_row(row)
        if not record:
            return
        display = clean_text(self.table_model.data(index, Qt.ItemDataRole.DisplayRole))
        menu = QMenu(self)
        action_copy = menu.addAction(t("menu.table.copy_cell"))
        menu.addSeparator()
        action_download = menu.addAction(t("menu.table.download_row_attachments"))
        action_open_link = menu.addAction(t("menu.table.open_row_link"))
        action_open_folder = menu.addAction(t("menu.table.open_row_folder"))
        if not record.get("link") and not self._v2_can_resolve_record_link(record):
            action_open_link.setEnabled(False)
        action = menu.exec(table.viewport().mapToGlobal(pos))
        if action == action_copy:
            QApplication.clipboard().setText(display)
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
        from costflow.services.i18n import current_language, t_for_language

        labels = {
            "cost_summary": "成本汇总",
            "project_info": "项目信息",
            "flow": "流程视角",
            "contract_ledger": "合同台账",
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
        lang = language or current_language()
        return t_for_language(f"view.{mode}", lang, raw or t_for_language("view.data", lang))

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
                from costflow.services.indicator_views import build_name_to_code

                # Duplicate Project Names are ambiguous, not an invitation to
                # preselect whichever internal id was iterated last.
                name_to_pid = build_name_to_code(
                    [
                        {"project_id": pid, "project_name": name}
                        for pid, name in names.items()
                    ]
                )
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
        ("grid", "cost_summary", "view.cost_summary"),
        ("grid", "cost_summary_detail", "view.cost_summary_detail"),
        ("grid", "project_info", "view.project_info"),
        ("budget", "", "view.project_budget"),
        ("grid", "cost_code", "view.cost_code"),
        ("grid", "contract_ledger", "view.contract_ledger"),
        ("grid", "flow", "view.flow"),
        ("grid", "off_process_cost", "view.off_process_cost"),
        ("grid", "supplier", "view.supplier"),
        ("grid", "fee_category", "view.fee_category"),
        ("payment", "", "view.payment"),
    )

    def _v2_export_grid_view_specs(self):
        """供选列对话框/测试: 走主 grid 的视角 (ViewMode, 名)。"""
        from costflow.views.grid_columns import ViewMode

        out = []
        from costflow.services.i18n import t

        for kind, val, name_key in self._V2_EXPORT_VIEWS:
            if kind != "grid":
                continue
            try:
                out.append((ViewMode(val), t(name_key)))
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
        from costflow.services.error_guard import record_error_diagnostic

        written = []
        errors = []  # 只保留稳定操作身份和诊断号；原始异常仅进入诊断日志。

        def _record_err(operation_key, exc, **params):
            diagnostics_id = record_error_diagnostic(
                exc,
                context=f"project_hierarchy_export:{operation_key}",
            )
            errors.append(
                {
                    "operation_key": operation_key,
                    "params": params,
                    "diagnostics_id": diagnostics_id,
                }
            )

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        previous_export_language = self._v2_apply_export_ui_language(export_language)
        try:
            # 导出期间强制网格同步刷新(见 grid_controller._v2_grid_should_async): 否则 data-grid 视角
            # (流程/科目/供应商/费用类别)走异步快路径, export_snapshot 读到未重建的旧网格 →
            # 流程不全 + 供应商/工人/费用类别 sheet 空。finally 还原前清掉, 让还原刷新回正常异步路径。
            self._v2_export_in_progress = True
            for pid in pids:
                try:
                    self._v2_export_scope_to_project(pid, names.get(pid, pid))
                    sheets = []
                    for kind, view_val, view_name_key in self._V2_EXPORT_VIEWS:
                        try:
                            if kind == "grid":
                                self._v2_export_render_view(
                                    ViewMode(view_val), drop_cols.get(view_val, set())
                                )
                                sheets.append(
                                    self._v2_dyn_grid.export_snapshot(
                                        t(view_name_key),
                                        language=export_language,
                                        sheet_name_key=f"view.{view_val}",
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
                            _record_err(
                                "export.hierarchy.operation.view",
                                e,
                                view_key=view_name_key,
                                project_id=pid,
                            )
                    if sheets:
                        fallback = t("export.filename.project")
                        base = (
                            f"{safe_filename(pid, fallback=fallback)}_"
                            f"{safe_filename(names.get(pid, pid), fallback=fallback)}"
                        )
                        try:
                            written.append(self._v2_export_write_workbook(sheets, out_dir, base))
                        except PermissionError as e:
                            _record_err(
                                "export.hierarchy.operation.write_permission",
                                e,
                                filename=f"{base}.xlsx",
                            )
                        except Exception as e:  # noqa: BLE001 — 写盘失败(openpyxl): 单独记, 别误归视角
                            _record_err(
                                "export.hierarchy.operation.write",
                                e,
                                filename=f"{base}.xlsx",
                            )
                except Exception as e:  # noqa: BLE001 — 单项目失败不连累其余
                    _record_err("export.hierarchy.operation.project", e, project_id=pid)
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

        def _render_export_error(item):
            params = dict(item["params"])
            view_key = params.pop("view_key", "")
            if view_key:
                params["view"] = t(view_key)
            operation = t(item["operation_key"]).format(**params)
            return t("export.hierarchy.failure_item").format(
                operation=operation,
                diagnostics_id=item["diagnostics_id"],
            )

        detail = (
            "\n".join(_render_export_error(item) for item in errors[:6])
            if errors
            else t("export.hierarchy.failed_detail_empty")
        )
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
            "cloud_project_id": getattr(self, "_v2_cloud_project_id", None),
            "cloud_selected_project_ids": tuple(
                getattr(self, "_v2_cloud_selected_project_ids", ()) or ()
            ),
        }

    def _v2_export_restore_state(self, saved):
        self._v2_suppress_project_default_view = saved.get("suppress", False)
        self._nav_scope = saved.get("nav_scope")
        self._v2_summary_display_filter = saved.get("summary_filter")
        if saved.get("cloud_project_id") is not None:
            self._v2_cloud_project_id = saved["cloud_project_id"]
            self._v2_cloud_selected_project_ids = tuple(
                saved.get("cloud_selected_project_ids") or ()
            )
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
                if self._v2_cloud_authority_active():
                    self._v2_bind_local_view(view, render=True)
                else:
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
        if self._v2_cloud_authority_active():
            self._v2_cloud_project_id = str(pid)
            self._v2_cloud_selected_project_ids = (str(pid),)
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
        if self._v2_cloud_authority_active():
            if not self._v2_load_authoritative_view_for_export(view_mode):
                raise RuntimeError(
                    "authoritative cloud export scope did not reach a complete terminal"
                )
        else:
            self._v2_refresh_grid()

    def _v2_export_budget_sheet(self, pid, language: str | None = None):
        """项目预算 sheet(所见即所得): 把预算工作簿 scope 到该项目、重载, 取当前预算版本表(BudgetSheetWidget
        的 QTableView, 含合并/样式)做通用快照。该项目无预算 → None。"""
        from costflow.services.i18n import current_language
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
            _ui_t_for_language("view.project_budget", language or current_language()),
            language=language,
        )

    def _v2_export_payment_sheet(self, language: str | None = None):
        """付款视角 sheet(所见即所得): 已 scope 到该项目, 切到付款视角(载入付款控件)再用其自身
        ``export_sheets()`` 导出。单项目→取该项目 sheet(非汇总), 重命名「付款视角」。无数据返回 None。"""
        from costflow.services.excel_workbook_export import ExportSheet
        from costflow.services.i18n import current_language, t_for_language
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
            name=_ui_t_for_language("view.payment", lang),
            columns=src.columns,
            rows=src.rows,
            freeze_header_rows=getattr(src, "freeze_header_rows", 1),
            merges=getattr(src, "merges", []),
            outline_levels=getattr(src, "outline_levels", []),
            collapsed_rows=getattr(src, "collapsed_rows", []),
            charts=getattr(src, "charts", []),  # 原生 Excel 柱状+折线图(随表带出)
        )

    def _v2_current_project_budget_export_sheet(self, language: str | None = None):
        """Snapshot the visible Project Budget tab without consulting the hidden grid."""

        from costflow.services.i18n import current_language
        from costflow.services.project_export import qtableview_to_export_sheet

        workbook = getattr(self, "_v2_budget_workbook", None)
        tabs = getattr(workbook, "tabs", None)
        if tabs is None:
            return None
        page = tabs.currentWidget()
        table = getattr(page, "table", None)
        if table is None:
            return None
        name = str(tabs.tabText(tabs.currentIndex()) or "").strip()
        return qtableview_to_export_sheet(
            table,
            name or self._v2_current_view_label(language or current_language()),
            language=language,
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

        from costflow.services.i18n import current_language, t
        from costflow.views.grid_columns import column_title_for_language, visible_columns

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
        language = current_language()
        for vm, name in grid_views:
            view_value = str(getattr(vm, "value", ""))
            header = QLabel(f"【{t(f'view.{view_value}', name)}】")
            header.setStyleSheet("font-weight:bold; color:#107c41; margin-top:6px;")
            il.addWidget(header)
            for c in visible_columns(vm):
                key = str(getattr(c, "key", ""))
                cb = QCheckBox(
                    column_title_for_language(
                        key,
                        str(getattr(c, "label", "") or key),
                        language,
                    )
                )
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
        from costflow.views.grid_columns import ViewMode as _VMExp

        view_mode = getattr(self, "_v2_view_mode", None)
        if view_mode == _VMExp.COST_REPORT:
            QMessageBox.information(
                self,
                t("export.generic.title"),
                t("export.cost_report.native_only"),
            )
            return
        if view_mode == _VMExp.PROJECT_BUDGET:
            cloud_active = bool(
                callable(getattr(self, "_v2_cloud_authority_active", None))
                and self._v2_cloud_authority_active()
            )
            if cloud_active and not self._v2_load_authoritative_view_for_export(view_mode):
                QMessageBox.warning(
                    self,
                    t("export.generic.title"),
                    t("export.cloud.incomplete"),
                )
                return
            from costflow.services.i18n import current_language

            export_language = current_language()
            previous_export_language = None
            if mode == "excel":
                export_language = self._v2_pick_export_language()
                if export_language is None:
                    return
                previous_export_language = self._v2_apply_export_ui_language(
                    export_language
                )
            try:
                sheet = self._v2_current_project_budget_export_sheet(export_language)
            finally:
                if previous_export_language is not None:
                    self._v2_restore_export_ui_language(previous_export_language)
            if sheet is None:
                QMessageBox.information(
                    self,
                    t("export.generic.title"),
                    t("export.generic.none"),
                )
                return
            path, _ = QFileDialog.getSaveFileName(
                self,
                t(f"export.current.{mode}_title"),
                self.script_dir(),
                "Excel Files (*.xlsx)" if mode == "excel" else "CSV Files (*.csv)",
            )
            if not path:
                return
            if mode == "excel":
                from costflow.services.excel_workbook_export import export_views

                export_views([sheet], path)
            else:
                with open(path, "w", newline="", encoding="utf-8-sig") as file:
                    writer = csv.writer(file)
                    writer.writerow([column.label for column in sheet.columns])
                    for row in sheet.rows:
                        writer.writerow([cell.value for cell in row])
            QMessageBox.information(
                self,
                t("export.generic.success_title"),
                t("export.generic.success").format(path=path),
            )
            return
        # 付款视角(大改造III C, req6): 当前是付款视角 → 导出复合控件各标签为多 sheet 带样式工作簿。
        try:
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
            cloud_active = bool(
                callable(getattr(self, "_v2_cloud_authority_active", None))
                and self._v2_cloud_authority_active()
            )
            if cloud_active and not self._v2_load_authoritative_view_for_export(
                self._v2_view_mode
            ):
                QMessageBox.warning(
                    self,
                    t("export.generic.title"),
                    t("export.cloud.incomplete"),
                )
                return
            grid = self._v2_dyn_grid
            model = grid.model()
            if model is not None and model.columnCount() and any(
                not grid.isRowHidden(index) for index in range(model.rowCount())
            ):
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
                            sheet_name_key=f"view.{self._v2_view_mode.value}",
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
                    v2_rows = self._v2_grid_export_rows()
                    if not v2_rows:
                        QMessageBox.information(self, t("export.generic.title"), t("export.generic.none"))
                        return
                    with open(path, "w", newline="", encoding="utf-8-sig") as f:
                        writer = csv.DictWriter(f, fieldnames=list(v2_rows[0].keys()))
                        writer.writeheader()
                        writer.writerows(v2_rows)
                QMessageBox.information(
                    self, t("export.generic.success_title"), t("export.generic.success").format(path=path)
                )
                return
            if cloud_active:
                QMessageBox.information(
                    self,
                    t("export.generic.title"),
                    t("export.generic.none"),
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
        from costflow.services.i18n import current_language
        from costflow.views.grid_columns import column_title_for_language

        language = current_language()
        # Hidden-column preferences are already applied by GridModel.columns().
        # Do not consult QHeaderView hidden state here: frozen columns are
        # implemented by hiding sections in the main view and showing them in
        # the frozen overlay, but they are still visible to the user.
        visible_cols = list(enumerate(cols))
        # Disambiguate duplicate Chinese labels by suffixing with column key.
        label_index = {}
        labels = []
        for _, c in visible_cols:
            base = column_title_for_language(c.key, c.label or c.key, language)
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






    def show_about(self):
        # 普通用户的「软件信息」只展示名称、版本、用途和开发者。
        from PyQt6.QtWidgets import QTextBrowser

        from costflow.about_content import about_html
        from costflow.services import i18n

        try:
            from costflow import __version__ as _semver

            version_label = _semver
        except Exception:
            version_label = ""
        is_en = i18n.is_english()

        dialog = QDialog(self)
        dialog.setWindowTitle(i18n.t("about.title", "软件信息"))
        dialog.resize(480, 280)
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


def _run_startup_login_gate(
    window,
    *,
    login_gate=None,
    error_reporter=None,
) -> bool:
    """Delegate startup admission to the cloud-authority controller."""
    from costflow.app.controllers.cloud_authority import run_cloud_startup_gate

    return run_cloud_startup_gate(
        window,
        login_gate=login_gate,
        error_reporter=error_reporter,
    )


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
            instance_app_id,
            take_preacquired_guard,
        )

        _si_guard = take_preacquired_guard()
        if _si_guard is None:
            _si_guard = SingleInstanceGuard(instance_app_id("CostFlow"))
            if not _si_guard.try_acquire():
                # 像微信/Chrome: 直接把已开着的窗口拉到前台(最小化则还原), 不弹框、不再多开。
                # 万一定位不到老窗口(极端情况)再回退到提示框, 至少告诉用户它已在运行。
                if not activate_existing_window(_si_guard.holder_pid()):
                    from PyQt6.QtWidgets import QMessageBox

                    QMessageBox.information(
                        None,
                        "CostFlow",
                        _ui_t("app.single_instance.message"),
                    )
                return
        # 挂到 app 上, 锁随进程存活, 进程退出/对象析构时自动释放。
        app._costflow_single_instance = _si_guard
    except Exception as e:  # noqa: BLE001 - guard must never block legit startup
        print(f"single-instance guard warning: {e}")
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
    # The startup gate owns DB setup and admits the window only after an active
    # server-confirmed cloud session. Any exception remains fail-closed.
    if not _run_startup_login_gate(window):
        # The gate can be cancelled after a login/first-read QThread has started.
        # Use the same visible, non-destructive close as an admitted workspace.
        window._v2_close_confirmation_granted = True
        window.close()
        if window.__dict__.get("_v2_close_retry_scheduled"):
            app.exec()
        return
    window.show()
    # Deferred startup work — scheduled only now (post-login, post-show) so it never
    # runs inside the login gate's modal loop (see MainWindow.__init__).
    QTimer.singleShot(0, window.ensure_costflow)
    QTimer.singleShot(0, window.ask_initial_lark_refresh)
    QTimer.singleShot(0, window._v2_start_presence)  # Phase 3 在线心跳
    from costflow.app.controllers.resource_retirement import start_resource_retirement

    QTimer.singleShot(0, lambda: start_resource_retirement(window))
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
