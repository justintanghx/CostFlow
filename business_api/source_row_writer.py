"""Shared source row normalization and UPSERT for every import entry."""


async def write_source_rows(
    cur, rows, *, source_key, source_batch_id, next_revision, current_ts, prefer_copy=False
):
    from psycopg.types.json import Jsonb

    from .postgres_repository import (
        FLOW_TRANSACTION_COLUMNS,
        _copy_source_import_rows,
        _flow_float,
        _flow_int,
        _flow_raw_json_payload,
        _flow_text,
        execute_values,
        record_id_for_key,
    )

    affected_record_keys = []
    # Each bounded batch is one UPSERT statement. Import planning
    # has already retained the last row for each source identity.
    source_upsert_sql = """
            insert into source_transactions(
                source_key,
                record_key,
                flow_type,
                request_no,
                status,
                desc_project,
                has_attachment,
                url,
                attachment_count,
                desc_reason,
                desc_details,
                desc_cost_code,
                sw_cost_code,
                payer,
                payee,
                amount,
                flow_split_amount,
                sw_split_amount,
                d_door_numbers,
                fg_door_numbers,
                desc_project_addr,
                sw_project_addr,
                split_row_type,
                split_basis,
                remark,
                source_artifact_path,
                source_sheet,
                source_row,
                source_record_id,
                imported_at,
                updated_at,
                raw_json,
                source_batch_id,
                revision,
                is_deleted,
                deleted_at
            )
            values {values}
            on conflict(source_key,record_key) do update set
                flow_type=excluded.flow_type,
                request_no=excluded.request_no,
                status=excluded.status,
                desc_project=excluded.desc_project,
                has_attachment=excluded.has_attachment,
                url=excluded.url,
                attachment_count=excluded.attachment_count,
                desc_reason=excluded.desc_reason,
                desc_details=excluded.desc_details,
                desc_cost_code=excluded.desc_cost_code,
                sw_cost_code=excluded.sw_cost_code,
                payer=excluded.payer,
                payee=excluded.payee,
                amount=excluded.amount,
                flow_split_amount=excluded.flow_split_amount,
                sw_split_amount=excluded.sw_split_amount,
                d_door_numbers=excluded.d_door_numbers,
                fg_door_numbers=excluded.fg_door_numbers,
                desc_project_addr=excluded.desc_project_addr,
                sw_project_addr=excluded.sw_project_addr,
                split_row_type=excluded.split_row_type,
                split_basis=excluded.split_basis,
                remark=excluded.remark,
                source_artifact_path=excluded.source_artifact_path,
                source_sheet=excluded.source_sheet,
                source_row=excluded.source_row,
                source_record_id=excluded.source_record_id,
                imported_at=excluded.imported_at,
                updated_at=excluded.updated_at,
                raw_json=excluded.raw_json,
                source_batch_id=excluded.source_batch_id,
                revision=excluded.revision,
                is_deleted=0,
                deleted_at=null
            """
    source_value_template = "(" + ",".join(["%s"] * 34) + ",0,null)"

    def source_rows():
        for import_row in rows:
            record_key = str(import_row.get("record_key") or "").strip()
            if not record_key:
                continue
            normalized = {name: import_row.get(name) for name in FLOW_TRANSACTION_COLUMNS}
            normalized["record_key"] = record_key
            normalized["source_key"] = source_key
            normalized["updated_at"] = normalized.get("updated_at") or current_ts
            normalized["imported_at"] = normalized.get("imported_at") or current_ts
            raw_json = _flow_raw_json_payload(normalized.get("raw_json"), import_row)
            values = (
                source_key,
                record_key,
                _flow_text(normalized.get("flow_type")),
                _flow_text(normalized.get("request_no")),
                _flow_text(normalized.get("status")),
                _flow_text(normalized.get("desc_project")),
                _flow_text(normalized.get("has_attachment")),
                _flow_text(normalized.get("url")),
                _flow_text(normalized.get("attachment_count")),
                _flow_text(normalized.get("desc_reason")),
                _flow_text(normalized.get("desc_details")),
                _flow_text(normalized.get("desc_cost_code")),
                _flow_text(normalized.get("sw_cost_code")),
                _flow_text(normalized.get("payer")),
                _flow_text(normalized.get("payee")),
                _flow_text(normalized.get("amount")),
                _flow_text(normalized.get("flow_split_amount")),
                _flow_text(normalized.get("sw_split_amount")),
                _flow_text(normalized.get("d_door_numbers")),
                _flow_text(normalized.get("fg_door_numbers")),
                _flow_text(normalized.get("desc_project_addr")),
                _flow_text(normalized.get("sw_project_addr")),
                _flow_text(normalized.get("split_row_type")),
                _flow_text(normalized.get("split_basis")),
                _flow_text(normalized.get("remark")),
                _flow_text(normalized.get("source_artifact_path")),
                _flow_text(normalized.get("source_sheet")),
                _flow_int(normalized.get("source_row")),
                _flow_text(normalized.get("source_record_id"))
                or str(record_id_for_key(record_key)),
                _flow_float(normalized.get("imported_at"), current_ts),
                _flow_float(normalized.get("updated_at"), current_ts),
                Jsonb(raw_json),
                source_batch_id,
                next_revision,
            )
            affected_record_keys.append(record_key)
            yield values

    if rows and (prefer_copy or len(rows) >= 1000):
        await _copy_source_import_rows(cur, source_upsert_sql, source_rows())
    else:
        source_rows_batch = []
        for values in source_rows():
            source_rows_batch.append(values)
            if len(source_rows_batch) == 100:
                await execute_values(
                    cur, source_upsert_sql, source_rows_batch, template=source_value_template
                )
                source_rows_batch.clear()
        if source_rows_batch:
            await execute_values(
                cur, source_upsert_sql, source_rows_batch, template=source_value_template
            )

    return affected_record_keys
