"""Legacy local master-to-flow recognition for explicit recovery sessions."""

from __future__ import annotations


def recognize_vendors_if_missing(
    db,
    vendor_index,
    *,
    batch_size: int = 2000,
    should_abort=None,
) -> int:
    from costflow.db import FlowTransactionDAO
    from costflow.project_map import VendorResolver

    try:
        row = db.fetchone(
            "SELECT COUNT(*) AS n FROM flow_transactions "
            "WHERE COALESCE(recognized_vendor_state, '') = ''"
        )
    except Exception:
        return 0
    if not row or not int(row["n"] or 0):
        return 0
    dao = FlowTransactionDAO(db)
    resolver = VendorResolver(vendor_index)
    pending = [
        row
        for row in dao.all_rows()
        if not str(row.get("recognized_vendor_state") or "").strip()
    ]
    done = 0
    for start in range(0, len(pending), max(1, batch_size)):
        if should_abort is not None and should_abort():
            break
        with db.transaction():
            for row in pending[start : start + batch_size]:
                record_key = str(row.get("record_key") or "").strip()
                if not record_key:
                    continue
                payee = str(row.get("payee") or row.get("flow_payee") or "").strip()
                resolution = resolver.resolve(payee)
                dao.update_vendor_recognition(
                    record_key,
                    vendor_id=resolution.vendor_id,
                    vendor_name=resolution.vendor_name,
                    state=resolution.state,
                    method=resolution.method,
                    score=resolution.score,
                )
                done += 1
    return done


def recognize_flow_transactions(service, db) -> list:
    from costflow.db import FlowTransactionDAO

    dao = FlowTransactionDAO(db)
    results = []
    for row in dao.all_rows():
        result = service.recognize_row(row)
        if not result.record_key:
            continue
        dao.update_project_recognition(
            result.record_key,
            project_id=result.project.project_id,
            project_name=result.project.project_name,
            state=result.project.state,
            method=result.project.method,
            score=result.project.score,
        )
        dao.update_vendor_recognition(
            result.record_key,
            vendor_id=result.vendor.vendor_id,
            vendor_name=result.vendor.vendor_name,
            state=result.vendor.state,
            method=result.vendor.method,
            score=result.vendor.score,
        )
        results.append(result)
    return results


def recognize_and_persist_all(
    service,
    db,
    *,
    progress=None,
    should_abort=None,
    batch_size: int = 2000,
) -> dict[str, int]:
    from costflow.db import FlowTransactionDAO

    dao = FlowTransactionDAO(db)
    rows = dao.all_rows()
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

    counts: dict[str, int] = {}
    for start in range(0, len(results), max(1, batch_size)):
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
                dao.update_vendor_recognition(
                    result.record_key,
                    vendor_id=result.vendor.vendor_id,
                    vendor_name=result.vendor.vendor_name,
                    state=result.vendor.state,
                    method=result.vendor.method,
                    score=result.vendor.score,
                )
                key = f"project_{result.project.state}"
                counts[key] = counts.get(key, 0) + 1
    return counts
