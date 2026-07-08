"""Workbook loading and v2-state initialization for the main window.

Extracted verbatim from ``CostFlow.py`` as a behavior-preserving mixin (an
intermediate step toward a fully composed controller). ``MainWindow`` mixes
``WorkbookMixin`` in, so every ``self`` reference resolves through the normal
MRO and runtime behavior is unchanged.

The v2 loader / split engine / cache live in ``costflow`` and are imported
lazily inside the methods; ``ExcelLoadWorker``/``LarkProLoadWorker``/
``SplitPrecomputeWorker`` come from ``costflow.workers``.
"""

from __future__ import annotations

import os

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QFileDialog, QMessageBox

from costflow.paths import inputs_dir
from costflow.workers import (
    ExcelLoadWorker,
    LarkProLoadWorker,
    SplitPrecomputeWorker,
)


class WorkbookMixin:
    """Default/selected workbook load, v2 pipeline wiring and split precompute."""

    def ensure_db_only(self):
        """Open just the SQLite DB + build the cloud client — no heavy warm-up.

        Split out of :meth:`ensure_costflow` (Phase 1 登录) so ``main()`` can open
        the database and run the login gate *before* the cache / split / cost-code
        warm-up and before the window is shown. Idempotent; safe to call repeatedly.
        """
        if self._costflow_db is None:
            try:
                from costflow.db import default_db_path, open_db

                self._costflow_db = open_db(default_db_path(self.script_dir()))
            except Exception as e:
                print(f"costflow db open warning: {e}")
        if self._costflow_db is not None and self._costflow_cloud is None:
            try:
                from costflow.services.cloud import CloudClient

                self._costflow_cloud = CloudClient(self._costflow_db)
                self._costflow_cloud.restore_user_from_settings()
                # Embed server URL/anon key so users never see server settings.
                # Skip under pytest so the suite never auto-connects to prod.
                if not os.environ.get("PYTEST_CURRENT_TEST"):
                    self._costflow_cloud.ensure_default_config()
            except Exception as e:
                print(f"cloud client init warning: {e}")
        return self._costflow_db

    def ensure_costflow(self):
        """Initialise the costflow package state on first use (item 10 + 14)."""
        # Full-init marker is the *cache*, not the DB: ensure_db_only() (login
        # gate) may have already opened the DB, but this heavy warm-up must still
        # run exactly once.
        if self._costflow_cache is not None:
            return
        try:
            from costflow.db import default_db_path, open_db
            from costflow.services.cache import AutoCacheService

            if self._costflow_db is None:
                db_path = default_db_path(self.script_dir())
                self._costflow_db = open_db(db_path)
            self._costflow_cache = AutoCacheService(
                self.script_dir(), self._costflow_db, parent=self
            )
            # Offer crash-recovery prompt if last run was unclean.
            snap = self._costflow_cache.offer_recovery()
            if snap:
                reply = QMessageBox.question(
                    self,
                    "上次启动异常",
                    f"检测到上次运行未正常退出。\n\n是否查看自动缓存快照：\n{os.path.basename(snap.path)}",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if reply == QMessageBox.StandardButton.Yes:
                    os.startfile(os.path.dirname(snap.path))
            self._costflow_cache.start()
            # ★更新后强制完整重算(owner 2026-06-23): 软件更新后, 算法/代码可能变了。若用户只更新代码
            # 不重算数据, 界面显示的还是「旧逻辑算出来的数」——是错的。这里比对「上次完整重算时的版本」
            # 与当前 __version__: 不一致(=更新过, 或首次装本特性)→ 标记挂起; 等数据加载完成
            # (_on_v2_loaded)自动跑一次完整重拆(= owner 手动「重新识别」同一套, 用当前代码重算预算/
            # 合同/工人 + 全量重拆+重识别)。重算真正完成才记下版本号(见 _on_split_precompute_finished /
            # _v2_store_recompute_version), 故中途崩溃下次仍会重算, 绝不"只更新不重算"。
            try:
                from costflow import __version__ as _cur_ver
                from costflow.db import SettingsDAO

                _last_ver = SettingsDAO(self._costflow_db).get("app.recompute_version")
                self._v2_pending_version_recompute = str(_last_ver or "") != str(_cur_ver)
                if self._v2_pending_version_recompute:
                    print(f"version recompute pending: {_last_ver!r} → {_cur_ver!r}")
            except Exception as e:  # noqa: BLE001 — 检测失败不挡启动(退化为不强制重算)
                print(f"version recompute check warning: {e}")
                self._v2_pending_version_recompute = False
            # Phase 4 M4.4 — 同步驱动: 定时把本地改动推云 + 拉别机改动。仅在云端已配置 + 已登录时起
            # (单机/离线/未登录/测试不起 → 不联网、不积压)。
            try:
                cloud = getattr(self, "_costflow_cloud", None)
                business_api_mode = False
                try:
                    from costflow.services.business_api_read_models import (
                        business_api_read_models_enabled,
                    )

                    business_api_mode = business_api_read_models_enabled(self._costflow_db)
                except Exception:
                    business_api_mode = False
                if business_api_mode:
                    try:
                        self._costflow_db.set_outbox_enabled(False)
                    except Exception:
                        pass
                    self._costflow_sync_driver = None
                elif (
                    cloud is not None
                    and getattr(cloud, "is_configured", False)
                    and getattr(cloud, "is_logged_in", False)
                    and not os.environ.get("PYTEST_CURRENT_TEST")
                ):
                    # 同步根治 第1层: 本机已接入云同步 → 武装 outbox 触发器(持久), 此后「写镜像表即入队」,
                    # 任何写入点(含裸 SQL)都不可能漏同步。单机/未配置不武装 → 触发器空转、队列不积压。
                    try:
                        self._costflow_db.set_outbox_enabled(True)
                    except Exception:
                        pass
                    from costflow.services.sync_driver import SyncDriverService
                    from costflow.services.sync_engine import SyncEngine

                    self._costflow_sync_driver = SyncDriverService(
                        SyncEngine(cloud, self._costflow_db), parent=self
                    )
                    # B4: 每次后台同步结束回 UI 线程刷新「同步冲突」角标(信号跨线程自动排队, 安全)。
                    cb = getattr(self, "_v2_on_background_sync_finished", None)
                    if cb is not None:
                        self._costflow_sync_driver.syncFinished.connect(cb)
                    # A2: 开机对齐开始 → 状态栏提示「正在从云端同步…」(跨线程信号自动排队回 UI 线程)。
                    cb_start = getattr(self, "_v2_on_background_sync_started", None)
                    if cb_start is not None:
                        self._costflow_sync_driver.syncStarted.connect(cb_start)
                    # A2: 同步失败也要清提示, 否则卡屏上。
                    cb_fail = getattr(self, "_v2_on_background_sync_failed", None)
                    if cb_fail is not None:
                        self._costflow_sync_driver.syncFailed.connect(cb_fail)
                    self._costflow_sync_driver.start()
                    # S3 同步重做(2026-06-26): 开机不再「数行数对账 → 不一致就全量重下整库 + 强制去重重拆」。
                    # owner 报障"每次开机全量重下"的根因 = 本机与云端有效行数几乎总不等(云端 1425 合同 vs 本机
                    # 活 770、split_rows 只手动行上云等), 故 converge_if_needed 几乎每次都判不一致 →
                    # reconcile_and_converge 清零水位线全量 pull + _dedup_stable_ids_once(force) 重拆 43k 行 = 卡。
                    # 改为开机只做**增量 sync**: 首次(空库/水位线=0)仍一次性拉全量(必要), 之后只拉「比水位线新」的
                    # 几行 → 冷启对齐拉≈0、不重拆。「存量补齐」的罕见需求保留为手动「一键全量补齐」按钮
                    # (views/reconcile_dialog.ReconcileDialog, 由 main_window 账户菜单开)。
                    # flag=COSTFLOW_NO_STARTUP_CONVERGE(默认开); 置 0 回到旧的开机自动对齐(零行为差, 供回退)。
                    if os.environ.get("COSTFLOW_NO_STARTUP_CONVERGE", "1") != "0":
                        self._costflow_sync_driver.sync_async()
                    else:
                        self._costflow_sync_driver.converge_async()
            except Exception as e:
                print(f"sync driver init warning: {e}")
                self._costflow_sync_driver = None
            # B4: 启动时先按本地 conflict_log 刷一次冲突角标(联网与否都刷)。
            try:
                refresh_badge = getattr(self, "_v2_refresh_conflict_badge", None)
                if refresh_badge is not None:
                    refresh_badge()
            except Exception as e:
                print(f"conflict badge refresh warning: {e}")
            # 硬化 A4: 后台检查更新 / 是否受支持(版本过旧→只读)。没配清单地址=静默不做。
            # 测试环境不查(PYTEST_CURRENT_TEST), 不联网、不锁只读。
            try:
                if not os.environ.get("PYTEST_CURRENT_TEST"):
                    from costflow import __version__ as _cf_version
                    from costflow.services.update_checker import (
                        UpdateCheckService,
                        resolve_manifest_url,
                    )

                    # ★2.1.10 长效修法(2026-06-24): 上次换码助手失败留了 UPDATE_FAILED marker →
                    # 弹原生 msgbox 引导用户走 fix_update.cmd 救援(app 之外跑, 不受当前进程锁干扰)。
                    # 缺陷 ④ 的修复让助手不再冒装成功 — 这里是它的"主动反馈"出口。删 marker 防再弹。
                    # ★2026-06-25 Velopack 迁移: Velopack 装的版本不走老 update_apply 换码助手, 那套
                    # marker (UPDATE_FAILED/OK/HELPER_ALIVE) 对它无意义且会误弹救援框抢占"发现新版"提示。
                    # Velopack 装的: 跳过 marker 检查 + 清掉残留 marker (老路径升级遗留的)。
                    try:
                        from costflow.services.update_apply import (
                            check_and_prompt_swap_failure,
                            clear_swap_markers,
                        )
                        from costflow.services.velopack_bridge import is_velopack_installed

                        if is_velopack_installed():
                            clear_swap_markers()  # 清老路径遗留 marker, Velopack 不用这套
                        else:
                            check_and_prompt_swap_failure(self)
                    except Exception as me:  # noqa: BLE001
                        print(f"swap-failure marker check warning: {me}")

                    url = resolve_manifest_url(self._costflow_db)
                    if url:
                        # ★db 传进去: 让服务把成功取到的 manifest 缓存到 settings, 网断时按
                        # 7天宽限期续命(>7天才切只读弹「请联网」), 而不是网一掉就锁人。
                        self._costflow_update_checker = UpdateCheckService(
                            _cf_version, url, parent=self, db=self._costflow_db
                        )
                        on_ok = getattr(self, "_v2_on_update_check", None)
                        on_err = getattr(self, "_v2_on_update_check_failed", None)
                        if on_ok is not None:
                            self._costflow_update_checker.checkFinished.connect(on_ok)
                        if on_err is not None:
                            self._costflow_update_checker.checkFailed.connect(on_err)
                        self._costflow_update_checker.check_async()
                        # ★对抗 review H2 修复(2026-06-24): 加 4h 周期复检 QTimer。原行为=只在开机查
                        # 一次, 网瞬断/出差宽限期被一次性触发后用户只能重启才能恢复。周期复检让网恢复
                        # 后 ≤4h 自动解锁(成功响应 → supported 路径 → _v2_on_update_check 清空 readonly)。
                        try:
                            from PyQt6.QtCore import QTimer

                            self._costflow_update_timer = QTimer(self)
                            self._costflow_update_timer.setInterval(4 * 60 * 60 * 1000)  # 4h
                            self._costflow_update_timer.timeout.connect(
                                self._costflow_update_checker.check_async
                            )
                            self._costflow_update_timer.start()
                        except Exception as te:  # noqa: BLE001
                            print(f"update periodic timer init warning: {te}")
            except Exception as e:
                print(f"update checker init warning: {e}")
                self._costflow_update_checker = None
            # owner 2026-06-18: 本地翻译模型随软件附带 → 开机后台把附带模型「移植」进用户的 Ollama
            # 仓库(纯本地文件拷贝, 免 1GB 下载)。未附带(开发态)/已就绪则自动跳过。测试环境不做。
            # 回调跑在后台线程, 只 print 不碰 UI(Qt 控件须主线程)。详见 services/model_provision。
            try:
                if not os.environ.get("PYTEST_CURRENT_TEST"):
                    from costflow.services.model_provision import ensure_translation_model_async

                    def _on_provision_done(result):
                        if result.get("provisioned"):
                            print(f"[translation model] provisioned: {result['provisioned']}")
                        elif result.get("status") == "error":
                            print(f"[translation model] provision error: {result.get('detail')}")

                    ensure_translation_model_async(on_done=_on_provision_done)
            except Exception as e:
                print(f"translation model provision warning: {e}")
            # 彻底免装 Ollama(owner 2026-06-18): 有附带运行时则开机后台预热内置引擎, 让首次翻译不等。
            # 无附带(开发态/用户已自装 Ollama)自动跳过; 测试不做。详见 services/ollama_runtime。
            try:
                if not os.environ.get("PYTEST_CURRENT_TEST"):
                    from costflow.services.ollama_runtime import warm_engine_async

                    warm_engine_async()
            except Exception as e:
                print(f"ollama warm warning: {e}")
            # Phase 1.5 — persistent split-row cache service.
            try:
                from costflow.services.split_cache import SplitCacheService

                self._costflow_split_cache = SplitCacheService(self._costflow_db)
            except Exception as e:
                print(f"SplitCacheService init warning: {e}")
                self._costflow_split_cache = None
            # Restore persisted view prefs (Batch B4).
            try:
                hidden_by_mode = self._costflow_cache.get_user_pref("hidden_columns_by_mode", None)
                if isinstance(hidden_by_mode, dict):
                    self._v2_hidden_keys_by_mode = {
                        str(k): set(v or []) for k, v in hidden_by_mode.items()
                    }
                    self._v2_hidden_keys = set(
                        self._v2_hidden_keys_by_mode.get("flow", self._v2_hidden_keys)
                    )
                else:
                    hidden = self._costflow_cache.get_user_pref("hidden_columns", None)
                    if isinstance(hidden, list):
                        self._v2_hidden_keys = set(hidden)
            except Exception as e:
                print(f"restore hidden_columns failed: {e}")
            try:
                frozen_by_mode = self._v2_display_pref_get("frozen_columns_by_mode", None)
                if isinstance(frozen_by_mode, dict):
                    self._v2_frozen_count_by_mode = {
                        str(k): max(0, int(v or 0)) for k, v in frozen_by_mode.items()
                    }
            except Exception as e:
                print(f"restore frozen_columns_by_mode failed: {e}")
            try:
                collapsed_by_mode = self._v2_display_pref_get("collapsed_groups_by_mode", None)
                if isinstance(collapsed_by_mode, dict):
                    self._v2_collapsed_groups_by_mode = {
                        str(k): set(v or []) for k, v in collapsed_by_mode.items()
                    }
            except Exception as e:
                print(f"restore collapsed_groups_by_mode failed: {e}")
            try:
                # R5/R15: 恢复「折叠隐藏了哪些列」, 重开后展开能精确恢复(配合 _v2_on_group_toggle)。
                chid_by_mode = self._v2_display_pref_get("collapse_hidden_by_mode", None)
                if isinstance(chid_by_mode, dict):
                    self._v2_collapse_hidden_by_mode = {
                        str(k): {str(g): set(s or []) for g, s in (v or {}).items()}
                        for k, v in chid_by_mode.items()
                    }
            except Exception as e:
                print(f"restore collapse_hidden_by_mode failed: {e}")
            self._load_source_meta()
        except Exception as e:
            print(f"costflow init warning: {e}")
        # Pre-load the cost-code index so the cost-code dropdown is populated
        # before the first workbook even loads (cheap, file lives next to the
        # script).
        try:
            from costflow.cost_code import load_cost_codes, seed_dict_if_empty

            if self._costflow_cost_codes is None:
                if self._costflow_db is not None:
                    # DB 为准（空时从 xlsx 播种）；DB 不可用时退回直接读 xlsx。
                    self._costflow_cost_codes = seed_dict_if_empty(
                        self._costflow_db, inputs_dir(self.script_dir())
                    )
                else:
                    self._costflow_cost_codes = load_cost_codes(inputs_dir(self.script_dir()))
        except Exception as e:
            print(f"cost_code preload warning: {e}")

    def _schedule_presenter_cache_warm(self, delay_ms: int = 3000) -> None:
        import os

        if os.environ.get("PYTEST_CURRENT_TEST"):
            return
        QTimer.singleShot(max(0, int(delay_ms)), self._warm_presenter_caches_async)

    def _warm_presenter_caches_async(self) -> None:
        import os
        import threading

        if os.environ.get("PYTEST_CURRENT_TEST"):
            return
        # 卡顿根治 P3(错峰): 后台重拆运行中不再同时预热(三线程抢同一把库锁会饿死主线程);
        # 改挂到重拆 finished_ok 之后再 warm(见 _on_split_precompute_finished)。
        if getattr(self, "_split_precompute_worker", None) is not None:
            self._presenter_warm_deferred = True
            return
        db = self._costflow_db
        if db is None:
            return

        def run() -> None:
            try:
                from costflow.services.business_api_read_models import (
                    load_cost_summary_view_for_desktop,
                )

                load_cost_summary_view_for_desktop(
                    db,
                    getattr(self, "_costflow_cloud", None),
                    include_unconfirmed=False,
                )
            except Exception as e:
                print(f"presenter cache warm warning: {e}")

        threading.Thread(target=run, daemon=True).start()

    def load_default_excel(self, startup=False, allow_during_refresh=False):
        self.ensure_costflow()
        try:
            from costflow.db import FlowTransactionDAO

            if self._costflow_db is not None and FlowTransactionDAO(self._costflow_db).count() > 0:
                self.load_excel(
                    "SQLite:flow_transactions",
                    silent=startup,
                    allow_during_refresh=allow_during_refresh,
                )
                return
        except Exception as e:
            print(f"SQLite default load warning: {e}")
        self.lbl_excel_status.setText("尚无 SQLite 数据，请自动更新或手动导入源文件")
        self.lbl_excel_status.setStyleSheet("color: #5f6368; font-weight: bold;")
        if not startup:
            QMessageBox.information(
                self,
                "尚无数据",
                "当前 SQLite 中没有线上源数据。\n\n请使用“自动更新”下载线上数据，或使用“手动导入”导入 Speed/Payment/Ramp 源文件。",
            )

    def select_excel_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择 Lark&Ramp 动态数据 Excel",
            inputs_dir(self.script_dir()),
            "Excel Files (*.xlsm *.xlsx)",
        )
        if path:
            self.load_excel(path)

    def load_excel(self, path, silent=False, allow_during_refresh=False):
        if self.download_active and not self.confirm_cancel_for_refilter():
            return
        if self.refresh_active() and not allow_during_refresh:
            QMessageBox.information(
                self, "正在更新", "当前正在更新 Lark/Ramp 数据源，请等待完成后再导入 Excel。"
            )
            return
        self.silent_excel_load = silent
        self.set_loading_state(True, f"正在后台导入：{os.path.basename(path)} ...")
        if self.lark_refresh_progress.isVisible() or self.ramp_refresh_progress.isVisible():
            self.update_lark_refresh_stage("正在展示数据", 96)
            self.update_ramp_refresh_stage("正在展示数据", 96)
        self._v2_load_workbook(path, silent=silent)

    def set_loading_state(self, loading, text=None):
        busy = loading
        self.btn_auto_excel.setEnabled(not busy)
        self.btn_refresh_lark_data.setEnabled(not busy)
        self.btn_select_excel.setEnabled(not busy)
        self.btn_excel_help.setEnabled(not busy)
        if loading and (
            self.lark_refresh_progress.isVisible() or self.ramp_refresh_progress.isVisible()
        ):
            text = "正在展示数据"
        if text:
            self.lbl_excel_status.setText(text)
            self.lbl_excel_status.setStyleSheet("color: #174ea6; font-weight: bold;")

    def on_excel_loaded(self, path, records):
        if self.lark_refresh_progress.isVisible() or self.ramp_refresh_progress.isVisible():
            if self.lark_refresh_progress.isVisible():
                self.update_lark_refresh_stage("正在展示数据", 98)
            if self.ramp_refresh_progress.isVisible():
                self.update_ramp_refresh_stage("正在展示数据", 98)
        self.excel_path = path
        self.all_records = records
        # C0: 记录「此刻已加载的源数据指纹」, 供后台同步完成判断「要不要真重导」(指纹没变就跳过, 不卡 UI)。
        fp_fn = getattr(self, "_v2_source_data_fingerprint", None)
        if fp_fn is not None:
            try:
                self._v2_loaded_source_fingerprint = fp_fn()
            except Exception:
                pass
        # C3+ Stage A(信息数据网络): 记录主数据指纹基线, 供后台同步判断「哪类主数据变了」→ 传播重识别
        # (载入时识别本就最新, 故基线即此刻状态; 之后同步带来的主数据变更据此触发沿依赖链传播)。
        mfp_fn = getattr(self, "_v2_master_data_fingerprints", None)
        if mfp_fn is not None:
            try:
                self._v2_loaded_master_fingerprints = mfp_fn()
            except Exception:
                pass
        self.failed_task_list = []
        self.column_filters = {}
        self.refresh_header_filter_styles()
        self.refresh_door_filter_options()
        self.apply_filters()
        self.lbl_excel_status.setText(f"已分析 {len(records)} 条数据")
        self.lbl_excel_status.setStyleSheet("color: #188038; font-weight: bold;")
        if self.lark_refresh_progress.isVisible() or self.ramp_refresh_progress.isVisible():
            self.lark_refresh_progress.setValue(100)
            self.lark_refresh_progress.setFormat("100%")
            self.ramp_refresh_progress.setValue(100)
            self.ramp_refresh_progress.setFormat("100%")
            QTimer.singleShot(1200, lambda: self.lark_refresh_progress.setVisible(False))
            QTimer.singleShot(1200, lambda: self.ramp_refresh_progress.setVisible(False))
            QTimer.singleShot(1200, lambda: self.speed_refresh_progress.setVisible(False))
            QTimer.singleShot(1200, lambda: self.payment_refresh_progress.setVisible(False))
        if not self.silent_excel_load:
            QMessageBox.information(self, "导入完成", f"已导入 {len(records)} 行 Lark/Ramp 数据。")
        self.silent_excel_load = False

    def on_excel_failed(self, error):
        self.lbl_excel_status.setText("导入失败")
        self.lbl_excel_status.setStyleSheet("color: #d93025; font-weight: bold;")
        if not self.silent_excel_load:
            QMessageBox.warning(
                self,
                "Excel 导入失败",
                f"无法识别所选 Excel。\n\n{self.excel_requirements_text()}\n\n错误详情：{error}",
            )
        self.silent_excel_load = False

    def _v2_load_workbook(self, path, silent=False):
        """Kick off the new costflow pipeline on a QThread (Batch A1)。

        修#4 A.5(silent race·2026-06-24): ``silent`` 经闭包**按本次加载捕获**传给 ``_on_v2_loaded``,
        取代原先读共享实例变量 ``self.silent_excel_load`` —— 后者在「同步重导(silent=True)」与「手动
        导入(silent=False)」并发时会被对方覆盖, 导致同步重导误弹「导入完成 N 行」模态框(阻塞 UI=卡)。
        每次加载各看各的 silent, 不再串。flag COSTFLOW_PER_LOAD_SILENT=0 退回老共享变量行为。"""
        self.ensure_costflow()
        if self._costflow_load_worker is not None and self._costflow_load_worker.isRunning():
            self._costflow_load_worker.wait(200)
        worker = LarkProLoadWorker(path, self.script_dir(), self._costflow_db)
        if os.environ.get("COSTFLOW_PER_LOAD_SILENT", "1") != "0":
            worker.loaded.connect(lambda *a, _s=silent: self._on_v2_loaded(*a, silent=_s))
        else:
            worker.loaded.connect(self._on_v2_loaded)
        worker.failed.connect(self._on_v2_load_failed)
        worker.finished.connect(lambda: self.set_loading_state(False))
        self._costflow_load_worker = worker
        worker.start()

    def _on_v2_loaded(
        self, path, records, cost_codes, projects, vendors, warnings, split_engine=None, silent=None
    ):
        """Receiver for ``LarkProLoadWorker.loaded``.

        修#4 A.5: ``silent`` 缺省 None → 回退共享变量 ``self.silent_excel_load``(老行为/兼容其它调用方);
        由 ``_v2_load_workbook`` 闭包按本次加载传入真值时, 用它判断是否弹「导入完成」框, 不再被并发加载串。

        Re-populates both the legacy ``self.all_records`` dict list and the
        new ``self._costflow_records`` Record list, then refreshes both
        widgets.
        """
        try:
            self._costflow_records = list(records)
            # ★载入新数据(含云端同步真有变更后的重载)= 一切都变了。必须提升 data_gen + 清派生输入缓存,
            # 否则按 gen 缓存的预算/合同/手改单元格仍是旧值 → 同步/导入后切视角显示旧数(违反「同步绝不滞后」)。
            # 不动拆分缓存(随后 _maybe_start_split_precompute 自管)。
            self._v2_bump_data_gen()
            self._costflow_cost_codes = cost_codes
            try:
                from costflow.services.business_api_read_models import (
                    invalidate_all_read_model_caches,
                    load_master_indexes_for_desktop,
                )

                invalidate_all_read_model_caches(self._costflow_db)
                master_indexes = load_master_indexes_for_desktop(
                    self._costflow_db,
                    getattr(self, "_costflow_cloud", None),
                    fallback_projects=projects,
                    fallback_vendors=vendors,
                )
                self._costflow_projects = master_indexes.projects
                self._costflow_vendors = master_indexes.vendors
                self._business_api_master_index_source = master_indexes.source
                self._business_api_master_index_snapshot_versions = dict(
                    master_indexes.snapshot_versions
                )
            except Exception as e:
                print(f"business api master-index load warning: {e}")
                self._costflow_projects = projects
                self._costflow_vendors = vendors
                self._business_api_master_index_source = "local_db"
                self._business_api_master_index_snapshot_versions = {}
            # ★性能(S5c): 供应商/数据重载 → 清承诺索引缓存 + 暖解析器缓存(否则复用旧 vendors 的解析)。
            # 新 split_engine 自带 load_worker 暖好的 _commitment_vendor_resolver, 故清控制器侧缓存即可。
            self._v2_commitment_index_cache = None
            self._v2_commitment_vendor_resolver_cache = None
            # 主数据镜像已移入 load_workbook_bundle → resolve_master_indexes，且改为
            # 仅"DB 为空时播种一次"。不再在此每次加载用 xlsx 覆盖 DB，否则会抹掉用户
            # 在界面里对标准项目/供应商表的编辑 (owner: DB 为准、界面编辑生效)。
            self._v2_summary_project_filter = None
            self._v2_rebuild_summary_project_menu()
            # Build split engine for the new grid (single source of truth for
            # split rows; Batch C will deepen this).
            try:
                from costflow.split_engine import SplitEngine

                if split_engine is not None:
                    self._costflow_split_engine = split_engine
                else:
                    self._costflow_split_engine = SplitEngine(self._costflow_projects, cost_codes)
            except Exception as e:
                print(f"split engine init warning: {e}")
                self._costflow_split_engine = None
            # 项目筛选改造：不再与 Project 工作表做勾稽关系，
            # 候选项目名称完全来自 sw_project_addr 列实际单元格内容。
            # Project 工作表改由 scope_bar 的「Project 工作表」按钮直接打开。
            self._refresh_project_filter_candidates()
            # 首次加载后按用户命名空间还原项目/组合/数据源/表头筛选，避免每次启动都要重选。
            if not getattr(self, "_v2_active_filters_restored", False):
                try:
                    self._v2_restore_active_filters()
                except Exception as e:
                    print(f"restore active filters warning: {e}")
                self._v2_active_filters_restored = True
            # 组合筛选栏不再预填数据源默认值；数据源筛选仅由「数据源筛选栏」负责。
            # Build legacy dict list from Record objects so downloads, the
            # legacy QTableView, door filter, etc. keep working.
            legacy_records = [self._record_to_legacy_dict(rec) for rec in records]
            self.excel_path = path
            # Mirror to a v2-namespaced attr so Phase 14.1 save-back can find
            # the source workbook without depending on legacy state.
            self._costflow_excel_path = path
            self.all_records = legacy_records
            self.failed_task_list = []
            self.column_filters = {}
            self.refresh_header_filter_styles()
            self.refresh_door_filter_options()
            # Populate primary filter state before split precompute decides
            # whether the first v2 refresh should be deferred.
            self._v2_in_apply = True
            try:
                self.apply_filters()
            finally:
                self._v2_in_apply = False

            # Phase 1.5 — hydrate cache (if load worker did not), show grid, background delta.
            # ★更新后强制完整重算: 若 ensure_costflow 检测到版本变化, 首次加载完成后走「完整重拆」
            # (auto=True, 静默不弹窗)而非常规增量预计算——它内部清自动行+失效缓存+重识别+后台重拆,
            # 故跳过下面常规的 _maybe_start_split_precompute(避免重复)。只消费一次(随即置 False)。
            if getattr(self, "_v2_pending_version_recompute", False):
                self._v2_pending_version_recompute = False
                print("更新后强制完整重算: 启动 force_resplit(auto=True)")
                self._v2_force_resplit(auto=True)
            else:
                self._maybe_start_split_precompute(path, records, split_engine is not None)
            self._v2_startup_apply_filters()
            self._schedule_presenter_cache_warm()

            self.lbl_excel_status.setText(f"已导入 {len(records)} 条源数据 (v2)")
            self.lbl_excel_status.setStyleSheet("color: #188038; font-weight: bold;")
            if warnings:
                preview = "\n".join(warnings[:5])
                more = f"\n…另有 {len(warnings) - 5} 条警告" if len(warnings) > 5 else ""
                self.lbl_excel_status.setToolTip(f"表头警告：\n{preview}{more}")
            if self.lark_refresh_progress.isVisible() or self.ramp_refresh_progress.isVisible():
                self.lark_refresh_progress.setValue(100)
                self.lark_refresh_progress.setFormat("100%")
                self.ramp_refresh_progress.setValue(100)
                self.ramp_refresh_progress.setFormat("100%")
                QTimer.singleShot(1200, lambda: self.lark_refresh_progress.setVisible(False))
                QTimer.singleShot(1200, lambda: self.ramp_refresh_progress.setVisible(False))
                QTimer.singleShot(1200, lambda: self.speed_refresh_progress.setVisible(False))
                QTimer.singleShot(1200, lambda: self.payment_refresh_progress.setVisible(False))
            eff_silent = self.silent_excel_load if silent is None else silent
            if not eff_silent:
                QMessageBox.information(
                    self, "导入完成", f"已导入 {len(records)} 行 Lark/Ramp 数据 (v2 管线)。"
                )
            self.silent_excel_load = False
        except Exception as e:
            import traceback

            traceback.print_exc()
            self._on_v2_load_failed(str(e))

    def _v2_startup_apply_filters(self) -> None:
        """First grid paint after load — skip heavy scan when no project is selected."""
        proj_state = self._v2_project_filter.state() if self._v2_project_filter else None
        if proj_state is None or proj_state.is_empty():
            self._v2_filtered_ids = set()
            self._v2_show_project_select_hint(True)
            self._v2_refresh_grid([])
            self.update_data_stats()
            return
        self._v2_apply_filters(immediate=True)

    def _maybe_start_split_precompute(
        self, excel_path: str, records=None, already_hydrated: bool = False
    ) -> bool:
        """Hydrate persisted splits, then background-precompute only missing records."""
        cache = self._costflow_split_cache
        engine = self._costflow_split_engine
        records = list(records or self._costflow_records or [])
        if cache is None or engine is None or not records or not excel_path:
            return False

        # ★对抗审查(2026-06-23): 已有重拆 worker 在跑就不另起第二个(与 editing.py:248 /
        # _v2_force_resplit:239 同款守卫)。否则并发 worker 会互相覆盖 _split_precompute_worker 引用、
        # 同时写 split_rows、并让「完整重算完成」标志被无关 worker 误消费(提前记版本→只更新不重算)。
        # 已在跑 → 本次跳过, 留待当前 worker 完成或下次启动按指纹失配自愈。
        w = getattr(self, "_split_precompute_worker", None)
        if w is not None and w.isRunning():
            return False

        try:
            status = cache.status(excel_path)
            self._costflow_split_fingerprint = status.fingerprint
        except Exception as e:
            print(f"SplitCacheService.status error: {e}")
            return False

        hydrated = 0
        if not already_hydrated and cache.persisted_row_count() > 0:
            try:
                hydrated = cache.try_hydrate(engine, records)
                label = "fresh" if status.fresh else "stale-while-revalidate"
                print(
                    f"split cache: hydrated {hydrated:,} rows "
                    f"({label}, meta records {status.record_count:,})"
                )
            except Exception as e:
                import traceback

                traceback.print_exc()
                print(f"hydrate failed, will precompute missing records: {e}")
        elif already_hydrated:
            hydrated = sum(len(rows) for rows in engine.rows_by_record.values())
            print(f"split cache: hydrated {hydrated:,} rows (load-worker path)")

        if status.fresh and hydrated > 0:
            return False

        # ★P3 hole#5(增补15) startup 短路: 缓存过期但**仅识别输入(字典/台账)变**(源内容/算法版本未变),
        # 且引擎已对**全量** records 完整 hydrate → 不起 30k 全量重拆 worker, 在 UI 线程秒级增量重识别
        # (re_recognize_flows 不动结构/金额)+ 推进指纹 + 刷新即可; 与全量重拆产出 split_rows 逐字节相同。
        # 硬不变量(铁律 漏拆=旧数据): 必须全量完整 hydrate 才短路(try_hydrate 可能部分失败/孤儿/record_id
        # 失配 → 部分 hydrate 时推进指纹=漏拆); 否则退回原全量路径(不推进指纹, 下次启动自愈)。
        if not status.fresh and hydrated > 0:
            try:
                from costflow.app.controllers.grid_controller import (
                    _INCREMENTAL_RECOG_RESPLIT,
                )
                from costflow.services.split_cache import staleness_is_recognition_only

                cached_fp = cache.cached_fingerprint(excel_path)
                if (
                    _INCREMENTAL_RECOG_RESPLIT
                    and staleness_is_recognition_only(cached_fp, status.fingerprint)
                    and hasattr(self, "_v2_engine_fully_hydrated")
                    and self._v2_engine_fully_hydrated()
                ):
                    self._v2_incremental_recog_realign("startup")  # 重识别+落库+推进指纹
                    print(
                        "split cache: P3 startup 短路 — 仅识别输入变 + 全量已 hydrate → "
                        "增量重识别替代全量重拆"
                    )
                    if hasattr(self, "_v2_recalc_and_refresh"):
                        self._v2_recalc_and_refresh()
                    return False  # 不起 worker
            except Exception as e:  # noqa: BLE001 — 短路失败退回原全量路径(安全)
                print(f"P3 startup 短路 fallback to full resplit: {e}")

        if status.fresh:
            missing = [r for r in records if r.record_id not in engine.rows_by_record]
        else:
            # 卡顿根治 P1(SWR): 指纹过期=识别规则/数据已变 → **全量后台重拆**(旧行已 hydrate
            # 先显示)。跳过含用户手改行的记录(与 clear_auto_rows/_v2_force_resplit 同一冻结
            # 规则——手改行整记录保留, 不被自动重拆覆盖)。
            frozen = cache.user_modified_record_ids()
            # C3+ Stage B(信息数据网络): 若本次过期来自「源流程同步」且只改了某几个源(且识别输入未变),
            # 只重拆变化来源的记录——其余源内容逐字节未变, 拆分与全量重拆相同, 无需重拆。否则全量。
            scoped = self._v2_scope_resplit_to_synced_sources(cache, excel_path, records, frozen)
            if scoped is not None:
                missing = scoped
            else:
                missing = [r for r in records if int(getattr(r, "record_id", 0) or 0) not in frozen]
        if not missing:
            return False

        print(
            f"split cache: incremental precompute for {len(missing):,} / {len(records):,} records"
        )
        worker = SplitPrecomputeWorker(
            missing,
            engine,
            cache,
            excel_path,
            status.fingerprint,
            parent=self,
            incremental=True,
        )
        worker.progress.connect(self._on_split_precompute_progress)
        worker.finished_ok.connect(self._on_split_precompute_finished)
        worker.failed.connect(self._on_split_precompute_failed)
        worker.finished.connect(lambda: setattr(self, "_split_precompute_worker", None))
        self._split_precompute_worker = worker
        self._split_progress_dialog = None
        self._show_split_precompute_status(len(missing), len(records))
        worker.start()
        return True

    def _v2_scope_resplit_to_synced_sources(self, cache, excel_path, records, frozen):
        """C3+ Stage B(信息数据网络): 把后台重拆窄化到「同步刚变化的来源」的记录。

        仅当满足全部安全条件才窄化, 否则返回 ``None``(调用方退回全量重拆, 绝不漏算/滞后):
          1. ``_v2_sync_changed_sources`` 由同步钩子设置(本次过期确实来自源流程同步), 且非空。读后即清,
             一次性消费——后续无关重拆(本机编辑/算法升级)绝不误用旧提示。
          2. 过期**仅由源内容变化**引起(算法版本与科目字典指纹都未变, ``staleness_is_source_content_only``)。
        满足则只重拆「变化来源现有记录(含新增)∩ 非冻结」; 未变来源的记录拆分逐字节等同全量, 跳过即可。
        识别输入(项目/供应商/字典)若在本次同步也变了, 同步钩子不会设置提示 → 这里自然走全量。
        """
        sources = getattr(self, "_v2_sync_changed_sources", None)
        # 一次性消费: 无论是否采纳都清掉, 防止泄漏到后续无关的重拆决策。
        self._v2_sync_changed_sources = None
        if not sources:
            return None
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return None
        try:
            from costflow.services.split_cache import (
                record_ids_for_sources,
                staleness_is_source_content_only,
            )

            cached_fp = cache.cached_fingerprint(excel_path)
            current_fp = getattr(self, "_costflow_split_fingerprint", "") or ""
            if not staleness_is_source_content_only(cached_fp, current_fp):
                return None  # 算法升级 / 字典变更 → 任意记录都可能变 → 全量
            changed_ids = record_ids_for_sources(db, sources)
        except Exception as e:  # noqa: BLE001 — 窄化判定失败 → 安全退回全量
            print(f"Stage B scope-resplit fallback to full: {e}")
            return None
        if not changed_ids:
            # 变化来源在本机已无对应行(整源被删空)→ 没有要重拆的记录; 孤儿由 finalize 清理。
            return []
        scoped = [
            r
            for r in records
            if int(getattr(r, "record_id", 0) or 0) in changed_ids
            and int(getattr(r, "record_id", 0) or 0) not in frozen
        ]
        try:
            print(
                f"split cache: Stage B scoped re-split to sources {sorted(sources)} → "
                f"{len(scoped):,} / {len(records):,} records"
            )
        except Exception:
            pass
        return scoped

    def _show_split_precompute_status(self, missing_count: int, total_count: int) -> None:
        try:
            if getattr(self, "_v2_recompute_kind", None) == "version":
                # 更新后强制完整重算: 让用户明白这是「软件已更新, 一次性按新算法重算」, 不是卡死。
                self.lbl_excel_status.setText(
                    f"软件已更新，正在按新版本重新计算全部数据（一次性，{missing_count:,} / "
                    f"{total_count:,} 条，确保新算法生效）…"
                )
            else:
                self.lbl_excel_status.setText(
                    f"界面已先显示现有结果；后台重新识别 {missing_count:,} / {total_count:,} 条，"
                    "完成后自动更新…"
                )
            self.lbl_excel_status.setStyleSheet("color: #174ea6; font-weight: bold;")
        except Exception:
            pass

    def _v2_store_recompute_version(self) -> None:
        """记下「已用当前版本完整重算过」—— 供下次启动判断软件是否又更新了(则再强制重算)。

        只在**完整重算真正完成**后调用(force_resplit 无可重拆时, 或重拆完成回调里), 不在启动时
        提前写, 以免中途崩溃却记成"已重算"导致漏算。"""
        try:
            from costflow import __version__ as _cur_ver
            from costflow.db import SettingsDAO

            SettingsDAO(self._costflow_db).set("app.recompute_version", str(_cur_ver))
            print(f"recompute version recorded: {_cur_ver}")
        except Exception as e:  # noqa: BLE001
            print(f"store recompute version warning: {e}")

    def _v2_run_pending_source_reload(self) -> None:
        """完整重算结束后, 补做期间被推迟的「同步拉到新源」的重导(见 _on_background_sync_finished)。

        ★对抗审查(2026-06-23): 更新后强制完整重算未完成前, 同步驱动若拉到新源数据**不立即重导**
        (那会替换拆分引擎、与重算半写 split_rows 打架, 还可能让无关 worker 提前消费完整重算标志记错
        版本)。改为标记 _v2_source_reload_pending; 重算完成/失败后由本方法补一次重导, 此刻无重算 worker
        在跑, 引擎可安全替换、按当前算法重拆最新源。无待办时是廉价 no-op。"""
        if not getattr(self, "_v2_source_reload_pending", False):
            return
        self._v2_source_reload_pending = False
        try:
            self.load_default_excel(startup=True, allow_during_refresh=True)
            self._v2_loaded_source_fingerprint = self._v2_source_data_fingerprint()
        except Exception as e:  # noqa: BLE001
            print(f"deferred source reload warning: {e}")

    def _on_split_precompute_progress(self, done: int, total: int, message: str):
        try:
            self.lbl_excel_status.setText(message)
            self.lbl_excel_status.setStyleSheet("color: #174ea6; font-weight: bold;")
        except Exception:
            pass

    def _on_split_precompute_finished(self, record_count: int, row_count: int):
        dlg = self._split_progress_dialog
        if dlg is not None:
            try:
                dlg.close()
            except Exception:
                pass
            self._split_progress_dialog = None
        self._split_precompute_worker = None
        self._v2_contracts_by_row_cache = None
        # ★更新后强制完整重算: 若本次重拆是「完整重算」(force_resplit 设的 in-flight 标记), 现在它真正
        # 完成了 → 才记下当前版本号(app.recompute_version)。放在「完成」而非「启动」时记, 保证中途崩溃
        # 下次仍会重算, 绝不"只更新不重算"。常规增量重拆(标记为 False)不动版本号。
        was_full_recompute = getattr(self, "_v2_full_recompute_in_flight", False)
        if was_full_recompute:
            self._v2_full_recompute_in_flight = False
            self._v2_recompute_kind = None
            self._v2_store_recompute_version()
        cache = getattr(self, "_costflow_cache", None)
        if cache is not None and hasattr(cache, "mark_dirty"):
            cache.mark_dirty()
        try:
            self._v2_apply_filters()
        except Exception as e:
            print(f"refresh after precompute warning: {e}")
        # Update status label so the user sees the cache landed.
        try:
            self.lbl_excel_status.setText(
                f"已导入 {record_count:,} 条源数据 (v2，拆分行 {row_count:,})"
            )
            self.lbl_excel_status.setStyleSheet("color: #188038; font-weight: bold;")
        except Exception:
            pass
        # P3(错峰): 重拆期间被推迟的 presenter 预热, 此刻补跑。
        if getattr(self, "_presenter_warm_deferred", False):
            self._presenter_warm_deferred = False
            try:
                self._warm_presenter_caches_async()
            except Exception as e:
                print(f"deferred presenter warm warning: {e}")
        # ★对抗审查(2026-06-23, 红线): 完整重算完成 → 若期间推迟了同步触发的源重载, 现在补做。
        # (完整重算未完成前, 同步拉到新源不立即重导, 以免替换引擎/半写 split_rows 与重算打架并提前记版本。)
        if was_full_recompute:
            self._v2_run_pending_source_reload()

    def _on_split_precompute_failed(self, error: str):
        dlg = self._split_progress_dialog
        if dlg is not None:
            try:
                dlg.close()
            except Exception:
                pass
            self._split_progress_dialog = None
        self._split_precompute_worker = None
        print(f"SplitPrecomputeWorker failed: {error}")
        # ★对抗审查(2026-06-23, 红线): 完整重算 worker **失败 = 未完成**, 必须清掉 in-flight 标志且
        # **绝不记版本号**。否则标志残留 True, 随后任一普通增量重拆完成走 _on_split_precompute_finished
        # 会误把 app.recompute_version 记成已重算 → 下次启动跳过 → 失败的记录永久停在旧算法(=owner 最怕
        # 的「只更新不重算→显示旧逻辑算的错数」)。不记版本 → 下次启动 ensure_costflow 仍判版本不一致 →
        # 自动重试完整重算, 兑现「中途失败下次仍重算」的承诺。
        if getattr(self, "_v2_full_recompute_in_flight", False):
            self._v2_full_recompute_in_flight = False
            self._v2_recompute_kind = None
        # Fall back to legacy on-demand split path (auto_split runs in presenter).
        try:
            self._v2_apply_filters()
        except Exception:
            pass
        # 完整重算结束(失败)→ 若期间推迟了同步触发的源重载, 现在补做(见 _v2_defer_or_reload_source)。
        self._v2_run_pending_source_reload()

    def _on_v2_load_failed(self, error):
        # If the new pipeline fails for any reason and we have a legacy
        # ExcelLoadWorker available, fall back to it so the user still sees
        # something rather than a blank app.
        print(f"v2 pipeline failed: {error}")
        # Try the legacy ExcelLoadWorker path as a safety net so the user still
        # sees something rather than a blank app.
        try:
            if self.excel_path == "SQLite:flow_transactions":
                raise RuntimeError(error)
            if not self.excel_path:
                raise RuntimeError(error)
            self.excel_worker = ExcelLoadWorker(self.excel_path)
            self.excel_worker.loaded.connect(self.on_excel_loaded)
            self.excel_worker.failed.connect(self.on_excel_failed)
            self.excel_worker.finished.connect(lambda: self.set_loading_state(False))
            self.excel_worker.start()
            self.lbl_excel_status.setText("v2 加载失败，正在尝试旧管线…")
            self.lbl_excel_status.setStyleSheet("color: #d93025; font-weight: bold;")
            return
        except Exception:
            pass
        self.on_excel_failed(error)
