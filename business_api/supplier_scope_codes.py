"""Validate or refresh supplier defaults at write/job boundaries, never on reads."""

from costflow.services.supplier_scope_codes import parse_supplier_codes, suggest_supplier_codes

from .change_events import canonical_content_hash
from .flow_leaf_projection import _cost_code_index, _cost_code_index_from_rows, _cost_code_rows


async def supplier_codes(cur, value, *, manual):
    index = await _cost_code_index(cur)
    codes = parse_supplier_codes(value, index) if manual else suggest_supplier_codes(value, index)
    return "; ".join(codes)


async def supplier_import_defaults(cur, rows):
    if any(not str(row.get("vendor_name") or "").strip() for row in rows):
        raise ValueError("vendor_name_required")
    index = await _cost_code_index(cur)
    defaults = []
    for number, row in enumerate(rows, 1):
        supplied = str(row.get("scope_cost_codes") or "").strip()
        try:
            codes = (parse_supplier_codes(supplied, index) if supplied else
                     suggest_supplier_codes(str(row.get("scope_of_work") or ""), index))
        except ValueError as exc:
            raise ValueError(f"supplier_import_row_{row.get('source_row', number)}: {exc}") from exc
        defaults.append(("; ".join(codes), bool(supplied)))
    return defaults


async def refresh_automatic_supplier_codes(cur):
    """Persist only changed suggestions when a master-dependent job runs."""
    await cur.execute("select vendor_id,scope_of_work,scope_cost_codes,scope_codes_input_hash from cloud_vendor_master "
                      "where org_id=%s and coalesce(is_deleted,0)=0 and not scope_codes_manual",
                      ("local",))
    rows = await cur.fetchall()
    if not rows:
        return
    dictionary_rows = await _cost_code_rows(cur)
    dictionary_hash = canonical_content_hash(dictionary_rows)
    index = _cost_code_index_from_rows(dictionary_rows)
    updates = []
    for row in rows:
        scope = row.get("scope_of_work") or ""
        input_hash = canonical_content_hash(["supplier.scope.v1", dictionary_hash, scope])
        if input_hash == row["scope_codes_input_hash"]:
            continue
        codes = "; ".join(suggest_supplier_codes(scope, index))
        updates.append((codes, input_hash, "local", row["vendor_id"], scope, row["scope_codes_input_hash"]))
    if updates:
        await cur.executemany("update cloud_vendor_master set scope_cost_codes=%s,scope_codes_input_hash=%s "
                              "where org_id=%s and vendor_id=%s and not scope_codes_manual "
                              "and coalesce(scope_of_work,'')=%s and scope_codes_input_hash=%s",
                              updates)
