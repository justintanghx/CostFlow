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
    if split_engine is not None:
        try:
            from costflow.services.split_cache import SplitCacheService

            cache = SplitCacheService(db)
            if cache.persisted_row_count() > 0:
                # Only hydrate when the persisted tree matches the current
                # algorithm + data revision. A stale cache may hold rows keyed to
                # an older import's record_ids that mis-attach to the wrong flow
                # rows; drop them so the precompute rebuilds a correct tree.
                if cache.is_fresh(path):
                    cache.try_hydrate(split_engine, result.records)
                else:
                    cache.clear_auto_rows()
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
