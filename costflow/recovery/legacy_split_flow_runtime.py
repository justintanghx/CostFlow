"""Legacy local flow-source mapping for the persistent split cache."""

from __future__ import annotations

SQLITE_FLOW_SOURCE = "SQLite:flow_transactions"


def build_legacy_seq_to_source_row(db) -> dict[int, int]:
    from costflow.services import split_cache as runtime

    if not runtime._table_exists(db, "flow_transactions"):
        return {}
    out: dict[int, int] = {}
    seq = 0
    for row in db.fetchall_ro(
        """
        SELECT source_row, request_no FROM flow_transactions
        ORDER BY imported_at ASC, source_key ASC, source_row ASC, record_key ASC
        """
    ):
        if not runtime._flow_row_is_visible(row["request_no"]):
            continue
        try:
            source_row = int(row["source_row"] or 0)
        except (TypeError, ValueError):
            continue
        if source_row > 0:
            out[seq] = source_row
            seq += 1
    return out


def flow_record_key_to_id(db) -> dict[str, int]:
    from costflow.schema import record_id_for_key
    from costflow.services import split_cache as runtime

    out: dict[str, int] = {}
    if not runtime._table_exists(db, "flow_transactions"):
        return out
    for row in db.fetchall_ro("SELECT record_key FROM flow_transactions"):
        record_key = str(row["record_key"] or "").strip()
        if not record_key:
            continue
        record_id = record_id_for_key(record_key)
        if record_id > 0:
            out[record_key] = record_id
    return out


def compute_source_revision(db, source_path: str) -> str:
    from costflow.services import split_cache as runtime

    if not runtime.is_sqlite_source(source_path):
        return ""
    if not runtime._table_exists(db, "flow_transactions"):
        return ""
    row = db.fetchone_ro(
        "SELECT COUNT(*) AS n, COALESCE(MAX(imported_at), 0) AS imported_mx "
        "FROM flow_transactions"
    )
    flow_count = int(row["n"] or 0) if row else 0
    imported_mx = row["imported_mx"] if row else 0
    fp_hash = runtime._aggregate_fingerprint_hash(db)
    dict_fp = runtime._cost_code_dict_fingerprint(db)
    ledger_fp = runtime._contract_ledger_fingerprint(db)
    return (
        f"{runtime._SPLIT_ALGORITHM_VERSION}|sqlite|{flow_count}|{imported_mx}|"
        f"{fp_hash}|{dict_fp}|{ledger_fp}"
    )


def flow_record_key_map(db) -> dict[int, str]:
    from costflow.schema import record_id_for_key
    from costflow.services import split_cache as runtime

    if not runtime._table_exists(db, "flow_transactions"):
        return {}
    fp_row = db.fetchone_ro(
        "SELECT COUNT(*) AS n, COALESCE(MAX(updated_at), 0) AS mx FROM flow_transactions"
    )
    fingerprint = (int(fp_row["n"] or 0), fp_row["mx"]) if fp_row else (0, 0)
    cached = getattr(db, "_flow_record_key_map_cache", None)
    if cached is not None and cached[0] == fingerprint:
        return cached[1]
    out: dict[int, str] = {}
    for row in db.fetchall_ro("SELECT record_key FROM flow_transactions"):
        record_key = str(row["record_key"] or "").strip()
        if not record_key:
            continue
        record_id = record_id_for_key(record_key)
        if record_id > 0:
            out[record_id] = record_key
    db._flow_record_key_map_cache = fingerprint, out
    return out


def record_ids_for_sources(db, source_keys) -> set[int]:
    from costflow.schema import record_id_for_key
    from costflow.services import split_cache as runtime

    keys = [str(key).strip() for key in source_keys if str(key).strip()]
    if not keys or not runtime._table_exists(db, "flow_transactions"):
        return set()
    placeholders = ",".join("?" for _ in keys)
    out: set[int] = set()
    for row in db.fetchall_ro(
        f"SELECT record_key FROM flow_transactions WHERE source_key IN ({placeholders})",
        keys,
    ):
        record_key = str(row["record_key"] or "").strip()
        if not record_key:
            continue
        record_id = record_id_for_key(record_key)
        if record_id > 0:
            out.add(record_id)
    return out


def finalize_incremental(service, excel_path: str, fingerprint: str, engine) -> None:
    from costflow.services import split_cache as runtime

    try:
        if runtime._table_exists(service.db, "flow_transactions"):
            service.db.execute(
                "DELETE FROM split_rows WHERE is_user_modified=0 AND record_key != '' "
                "AND record_key NOT IN (SELECT record_key FROM flow_transactions)"
            )
    except Exception as exc:
        print(f"finalize orphan prune warning: {exc}")
    row_count = service.persisted_row_count()
    record_count = len(getattr(engine, "rows_by_record", {}) or {})
    service._meta.set(excel_path, fingerprint, row_count, record_count)
    runtime.clear_revision_cache(service.db)
