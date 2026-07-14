"""Tests for the extracted costflow.workers wrappers.

SplitPrecomputeWorker.run() is invoked directly (not via start()) so the logic
runs synchronously on the test thread with direct-connected signals.
"""

import sys
import types
from pathlib import Path

from costflow.workers import SplitPrecomputeWorker, TranslationWorker


class _FakeRecord:
    def __init__(self, rid):
        self.record_id = rid


class _FakeEngine:
    def __init__(self):
        self.split_ids = []
        self.rows_by_record = {}

    def auto_split(self, rec):
        self.split_ids.append(rec.record_id)
        self.rows_by_record[rec.record_id] = [object()]


class _FakeCache:
    def __init__(self, row_count=42):
        self.row_count = row_count
        self.stored = None
        self.updated = None
        self.finalized = None

    def store_all(self, excel_path, fingerprint, engine):
        self.stored = (excel_path, fingerprint, engine)
        return self.row_count

    def update_for_records(self, excel_path, engine, changed_ids):
        self.updated = (excel_path, engine, list(changed_ids))
        return self.row_count

    def finalize_incremental(self, excel_path, fingerprint, engine):
        self.finalized = (excel_path, fingerprint, engine)


def test_workbook_controller_does_not_reference_retired_source_load_worker():
    from costflow.app.controllers import workbook

    assert workbook.SplitPrecomputeWorker is SplitPrecomputeWorker
    assert not Path("costflow/workers/load_worker.py").exists()
    assert not Path("costflow/workers/excel_load_worker.py").exists()
    assert not hasattr(workbook, "LarkProLoadWorker")
    assert not hasattr(workbook, "ExcelLoadWorker")
    assert not hasattr(workbook.WorkbookMixin, "load_excel")
    assert not hasattr(workbook.WorkbookMixin, "_v2_load_workbook")


def test_analysis_controller_does_not_reference_retired_source_import_worker():
    # The data-source worker moved with the analysis cluster into the
    # AnalysisMixin module, which must reference the canonical costflow.workers
    # class (no divergent local copies).
    # (AI 大清洗: AIAnalyzeWorker 随 ai_worker.py 退役删除, 不再断言。)
    from costflow.app.controllers import analysis

    assert not hasattr(analysis, "DataSourceImportWorker")


def test_phase9_cloud_client_does_not_export_workbook_recalculate_worker():
    import costflow.workers as workers
    import costflow.workers.recalc_worker as recalc_worker

    assert not hasattr(workers, "WorkbookRecalculateWorker")
    assert not hasattr(recalc_worker, "WorkbookRecalculateWorker")


def test_phase9_cloud_client_does_not_export_data_source_import_worker():
    import costflow.workers as workers
    import costflow.workers.import_worker as import_worker

    assert not hasattr(workers, "DataSourceImportWorker")
    assert not hasattr(import_worker, "DataSourceImportWorker")


def test_business_api_source_import_service_uploads_raw_file(monkeypatch, tmp_path):
    from costflow.services import business_api_source_imports

    captured = {}

    class _FakeClient:
        def is_available(self):
            return True

        def import_file(self, **kwargs):
            captured.update(kwargs)
            return {"status": "succeeded", "rows_imported": 3}

    monkeypatch.setattr(
        business_api_source_imports,
        "build_business_api_client_from_cloud",
        lambda _db, _cloud: _FakeClient(),
    )

    path = tmp_path / "speed.xlsx"
    path.write_bytes(b"not parsed by desktop")
    adapter = business_api_source_imports.BusinessApiFlowSourceImportAdapter(object(), object())

    response = adapter.import_file(source_key="speed_lark", file_path=str(path))

    assert response == {"status": "succeeded", "rows_imported": 3}
    assert captured["import_type"] == "source_speed_lark"
    assert captured["file_path"] == str(path)


def test_business_api_source_import_service_has_no_prepared_row_method():
    from costflow.services.business_api_source_imports import BusinessApiFlowSourceImportAdapter

    adapter = BusinessApiFlowSourceImportAdapter(object(), object())

    assert not hasattr(adapter, "import_rows")


def test_split_worker_empty_emits_finished(qapp):
    worker = SplitPrecomputeWorker([], _FakeEngine(), _FakeCache(), "wb.xlsm", "fp")
    results = []
    worker.finished_ok.connect(lambda rc, rows: results.append((rc, rows)))
    worker.run()
    assert results == [(0, 0)]


def test_split_worker_incremental_uses_update_for_records(qapp):
    engine = _FakeEngine()
    cache = _FakeCache(row_count=7)
    records = [_FakeRecord(1), _FakeRecord(2)]
    worker = SplitPrecomputeWorker(
        records, engine, cache, "wb.xlsm", "fp123", batch_size=1, incremental=True
    )
    worker.run()
    assert cache.stored is None
    assert cache.updated == ("wb.xlsm", engine, [1, 2])
    assert cache.finalized == ("wb.xlsm", "fp123", engine)


