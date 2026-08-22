"""Workbook loading and v2-state initialization for the main window.

Extracted verbatim from ``CostFlow.py`` as a behavior-preserving mixin (an
intermediate step toward a fully composed controller). ``MainWindow`` mixes
``WorkbookMixin`` in, so every ``self`` reference resolves through the normal
MRO and runtime behavior is unchanged.

The split engine / cache live in ``costflow`` and are imported lazily inside
the methods; ``SplitPrecomputeWorker`` comes from ``costflow.workers``.
"""

from __future__ import annotations

import os

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QMessageBox

from costflow.paths import inputs_dir
from costflow.services.error_guard import safe_error_message as _ui_error_message
from costflow.services.i18n import t as _ui_t
from costflow.workers import SplitPrecomputeWorker


class WorkbookMixin:
    """Default/selected workbook load, v2 pipeline wiring and split precompute."""

    def ensure_db_only(self, *, device_settings_only: bool = False):
        """Open just the SQLite DB + build the cloud client — no heavy warm-up.

        Split out of :meth:`ensure_costflow` (Phase 1 登录) so ``main()`` can open
        the database and run the login gate *before* the cache / split / cost-code
        warm-up and before the window is shown. Idempotent; safe to call repeatedly.
        """
        if self._costflow_db is None:
            try:
                from costflow.db import default_db_path, open_db

                self._costflow_db = open_db(
                    default_db_path(self.script_dir()),
                    device_settings_only=device_settings_only,
                )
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
        if (
            hasattr(self, "_v2_cloud_authority_active")
            and self._v2_cloud_authority_active()
        ):
            # Cloud-authoritative startup must not construct legacy business
            # caches, read local mirrors, or seed the ``local`` cost-code DAO.
            # The login gate has already opened the session/runtime resources
            # required by the authoritative snapshot path.
            return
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
                    _ui_t("ui.chrome.last_startup_failed"),
                    _ui_t("workbook.recovery.previous_exit.prompt").format(snapshot_name=os.path.basename(snap.path)),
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
                try:
                    self._costflow_db.set_outbox_enabled(False)
                except Exception:
                    pass
                self._costflow_sync_driver = None
            except Exception as e:
                print(f"cloud authority sync shutdown warning: {e}")
                self._costflow_sync_driver = None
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
                # 冻结列是当前设备的纯显示状态，不读取云端偏好，也不参与权威
                # 数据同步。这样恢复布局不会隐式触发视图下载。
                frozen_by_mode = self._v2_local_display_pref_get(
                    "frozen_columns_by_mode", None
                )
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
        if (
            hasattr(self, "_v2_cloud_authority_active")
            and self._v2_cloud_authority_active()
        ):
            # Once the session-ready CloudRuntime is attached, this legacy
            # workbook entry becomes only a request for the current verified
            # cloud view. It must never expose read-cache rows before the
            # runtime's online manifest/revision/hash validation completes.
            self._v2_request_authoritative_view()
            return
        self.ensure_costflow()
        source_started = self._load_business_api_default_source_snapshot()
        self._load_business_api_flow_projection_snapshot()
        if source_started:
            return
        self._set_business_api_source_unavailable()
        if not startup:
            QMessageBox.information(
                self,
                _ui_t('ui.workbook.cloud_data_unavailable.title'),
                _ui_t('ui.workbook.cloud_data_unavailable.message'),
            )

    def _set_business_api_source_unavailable(self) -> None:
        """Expose a fail-closed source state without consulting local authority."""
        self._business_api_source_runtime_state = "unavailable"
        self._business_api_source_read_only = True
        self._costflow_records = []
        self.all_records = []
        self._costflow_split_engine = None
        self._costflow_split_cache = None
        grid = getattr(self, "_v2_dyn_grid", None)
        mode = getattr(self, "_v2_view_mode", None)
        if grid is not None and mode is not None:
            grid.apply_authoritative_rows(
                rows=[],
                mode=mode,
                hidden_keys=set(getattr(self, "_v2_hidden_keys", set()) or ()),
            )
        self.lbl_excel_status.setText(_ui_t('ui.workbook.source_unavailable.status'))
        self.lbl_excel_status.setStyleSheet("color: #d93025; font-weight: bold;")
        self.lbl_excel_status.setToolTip(
            _ui_t('ui.workbook.source_unavailable.tooltip')
        )

    def _v2_business_api_source_rows_available_for_runtime(self) -> bool:
        """Fail closed when a mapping preview has no authoritative source rows."""
        state = str(getattr(self, "_business_api_source_runtime_state", "") or "")
        if state not in {"api_unavailable", "unavailable", "api_cache_stale"}:
            return True
        self._business_api_source_read_only = True
        self._set_business_api_source_unavailable()
        return False

    def _set_business_api_source_validation_pending(self) -> None:
        """Clear business rows until the encrypted cache is validated online."""
        self._business_api_source_runtime_state = "validation_pending"
        self._business_api_source_read_only = True
        self._costflow_records = []
        self.all_records = []
        self._costflow_split_engine = None
        self._costflow_split_cache = None
        grid = getattr(self, "_v2_dyn_grid", None)
        mode = getattr(self, "_v2_view_mode", None)
        if grid is not None and mode is not None:
            grid.apply_authoritative_rows(
                rows=[],
                mode=mode,
                hidden_keys=set(getattr(self, "_v2_hidden_keys", set()) or ()),
            )
        from costflow.services.i18n import t

        self.lbl_excel_status.setText(t("status.cloud.validating_cache"))
        self.lbl_excel_status.setStyleSheet("color: #b06000; font-weight: bold;")
        self.lbl_excel_status.setToolTip(t("status.cloud.validating_cache_tip"))

    def _load_business_api_flow_projection_snapshot(self) -> bool:
        """Hide business rows until the cached projection is validated online."""
        if getattr(getattr(self, "_v2_view_mode", None), "value", "") != "flow":
            return False
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return False
        try:
            from costflow.services.business_api_read_models import (
                business_api_read_models_enabled,
            )

            if not business_api_read_models_enabled(db):
                return False
            # Flow projections are authoritative in cloud mode; a cache created
            # during startup must not remain available to any later local path.
            self._costflow_split_engine = None
            self._costflow_split_cache = None
            self._business_api_flow_projection_state = "loading"
            self._business_api_flow_projection_result = None
            self._business_api_flow_projection_read_only = True
            if hasattr(self, "_v2_refresh_grid"):
                self._v2_refresh_grid()
            self._start_business_api_flow_projection_refresh()
            return True
        except Exception as exc:
            self._set_business_api_flow_projection_unavailable(str(exc))
            return True

    def _start_business_api_flow_projection_refresh(self) -> None:
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return
        from costflow.services.business_api_read_models import (
            build_business_api_client_from_cloud,
            flow_projection_cache_key_for_desktop,
            load_flow_projection_for_desktop,
            read_model_cache_for_desktop,
        )
        from costflow.workers.business_api_read_worker import (
            FlowProjectionReadWorker,
            ReadGenerationGuard,
        )

        guard = getattr(self, "_business_api_flow_projection_guard", None)
        if guard is None:
            guard = ReadGenerationGuard()
            self._business_api_flow_projection_guard = guard
        generation = guard.begin()
        cloud = getattr(self, "_costflow_cloud", None)
        cache = read_model_cache_for_desktop(db)
        cache_key = flow_projection_cache_key_for_desktop(cloud)
        client = build_business_api_client_from_cloud(db, cloud)
        worker = FlowProjectionReadWorker(
            generation=generation,
            guard=guard,
            load=lambda: load_flow_projection_for_desktop(
                db,
                cloud,
                cache=cache,
                cache_key=cache_key,
                client=client,
                read_models_enabled=True,
            ),
            parent=self,
        )
        worker.loaded.connect(self._on_business_api_flow_projection_loaded)
        worker.failed.connect(self._on_business_api_flow_projection_failed)
        self._business_api_flow_projection_worker = worker
        worker.start()

    def _on_business_api_flow_projection_loaded(self, generation: int, result) -> None:
        guard = getattr(self, "_business_api_flow_projection_guard", None)
        if guard is None or not guard.is_current(generation):
            return
        self._apply_business_api_flow_projection_result(result)

    def _on_business_api_flow_projection_failed(self, generation: int, error: object) -> None:
        guard = getattr(self, "_business_api_flow_projection_guard", None)
        if guard is None or not guard.is_current(generation):
            return
        from costflow.services.business_api_client import BusinessApiAuthError

        if isinstance(error, BusinessApiAuthError):
            session_lost = getattr(self, "_v2_queue_business_api_session_lost", None)
            if callable(session_lost):
                session_lost(error)
                return
        self._set_business_api_flow_projection_unavailable(error)

    def _set_business_api_flow_projection_unavailable(self, error: object) -> None:
        from costflow.services.business_api_read_models import API_UNAVAILABLE_SOURCE

        self._business_api_flow_projection_state = API_UNAVAILABLE_SOURCE
        self._business_api_flow_projection_result = None
        self._business_api_flow_projection_read_only = True
        self._business_api_flow_projection_error = str(error or "Business API is unavailable")
        self.lbl_excel_status.setText(_ui_t('ui.workbook.projection_unavailable.status'))
        self.lbl_excel_status.setStyleSheet("color: #d93025; font-weight: bold;")
        self.lbl_excel_status.setToolTip(
            _ui_t('ui.workbook.projection_unavailable.tooltip')
        )
        if hasattr(self, "_v2_refresh_grid"):
            self._v2_refresh_grid()

    def _v2_cloud_projection_rows_for_runtime(self):
        """Return the current authoritative projection or a visible unavailable state."""
        result = getattr(self, "_business_api_flow_projection_result", None)
        state = str(getattr(self, "_business_api_flow_projection_state", "") or "")
        if result is not None and state in {"", "idle"}:
            state = str(getattr(result, "source", "") or state)
        if (
            result is None
            or state in {"api_unavailable", "unavailable", "api_cache_stale"}
            or bool(getattr(result, "stale", False))
        ):
            self._business_api_flow_projection_read_only = True
            self._set_business_api_flow_projection_unavailable(
                getattr(self, "_business_api_flow_projection_error", "")
                or "Business API flow projection is unavailable"
            )
            return None, "api_unavailable"
        return tuple(getattr(result, "detail_rows", ()) or ()), state

    def _apply_business_api_flow_projection_result(self, result) -> None:
        from costflow.services.business_api_read_models import API_UNAVAILABLE_SOURCE

        if (
            result.source == API_UNAVAILABLE_SOURCE
            or result.source == "api_cache_stale"
            or bool(getattr(result, "stale", False))
        ):
            self._set_business_api_flow_projection_unavailable(result.diagnostic)
            return
        self._business_api_flow_projection_result = result
        self._business_api_flow_projection_state = str(result.source or "api_cache")
        self._business_api_flow_projection_read_only = True
        self._business_api_flow_projection_error = str(result.diagnostic or "")
        count = len(result.detail_rows)
        source_kind = "live" if result.source == "api_live" else "cache"
        if source_kind == "cache":
            self._business_api_flow_projection_state = "api_cache"
        self._business_api_flow_projection_display = {
            "source_kind": source_kind,
            "row_count": count,
        }
        self._render_business_api_flow_projection_status()
        if hasattr(self, "_v2_refresh_grid"):
            self._v2_refresh_grid()

    def _render_business_api_flow_projection_status(self) -> None:
        state = getattr(self, "_business_api_flow_projection_display", None)
        if not isinstance(state, dict):
            return
        source_kind = str(state.get("source_kind") or "cache")
        count = int(state.get("row_count") or 0)
        if source_kind == "live":
            text_key = "workbook.projection.live"
            tooltip_key = "workbook.projection.live_tooltip"
            color = "#174ea6"
        else:
            text_key = "workbook.projection.cache"
            tooltip_key = "workbook.projection.cache_tooltip"
            color = "#b06000"
        self.lbl_excel_status.setText(_ui_t(text_key).format(count=count))
        self.lbl_excel_status.setStyleSheet(f"color: {color}; font-weight: bold;")
        self.lbl_excel_status.setToolTip(_ui_t(tooltip_key))

    def _load_business_api_default_source_snapshot(self) -> bool:
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return False
        try:
            from costflow.services.business_api_read_models import (
                business_api_read_models_enabled,
                source_transactions_cache_key_for_desktop,
            )

            if not business_api_read_models_enabled(db):
                return False
            cloud = getattr(self, "_costflow_cloud", None)
            cache_key = source_transactions_cache_key_for_desktop(cloud)
            self._start_business_api_source_refresh(cache_key)
            self._set_business_api_source_validation_pending()
            return True
        except Exception as e:
            print(f"business api source snapshot load warning: {e}")
            return False

    def _start_business_api_source_refresh(self, cache_key) -> None:
        """Validate the current source scope off the UI thread."""
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return
        from costflow.services.business_api_read_models import (
            load_source_transactions_for_desktop,
        )
        from costflow.workers.business_api_read_worker import (
            FlowProjectionReadWorker,
            ReadGenerationGuard,
        )

        guard = getattr(self, "_business_api_source_read_guard", None)
        if guard is None:
            guard = ReadGenerationGuard()
            self._business_api_source_read_guard = guard
        generation = guard.begin()
        cloud = getattr(self, "_costflow_cloud", None)
        scope = dict(getattr(cache_key, "scope", None) or {})
        source_keys = tuple(scope.get("source_keys") or ())
        page_size = int(scope.get("page_size") or 500)
        self._business_api_source_refresh_key = cache_key
        worker = FlowProjectionReadWorker(
            generation=generation,
            guard=guard,
            load=lambda: load_source_transactions_for_desktop(
                db,
                cloud,
                source_keys=source_keys,
                page_size=page_size,
            ),
            parent=self,
        )
        worker.loaded.connect(self._on_business_api_source_read_loaded)
        worker.failed.connect(self._on_business_api_source_read_failed)
        self._business_api_source_read_worker = worker
        worker.start()

    def _on_business_api_source_read_loaded(self, generation: int, result) -> None:
        guard = getattr(self, "_business_api_source_read_guard", None)
        if guard is None or not guard.is_current(generation):
            return
        try:
            from costflow.services.business_api_read_models import API_UNAVAILABLE_SOURCE

            if result.source == API_UNAVAILABLE_SOURCE:
                raise ValueError(result.diagnostic or "Business API returned no verified snapshot")
            cache_state = "current"
            if result.source == "api_cache":
                key = getattr(self, "_business_api_source_refresh_key", None)
                if key is not None:
                    from costflow.services.business_api_read_models import (
                        read_model_cache_for_desktop,
                    )

                    entry = read_model_cache_for_desktop(self._costflow_db).get(key)
                    if entry is not None:
                        cache_state = entry.state
            self._apply_business_api_source_result(result, cache_state=cache_state)
            if hasattr(self, "_v2_refresh_grid"):
                self._v2_refresh_grid()
        except Exception as exc:
            self._on_business_api_source_read_failed(generation, exc)

    def _on_business_api_source_read_failed(self, generation: int, error: object) -> None:
        guard = getattr(self, "_business_api_source_read_guard", None)
        if guard is None or not guard.is_current(generation):
            return
        self._business_api_source_read_error = _ui_error_message(
            "workbook.source_read.unavailable",
            error,
            context="workbook._on_business_api_source_read_failed",
        )
        self._set_business_api_source_unavailable()
        self.lbl_excel_status.setToolTip(self._business_api_source_read_error)

    def _apply_business_api_source_result(self, result, *, cache_state: str) -> None:
        from costflow.cost_code import CostCodeIndex
        from costflow.project_map import ProjectIndex, VendorIndex

        if result.source == "api_cache" and cache_state != "current":
            self._set_business_api_source_validation_pending()
            return
        cost_codes = getattr(self, "_costflow_cost_codes", None) or CostCodeIndex([])
        self._on_v2_loaded(
            "business-api://source-transactions",
            result.records,
            cost_codes,
            ProjectIndex([]),
            VendorIndex([]),
            [],
            split_engine=None,
            silent=True,
            invalidate_read_model_caches=False,
            start_split_precompute=False,
        )
        if result.source == "api_cache":
            self._business_api_source_runtime_state = "api_cache"
            self._business_api_source_read_only = False
            self.lbl_excel_status.setText(
                _ui_t('ui.workbook.source_cache_loaded').format(record_count=len(result.records))
            )
            self.lbl_excel_status.setStyleSheet("color: #b06000; font-weight: bold;")
            self.lbl_excel_status.setToolTip(
                _ui_t('ui.workbook.source_cache_validated')
            )
            projection = getattr(self, "_business_api_flow_projection_result", None)
            if projection is not None:
                self._apply_business_api_flow_projection_result(projection)
            return
        self._business_api_source_runtime_state = "api_live"
        self._business_api_source_read_only = False
        self.lbl_excel_status.setText(_ui_t('ui.workbook.source_refreshed').format(record_count=len(result.records)))
        self.lbl_excel_status.setStyleSheet("color: #174ea6; font-weight: bold;")
        self.lbl_excel_status.setToolTip("")
        projection = getattr(self, "_business_api_flow_projection_result", None)
        if projection is not None:
            self._apply_business_api_flow_projection_result(projection)

    def set_loading_state(self, loading, text=None):
        busy = loading
        self.btn_refresh_lark_data.setEnabled(not busy)
        if loading and (
            self.lark_refresh_progress.isVisible() or self.ramp_refresh_progress.isVisible()
        ):
            text = _ui_t("workbook.loading.showing_data")
        if text:
            self.lbl_excel_status.setText(text)
            self.lbl_excel_status.setStyleSheet("color: #174ea6; font-weight: bold;")

    def _on_v2_loaded(
        self,
        path,
        records,
        cost_codes,
        projects,
        vendors,
        warnings,
        split_engine=None,
        silent=None,
        invalidate_read_model_caches=True,
        start_split_precompute=True,
    ):
        """Apply an already-authorized cloud/in-memory source snapshot to the UI.

        修#4 A.5: ``silent`` 缺省 None → 回退共享变量 ``self.silent_excel_load``(老行为/兼容其它调用方);

        Re-populates both the legacy ``self.all_records`` dict list and the
        new ``self._costflow_records`` Record list, then refreshes both
        widgets.
        """
        try:
            cloud_projection_authority = str(path or "").startswith("business-api://")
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

                if invalidate_read_model_caches:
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
                if cloud_projection_authority and master_indexes.source not in {
                    "api_live",
                    "api_cache",
                }:
                    self._set_business_api_source_unavailable()
                    return
            except Exception as e:
                print(f"business api master-index load warning: {e}")
                if cloud_projection_authority:
                    self._set_business_api_source_unavailable()
                    return
                self._costflow_projects = projects
                self._costflow_vendors = vendors
                self._business_api_master_index_source = "local_db"
                self._business_api_master_index_snapshot_versions = {}
            # ★性能(S5c): 供应商/数据重载 → 清承诺索引缓存 + 暖解析器缓存(否则复用旧 vendors 的解析)。
            # Clear controller-side resolver caches after a new cloud snapshot.
            self._v2_commitment_index_cache = None
            self._v2_commitment_vendor_resolver_cache = None
            # Master data is supplied by the business API/read-model helper;
            # the desktop no longer overwrites master data from a local workbook.
            self._v2_summary_project_filter = None
            self._v2_rebuild_summary_project_menu()
            if cloud_projection_authority:
                self._costflow_split_engine = None
                self._costflow_split_cache = None
            else:
                # Explicit local rescue/test mode retains the legacy engine.
                try:
                    from costflow.split_engine import SplitEngine

                    if split_engine is not None:
                        self._costflow_split_engine = split_engine
                    else:
                        self._costflow_split_engine = SplitEngine(
                            self._costflow_projects, cost_codes
                        )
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
            if cloud_projection_authority:
                self._v2_pending_version_recompute = False
            elif getattr(self, "_v2_pending_version_recompute", False):
                self._v2_pending_version_recompute = False
                print("更新后强制完整重算: 启动 force_resplit(auto=True)")
                self._v2_force_resplit(auto=True)
            elif start_split_precompute:
                self._maybe_start_split_precompute(path, records, split_engine is not None)
            self._v2_startup_apply_filters()
            self._schedule_presenter_cache_warm()

            self.lbl_excel_status.setText(_ui_t("workbook.import.source_records_loaded").format(record_count=len(records)))
            self.lbl_excel_status.setStyleSheet("color: #188038; font-weight: bold;")
            if warnings:
                preview = "\n".join(warnings[:5])
                more = f"\n…另有 {len(warnings) - 5} 条警告" if len(warnings) > 5 else ""
                self.lbl_excel_status.setToolTip(_ui_t("workbook.import.header_warnings").format(preview=preview, more=more))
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
                    self, _ui_t("ui.chrome.import_complete"), _ui_t("workbook.import.lark_ramp_complete").format(record_count=len(records))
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
                    _ui_t("workbook.recompute.version_upgrade_progress").format(missing_count=missing_count, total_count=total_count)
                )
            else:
                self.lbl_excel_status.setText(
                    _ui_t("workbook.recompute.background_progress").format(missing_count=missing_count, total_count=total_count)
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

    def _on_split_precompute_progress(self, done: int, total: int, stage_id: str):
        try:
            key = {
                "splitting": "workbook.split_progress.splitting",
                "persisting": "workbook.split_progress.persisting",
            }.get(str(stage_id), "workbook.split_progress.splitting")
            self.lbl_excel_status.setText(
                _ui_t(key).format(done=int(done), total=int(total))
            )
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
                _ui_t("workbook.import.split_rows_loaded").format(record_count=record_count, row_count=row_count)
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
        print(f"v2 pipeline failed: {error}")
        self.lbl_excel_status.setText(_ui_t('ui.workbook.source_unavailable.status'))
        self.lbl_excel_status.setStyleSheet("color: #d93025; font-weight: bold;")
        self.silent_excel_load = False
