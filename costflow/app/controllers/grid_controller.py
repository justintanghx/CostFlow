"""Grid rendering, matrix mode and column-state behavior for the main window.

Extracted verbatim from ``CostFlow.py`` as a behavior-preserving mixin (an
intermediate step toward a fully composed controller). ``MainWindow`` mixes
``GridMixin`` in, so every ``self`` reference resolves through the normal MRO
and runtime behavior is unchanged.

The v2 Grid widget, column metadata and row presenters
(``costflow.views.grid``/``grid_columns``/``presenter`` ...) are imported lazily
inside the methods.
"""

from __future__ import annotations

import os
import time

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QInputDialog,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
)

from costflow.services.error_guard import (
    safe_error_message as _ui_error_message,
)
from costflow.services.i18n import current_language, t
from costflow.services.i18n import t as _ui_t

# P3(增补15) 增量重识别替代「导入完成」全量重拆 总开关。默认开('1'); 置 "0" 退回原行为(不推进
# 指纹, 下次启动照常全量重拆)做全量对照。这里管 runtime 字典/台账变后『重识别+推进指纹』的护栏路径。
_INCREMENTAL_RECOG_RESPLIT = os.environ.get("COSTFLOW_INCREMENTAL_RECOG_RESPLIT", "1") != "0"

# async footer(2026-06-28 owner 选「异步显示合计行」): 科目/费用类别合计行的「承诺已发生」锚需重建
# 整个成本汇总(真机实测 ~12s)。fast-path 下用 cached_only 取锚, 缓存冷时返回本哨兵 → 合计行先用
# 回退值(逐码 own 求和)秒显, 后台暖好缓存再重刷补正确锚。绝不阻塞网格显示, 不动任何财务口径。
_INCURRED_PENDING = object()


