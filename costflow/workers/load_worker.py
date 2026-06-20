"""Workbook loading worker for the v2 ``costflow`` pipeline."""

from __future__ import annotations

from dataclasses import dataclass

from PyQt6.QtCore import QThread, pyqtSignal

from ..cost_code import seed_dict_if_empty
from ..db import FlowTransactionDAO
from ..loader import hydrate_recognition_from_db, load_flow_transactions, load_total_sheet
from ..master_data_sync import recognize_vendors_if_missing, resolve_master_indexes
from ..paths import inputs_dir


@dataclass
class LoadBundle:
    path: str
    records: object
    cost_codes: object
    projects: object
    vendors: object
    warnings: list[str]
    split_engine: object | None = None


def load_workbook_bundle(path, script_dir, db) -> LoadBundle:
    """Load workbook records and lookup indices as a pure callable.

    Cost-code / project / vendor reference files live under ``inputs/`` (with a
    legacy fallback to the app root handled by :func:`costflow.paths.inputs_dir`).
    """
    is_sqlite_source = path == "SQLite:flow_transactions"
    if is_sqlite_source:
        result = load_flow_transactions(db)
        lookup_path = ""
    else:
        result = load_total_sheet(path, db=db)
        lookup_path = path
    idir = inputs_dir(script_dir)
    # 主数据以 DB 为准（为空时一次性从 xlsx 播种）；不再每次加载用 xlsx 覆盖 DB。
    projects, vendors = resolve_master_indexes(db, lookup_path, idir)
    # 科目释义字典以 DB 为准（为空时一次性从 xlsx 播种）；与主数据同款 DB-first 策略。
    cost_codes = seed_dict_if_empty(db, idir)
    # 一次性补齐 per-flow 识别收款单位(item 1C-2)；已识别过则 COUNT 守卫直接跳过。
    # 识别写库后, 刷新内存 records 的 derived —— 否则首加载(records 在识别写库前已构建)
    # 供应商视角读旧 derived 会"全部无法对应"(owner 2026-06-07 复现的根因)。
    try:
        done = recognize_vendors_if_missing(db, vendors)
        if done:
            hydrate_recognition_from_db(db, result.records)
    except Exception as e:
        print(f"vendor recognition warning: {e}")
    split_engine = None
    try:
        from costflow.split_engine import SplitEngine

        split_engine = SplitEngine(projects, cost_codes)
    except Exception as e:
        print(f"split engine init warning: {e}")
    # 合同口径(owner 2026-06-20, v18): 给引擎装「合同识别索引」, 使拆分/重识别时流程码向已签合同对齐
    # (识别收款单位匹配为硬前提)。VendorResolver(vendors) 用**plain**(与 recognize_vendors_if_missing
    # 同款, 否则 vendor_id 基准不一致对不上)。ProjectResolver 把台账项目名规范成与流程同口径。
    if split_engine is not None:
        try:
            from costflow.project_map import ProjectResolver, VendorResolver
            from costflow.services.contract_index import build_contract_index

            _pres = ProjectResolver(projects)

            def _pcanon(tok, _pr=_pres):
                try:
                    return _pr.resolve_token(str(tok or "")).project_name or str(tok or "")
                except Exception:
                    return str(tok or "")

            _vres = VendorResolver(vendors)
            ci = build_contract_index(db, "local", cost_codes, _vres, _pcanon)
            split_engine.set_contract_index(ci)
            # ★性能: 把刚暖好的解析器附到引擎, 供 UI 端重建承诺索引复用——冷解析 706 合同供应商实测 6s,
            # 暖后约 90ms。本次 build 已暖该解析器, UI 端复用即免冷启(否则每刷新冷建=6s 卡顿回归)。
            split_engine._commitment_vendor_resolver = _vres
        except Exception as e:
            print(f"contract index init warning: {e}")
    if split_engine is not None:
        try:
            from costflow.services.split_cache import SplitCacheService

            cache = SplitCacheService(db)
            if cache.persisted_row_count() > 0:
                # 卡顿根治 P1(SWR): 不论指纹新旧都回灌旧行——stale(识别规则升级/数据变化)时
                # 界面**先显示旧识别结果**(秒级可用), 由启动后的后台重拆逐记录替换并自动刷新,
                # 不再白屏几分钟(owner 反馈 4~5 次的"打开软件很长时间没反应"根因)。
                # 旧行 record_id 错位由 try_hydrate 的 _remap_hydrate_rows 兜底; 源头已删的
                # 孤儿自动行由增量重拆收尾 finalize_incremental 统一清理。
                cache.try_hydrate(split_engine, result.records)
        except Exception as e:
            print(f"split cache hydrate warning: {e}")
    return LoadBundle(
        path=result.raw_path if is_sqlite_source else path,
        records=result.records,
        cost_codes=cost_codes,
        projects=projects,
        vendors=vendors,
        warnings=list(result.header_warnings),
        split_engine=split_engine,
    )


class LarkProLoadWorker(QThread):
    """v2 workbook loader QThread shell."""

    loaded = pyqtSignal(str, object, object, object, object, list, object)
    failed = pyqtSignal(str)

    def __init__(self, path, script_dir, db):
        super().__init__()
        self.path = path
        self.script_dir = script_dir
        self.db = db

    def run(self):
        try:
            bundle = load_workbook_bundle(self.path, self.script_dir, self.db)
            self.loaded.emit(
                bundle.path,
                bundle.records,
                bundle.cost_codes,
                bundle.projects,
                bundle.vendors,
                bundle.warnings,
                bundle.split_engine,
            )
        except Exception as e:
            import traceback

            traceback.print_exc()
            self.failed.emit(str(e))