def test_split_worker_processes_and_persists(qapp):
    engine = _FakeEngine()
    cache = _FakeCache(row_count=7)
    records = [_FakeRecord(1), _FakeRecord(2), _FakeRecord(3)]
    worker = SplitPrecomputeWorker(records, engine, cache, "wb.xlsm", "fp123", batch_size=1)

    progress, finished, failed = [], [], []
    worker.progress.connect(lambda *a: progress.append(a))
    worker.finished_ok.connect(lambda *a: finished.append(a))
    worker.failed.connect(lambda *a: failed.append(a))

    worker.run()

    assert failed == []
    assert engine.split_ids == [1, 2, 3]
    assert cache.stored[0] == "wb.xlsm"
    assert cache.stored[1] == "fp123"
    assert finished == [(3, 7)]
    # progress emitted per record plus the final "persisting" message
    assert len(progress) >= 3


def test_split_worker_abort(qapp):
    worker = SplitPrecomputeWorker([_FakeRecord(1)], _FakeEngine(), _FakeCache(), "wb", "fp")
    failed = []
    worker.failed.connect(lambda msg: failed.append(msg))
    worker.request_abort()
    worker.run()
    assert failed and "取消" in failed[0]


def test_split_worker_bad_record_does_not_halt(qapp):
    class _BoomEngine(_FakeEngine):
        def auto_split(self, rec):
            if rec.record_id == 2:
                raise ValueError("boom")
            super().auto_split(rec)

    engine = _BoomEngine()
    cache = _FakeCache()
    worker = SplitPrecomputeWorker(
        [_FakeRecord(1), _FakeRecord(2), _FakeRecord(3)], engine, cache, "wb", "fp", batch_size=1
    )
    finished = []
    worker.finished_ok.connect(lambda *a: finished.append(a))
    worker.run()
    # records 1 and 3 split successfully; 2 logged and skipped; persist still runs
    assert engine.split_ids == [1, 3]
    assert finished and finished[0][1] == cache.row_count


def test_split_worker_skips_record_user_modified_midrun(qapp):
    """★#19 数据安全: 后台重拆运行期间被用户手改的记录, 工人必须跳过、绝不用自动结果覆盖。

    复现 owner 报障: 软件卡(=后台全量重拆在跑)→ 用户改了某条记录的拆分行 → 切视角回来改动没了。
    根因=工人启动时拍的冻结快照不含运行期间新手改的记录。修法=每条重拆前实时复查 is_user_modified。
    """

    class _UserRow:
        is_user_modified = True

    class _GuardEngine(_FakeEngine):
        def __init__(self):
            super().__init__()
            # record 2 在工人启动后被用户手改(引擎里它当前的行带 is_user_modified=True)。
            self.rows_by_record[2] = [_UserRow()]

    engine = _GuardEngine()
    cache = _FakeCache(row_count=5)
    records = [_FakeRecord(1), _FakeRecord(2), _FakeRecord(3)]
    worker = SplitPrecomputeWorker(records, engine, cache, "wb", "fp", batch_size=1)
    worker.run()

    # record 2 被跳过(未进 auto_split), 用户手改行原样保留; 1/3 照常重拆。
    assert engine.split_ids == [1, 3]
    assert isinstance(engine.rows_by_record[2][0], _UserRow)


def test_translation_worker_runs(qapp, monkeypatch):
    mod = types.ModuleType("costflow.services.translate")

    class _Result:
        def __init__(self, text):
            self.text = text

    def translate_text(text, **kw):
        return _Result("ZH:" + text)

    mod.translate_text = translate_text
    mod.TranslationUnavailable = RuntimeError
    monkeypatch.setitem(sys.modules, "costflow.services.translate", mod)

    # second item has empty text -> filtered out, leaving a single item
    worker = TranslationWorker([(1, "原因", "hello"), (2, "明细", "")], timeout_seconds=5)
    out = []
    worker.finished_ok.connect(lambda *a: out.append(a))
    worker.run()
    assert out
    translated, source_text, count = out[0]
    assert translated == "ZH:hello"
    assert source_text == "hello"
    assert count == 2  # reports the original item count


def test_maybe_start_split_precompute_skips_worker_when_cache_fresh(
    main_window, sample_source_bundle, monkeypatch
):
    from costflow.db import SettingsDAO
    from costflow.services.split_cache import SplitCacheService
    from costflow.split_engine import SplitEngine

    window = main_window
    SettingsDAO(window._costflow_db).set("cloud.business_api_read_models", "0")
    bundle = sample_source_bundle
    engine = SplitEngine(bundle.projects, bundle.cost_codes)
    for rec in bundle.records:
        engine.auto_split(rec)
    cache = SplitCacheService(window._costflow_db)
    fp = cache.status(bundle.path).fingerprint
    cache.store_all(bundle.path, fp, engine)

    started = []

    class _SpyWorker:
        def __init__(self, *args, **kwargs):
            started.append(1)

        def start(self):
            pass

    monkeypatch.setattr(
        "costflow.app.controllers.workbook.SplitPrecomputeWorker",
        _SpyWorker,
    )

    window._costflow_records = list(bundle.records)
    window._costflow_split_engine = engine
    window._costflow_split_cache = cache
    window._costflow_excel_path = bundle.path
    window._maybe_start_split_precompute(bundle.path, bundle.records, True)
    assert not started
