from __future__ import annotations

from pathlib import Path

from costflow.cost_code import CostCodeIndex
from costflow.db import (
    Database,
    FlowTransactionDAO,
    SettingsDAO,
    SplitCacheMetaDAO,
    SplitRowDAO,
)
from costflow.master_data_sync import (
    FlowRecognitionService,
    recognize_vendors_if_missing,
)
from costflow.project_map import Project, ProjectIndex, Vendor, VendorIndex
from costflow.services import business_api_read_models as read_models
from costflow.services.business_api_source_imports import BusinessApiFileImportAdapter
from costflow.services.split_cache import (
    SQLITE_FLOW_SOURCE,
    SplitCacheService,
    build_legacy_seq_to_source_row,
    compute_source_revision,
    flow_record_key_map,
    flow_record_key_to_id,
    invalidate_source_split_cache,
    invalidate_split_rows_for_record_keys,
    persist_engine_splits,
    record_ids_for_sources,
)
from costflow.split_engine import SplitEngine


def _database(tmp_path: Path, *, cloud: bool) -> Database:
    db = Database(str(tmp_path / ("cloud.db" if cloud else "recovery.db")))
    SettingsDAO(db).set(
        read_models.SETTING_BUSINESS_API_READ_MODELS,
        "1" if cloud else "0",
    )
    return db


def _forbid_local_storage(db: Database, monkeypatch) -> list[str]:
    attempts: list[str] = []

    def guard(name, original):
        def wrapped(sql, *args, **kwargs):
            normalized = str(sql or "").casefold()
            if any(
                token in normalized
                for token in ("flow_transactions", "split_rows", "split_cache_meta")
            ):
                attempts.append(f"{name}:{normalized[:80]}")
                raise AssertionError("cloud runtime reached local flow/split storage")
            return original(sql, *args, **kwargs)

        return wrapped

    for name in ("execute", "fetchone", "fetchone_ro", "fetchall", "fetchall_ro"):
        original = getattr(db, name)
        monkeypatch.setattr(db, name, guard(name, original))

    def forbidden(*_args, **_kwargs):
        attempts.append("local DAO")
        raise AssertionError("cloud runtime reached local DAO")

    monkeypatch.setattr("costflow.db.FlowTransactionDAO.__init__", forbidden)
    monkeypatch.setattr(SplitCacheMetaDAO, "get", forbidden)
    monkeypatch.setattr(SplitCacheMetaDAO, "set", forbidden)
    monkeypatch.setattr(SplitCacheMetaDAO, "clear", forbidden)
    monkeypatch.setattr(SplitRowDAO, "all_rows", forbidden)
    monkeypatch.setattr(SplitRowDAO, "replace_for_record", forbidden)
    return attempts


def test_cloud_master_recognition_entrypoints_never_open_local_flow_dao(
    tmp_path, monkeypatch
) -> None:
    import costflow.master_data_sync as master_sync

    db = _database(tmp_path, cloud=True)
    attempts = _forbid_local_storage(db, monkeypatch)

    def forbidden_master_dao(*_args, **_kwargs):
        attempts.append("master FlowTransactionDAO")
        raise AssertionError("cloud recognition reached local flow DAO")

    monkeypatch.setattr(master_sync, "FlowTransactionDAO", forbidden_master_dao, raising=False)
    service = FlowRecognitionService.from_indexes(ProjectIndex([]), VendorIndex([]))

    assert recognize_vendors_if_missing(db, VendorIndex([])) == 0
    assert service.recognize_flow_transactions(db) == []
    assert service.recognize_and_persist_all(db) == {}
    assert attempts == []


def test_cloud_startup_split_cache_hydrate_persist_and_invalidate_are_noops(
    tmp_path, monkeypatch
) -> None:
    db = _database(tmp_path, cloud=True)
    attempts = _forbid_local_storage(db, monkeypatch)
    engine = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
    cache = SplitCacheService(db)

    status = cache.status(SQLITE_FLOW_SOURCE)
    assert status.fresh is False and status.fingerprint == ""
    assert cache.cached_fingerprint(SQLITE_FLOW_SOURCE) == ""
    assert cache.persisted_row_count() == 0
    assert cache.try_hydrate(engine, []) == 0
    assert cache.load_all() == []
    assert cache.store_all(SQLITE_FLOW_SOURCE, "ignored", engine) == 0
    assert cache.user_modified_record_ids() == set()
    cache.finalize_incremental(SQLITE_FLOW_SOURCE, "ignored", engine)
    cache.finalize_recognition_realign(SQLITE_FLOW_SOURCE, "ignored", engine)
    assert cache.update_for_records(SQLITE_FLOW_SOURCE, engine, [1]) == 0
    assert cache.replace_record_rows(engine, [1]) == 0
    cache.invalidate(SQLITE_FLOW_SOURCE)
    assert cache.clear_auto_rows() == 0

    assert build_legacy_seq_to_source_row(db) == {}
    assert flow_record_key_to_id(db) == {}
    assert compute_source_revision(db, SQLITE_FLOW_SOURCE) == ""
    assert flow_record_key_map(db) == {}
    assert record_ids_for_sources(db, ["speed_lark"]) == set()
    invalidate_source_split_cache(db)
    assert invalidate_split_rows_for_record_keys(db, ["cloud-key"]) == 0
    assert persist_engine_splits(db, engine) == 0
    assert attempts == []


def test_real_business_api_import_invalidation_does_not_touch_split_cache_storage(
    tmp_path, monkeypatch
) -> None:
    db = _database(tmp_path, cloud=True)
    attempts = _forbid_local_storage(db, monkeypatch)

    BusinessApiFileImportAdapter(db, None)._invalidate_caches()

    assert attempts == []


def test_explicit_business_api_disable_preserves_legacy_recognition_and_mapping(tmp_path) -> None:
    db = _database(tmp_path, cloud=False)
    dao = FlowTransactionDAO(db)
    dao.replace_source(
        "speed_lark",
        [
            {
                "record_key": "legacy-recovery-1",
                "source_key": "speed_lark",
                "source_row": 1,
                "request_no": "REQ-1",
                "sw_project_addr": "Alpha Project",
                "payee": "Supply Co",
                "imported_at": 1,
                "updated_at": 1,
            }
        ],
    )
    service = FlowRecognitionService.from_indexes(
        ProjectIndex([Project("P-ALPHA", "Alpha Project")]),
        VendorIndex([Vendor("V-SUPPLY", "Supply Co")]),
    )

    results = service.recognize_flow_transactions(db)

    assert len(results) == 1
    assert flow_record_key_to_id(db)["legacy-recovery-1"] > 0
    assert compute_source_revision(db, SQLITE_FLOW_SOURCE)
    row = dao.all_rows()[0]
    assert row["recognized_project_id"] == "P-ALPHA"
    assert row["recognized_vendor_id"] == "V-SUPPLY"


def test_b5b4_leaves_only_project_views_authority_findings() -> None:
    from scripts.phase9_runtime_authority_audit import build_runtime_authority_report

    root = Path(__file__).resolve().parents[1]
    report = build_runtime_authority_report(root)

    assert len(report.local_raw_source_findings) == 10
    assert {finding.path for finding in report.local_raw_source_findings} == {
        "costflow/services/project_views.py"
    }
