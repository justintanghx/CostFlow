"""Legacy local master-to-flow recognition for explicit recovery sessions."""

from __future__ import annotations

from dataclasses import replace

from costflow.master_data_sync import _protected_vendor, _recognize_vendor
from costflow.services.supplier_directory import supplier_resolver_from_index
from costflow.services.supplier_identity import unlisted_supplier_captions


def _source_rows(db):
    from costflow.db import CellStateDAO, FlowTransactionDAO
    from costflow.loader import stable_record_id_from_flow_row

    rows = FlowTransactionDAO(db).all_rows()
    overrides = {(rid, col): ov.value for (rid, col), ov in CellStateDAO(db).all_overrides().items()
                 if ov.is_user_modified and col in ("recognized_vendor_name", "recognized_vendor_id")}
    if overrides:
        for i, row in enumerate(rows):
            rid = stable_record_id_from_flow_row(row, fallback_index=i)
            if (rid, "recognized_vendor_name") in overrides or (rid, "recognized_vendor_id") in overrides:
                row.update(recognized_vendor_id=overrides.get((rid, "recognized_vendor_id"), ""),
                           recognized_vendor_name=overrides.get((rid, "recognized_vendor_name"), ""),
                           recognized_vendor_state="user")
    return rows


def recognize_vendors_if_missing(
    db,
    vendor_index,
    *,
    batch_size: int = 2000,
    should_abort=None,
) -> int:
    from costflow.db import FlowTransactionDAO

    dao = FlowTransactionDAO(db)
    resolver = supplier_resolver_from_index(vendor_index)
    pending = []
    for row in _source_rows(db):
        if should_abort is not None and should_abort():
            return 0
        if not _protected_vendor(row):
            pending.append((row, _recognize_vendor(row, resolver)))
    captions = unlisted_supplier_captions(v.vendor_name for _, v in pending if not v.vendor_id)
    done = 0
    batch_size = max(1, batch_size)
    for start in range(0, len(pending), batch_size):
        if should_abort is not None and should_abort():
            break
        with db.transaction():
            for row, resolution in pending[start : start + batch_size]:
                record_key = str(row.get("record_key") or "").strip()
                if not record_key:
                    continue
                name = resolution.vendor_name
                if not resolution.vendor_id:
                    name = captions.get(name, name)
                if (row.get("recognized_vendor_id"), row.get("recognized_vendor_name"),
                    row.get("recognized_vendor_state"), row.get("recognized_vendor_method"),
                    row.get("recognized_vendor_score")) == (
                        resolution.vendor_id, name, resolution.state, resolution.method, resolution.score):
                    continue
                dao.update_vendor_recognition(
                    record_key,
                    vendor_id=resolution.vendor_id,
                    vendor_name=name,
                    state=resolution.state,
                    method=resolution.method,
                    score=resolution.score,
                )
                done += 1
    return done


def recognize_flow_transactions(service, db) -> list:
    return _recognize_and_persist(service, db)


def recognize_and_persist_all(
    service,
    db,
    *,
    progress=None,
    should_abort=None,
    batch_size: int = 2000,
) -> dict[str, int]:
    from collections import Counter

    results = _recognize_and_persist(service, db, progress=progress, should_abort=should_abort, batch_size=batch_size)
    return dict(Counter(f"project_{result.project.state}" for result in results))


def _recognize_and_persist(service, db, *, progress=None, should_abort=None, batch_size=2000):
    from costflow.db import FlowTransactionDAO

    dao = FlowTransactionDAO(db)
    rows = _source_rows(db)
    total = len(rows)
    results = []
    for idx, row in enumerate(rows):
        if should_abort is not None and should_abort():
            break
        result = service.recognize_row(row)
        if result.record_key:
            results.append(result)
        if progress is not None and (idx % 500 == 0 or idx == total - 1):
            progress(idx + 1, total)

    captions = unlisted_supplier_captions(
        r.vendor.vendor_name for r in results
        if not r.vendor.vendor_id and r.vendor.state not in ("manual", "user")
    )
    persisted = []
    batch_size = max(1, batch_size)
    for start in range(0, len(results), batch_size):
        if should_abort is not None and should_abort():
            break
        chunk = results[start : start + batch_size]
        with db.transaction():
            for result in chunk:
                dao.update_project_recognition(
                    result.record_key,
                    project_id=result.project.project_id,
                    project_name=result.project.project_name,
                    state=result.project.state,
                    method=result.project.method,
                    score=result.project.score,
                )
                vendor = result.vendor
                if vendor.state in ("manual", "user"):
                    persisted.append(result)
                    continue
                if not vendor.vendor_id and vendor.vendor_name in captions:
                    result = replace(result, vendor=replace(vendor, vendor_name=captions[vendor.vendor_name]))
                dao.update_vendor_recognition(
                    result.record_key,
                    vendor_id=result.vendor.vendor_id,
                    vendor_name=result.vendor.vendor_name,
                    state=result.vendor.state,
                    method=result.vendor.method,
                    score=result.vendor.score,
                )
                persisted.append(result)
    return persisted
