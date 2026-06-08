"""主数据「为空时」从 inputs/ 默认 Excel 一次性播种(owner 2026-06-07)。

DB 为准: 只在 cloud_project_master / cloud_vendor_master 都为空时播种, 已有数据不覆盖。
"""

from __future__ import annotations


def _write_seed(idir, name="master_data_seed.xlsx"):
    from openpyxl import Workbook

    wb = Workbook()
    wb.remove(wb.active)
    wp = wb.create_sheet("Project")
    wp.append(["Project ID", "Name"])
    wp.append(["S0001", "300 Redding Road"])
    wp.append(["S0002", "4146 Mitzi Dr"])
    wv = wb.create_sheet("Vendor")
    wv.append(["Vendor ID", "Vendor Name"])
    wv.append(["VEN-1", "Acme Co"])
    wv.append(["VEN-2", "Beta LLC"])
    path = idir / name
    wb.save(str(path))
    return path


def test_seed_master_data_if_empty_populates_then_is_idempotent(tmp_path):
    from costflow.db import Database, MasterDataMirrorDAO
    from costflow.master_data_sync import seed_master_data_if_empty

    idir = tmp_path / "inputs"
    idir.mkdir()
    _write_seed(idir)

    db = Database(str(tmp_path / "seed.db"))
    try:
        dao = MasterDataMirrorDAO(db)
        assert dao.project_count("local") == 0 and dao.vendor_count("local") == 0
        # 为空 → 播种。
        assert seed_master_data_if_empty(db, str(idir)) is True
        assert dao.project_count("local") == 2
        assert dao.vendor_count("local") == 2
        # 已有数据 → 不再播种(DB 为准, 不覆盖)。
        assert seed_master_data_if_empty(db, str(idir)) is False
    finally:
        db.close()


def test_seed_skipped_without_seed_file(tmp_path):
    from costflow.db import Database
    from costflow.master_data_sync import seed_master_data_if_empty

    db = Database(str(tmp_path / "noseed.db"))
    try:
        # inputs 里没有任何默认主数据文件 → 不播种, 安全返回 False。
        assert seed_master_data_if_empty(db, str(tmp_path)) is False
    finally:
        db.close()


def test_hydrate_recognition_refreshes_stale_records(tmp_path):
    # 首加载顺序: records 在 recognize_vendors_if_missing 写库前构建 → derived 空。
    # hydrate_recognition_from_db 必须让内存 records 反映 DB 识别(否则供应商视角全"无法对应")。
    from costflow.db import Database, FlowTransactionDAO
    from costflow.loader import hydrate_recognition_from_db
    from costflow.schema import Record

    db = Database(str(tmp_path / "hydrate.db"))
    try:
        dao = FlowTransactionDAO(db)
        dao.replace_source(
            "speed_lark",
            [
                {
                    "source_key": "speed_lark",
                    "record_key": "speed_lark:request:R1",
                    "request_no": "R1",
                    "payee": "Home Depot",
                    "amount": 100.0,
                }
            ],
        )
        dao.update_vendor_recognition(
            "speed_lark:request:R1",
            vendor_id="VEN-0011",
            vendor_name="Home Depot",
            state="confirmed",
            method="exact_name",
            score=1.0,
        )
        rec = Record(
            record_id=1,
            excel_row=2,
            raw={},
            effective={},
            record_key="speed_lark:request:R1",
            derived={},
        )
        assert hydrate_recognition_from_db(db, [rec]) == 1
        assert rec.derived.get("recognized_vendor_id") == "VEN-0011"
        assert rec.derived.get("recognized_vendor_name") == "Home Depot"
        assert rec.derived.get("recognized_vendor_state") == "confirmed"
    finally:
        db.close()


def test_resolve_master_indexes_seeds_when_empty(tmp_path):
    from costflow.db import Database
    from costflow.master_data_sync import resolve_master_indexes

    idir = tmp_path / "inputs"
    idir.mkdir()
    _write_seed(idir)
    db = Database(str(tmp_path / "resolve.db"))
    try:
        projects, vendors = resolve_master_indexes(db, "", str(idir))
        assert len(projects.all) == 2
        assert len(vendors.all) == 2
    finally:
        db.close()