class GridMixin:
    """v2 grid refresh, view modes, matrix expansion, freeze and column state."""

    def _v2_recalc_and_refresh(self, records=None):
        """统一重算 + 刷新钩子（动态成本大改造 II, R10）。

        任一视角/项目「增/删/改」或「预算调整」后调用: 失效跨视角聚合缓存, 再刷新主网格 +
        所有已打开子窗口。各视角的派生上下文(合同匹配 / 按码预算 / 聚合)都在各自
        ``build_rows`` 时**现算**(合同匹配已不缓存), 故无需在此逐项重建——刷新即重算, 让全部界面
        同步、不失真。纯聚合, **绝不触发 Excel 重新拆分**(不动 split 缓存)。"""
        # 清掉所有派生缓存(刷新输入 budgets、按码合同、成本汇总)+ 提升代次, 确保
        # 「改了识别/台账/主数据/预算…」后下次刷新全部现算、不出旧数据(owner 关切)。
        if self._v2_cloud_authority_active():
            scope = self._v2_cloud_scope_for_mode(self._v2_view_mode)
            runtime = self._v2_cloud_runtime_instance()
            invalidate = getattr(runtime, "invalidate_snapshot", None)
            if callable(invalidate):
                invalidate(scope)
            state = self.__dict__.get("_v2_cloud_authority_state")
            if state is not None:
                state.invalidate(scope)
            self._v2_request_authoritative_view()
            return
        if hasattr(self, "_v2_mark_db_dirty"):
            self._v2_mark_db_dirty(refresh_inputs=True, contracts=True)
        else:
            self._v2_cost_summary_cache = None
        self._v2_refresh_all_views(records)

    def _v2_force_recalc(self) -> None:
        """owner: 工具栏「↻ 重算」按钮——弹窗让用户选「快速重算」或「完整重新识别(重拆)」。

        * 快速重算(秒级): 清派生缓存 + 按当前已识别数据重算刷新所有视角(不重拆)。
        * 完整重新识别(约1-3分钟): 在软件内后台重拆 + 重新识别所有流程(保留你手改的识别),
          不用重开软件。"""
        from PyQt6.QtWidgets import QMessageBox

        box = QMessageBox(self)
        box.setWindowTitle(_ui_t("ui.chrome.recalculate"))
        box.setText(
            _ui_t("ui.chrome.select_recalculation_method_quick_recalculate_seconds_re_sum_by_currently_recognized_data_match_contracts_refresh_all_views_complete_re_recognize_about_13_minutes_re_split_within_software_re_recognize_cost_code_project_payee_retain_your_manual_changes_no_need_to_restart")
        )
        quick_btn = box.addButton(_ui_t('ui.recalculate.quick'), QMessageBox.ButtonRole.AcceptRole)
        full_btn = box.addButton(_ui_t('ui.recalculate.full_recognition'), QMessageBox.ButtonRole.ActionRole)
        box.addButton(_ui_t('common.cancel'), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is full_btn:
            self._v2_force_resplit()
            return
        if clicked is not quick_btn:
            return
        if self._v2_cloud_authority_active():
            self._v2_start_authoritative_job_type(
                "recalculate_project_rollups",
                payload={"requested_view": str(self._v2_view_mode.value)},
            )
            return
        # 快速重算
        if hasattr(self, "_v2_mark_db_dirty"):
            self._v2_mark_db_dirty(refresh_inputs=True, contracts=True)
        else:
            self._v2_cost_summary_cache = None
        # item4/5: 快速重算也用当前字典重识别预算 + 合同范围(让识别修复落到 existing 数据; 否则识别
        # 冻结在导入时, 重算不动它)。owner 验收: 合同单方/合同台账识别错(Plastering→Planting 等)修
        # 在 recognize_contract_scope, 须重识别合同才生效; 合同/预算各 2-3 百条, 秒级, 不重拆流程。
        for fn in (
            "_v2_recognize_all_budgets",
            "_v2_recognize_all_contract_scopes",
        ):
            if hasattr(self, fn):
                try:
                    getattr(self, fn)()
                except Exception as e:  # noqa: BLE001
                    print(f"_v2_force_recalc {fn} warning: {e}")
        # #6 真重算(owner 2026-06-18): 用当前科目释义字典就地重识别所有流程叶子行的 Cost Code(跳过手改)
        # → 工人/科目/费用类别 视角的识别 Cost Code 随之刷新。旧快速重算不做这步, 故工人识别CostCode 恒空、
        # 重算无效(只有重导字典才更新)。秒级、不重拆。改了码的 record 随即落库(审计 A2: 否则合计走 DB
        # 读旧码与明细不一致+双计)。
        flows_changed = self._v2_realign_flows_to_contracts()
        self._v2_refresh_all_views()
        QMessageBox.information(
            self,
            _ui_t("ui.chrome.recalculate"),
            _ui_t("ui.controller.grid_controller.v2_force_recalc.message").format(flow_count=flows_changed),
        )

    def _v2_commitment_vendor_resolver(self):
        """缓存的 **plain** VendorResolver(vendors)(与 recognize_vendors_if_missing 同基准, 否则
        vendor_id 对不上)。优先复用引擎上 load_worker 暖好的那个(免冷启 6s); 否则本地建一个并缓存。
        ``_costflow_vendors`` 重载时由 _on_v2_loaded 清缓存。"""
        engine = getattr(self, "_costflow_split_engine", None)
        r = getattr(engine, "_commitment_vendor_resolver", None) if engine is not None else None
        if r is None:
            r = getattr(self, "_v2_commitment_vendor_resolver_cache", None)
        if r is None:
            from costflow.project_map import VendorResolver

            r = VendorResolver(getattr(self, "_costflow_vendors", None))
            self._v2_commitment_vendor_resolver_cache = r
            if engine is not None:
                engine._commitment_vendor_resolver = r
        return r

    def _v2_build_commitment_index(self):
        """v18 合同口径(owner 2026-06-20): 用**当前**合同台账建 ContractIndex(承诺口径 + 流程对齐索引)。

        ★性能(owner 2026-06-20「会不会卡」): 按(台账指纹, 字典指纹)**缓存**——每次刷新调用先比指纹,
        台账/字典没变直接返回缓存(几毫秒); 仅台账/字典变更时才真重建(暖解析器约 90ms)。否则每刷新冷建
        合同索引(冷解析 706 供应商实测 6s)= 卡顿回归。VendorResolver 复用引擎暖解析器(见
        _v2_commitment_vendor_resolver)。失败 → None(调用方回退旧口径)。"""
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return None
        try:
            from costflow.services.contract_index import build_contract_index
            from costflow.services.split_cache import (
                _contract_ledger_fingerprint,
                _cost_code_dict_fingerprint,
                _master_data_fingerprint,
            )

            fp = (
                _contract_ledger_fingerprint(db),
                _cost_code_dict_fingerprint(db),
                _master_data_fingerprint(db),  # 审计 H5: 供应商/项目主数据+别名变更也使承诺缓存失效
            )
            cached = getattr(self, "_v2_commitment_index_cache", None)
            if cached is not None and cached[0] == fp:
                return cached[1]

            pres = self._v2_project_resolver() if hasattr(self, "_v2_project_resolver") else None

            def _pcanon(tok, _pr=pres):
                if _pr is None:
                    return str(tok or "")
                try:
                    return _pr.resolve_token(str(tok or "")).project_name or str(tok or "")
                except Exception:
                    return str(tok or "")

            ci = build_contract_index(
                db,
                "local",
                getattr(self, "_costflow_cost_codes", None),
                self._v2_commitment_vendor_resolver(),
                _pcanon,
            )
            self._v2_commitment_index_cache = (fp, ci)
            return ci
        except Exception as e:  # noqa: BLE001 — 索引装配失败不应阻断重算/重拆
            print(f"_v2_build_commitment_index warning: {e}")
            return None

    def _v2_attach_contract_index(self, engine) -> None:
        """给引擎装/换「合同识别索引」, 使拆分/重识别时流程码向已签合同对齐(识别供应商名称匹配为硬前提)。
        台账增删改导后调本方法重建索引即时生效。"""
        if engine is None or not hasattr(engine, "set_contract_index"):
            return
        ci = self._v2_build_commitment_index()
        if ci is not None:
            engine.set_contract_index(ci)

    def _v2_realign_flows_to_contracts(self) -> int:
        """用当前字典 + 台账就地重识别非手改流程叶子的 Cost Code 并**向合同对齐**(不重拆), 再把**实际改了
        码**的 record 持久化到 split_rows。返回改动行数。

        ★为何要持久化(审计 A2, 2026-06-21): 科目/费用类别视角的**逐码明细**走引擎内存行(对齐已生效),
        但**合计行/底部状态栏**经 _v2_canonical_incurred_by_project → 成本汇总, 后者从 ``split_rows`` **DB**
        读 recognized_cost_code。只改内存不落库 → 合计读旧兄弟码 → 承诺与实付落两键被 max 各算一次 = 双计,
        且明细(已对齐)≠合计。故重识别后必须把改了码的 record 落库, 两条路径同源。只有自动行码会变, 手动行
        冻结; 自动行不入同步队列(_v2_enqueue_split_rows 仅手动行)→ 各机各自对齐, 无 ping-pong。"""
        return self._v2_incremental_recog_realign("contract")

    # ------------------------------------------------------------------ P3 增量重识别 ----
    def _v2_engine_fully_hydrated(self) -> bool:
        """P3 hole#5 硬不变量: 引擎是否已对**全量** records 完整 hydrate(每个 rec 的 record_id 都在
        ``engine.rows_by_record``)。**仅**全覆盖才允许推进指纹/startup 短路, 否则部分 hydrate 推进
        =谎报 fresh→DB 留旧码→永久旧数据(踩铁律)。

        records_by_id 必须用完整 ``_costflow_records``(禁 filtered 子集)。无引擎/无 records → False
        (保守, 退回全量)。"""
        engine = getattr(self, "_costflow_split_engine", None)
        records = list(getattr(self, "_costflow_records", None) or [])
        if engine is None or not records:
            return False
        rows_by_record = getattr(engine, "rows_by_record", None)
        if not isinstance(rows_by_record, dict):
            return False
        for rec in records:
            try:
                rid = int(getattr(rec, "record_id", 0) or 0)
            except (TypeError, ValueError):
                return False
            if rid <= 0 or rid not in rows_by_record:
                return False  # 任一全量 record 不在引擎里 → 未完整 hydrate → 不许推进
        return True

    def _v2_advance_recog_fingerprint_if_full_coverage(self) -> bool:
        """P3(增补15·共享护栏) 重识别落库后, **仅在全覆盖**时把拆分缓存指纹推进到当前值, 使下次启动
        ``status.fresh=True`` 不再全量重拆(治"导入完成"风暴)。

        ★铁律(漏拆=旧数据, 绝不可破): 推进指纹**当且仅当** 引擎已对全量 records 完整 hydrate
        (``_v2_engine_fully_hydrated``) 且本轮已对全部非冻结 record 调过 ``re_recognize_flows`` 并落库。
        部分 hydrate / 单格编辑 / 只换 index → 返回 False 不推进(下次启动照常全量, 安全)。

        步骤: clear_revision_cache(丢进程内旧指纹缓存) → compute_cache_fingerprint 取**新**指纹(已含
        新 dict_fp/ledger_fp) → 仅当 ``staleness_is_recognition_only(cached, 新fp)`` 为真(确认过期只来自
        识别输入变, 结构不变) → ``finalize_recognition_realign``(只刷 meta 指纹, 不写/删任何 split_rows)。
        返回是否推进了指纹。"""
        if not _INCREMENTAL_RECOG_RESPLIT:
            return False
        cache = getattr(self, "_costflow_split_cache", None)
        db = getattr(self, "_costflow_db", None)
        engine = getattr(self, "_costflow_split_engine", None)
        path = (
            getattr(self, "_costflow_excel_path", None) or getattr(self, "excel_path", None) or ""
        )
        if cache is None or db is None or engine is None or not path:
            return False
        # hole#5: 未对全量 records 完整 hydrate → 绝不推进(部分覆盖会谎报 fresh)。
        if not self._v2_engine_fully_hydrated():
            return False
        try:
            from costflow.services.split_cache import (
                SQLITE_FLOW_SOURCE,
                clear_revision_cache,
                compute_cache_fingerprint,
                staleness_is_recognition_only,
            )

            cached_fp = cache.cached_fingerprint(path)
            clear_revision_cache(db)  # 丢进程内旧指纹, 取最新(含新 dict_fp/ledger_fp)
            new_fp = compute_cache_fingerprint(db, SQLITE_FLOW_SOURCE)
            if not new_fp:
                return False
            # 仅当过期纯来自识别输入(dict/ledger)变、结构未变, 才用指纹推进替代全量重拆。
            # 源内容/算法版本变 → 留给全量路径(staleness 判 False), 这里不推进(安全方向)。
            if not staleness_is_recognition_only(cached_fp, new_fp):
                return False
            cache.finalize_recognition_realign(SQLITE_FLOW_SOURCE, new_fp, engine)
            self._costflow_split_fingerprint = new_fp
            return True
        except Exception as e:  # noqa: BLE001 — 推进指纹失败不应中断(下次启动全量自愈)
            print(f"_v2_advance_recog_fingerprint warning: {e}")
            return False

    def _v2_incremental_recog_realign(self, reason: str) -> int:
        """P3(增补15) 字典/台账变后的**就地增量重识别**(dict/contract 两路共用·hole#1)。

        用当前字典 + 台账对**全部非冻结** record 就地重识别 Cost Code 并向合同对齐(``re_recognize_flows``,
        不重拆/不动结构/不动 split_amount), 把改了码的 record 落库(审计 A2: 合计/状态栏读 DB 码, 须同源),
        然后调共享护栏 ``_v2_advance_recog_fingerprint_if_full_coverage`` 推进指纹(仅全覆盖才推进)。

        ★hole#1(字典路): 字典真实 runtime 入口 ``_v2_reload_cost_code_index`` 原**重建空引擎**、从不
        re_recognize_flows 也不落 flow split_rows → 字典变后 DB 留旧码、下次启动全量重拆。本方法是字典/
        台账**唯一**的『重识别+落库+推进指纹』钩子, dict 路改为复用现有 hydrate 引擎走本方法(不重建空)。
        返回改动行数。"""
        engine = getattr(self, "_costflow_split_engine", None)
        db = getattr(self, "_costflow_db", None)
        if engine is None or db is None or not hasattr(engine, "re_recognize_flows"):
            return 0
        try:
            import time as _t

            _t0 = _t.perf_counter()
            # ★性能根治(2026-06-28 真机实测·owner 报"改合同 CostCode 卡 33-50s"头号真凶):
            # 仅当**字典本身可能变了**(reason='dict'/'startup')才重载字典并替换 cost_code_index。
            # 合同/工人变时字典没变 —— 旧实现每次都 load_cost_codes_from_db + 换新 index 对象, 把 index 上的
            # `_fuzzy_cands`/`_recog_split_memo` 暖缓存(SequenceMatcher × 字典每条描述)整丢 → 下次
            # re_recognize_flows 冷建。实测: 换 index 后重识别 ~21s; 复用暖 index 仅 ~0.4s(40304 叶子)。
            # 故按 reason 决定是否重载; 合同变只需重建合同对齐索引(下行), 字典暖缓存保留。
            if (
                reason in ("dict", "startup")
                or getattr(engine, "cost_code_index", None) is None
                or getattr(self, "_costflow_cost_codes", None) is None
            ):
                from costflow.cost_code import load_cost_codes_from_db

                self._costflow_cost_codes = load_cost_codes_from_db(db)
                engine.cost_code_index = self._costflow_cost_codes  # 字典真变了才换(否则毁暖缓存)
            self._v2_attach_contract_index(engine)  # 用最新台账重建对齐索引(合同变必做)
            # records_by_id 用完整 _costflow_records(禁 filtered 子集): 模糊兜底取流程详情 + 全覆盖判定。
            records_by_id = {
                rec.record_id: rec for rec in (getattr(self, "_costflow_records", None) or [])
            }
            changed = engine.re_recognize_flows(records_by_id)
            rids = sorted(getattr(engine, "last_realigned_record_ids", None) or ())
            if rids and hasattr(self, "_v2_persist_split_records"):
                self._v2_persist_split_records(rids)  # 落库, 合计/状态栏与明细同源
            # 全部非冻结 record 已重识别并落库 → 推进指纹(仅全覆盖才推进, 治"导入完成"风暴)。
            self._v2_advance_recog_fingerprint_if_full_coverage()
            # P3 可见标记(发版验证用): 这是「就地增量重识别」(不重拆/不动 split_amount)。owner perf.log
            # 据此确认字典/合同变**没有**触发全量重拆 —— 对照: 若同期出现 `split_worker.split` 的几十秒
            # 大耗时, 才是走了旧的全量重拆 30k(导入风暴)。两者不会同时出现, 这行=P3 生效的正面证据。
            try:
                from costflow.services import perf_log

                perf_log.write(
                    f"[perf] incremental_recog_realign reason={reason} "
                    f"changed={changed} records={len(records_by_id)} "
                    f"{(_t.perf_counter() - _t0) * 1000:.0f}ms (no full resplit)"
                )
            except Exception:
                pass
            return changed
        except Exception as e:  # noqa: BLE001 — 重对齐失败不应中断
            print(f"_v2_incremental_recog_realign({reason}) warning: {e}")
            return 0

    def _v2_force_resplit(self, auto: bool = False) -> None:
        """owner: 在软件内「完整重新识别(重拆)」——不用重开软件。

        复用启动时同一套安全机制: ``clear_auto_rows`` 只删自动行(``_DELETE_AUTO_ROWS_SQL`` 安全阀
        保留你手改过的识别行)→ 重建空引擎 → 失效拆分指纹 → 后台 SplitPrecomputeWorker 重拆+重新
        识别"纯自动"记录(带进度条), 完成回调自动刷新。手改过的记录保持冻结、不被覆盖。

        ``auto=True``: 由「软件更新后强制完整重算」自动调用(见 workbook._on_v2_loaded)。此时**不弹
        任何对话框**(改打印日志, 不打断启动), 进度提示也换成「软件已更新…」。两种调用都标记本次为
        「完整重算」, 重拆完成(或无可重拆)时记下当前 ``app.recompute_version``, 供下次启动判断版本是否
        又变了。背景(owner 2026-06-23): 软件更新可能改了算法/代码, 若只更新不重算, 显示的还是旧逻辑
        算出的数(错的)→ 更新后必须强制按新代码完整重算一遍。"""
        from PyQt6.QtWidgets import QMessageBox

        if self._v2_cloud_authority_active():
            self._v2_start_authoritative_job_type(
                "rebuild_split_rows",
                payload={
                    "automatic": bool(auto),
                    "requested_view": str(self._v2_view_mode.value),
                },
            )
            return

        db = self._costflow_db
        cache = getattr(self, "_costflow_split_cache", None)
        path = getattr(self, "_costflow_excel_path", None) or getattr(self, "excel_path", None)
        records = list(getattr(self, "_costflow_records", None) or [])
        if db is None or cache is None or not path or not records:
            if auto:
                print("force_resplit(auto): 当前无可重拆数据, 跳过(下次加载再试)")
            else:
                QMessageBox.warning(self, _ui_t("common.recognize_again"), _ui_t("ui.chrome.no_data_available_for_re_splitting"))
            return
        if getattr(self, "_split_precompute_worker", None) is not None:
            if auto:
                print("force_resplit(auto): 已有重拆任务在运行, 跳过")
            else:
                QMessageBox.information(self, _ui_t("common.recognize_again"), _ui_t("ui.chrome.a_re_splitting_task_is_already_running_please_wait"))
            return
        # 标记本次为「完整重算」: 重拆完成回调(_on_split_precompute_finished)据此记下版本号;
        # ``kind`` 还驱动进度提示文案(version=更新后自动 / manual=菜单手动)。
        self._v2_full_recompute_in_flight = True
        self._v2_recompute_kind = "version" if auto else "manual"
        # item4/5/10: 完整重新识别也用当前字典重识别预算 + 合同(预算/合同识别不在流程重拆里)。
        for fn in (
            "_v2_recognize_all_budgets",
            "_v2_recognize_all_contract_scopes",
        ):
            if hasattr(self, fn):
                try:
                    getattr(self, fn)()
                except Exception as e:  # noqa: BLE001
                    print(f"_v2_force_resplit {fn} warning: {e}")
        try:
            cache.clear_auto_rows()  # 删自动行, 保留用户手改行(安全阀)
            from costflow.services.cache_coordinator import CacheCoordinator
            from costflow.services.split_cache import invalidate_source_split_cache
            from costflow.split_engine import SplitEngine

            self._costflow_split_engine = SplitEngine(
                self._costflow_projects, self._costflow_cost_codes
            )
            self._v2_attach_contract_index(self._costflow_split_engine)  # v18 合同口径对齐索引
            invalidate_source_split_cache(db)
            # ★彻底清空所有派生缓存(owner 2026-06-23: 更新后强制重算须不留任何旧逻辑算的结果)。
            # clear_auto_rows 删了自动拆分行、invalidate 清了拆分指纹; 这里再**物理删空**视角合计缓存
            # (presenter_cache 全命名空间)。否则旧条目虽因指纹失配不会被取用, 仍残留表中——显式删空,
            # 让"清缓存"无任何疑点。用户手改行(真数据)不在清除范围, 安全保留。
            try:
                CacheCoordinator(db).invalidate()  # namespace=None → 删空整张 presenter_cache
            except Exception as e:  # noqa: BLE001 — 清缓存失败不该挡住重拆
                print(f"_v2_force_resplit presenter cache clear warning: {e}")
            # already_hydrated=False → 先 hydrate 回用户手改行, 再后台重拆缺失的"纯自动"记录。
            started = self._maybe_start_split_precompute(path, records, already_hydrated=False)
        except Exception as e:  # noqa: BLE001
            self._v2_full_recompute_in_flight = False
            self._v2_recompute_kind = None
            if auto:
                print(f"force_resplit(auto) 启动重拆失败: {e}")
            else:
                QMessageBox.warning(self, _ui_t("common.recognize_again"), _ui_error_message('ui.recalculate.full_start_failed', e, context='grid_controller._v2_force_resplit'))
            return
        if not started:
            # 没有需要重拆的记录(全是用户手改) → 完整重算已完成 → 记下版本 + 刷新。
            self._v2_full_recompute_in_flight = False
            self._v2_recompute_kind = None
            if hasattr(self, "_v2_store_recompute_version"):
                self._v2_store_recompute_version()
            self._v2_refresh_all_views()
            if not auto:
                QMessageBox.information(
                    self, _ui_t("common.recognize_again"), _ui_t("ui.chrome.no_automatic_rows_to_re_recognize_your_manual_changes_are_retained")
                )

    def _v2_apply_import_flash(self, rows) -> None:
        """把「本次导入/新增」的行就地标成浅黄, 方便用户一眼看到新行。两类标记:

        - **R13 流程视角**: 数据源更新新增的流程行(按 record_id), 短暂(~6 秒)后自动清除。
        - **条27 主数据视角**: 导入的供应商/科目释义/合同/工人行(按各自实体 id),
          **持续到 owner 点「保存到本地」**(见 ``_v2_clear_imported_marks``)。

        每个视角刷新都会调本方法; 无标记时是廉价 no-op。
        """
        try:
            from costflow.ui_colors import IMPORTED_NEW
            from costflow.views.grid_columns import ViewMode

            mode = getattr(self, "_v2_view_mode", None)
            # R13: 流程视角新增 record 行(瞬时)。
            flash = getattr(self, "_v2_flash_record_ids", None)
            if flash and mode == ViewMode.FLOW:
                for r in rows or []:
                    if not getattr(r, "is_group", False) and getattr(r, "record_id", None) in flash:
                        r.background = IMPORTED_NEW
            # 条27: 主数据视角导入/新增行(持续到保存)。各视角 → (标记scope, 行实体id 所在 raw_cells 键)。
            store = getattr(self, "_v2_imported_ids", None)
            if store:
                spec = {
                    ViewMode.SUPPLIER: ("vendor", "vendor_id"),
                    ViewMode.COST_CODE_DICT: ("cost_code_dict", "code"),
                    ViewMode.CONTRACT_LEDGER: ("contract_ledger", "contract_id"),
                    ViewMode.OFF_PROCESS_COST: ("off_process", "off_process_id"),
                }.get(mode)
                if spec:
                    scope, key = spec
                    marked = store.get(scope)
                    if marked:
                        for r in rows or []:
                            rid = str((getattr(r, "raw_cells", None) or {}).get(key, "") or "")
                            if rid and rid in marked:
                                r.background = IMPORTED_NEW
        except Exception as e:  # noqa: BLE001
            print(f"_v2_apply_import_flash warning: {e}")

    def _v2_mark_imported(self, scope: str, ids) -> None:
        """条27: 记下某主数据视角本次导入/新增的实体 id; 渲染时标浅黄, 持续到保存。

        ``scope`` ∈ {vendor, cost_code_dict, contract_ledger}; ``ids`` 为对应
        视角行 ``raw_cells`` 里的实体 id(vendor_id / code / contract_id / worker_id)。"""
        clean = {str(i) for i in (ids or []) if str(i or "").strip()}
        if not clean:
            return
        store = getattr(self, "_v2_imported_ids", None)
        if not isinstance(store, dict):
            store = {}
            self._v2_imported_ids = store
        store.setdefault(str(scope), set()).update(clean)

    def _v2_repaint_local_highlight_state(self) -> None:
        """Repaint transient highlighting without turning it into a data read."""

        repaint = getattr(self, "_v2_apply_current_cloud_rows_locally", None)
        if callable(repaint) and repaint():
            return
        cloud_active = getattr(self, "_v2_cloud_authority_active", None)
        if callable(cloud_active) and cloud_active():
            publish_error = getattr(self, "_v2_publish_local_presentation_error", None)
            if callable(publish_error):
                publish_error(t("status.cloud.local_display_failed"))
            return
        self._v2_refresh_grid()

    def _v2_clear_imported_marks(self) -> None:
        """条27: owner 点「保存到本地」后清除全部「本次导入」高亮并刷新当前网格。"""
        if getattr(self, "_v2_imported_ids", None):
            self._v2_imported_ids = {}
            try:
                self._v2_repaint_local_highlight_state()
            except Exception:
                pass

    def _v2_set_import_flash(self, record_keys) -> None:
        """R13: 标记新增流程行(record_key→record_id), 流程视角短暂(~6秒)标色后自动清除。"""
        keys = [str(k) for k in (record_keys or []) if str(k or "").strip()]
        if not keys:
            return
        try:
            from PyQt6.QtCore import QTimer

            from costflow.schema import record_id_for_key

            self._v2_flash_record_ids = {record_id_for_key(k) for k in keys}
            QTimer.singleShot(6000, self._v2_clear_import_flash)
        except Exception as e:  # noqa: BLE001
            print(f"_v2_set_import_flash warning: {e}")

    def _v2_clear_import_flash(self) -> None:
        if getattr(self, "_v2_flash_record_ids", None):
            self._v2_flash_record_ids = None
            try:
                self._v2_repaint_local_highlight_state()
            except Exception:
                pass

    def _v2_refresh_all_views(self, records=None):
        """刷新主网格 + 所有已打开的子窗口（owner ROUND4 ① 编辑联动地基）。

        核心原则：任何地方改了单元格，都要让「所有界面/视角/窗口」同步、不失真。
        主网格走 ``_v2_refresh_grid``；子窗口各自带一个 ``_v2_refresh`` 刷新回调
        （打开上级完整行 / 当前项目被拆分行），独立作用域工作台回退用 ``reload_rows``。
        已关闭/销毁的窗口（PyQt 包装的 C++ 对象失效）用 RuntimeError 兜底跳过
        （参考 ribbon eventFilter 的兜底）。
        """
        # 「上级完整行」类弹窗打开期间(计数>0), 停掉所有界面重算/重画(主网格 + 子窗口),
        # 只记 pending。编辑写库/入队/同步全不受影响; 弹窗全关时自动一次性刷新。
        if getattr(self, "_v2_batch_edit_dialog_count", 0) > 0:
            self._v2_pending_refresh = True
            return
        self._v2_refresh_grid(records)
        for attr in (
            "_v2_parent_row_dialogs",
            "_v2_split_parent_dialogs",
            "_v2_scoped_dialogs",
        ):
            for dlg in list(getattr(self, attr, None) or []):
                refresh = getattr(dlg, "_v2_refresh", None) or getattr(dlg, "reload_rows", None)
                if refresh is None:
                    continue
                try:
                    refresh()
                except RuntimeError:
                    pass  # 窗口已关闭/销毁，跳过
                except Exception as e:  # noqa: BLE001 — 单个子窗口刷新失败不应中断其它
                    print(f"_v2_refresh_all_views warning: {e}")

    def _v2_project_budgets_for_records(self, records, hide_split_row_ids=None) -> dict:
        """科目视角(cost_code)按当前筛选 records 涉及的项目, 取项目预算工作簿按码预算
        (多项目 D7 合并求和)。需求4。非 cost_code 视角返回 {}(其它视角不接工作簿预算)。

        从筛选 records 的取数叶子 recognized_project_id 推出当前涉及的项目集合, 再交给
        analysis._v2_load_project_budgets_by_code。集中在此, 让科目视角的每条刷新路径
        (主路径 + cost_summary 回退)都拿到预算, 避免编辑后预算列被清空。

        ★大改造III(owner 2026-06-13, 850 预算虚高 bug): 一条流程的拆分行常**跨多个项目**
        (同一发票/付款拆给十几个项目)。筛选到项目 X 时, 项目筛选已**叶子级隐藏**别项目的子行
        (``hide_split_row_ids``), 但本函数原先遍历 record 的**全部**子行取 pid → 把别项目的预算
        也灌进来(850/S0198 视角冒出 S0054 的 01-00-0000=22,180.90, 合计虚高近 10 倍)。修复=
        跳过被隐藏的子行, 让预算项目集**只含可见(在册)叶子的项目**, 与动态成本列(已按 ``flat``
        排除隐藏叶子)口径完全一致。``hide_split_row_ids`` 缺省(None/无筛选)时行为不变。"""
        if getattr(self._v2_view_mode, "value", "") not in (
            "cost_code",
            "fee_category",
            "cost_summary",
        ):
            return {}
        engine = self._costflow_split_engine
        if engine is None:
            return {}
        hide = hide_split_row_ids or set()
        pids = set()
        for rec in records or []:
            for sr in engine.rows_by_record.get(rec.record_id, []) or []:
                if hide and getattr(sr, "row_id", None) in hide:
                    continue
                pid = str(getattr(sr, "recognized_project_id", "") or "")
                if pid:
                    pids.add(pid)
        if not pids:
            return {}
        try:
            return self._v2_load_project_budgets_by_code(pids)
        except Exception as e:  # noqa: BLE001 — 预算取数失败不应中断渲染
            print(f"_v2_project_budgets_for_records warning: {e}")
            return {}

    def _v2_budget_grand_total_for_records(self, records, hide_split_row_ids=None) -> float:
        """科目视角合计行的预算 = 锚定各涉及项目预算表「合计行金额」(=Excel 总额, 权威)之和。

        ★只在**无表头筛选**时锚定(全量看项目 → 合计=Excel); 有表头筛选时返回 0 → build_footer_row
        退回逐码 own 求和(只统计可见子集, 与动态等列一致)。
        #12(owner 2026-06-18): **费用类别视角也锚定**同一工作簿总额(原来非 cost_code 直接返 0 →
        费用类别只展示可直接归类的预算/已发生)。两者同项目集、同权威总额。其它视角仍返 0。
        项目集与 :meth:`_v2_project_budgets_for_records` 同口径(可见叶子 recognized_project_id)。"""
        if getattr(self._v2_view_mode, "value", "") not in ("cost_code", "fee_category"):
            return 0.0
        mode_key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        if (getattr(self, "_v2_header_filters_by_mode", {}) or {}).get(mode_key):
            return 0.0  # 有表头筛选 → 不锚定项目总额, 由逐码求和统计可见子集
        engine = self._costflow_split_engine
        if engine is None:
            return 0.0
        hide = hide_split_row_ids or set()
        pids = set()
        for rec in records or []:
            for sr in engine.rows_by_record.get(rec.record_id, []) or []:
                if hide and getattr(sr, "row_id", None) in hide:
                    continue
                pid = str(getattr(sr, "recognized_project_id", "") or "")
                if pid:
                    pids.add(pid)
        return self._v2_budget_grand_total(pids) if pids else 0.0

    def _v2_canonical_incurred_by_project(self, cached_only: bool = False):
        """每项目「承诺口径已发生」(P1 财务唯一口径, owner 2026-06-20)。

        与底部「当前展示」状态栏、成本汇总视角**完全同源**——直接取 ``CostSummaryPresenter``(带缓存,
        承诺口径 = 每合同每码 max(台账, 实付) + 无合同付款, **整项目桶算一次**)。供各视角合计行 + 付款
        视角锚定, 使合计行 == 状态栏 by construction; 逐码相加会漏未识别码/合同跨码取大虚高, 故不逐码加。
        返回 ``{project_id: 已发生}``。

        ``cached_only=True``(async footer): 只取已缓存结果, 缓存未命中返回 ``None``(不在当前线程同步
        重建整个成本汇总 ~12s)→ 调用方据此走"合计行先显示回退值、后台暖好再补"。"""
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return {}
        try:
            from costflow.services.business_api_read_models import (
                load_cost_summary_view_for_desktop,
            )

            view = load_cost_summary_view_for_desktop(
                db,
                getattr(self, "_costflow_cloud", None),
                user_id=self._current_user_id(),
                include_unconfirmed=False,
                cached_only=cached_only,
            ).view
        except Exception as e:  # noqa: BLE001 — 取数失败不应中断渲染
            print(f"_v2_canonical_incurred_by_project warning: {e}")
            return {}
        if view is None:
            return None  # cached_only 且缓存冷 → 让调用方延后(async footer), 绝不同步卡 12s

        def _f(x):
            try:
                return float(str(x or 0).replace(",", ""))
            except (TypeError, ValueError):
                return 0.0

        out: dict = {}
        for r in getattr(view, "rows", ()) or ():
            pid = str(getattr(r, "row_key", "") or "")
            if pid:
                out[pid] = _f((getattr(r, "values", None) or {}).get("summary_incurred_cost"))
        return out

    def _v2_incurred_grand_total_for_records(
        self, records, hide_split_row_ids=None, cached_only=False
    ):
        """科目/费用类别合计行「已发生」锚 = 涉及项目承诺口径已发生之和(与状态栏同源, P1 唯一口径)。

        ★只在**无表头筛选**时锚定(全量看项目 → 合计=承诺口径); 有表头筛选返回 ``None`` → build_footer_row
        退回逐码 own 求和(只统计可见子集)。项目集与 :meth:`_v2_budget_grand_total_for_records` 同口径。

        ``cached_only=True`` 且承诺已发生缓存冷 → 返回 ``_INCURRED_PENDING`` 哨兵(async footer): 调用方
        先用回退合计秒显, 后台暖好缓存再重刷补正确锚, 不在网格 worker 里同步卡 ~12s。"""
        if getattr(self._v2_view_mode, "value", "") not in ("cost_code", "fee_category"):
            return None
        mode_key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        if (getattr(self, "_v2_header_filters_by_mode", {}) or {}).get(mode_key):
            return None
        engine = self._costflow_split_engine
        if engine is None:
            return None
        hide = hide_split_row_ids or set()
        pids = set()
        for rec in records or []:
            for sr in engine.rows_by_record.get(rec.record_id, []) or []:
                if hide and getattr(sr, "row_id", None) in hide:
                    continue
                pid = str(getattr(sr, "recognized_project_id", "") or "")
                if pid:
                    pids.add(pid)
        if not pids:
            return None
        by_pid = self._v2_canonical_incurred_by_project(cached_only=cached_only)
        if by_pid is None:
            return _INCURRED_PENDING  # 缓存冷 + cached_only → 延后(async footer)
        return round(sum(by_pid.get(pid, 0.0) for pid in pids), 2)

    def _v2_load_payment_view(self, records=None):
        """付款视角: 按当前筛选的流程聚合按月支付额, 装载复合控件(汇总+各项目子标签)。大改造III C1e。"""
        from costflow.services.payment_timeline import aggregate_monthly_payments

        db = getattr(self, "_costflow_db", None)
        pv = getattr(self, "_v2_payment_widget", None)
        if db is None or pv is None:
            return
        recs = records
        if recs is None:
            all_recs = list(getattr(self, "_costflow_records", []) or [])
            if getattr(self, "_v2_filtered_ids", None) is None:
                recs = all_recs
            else:
                recs = [r for r in all_recs if r.record_id in self._v2_filtered_ids]
        record_keys = {str(getattr(r, "record_key", "") or "") for r in recs} - {""}
        granularity = pv.current_granularity() if hasattr(pv, "current_granularity") else "month"
        # 无流程成本(计入动态=是)按支付时间分月补进付款视角。
        from costflow.services.off_process_cost import normalised_in_dynamic

        opc_rows = [
            {
                "pid": str(r.get("project_id") or ""),
                "code": str(r.get("cost_code") or ""),
                "amount": r.get("amount"),
                "pay_date": str(r.get("pay_date") or ""),
            }
            for r in self._v2_off_process_rows()
            if normalised_in_dynamic(r.get("include_in_dynamic")) == "是"
        ]
        # Phase5(owner 2026-06-17): 付款视角跟随动态成本级联范围。流程付款已经 _v2_filtered_ids
        # 缩过(record_keys); 无流程付款这里按范围项目 id 裁。全局(_nav_scope=None)时不裁。
        # #9(owner 2026-06-18): 仅缩 record_keys 不够 —— 一条流程的拆分行可能识别到**别的项目**, 且
        # 付款视角加载时 _v2_filtered_ids 未必是项目范围 → 时间轴会混入范围外项目。故把范围项目 id 同时
        # 作为 project_ids 传给聚合(双重过滤, 按 recognized_project_id 钉死)。全局(scope_ids=None)→不裁。
        nav_scope = getattr(self, "_nav_scope", None)
        scope_ids = None
        if nav_scope is not None and hasattr(self, "_nav_resolve_project_ids"):
            scope_ids = set(self._nav_resolve_project_ids(nav_scope))
            opc_rows = [r for r in opc_rows if str(r["pid"]) in scope_ids]
        timelines = aggregate_monthly_payments(
            db,
            project_ids=scope_ids,
            record_keys=record_keys,
            granularity=granularity,
            off_process_rows=opc_rows,
            flow_rows=recs,
        )
        # 「科目中文描述」列要中文(desc_zh), 缺中文才退英文(与科目视角 cc_desc_zh 同口径); 修
        # owner 验收: 付款视角该列显示了英文(Allowances…)。req#2。
        desc_by_code = {}
        combined_by_code = {}  # item6: Code 列显 combined(code␠英文描述), 与科目视角一致
        idx = getattr(self, "_costflow_cost_codes", None)
        if idx is not None:
            for e in getattr(idx, "ordered", []) or []:
                code = getattr(e, "code", "")
                if code:
                    desc_by_code[code] = (
                        getattr(e, "desc_zh", "") or getattr(e, "description", "") or ""
                    )
                    combined_by_code[code] = getattr(e, "combined", "") or code
        project_names = {}
        try:
            for row in db.fetchall(
                "SELECT project_id, project_name FROM cloud_project_master "
                "WHERE org_id='local' AND COALESCE(is_deleted,0)=0"
            ):
                project_names[str(row["project_id"])] = str(
                    row["project_name"] or row["project_id"]
                )
        except Exception as e:
            print(f"payment view project names warning: {e}")
        # 预算/动态成本列 = 科目视角口径(按项目 scoped), 与指标/科目视角数字一致。大改造III C1 follow-on。
        try:
            amounts_by_project = self._v2_subject_amounts_by_project(recs)
        except Exception as e:  # noqa: BLE001 — 预算/动态取数失败不应中断付款表
            print(f"payment view amounts warning: {e}")
            amounts_by_project = {}
        # owner 2026-06-15: 上表与科目视角口径一致——传整套科目释义的码(字典顺序), 没金额的码也排上。
        all_codes = [
            str(getattr(e, "code", ""))
            for e in (getattr(idx, "ordered", []) or [])
            if getattr(e, "code", "")
        ]
        # #7: 各项目预算工作簿合计(=Excel 权威总额, 与科目视角 footer 同源), 给付款合计「预算」列用,
        # 使付款动态 = max(已发生总, 预算总) 与科目动态完全一致(非标/归并预算项目 Σ叶子 ≠ Excel 合计)。
        # 修#9.4: 一次批量取各项目当前预算版本(替代逐 pid _v2_budget_grand_total 的 N 次
        # current_for_project); 每项目合计 = round(budget_amount, 2), 与逐 pid 调用逐字节相同。
        budget_total_by_project = self._v2_budget_total_by_project(timelines)
        # #P1(owner 2026-06-20): 付款合计「已发生」锚 = 承诺口径(与状态栏/科目同源), 逐项目取。
        _canon_incurred = self._v2_canonical_incurred_by_project()
        incurred_total_by_project = {
            str(pid): _canon_incurred.get(str(pid), 0.0) for pid in timelines
        }
        pv.load(
            timelines,
            desc_by_code=desc_by_code,
            project_names=project_names,
            amounts_by_project=amounts_by_project,
            combined_by_code=combined_by_code,
            all_codes=all_codes,
            budget_total_by_project=budget_total_by_project,
            incurred_total_by_project=incurred_total_by_project,
        )
        # 底部「当前展示」改用付款视角自己的汇总(切粒度也随之刷新)。大改造III 反馈2。
        try:
            self._v2_update_grid_summary_bar()
        except Exception as e:  # noqa: BLE001
            print(f"payment summary bar warning: {e}")

    def _v2_metrics_areas_and_names(self):
        """全项目的面积口径(project_info_values) + 中文名 —— **每个项目一条**(铁律: 项目名称是
        唯一索引, 不建「编码键 + 名称键」两套身份, 否则拍照选项目等处每个项目列两遍)。

        内部仍以 project_id 做技术键(它与名称 1:1, 仅作 DAO 查询/分桶句柄, 不代表第二身份); 需要
        「按名匹配」的地方(合同单方)用 ``_v2_metrics_name_to_pid`` 把项目名解析到这唯一身份。"""
        areas: dict = {}
        names: dict = {}
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return areas, names
        try:
            from costflow.services.business_api_read_models import (
                load_project_info_view_for_desktop,
            )

            view = load_project_info_view_for_desktop(
                db,
                getattr(self, "_costflow_cloud", None),
            ).view
            if view is None:
                return areas, names
            for presented in view.rows:
                vals = dict(getattr(presented, "values", {}) or {})
                pid = str(vals.get("project_id") or getattr(presented, "row_key", "") or "")
                if not pid:
                    continue
                areas[pid] = vals
                names[pid] = str(vals.get("project_name") or pid)
        except Exception as e:  # noqa: BLE001 — 面积取数失败不应中断渲染
            print(f"_v2_metrics_areas_and_names warning: {e}")
        return areas, names

    def _v2_metrics_name_to_pid(self, names_by_pid):
        """{规范化项目名 → 项目身份(pid)}。合同台账项目文本是项目名/地址 → 按名解析到唯一身份
        (铁律: 项目名称是唯一索引)。pid 仅内部技术键, 与名称 1:1。"""
        from costflow.services.indicator_views import build_name_to_code

        return build_name_to_code(
            [
                {"project_id": pid, "project_name": name}
                for pid, name in (names_by_pid or {}).items()
            ]
        )

    def _v2_metrics_contract_inputs(self):
        """合同台账 → contract_unit_rates 入参(每合同 + 明细行带项目/码/拆分额)。大改造III C2g。

        合同 line/head 的 project_id 存的是项目名/地址 → **按项目名解析到唯一项目身份**(铁律:
        项目名称是唯一索引), 这样合同单方能取到该项目的面积/中文名, 且不产生第二身份。
        """
        out: list = []
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return out
        try:
            from costflow.db import ContractLedgerDAO
            from costflow.services.indicator_views import resolve_project_key
            from costflow.views.presenter import contract_project_ids

            def _g(row, key, default=""):
                try:
                    return row[key]
                except (KeyError, IndexError):
                    return default

            _areas, names_by_pid = self._v2_metrics_areas_and_names()
            name_to_pid = self._v2_metrics_name_to_pid(names_by_pid)
            known_pids = set(names_by_pid)

            def _resolve(text):
                return resolve_project_key(text, name_to_pid, known_pids)

            for contract, lines in ContractLedgerDAO(db).list_with_lines("local"):
                projects = [_resolve(p) for p in contract_project_ids(contract)]
                fallback = projects[0] if projects else ""
                ln_adj = []
                for ln in lines:
                    raw_pid = _resolve(_g(ln, "project_id") or "")
                    ln_adj.append(
                        {
                            "code": str(_g(ln, "scope_cost_code") or ""),
                            "amount": _g(ln, "split_amount", None),
                            "project_id": raw_pid or fallback,
                        }
                    )
                out.append(
                    {
                        "id": str(contract["id"]),
                        "name": str(_g(contract, "contract_name") or ""),
                        "vendor_name": str(_g(contract, "vendor_name") or ""),
                        "signed_date": str(_g(contract, "signed_date") or ""),
                        "remark": str(_g(contract, "remark") or ""),
                        "amount": _g(contract, "contract_amount", None),
                        "fallback_project_id": fallback,
                        "lines": ln_adj,
                    }
                )
        except Exception as e:  # noqa: BLE001
            print(f"_v2_metrics_contract_inputs warning: {e}")
        return out

    # ---- 无流程成本(off-process cost)注入 -------------------------------------
    def _v2_off_process_rows(self) -> list:
        """当前(未软删)「无流程成本」表行 (dict 列表)。库缺失/出错回退空。"""
        return self._v2_cached_refresh_input(
            "off_process_rows",
            self._v2_off_process_rows_uncached,
        )

    def _v2_off_process_rows_uncached(self) -> list:
        """Load off-process rows from the staged business API read model when enabled."""
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return []
        try:
            from costflow.services.business_api_read_models import (
                load_off_process_costs_for_desktop,
            )

            result = load_off_process_costs_for_desktop(
                db,
                getattr(self, "_costflow_cloud", None),
            )
            return [dict(row) for row in result.rows]
        except Exception as e:  # noqa: BLE001
            print(f"_v2_off_process_rows warning: {e}")
            return []

    def _v2_off_process_record_ids(self) -> set:
        """当前注入引擎的无流程成本合成 record_id 集合(供合同匹配/缓存持久化排除用)。"""
        return set(getattr(self, "_v2_off_process_rids", None) or set())

    def _v2_inject_off_process(self, records):
        """把「无流程成本」表合成为虚拟 Record + 叶子 SplitRow 注入拆分引擎, 返回
        ``records + 合成 records``(供 build_rows / subject_amounts 一并消费)。

        幂等且自愈删除: 每次先清掉上轮注入的合成行(引擎里删除的行即消失), 再注入当前 DAO 行。
        合成行带 ``is_off_process`` 标记, 由 流程视角 / 合同匹配 / 拆分缓存持久化 各自排除。"""
        engine = self._costflow_split_engine
        base = list(records or [])
        if engine is None:
            return base
        try:
            from costflow.services.off_process_cost import (
                build_off_process_synthetics,
                normalised_in_dynamic,
            )

            # 清上轮(防删除/改动后的旧合成行残留在引擎里)。
            for rid in getattr(self, "_v2_off_process_rids", None) or set():
                engine.rows_by_record.pop(rid, None)
            for row_id in getattr(self, "_v2_off_process_row_ids", None) or set():
                engine.all_rows.pop(row_id, None)
            # 只注入「是否计入动态=是」的行: 否 的行不计入任何视角(与真实流程标「否」一致 —— 科目/供应商
            # 自带 in-dynamic 闸, 但工人/费用类别视角不闸, 故在源头过滤, 保证 否 在五视角全不计)。
            # 否 的行仍显示在「无流程成本」视角本表(用户在那里改回是)。
            rows_yes = [
                r
                for r in self._v2_off_process_rows()
                if normalised_in_dynamic(r.get("include_in_dynamic")) == "是"
            ]
            syn_records, syn_splits = build_off_process_synthetics(rows_yes)
            by_rid: dict = {}
            row_ids: set = set()
            for sr in syn_splits:
                by_rid.setdefault(sr.record_id, []).append(sr)
                row_ids.add(sr.row_id)
            for rid, srs in by_rid.items():
                engine.rows_by_record[rid] = srs
                for sr in srs:
                    engine.all_rows[sr.row_id] = sr
            self._v2_off_process_rids = {rec.record_id for rec in syn_records}
            self._v2_off_process_row_ids = row_ids
            return base + syn_records
        except Exception as e:  # noqa: BLE001 — 注入失败不阻断主表渲染
            print(f"_v2_inject_off_process warning: {e}")
            return base

    def _v2_subject_amounts_by_project(self, records) -> dict:
        """每个项目(按 split.recognized_project_id)的科目口径逐码金额。

        返回 ``{project_id: {code: {budget, incurred, unincurred, dynamic, has_budget, desc}}}``,
        金额经 ``presenter.subject_amounts_by_code``(科目视角口径, 单一来源)——指标矩阵的预算/动态
        + 付款视角的预算/动态列共用同一口径, 保证跨视图数字一致。大改造III C2/C1。

        ★bug 修复(owner 2026-06-23, 动态成本报告/成本后评估/指标 跨项目串数据): 合同承诺额
        (``commitment_by_code``)是**按码**的聚合, 必须**逐项目** scope —— 否则每个项目都会把**所有
        项目**该码的合同承诺算到自己头上(560 Madrone 一栋房动态成本被灌成 4414 万)。修=循环里逐项目
        把合同匹配上下文(承诺额 + 合同名/额)收敛到本项目, 与主网格筛选到单项目时 set_contract_match_
        context(commitment_by_code=_v2_commitment_by_code(inscope)) 完全同口径; 承诺索引按指纹缓存,
        这里只建一次、按项目名取子集。``contracts_by_row`` 也按本项目可见叶子裁剪(费用类别分类只看本
        项目挂在各行的合同)。"""
        from costflow.dynamic_cost import record_in_dynamic
        from costflow.views import presenter as _presenter
        from costflow.views.presenter import subject_amounts_by_code

        out: dict = {}
        engine = self._costflow_split_engine
        cost_codes = self._costflow_cost_codes
        if engine is None or cost_codes is None:
            return out
        # 无流程成本注入(付款/指标的预算+动态列据此口径) → 这些列含无流程成本。
        records = self._v2_inject_off_process(records)
        self._v2_ensure_splits_for_records(records)
        contracts_by_row = self._v2_build_contracts_by_row(engine, records)
        budgets = self._v2_load_budgets()
        overrides = self._v2_analysis_overrides()
        # 逐项目桶 + 记下每项目归一化项目名(供 scope 合同/承诺)。
        # owner 2026-06-23: 「是否计入动态成本=否」的流程不进动态成本(报告/指标矩阵口径) → 在源头排除,
        # 与状态栏/成本汇总/科目视角统一(off-process 合成行 flow=Ramp+derived 计入=是 → 仍计入)。
        flat_by_pid: dict = {}
        name_by_pid: dict = {}
        for rec in records or []:
            if not record_in_dynamic(rec):
                continue
            for sr in engine.rows_by_record.get(rec.record_id, []) or engine.auto_split(rec):
                pid = str(getattr(sr, "recognized_project_id", "") or "")
                if not pid:
                    continue
                flat_by_pid.setdefault(pid, []).append((rec, sr))
                nm = str(getattr(sr, "recognized_project_name", "") or "").strip().casefold()
                if nm and pid not in name_by_pid:
                    name_by_pid[pid] = nm
        ci = (
            self._v2_build_commitment_index()
            if hasattr(self, "_v2_build_commitment_index")
            else None
        )
        result = self._v2_compute_contract_match(engine)
        # 修#9.5: 预算逐码原先在循环里逐 pid 调 _v2_load_project_budgets_by_code({pid})(每次
        # 1 条 current_for_project + 1 次大 JSON 解析, N 项目 = N 次解析); 改成一次性取全部项目再
        # 按 project_id 重新分组——每条明细自带 "project_id", 过滤回单项目子集与逐 pid 调用逐字节
        # 相同(同 recognized 行序)。COSTFLOW_BATCH_DB_PREFETCH=0 时回退逐 pid。
        _budgets_by_pid = None
        if os.environ.get("COSTFLOW_BATCH_DB_PREFETCH", "1") != "0":
            _budgets_all = self._v2_load_project_budgets_by_code(set(flat_by_pid.keys()))
            _budgets_by_pid = {}
            for _bare, _details in _budgets_all.items():
                for _d in _details:
                    _budgets_by_pid.setdefault(str(_d.get("project_id") or ""), {}).setdefault(
                        _bare, []
                    ).append(_d)
        for pid, flat_p in flat_by_pid.items():
            budgets_p = (
                _budgets_by_pid.get(pid, {})
                if _budgets_by_pid is not None
                else self._v2_load_project_budgets_by_code({pid})
            )
            nm = name_by_pid.get(pid)
            inscope = {nm} if nm else set()
            # 合同上下文(承诺额 + 合同名/额)收敛到本项目, 防跨项目串数据。
            # ★Owner 2026-06-24: 同款带 scoped_dicts 让无流程合同也显完整 metadata。
            if result is not None:
                scoped_names, scoped_amt, scoped_dicts = self._v2_scoped_contract_maps(
                    result, inscope
                )
                commit = ci.commitment_for_project(nm) if (ci is not None and nm) else None
                _presenter.set_contract_match_context(
                    scoped_names,
                    result.ambiguous_row_ids,
                    scoped_amt,
                    commitment_by_code=commit,
                    dicts_by_code=scoped_dicts,
                )
            # 费用类别分类只看本项目可见叶子挂的合同(按 row_id 裁剪 contracts_by_row)。
            row_ids_p = {str(getattr(sr, "row_id", "") or "") for _r, sr in flat_p}
            contracts_p = {rid: c for rid, c in contracts_by_row.items() if str(rid) in row_ids_p}
            out[pid] = subject_amounts_by_code(
                flat_p, cost_codes, contracts_p, budgets_p, budgets, overrides
            )
        # 还原全量合同上下文(本函数只为算每项目金额临时按项目 scope, 别把最后一个项目的 scope
        # 漏给后续读取; 用 result + 全量承诺重置, 不重新匹配)。
        # ★Owner 2026-06-24: 还原同款带全量 dicts_by_code(经 _v2_scoped_contract_maps 跨项目去重)。
        if result is not None:
            _, _, _scope_dicts_global = self._v2_scoped_contract_maps(result, None)
            _presenter.set_contract_match_context(
                result.contract_names_by_code,
                result.ambiguous_row_ids,
                result.incurred_by_code,
                commitment_by_code=(
                    self._v2_commitment_by_code(None)
                    if hasattr(self, "_v2_commitment_by_code")
                    else None
                ),
                dicts_by_code=_scope_dicts_global,
            )
        return out

    def _v2_load_metrics_view(self, records=None):
        """指标分析: 建面/基准/合同三子标签, 按项目 scoped 走科目口径金额 ÷ 面积。大改造III C2g。

        金额逐码 = ``subject_amounts_by_code``(科目视角口径, 单一来源, 经
        ``_v2_subject_amounts_by_project`` 按 ``recognized_project_id`` 分项目); 面积走
        ``project_info_values``。合同单方一行 = 合同×项目(独立于流程筛选, 取全台账)。"""
        if self._v2_cloud_authority_active():
            from costflow.views.grid_columns import ViewMode

            return self._v2_request_authoritative_view(
                ViewMode.METRICS, restore_cached_surface=False)
        from costflow.services.indicator_views import (
            area_unit_rates_for_project,
            contract_unit_rates,
            rollup_subject_amounts,
        )
        from costflow.views.metrics_view import (
            build_benchmark_matrix,
            build_building_matrix,
            build_contract_table,
        )

        mw = getattr(self, "_v2_metrics_widget", None)
        if mw is None:
            return
        engine = self._costflow_split_engine
        cost_codes = self._costflow_cost_codes
        if engine is None or cost_codes is None or getattr(self, "_costflow_db", None) is None:
            mw.load(None, None, None)
            return
        recs = records
        if recs is None:
            all_recs = list(getattr(self, "_costflow_records", []) or [])
            if getattr(self, "_v2_filtered_ids", None) is None:
                recs = all_recs
            else:
                recs = [r for r in all_recs if r.record_id in self._v2_filtered_ids]
        areas_by_project, names_by_project = self._v2_metrics_areas_and_names()
        # req#13: 基准指标下拉随项目信息表面积列动态裁剪(只列真有值的面积类型)。
        try:
            from costflow.cost_logic import available_area_types

            mw.set_benchmark_options(available_area_types(areas_by_project.values()))
        except Exception as e:  # noqa: BLE001 — 下拉裁剪失败退回默认全集, 不阻断渲染
            print(f"_v2_load_metrics_view benchmark options warning: {e}")
        # 「科目中文描述」列要中文(desc_zh)缺则退英文, 与科目视角同口径(req#2)。owner 2026-06-12:
        # 「全码表 + 缩进 + 父级显求和小计」(像科目视角)——code_list 含父级码(L1/L2), 矩阵金额经
        # rollup_subject_amounts 按层级卷(成本列纯求和、预算保持 own), 父级行显层级小计; 含无数据的码。
        desc_by_code = {}
        combined_by_code = {}  # item6: Code 列显 combined(code␠英文描述), 与科目视角完全一致
        code_list = []
        for e in getattr(cost_codes, "ordered", []) or []:
            code = getattr(e, "code", "")
            if not code:
                continue
            desc_by_code[code] = getattr(e, "desc_zh", "") or getattr(e, "description", "") or ""
            combined_by_code[code] = getattr(e, "combined", "") or code
            code_list.append((code, getattr(e, "level", 3)))
        per_project_own = self._v2_subject_amounts_by_project(recs)
        per_project_amounts = {
            pid: rollup_subject_amounts(own, desc_by_code) for pid, own in per_project_own.items()
        }
        project_order = sorted(per_project_amounts, key=lambda p: names_by_project.get(p, p))
        # #16a(owner 2026-06-19): 指标分析默认全部项目, 但可经「筛选范围」按钮按项目类型/成本经办人/
        # 批量项目缩范围(_v2_metrics_scope_pids; None=全部)。只筛建面/基准矩阵的项目列 + 合同单方。
        scope_pids = getattr(self, "_v2_metrics_scope_pids", None)
        if scope_pids is not None:
            project_order = [p for p in project_order if p in scope_pids]
        per_project_building = {
            pid: area_unit_rates_for_project(amounts, areas_by_project.get(pid) or {})
            for pid, amounts in per_project_amounts.items()
        }
        project_meta = {
            pid: {
                "project_type": str((areas_by_project.get(pid) or {}).get("project_type") or ""),
                "cost_owner": str(
                    (areas_by_project.get(pid) or {}).get("project_cost_owner")
                    or (areas_by_project.get(pid) or {}).get("cost_owner")
                    or ""
                ),
            }
            for pid in project_order
        }
        bench_by_code = getattr(self, "_v2_metrics_benchmark_by_code", {}) or {}
        bench_by_contract = getattr(self, "_v2_metrics_benchmark_by_contract", {}) or {}
        building = build_building_matrix(
            per_project_building,
            project_order,
            names_by_project,
            desc_by_code,
            code_list=code_list,
            areas_by_project=areas_by_project,
            combined_by_code=combined_by_code,
            project_meta=project_meta,
        )
        benchmark = build_benchmark_matrix(
            per_project_amounts,
            areas_by_project,
            project_order,
            benchmark_by_code=bench_by_code,
            names_by_project=names_by_project,
            desc_by_code=desc_by_code,
            code_list=code_list,
            combined_by_code=combined_by_code,
            project_meta=project_meta,
        )
        contract_inputs = self._v2_metrics_contract_inputs()
        if scope_pids is not None:  # #16a: 合同单方也按范围筛(命中 scope 项目的合同)。
            contract_inputs = [
                c
                for c in contract_inputs
                if str(c.get("fallback_project_id") or "") in scope_pids
                or any(
                    str(ln.get("project_id") or "") in scope_pids for ln in (c.get("lines") or [])
                )
            ]
        contract_rows = contract_unit_rates(
            contract_inputs,
            areas_by_project,
            names_by_project,
            desc_by_code,
            bench_by_contract,
            combined_by_code=combined_by_code,
        )
        filter_options = []
        for r in contract_rows:
            code = str(r.get("cost_code") or "")
            desc = str(r.get("desc_label") or "")
            if code:
                filter_options.append((f"{code}|{desc}", f"{code} {desc}".strip()))
        if hasattr(mw, "set_contract_filter_options"):
            mw.set_contract_filter_options(filter_options)
        selected_filters = (
            mw.contract_filter_keys() if hasattr(mw, "contract_filter_keys") else set()
        )
        if selected_filters:
            contract_rows = [
                r
                for r in contract_rows
                if f"{r.get('cost_code') or ''}|{r.get('desc_label') or ''}" in selected_filters
            ]
        contract = build_contract_table(contract_rows)
        mw.load(building, benchmark, contract)

    # ---- #16a 指标分析范围筛选(默认全部, 可按项目类型/成本经办人/批量项目缩) ---------------
    def _v2_update_metrics_scope_button(self) -> None:
        """指标分析工具条「筛选范围」按钮: 仅指标视图显示, 文案反映当前范围(全部/N 个项目)。"""
        btn = getattr(self, "_v2_metrics_scope_btn", None)
        if btn is None:
            return
        try:
            from costflow.views.grid_columns import ViewMode

            is_metrics = self._v2_view_mode == ViewMode.METRICS
        except Exception:
            is_metrics = False
        btn.setVisible(is_metrics)
        pids = getattr(self, "_v2_metrics_scope_pids", None)
        if pids is None:
            btn.setText(_ui_t("status.metrics_scope.all"))
            btn.setStyleSheet("")
        else:
            btn.setText(_ui_t("ui.controller.grid_controller.v2_update_metrics_scope_button.text_2").format(project_count=len(pids)))
            btn.setStyleSheet("color: #1a73e8; font-weight: bold;")

    def _v2_open_metrics_scope_menu(self) -> None:
        from PyQt6.QtWidgets import QMenu

        menu = QMenu(self)
        menu.addAction(
            _ui_t("ui.controller.grid_controller.v2_open_metrics_scope_menu.action"), lambda: self._v2_pick_metrics_scope("project_type", _ui_t("ui.controller.grid_controller.v2_open_metrics_scope_menu.title"))
        )
        menu.addAction(
            _ui_t("ui.controller.grid_controller.v2_open_metrics_scope_menu.action_3"), lambda: self._v2_pick_metrics_scope("cost_owner", _ui_t("ui.controller.grid_controller.v2_open_metrics_scope_menu.title_2"))
        )
        menu.addAction(
            _ui_t("ui.controller.grid_controller.v2_open_metrics_scope_menu.action_5"), lambda: self._v2_pick_metrics_scope("project_id", _ui_t("ui.controller.grid_controller.v2_open_metrics_scope_menu.title_3"))
        )
        menu.addSeparator()
        menu.addAction(_ui_t("ui.controller.grid_controller.v2_open_metrics_scope_menu.action_7"), self._v2_clear_metrics_scope)
        btn = getattr(self, "_v2_metrics_scope_btn", None)
        if btn is not None:
            menu.exec(btn.mapToGlobal(btn.rect().bottomLeft()))

    def _v2_clear_metrics_scope(self) -> None:
        self.__dict__.pop("_v2_pending_metrics_scope", None)
        self._v2_metrics_scope_pids = None
        self._v2_update_metrics_scope_button()
        self._v2_load_metrics_view()

    def _v2_pick_metrics_scope(self, dimension: str, title: str) -> None:
        if self._nav_cloud_authority_active():
            if not self.__dict__.get("_nav_cloud_project_catalog_revision"):
                self._v2_pending_metrics_scope = (
                    dimension, title, self._v2_view_mode,
                    self.__dict__.get("_v2_cloud_project_id"),
                )
                self._v2_request_navigation_project_catalog()
                return
            catalog = self.__dict__.get("_nav_cloud_project_catalog") or {}
            if dimension == "project_id":
                candidates = sorted(((pid, item["project_name"]) for pid, item in catalog.items()),
                                    key=lambda pair: pair[1].casefold())
            else:
                field = "project_type" if dimension == "project_type" else "cost_owner"
                candidates = [(value, value) for value in sorted({
                    str(item.get(field) or "").strip() for item in catalog.values()
                    if str(item.get(field) or "").strip()})]
            if not candidates:
                self._v2_metrics_scope_pids = set()
                self._v2_update_metrics_scope_button()
                self._v2_load_metrics_view()
                return
            identity = (self.__dict__.get("_v2_cloud_transport_epoch"),
                        self.__dict__.get("_v2_cloud_project_id"), self._v2_view_mode)
            chosen = self._v2_metrics_checklist_dialog(title, candidates)
            if chosen is None or identity != (
                    self.__dict__.get("_v2_cloud_transport_epoch"),
                    self.__dict__.get("_v2_cloud_project_id"), self._v2_view_mode):
                return
            # A modal dialog pumps Qt events; use the current verified catalog
            # if a directory/permission refresh completed while it was open.
            catalog = self.__dict__.get("_nav_cloud_project_catalog") or {}
            pids = (set(chosen) & set(catalog) if dimension == "project_id" else {
                pid for pid, item in catalog.items() if str(item.get(field) or "").strip() in chosen})
            self._v2_metrics_scope_pids = pids
            self._v2_update_metrics_scope_button()
            self._v2_load_metrics_view()
            return
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return
        if dimension == "project_id":
            names = self._nav_project_names()
            candidates = [
                (pid, names.get(pid, pid)) for pid in sorted(names, key=lambda p: names.get(p, p))
            ]
        else:
            col = "project_type" if dimension == "project_type" else "cost_owner"
            rows = db.fetchall(
                f"SELECT DISTINCT {col} AS v FROM cloud_project_profile "
                f"WHERE org_id='local' AND COALESCE(is_deleted,0)=0 AND COALESCE({col},'')<>'' "
                f"ORDER BY {col}"
            )
            candidates = [(str(r["v"]), str(r["v"])) for r in rows]
        if not candidates:
            QMessageBox.information(self, title, _ui_t("ui.controller.grid_controller.v2_pick_metrics_scope.message"))
            return
        chosen = self._v2_metrics_checklist_dialog(title, candidates)
        if not chosen:
            return
        if dimension == "project_id":
            pids = set(chosen)
        else:
            from costflow.services.scoped_views import Scope, ScopedViewService

            scope = Scope(dimension, chosen[0], tuple(chosen))
            pids = ScopedViewService(db).project_ids_for_scope(scope)
        if not pids:
            QMessageBox.information(self, title, _ui_t("ui.controller.grid_controller.v2_pick_metrics_scope.message_2"))
            return
        self._v2_metrics_scope_pids = pids
        self._v2_update_metrics_scope_button()
        self._v2_load_metrics_view()

    def _v2_metrics_checklist_dialog(self, title: str, candidates):
        """通用多选勾选对话框: ``candidates=[(key, label)]`` → 返回选中的 key 列表(取消=None)。"""
        from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout

        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.resize(420, 520)
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel(_ui_t("ui.controller.grid_controller.v2_metrics_checklist_dialog.text_3"), dlg))
        lst = QListWidget(dlg)
        for key, label in candidates:
            it = QListWidgetItem(label, lst)
            it.setData(Qt.ItemDataRole.UserRole, key)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Unchecked)
        lay.addWidget(lst, 1)
        bar = QHBoxLayout()
        bar.addStretch()
        b_cancel = QPushButton(_ui_t("common.cancel"), dlg)
        b_ok = QPushButton(_ui_t("dlg.ai_cost.apply"), dlg)
        b_ok.setStyleSheet("font-weight:bold;")
        bar.addWidget(b_cancel)
        bar.addWidget(b_ok)
        lay.addLayout(bar)
        b_cancel.clicked.connect(dlg.reject)
        b_ok.clicked.connect(dlg.accept)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        return [
            str(lst.item(i).data(Qt.ItemDataRole.UserRole))
            for i in range(lst.count())
            if lst.item(i).checkState() == Qt.CheckState.Checked
        ]

    def _v2_on_metrics_edited(self, kind, ident, col_key, new_value):
        """指标分析可编辑列回写(大改造III C2h): 合同备注↔合同台账双向同步; 基准指标改选→持久化重算。"""
        ident = ident or {}
        if (
            hasattr(self, "_v2_cloud_authority_active")
            and self._v2_cloud_authority_active()
        ):
            row_id = str(ident.get("_cloud_row_id") or "")
            from costflow.views.grid_columns import ViewMode

            descriptor = (
                getattr(self, "_v2_cloud_metrics_mutations", {}) or {}
            ).get((str(kind), row_id, str(col_key)))
            if not isinstance(descriptor, dict):
                self._v2_publish_cloud_empty_state(
                    ViewMode.METRICS,
                    "Cloud metrics mutation descriptor is missing; local fallback disabled.",
                )
                return
            self._v2_submit_cloud_field_descriptor(descriptor, new_value)
            return
        try:
            if col_key == "mc_remark" and kind == "contract":
                cid = str(ident.get("contract_id") or "")
                contract_ids = [str(x) for x in (ident.get("contract_ids") or []) if str(x or "")]
                if len(contract_ids) > 1:
                    return
                if cid and getattr(self, "_costflow_db", None) is not None:
                    from costflow.db import ContractLedgerDAO

                    # 定点改备注(不碰其它字段); 合同台账视角 reload 即见 = 双向同步。
                    ContractLedgerDAO(self._costflow_db).set_remark(
                        "local", cid, str(new_value or "")
                    )
            elif col_key == "mc_benchmark" and kind == "contract":
                cid = str(ident.get("metric_key") or ident.get("contract_id") or "")
                store = getattr(self, "_v2_metrics_benchmark_by_contract", None)
                if store is not None and cid:
                    store[cid] = str(new_value or "")
                    self._v2_load_metrics_view()
            elif col_key == "mx_benchmark" and kind == "benchmark":
                code = str(ident.get("cost_code") or "")
                store = getattr(self, "_v2_metrics_benchmark_by_code", None)
                if store is not None and code:
                    store[code] = str(new_value or "")
                    self._v2_load_metrics_view()
        except Exception as e:  # noqa: BLE001 — 回写失败不应崩界面
            print(f"_v2_on_metrics_edited warning: {e}")

    # ---- 成本报告(大改造III D)----
    def _v2_current_author(self) -> str:
        """拍照人/编制人 = 登录用户(决策19; Phase 1 走 SessionContext), 兜底系统用户名 getpass。"""
        sess = getattr(self, "session", None)
        if sess is not None and not sess.is_local and sess.label:
            return sess.label
        try:
            import getpass

            return getpass.getuser()
        except Exception:
            return ""

    def _v2_load_cost_report_view(self):
        """Load cloud authority or, outside cloud runtime, legacy local snapshots."""
        if self._v2_cloud_authority_active():
            self._v2_request_authoritative_view()
            return
        rw = getattr(self, "_v2_cost_report_widget", None)
        db = getattr(self, "_costflow_db", None)
        if rw is None or db is None:
            return
        from costflow.db import CostSnapshotDAO

        _areas, names_by_project = self._v2_metrics_areas_and_names()
        rows = CostSnapshotDAO(db).list_snapshots("local")
        # Phase5b: 成本报告按动态成本级联范围只列范围内项目的历次拍照(全局=全部)。
        nav_scope = getattr(self, "_nav_scope", None)
        if nav_scope is not None and hasattr(self, "_nav_resolve_project_ids"):
            scope_ids = set(self._nav_resolve_project_ids(nav_scope))
            rows = [r for r in rows if str(r["project_id"] or "") in scope_ids]
        snaps = [
            {
                "id": str(r["id"]),
                "label": str(r["label"] or ""),
                "created_at": str(r["created_at"] or ""),
                "author": str(r["author"] or ""),
                "total_dynamic": r["total_dynamic"],
                "project_name": names_by_project.get(
                    str(r["project_id"] or ""), str(r["project_id"] or "")
                ),
            }
            for r in rows
        ]
        rw.load_snapshots(snaps)

    def _v2_cloud_cost_report_action_blocked(self, action: str) -> bool:
        """Fail closed instead of reaching legacy report DAOs in cloud mode."""
        if not (
            hasattr(self, "_v2_cloud_authority_active")
            and self._v2_cloud_authority_active()
        ):
            return False
        actions = self.__dict__.get("_v2_cloud_cost_report_actions") or {}
        payloads = self.__dict__.get("_v2_cloud_cost_report_payloads") or {}
        lifecycle = self.__dict__.get("_v2_cloud_cost_report_lifecycle") or {}
        available = {
            "capture": isinstance(actions.get("capture"), dict),
            "open": bool(payloads),
            "generate": bool(payloads),
            "history": isinstance(actions.get("history"), dict),
            "export": actions.get("export_authority") == "cloud_snapshot_payload",
            "delete": bool(lifecycle),
        }.get(str(action), False)
        if available:
            return False
        action_key = {
            "capture": "cost_report.action.capture",
            "open": "cost_report.action.open",
            "generate": "cost_report.action.generate",
            "history": "cost_report.action.history",
            "export": "cost_report.action.export",
            "delete": "cost_report.action.delete",
        }.get(str(action), "cost_report.action.generic")
        message = _ui_t("ui.cloud_action.unavailable.message").format(
            action=_ui_t(action_key)
        )
        hint = getattr(self, "lbl_table_hint", None)
        if hint is not None:
            hint.setText(message)
            hint.setStyleSheet("color: #b3261e; font-weight: bold;")
        QMessageBox.warning(self, _ui_t('ui.cloud_action.unavailable.title'), message)
        return True

    def _v2_on_cost_report_capture(self):
        """点「拍照」: 浮层选项目(搜索/单多选/按类型/经办人筛选) → 每个选中项目各拍一张完整定格
        成本快照 → 存库 → 刷新列表。大改造III 反馈5(替原 QInputDialog) + 决策②(多选各拍一张)。"""
        if self._v2_cloud_cost_report_action_blocked("capture"):
            return
        from PyQt6.QtWidgets import QDialog, QMessageBox

        if self._v2_cloud_authority_active():
            project_id = str(self.__dict__.get("_v2_cloud_project_id") or "")
            if project_id == "__org__":
                authorized = sorted(
                    self.__dict__.get("_v2_cloud_project_catalog_ids") or ()
                )
                if not authorized:
                    QMessageBox.warning(
                        self,
                        _ui_t('ui.cloud_snapshot.title'),
                        _ui_t('ui.cloud_snapshot.no_authorized_project'),
                    )
                    return
                project_id, ok = QInputDialog.getItem(
                    self,
                    _ui_t('ui.cloud_snapshot.title'),
                    _ui_t('ui.cloud_snapshot.project_id_prompt'),
                    authorized,
                    0,
                    False,
                )
                if not ok:
                    return
            if not project_id or project_id == "__org__":
                return
            self._v2_start_authoritative_job_type(
                "capture_cost_report_snapshot",
                payload={"project_id": project_id},
            )
            return

        from costflow.views.project_picker_dialog import ProjectPickerDialog

        db = getattr(self, "_costflow_db", None)
        if db is None:
            return
        areas_by_project, names_by_project = self._v2_metrics_areas_and_names()
        if not names_by_project:
            QMessageBox.information(
                self,
                t("dlg.report_capture.title"),
                t("dlg.report_capture.no_projects"),
            )
            return
        ordered = sorted(names_by_project.items(), key=lambda kv: kv[1])  # [(pid, name)]
        projects = [
            {
                "pid": pid,
                "name": name,
                "project_type": str((areas_by_project.get(pid) or {}).get("project_type") or ""),
                "cost_owner": str(
                    (areas_by_project.get(pid) or {}).get("project_cost_owner") or ""
                ),
            }
            for pid, name in ordered
        ]
        dlg = ProjectPickerDialog(
            projects,
            multi=True,
            title=t("dlg.report_capture.project_picker"),
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        chosen = dlg.selected_ids()
        if not chosen:
            QMessageBox.information(
                self,
                t("dlg.report_capture.title"),
                t("dlg.report_capture.none_selected"),
            )
            return
        records = list(getattr(self, "_costflow_records", []) or [])  # 全量=反映整个项目
        amounts_by_project = self._v2_subject_amounts_by_project(records)
        ok_count = 0
        failed = []
        for pid in chosen:
            try:
                self._v2_capture_one_snapshot(
                    db,
                    pid,
                    names_by_project.get(pid, pid),
                    amounts_by_project.get(pid, {}),
                    areas_by_project.get(pid, {}),
                )
                ok_count += 1
            except Exception as e:  # noqa: BLE001 — 单个项目失败不影响其余
                print(f"_v2_on_cost_report_capture warning ({pid}): {e}")
                failed.append(names_by_project.get(pid, pid))
        self._v2_load_cost_report_view()
        msg = t("dlg.report_capture.done").format(count=ok_count)
        if failed:
            msg += "\n" + t("dlg.report_capture.failed").format(projects=", ".join(failed))
        QMessageBox.information(self, t("dlg.report_capture.done_title"), msg)

    def _v2_capture_one_snapshot(self, db, pid, project_name, code_amounts, project_info):
        """给单个项目生成并存一张完整定格成本快照(反馈5 多选各拍一张的单元)。"""
        import json

        from costflow.db import CostSnapshotDAO, ProjectBudgetVersionDAO
        from costflow.services.cost_snapshot import build_cost_snapshot

        budget_version_id = ""
        source_budget_total = None
        try:
            ver = ProjectBudgetVersionDAO(db).current_for_project("local", pid)
            if ver is not None:
                budget_version_id = str(ver["version_id"])
                source_budget_total = ver["budget_amount"]
        except Exception as e:  # noqa: BLE001
            print(f"snapshot budget version warning: {e}")
        author = self._v2_current_author()
        snap = build_cost_snapshot(
            pid,
            project_name,
            code_amounts,
            project_info,
            budget_version_id,
            author,
            str(time.time()),
            source_budget_total=source_budget_total,
        )
        sid = CostSnapshotDAO(db).create_snapshot(
            "local",
            project_id=pid,
            snapshot_json=json.dumps(snap, ensure_ascii=False),
            label="",
            budget_version_id=budget_version_id,
            author=author,
            total_budget=snap["totals"]["budget"],
            total_dynamic=snap["totals"]["dynamic"],
        )
        self._v2_enqueue_sync("cost_snapshot", sid, {"org_id": "local", "id": sid})  # 全量上云

    def _v2_cost_code_l1_names(self) -> dict:
        """一级科目码(aa-00-0000)→ 中文名(当前字典, 仅报告标签非金额, 不破坏快照定格)。"""
        from costflow.services.cost_report_data import l1_of

        out: dict = {}
        idx = getattr(self, "_costflow_cost_codes", None)
        for e in getattr(idx, "ordered", []) or []:
            code = getattr(e, "code", "")
            if code and l1_of(code) == code:  # 本身就是 L1
                out[code] = getattr(e, "description", "") or ""
        return out

    def _v2_build_cost_report(self, project_ids, overrides=None, for_post_eval=False):
        """为给定项目装配完整动态成本报告 dict(每项目: 选中/最新快照 + 上一次 + 历次序列)。

        ``project_ids`` = 要并入一份报告的项目(决策 29 多项目合并); 默认每项目取其最新快照为本次、
        次新为上次、全部为历次趋势。``overrides``(item1) = ``{pid: {"current": id, "previous": id_or_"",
        "budget_version_id": id_or_""}}`` 让用户显式选「本次/上次对比」快照 + 「预算版本」。

        ``for_post_eval``(全量上云批): True 时, 若该项目选了 ``budget_version_id``, 用该预算版本的逐码
        预算**覆盖快照里定格的预算**(动态成本侧仍取所选快照)——成本后评估报告专用; 动态成本报告
        (for_post_eval=False)维持快照内定格预算。返回 ``render_*_report_html`` 的入参。"""
        import json
        import time as _time

        from costflow.db import CostSnapshotDAO
        from costflow.services.cost_report_data import _fmt_ts

        dao = CostSnapshotDAO(self._costflow_db)
        desc_by_l1 = self._v2_cost_code_l1_names()
        overrides = overrides or {}

        def _ts(r):
            try:
                return float(r["created_at"] or 0)
            except (TypeError, ValueError):
                return 0.0

        projects = []
        for pid in project_ids or []:
            rows = dao.list_snapshots("local", project_id=str(pid))
            if not rows:
                continue
            ov = overrides.get(str(pid)) or {}
            by_id = {str(r["id"]): r for r in rows}
            # item1: 用户显式选的本次/上次对比快照; 缺省退回 最新/次新。
            cur_row = by_id.get(str(ov.get("current") or "")) or max(rows, key=_ts)
            prev_row = by_id.get(str(ov.get("previous") or "")) if ov.get("previous") else None
            if not ov and prev_row is None:
                for r in rows:
                    if str(r["id"]) == str(cur_row["id"]):
                        continue
                    if _ts(r) < _ts(cur_row) and (prev_row is None or _ts(r) > _ts(prev_row)):
                        prev_row = r

            def _load(r):
                try:
                    from costflow.services.cost_snapshot import upgrade_snapshot_in_place

                    return upgrade_snapshot_in_place(
                        json.loads(r["snapshot_json"] or "{}")
                    )
                except (ValueError, TypeError):
                    return {}

            history = [
                {
                    "captured_at": r["created_at"],
                    "total_dynamic": r["total_dynamic"],
                    "total_budget": r["total_budget"],
                }
                for r in rows
            ]
            cur_snap = _load(cur_row)
            snapshot_meta = {
                "current_snapshot_id": str(cur_row["id"] or ""),
                "current_created_at": str(cur_row["created_at"] or ""),
                "budget_version_id": str(cur_row["budget_version_id"] or ""),
            }
            if for_post_eval:
                bvid = str(ov.get("budget_version_id") or "")
                if bvid:
                    cur_snap = self._v2_patch_snapshot_budget_for_version(str(pid), bvid, cur_snap)
                    snapshot_meta["budget_version_override_id"] = bvid
            if prev_row is not None:
                snapshot_meta["previous_snapshot_id"] = str(prev_row["id"] or "")
                snapshot_meta["previous_created_at"] = str(prev_row["created_at"] or "")
            projects.append(
                {
                    "snapshot": cur_snap,
                    "previous": _load(prev_row) if prev_row is not None else None,
                    "history": history,
                    "desc_by_l1": desc_by_l1,
                    "snapshot_meta": snapshot_meta,
                }
            )
        return {
            "title": (
                t("report.title.post_eval_plain")
                if for_post_eval
                else t("report.title.dynamic_plain")
            ),
            "generated_by": self._v2_current_author(),
            "generated_at": _fmt_ts(str(_time.time())),
            "projects": projects,
        }

    def _v2_patch_snapshot_budget_for_version(self, pid, version_id, snapshot):
        """用所选预算版本(subject 口径)的逐码预算覆盖快照预算(后评估专用), 动态侧不变。"""
        try:
            from costflow.services.cost_snapshot import patch_snapshot_budget
            from costflow.views.presenter import subject_amounts_by_code

            cost_codes = getattr(self, "_costflow_cost_codes", None)
            if cost_codes is None:
                return snapshot
            budgets_p = self._v2_load_project_budgets_by_code({pid}, version_override=version_id)
            # 空 flat → 只算预算侧(已发生/动态取快照, 不在此重算); 与科目视角预算口径一致(父子去重)。
            amounts = subject_amounts_by_code(
                [], cost_codes, {}, budgets_p, self._v2_load_budgets(), {}
            )
            budget_amounts = {
                code: {
                    "budget": a.get("budget"),
                    "has_budget": a.get("has_budget"),
                    "desc": a.get("desc"),
                    "fee_category": a.get("fee_category"),
                }
                for code, a in (amounts or {}).items()
            }
            from costflow.db import ProjectBudgetVersionDAO

            version = ProjectBudgetVersionDAO(self._costflow_db).get_version("local", pid, str(version_id))
            return patch_snapshot_budget(
                snapshot, budget_amounts,
                source_budget_total=version["budget_amount"] if version is not None else None,
            )
        except Exception as e:  # noqa: BLE001 — 失败退回快照定格预算
            print(f"_v2_patch_snapshot_budget_for_version warning: {e}")
            return snapshot

    def _v2_cloud_cost_report_records(self) -> list[dict]:
        """Return copies of the current verified cloud snapshot payloads."""
        payloads = self.__dict__.get("_v2_cloud_cost_report_payloads") or {}
        return [dict(value) for value in payloads.values() if isinstance(value, dict)]

    def _v2_render_cloud_cost_reports(self, snapshot_ids) -> bool:
        """Render reports from verified cloud payloads without reading a local DAO."""
        import json

        from costflow.services.cost_report_data import _fmt_ts
        from costflow.services.cost_report_html import (
            render_dynamic_report_html,
            render_post_eval_html,
        )

        rw = getattr(self, "_v2_cost_report_widget", None)
        records = self._v2_cloud_cost_report_records()
        by_id = {str(row.get("id") or ""): row for row in records}
        chosen = [by_id[str(value)] for value in snapshot_ids if str(value) in by_id]
        if rw is None or not chosen:
            return False

        def _timestamp(row):
            value = row.get("created_at")
            try:
                return (1, float(value or 0))
            except (TypeError, ValueError):
                return (0, str(value or ""))

        def _snapshot(row):
            from copy import deepcopy

            from costflow.services.cost_snapshot import upgrade_snapshot_in_place

            value = row.get("snapshot_json")
            if isinstance(value, dict):
                return upgrade_snapshot_in_place(deepcopy(value))
            if isinstance(value, str) and value.strip():
                try:
                    parsed = json.loads(value)
                except json.JSONDecodeError:
                    return {}
                return (
                    upgrade_snapshot_in_place(dict(parsed))
                    if isinstance(parsed, dict)
                    else {}
                )
            return {}

        projects = []
        names = []
        for row in chosen:
            project_id = str(row.get("project_id") or "")
            project_rows = [
                candidate
                for candidate in records
                if str(candidate.get("project_id") or "") == project_id
            ]
            project_rows.sort(key=_timestamp, reverse=True)
            current_ts = _timestamp(row)
            previous = next(
                (
                    candidate
                    for candidate in project_rows
                    if str(candidate.get("id") or "") != str(row.get("id") or "")
                    and _timestamp(candidate) < current_ts
                ),
                None,
            )
            name = str(row.get("project_name") or project_id)
            names.append(name)
            projects.append(
                {
                    "snapshot": _snapshot(row),
                    "previous": _snapshot(previous) if previous is not None else None,
                    "history": [
                        {
                            "captured_at": candidate.get("created_at"),
                            "total_dynamic": candidate.get("total_dynamic"),
                            "total_budget": candidate.get("total_budget"),
                        }
                        for candidate in project_rows
                    ],
                    "desc_by_l1": {},
                    "snapshot_meta": {
                        "current_snapshot_id": str(row.get("id") or ""),
                        "current_created_at": str(row.get("created_at") or ""),
                        "budget_version_id": str(row.get("budget_version_id") or ""),
                    },
                }
            )
        base = {
            "generated_by": str(self.__dict__.get("_v2_cloud_account_id") or ""),
            "generated_at": _fmt_ts(str(time.time())),
            "projects": projects,
        }
        dynamic = dict(base, title=self._v2_report_title(names, "dynamic"))
        post = dict(base, title=self._v2_report_title(names, "post_eval"))
        meta = {
            "report_id": ",".join(str(row.get("id") or "") for row in chosen),
            "snapshot_version": str(
                getattr(self.__dict__.get("_v2_cloud_snapshot"), "revision", "") or ""
            ),
        }
        language = current_language()
        rw.set_report_html(
            dynamic_html=render_dynamic_report_html(dynamic, language=language),
            post_html=render_post_eval_html(post, language=language),
            dynamic_meta=meta,
            post_meta=meta,
        )
        return True

    def _v2_show_cloud_cost_report_history(self) -> None:
        """Present the already verified cloud history; never merge local versions."""
        from PyQt6.QtWidgets import QDialogButtonBox, QLabel, QVBoxLayout

        rows = sorted(
            self._v2_cloud_cost_report_records(),
            key=lambda row: str(row.get("created_at") or ""),
            reverse=True,
        )
        if not rows:
            QMessageBox.information(self, _ui_t('ui.cloud_report.history.title'), _ui_t('ui.cloud_report.history.empty'))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(_ui_t('ui.cloud_report.history.title'))
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(_ui_t('ui.cloud_report.history.select'), dialog))
        listing = QListWidget(dialog)
        for row in rows:
            item = QListWidgetItem(
                f"{row.get('project_name') or row.get('project_id') or ''}  "
                f"{row.get('label') or row.get('created_at') or ''}"
            )
            item.setData(Qt.ItemDataRole.UserRole, str(row.get("id") or ""))
            listing.addItem(item)
        listing.setCurrentRow(0)
        layout.addWidget(listing)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Open | QDialogButtonBox.StandardButton.Cancel,
            parent=dialog,
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        listing.itemDoubleClicked.connect(lambda _item: dialog.accept())
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted and listing.currentItem() is not None:
            self._v2_render_cloud_cost_reports(
                [listing.currentItem().data(Qt.ItemDataRole.UserRole)]
            )

    def _v2_on_cost_report_delete_snapshot(self, snapshot_id):
        """右键删除某历次拍照(req#19): 确认 → 软删(不可变只软删, 决策3) → 刷新列表。"""
        if self._v2_cloud_cost_report_action_blocked("delete"):
            return
        from PyQt6.QtWidgets import QMessageBox

        if self._v2_cloud_authority_active():
            snapshot_id = str(snapshot_id or "")
            descriptor = (
                self.__dict__.get("_v2_cloud_cost_report_lifecycle") or {}
            ).get(snapshot_id)
            payload = (
                self.__dict__.get("_v2_cloud_cost_report_payloads") or {}
            ).get(snapshot_id)
            if not isinstance(descriptor, dict) or not isinstance(payload, dict):
                QMessageBox.warning(
                    self,
                    _ui_t('ui.cloud_report.title'),
                    _ui_t('ui.cloud_report.lifecycle_unavailable'),
                )
                return
            label = str(payload.get("label") or payload.get("created_at") or snapshot_id)
            answer = QMessageBox.question(
                self,
                t("dlg.report_delete_snapshot.title"),
                t("dlg.report_delete_snapshot.confirm").format(label=label),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer == QMessageBox.StandardButton.Yes:
                self._v2_submit_cloud_descriptor_action(descriptor, "delete", {})
            return

        rw = getattr(self, "_v2_cost_report_widget", None)
        db = getattr(self, "_costflow_db", None)
        if rw is None or db is None or not snapshot_id:
            return
        from costflow.db import CostSnapshotDAO

        dao = CostSnapshotDAO(db)
        row = dao.get_snapshot(str(snapshot_id))
        if row is None:
            return
        label = str(row["label"] or "") or t("dlg.report_delete_snapshot.fallback_label")
        ok = QMessageBox.question(
            self,
            t("dlg.report_delete_snapshot.title"),
            t("dlg.report_delete_snapshot.confirm").format(label=label),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ok != QMessageBox.StandardButton.Yes:
            return
        try:
            dao.soft_delete_snapshot("local", str(snapshot_id))
            self._v2_enqueue_sync(  # 全量上云: 删除(软删 tombstone)也同步
                "cost_snapshot", str(snapshot_id), {"org_id": "local", "id": str(snapshot_id)}
            )
        except Exception as e:  # noqa: BLE001
            print(f"_v2_on_cost_report_delete_snapshot warning: {e}")
        self._v2_load_cost_report_view()

    def _v2_on_cost_report_snapshot_selected(self, snapshot_id):
        """选中某历史快照 → 渲染该项目完整动态成本报告(D-M2d: 五节+嵌图+上期对比+历次趋势)。"""
        if self._v2_cloud_cost_report_action_blocked("open"):
            return
        if self._v2_cloud_authority_active():
            if not self._v2_render_cloud_cost_reports([snapshot_id]):
                QMessageBox.warning(
                    self,
                    _ui_t('ui.cloud_report.title'),
                    _ui_t('ui.cloud_report.snapshot_unavailable'),
                )
            return
        import json

        rw = getattr(self, "_v2_cost_report_widget", None)
        db = getattr(self, "_costflow_db", None)
        if rw is None or db is None or not snapshot_id:
            return
        from costflow.db import CostSnapshotDAO
        from costflow.services.cost_report_data import _fmt_ts
        from costflow.services.cost_report_html import (
            render_dynamic_report_html,
            render_post_eval_html,
        )

        dao = CostSnapshotDAO(db)
        row = dao.get_snapshot(str(snapshot_id))
        if row is None:
            return
        try:
            from costflow.services.cost_snapshot import upgrade_snapshot_in_place

            snap = upgrade_snapshot_in_place(
                json.loads(row["snapshot_json"] or "{}")
            )
        except (ValueError, TypeError):
            snap = {}
        pid = str(row["project_id"] or "")
        # 该项目历次快照 → 上期对比 + 历次趋势; 本次 = 选中的这条(非最新)。
        rows = dao.list_snapshots("local", project_id=pid)

        def _ts(r):
            try:
                return float(r["created_at"] or 0)
            except (TypeError, ValueError):
                return 0.0

        cur_ts = _ts(row)
        prev_row = None
        for r in rows:
            if str(r["id"]) == str(snapshot_id):
                continue
            if _ts(r) < cur_ts and (prev_row is None or _ts(r) > _ts(prev_row)):
                prev_row = r
        previous = None
        if prev_row is not None:
            try:
                previous = upgrade_snapshot_in_place(
                    json.loads(prev_row["snapshot_json"] or "{}")
                )
            except (ValueError, TypeError):
                previous = None
        history = [
            {
                "captured_at": r["created_at"],
                "total_dynamic": r["total_dynamic"],
                "total_budget": r["total_budget"],
            }
            for r in rows
        ]
        project_name = str(snap.get("project_name") or row["project_id"] or pid or "")
        report = {
            "generated_by": self._v2_current_author(),
            "generated_at": _fmt_ts(str(time.time())),
            "projects": [
                {
                    "snapshot": snap,
                    "previous": previous,
                    "history": history,
                    "desc_by_l1": self._v2_cost_code_l1_names(),
                }
            ],
        }
        dynamic_report = dict(report, title=self._v2_report_title([project_name], "dynamic"))
        post_report = dict(report, title=self._v2_report_title([project_name], "post_eval"))
        lang = current_language()
        rw.set_report_html(
            dynamic_html=render_dynamic_report_html(dynamic_report, language=lang),
            post_html=render_post_eval_html(post_report, language=lang),
            dynamic_meta={},
            post_meta={},
        )

    def _v2_on_cost_report_generate(self):
        """点「生成报告」: 弹多项目勾选窗(决策29) → 各取最新快照合并一份 → 渲染。大改造III D-M2e。"""
        if self._v2_cloud_cost_report_action_blocked("generate"):
            return
        from PyQt6.QtWidgets import QMessageBox

        if self._v2_cloud_authority_active():
            latest: dict[str, dict] = {}
            for row in self._v2_cloud_cost_report_records():
                project_id = str(row.get("project_id") or "")
                current = latest.get(project_id)
                if current is None or str(row.get("created_at") or "") > str(
                    current.get("created_at") or ""
                ):
                    latest[project_id] = row
            if not self._v2_render_cloud_cost_reports(
                [row.get("id") for row in latest.values()]
            ):
                QMessageBox.information(
                    self,
                    _ui_t('ui.cloud_report.title'),
                    _ui_t('ui.cloud_report.no_verified_snapshot'),
                )
            return
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import (
            QDialog,
            QDialogButtonBox,
            QLabel,
            QListWidget,
            QListWidgetItem,
            QMessageBox,
            QVBoxLayout,
        )

        from costflow.db import CostSnapshotDAO
        from costflow.services.business_api_read_models import business_api_read_models_enabled
        from costflow.services.cost_report_html import (
            render_dynamic_report_html,
            render_post_eval_html,
        )

        rw = getattr(self, "_v2_cost_report_widget", None)
        db = getattr(self, "_costflow_db", None)
        if rw is None or db is None:
            return
        # 有快照的项目(去重, 保持最新在前)。
        pids: list = []
        seen: set = set()
        for r in CostSnapshotDAO(db).list_snapshots("local"):
            pid = str(r["project_id"] or "")
            if pid and pid not in seen:
                seen.add(pid)
                pids.append(pid)
        if not pids:
            QMessageBox.information(
                self,
                t("dlg.report_generate.title"),
                t("dlg.report_generate.no_snapshots"),
            )
            return
        _areas, names = self._v2_metrics_areas_and_names()
        dlg = QDialog(self)
        dlg.setWindowTitle(t("dlg.report_generate.project_picker"))
        v = QVBoxLayout(dlg)
        v.addWidget(QLabel(t("dlg.report_generate.project_picker_intro")))
        lst = QListWidget(dlg)
        for pid in pids:
            it = QListWidgetItem(names.get(pid, pid))
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked)  # 默认全选
            it.setData(Qt.ItemDataRole.UserRole, pid)
            lst.addItem(it)
        v.addWidget(lst)
        bb = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, dlg
        )
        bb.button(QDialogButtonBox.StandardButton.Ok).setText(t("common.ok"))
        bb.button(QDialogButtonBox.StandardButton.Cancel).setText(t("common.cancel"))
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        v.addWidget(bb)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        chosen = [
            lst.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(lst.count())
            if lst.item(i).checkState() == Qt.CheckState.Checked
        ]
        if not chosen:
            return
        # item1: 选完项目后, 让用户挑「本次/上次对比」动态快照版本(不强制用最新)。取消=不生成。
        overrides = self._v2_pick_report_versions(chosen, names)
        if overrides is None:
            return
        try:
            lang = current_language()
            report = self._v2_build_cost_report(chosen, overrides=overrides)
            chosen_names = [names.get(p, p) for p in chosen]
            dyn_title = self._v2_report_title(chosen_names, "dynamic")
            report["title"] = dyn_title  # 封面 H1 = XX项目X年X月第X周动态成本报告
            # 后评估: 预算按所选「预算版本」现算(独立于快照定格的预算); 动态成本报告维持定格预算。
            post_report = self._v2_build_cost_report(
                chosen, overrides=overrides, for_post_eval=True
            )
            post_report["title"] = self._v2_report_title(chosen_names, "post_eval")
            dynamic_snapshot_result = None
            post_snapshot_result = None
            try:
                from costflow.services.business_api_reports import (
                    push_report_snapshot_to_business_api,
                )

                dynamic_snapshot_result = push_report_snapshot_to_business_api(
                    db,
                    getattr(self, "_costflow_cloud", None),
                    report_type="dynamic",
                    title=dyn_title,
                    report=report,
                    project_ids=chosen,
                )
                post_snapshot_result = push_report_snapshot_to_business_api(
                    db,
                    getattr(self, "_costflow_cloud", None),
                    report_type="post_eval",
                    title=post_report["title"],
                    report=post_report,
                    project_ids=chosen,
                )
            except Exception as e:  # noqa: BLE001
                print(f"_v2_on_cost_report_generate business_api warning: {e}")
            dynamic_report_payload = (
                dynamic_snapshot_result.payload if dynamic_snapshot_result is not None else report
            )
            post_report_payload = (
                post_snapshot_result.payload if post_snapshot_result is not None else post_report
            )
            dynamic_html = render_dynamic_report_html(dynamic_report_payload, language=lang)
            post_html = render_post_eval_html(post_report_payload, language=lang)
            dynamic_meta = dict(dynamic_report_payload.get("report_snapshot_meta") or {})
            post_meta = dict(post_report_payload.get("report_snapshot_meta") or {})
            rw.set_report_html(
                dynamic_html=dynamic_html,
                post_html=post_html,
                dynamic_meta=dynamic_meta,
                post_meta=post_meta,
            )
            # 反馈6: 历次报告自动缓存 + 上传云端(cloud_report_versions 即同步表): 标题/时间/版本/编制人。
            self._v2_persist_report_versions(
                chosen,
                dyn_title,
                self._v2_report_title(chosen_names, "post_eval"),
                dynamic_html,
                post_html,
                dynamic_snapshot_result=dynamic_snapshot_result,
                post_snapshot_result=post_snapshot_result,
            )
            if business_api_read_models_enabled(db) and (
                dynamic_snapshot_result is None or post_snapshot_result is None
            ):

                QMessageBox.warning(
                    self,
                    t("dlg.report_generate.title"),
                    _ui_t("ui.chrome.a_cloud_preview_was_generated_but_the_authoritative_cloud_report_snapshot_did_not_complete_this_run_will_not_enter_report_history_and_final_report_export_remains_disabled"),
                )
            else:
                QMessageBox.information(
                    self,
                    t("dlg.report_generate.title"),
                    t("dlg.report_generate.done"),
                )
        except Exception as e:  # noqa: BLE001 — 生成失败不应崩界面
            print(f"_v2_on_cost_report_generate warning: {e}")
            QMessageBox.warning(
                self,
                t("dlg.report_generate.failed_title"),
                _ui_error_message('dlg.report_generate.failed', e, context='grid_controller._v2_on_cost_report_generate'),
            )

    def _v2_pick_report_versions(self, project_ids, names):
        """item1: 弹「分析版本选择」窗, 每项目挑 本次/上次对比 动态快照。

        返回 ``{pid: {"current": id, "previous": id_or_""}}``; 用户取消返回 ``None``(不生成报告)。
        某项目只有 1 张快照也照常出窗(本次=它, 上次对比=无)。"""
        from PyQt6.QtWidgets import QDialog

        from costflow.db import CostSnapshotDAO, ProjectBudgetVersionDAO
        from costflow.views.cost_report_widget import _fmt_amount, _fmt_ts
        from costflow.views.report_version_dialog import ReportVersionDialog

        db = getattr(self, "_costflow_db", None)
        if db is None:
            return {}
        dao = CostSnapshotDAO(db)
        bdao = ProjectBudgetVersionDAO(db)

        def _ts(r):
            try:
                return float(r["created_at"] or 0)
            except (TypeError, ValueError):
                return 0.0

        projects = []
        for pid in project_ids or []:
            rows = sorted(dao.list_snapshots("local", project_id=str(pid)), key=_ts, reverse=True)
            snaps = []
            for r in rows:
                head = str(r["label"] or "").strip() or _fmt_ts(r["created_at"])
                label = t("dlg.report_version.snapshot_option").format(
                    head=head,
                    time=_fmt_ts(r["created_at"]),
                    amount=_fmt_amount(r["total_dynamic"]),
                    author=str(r["author"] or ""),
                )
                snaps.append({"id": str(r["id"]), "label": label})
            # 预算版本(最新在前; 默认=最新)。owner: 后评估可独立选预算版本。
            bvers = []
            for bv in bdao.history_for_project("local", str(pid)):
                tag = (
                    t("dlg.report_version.budget_current_tag") if int(bv["is_current"] or 0) else ""
                )
                blabel = t("dlg.report_version.budget_option").format(
                    time=_fmt_ts(bv["imported_at"]),
                    amount=_fmt_amount(bv["budget_amount"]),
                    author=str(bv["imported_by"] or ""),
                    tag=tag,
                )
                bvers.append({"id": str(bv["version_id"]), "label": blabel})
            projects.append(
                {
                    "pid": str(pid),
                    "name": names.get(pid, pid),
                    "snapshots": snaps,
                    "budget_versions": bvers,
                }
            )
        dlg = ReportVersionDialog(projects, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        return dlg.selections()

    def _v2_report_title(self, names: list, report_type: str) -> str:
        """报告标题(反馈6): 单项目=「XX项目 X年X月第X周动态成本报告 / XX项目成本后评估报告」;
        多项目=「多项目（N个）…」。周次取生成时的 ISO 周。"""
        from datetime import datetime

        now = datetime.now()
        wk = now.isocalendar()[1]
        proj = (
            names[0]
            if len(names) == 1
            else t("report.title.multi_projects").format(count=len(names))
        )
        if report_type == "post_eval":
            return t("report.title.post_eval").format(project=proj)
        return t("report.title.dynamic").format(
            project=proj,
            year=now.year,
            month=now.month,
            week=wk,
        )

    def _v2_persist_report_versions(
        self,
        project_ids,
        dyn_title,
        post_title,
        dynamic_html,
        post_html,
        *,
        dynamic_snapshot_result=None,
        post_snapshot_result=None,
    ) -> None:
        """把刚生成的 动态/后评估 报告各存一条版本(缓存+云端同步表)。反馈6。"""
        try:
            from costflow.db import ReportVersionDAO
            from costflow.services.business_api_read_models import business_api_read_models_enabled
            from costflow.services.business_api_reports import report_snapshot_extra

            db = getattr(self, "_costflow_db", None)
            if db is None:
                return
            dao = ReportVersionDAO(db)
            author = self._v2_current_author()
            scope = "multi" if len(project_ids) > 1 else "project"
            key = ",".join(str(p) for p in project_ids)
            require_formal_snapshot = business_api_read_models_enabled(db)
            dynamic_extra = {"project_ids": [str(p) for p in project_ids]}
            dynamic_extra.update(report_snapshot_extra(dynamic_snapshot_result))
            post_extra = {"project_ids": [str(p) for p in project_ids]}
            post_extra.update(report_snapshot_extra(post_snapshot_result))
            rid_dyn = None
            if not require_formal_snapshot or dynamic_snapshot_result is not None:
                rid_dyn = dao.create_version(
                    "local",
                    report_type="dynamic",
                    title=dyn_title,
                    html=dynamic_html,
                    generated_by=author,
                    scope_type=scope,
                    scope_key=key,
                    extra=dynamic_extra,
                )
            rid_post = None
            if not require_formal_snapshot or post_snapshot_result is not None:
                rid_post = dao.create_version(
                    "local",
                    report_type="post_eval",
                    title=post_title,
                    html=post_html,
                    generated_by=author,
                    scope_type=scope,
                    scope_key=key,
                    extra=post_extra,
                )
            for rid in (rid_dyn, rid_post):  # 全量上云: 报告整份(HTML)同步, 可别机回看
                if rid:
                    self._v2_enqueue_sync(
                        "report_version", str(rid), {"org_id": "local", "id": str(rid)}
                    )
        except Exception as e:  # noqa: BLE001 — 缓存失败不影响报告展示
            print(f"_v2_persist_report_versions warning: {e}")

    def _v2_on_cost_report_export(self, fmt):
        """导出当前报告: fmt="pdf"→QTextDocument PDF; "word"→HTML兼容Word(.doc)。大改造III D-M3。"""
        if self._v2_cloud_cost_report_action_blocked("export"):
            return
        from PyQt6.QtWidgets import QFileDialog, QMessageBox

        from costflow.services.business_api_read_models import business_api_read_models_enabled
        from costflow.services.report_export import export_pdf, export_word_doc

        rw = getattr(self, "_v2_cost_report_widget", None)
        db = getattr(self, "_costflow_db", None)
        cloud_mode = self._v2_cloud_authority_active()
        if rw is None or (not cloud_mode and db is None):
            return
        html = rw.current_report_html()
        if not html:
            QMessageBox.information(
                self,
                t("dlg.report_export.title"),
                t("dlg.report_export.no_report"),
            )
            return
        if not cloud_mode and business_api_read_models_enabled(db):
            report_meta = dict(rw.current_report_snapshot_meta() or {})
            if (
                not str(report_meta.get("report_id") or "").strip()
                or not str(report_meta.get("snapshot_version") or "").strip()
            ):
                QMessageBox.warning(
                    self,
                    _ui_t("ui.controller.grid_controller.v2_on_cost_report_export.title"),
                    _ui_t("ui.controller.grid_controller.v2_on_cost_report_export.message"),
                )
                return
        if fmt == "word":
            path, _ = QFileDialog.getSaveFileName(
                self,
                t("dlg.report_export.word_title"),
                t("dlg.report_export.word_name"),
                t("dlg.report_export.word_filter"),
            )
            report_title = (
                t("report.title.post_eval_plain")
                if rw._tabs.currentWidget() is rw._report_post
                else t("report.title.dynamic_plain")
            )
            ok = bool(path) and export_word_doc(
                html,
                path,
                document_title=report_title,
                language=current_language(),
            )
        else:
            path, _ = QFileDialog.getSaveFileName(
                self,
                t("dlg.report_export.pdf_title"),
                t("dlg.report_export.pdf_name"),
                t("dlg.report_export.pdf_filter"),
            )
            ok = bool(path) and export_pdf(html, path)
        if not path:
            return
        if ok:
            QMessageBox.information(
                self,
                t("dlg.report_export.success_title"),
                t("dlg.report_export.success").format(path=path),
            )
        else:
            QMessageBox.warning(
                self,
                t("dlg.report_export.failed_title"),
                t("dlg.report_export.failed"),
            )

    def _v2_on_cost_report_history(self):
        """点「历次报告」: 列已缓存/上传云端的报告版本(标题/类型/时间/编制人), 双击回看。反馈6。"""
        if self._v2_cloud_cost_report_action_blocked("history"):
            return
        if self._v2_cloud_authority_active():
            self._v2_show_cloud_cost_report_history()
            return
        import json
        from datetime import datetime

        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import (
            QDialog,
            QLabel,
            QListWidget,
            QListWidgetItem,
            QMessageBox,
            QVBoxLayout,
        )

        from costflow.db import ReportVersionDAO
        from costflow.services.business_api_read_models import business_api_read_models_enabled

        rw = getattr(self, "_v2_cost_report_widget", None)
        db = getattr(self, "_costflow_db", None)
        if rw is None or db is None:
            return
        rows = ReportVersionDAO(db).list_versions(self.__dict__.get("_v2_cloud_org_id") or "local")
        require_formal_snapshot = business_api_read_models_enabled(db)
        entries = []
        history = None
        try:
            from costflow.services.business_api_reports import (
                load_report_snapshot_history_from_business_api,
            )

            history = load_report_snapshot_history_from_business_api(
                db,
                getattr(self, "_costflow_cloud", None),
                runtime=self._v2_cloud_runtime_instance(),
                limit=100,
            )
            if history is not None:
                for item in history.items:
                    entries.append(
                        {
                            "report_type": item.report_type,
                            "title": item.title,
                            "generated_at": item.generated_at,
                            "generated_by": item.generated_by,
                            "html": "",
                            "report_id": item.report_id,
                            "report_meta": {
                                "report_id": item.report_id,
                                "report_type": item.report_type,
                                "title": item.title,
                                "snapshot_version": item.snapshot_version,
                                "generated_at": item.generated_at,
                                "generated_by": item.generated_by,
                                "scope_type": item.scope_type,
                                "scope_key": item.scope_key,
                                "project_ids": list(item.project_ids),
                                "source_snapshot_versions": dict(item.source_snapshot_versions),
                            },
                        }
                    )
        except Exception as e:  # noqa: BLE001
            print(f"_v2_on_cost_report_history business_api list warning: {e}")
        if not entries or getattr(history, "from_installed_edition", False):
            known = {entry["report_id"] for entry in entries}
            saved = []
            for r in rows:
                try:
                    payload = json.loads(r["raw_json"] or "{}")
                except (ValueError, TypeError):
                    payload = {}
                business_snapshot = dict(payload.get("business_report_snapshot") or {})
                report_id = str(business_snapshot.get("report_id") or "").strip()
                if report_id in known or f"archived-version:{r['id']}" in known:
                    continue
                if (
                    require_formal_snapshot
                    and not str(business_snapshot.get("report_id") or "").strip()
                ):
                    continue
                saved.append(
                    {
                        "report_type": str(r["report_type"] or ""),
                        "title": str(payload.get("title") or "（无标题）"),
                        "generated_at": r["generated_at"],
                        "generated_by": str(r["generated_by"] or ""),
                        "html": str(payload.get("html") or ""),
                        "report_id": str(business_snapshot.get("report_id") or ""),
                        "report_meta": business_snapshot,
                    }
                )
                if report_id:
                    known.add(report_id)
            entries = saved + entries
        if not entries:
            QMessageBox.information(
                self,
                t("dlg.report_history.title"),
                t("dlg.report_history.none"),
            )
            return

        def _fmt(ts):
            try:
                return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M")
            except (TypeError, ValueError, OSError):
                return str(ts or "")

        type_label = {
            "dynamic": t("dlg.report_history.type.dynamic"),
            "post_eval": t("dlg.report_history.type.post_eval"),
        }
        dlg = QDialog(self)
        dlg.setWindowTitle(t("dlg.report_history.dialog_title"))
        dlg.resize(580, 480)
        v = QVBoxLayout(dlg)
        v.addWidget(QLabel(t("dlg.report_history.intro")))
        lst = QListWidget(dlg)
        for entry in entries:
            rtype = entry["report_type"]
            line = (
                f"{entry['title'] or t('dlg.report_history.untitled')}\n"
                f"{type_label.get(rtype, rtype)} · {_fmt(entry['generated_at'])} · {entry['generated_by'] or ''}"
            )
            it = QListWidgetItem(line)
            it.setData(
                Qt.ItemDataRole.UserRole,
                (
                    rtype,
                    entry["html"],
                    entry["report_id"],
                    dict(entry.get("report_meta") or {}),
                ),
            )
            lst.addItem(it)

        def _open(item):
            rtype, html, report_id, report_meta = item.data(Qt.ItemDataRole.UserRole)
            if report_id:
                try:
                    from costflow.services.business_api_reports import (
                        load_report_snapshot_from_business_api,
                    )
                    from costflow.services.cost_report_html import (
                        render_dynamic_report_html,
                        render_post_eval_html,
                    )

                    snapshot = load_report_snapshot_from_business_api(
                        db,
                        getattr(self, "_costflow_cloud", None),
                        runtime=self._v2_cloud_runtime_instance(),
                        report_id=report_id,
                    )
                    if snapshot is not None:
                        report_payload = snapshot.payload
                        report_meta = dict(
                            report_payload.get("report_snapshot_meta") or report_meta or {}
                        )
                        html = report_payload["archived_html"] if "archived_html" in report_payload else (
                            render_post_eval_html(report_payload)
                            if rtype == "post_eval"
                            else render_dynamic_report_html(report_payload)
                        )
                except Exception as e:  # noqa: BLE001
                    print(f"_v2_on_cost_report_history business_api warning: {e}")
            if html:
                rw.show_report_version(rtype, html, meta=report_meta)
                dlg.accept()
            else:
                QMessageBox.information(dlg, t("dlg.report_history.title"), t("dlg.report_history.missing_body"))

        lst.itemDoubleClicked.connect(_open)
        v.addWidget(lst)
        dlg.exec()

    def _v2_grid_content_fp(self) -> str:
        """Cheap split/read-model fingerprint used to invalidate grid caches."""
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return ""
        try:
            row = db.fetchone(
                "SELECT "
                "(SELECT COUNT(*) FROM split_rows) AS sn, "
                "(SELECT COALESCE(MAX(updated_at),0) FROM split_rows) AS sm"
            )
            if row is None:
                return ""
            return f"cloud:{row['sn']}:{row['sm']}"
        except Exception:
            return ""

    def _v2_cost_code_overrides_fp(self) -> str:
        """当前单项目科目码覆盖指纹，防止待发生/已发生/备注改动后复用旧科目行。"""
        self._v2_assert_local_analysis_authority_allowed(
            "read local cost-code override fingerprint"
        )
        db = getattr(self, "_costflow_db", None)
        if db is None:
            return ""
        try:
            project_id = self._v2_active_scope_single_project_id()
        except Exception:
            project_id = None
        if not project_id:
            return ""
        try:
            row = db.fetchone(
                """
                SELECT COUNT(*) AS n,
                       COALESCE(MAX(updated_at), 0) AS m,
                       COALESCE(SUM(revision), 0) AS r
                FROM cloud_cost_code_overrides
                WHERE org_id='local' AND project_id=?
                """,
                (str(project_id),),
            )
            if row is None:
                return f"{project_id}:0:0:0"
            return f"{project_id}:{row['n']}:{row['m']}:{row['r']}"
        except Exception:
            return str(project_id)

    def _v2_grid_cache_signature(self, records, hide_split_ids):
        """C1 每视角 base-rows 缓存的命中签名 —— 含**一切影响 base rows 的输入**, over-key 求安全:
        签名一致 = 数据/范围/视角态确实全没变 → 复用 base rows 必正确; 任一不同 → 重建。

        铁律(owner 正确>快): 宁可多重建, 绝不命中陈旧。``hide_split_ids`` 用 frozenset **精确**比对
        (不哈希, 杜绝碰撞导致的陈旧命中); records 用 行数+id和 指纹(与现成本汇总缓存同口径)。"""
        recs = list(records or [])
        hide = hide_split_ids or set()
        return (
            int(getattr(self, "_v2_db_generation", 0)),  # 数据改动(已补齐 6 处漏 bump)
            self._v2_grid_content_fp(),  # 双保险: flow+split 内容指纹
            self._v2_cost_code_overrides_fp(),  # 科目码级覆盖变化必须重建行
            len(recs),
            sum(int(getattr(r, "record_id", 0) or 0) for r in recs),  # 范围/筛选后的记录集
            frozenset(str(x) for x in hide),  # 项目级隐藏叶子(精确比对)
            bool(getattr(self, "_v2_flow_group_by_cost_code", False)),  # 流程视角分组态
            str(getattr(self, "_v2_metric_mode", "unit_price")),
            int(getattr(self, "_v2_project_alias_version", 0)),  # 别名→项目名
            True,  # 主流程视角永久只展示拆分叶行。
            repr(getattr(self, "_nav_scope", None)),  # 导航级联范围
        )

    def _v2_uses_cloud_flow_projection(self) -> bool:
        return (
            getattr(getattr(self, "_v2_view_mode", None), "value", "") == "flow"
            and str(getattr(self, "_business_api_flow_projection_state", "") or "")
            != "idle"
        )

    def _v2_cloud_flow_projection_rows(self):
        from costflow import ui_colors
        from costflow.schema import record_id_for_key
        from costflow.services.runtime_presentation import raw_flow_cost_code
        from costflow.views.grid import GridRow
        from costflow.views.presenter import _cost_code_display

        result = getattr(self, "_business_api_flow_projection_result", None)
        state = str(getattr(self, "_business_api_flow_projection_state", "") or "")
        if result is None or state == "api_cache_stale":
            return []
        rows = []
        for detail in result.detail_rows:
            record_key = str(detail.get("record_key") or "")
            source_key = str(detail.get("source_key") or "")
            project_id = str(detail.get("project_id") or detail.get("recognized_project_id") or "")
            recognized_cost_code = str(
                detail.get("recognized_cost_code") or detail.get("cost_code") or ""
            ).strip()
            flow_cost_code = raw_flow_cost_code(detail)
            cost_codes = getattr(self, "_costflow_cost_codes", None)

            def _display(
                code: str,
                description_key: str,
                *,
                cost_codes=cost_codes,
                detail=detail,
            ) -> tuple[str, bool]:
                entry = cost_codes.get(code) if cost_codes is not None else None
                if cost_codes is not None:
                    description = (
                        str(getattr(entry, "description", "") or "")
                        if entry is not None
                        else ""
                    )
                else:
                    description = str(detail.get(description_key) or "")
                return _cost_code_display(code, description)

            recognized_display, recognized_matched = _display(
                recognized_cost_code,
                "recognized_cost_code_description",
            )
            amount = detail.get("amount", detail.get("split_amount"))
            try:
                amount_text = f"{float(amount or 0):.2f}"
            except (TypeError, ValueError):
                amount_text = str(amount or "")
            cells = {
                "recognized_cost_code": recognized_display,
                "sw_cost_code": flow_cost_code,
                "split_amount": amount_text,
                "flow_amount": amount_text,
                "recognized_project_name": project_id,
                "project_name": project_id,
                "flow_type": source_key,
                "request_no": record_key,
                "flow_detail": f"{source_key} / {record_key}".strip(" /"),
                "split_row_type": "Cloud projection",
            }
            row = GridRow(
                row_id=f"flow-projection-{source_key}-{record_key}",
                record_id=record_id_for_key(record_key),
                level=0,
                cells=cells,
                raw_cells={
                    **detail,
                    "record_key": record_key,
                    "recognized_cost_code": recognized_cost_code,
                    "sw_cost_code": flow_cost_code,
                },
            )
            if recognized_cost_code and not recognized_matched:
                row.cell_backgrounds["recognized_cost_code"] = (
                    ui_colors.RECOGNITION_UNMATCHED
                )
            row.readonly_override.update(cells)
            rows.append(row)
        return rows

    def _v2_refresh_cloud_flow_projection_grid(self) -> None:
        rows = self._v2_cloud_flow_projection_rows()
        self._v2_base_grid_rows = list(rows)
        rows = self._v2_apply_header_filters_to_rows(rows)
        mode_key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        frozen_count = int(
            (getattr(self, "_v2_frozen_count_by_mode", {}) or {}).get(mode_key, 0) or 0
        )
        stack = getattr(self, "_v2_center_stack", None)
        if stack is not None:
            stack.setCurrentWidget(self._v2_dyn_grid)
        self._v2_dyn_grid.apply_state(
            rows=rows,
            footer=None,
            mode=self._v2_view_mode,
            hidden_keys=self._v2_hidden_keys,
            frozen_count=frozen_count,
            collapsed_groups=self._v2_collapsed_groups_for_mode(),
        )
        self._v2_update_freeze_status(self._v2_dyn_grid.frozen_count())
        self._v2_update_header_markers()
        if hasattr(self, "lbl_table_hint"):
            state = str(getattr(self, "_business_api_flow_projection_state", ""))
            if state == "loading":
                self.lbl_table_hint.setText(t("status.cloud.flow_loading"))
            elif state == "api_unavailable":
                self.lbl_table_hint.setText(t("status.cloud.flow_unavailable"))
            else:
                self.lbl_table_hint.setText(
                    t("status.cloud.flow_readonly").format(count=len(rows))
                )
            self.lbl_table_hint.setStyleSheet("color: #174ea6; font-weight: bold;")

    def _v2_uses_cloud_analysis_projection(self) -> bool:
        return (
            self._v2_analysis_projection_view_key() != ""
            and str(getattr(self, "_business_api_analysis_projection_state", "") or "")
            != "idle"
        )

    def _v2_cloud_analysis_projection_rows(self):
        from costflow.views.grid import GridRow
        from costflow.views.scoped_workbench_dialog import _aliases_for_mode

        result = getattr(self, "_business_api_analysis_projection_result", None)
        state = str(
            getattr(self, "_business_api_analysis_projection_state", "") or ""
        )
        if result is None or state == "api_cache_stale":
            return []
        mode = self._v2_view_mode
        view_key = str(getattr(result, "view_key", "") or "")
        rows = []
        for nested in result.rows:
            values = dict(nested.get("values") or {})
            presentation_keys = {
                "row_kind",
                "parent_row_key",
                "cost_code_level",
                "is_group",
                "merge_group",
                "subject_contract_commitment",
                "footer_own",
            }
            cells = {
                key: "" if value is None else str(value)
                for key, value in values.items()
                if key not in presentation_keys
            }
            aliases, unmatched_cost_code_keys = _aliases_for_mode(
                values,
                mode,
            )
            cells.update(aliases)
            row_key = str(nested.get("row_key") or "")
            is_group = bool(values.get("is_group"))
            row = GridRow(
                row_id=f"analysis-{view_key}-{row_key}",
                record_id=(
                    int(values.get("record_id") or -1)
                    if view_key == "cost_code"
                    and str(values.get("row_kind") or "") == "detail"
                    else -1
                ),
                level=0 if is_group else 1,
                is_group=is_group,
                merge_group=str(values.get("merge_group") or "") or None,
                cost_code_level=int(values.get("cost_code_level") or 0),
                cells=cells,
                raw_cells={
                    **values,
                    "row_key": row_key,
                    "section": str(nested.get("section") or ""),
                    "group_key": str(nested.get("group_key") or ""),
                    "analysis_projection_view_key": view_key,
                    "analysis_projection_source": str(result.source or ""),
                    "__footer_own": dict(values.get("footer_own") or {}),
                },
            )
            if view_key == "cost_code" and row.merge_group:
                row.shared_columns.update(
                    {
                        "cc_code",
                        "cc_desc",
                        "cc_desc_zh",
                        "subject_dynamic_cost",
                        "subject_incurred_dynamic_cost",
                        "subject_unincurred_dynamic_cost",
                        "subject_budget_overrun",
                        "subject_budget_surplus",
                        "subject_contract_names",
                        "subject_contract_amount",
                    }
                )
            if unmatched_cost_code_keys:
                from costflow import ui_colors

                for key in unmatched_cost_code_keys:
                    row.cell_backgrounds[key] = ui_colors.RECOGNITION_UNMATCHED
            row.readonly_override.update(cells)
            rows.append(row)
        return rows

    def _v2_refresh_cloud_analysis_projection_grid(self) -> None:
        rows = self._v2_cloud_analysis_projection_rows()
        self._v2_base_grid_rows = list(rows)
        rows = self._v2_apply_header_filters_to_rows(rows)
        mode_key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        frozen_count = int(
            (getattr(self, "_v2_frozen_count_by_mode", {}) or {}).get(mode_key, 0) or 0
        )
        stack = getattr(self, "_v2_center_stack", None)
        if stack is not None:
            stack.setCurrentWidget(self._v2_dyn_grid)
        self._v2_dyn_grid.apply_state(
            rows=rows,
            footer=None,
            mode=self._v2_view_mode,
            hidden_keys=self._v2_hidden_keys,
            frozen_count=frozen_count,
            collapsed_groups=self._v2_collapsed_groups_for_mode(),
        )
        self._v2_update_freeze_status(self._v2_dyn_grid.frozen_count())
        self._v2_update_header_markers()
        hint = getattr(self, "lbl_table_hint", None)
        if hint is None:
            return
        state = str(getattr(self, "_business_api_analysis_projection_state", "") or "")
        if state == "loading":
            text = t("status.cloud.analysis_loading")
            color = "#b06000"
        elif state == "api_unavailable":
            text = t("status.cloud.analysis_unavailable")
            color = "#b3261e"
        elif state == "api_cache_stale":
            text = t("status.cloud.analysis_stale")
            color = "#b3261e"
        elif state == "api_cache":
            text = t("status.cloud.analysis_cache").format(count=len(rows))
            color = "#174ea6"
        else:
            text = t("status.cloud.analysis_live").format(count=len(rows))
            color = "#174ea6"
        hint.setText(text)
        hint.setStyleSheet(f"color: {color}; font-weight: bold;")

    def _v2_refresh_grid(self, records=None):
        """Rebuild GridRow payloads via presenter and push to the new Grid."""
        if self._v2_dyn_grid is None:
            return
        # 2.2.2 cloud authority boundary: once the session-ready runtime is
        # attached, all fourteen view entries load a validated server snapshot.
        # The legacy presenter/DAO branches below are unreachable in that mode.
        if (
            hasattr(self, "_v2_cloud_authority_active")
            and self._v2_cloud_authority_active()
        ):
            if records is not None:
                repaint = getattr(self, "_v2_apply_current_cloud_rows_locally", None)
                record_ids = set()
                for record in records or ():
                    raw_id = (
                        record.get("record_id", -1)
                        if isinstance(record, dict)
                        else getattr(record, "record_id", -1)
                    )
                    try:
                        record_ids.add(int(raw_id))
                    except (TypeError, ValueError):
                        continue
                if callable(repaint) and repaint(record_ids=record_ids):
                    return
            self._v2_request_authoritative_view(self._v2_view_mode)
            return
        # Phase6: 指标卡条默认隐藏, 仅成本汇总在下方生成路径里重新显示。
        _strip = getattr(self, "_v2_metric_strip", None)
        if _strip is not None:
            _strip.setVisible(False)
        if self._v2_uses_cloud_analysis_projection():
            self._v2_refresh_cloud_analysis_projection_grid()
            return
        if (
            getattr(getattr(self, "_v2_view_mode", None), "value", "") == "flow"
            and str(getattr(self, "_business_api_flow_projection_state", "")) == "idle"
            and str(getattr(self, "excel_path", "") or "").startswith("business-api://")
            and hasattr(self, "_load_business_api_flow_projection_snapshot")
        ):
            self._load_business_api_flow_projection_snapshot()
        if self._v2_uses_cloud_flow_projection():
            self._v2_refresh_cloud_flow_projection_grid()
            return

        # 项目预算视角用独立工作簿 widget(QStackedWidget 切页), 不走单 Grid。
        stack = getattr(self, "_v2_center_stack", None)
        if stack is not None:
            try:
                from costflow.views.grid_columns import ViewMode as _VMBudget

                is_budget = self._v2_view_mode == _VMBudget.PROJECT_BUDGET
            except Exception:
                is_budget = False
            wb = getattr(self, "_v2_budget_workbook", None)
            if is_budget and wb is not None:
                # Phase5b: 项目预算按动态成本级联范围只显范围内项目标签(全局=全部)。
                if hasattr(wb, "set_project_scope"):
                    nav_scope = getattr(self, "_nav_scope", None)
                    scope_pids = (
                        self._nav_resolve_project_ids(nav_scope)
                        if nav_scope is not None and hasattr(self, "_nav_resolve_project_ids")
                        else None
                    )
                    # Scope is tri-state: ``None`` is an explicit organization
                    # view, while an empty set is a verified empty project
                    # range.  Never widen that empty range back to all budgets.
                    wb.set_project_scope(scope_pids)
                stack.setCurrentWidget(wb)
                try:
                    wb.reload()
                except Exception as e:
                    print(f"budget workbook reload warning: {e}")
                if hasattr(self, "_v2_wire_widget_tables"):
                    self._v2_wire_widget_tables(wb)  # 选区合计接入(560 后续)
                if hasattr(self, "lbl_table_hint"):
                    self.lbl_table_hint.setText(_ui_t("ui.chrome.project_budget_workbook"))
                    self.lbl_table_hint.setStyleSheet("color: #107c41; font-weight: bold;")
                return
            # 付款视角(大改造III C): 复合控件(汇总+各项目子标签, 表+图), 同样走栈页。
            try:
                from costflow.views.grid_columns import ViewMode as _VMPay

                is_payment = self._v2_view_mode == _VMPay.PAYMENT
            except Exception:
                is_payment = False
            pv = getattr(self, "_v2_payment_widget", None) if is_payment else None
            if pv is not None:
                stack.setCurrentWidget(pv)
                try:
                    self._v2_load_payment_view(records)
                except Exception as e:
                    print(f"payment view load warning: {e}")
                if hasattr(self, "_v2_wire_widget_tables"):
                    self._v2_wire_widget_tables(pv)  # 选区合计接入(560 后续)
                if hasattr(self, "lbl_table_hint"):
                    self.lbl_table_hint.setText(_ui_t("view.payment"))
                    self.lbl_table_hint.setStyleSheet("color: #107c41; font-weight: bold;")
                return
            # 指标分析(大改造III C2): 建面/基准/合同三子标签复合控件, 走栈页。
            try:
                from costflow.views.grid_columns import ViewMode as _VMMetrics

                is_metrics = self._v2_view_mode == _VMMetrics.METRICS
            except Exception:
                is_metrics = False
            mw = getattr(self, "_v2_metrics_widget", None) if is_metrics else None
            if mw is not None:
                stack.setCurrentWidget(mw)
                try:
                    self._v2_load_metrics_view(records)
                except Exception as e:
                    print(f"metrics view load warning: {e}")
                if hasattr(self, "_v2_wire_widget_tables"):
                    self._v2_wire_widget_tables(mw)  # 选区合计接入(560 后续)
                if hasattr(self, "lbl_table_hint"):
                    self.lbl_table_hint.setText(_ui_t("grid.group.analysis_band"))
                    self.lbl_table_hint.setStyleSheet("color: #107c41; font-weight: bold;")
                return
            # 成本报告(大改造III D): 拍照对比 + 后评估复合控件, 走栈页。
            try:
                from costflow.views.grid_columns import ViewMode as _VMReport

                is_report = self._v2_view_mode == _VMReport.COST_REPORT
            except Exception:
                is_report = False
            rw = getattr(self, "_v2_cost_report_widget", None) if is_report else None
            if rw is not None:
                stack.setCurrentWidget(rw)
                try:
                    self._v2_load_cost_report_view()
                except Exception as e:
                    print(f"cost report view load warning: {e}")
                if hasattr(self, "lbl_table_hint"):
                    self.lbl_table_hint.setText(_ui_t("dlg.dead_queue.entity.report_version"))
                    self.lbl_table_hint.setStyleSheet("color: #107c41; font-weight: bold;")
                return
            stack.setCurrentWidget(self._v2_dyn_grid)
        refresh_start = time.perf_counter()
        try:
            from costflow.views.presenter import (
                build_cost_code_dict_rows,
                build_cost_summary_rows,
                build_footer_row,
                build_off_process_rows_from_source,
                build_project_info_draft_row,
                build_project_info_rows,
                build_rows,
            )

            if hasattr(self, "lbl_table_hint"):
                self.lbl_table_hint.setText(t("status.grid.applying_filters"))
                self.lbl_table_hint.setStyleSheet("color: #107c41; font-weight: bold;")
                # 卡顿根治 P3: 不再 processEvents()——它会把队列里的后台事件放进本次刷新中途
                # 执行(重入风险 + 计时污染, owner 101 秒黑洞的一部分)。label 靠正常事件循环绘制。
            # is_cost_summary 必须在 records is None 与否两条分支前定义；
            # _v2_apply_filters 会显式传入 survivors（非 None），此时仍要根据
            # 当前视角决定是否再做一次 summary 兜底过滤。早期版本把定义放在
            # `if records is None:` 内部，导致组合筛选 → records 已经传入时
            # 触发 UnboundLocalError，外层 try/except 吞掉异常，数据展示栏
            # 维持上一次的内容，看起来像“筛选不起作用”。
            try:
                from costflow.views.grid_columns import ViewMode as _GridViewMode

                is_cost_summary = self._v2_view_mode == _GridViewMode.COST_SUMMARY
            except Exception:
                is_cost_summary = False
            if records is None:
                if is_cost_summary:
                    records = [
                        r for r in self._costflow_records if self._v2_summary_record_allowed(r)
                    ]
                elif self._v2_filtered_ids is None:
                    records = list(self._costflow_records)
                else:
                    records = [
                        r for r in self._costflow_records if r.record_id in self._v2_filtered_ids
                    ]
            if is_cost_summary:
                records = [r for r in records if self._v2_summary_record_allowed(r)]
            if getattr(self._v2_view_mode, "value", "") == "project_info":
                rows = []
                project_info_view = None
                if self._costflow_db is not None:
                    try:
                        from costflow.services.business_api_read_models import (
                            load_project_info_view_for_desktop,
                        )

                        project_info_view = load_project_info_view_for_desktop(
                            self._costflow_db,
                            getattr(self, "_costflow_cloud", None),
                        ).view
                        rows = build_project_info_rows(
                            self._costflow_db,
                            presented_view=project_info_view,
                        )
                    except Exception as e:
                        print(f"project_info read-model load warning: {e}")
                        rows = build_project_info_rows(self._costflow_db)
                drafts = getattr(self, "_v2_project_info_drafts", []) or []
                rows.extend(
                    build_project_info_draft_row(draft, i) for i, draft in enumerate(drafts)
                )
                rows = self._nav_filter_master_rows(rows, "project_info")  # Phase5: 接范围
                self._v2_apply_project_info_ui_permissions(rows)
                self._v2_base_grid_rows = list(rows)
                rows = self._v2_apply_header_filters_to_rows(rows)
                mode_key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
                frozen_count = int(
                    (getattr(self, "_v2_frozen_count_by_mode", {}) or {}).get(mode_key, 0) or 0
                )
                runtime_columns = None
                runtime_groups = None
                try:
                    from costflow.views.grid_columns import GridColumn, GridGroup, visible_columns

                    static_columns = visible_columns(self._v2_view_mode, self._v2_hidden_keys)
                    custom_columns = []
                    custom_source = []
                    if project_info_view is not None:
                        custom_source = [
                            item
                            for item in (project_info_view.custom_columns or ())
                            if isinstance(item, dict) and not bool(item.get("is_deleted"))
                        ]
                    elif self._costflow_db is not None:
                        custom_source = list(
                            self._costflow_db.fetchall(
                                """
                                SELECT column_key, label FROM cloud_custom_columns
                                WHERE org_id='local' AND view_key='project_info' AND is_deleted=0
                                ORDER BY order_index ASC, column_key ASC
                                """
                            )
                        )
                    for custom in custom_source:
                        key = str(custom["column_key"] or "")
                        if key and key not in (self._v2_hidden_keys or set()):
                            custom_columns.append(
                                GridColumn(
                                    key,
                                    str(custom["label"] or key),
                                    "project_info_custom_band",
                                    editable=False,
                                    width=140,
                                    visible_modes={self._v2_view_mode},
                                )
                            )
                    if custom_columns:
                        runtime_columns = [*static_columns, *custom_columns]
                        runtime_groups = {
                            "project_info_custom_band": GridGroup(
                                "project_info_custom_band",
                                "项目信息自定义列",
                                visible_modes={self._v2_view_mode},
                                bg="#F1ECE3",
                                fg="#5D4037",
                            )
                        }
                except Exception as e:
                    print(f"project info custom columns warning: {e}")
                # 条7(owner): 项目信息加固定合计行(各面积列求和=总面积, 随筛选动态)。
                try:
                    from costflow.views.grid_columns import visible_columns

                    pinfo_footer = build_footer_row(
                        rows,
                        runtime_columns
                        or visible_columns(self._v2_view_mode, self._v2_hidden_keys),
                        self._v2_view_mode,
                    )
                except Exception as e:
                    print(f"project info footer warning: {e}")
                    pinfo_footer = None
                self._v2_dyn_grid.apply_state(
                    rows=rows,
                    footer=pinfo_footer,
                    mode=self._v2_view_mode,
                    hidden_keys=self._v2_hidden_keys,
                    matrix_columns=runtime_columns,
                    matrix_groups=runtime_groups,
                    frozen_count=frozen_count,
                    collapsed_groups=self._v2_collapsed_groups_for_mode(),
                )
                self._v2_update_freeze_status(self._v2_dyn_grid.frozen_count())
                self._v2_update_header_markers()
                self._v2_update_grid_summary_bar(records, rows)
                if hasattr(self, "lbl_table_hint"):
                    self.lbl_table_hint.setText(
                        t("hint.project_info.count").format(count=len(rows))
                    )
                    self.lbl_table_hint.setStyleSheet("color: #107c41; font-weight: bold;")
                return
            if getattr(self._v2_view_mode, "value", "") == "cost_code_dict":
                rows = (
                    build_cost_code_dict_rows(self._costflow_db)
                    if self._costflow_db is not None
                    else []
                )
                self._v2_base_grid_rows = list(rows)
                rows = self._v2_apply_header_filters_to_rows(rows)
                mode_key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
                frozen_count = int(
                    (getattr(self, "_v2_frozen_count_by_mode", {}) or {}).get(mode_key, 0) or 0
                )
                self._v2_dyn_grid.apply_state(
                    rows=rows,
                    footer=None,  # 科目释义=字典, 无金额列, 不加合计行
                    mode=self._v2_view_mode,
                    hidden_keys=self._v2_hidden_keys,
                    frozen_count=frozen_count,
                    collapsed_groups=self._v2_collapsed_groups_for_mode(),
                )
                self._v2_update_freeze_status(self._v2_dyn_grid.frozen_count())
                self._v2_update_header_markers()
                self._v2_update_grid_summary_bar(records, rows)
                if hasattr(self, "lbl_table_hint"):
                    self.lbl_table_hint.setText(
                        t("hint.cost_code_dict.count").format(count=len(rows))
                    )
                    self.lbl_table_hint.setStyleSheet("color: #107c41; font-weight: bold;")
                return
            if getattr(self._v2_view_mode, "value", "") == "off_process_cost":
                rows = (
                    build_off_process_rows_from_source(
                        self._v2_off_process_rows(),
                        getattr(self, "_costflow_cost_codes", None),
                    )
                    if self._costflow_db is not None
                    else []
                )
                rows = self._nav_filter_master_rows(rows, "off_process_cost")  # Phase5: 接范围
                self._v2_base_grid_rows = list(rows)
                rows = self._v2_apply_header_filters_to_rows(rows)
                mode_key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
                frozen_count = int(
                    (getattr(self, "_v2_frozen_count_by_mode", {}) or {}).get(mode_key, 0) or 0
                )
                self._v2_dyn_grid.apply_state(
                    rows=rows,
                    footer=None,
                    mode=self._v2_view_mode,
                    hidden_keys=self._v2_hidden_keys,
                    frozen_count=frozen_count,
                    collapsed_groups=self._v2_collapsed_groups_for_mode(),
                )
                self._v2_update_freeze_status(self._v2_dyn_grid.frozen_count())
                self._v2_update_header_markers()
                self._v2_update_grid_summary_bar(records, rows)
                if hasattr(self, "lbl_table_hint"):
                    real = sum(1 for r in rows if not r.raw_cells.get("is_blank_add"))
                    self.lbl_table_hint.setText(t("hint.off_process.count").format(count=real))
                    self.lbl_table_hint.setStyleSheet("color: #107c41; font-weight: bold;")
                return
            if getattr(self._v2_view_mode, "value", "") == "contract_ledger":
                # perf bug#1(owner「插明细行卡」): 原同步 build_contract_ledger_rows(O(合同×明细)+解析器)
                # 在界面线程跑 = 冻 UI。拆 GATHER(界面线程·建 fresh resolver)→COMPUTE(可后台·只读)
                # →APPLY(界面线程·贴 Qt)。线程安全已审计=GREEN(只读/RO 连接/fresh resolver 各线程一份/
                # 唯一 _TLS 依赖 _g_cost_code_combined 在 build_fn 内显式建)。EXE fast-path 异步不冻;
                # 测试/源码默认同步(逐字节可验)。令牌弃陈旧 + failed 槽同步兜底。
                if self._costflow_db is None:
                    self._v2_apply_contract_ledger_rows([], records)
                    return
                _db = self._costflow_db
                _cc = self._costflow_cost_codes
                _pr = self._v2_project_resolver()  # 每次 new 实例 → 后台线程各自一份不竞争
                _vr = self._v2_vendor_resolver()

                def _ledger_build(_cancel=None):
                    from costflow.views.presenter import (
                        _set_cost_code_combined_map,
                        build_contract_ledger_rows,
                    )

                    _set_cost_code_combined_map(
                        _cc
                    )  # 本线程显式建 _TLS 映射(唯一依赖·presenter.py:368)
                    return build_contract_ledger_rows(
                        _db, cost_codes=_cc, project_resolver=_pr, vendor_resolver=_vr
                    )

                if self._v2_fast_path_enabled() and self._v2_ledger_should_async():
                    self._v2_refresh_token = getattr(self, "_v2_refresh_token", 0) + 1
                    token = self._v2_refresh_token
                    self._v2_ledger_build_records = records  # done 槽 APPLY 用
                    self._v2_ledger_build_scope_sig = self._v2_ledger_scope_signature()
                    import os as _os

                    if _os.environ.get("COSTFLOW_GRID_WORKER_CANCEL", "1") != "0":
                        _old = getattr(self, "_v2_grid_build_worker", None)
                        if _old is not None:
                            try:
                                if _old.isRunning():
                                    _old.cancel()
                            except (RuntimeError, AttributeError):
                                pass
                    from costflow.workers.grid_build_worker import GridBuildWorker

                    worker = GridBuildWorker(token, _ledger_build, label="contract_ledger")
                    # ★线程安全要害: done/failed 连 self(界面线程 QObject)绑定方法 → QueuedConnection
                    # → 回界面线程贴 Qt 才安全。
                    worker.done.connect(self._v2_on_contract_ledger_build_done)
                    worker.failed.connect(self._v2_on_contract_ledger_build_failed)
                    self._v2_grid_build_worker = worker
                    worker.start()
                    return
                self._v2_apply_contract_ledger_rows(_ledger_build(), records)
                return
            if is_cost_summary:
                filters = None
                if hasattr(self, "_v2_cost_summary_filter_for_presenter"):
                    filters = self._v2_cost_summary_filter_for_presenter()
                # #11(owner 2026-06-18): 选 SFH 等「项目类型/成本经办人」汇总时, **不带未确认散名行**——
                # 散名行(识别不出对应项目)没有项目类型/经办人, 会绕过类型筛选漏入, 显示成「非 SFH 项目」。
                # 仅在按类型/经办人范围时剔除; 全局/按项目编码范围不变(那些场景散名行本就该显示)。
                include_unconfirmed = not (
                    filters is not None and (filters.project_types or filters.cost_owners)
                )
                rows = []
                cost_summary_view = None
                if self._costflow_db is not None:
                    try:
                        from costflow.services.business_api_read_models import (
                            load_cost_summary_view_for_desktop,
                        )

                        cost_summary_view = load_cost_summary_view_for_desktop(
                            self._costflow_db,
                            getattr(self, "_costflow_cloud", None),
                            filters=filters,
                            user_id=self._current_user_id(),
                            include_unconfirmed=include_unconfirmed,
                        ).view
                        rows = build_cost_summary_rows(
                            self._costflow_db,
                            filters=filters,
                            user_id=self._current_user_id(),
                            include_unconfirmed=include_unconfirmed,
                            presented_view=cost_summary_view,
                        )
                    except Exception as e:
                        print(f"cost_summary read-model load warning: {e}")
                        rows = build_cost_summary_rows(
                            self._costflow_db,
                            filters=filters,
                            user_id=self._current_user_id(),
                            include_unconfirmed=include_unconfirmed,
                        )
                if (
                    not rows
                    and self._costflow_split_engine is not None
                    and self._costflow_cost_codes is not None
                ):
                    self._v2_ensure_splits_for_records(records)
                    rows = build_rows(
                        records,
                        self._costflow_split_engine,
                        self._costflow_cost_codes,
                        view_mode=self._v2_view_mode,
                        contracts_by_row=self._v2_build_contracts_by_row(
                            self._costflow_split_engine, records
                        ),
                        budgets=self._v2_load_budgets(),
                        analysis_overrides=self._v2_analysis_overrides(),
                        project_resolver=self._v2_project_resolver(),
                        vendor_resolver=self._v2_vendor_resolver(),
                        cost_summary_token_overrides=self._v2_get_cost_summary_token_overrides(),
                        project_budgets_by_code=self._v2_project_budgets_for_records(records),
                    )
                self._v2_apply_cost_summary_ui_permissions(rows)
                if getattr(self, "_v2_export_in_progress", False):
                    # 导出再用侧栏项目白名单做防御性过滤；presenter 已在有范围时
                    # 排除无法证明归属的未确认行，屏显和导出保持同一范围合同。
                    rows = self._v2_filter_cost_summary_rows(rows)
                self._v2_base_grid_rows = list(rows)
                rows = self._v2_apply_header_filters_to_rows(rows)
                mode_key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
                frozen_count = int(
                    (getattr(self, "_v2_frozen_count_by_mode", {}) or {}).get(mode_key, 0) or 0
                )
                try:
                    from costflow.views.grid_columns import (
                        GridColumn,
                        GridGroup,
                        visible_columns,
                    )

                    runtime_columns = visible_columns(self._v2_view_mode, self._v2_hidden_keys)
                    custom_columns = []
                    custom_source = []
                    if cost_summary_view is not None and self._costflow_db is not None:
                        from costflow.services.business_api_read_models import (
                            business_api_read_models_enabled,
                        )
                        from costflow.services.project_views import (
                            VIEW_COST_SUMMARY,
                            CustomColumnService,
                        )

                        if business_api_read_models_enabled(self._costflow_db):
                            custom_source = [
                                item
                                for item in (cost_summary_view.custom_columns or ())
                                if isinstance(item, dict) and not bool(item.get("is_deleted"))
                            ]
                        else:
                            custom_source = CustomColumnService(self._costflow_db).list_columns(
                                VIEW_COST_SUMMARY
                            )
                    elif cost_summary_view is not None:
                        custom_source = [
                            item
                            for item in (cost_summary_view.custom_columns or ())
                            if isinstance(item, dict) and not bool(item.get("is_deleted"))
                        ]
                    elif self._costflow_db is not None:
                        custom_source = list(
                            self._costflow_db.fetchall(
                                """
                                SELECT column_key, label FROM cloud_custom_columns
                                WHERE org_id='local' AND view_key='cost_summary' AND is_deleted=0
                                ORDER BY order_index ASC, column_key ASC
                                """
                            )
                        )
                    for custom in custom_source:
                        key = str(custom["column_key"] or "")
                        if key and key not in (self._v2_hidden_keys or set()):
                            custom_columns.append(
                                GridColumn(
                                    key,
                                    str(custom["label"] or key),
                                    "summary_custom_band",
                                    editable=True,
                                    width=140,
                                    visible_modes={self._v2_view_mode},
                                )
                            )
                    runtime_columns = [*runtime_columns, *custom_columns]
                    footer = build_footer_row(
                        rows,
                        runtime_columns,
                        self._v2_view_mode,
                        budget_grand_total=self._v2_budget_grand_total_for_records(records),
                    )
                except Exception as e:
                    print(f"footer build warning: {e}")
                    footer = None
                    runtime_columns = None
                    custom_columns = []
                self._v2_dyn_grid.apply_state(
                    rows=rows,
                    footer=footer,
                    mode=self._v2_view_mode,
                    hidden_keys=self._v2_hidden_keys,
                    matrix_columns=runtime_columns if custom_columns else None,
                    matrix_groups={
                        "summary_custom_band": GridGroup(
                            "summary_custom_band",
                            "自定义列",
                            visible_modes={self._v2_view_mode},
                            bg="#F1ECE3",
                            fg="#5D4037",
                        )
                    }
                    if custom_columns
                    else None,
                    frozen_count=frozen_count,
                    collapsed_groups=self._v2_collapsed_groups_for_mode(),
                )
                self._v2_update_freeze_status(self._v2_dyn_grid.frozen_count())
                self._v2_update_header_markers()
                self._v2_update_grid_summary_bar(records, rows)
                if hasattr(self, "lbl_table_hint"):
                    confirmed = sum(
                        1 for row in rows if row.raw_cells.get("section") == "confirmed"
                    )
                    unconfirmed = len(rows) - confirmed
                    self.lbl_table_hint.setText(
                        t("hint.cost_summary.counts").format(
                            confirmed=confirmed,
                            unconfirmed=unconfirmed,
                        )
                    )
                    self.lbl_table_hint.setStyleSheet("color: #107c41; font-weight: bold;")
                return
            # ── DATA-GRID 分支(流程/科目/供应商/费用类别)──────────────
            # 卡顿根治 P1: 拆三段 —— GATHER(有副作用, 必须界面线程) / COMPUTE(纯只读重活,
            # 可后台跑) / APPLY(贴 Qt, 界面线程)。flag OFF(默认) = 三段顺序同步执行,
            # 行为与拆分前逐字节一致; flag ON 时把 COMPUTE 挪到后台 worker(见下面 fast-path)。
            ctx = self._v2_grid_gather_ctx(records)
            if ctx is None:
                return
            ctx["refresh_start"] = refresh_start  # 让 apply 段沿用本次刷新的总计时起点
            # fast-path 仅在: 开关开 + 缓存未命中 + 非成本汇总 + 无打开的子窗口 时启用;
            # 任一不满足 → 走原同步路径。缓存命中由 compute 内部判定后这里再决定是否异步。
            if self._v2_fast_path_enabled() and self._v2_grid_should_async(ctx):
                self._v2_refresh_token = getattr(self, "_v2_refresh_token", 0) + 1
                token = self._v2_refresh_token
                # ★线程安全要害: done/failed 必须连 self(MainWindow=界面线程 QObject)的**绑定方法**,
                # Qt 自动判定为 QueuedConnection → 回调在界面线程跑 → apply_state 改 Qt 控件才安全。
                # (连局部闭包/lambda 会退化成 DirectConnection, 回调在后台线程跑 → 改控件必崩。)
                # ctx/token 存 self 上, 回调用最新的; 陈旧 worker 的 done 经令牌判定丢弃。
                self._v2_grid_build_ctx = ctx
                # 修#2 (worker 协作取消): 启新 worker 前请求取消旧的 (若仍在跑)。flag=0 退回不取消。
                import os as _os

                if _os.environ.get("COSTFLOW_GRID_WORKER_CANCEL", "1") != "0":
                    old = getattr(self, "_v2_grid_build_worker", None)
                    if old is not None:
                        try:
                            if old.isRunning():
                                old.cancel()
                        except (RuntimeError, AttributeError):
                            pass  # 已销毁/无 cancel → 忽略
                # worker 跑的纯计算 fn 在后台线程执行(这是有意的); 信号槽才回界面线程。
                # fn 接收 cancel-check 回调; 检查点查它 → 被取消提前返回 None (省 CPU + 不抢 DB 锁)。
                fn = lambda _cc=None: self._v2_grid_compute_rows(ctx, cancel_check=_cc)  # noqa: E731

                from costflow.workers.grid_build_worker import GridBuildWorker

                worker = GridBuildWorker(token, fn, label=ctx.get("view_val", "grid_build"))
                worker.done.connect(self._v2_on_grid_build_done)
                worker.failed.connect(self._v2_on_grid_build_failed)
                self._v2_grid_build_worker = worker  # 留引用防 GC; 旧 worker 结果靠令牌自弃
                worker.start()
                return
            payload = self._v2_grid_compute_rows(ctx)
            self._v2_grid_apply_rows(ctx, payload)
        except Exception as e:
            import traceback

            traceback.print_exc()
            print(f"_v2_refresh_grid error: {e}")

    def _v2_refresh_presentation_only(self, records=None) -> bool:
        """Repaint local presentation state without requesting business data."""
        if self._v2_dyn_grid is None:
            return False
        if (
            hasattr(self, "_v2_cloud_authority_active")
            and self._v2_cloud_authority_active()
        ):
            repaint = getattr(self, "_v2_repaint_current_authoritative_view", None)
            return bool(callable(repaint) and repaint())
        self._v2_refresh_grid(records)
        return True

    def _v2_fast_path_enabled(self) -> bool:
        """异步网格重建开关。优先级: 环境变量 COSTFLOW_FAST_PATH(0/1, 开发/排障) >
        软件内设置 perf.fast_path(超管在「保存备份」菜单里可勾) > 默认(出厂安装版开/源码·测试关)。

        ★默认出厂(frozen)开: 用户装的 EXE 享受后台提速(编辑不冻); 源码/测试默认关 → 同步路径,
        测试逐字节不变。正确性由裁判保证(异步输出==同步); 万一手感不对, 软件里取消勾选 或 设
        COSTFLOW_FAST_PATH=0 即回同步。``_v2_fast_path_cache`` 缓存(非 env 分支)避免每刷新查库;
        软件内开关切换由 ``_v2_on_toggle_fast_path`` 更新缓存即时生效。"""
        env = os.environ.get("COSTFLOW_FAST_PATH")
        if env is not None:
            return env == "1"  # 显式 env 最高优先, 每次现读(开发/测试可中途切)
        cached = getattr(self, "_v2_fast_path_cache", None)
        if cached is not None:
            return cached
        import sys

        result = bool(getattr(sys, "frozen", False))  # 默认: 出厂安装版开, 源码/测试关
        try:
            from costflow.db import SettingsDAO

            if getattr(self, "_costflow_db", None) is not None:
                val = SettingsDAO(self._costflow_db).get("perf.fast_path")
                if val in ("0", "1"):
                    result = val == "1"  # 软件内设置覆盖默认
        except Exception:
            pass
        self._v2_fast_path_cache = result
        return result

    def _v2_grid_should_async(self, ctx) -> bool:
        """fast-path 是否对本次刷新生效(开关已开后的二次判定)。

        仅在: 缓存未命中(真要跑重活) + 非成本汇总 + 无打开子窗口 时返回 True。
        缓存命中时同步路径已秒回, 不必起线程; 成本汇总走它自己的缓存口径, 不纳入异步;
        有子窗口(拆分/父行/范围弹窗)时保持同步以免回调时机与弹窗交互错位。
        导出期间一律同步: export_snapshot 紧跟刷新读网格, 导出循环不 processEvents → 异步回调
        没机会跑(行贴不进网格) → 截图读到旧/空网格(owner 报障: 流程不全 + 供应商/工人/费用类别空)。"""
        if getattr(self, "_v2_export_in_progress", False):
            return False
        if ctx.get("cache_hit"):
            return False
        if ctx.get("is_cost_summary"):
            return False
        if any(
            getattr(self, a, None)
            for a in ("_v2_parent_row_dialogs", "_v2_split_parent_dialogs", "_v2_scoped_dialogs")
        ):
            return False
        return True

    def _v2_on_grid_build_done(self, token, payload):
        """后台 worker 算完(界面线程槽): 令牌仍最新才贴; 否则丢弃陈旧结果。"""
        if token != getattr(self, "_v2_refresh_token", None):
            return  # 用户又改了, 这是陈旧结果
        if payload is None:
            return  # 修#2: worker 被取消 (检查点返回 None) → 不贴
        ctx = getattr(self, "_v2_grid_build_ctx", None)
        if ctx is None:
            return
        try:
            self._v2_grid_apply_rows(ctx, payload)
        except Exception as e:  # noqa: BLE001 — 贴行失败不应崩主循环
            import traceback

            traceback.print_exc()
            print(f"_v2_on_grid_build_done error: {e}")

    def _v2_on_grid_build_failed(self, token, err):
        """后台计算抛错(界面线程槽): 回退同步重算+贴(仍最新时)。"""
        print(f"grid_build_worker failed, fallback sync: {err}")
        if token != getattr(self, "_v2_refresh_token", None):
            return
        ctx = getattr(self, "_v2_grid_build_ctx", None)
        if ctx is None:
            return
        try:
            payload = self._v2_grid_compute_rows(ctx)
            self._v2_grid_apply_rows(ctx, payload)
        except Exception as e:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            print(f"_v2_on_grid_build_failed error: {e}")

    # ---- perf bug#1: 合同台账异步 build(同 data-grid worker 范式)----------------
    def _v2_ledger_should_async(self) -> bool:
        """合同台账异步 COMPUTE 二次判定: 导出期间 / 有子窗口 → 同步(同 _v2_grid_should_async 口径,
        防异步回调时机与导出截图 / 弹窗交互错位)。"""
        if getattr(self, "_v2_export_in_progress", False):
            return False
        if any(
            getattr(self, a, None)
            for a in ("_v2_parent_row_dialogs", "_v2_split_parent_dialogs", "_v2_scoped_dialogs")
        ):
            return False
        return True

    def _v2_ledger_scope_signature(self):
        try:
            scope = object.__getattribute__(self, "_nav_scope")
        except Exception:
            scope = None
        if scope is None:
            return None
        try:
            keys = tuple(scope.keys())
        except Exception:
            keys = ()
        return (str(getattr(scope, "scope_type", "")), keys)

    def _v2_ledger_expected_scope_signature(self):
        try:
            return object.__getattribute__(self, "_v2_ledger_build_scope_sig")
        except Exception:
            return None

    def _v2_apply_contract_ledger_rows(self, raw_rows, records) -> None:
        """合同台账 APPLY 段(界面线程·贴 Qt): nav 范围过滤 + 列筛选 + 页脚 + apply_state + 状态/提示。
        从原 _v2_refresh_grid 内联分支**逐字抽出**, 同步路径与后台 worker done 槽共用(行为不变)。"""
        from costflow.views.grid_columns import visible_columns
        from costflow.views.presenter import build_footer_row

        rows = self._nav_filter_master_rows(raw_rows, "contract_ledger")  # Phase5: 接范围
        self._v2_base_grid_rows = list(rows)
        rows = self._v2_apply_header_filters_to_rows(rows)
        mode_key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        frozen_count = int(
            (getattr(self, "_v2_frozen_count_by_mode", {}) or {}).get(mode_key, 0) or 0
        )
        # 条7: 合同台账加固定合计行(合同金额 / 拆分合同金额 求和, 随筛选动态)。
        try:
            ledger_footer = build_footer_row(
                rows,
                visible_columns(self._v2_view_mode, self._v2_hidden_keys),
                self._v2_view_mode,
            )
        except Exception as e:  # noqa: BLE001
            print(f"contract ledger footer warning: {e}")
            ledger_footer = None
        self._v2_dyn_grid.apply_state(
            rows=rows,
            footer=ledger_footer,
            mode=self._v2_view_mode,
            hidden_keys=self._v2_hidden_keys,
            frozen_count=frozen_count,
            collapsed_groups=self._v2_collapsed_groups_for_mode(),
        )
        self._v2_update_freeze_status(self._v2_dyn_grid.frozen_count())
        self._v2_update_header_markers()
        self._v2_update_grid_summary_bar(records, rows)
        if hasattr(self, "lbl_table_hint"):
            self.lbl_table_hint.setText(
                t("hint.contract_ledger.count").format(count=len(self._v2_base_grid_rows))
            )
            self.lbl_table_hint.setStyleSheet("color: #107c41; font-weight: bold;")

    def _v2_on_contract_ledger_build_done(self, token, raw_rows) -> None:
        """合同台账后台 build 完(界面线程槽): 令牌仍最新才 APPLY; 否则弃陈旧结果。"""
        if token != getattr(self, "_v2_refresh_token", None):
            return  # 用户又改/又切, 这是陈旧结果
        if self._v2_ledger_expected_scope_signature() != self._v2_ledger_scope_signature():
            print("contract ledger worker discarded: scope changed before apply")
            return
        if raw_rows is None:
            return  # worker 被取消(检查点返回 None)
        try:
            self._v2_apply_contract_ledger_rows(
                raw_rows, getattr(self, "_v2_ledger_build_records", [])
            )
        except Exception as e:  # noqa: BLE001 — 贴行失败不崩主循环
            import traceback

            traceback.print_exc()
            print(f"_v2_on_contract_ledger_build_done error: {e}")

    def _v2_on_contract_ledger_build_failed(self, token, err) -> None:
        """合同台账后台 build 抛错(界面线程槽): 回退同步 build+APPLY(仍最新时), 绝不留空网格。"""
        print(f"contract ledger worker failed, fallback sync: {err}")
        if token != getattr(self, "_v2_refresh_token", None):
            return
        if self._v2_ledger_expected_scope_signature() != self._v2_ledger_scope_signature():
            print("contract ledger fallback discarded: scope changed before apply")
            return
        try:
            from costflow.views.presenter import (
                _set_cost_code_combined_map,
                build_contract_ledger_rows,
            )

            _set_cost_code_combined_map(self._costflow_cost_codes)
            raw = build_contract_ledger_rows(
                self._costflow_db,
                cost_codes=self._costflow_cost_codes,
                project_resolver=self._v2_project_resolver(),
                vendor_resolver=self._v2_vendor_resolver(),
            )
            self._v2_apply_contract_ledger_rows(raw, getattr(self, "_v2_ledger_build_records", []))
        except Exception as e:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            print(f"_v2_on_contract_ledger_build_failed error: {e}")

    def _v2_grid_gather_ctx(self, records):
        """data-grid 分支 GATHER 段(有副作用, 必须在界面线程跑)。

        收集 ``_v2_grid_compute_rows`` / ``_v2_grid_apply_rows`` 后续两段需要的全部输入,
        装进一个 ctx dict 返回。提前 return(split_engine/cost_codes 缺失 → set_rows([]))
        时返回 ``None``, 调用方据此提前结束本次刷新。"""
        split_engine = self._costflow_split_engine
        cost_codes = self._costflow_cost_codes
        if split_engine is None or cost_codes is None:
            self._v2_dyn_grid.set_rows([])
            return None
        # 无流程成本注入: 科目/供应商的动态成本，以及费用类别的已发生，均纳入
        # 「无流程成本」表
        # (合成虚拟流程行)。流程视角/成本汇总 不注入(流程视角=真实流程; 合成行带 is_off_process
        # 标记, 合同匹配/拆分缓存持久化 各自排除)。
        if getattr(self._v2_view_mode, "value", "") in (
            "cost_code",
            "supplier",
            "fee_category",
        ):
            records = self._v2_inject_off_process(records)
        t0 = time.perf_counter()
        self._v2_ensure_splits_for_records(records)
        self._v2_perf("v2_refresh.ensure_splits", t0, records=len(records))
        if hasattr(self, "lbl_table_hint"):
            self.lbl_table_hint.setText(t("status.grid.rendering"))
            self.lbl_table_hint.setStyleSheet("color: #107c41; font-weight: bold;")
            # P3: 同上, 不再 processEvents()。
        warn_too_many = len(records) > self.V2_GRID_WARN_RECORD_COUNT
        # Fix 4: when the user has actively narrowed by project, only show
        # the L2 / L3 sub-rows whose project matches. If a record only has
        # one matching child, also hide its aggregate L1 so the column
        # cleanly shows the single project.
        t0 = time.perf_counter()
        hide_split_ids = self._v2_compute_project_hide_ids(records)
        parent_split_ids = set(split_engine.rows_to_hide_when_split_hidden())
        # The main all-project/project FLOW surfaces are leaf projections.
        # Aggregate split parents remain available only in the dedicated
        # parent-row workbench; no presentation flag may reinsert them here.
        hide_split_ids = set(hide_split_ids)
        hide_split_ids.update(parent_split_ids)
        self._v2_perf("v2_refresh.hide_ids", t0, hide=len(hide_split_ids))
        budgets = self._v2_load_budgets()
        user_modified_cells = self._v2_user_modified_cells()
        adjustment_logs = self._v2_adjustment_logs()
        analysis_overrides = self._v2_analysis_overrides()
        is_cost_summary = getattr(self._v2_view_mode, "value", "") == "cost_summary"
        view_val = getattr(self._v2_view_mode, "value", "")
        # grid_sig 在 contracts 之前算(它不依赖 contracts_by_row); 成本汇总的 cache_key 含
        # len(contracts_by_row), 故在 compute 段算 contracts 后再补齐。
        grid_sig = (
            None if is_cost_summary else self._v2_grid_cache_signature(records, hide_split_ids)
        )
        return {
            "records": records,
            "split_engine": split_engine,
            "cost_codes": cost_codes,
            "hide_split_ids": hide_split_ids,
            "budgets": budgets,
            "user_modified_cells": user_modified_cells,
            "adjustment_logs": adjustment_logs,
            "analysis_overrides": analysis_overrides,
            "is_cost_summary": is_cost_summary,
            "view_val": view_val,
            "grid_sig": grid_sig,
            "warn_too_many": warn_too_many,
            "cache_hit": self._v2_grid_cache_hit(is_cost_summary, view_val, grid_sig),
        }

    def _v2_grid_cache_hit(self, is_cost_summary, view_val, grid_sig) -> bool:
        """是否命中 base-rows 缓存(仅非成本汇总视角; 成本汇总用其专用 key, 这里恒 False)。

        供 gather 段预判: 命中 → fast-path 不必起线程(同步秒回)。真正取缓存行仍在 compute 段。"""
        if is_cost_summary:
            return False
        gr_cache = getattr(self, "_v2_grid_rows_cache", None) or {}
        gr_entry = gr_cache.get(view_val)
        return gr_entry is not None and gr_entry.get("sig") == grid_sig

    def _v2_grid_compute_rows(self, ctx, cancel_check=None):
        """data-grid 分支 COMPUTE 段(纯只读重活: 合同匹配 + build_rows)。

        这是未来 worker 在后台线程跑的**完全相同**的函数。只读, 不写共享状态(base-rows 缓存
        是写自身 dict, CPython 下原子, 与 worker 安全; 命中缓存时连 build_rows 都跳过)。
        返回 ``(rows, contracts_by_row)``; 命中缓存时 contracts_by_row 为 None。

        修#2: ``cancel_check`` 是可选回调 (worker 传入), 在 3 个检查点查; 返回 True 即提前返回
        None (被取消, 界面据令牌/None 丢弃)。检查点只在固定边界, 永不留半套 (整段纯只读)。"""
        from costflow.views.presenter import build_rows

        def _cancelled() -> bool:
            try:
                return bool(cancel_check and cancel_check())
            except Exception:
                return False

        records = ctx["records"]
        split_engine = ctx["split_engine"]
        cost_codes = ctx["cost_codes"]
        hide_split_ids = ctx["hide_split_ids"]
        budgets = ctx["budgets"]
        user_modified_cells = ctx["user_modified_cells"]
        adjustment_logs = ctx["adjustment_logs"]
        analysis_overrides = ctx["analysis_overrides"]
        is_cost_summary = ctx["is_cost_summary"]
        view_val = ctx["view_val"]
        grid_sig = ctx["grid_sig"]
        # 修#2 检查点 1: 合同匹配前 (最贵的两步之一 ~25s 冷启)
        if _cancelled():
            return None
        # Phase 5.1/5.4 — pull contract aggregations from the engine so
        # the presenter can fill contract-band cells. Falls back to {}
        # when no contracts have been assigned yet (legacy / first-run).
        t0 = time.perf_counter()
        contracts_by_row = self._v2_build_contracts_by_row(
            split_engine, records, hide_split_row_ids=hide_split_ids
        )
        self._v2_perf("v2_refresh.contracts", t0, n=len(contracts_by_row))
        cache_key = None
        if is_cost_summary:
            cache_key = (
                len(records),
                sum(int(getattr(r, "record_id", 0) or 0) for r in records),
                len(getattr(split_engine, "all_rows", {}) or {}),
                len(contracts_by_row),
                len(budgets),
                len(analysis_overrides),
                getattr(self, "_v2_project_alias_version", 0),
                tuple(sorted(self._v2_summary_flow_types or set())),
                tuple(sorted(self._v2_summary_statuses or set())),
                tuple(sorted(self._v2_load_summary_project_filter(), key=str.casefold)),
                tuple(sorted((self._v2_get_cost_summary_token_overrides() or {}).items())),
            )
        # C1 切视角秒回: 成本汇总沿用其专用 key(含复杂筛选); 其它 build_rows 视角(流程/科目/费用
        # 类别/供应商/合同)用通用 base-rows 缓存, sig 一致=数据/范围/视角态确实没变 → 复用 base rows、
        # 跳过 build_rows(几万行重建)。sig over-key + 内容指纹双保险 → 绝不命中陈旧(owner 正确>快)。
        # C1+(切视角秒回·owner 2026-06-26 报「没改任何东西、来回切视角仍卡 1-7s」根因之二):
        # footer(合计行)实测每次切视角全量重算 0.6-1.1s, 此前**从不缓存**。这里随 base rows 一并缓存
        # footer + 预算/已发生锚值, 仅当**列显隐(footer_key)也没变**才复用(列隐藏会改 visible_columns)。
        footer_key = frozenset(getattr(self, "_v2_hidden_keys", None) or ())
        footer = budget_anchor = incurred_anchor = None
        incurred_pending = False  # async footer: 本次合计行承诺已发生锚是否走了回退(待后台暖好补正)
        anchors_cached = False
        cs_cache = getattr(self, "_v2_cost_summary_cache", None)
        gr_cache = getattr(self, "_v2_grid_rows_cache", None) or {}
        gr_entry = None if is_cost_summary else gr_cache.get(view_val)
        if is_cost_summary and cs_cache and cs_cache.get("key") == cache_key:
            try:
                from costflow.services import perf_log

                perf_log.emit("cache.cost_summary_legacy.hit", None, layer="memory")
            except Exception:
                pass
            rows = list(cs_cache.get("rows") or [])
        elif gr_entry is not None and gr_entry.get("sig") == grid_sig:
            rows = list(gr_entry.get("rows") or [])
            if gr_entry.get("footer_key") == footer_key:
                budget_anchor = gr_entry.get("budget_anchor")
                incurred_anchor = gr_entry.get("incurred_anchor")
                anchors_cached = True
            gr_cache.pop(view_val, None)  # LRU: 命中的视角移到末尾(淘汰时先淘汰最久没切的)
            gr_cache[view_val] = gr_entry
        else:
            if is_cost_summary:
                try:
                    from costflow.services import perf_log

                    perf_log.emit("cache.cost_summary_legacy.miss", None, layer="build")
                except Exception:
                    pass
            # 修#2 检查点 2: build_rows 前 (最贵的两步之一 1.3-2.3s)
            if _cancelled():
                return None
            t0 = time.perf_counter()
            rows = build_rows(
                records,
                split_engine,
                cost_codes,
                view_mode=self._v2_view_mode,
                contracts_by_row=contracts_by_row,
                budgets=budgets,
                download_status=getattr(self, "_v2_download_status_by_record", {}),
                hide_split_row_ids=hide_split_ids,
                flow_group_by_cost_code=self._v2_flow_group_by_cost_code,
                user_modified_cells=user_modified_cells,
                adjustment_logs=adjustment_logs,
                analysis_overrides=analysis_overrides,
                metric_mode=getattr(self, "_v2_metric_mode", "unit_price"),
                project_resolver=self._v2_project_resolver(),
                vendor_resolver=self._v2_vendor_resolver(),
                cost_summary_token_overrides=self._v2_get_cost_summary_token_overrides(),
                project_budgets_by_code=self._v2_project_budgets_for_records(
                    records, hide_split_row_ids=hide_split_ids
                ),
                vendor_scope_by_id=self._v2_vendor_scope_by_id(),
            )
            self._v2_perf(
                "v2_refresh.build_rows",
                t0,
                rows=len(rows),
                records=len(records),
                view=getattr(self._v2_view_mode, "value", self._v2_view_mode),
            )
            if is_cost_summary:
                self._v2_cost_summary_cache = {"key": cache_key, "rows": list(rows)}
            elif grid_sig is not None:
                gc_store = getattr(self, "_v2_grid_rows_cache", None)
                if gc_store is None:
                    gc_store = {}
                    self._v2_grid_rows_cache = gc_store
                gc_store.pop(view_val, None)  # 重插到末尾(LRU)
                gc_store[view_val] = {"sig": grid_sig, "rows": list(rows)}
                # 限内存: 留最近 8 个视角的 base-rows。owner 2026-06-26 报「来回切 7 个视角仍卡」根因之一=
                # 旧上限 3 → 循环切超 3 个视角回到前面就被淘汰、重算 3-5.7s。放到 8 覆盖全部 build_rows 主视角
                # (流程/科目/供应商/费用类别/指标); 大内存的 流程/科目本就在前 3 内, 新增几个是小视角。
                while len(gc_store) > 8:
                    gc_store.pop(next(iter(gc_store)))
        # footer(合计行)+ 锚值也在 compute 算 → 异步时一并挪后台线程, apply 只剩贴 Qt
        # (footer 求和 0.24-0.38s 不再压界面线程)。footer 按**未经表头筛选**的 rows 算;
        # apply 段若检测到表头筛选改变了行集, 会按筛选后行重算(罕见路径)。build_footer_row 纯求和、
        # 不读 presenter 线程私有上下文, 故界面线程后续即便用它也一致。
        # 修#2 检查点 3: footer 求和前 (实测真库 0.6-1.1s, owner 报「切视角卡」每次必付项)
        if _cancelled():
            return None
        if not anchors_cached:
            records = ctx["records"]
            hide_split_ids = ctx["hide_split_ids"]
            t_ft = time.perf_counter()
            budget_anchor = self._v2_budget_grand_total_for_records(
                records, hide_split_row_ids=hide_split_ids
            )
            # async footer: fast-path 下用 cached_only 取承诺已发生锚, 缓存冷 → 哨兵, 不在 worker 同步卡 ~12s。
            # _v2_footer_just_warmed(后台暖好后由 done 槽置位)→ 本次强制全量(此时缓存已暖, 取锚秒回)补正且断循环。
            _force_full = bool(getattr(self, "_v2_footer_just_warmed", False))
            incurred_anchor = self._v2_incurred_grand_total_for_records(
                records,
                hide_split_row_ids=hide_split_ids,
                cached_only=self._v2_fast_path_enabled() and not _force_full,
            )
            if incurred_anchor is _INCURRED_PENDING:
                incurred_pending = True
                incurred_anchor = None  # 本次合计用回退(逐码 own 求和)显示, 后台暖好缓存后重刷补正
            self._v2_perf("v2_refresh.footer", t_ft, rows=len(rows))
            # 存进该视角缓存条目 → 下次同视角同列态秒回(跳过本段)。仅非成本汇总且 sig 有效。
            # ★async footer: pending(回退锚)时**绝不缓存** footer/锚 —— 否则切回该视角会复用临时回退值不再补正。
            if (not incurred_pending) and not is_cost_summary and grid_sig is not None:
                _entry = (getattr(self, "_v2_grid_rows_cache", None) or {}).get(view_val)
                if _entry is not None and _entry.get("sig") == grid_sig:
                    _entry["footer_key"] = footer_key
                    _entry["budget_anchor"] = budget_anchor
                    _entry["incurred_anchor"] = incurred_anchor
        return {
            "rows": rows,
            "contracts_by_row": contracts_by_row,
            "footer": footer,
            "budget_anchor": budget_anchor,
            "incurred_anchor": incurred_anchor,
            "incurred_pending": incurred_pending,
        }

    def _v2_grid_apply_rows(self, ctx, payload):
        """data-grid 分支 APPLY 段(贴 Qt + 合计 + 状态栏, 必须在界面线程跑)。

        ``payload`` = ``_v2_grid_compute_rows`` 的返回(含已在后台算好的 footer/锚值)。
        flag ON 时由 worker ``done`` 信号(已是界面线程的排队槽)回调; flag OFF 时同步直调。"""
        records = ctx["records"]
        is_cost_summary = ctx["is_cost_summary"]
        warn_too_many = ctx["warn_too_many"]
        refresh_start = ctx.get("refresh_start", time.perf_counter())
        from costflow.views.grid_columns import visible_columns
        from costflow.views.presenter import build_footer_row

        rows0 = payload["rows"]
        budget_anchor = payload.get("budget_anchor")
        incurred_anchor = payload.get("incurred_anchor")

        if is_cost_summary:
            rows = self._v2_filter_cost_summary_rows(rows0)
        else:
            rows = rows0
        self._v2_base_grid_rows = list(rows)
        filtered = self._v2_apply_header_filters_to_rows(rows)
        if hasattr(self, "_v2_apply_cost_code_pending_edit_scope"):
            self._v2_apply_cost_code_pending_edit_scope(filtered)
        self._v2_apply_business_api_source_read_only(filtered)
        # 缓存锚值给「仅列状态变更」快速路径(_v2_apply_grid_column_state_only)复用——该路径不改
        # 数据/范围/筛选, 锚值不变; 否则它退回逐码求和致合计与状态栏漂移(owner 报「时对时错」根因)。
        mode_key0 = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        self._v2_footer_anchor = (mode_key0, budget_anchor, incurred_anchor)
        # Footer is cheap relative to row construction and must be Excel-like:
        # always rebuild it from the currently filtered rows so startup, view
        # switches, header filters and edits cannot display a stale total.
        try:
            t_footer_apply = time.perf_counter()
            footer = build_footer_row(
                filtered,
                visible_columns(self._v2_view_mode, self._v2_hidden_keys),
                self._v2_view_mode,
                budget_grand_total=budget_anchor,
                incurred_grand_total=incurred_anchor,
            )
            self._v2_perf("v2_refresh.footer_apply", t_footer_apply, rows=len(filtered))
        except Exception as e:  # noqa: BLE001
            print(f"footer build warning: {e}")
            footer = None
        rows = filtered
        mode_key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        frozen_count = int(
            (getattr(self, "_v2_frozen_count_by_mode", {}) or {}).get(mode_key, 0) or 0
        )
        t0 = time.perf_counter()
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._v2_dyn_grid.apply_state(
                rows=rows,
                footer=footer,
                mode=self._v2_view_mode,
                hidden_keys=self._v2_hidden_keys,
                frozen_count=frozen_count,
                collapsed_groups=self._v2_collapsed_groups_for_mode(),
            )
        finally:
            QApplication.restoreOverrideCursor()
        self._v2_update_freeze_status(self._v2_dyn_grid.frozen_count())
        self._v2_perf("v2_refresh.grid_apply", t0, rows=len(rows), matrix=0)
        t0 = time.perf_counter()
        self._v2_update_header_markers()
        self._v2_update_grid_summary_bar(records, rows, footer=footer)
        self._v2_update_metric_strip(rows, footer)  # Phase6: 成本汇总 KPI 卡条
        self._v2_perf("v2_refresh.post_apply", t0)
        # 项目 5: 调试日志确认数据流（首次启动空白排查使用）。
        print(
            f"[v2_grid] 渲染 {len(rows)} 行 / 输入 {len(records)} 条 record，视角={self._v2_view_mode}"
        )
        self._v2_perf("v2_refresh.total", refresh_start, rows=len(rows), records=len(records))
        if hasattr(self, "lbl_table_hint"):
            if warn_too_many:
                self.lbl_table_hint.setText(
                    t("status.grid.too_many").format(
                        records=len(records),
                        rows=len(rows),
                        limit=self.V2_GRID_WARN_RECORD_COUNT,
                    )
                )
                self.lbl_table_hint.setStyleSheet("color: #d93025; font-weight: bold;")
            else:
                self.lbl_table_hint.setText("")
                self.lbl_table_hint.setStyleSheet("")
        # ★async footer(2026-06-28 owner 选「异步显示合计行」): 本次合计行的承诺已发生锚走了回退(缓存冷)
        # → 网格已秒显, 现起后台 worker 暖好成本汇总缓存, 暖好再重刷把正确锚补上(行走缓存秒回, 不冻屏)。
        # _v2_footer_just_warmed 一次性消费完(本次刷新已读过它), 这里清掉防后续永久强制全量。
        self._v2_footer_just_warmed = False
        if payload.get("incurred_pending"):
            self._v2_schedule_footer_anchor_warm()

    def _v2_schedule_footer_anchor_warm(self) -> None:
        """async footer: 后台暖「承诺已发生」缓存(CostSummaryPresenter 整算 ~12s)。暖好后重刷合计行补正。
        只在 fast-path(异步)下起线程; 同步路径(测试/源码)不会产生 pending, 不会到这。一次只跑一个。"""
        if getattr(self, "_v2_footer_warm_in_progress", False):
            return
        if not self._v2_fast_path_enabled():
            return
        try:
            from costflow.workers.grid_build_worker import GridBuildWorker
        except Exception:  # noqa: BLE001 — 无 worker 模块则放弃暖(合计行停在回退值, 不崩)
            return
        self._v2_footer_warm_in_progress = True
        tok = getattr(self, "_v2_footer_warm_token", 0) + 1
        self._v2_footer_warm_token = tok
        # fn 在后台线程跑: cached_only=False 真重建并写 CacheCoordinator 缓存(与原网格 worker 同款 DB 安全口径)。
        fn = lambda _cc=None: self._v2_canonical_incurred_by_project()  # noqa: E731
        worker = GridBuildWorker(tok, fn, label="footer_anchor_warm")
        worker.done.connect(self._v2_on_footer_warm_done)
        worker.failed.connect(self._v2_on_footer_warm_failed)
        self._v2_footer_warm_worker = worker  # 留引用防 GC
        worker.start()

    def _v2_on_footer_warm_done(self, token, result) -> None:
        """承诺已发生缓存暖好(界面线程槽): 仍最新且仍在需锚视角 → 重刷(行走缓存秒回, 锚现命中暖缓存补正)。"""
        self._v2_footer_warm_in_progress = False
        if token != getattr(self, "_v2_footer_warm_token", None):
            return
        if getattr(self._v2_view_mode, "value", "") in ("cost_code", "fee_category"):
            # 下次 compute 强制全量取锚(缓存已暖 → 秒回): 补正合计且打破"暖→刷→又 pending"的循环。
            self._v2_footer_just_warmed = True
            try:
                self._v2_refresh_grid()
            except Exception as e:  # noqa: BLE001
                print(f"footer warm refresh warning: {e}")

    def _v2_on_footer_warm_failed(self, token, err) -> None:
        self._v2_footer_warm_in_progress = False
        print(f"footer anchor warm failed: {err}")

    def _v2_on_view_mode_changed(self, mode=None):
        """Switch between 流程视角 / 科目视角 / 供应商视角 等. ``mode`` is a
        ViewMode value (passed from TopToolbar dispatcher) or None to cycle."""
        if self._v2_dyn_grid is None or self._v2_view_mode is None:
            return
        commit_editor = getattr(self._v2_dyn_grid, "commit_active_editor", None)
        if callable(commit_editor):
            commit_editor()
        try:
            from costflow.views.grid_columns import ViewMode

            if mode is None:
                # Cycle through the common workbook views.
                cycle = [
                    ViewMode.COST_SUMMARY,
                    ViewMode.PROJECT_INFO,
                    ViewMode.FLOW,
                    ViewMode.COST_CODE,
                    ViewMode.SUPPLIER,
                    ViewMode.METRICS,
                    ViewMode.FEE_CATEGORY,
                ]
                try:
                    idx = cycle.index(self._v2_view_mode)
                except ValueError:
                    idx = 0
                mode = cycle[(idx + 1) % len(cycle)]
            if mode == self._v2_view_mode:
                if (
                    hasattr(self, "_v2_cloud_authority_active")
                    and self._v2_cloud_authority_active()
                ):
                    if self._v2_refresh_presentation_only():
                        return
                    restore = getattr(self, "_v2_restore_cached_authoritative_view", None)
                    if callable(restore) and restore(mode):
                        return
                    # The view name is unchanged but the exact project scope is
                    # new and has no verified cache.  This is a real data
                    # navigation, so request that one target scope instead of
                    # repainting rows from the previous project.
                    self._v2_refresh_grid()
                    return
                if (
                    hasattr(self, "_v2_prepare_business_api_analysis_projection")
                    and self._v2_prepare_business_api_analysis_projection(mode)
                ):
                    self._v2_hidden_keys = self._v2_hidden_keys_for_mode(mode)
                    self._v2_refresh_grid()
                    return
                if mode == ViewMode.COST_SUMMARY:
                    self._v2_hidden_keys = self._v2_hidden_keys_for_mode(mode)
                    self._v2_refresh_grid()
                return
            # 视角切换默认退出成本汇总钻取（_v2_open_cost_summary_project 流程会
            # 通过 _v2_suppress_project_default_view 抑制这里的清理）。
            if not getattr(self, "_v2_suppress_project_default_view", False):
                self._v2_summary_drilldown_active = False
            self._v2_remember_hidden_keys_for_mode()
            self._v2_remember_header_state_for_mode()
            self._v2_remember_frozen_count_for_mode()
            self._v2_ledger_just_added = set()  # 条 26: 切换视图清掉合同台账「刚新增」豁免
            self._v2_view_mode = mode
            self._v2_hidden_keys = self._v2_hidden_keys_for_mode(mode)
            self._v2_load_header_state_for_mode(mode)
            self._v2_update_flow_group_cost_button()
            self._v2_update_hide_columns_button()
            self._v2_update_split_page_button()
            self._v2_update_metric_mode_button()
            self._v2_update_subject_group_buttons()
            self._v2_update_master_edit_buttons()
            self._v2_update_metrics_scope_button()  # #16a: 仅指标视图显示「筛选范围」按钮
            # #16b: 切到栈页视图(指标/付款/预算/报告)时立即同步禁用冻结按钮(refresh 对这些视图提前
            # return, 不会走到冻结状态更新)→ 防在指标分析点冻结操作隐藏主 grid 致错乱。
            self._v2_update_freeze_status(self._v2_dyn_grid.frozen_count())
            if (
                not (
                    hasattr(self, "_v2_cloud_authority_active")
                    and self._v2_cloud_authority_active()
                )
                and hasattr(self, "_v2_prepare_business_api_analysis_projection")
            ):
                self._v2_prepare_business_api_analysis_projection(mode)
            if not (
                hasattr(self, "_v2_cloud_authority_active")
                and self._v2_cloud_authority_active()
                and getattr(self, "_v2_restore_cached_authoritative_view", lambda _mode: False)(
                    mode
                )
            ):
                self._v2_refresh_grid()
            # Keep TopToolbar toggle in sync (avoid recursion via blockSignals).
            if self._v2_top_toolbar is not None:
                self._v2_top_toolbar.set_view_mode(mode.value)
            self._v2_set_home_view_mode(mode.value)
        except Exception as e:
            if self._v2_cloud_authority_active():
                # Even setup failures before the normal assignment must fence
                # old-view callbacks and agree with the requested error surface.
                self._v2_view_mode = mode
                self._v2_publish_cloud_empty_state(
                    mode,
                    _ui_error_message(
                        "error.operation_failed.message", e,
                        context="grid_controller._v2_on_view_mode_changed",
                    ),
                )
            else:
                print(f"_v2_on_view_mode_changed error: {e}")

    def _v2_update_flow_group_cost_button(self) -> None:
        btn = getattr(self, "_v2_flow_group_cost_btn", None)
        if btn is None:
            return
        try:
            from costflow.views.grid_columns import ViewMode

            is_flow = self._v2_view_mode == ViewMode.FLOW
        except Exception:
            is_flow = False
        btn.setVisible(is_flow)
        btn.blockSignals(True)
        btn.setChecked(bool(self._v2_flow_group_by_cost_code))
        btn.blockSignals(False)

    def _v2_on_flow_group_cost_toggled(self, checked: bool) -> None:
        self._v2_flow_group_by_cost_code = bool(checked)
        apply_local = getattr(self, "_v2_apply_current_cloud_flow_presentation", None)
        if callable(apply_local) and apply_local():
            return
        cloud_active = getattr(self, "_v2_cloud_authority_active", None)
        if callable(cloud_active) and cloud_active():
            publish_error = getattr(self, "_v2_publish_local_presentation_error", None)
            if callable(publish_error):
                from costflow.services.i18n import t

                publish_error(t("status.cloud.local_display_failed"))
            return
        self._v2_refresh_grid()

    def _v2_update_hide_columns_button(self) -> None:
        """「一键隐藏非关键列」按钮已被「列显示」按钮取代(条 11); 此处保持安全 no-op
        (对象已不存在时 getattr 返回 None)。"""
        btn = getattr(self, "_v2_hide_columns_btn", None)
        if btn is None:
            return
        try:
            from costflow.views.grid_columns import ViewMode

            show = self._v2_view_mode in (ViewMode.FLOW, ViewMode.COST_CODE)
        except Exception:
            show = False
        btn.setVisible(show)

    def _v2_update_split_page_button(self) -> None:
        """Show the split-row workbench menu only for FLOW authority."""
        tb = getattr(self, "_v2_top_toolbar", None)
        btn = getattr(tb, "btn_hide_splits", None) if tb is not None else None
        if btn is None:
            return
        try:
            from costflow.views.grid_columns import ViewMode

            show = self._v2_view_mode == ViewMode.FLOW
        except Exception:
            show = False
        btn.setVisible(show)
        if hasattr(tb, "set_split_rows_hidden"):
            tb.set_split_rows_hidden(True)



    def _v2_vendor_scope_by_id(self) -> dict:
        """{vendor_id → 承包范围} 供供应商视角(R3)。仅该视角时查库。"""
        try:
            from costflow.views.grid_columns import ViewMode

            if self._v2_view_mode != ViewMode.SUPPLIER or self._costflow_db is None:
                return {}
            from costflow.db import MasterDataMirrorDAO
            from costflow.master_data_sync import LOCAL_ORG_ID

            return MasterDataMirrorDAO(self._costflow_db).vendor_scope_map(LOCAL_ORG_ID)
        except Exception as e:
            print(f"_v2_vendor_scope_by_id warning: {e}")
            return {}


    def _v2_update_master_edit_buttons(self) -> None:
        """主数据编辑按钮(新增/删除/从Excel导入)只在可编辑主数据视角显示, 且按视角给出
        上下文化文案(让 owner 一眼看懂——如合同台账显示「＋新增合同」而非通用「新增行」)。
        导入按钮只对项目信息/供应商有意义(批量导入 Project/Vendor)。"""
        tb = getattr(self, "_v2_top_toolbar", None)
        if tb is None:
            return
        update_ledger = getattr(self, "_v2_update_financial_ledger_buttons", None)
        if callable(update_ledger):
            update_ledger()
        # (新增文案, 删除文案, 是否显示导入)
        cfg = None
        try:
            from costflow.views.grid_columns import ViewMode

            cfg = {
                ViewMode.PROJECT_INFO: ("tb.master.add_project", "tb.master.delete_project", True),
                ViewMode.SUPPLIER: ("tb.master.add_vendor", "tb.master.delete_vendor", True),
                ViewMode.COST_CODE_DICT: (
                    "tb.master.add_cost_code",
                    "tb.master.delete_cost_code",
                    True,
                ),
                ViewMode.CONTRACT_LEDGER: (
                    "tb.master.add_contract",
                    "tb.master.delete_contract",
                    True,
                ),
                ViewMode.OFF_PROCESS_COST: (
                    "tb.master.add_off_process",
                    "tb.master.delete_row",
                    True,
                ),
            }.get(self._v2_view_mode)
            # 导入按钮文案/提示按视角上下文化(让 owner 一眼看懂这是导入「什么」)。
            imp_label = {
                ViewMode.PROJECT_INFO: (
                    "tb.master.import_excel",
                    "tb.master.import_project_vendor_tip",
                ),
                ViewMode.SUPPLIER: (
                    "tb.master.import_excel",
                    "tb.master.import_project_vendor_tip",
                ),
                ViewMode.COST_CODE_DICT: (
                    "tb.master.import_cost_code_dict",
                    "tb.master.import_cost_code_dict_tip",
                ),
                ViewMode.CONTRACT_LEDGER: (
                    "tb.master.import_contract_ledger",
                    "tb.master.import_contract_ledger_tip",
                ),
                ViewMode.OFF_PROCESS_COST: (
                    "tb.master.import_off_process",
                    "tb.master.import_off_process_tip",
                ),
            }.get(self._v2_view_mode)
        except Exception:
            cfg = None
            imp_label = None
        show = cfg is not None
        from costflow.services.i18n import t

        add_btn = getattr(tb, "btn_master_add_row", None)
        del_btn = getattr(tb, "btn_master_del_row", None)
        imp_btn = getattr(tb, "btn_master_import", None)
        if add_btn is not None:
            add_btn.setVisible(show)
            if cfg:
                add_btn.setText(t(cfg[0]))
                add_btn.setToolTip(add_btn.text())
        if del_btn is not None:
            del_btn.setVisible(show)
            if cfg:
                del_btn.setText(t(cfg[1]))
                del_btn.setToolTip(del_btn.text())
        if imp_btn is not None:
            imp_btn.setVisible(show and bool(cfg[2]))
            if cfg and cfg[2] and imp_label:
                imp_btn.setText(t(imp_label[0]))
                imp_btn.setToolTip(t(imp_label[1]))
        # 条23: 修改记录按钮在所有可编辑主数据视角显示(增/删/改记录 + 恢复被删行)。
        log_btn = getattr(tb, "btn_master_changelog", None)
        if log_btn is not None:
            log_btn.setVisible(show)
            log_btn.setToolTip(_ui_t("ui.chrome.view_add_delete_edit_logs_and_restore_deleted_rows_item_23"))
            log_btn.setText(_ui_t("ui.chrome.view_change_log"))

    def _v2_update_metric_mode_button(self) -> None:
        btn = getattr(self, "_v2_metric_mode_btn", None)
        if btn is not None:
            btn.setVisible(False)

    def _v2_on_metric_mode_toggled(self, checked: bool) -> None:
        self._v2_metric_mode = "area"
        self._v2_hidden_keys = self._v2_hidden_keys_for_mode(self._v2_view_mode)
        self._v2_update_metric_mode_button()
        if (
            hasattr(self, "_v2_cloud_authority_active")
            and self._v2_cloud_authority_active()
        ):
            repaint = getattr(self, "_v2_apply_current_cloud_rows_locally", None)
            if callable(repaint):
                repaint()
            return
        self._v2_refresh_grid()

    def _v2_update_subject_group_buttons(self) -> None:
        # 折叠/展开/预算栏按钮已被表头 +/- 图标取代，这里仅保留接口避免调用方报错。
        return

    def _v2_column_keys_for_group(self, group_id: str, mode=None) -> list:
        # 科目视角重做 A: COST_CODE 的列被 remap 到 4 大类 super-group, 故经 group_member_keys
        # 据 COST_CODE_LAYOUT 取成员(含被折叠隐藏的列, 供展开恢复); 其它视角行为不变。
        try:
            from costflow.views.grid_columns import group_member_keys

            target_mode = mode or self._v2_view_mode
            return group_member_keys(group_id, target_mode)
        except Exception:
            return []

    def _v2_current_column_group_id(self) -> str:
        if self._v2_dyn_grid is None:
            return ""
        try:
            ix = self._v2_dyn_grid.currentIndex()
            if not ix.isValid():
                return ""
            cols = self._v2_dyn_grid.grid_model().columns()
            if 0 <= ix.column() < len(cols):
                return cols[ix.column()].group_id
        except Exception:
            return ""
        return ""

    def _v2_on_group_toggle(self, group_id: str) -> None:
        """处理 Excel 风格列组 +/- 折叠/展开。

        - 折叠：把该组除首列外的所有列加入 hidden_keys，并记录到当前视角的
          ``_v2_collapsed_groups_by_mode``。
        - 展开：把该组所有列从 hidden_keys 中移除，并从折叠集中移除。
        - 多项目矩阵下点击项目列头 +/- 走 _v2_toggle_matrix_project,
          切换该项目的关键金额列/全部明细列。
        """
        if not group_id or self._v2_dyn_grid is None or self._v2_view_mode is None:
            return
        try:
            from costflow.views.grid_columns import apply_group_toggle

            keys = self._v2_column_keys_for_group(group_id)
            if not keys:
                return
            mode_key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
            collapsed_map = getattr(self, "_v2_collapsed_groups_by_mode", None)
            if collapsed_map is None:
                collapsed_map = {}
                self._v2_collapsed_groups_by_mode = collapsed_map
            chid_map = getattr(self, "_v2_collapse_hidden_by_mode", None)
            if chid_map is None:
                chid_map = {}
                self._v2_collapse_hidden_by_mode = chid_map
            previous_hidden = set(self._v2_hidden_keys or set())
            previous_collapsed = set(collapsed_map.get(mode_key, set()))
            previous_collapse_hidden = {
                group: set(values)
                for group, values in (chid_map.get(mode_key, {}) or {}).items()
            }
            # 纯逻辑算新状态: 折叠隐除首列外未手动隐藏的列; 展开只恢复本次折叠隐藏的列(R5)。
            new_hidden, new_collapsed, new_chid = apply_group_toggle(
                group_id,
                keys,
                set(self._v2_hidden_keys or set()),
                set(collapsed_map.get(mode_key, set())),
                {g: set(v) for g, v in (chid_map.get(mode_key, {}) or {}).items()},
            )
            self._v2_hidden_keys = new_hidden
            collapsed_map[mode_key] = new_collapsed
            chid_map[mode_key] = new_chid
            if not self._v2_apply_grid_column_state_only():
                self._v2_hidden_keys = previous_hidden
                collapsed_map[mode_key] = previous_collapsed
                chid_map[mode_key] = previous_collapse_hidden
                publish_error = getattr(self, "_v2_publish_local_presentation_error", None)
                if callable(publish_error):
                    from costflow.services.i18n import t

                    publish_error(t("status.cloud.local_display_failed"))
                return
            self._v2_persist_group_display_state()
        except Exception as e:
            print(f"_v2_on_group_toggle warning: {e}")

    def _v2_apply_grid_column_state_only(self) -> bool:
        """Apply hidden/frozen/collapsed column state without rebuilding rows."""
        if self._v2_dyn_grid is None or self._v2_view_mode is None:
            return False
        base_rows = getattr(self, "_v2_base_grid_rows", None)
        if base_rows is None:
            return False
        try:
            from costflow.views.grid_columns import visible_columns
            from costflow.views.presenter import build_footer_row

            cloud_active = bool(
                hasattr(self, "_v2_cloud_authority_active")
                and self._v2_cloud_authority_active()
            )
            if cloud_active:
                # This method changes only the current device's presentation.
                # Keep the exact rows already on screen instead of rebuilding
                # them from a server/base snapshot (which can undo local
                # grouping or a verified filtered result).
                rows = list(self._v2_dyn_grid.grid_model().rows())
            else:
                rows = self._v2_apply_header_filters_to_rows(list(base_rows))
            mode_key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
            frozen_count = int(
                (getattr(self, "_v2_frozen_count_by_mode", {}) or {}).get(mode_key, 0) or 0
            )
            cols = visible_columns(self._v2_view_mode, self._v2_hidden_keys)
            # P1 唯一口径(owner 2026-06-20): 复用上次整刷新缓存的锚值(预算+承诺口径已发生), 使「仅改列」
            # 后科目/费用类别合计行仍 == 状态栏。仅当缓存与当前视角匹配才用(数据/范围/筛选未变 → 锚有效)。
            _anchor = getattr(self, "_v2_footer_anchor", None)
            if _anchor and _anchor[0] == mode_key:
                _budget_a, _incurred_a = _anchor[1], _anchor[2]
            else:
                _budget_a = _incurred_a = None
            cloud_display = None
            snapshot = self.__dict__.get("_v2_cloud_snapshot")
            if cloud_active and snapshot is not None:
                from costflow.views.grid_columns import ViewMode

                complete_check = getattr(self, "_v2_snapshot_is_locally_complete", None)
                source_complete = bool(
                    callable(complete_check) and complete_check(snapshot)
                )
                if self._v2_view_mode == ViewMode.FLOW:
                    source_complete = source_complete and bool(
                        getattr(self, "_v2_flow_base_is_complete", lambda: False)()
                    )
                identities = getattr(self, "_v2_cloud_leaf_identities", None)
                local_subset = bool(
                    callable(identities)
                    and identities(rows) != identities(list(base_rows))
                )
                cloud_display, footer = self._v2_cloud_financial_binding(
                    snapshot,
                    self._v2_view_mode,
                    rows,
                    complete_local_result=bool(
                        self._v2_view_mode == ViewMode.FLOW and source_complete
                    ),
                )
                if (
                    self._v2_view_mode == ViewMode.FLOW
                    and not source_complete
                    and local_subset
                ):
                    footer = None
            else:
                footer = build_footer_row(
                    rows,
                    cols,
                    self._v2_view_mode,
                    budget_grand_total=_budget_a,
                    incurred_grand_total=_incurred_a,
                )
            start = time.perf_counter()
            self._v2_dyn_grid.apply_state(
                rows=rows,
                footer=footer,
                mode=self._v2_view_mode,
                hidden_keys=self._v2_hidden_keys,
                frozen_count=frozen_count,
                collapsed_groups=self._v2_collapsed_groups_for_mode(),
            )
            self._v2_perf("v2_column_state_only", start, rows=len(rows))
            if cloud_display is not None:
                self._v2_cloud_financial_display = cloud_display
                self._v2_publish_cloud_financial_surfaces(cloud_display)
            self._v2_update_header_markers()
            self._v2_update_freeze_status(self._v2_dyn_grid.frozen_count())
            return True
        except Exception as e:
            print(f"_v2_apply_grid_column_state_only warning: {e}")
            return False

    def _v2_collapsed_groups_for_mode(self, mode=None) -> set:
        mode = mode or self._v2_view_mode
        if mode is None:
            return set()
        key = getattr(mode, "value", str(mode))
        return set((getattr(self, "_v2_collapsed_groups_by_mode", {}) or {}).get(key, set()))

    def _v2_persist_collapsed_groups(self) -> None:
        try:
            payload = {
                k: sorted(list(v or set()))
                for k, v in (getattr(self, "_v2_collapsed_groups_by_mode", {}) or {}).items()
            }
            self._v2_display_pref_set("collapsed_groups_by_mode", payload)
            # R5/R15: 同时持久化「折叠隐藏了哪些列」, 重开后展开才能精确恢复(不动手动隐藏列)。
            chid = {
                k: {g: sorted(list(s or set())) for g, s in (v or {}).items()}
                for k, v in (getattr(self, "_v2_collapse_hidden_by_mode", {}) or {}).items()
            }
            self._v2_display_pref_set("collapse_hidden_by_mode", chid)
        except Exception as e:
            print(f"_v2_persist_collapsed_groups warning: {e}")

    def _v2_persist_group_display_state(self) -> None:
        """Persist one column-group click only in the device presentation cache."""

        self._v2_persist_hidden_keys()
        self._v2_persist_collapsed_groups()

    # ---- 左上角 Excel 格子: 各视图 行/列 级别 + 自定义列集 持久化 (Step4/5 + 多视图) ----
    def _v2_wire_cost_code_levels(self) -> None:
        """加载上次各视图的 行/列 级别 + 用户自定义列集(右键配置), 并给主网格接持久化钩子。

        owner 2026-06-13 推广多视图后, 级别/列集 都按视图(ViewMode.value 字符串键)存。"""
        grid = getattr(self, "_v2_dyn_grid", None)
        if grid is None:
            return
        try:
            levels = self._v2_display_pref_get("outline_levels_by_view", None)
            col_sets = self._v2_display_pref_get("outline_col_sets_by_view", None)
            grid.set_levels_state(
                levels if isinstance(levels, dict) else None,
                col_sets if isinstance(col_sets, dict) else None,
            )
        except Exception as e:
            print(f"_v2_wire_cost_code_levels load warning: {e}")
        grid.set_level_persist_callback(self._v2_persist_cost_code_levels)

    def _v2_persist_cost_code_levels(self, levels_by_mode, col_sets_by_mode) -> None:
        """用户点左上角行/列按钮或改列集配置时, 存各视图最新 级别+列集(重开 app/换机 恢复)。"""
        try:
            self._v2_display_pref_set("outline_levels_by_view", dict(levels_by_mode or {}))
            self._v2_display_pref_set("outline_col_sets_by_view", dict(col_sets_by_mode or {}))
        except Exception as e:
            print(f"_v2_persist_cost_code_levels warning: {e}")

    def _v2_view_uses_main_grid(self) -> bool:
        """当前视角是否走主 grid(self._v2_dyn_grid)。

        指标分析/付款/项目预算/成本报告走 QStackedWidget 独立栈页(各自的复合控件), 主 grid 此时隐藏。"""
        try:
            from costflow.views.grid_columns import ViewMode

            stacked = {
                ViewMode.PROJECT_BUDGET,
                ViewMode.PAYMENT,
                ViewMode.METRICS,
                ViewMode.COST_REPORT,
            }
            return self._v2_view_mode not in stacked
        except Exception:
            return True

    def _v2_freeze_target(self):
        """冻结按钮当前作用对象: 'grid'(主表格视图) / 'metrics'(指标分析自带冻结) / None(本视图不支持)。

        #16(owner 2026-06-18): 指标分析有自己的「冻结左 N 列」overlay(metrics_widget), 各子标签独立。
        付款/预算/报告无冻结概念 → None(按钮禁用)。"""
        try:
            from costflow.views.grid_columns import ViewMode

            if (
                self._v2_view_mode == ViewMode.METRICS
                and getattr(self, "_v2_metrics_widget", None) is not None
            ):
                return "metrics"
        except Exception:
            pass
        return "grid" if self._v2_view_uses_main_grid() else None

    def _v2_freeze_at_current(self):
        if self._v2_dyn_grid is None or self._v2_freeze_target() != "grid":
            return
        n = self._v2_dyn_grid.freeze_at_current()
        self._v2_remember_frozen_count_for_mode()
        self._v2_persist_frozen_counts()
        self._v2_update_freeze_status(n)

    def _v2_unfreeze(self):
        if self._v2_dyn_grid is None or self._v2_freeze_target() != "grid":
            return
        self._v2_dyn_grid.set_frozen_count(0)
        self._v2_remember_frozen_count_for_mode()
        self._v2_persist_frozen_counts()
        self._v2_update_freeze_status(0)

    def _v2_toggle_freeze(self):
        """条 3: 一个按钮切换冻结/取消冻结。已冻结(>0 列)则取消, 否则冻结到当前列。"""
        target = self._v2_freeze_target()
        if target == "metrics":
            mw = getattr(self, "_v2_metrics_widget", None)
            if mw is not None:
                self._v2_update_freeze_status(mw.toggle_freeze_current())
            return
        if target != "grid" or self._v2_dyn_grid is None:
            return
        if self._v2_dyn_grid.frozen_count() > 0:
            self._v2_unfreeze()
        else:
            self._v2_freeze_at_current()

    def _v2_update_freeze_status(self, n: int):
        # 条 3: 状态显示在合并后的「冻结」切换按钮上, 不再有独立状态标签。
        btn = getattr(self, "_v2_freeze_btn", None)
        if btn is None:
            return
        target = self._v2_freeze_target()
        # #16b: 付款/预算/报告无主 grid 且无自带冻结 → 禁用冻结按钮, 防错乱。
        if target is None:
            btn.setEnabled(False)
            btn.setText(_ui_t("ui.chrome.freeze_to_current_column"))
            btn.setStyleSheet("")
            btn.setToolTip(_ui_t("ui.controller.grid_controller.v2_update_freeze_status.tooltip"))
            return
        btn.setEnabled(True)
        if target == "metrics":
            # 指标分析: 文案随当前子标签自己的冻结状态(各子标签独立)。
            mw = getattr(self, "_v2_metrics_widget", None)
            n = mw.frozen_count_current() if mw is not None else 0
        btn.setToolTip(_ui_t("ui.chrome.fix_all_columns_left_of_the_currently_selected_column_click_again_to_unfreeze"))
        if n <= 0:
            btn.setText(_ui_t("ui.chrome.freeze_to_current_column"))
            btn.setStyleSheet("")
        else:
            btn.setText(_ui_t("ui.controller.grid_controller.v2_update_freeze_status.text").format(column_count=n))
            btn.setStyleSheet("color: #1a73e8; font-weight: bold;")

    def _v2_apply_frozen_count_for_mode(self) -> None:
        if self._v2_dyn_grid is None or self._v2_view_mode is None:
            return
        key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        n = int((getattr(self, "_v2_frozen_count_by_mode", {}) or {}).get(key, 0) or 0)
        self._v2_dyn_grid.set_frozen_count(n)
        self._v2_update_freeze_status(self._v2_dyn_grid.frozen_count())

    def _v2_remember_frozen_count_for_mode(self) -> None:
        if self._v2_dyn_grid is None or self._v2_view_mode is None:
            return
        model_getter = getattr(self._v2_dyn_grid, "grid_model", None)
        model = model_getter() if callable(model_getter) else None
        installed_mode = getattr(model, "_mode", None) or self._v2_view_mode
        key = getattr(installed_mode, "value", str(installed_mode))
        self._v2_frozen_count_by_mode[key] = int(self._v2_dyn_grid.frozen_count())

    def _v2_persist_frozen_counts(self) -> None:
        try:
            self._v2_remember_frozen_count_for_mode()
            # 冻结列只改变当前设备的表格布局。它不改变任何业务数据，也不应触发
            # user_column_pref mutation 后的权威视图重读；否则一次纯显示操作会造成
            # 云端下载、界面短暂清空和不必要的流量。
            self._v2_local_display_pref_set(
                "frozen_columns_by_mode",
                {k: int(v or 0) for k, v in (self._v2_frozen_count_by_mode or {}).items()},
            )
        except Exception as e:
            print(f"_v2_persist_frozen_counts warning: {e}")

    def _v2_local_display_pref_set(self, key: str, value) -> None:
        """Persist a device-local presentation preference without cloud I/O."""
        cache = getattr(self, "_costflow_cache", None)
        try:
            if cache is not None:
                cache.set_user_pref(str(key), value)
                return
            from costflow.services.cache import set_device_user_pref

            set_device_user_pref(self.script_dir(), str(key), value)
        except Exception as e:
            print(f"_v2_local_display_pref_set warning: {e}")

    def _v2_local_display_pref_get(self, key: str, default=None):
        """Read a device-local presentation preference without cloud I/O."""
        cache = getattr(self, "_costflow_cache", None)
        try:
            if cache is not None:
                return cache.get_user_pref(str(key), default)
            from costflow.services.cache import get_device_user_pref

            return get_device_user_pref(self.script_dir(), str(key), default)
        except Exception as e:
            print(f"_v2_local_display_pref_get warning: {e}")
            return default

    def _v2_display_pref_set(self, key: str, value) -> None:
        """Persist a device-local display preference without cloud I/O."""
        self._v2_local_display_pref_set(key, value)

    def _v2_display_pref_get(self, key: str, default=None):
        """Read a device-local display preference without cloud I/O."""
        return self._v2_local_display_pref_get(key, default)

    def _v2_remember_header_state_for_mode(self) -> None:
        if self._v2_view_mode is None:
            return
        key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        self._v2_header_filters_by_mode[key] = dict(
            getattr(self, "_v2_grid_header_filters", {}) or {}
        )
        self._v2_header_sorts_by_mode[key] = dict(getattr(self, "_v2_grid_header_sorts", {}) or {})

    def _v2_load_header_state_for_mode(self, mode) -> None:
        key = getattr(mode, "value", str(mode))
        self._v2_grid_header_filters = dict(
            (getattr(self, "_v2_header_filters_by_mode", {}) or {}).get(key, {}) or {}
        )
        self._v2_grid_header_sorts = dict(
            (getattr(self, "_v2_header_sorts_by_mode", {}) or {}).get(key, {}) or {}
        )

    def _v2_open_column_dialog(self):
        """Open the column-show/hide dialog (Batch B4)."""
        if self._v2_dyn_grid is None:
            return
        try:
            from costflow.views.column_dialog import ColumnVisibilityDialog
            from costflow.views.grid_columns import GROUP_BY_ID, visible_columns

            visible = visible_columns(self._v2_view_mode)
            dlg = ColumnVisibilityDialog(
                visible, GROUP_BY_ID, hidden_keys=set(self._v2_hidden_keys), parent=self
            )
            if dlg.exec() == QDialog.DialogCode.Accepted:
                previous_hidden = set(self._v2_hidden_keys or set())
                self._v2_hidden_keys = set(dlg.hidden_keys())
                if not self._v2_apply_grid_column_state_only():
                    self._v2_hidden_keys = previous_hidden
                    publish_error = getattr(
                        self,
                        "_v2_publish_local_presentation_error",
                        None,
                    )
                    if callable(publish_error):
                        from costflow.services.i18n import t

                        publish_error(t("status.cloud.local_display_failed"))
                    return
                self._v2_persist_hidden_keys()
        except Exception as e:
            import traceback

            traceback.print_exc()
            print(f"_v2_open_column_dialog error: {e}")

    def _v2_apply_business_api_source_read_only(self, rows) -> None:
        """Prevent edits while the rendered source snapshot is stale."""
        if not getattr(self, "_business_api_source_read_only", False):
            return
        for row in rows:
            row.editable_override.clear()
            row.tooltips.setdefault(
                "record_key",
                "Business API source snapshot is stale; refresh validation is still running.",
            )

    def _v2_default_hidden_keys_for_mode(self, mode) -> set:
        try:
            from costflow.views.grid_columns import ViewMode

            if mode == ViewMode.COST_CODE:
                return {
                    "adjustment_log",
                    "contract_planned_no",
                    "contract_planned_name",
                    "contract_planned",
                    "incurred_dynamic_cost",
                    "contract_name",
                    "contract_total",
                    "contract_amount",
                    "contract_split_subject",
                    "contract_split_amount",
                    "contract_kind",
                    "contract_standalone",
                }
            if mode == ViewMode.METRICS:
                if getattr(self, "_v2_metric_mode", "unit_price") == "area":
                    return {
                        "adjustment_log",
                        "metric_qty",
                        "metric_unit",
                        "budget_unit_metric",
                        "dynamic_unit_metric",
                    }
                return {
                    "adjustment_log",
                    "metric_area_type",
                    "metric_area",
                    "budget_area_metric",
                    "dynamic_area_metric",
                }
            return {"adjustment_log"}
        except Exception:
            return {"adjustment_log"}

    def _v2_hidden_keys_for_mode(self, mode) -> set:
        key = getattr(mode, "value", str(mode))
        store = getattr(self, "_v2_hidden_keys_by_mode", {}) or {}
        if key in store:
            hidden = set(store.get(key) or [])
            try:
                from costflow.views.grid_columns import ViewMode

                if mode == ViewMode.METRICS:
                    hidden.difference_update(
                        {
                            "metric_qty",
                            "metric_unit",
                            "budget_unit_metric",
                            "dynamic_unit_metric",
                            "metric_area_type",
                            "metric_area",
                            "budget_area_metric",
                            "dynamic_area_metric",
                        }
                    )
                    hidden.update(self._v2_default_hidden_keys_for_mode(mode))
                elif mode == ViewMode.COST_CODE:
                    hidden.update(self._v2_default_hidden_keys_for_mode(mode))
            except Exception:
                pass
            return hidden
        hidden = self._v2_default_hidden_keys_for_mode(mode)
        return hidden

    def _v2_remember_hidden_keys_for_mode(self) -> None:
        if self._v2_view_mode is None:
            return
        key = getattr(self._v2_view_mode, "value", str(self._v2_view_mode))
        self._v2_hidden_keys_by_mode[key] = set(self._v2_hidden_keys or set())

    def _v2_persist_hidden_keys(self):
        """Persist hidden columns as device-local presentation state."""
        try:
            self._v2_remember_hidden_keys_for_mode()
            payload = {
                key: sorted(values)
                for key, values in (self._v2_hidden_keys_by_mode or {}).items()
            }
            self._v2_local_display_pref_set("hidden_columns_by_mode", payload)
        except Exception as e:
            print(f"persist hidden_columns failed: {e}")

    def _v2_update_metrics_scope_button(self) -> None:
        """Metrics scope button text follows the current UI language."""
        from costflow.services.i18n import t

        btn = getattr(self, "_v2_metrics_scope_btn", None)
        if btn is None:
            return
        try:
            from costflow.views.grid_columns import ViewMode

            is_metrics = self._v2_view_mode == ViewMode.METRICS
        except Exception:
            is_metrics = False
        btn.setVisible(is_metrics)
        pids = getattr(self, "_v2_metrics_scope_pids", None)
        if pids is None:
            btn.setText(t("status.metrics_scope.all"))
            btn.setStyleSheet("")
        else:
            btn.setText(t("status.metrics_scope.projects").format(count=len(pids)))
            btn.setStyleSheet("color: #1a73e8; font-weight: bold;")

    def _v2_adjust_project_mapping(self, row_id: str) -> None:
        row = self._v2_grid_row_by_id(row_id)
        if row is None:
            return
        if str(row.row_id or "").startswith("summary-") and hasattr(
            self, "_v2_open_mapping_editor"
        ):
            self._v2_open_mapping_editor(row_id)
            return
        raw_tokens = list(row.raw_cells.get("raw_tokens") or [])
        raw_token = raw_tokens[0] if raw_tokens else row.cells.get("summary_project_name", "")
        option_projects = []
        options = []
        if self._costflow_projects is not None:
            option_projects = list(self._costflow_projects.parent_projects())
            options = [project.display for project in option_projects]
        if not options:
            QMessageBox.information(self, _ui_t("ui.chrome.project_mapping"), _ui_t("ui.chrome.no_available_projects_in_project_table"))
            return
        choice, ok = QInputDialog.getItem(
            self,
            _ui_t("ui.controller.grid_controller.v2_adjust_project_mapping.title"),
            _ui_t("ui.controller.grid_controller.v2_adjust_project_mapping.prompt").format(raw_project_name=raw_token),
            options,
            0,
            False,
        )
        if not ok or not choice:
            return
        try:
            project_id = option_projects[options.index(choice)].project_id
        except (ValueError, IndexError):
            return
        project_id = str(project_id or "").strip()
        if not project_id:
            return
        if hasattr(
            self, "_v2_cost_summary_mapping_allowed"
        ) and not self._v2_cost_summary_mapping_allowed(project_id):
            return
        self._v2_save_project_alias(raw_token, project_id)
        self._v2_refresh_grid()
