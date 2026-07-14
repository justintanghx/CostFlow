"""Transactional PostgreSQL target for the one-time 2.2.2 authority cutover.

The adapter stages each immutable bundle table in a temporary PostgreSQL table,
journals every insert/update/tombstone before touching authority rows, applies
the source set, and reads the persisted rows back for the caller's parity gate.
It never receives a DSN or opens a connection itself; the operator-only script
owns credentials and target selection.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator, Mapping
from datetime import UTC, datetime
from typing import Any

from costflow.services.full_cloud_cutover_apply import (
    CutoverApplyTablePlan,
    CutoverTargetTableResult,
    TargetTableSchema,
    canonical_target_rows_hash,
    cutover_parity_columns,
)

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _identifier(value: str) -> str:
    clean = str(value or "").strip()
    if not _IDENTIFIER_RE.fullmatch(clean):
        raise ValueError(f"unsafe PostgreSQL identifier: {clean!r}")
    return clean


def _quoted(value: str) -> str:
    return f'"{_identifier(value)}"'


def _mapping_row(row: Any) -> Mapping[str, Any]:
    if not isinstance(row, Mapping):
        raise TypeError("PostgreSQL cutover cursors must return mapping rows")
    return row


def load_target_schemas(
    connection: Any,
    table_names: Iterable[str],
) -> dict[str, TargetTableSchema]:
    """Read exact public-table columns, required fields and ordered PKs."""

    schemas: dict[str, TargetTableSchema] = {}
    for table_name in sorted({_identifier(name) for name in table_names}):
        with connection.cursor() as cursor:
            cursor.execute(
                """
                select column_name, is_nullable, column_default, is_identity, is_generated
                  from information_schema.columns
                 where table_schema = 'public' and table_name = %s
                 order by ordinal_position
                """,
                (table_name,),
            )
            column_rows = [_mapping_row(row) for row in cursor.fetchall()]
            cursor.execute(
                """
                select attribute.attname as column_name
                  from pg_catalog.pg_index index_definition
                  join pg_catalog.pg_class target
                    on target.oid = index_definition.indrelid
                  join pg_catalog.pg_namespace namespace
                    on namespace.oid = target.relnamespace
                  join lateral unnest(index_definition.indkey)
                    with ordinality as key(attnum, key_order) on true
                  join pg_catalog.pg_attribute attribute
                    on attribute.attrelid = target.oid
                   and attribute.attnum = key.attnum
                 where namespace.nspname = 'public'
                   and target.relname = %s
                   and index_definition.indisprimary
                 order by key.key_order
                """,
                (table_name,),
            )
            primary_key = tuple(
                str(_mapping_row(row)["column_name"]) for row in cursor.fetchall()
            )
        if not column_rows:
            continue
        columns = tuple(str(row["column_name"]) for row in column_rows)
        required = tuple(
            str(row["column_name"])
            for row in column_rows
            if str(row["is_nullable"]).upper() == "NO"
            and row["column_default"] is None
            and str(row["is_identity"]).upper() != "YES"
            and str(row["is_generated"]).upper() in {"", "NEVER"}
        )
        schemas[table_name] = TargetTableSchema(
            table_name=table_name,
            columns=columns,
            primary_key=primary_key,
            required_insert_columns=required,
        )
    return schemas


class PostgresCutoverTargetAdapter:
    """Operator-only, journaled implementation of ``CutoverTargetAdapter``."""

    def __init__(self, connection: Any, *, authoritative_org_id: str) -> None:
        self._connection = connection
        self._authoritative_org_id = str(authoritative_org_id or "").strip()
        if not self._authoritative_org_id:
            raise ValueError("authoritative_org_id is required")
        self._active_run_id = ""
        self._temporary_counter = 0

    def begin(
        self,
        *,
        cutover_run_id: str,
        manifest_sha256: str,
        source_sha256: str,
        operator_identity: str,
    ) -> None:
        if self._active_run_id:
            raise RuntimeError("a PostgreSQL cutover transaction is already active")
        clean_run_id = str(cutover_run_id or "").strip()
        if not clean_run_id:
            raise ValueError("cutover_run_id is required")
        detail = {
            "manifest_sha256": str(manifest_sha256 or "").strip().lower(),
            "source_sha256": str(source_sha256 or "").strip().lower(),
            "authoritative_org_id": self._authoritative_org_id,
        }
        with self._connection.cursor() as cursor:
            cursor.execute("set local extra_float_digits = 3")
            cursor.execute(
                "select pg_advisory_xact_lock(hashtextextended(%s, 0))",
                ("costflow:full-cloud-cutover",),
            )
            cursor.execute(
                """
                insert into public.business_cutover_runs(
                    cutover_run_id, source_manifest_hash, source_authority,
                    status, operator_identity, detail
                ) values (%s, %s, %s, 'applying', %s, %s::jsonb)
                """,
                (
                    clean_run_id,
                    detail["manifest_sha256"],
                    detail["source_sha256"],
                    str(operator_identity or "").strip(),
                    json.dumps(detail, ensure_ascii=False, sort_keys=True),
                ),
            )
        self._active_run_id = clean_run_id

    def apply_table(
        self,
        *,
        cutover_run_id: str,
        table: CutoverApplyTablePlan,
        rows: Iterable[dict[str, Any]],
    ) -> CutoverTargetTableResult:
        self._require_active_run(cutover_run_id)
        if table.status != "ready":
            raise ValueError(f"cutover table is not ready: {table.source_table}")
        target_table = _identifier(table.target_table)
        primary_key = tuple(_identifier(column) for column in table.primary_key)
        columns = cutover_parity_columns(table)
        if not primary_key or not columns:
            raise ValueError(f"cutover table has no writable identity: {target_table}")
        if table.cloud_absent_action == "tombstone" and "org_id" not in columns:
            raise ValueError(
                f"tombstone cutover requires organization scope: {target_table}"
            )

        temporary_table = self._next_temporary_table()
        self._create_temporary_table(temporary_table, target_table)
        staged_count = self._copy_rows(
            temporary_table,
            columns=columns,
            rows=rows,
        )
        if staged_count != table.selected_rows:
            raise RuntimeError(f"staged row count differs: {target_table}")
        self._assert_unique_primary_keys(temporary_table, primary_key, staged_count)
        self._journal_staged_rows(
            cutover_run_id=cutover_run_id,
            target_table=target_table,
            temporary_table=temporary_table,
            primary_key=primary_key,
        )
        self._upsert_staged_rows(
            target_table=target_table,
            temporary_table=temporary_table,
            columns=columns,
            primary_key=primary_key,
            bump_revision=(
                table.cloud_absent_action == "tombstone" and "revision" not in columns
            ),
        )
        tombstoned_rows = 0
        if table.cloud_absent_action == "tombstone":
            tombstoned_rows = self._tombstone_absent_rows(
                cutover_run_id=cutover_run_id,
                target_table=target_table,
                temporary_table=temporary_table,
                primary_key=primary_key,
            )
        self._record_applied_hashes(
            cutover_run_id=cutover_run_id,
            target_table=target_table,
            primary_key=primary_key,
            expected_rows=staged_count + tombstoned_rows,
        )
        verified_hash = canonical_target_rows_hash(
            self._iter_persisted_rows(
                target_table=target_table,
                temporary_table=temporary_table,
                columns=columns,
                primary_key=primary_key,
            ),
            primary_key=primary_key,
            columns=columns,
        )
        active_scope_rows = self._active_scope_rows(
            target_table=target_table,
            temporary_table=temporary_table,
            primary_key=primary_key,
            tombstone_scope=table.cloud_absent_action == "tombstone",
        )
        return CutoverTargetTableResult(
            source_table=table.source_table,
            target_table=target_table,
            upserted_rows=staged_count,
            tombstoned_rows=tombstoned_rows,
            active_scope_rows=active_scope_rows,
            verified_content_hash=verified_hash,
        )

    def finish(self, *, cutover_run_id: str) -> None:
        self._require_active_run(cutover_run_id)
        with self._connection.cursor() as cursor:
            cursor.execute(
                """
                update public.business_cutover_runs
                   set status = 'committed', committed_at = now()
                 where cutover_run_id = %s and status = 'applying'
                   and not exists (
                       select 1
                         from public.business_cutover_before_images journal
                        where journal.cutover_run_id = %s
                          and journal.applied_content_hash = ''
                   )
                """,
                (cutover_run_id, cutover_run_id),
            )
            if int(cursor.rowcount or 0) != 1:
                raise RuntimeError("cutover run state changed before commit")

    def commit(self) -> None:
        if not self._active_run_id:
            raise RuntimeError("no PostgreSQL cutover transaction is active")
        self._connection.commit()
        self._active_run_id = ""

    def rollback(self) -> None:
        self._connection.rollback()
        self._active_run_id = ""

    def _require_active_run(self, cutover_run_id: str) -> None:
        if not self._active_run_id or self._active_run_id != str(cutover_run_id):
            raise RuntimeError("cutover run does not own the active transaction")

    def _next_temporary_table(self) -> str:
        self._temporary_counter += 1
        return f"cf_cutover_stage_{self._temporary_counter}"

    def _create_temporary_table(self, temporary_table: str, target_table: str) -> None:
        sql = (
            f"create temporary table {_quoted(temporary_table)} "
            f"(like public.{_quoted(target_table)} including defaults) on commit drop"
        )
        with self._connection.cursor() as cursor:
            cursor.execute(sql)

    def _copy_rows(
        self,
        temporary_table: str,
        *,
        columns: tuple[str, ...],
        rows: Iterable[dict[str, Any]],
    ) -> int:
        clean_columns = tuple(_identifier(column) for column in columns)
        column_sql = ", ".join(_quoted(column) for column in clean_columns)
        sql = f"copy {_quoted(temporary_table)} ({column_sql}) from stdin"
        row_count = 0
        with self._connection.cursor() as cursor, cursor.copy(sql) as copy:
            for row in rows:
                if set(row) != set(clean_columns):
                    raise ValueError("transformed cutover row columns differ from its table plan")
                copy.write_row(tuple(self._copy_value(row[column]) for column in clean_columns))
                row_count += 1
        return row_count

    @staticmethod
    def _copy_value(value: Any) -> Any:
        if isinstance(value, (dict, list)):
            from psycopg.types.json import Jsonb

            return Jsonb(value)
        return value

    def _assert_unique_primary_keys(
        self,
        temporary_table: str,
        primary_key: tuple[str, ...],
        staged_count: int,
    ) -> None:
        key_sql = ", ".join(_quoted(column) for column in primary_key)
        distinct_expression = (
            _quoted(primary_key[0]) if len(primary_key) == 1 else f"({key_sql})"
        )
        with self._connection.cursor() as cursor:
            cursor.execute(
                f"select count(*) as total_rows, "
                f"count(distinct {distinct_expression}) as distinct_rows "
                f"from {_quoted(temporary_table)}"
            )
            result = _mapping_row(cursor.fetchone())
        if int(result["total_rows"]) != staged_count:
            raise RuntimeError("PostgreSQL stage row count changed")
        if int(result["distinct_rows"]) != staged_count:
            raise RuntimeError("PostgreSQL stage contains duplicate primary keys")

    @staticmethod
    def _join_predicate(left: str, right: str, primary_key: tuple[str, ...]) -> str:
        return " and ".join(
            f"{left}.{_quoted(column)} = {right}.{_quoted(column)}"
            for column in primary_key
        )

    @staticmethod
    def _primary_key_json(alias: str, primary_key: tuple[str, ...]) -> str:
        arguments = ", ".join(
            f"'{column}', {alias}.{_quoted(column)}" for column in primary_key
        )
        return f"jsonb_build_object({arguments})"

    def _journal_staged_rows(
        self,
        *,
        cutover_run_id: str,
        target_table: str,
        temporary_table: str,
        primary_key: tuple[str, ...],
    ) -> None:
        join = self._join_predicate("target", "stage", primary_key)
        key_json = self._primary_key_json("stage", primary_key)
        target_sql = f"public.{_quoted(target_table)}"
        stage_sql = _quoted(temporary_table)
        with self._connection.cursor() as cursor:
            cursor.execute(
                f"""
                insert into public.business_cutover_before_images(
                    cutover_run_id, target_table, target_primary_key,
                    action, before_image, before_content_hash
                )
                select %s, %s, {key_json}, 'update', to_jsonb(target),
                       encode(
                           sha256(convert_to(to_jsonb(target)::text, 'UTF8')),
                           'hex'
                       )
                  from {stage_sql} stage
                  join {target_sql} target on {join}
                """,
                (cutover_run_id, target_table),
            )
            cursor.execute(
                f"""
                insert into public.business_cutover_before_images(
                    cutover_run_id, target_table, target_primary_key,
                    action, before_image, before_content_hash
                )
                select %s, %s, {key_json}, 'insert', null, ''
                  from {stage_sql} stage
                  left join {target_sql} target on {join}
                 where target.{_quoted(primary_key[0])} is null
                """,
                (cutover_run_id, target_table),
            )

    def _upsert_staged_rows(
        self,
        *,
        target_table: str,
        temporary_table: str,
        columns: tuple[str, ...],
        primary_key: tuple[str, ...],
        bump_revision: bool,
    ) -> None:
        column_sql = ", ".join(_quoted(column) for column in columns)
        conflict_sql = ", ".join(_quoted(column) for column in primary_key)
        update_columns = tuple(column for column in columns if column not in primary_key)
        assignments = [
                f"{_quoted(column)} = excluded.{_quoted(column)}"
                for column in update_columns
        ]
        if bump_revision:
            assignments.append('"revision" = target."revision" + 1')
        action_sql = (
            "do update set " + ", ".join(assignments) if assignments else "do nothing"
        )
        with self._connection.cursor() as cursor:
            cursor.execute(
                f"insert into public.{_quoted(target_table)} as target ({column_sql}) "
                f"select {column_sql} from {_quoted(temporary_table)} "
                f"on conflict ({conflict_sql}) {action_sql}"
            )

    def _tombstone_absent_rows(
        self,
        *,
        cutover_run_id: str,
        target_table: str,
        temporary_table: str,
        primary_key: tuple[str, ...],
    ) -> int:
        join = self._join_predicate("target", "stage", primary_key)
        key_json = self._primary_key_json("target", primary_key)
        target_sql = f"public.{_quoted(target_table)}"
        stage_sql = _quoted(temporary_table)
        absent = (
            f"target.org_id = %s and coalesce(target.is_deleted, 0) = 0 "
            f"and not exists (select 1 from {stage_sql} stage where {join})"
        )
        with self._connection.cursor() as cursor:
            cursor.execute(
                f"""
                insert into public.business_cutover_before_images(
                    cutover_run_id, target_table, target_primary_key,
                    action, before_image, before_content_hash
                )
                select %s, %s, {key_json}, 'tombstone', to_jsonb(target),
                       encode(
                           sha256(convert_to(to_jsonb(target)::text, 'UTF8')),
                           'hex'
                       )
                  from {target_sql} target
                 where {absent}
                """,
                (cutover_run_id, target_table, self._authoritative_org_id),
            )
            cursor.execute(
                f"""
                update {target_sql} target
                   set is_deleted = 1,
                       deleted_at = coalesce(target.deleted_at, %s),
                       revision = target.revision + 1
                 where {absent}
                """,
                (
                    datetime.now(UTC).isoformat(),
                    self._authoritative_org_id,
                ),
            )
            return max(0, int(cursor.rowcount or 0))

    def _iter_persisted_rows(
        self,
        *,
        target_table: str,
        temporary_table: str,
        columns: tuple[str, ...],
        primary_key: tuple[str, ...],
    ) -> Iterator[dict[str, Any]]:
        column_sql = ", ".join(f"target.{_quoted(column)}" for column in columns)
        join = self._join_predicate("target", "stage", primary_key)
        with self._connection.cursor() as cursor:
            cursor.execute(
                f"select {column_sql} from public.{_quoted(target_table)} target "
                f"join {_quoted(temporary_table)} stage on {join}"
            )
            while True:
                batch = cursor.fetchmany(1000)
                if not batch:
                    break
                for row in batch:
                    yield dict(_mapping_row(row))

    def _record_applied_hashes(
        self,
        *,
        cutover_run_id: str,
        target_table: str,
        primary_key: tuple[str, ...],
        expected_rows: int,
    ) -> None:
        key_match = " and ".join(
            f"to_jsonb(target)->>'{column}' = "
            f"journal.target_primary_key->>'{column}'"
            for column in primary_key
        )
        with self._connection.cursor() as cursor:
            cursor.execute(
                f"""
                update public.business_cutover_before_images journal
                   set applied_content_hash = encode(
                       sha256(convert_to(to_jsonb(target)::text, 'UTF8')),
                       'hex'
                   )
                  from public.{_quoted(target_table)} target
                 where journal.cutover_run_id = %s
                   and journal.target_table = %s
                   and {key_match}
                """,
                (cutover_run_id, target_table),
            )
            if int(cursor.rowcount or 0) != expected_rows:
                raise RuntimeError(
                    f"cutover applied-image journal mismatch: {target_table}"
                )

    def _active_scope_rows(
        self,
        *,
        target_table: str,
        temporary_table: str,
        primary_key: tuple[str, ...],
        tombstone_scope: bool,
    ) -> int:
        if tombstone_scope:
            sql = (
                f"select count(*) as active_rows from public.{_quoted(target_table)} "
                "where org_id = %s and coalesce(is_deleted, 0) = 0"
            )
            params: tuple[Any, ...] = (self._authoritative_org_id,)
        else:
            join = self._join_predicate("target", "stage", primary_key)
            sql = (
                f"select count(*) as active_rows from public.{_quoted(target_table)} target "
                f"join {_quoted(temporary_table)} stage on {join}"
            )
            params = ()
        with self._connection.cursor() as cursor:
            cursor.execute(sql, params)
            return int(_mapping_row(cursor.fetchone())["active_rows"])


def rollback_committed_cutover(
    connection: Any,
    *,
    cutover_run_id: str,
    operator_identity: str,
) -> int:
    """Restore one committed run only when every target still matches its applied hash."""

    clean_run_id = str(cutover_run_id or "").strip()
    clean_operator = str(operator_identity or "").strip()
    if not clean_run_id or not clean_operator:
        raise ValueError("cutover_run_id and operator_identity are required")
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "select pg_advisory_xact_lock(hashtextextended(%s, 0))",
                ("costflow:full-cloud-cutover",),
            )
            cursor.execute(
                """
                select status
                  from public.business_cutover_runs
                 where cutover_run_id = %s
                 for update
                """,
                (clean_run_id,),
            )
            run = cursor.fetchone()
            if run is None or str(_mapping_row(run)["status"]) != "committed":
                raise RuntimeError("cutover run is not committed and rollback-eligible")
            cursor.execute(
                """
                select journal_sequence, target_table, target_primary_key, action,
                       before_image, before_content_hash, applied_content_hash
                  from public.business_cutover_before_images
                 where cutover_run_id = %s and restored_at is null
                 order by journal_sequence desc
                """,
                (clean_run_id,),
            )
            journals = [dict(_mapping_row(row)) for row in cursor.fetchall()]
        if not journals:
            raise RuntimeError("committed cutover has no unrestored before-image journal")

        for journal in journals:
            _verify_applied_journal_row(connection, journal)
        for journal in journals:
            _restore_journal_row(connection, clean_run_id, journal)

        with connection.cursor() as cursor:
            cursor.execute(
                """
                update public.business_cutover_runs
                   set status = 'rolled_back', rolled_back_at = now(),
                       detail = detail || jsonb_build_object(
                           'rollback_operator', %s,
                           'rollback_rows', %s
                       )
                 where cutover_run_id = %s and status = 'committed'
                """,
                (clean_operator, len(journals), clean_run_id),
            )
            if int(cursor.rowcount or 0) != 1:
                raise RuntimeError("cutover run state changed during rollback")
        connection.commit()
        return len(journals)
    except Exception:
        connection.rollback()
        raise


def _journal_mapping(value: Any, *, field: str) -> dict[str, Any]:
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, Mapping) or not value:
        raise ValueError(f"cutover journal {field} must be a non-empty object")
    return {str(key): item for key, item in value.items()}


def _journal_where(primary_key: dict[str, Any]) -> tuple[str, tuple[Any, ...]]:
    columns = tuple(_identifier(column) for column in primary_key)
    if any(primary_key[column] in (None, "") for column in columns):
        raise ValueError("cutover journal primary key contains an empty value")
    return (
        " and ".join(f"{_quoted(column)} = %s" for column in columns),
        tuple(primary_key[column] for column in columns),
    )


def _current_journal_hash(
    connection: Any,
    *,
    target_table: str,
    primary_key: dict[str, Any],
) -> str | None:
    where_sql, params = _journal_where(primary_key)
    with connection.cursor() as cursor:
        cursor.execute(
            f"select encode(sha256(convert_to(to_jsonb(target)::text, 'UTF8')), "
            f"'hex') as content_hash "
            f"from public.{_quoted(target_table)} target where {where_sql}",
            params,
        )
        row = cursor.fetchone()
    return None if row is None else str(_mapping_row(row)["content_hash"] or "")


def _verify_applied_journal_row(connection: Any, journal: Mapping[str, Any]) -> None:
    target_table = _identifier(str(journal.get("target_table") or ""))
    primary_key = _journal_mapping(journal.get("target_primary_key"), field="primary key")
    applied_hash = str(journal.get("applied_content_hash") or "").strip()
    if not applied_hash:
        raise RuntimeError("cutover journal has no applied content hash")
    if _current_journal_hash(
        connection,
        target_table=target_table,
        primary_key=primary_key,
    ) != applied_hash:
        raise RuntimeError(
            f"cutover target changed after commit; rollback refused: {target_table}"
        )


def _restore_journal_row(
    connection: Any,
    cutover_run_id: str,
    journal: Mapping[str, Any],
) -> None:
    target_table = _identifier(str(journal.get("target_table") or ""))
    primary_key = _journal_mapping(journal.get("target_primary_key"), field="primary key")
    action = str(journal.get("action") or "").strip()
    sequence = int(journal.get("journal_sequence") or 0)
    if action == "insert":
        where_sql, params = _journal_where(primary_key)
        with connection.cursor() as cursor:
            cursor.execute(
                f"delete from public.{_quoted(target_table)} where {where_sql}",
                params,
            )
            if int(cursor.rowcount or 0) != 1:
                raise RuntimeError(f"insert rollback row is missing: {target_table}")
        if _current_journal_hash(
            connection,
            target_table=target_table,
            primary_key=primary_key,
        ) is not None:
            raise RuntimeError(f"insert rollback did not delete target row: {target_table}")
    elif action in {"update", "tombstone"}:
        before_image = _journal_mapping(journal.get("before_image"), field="before image")
        for column, value in primary_key.items():
            if before_image.get(column) != value:
                raise RuntimeError("cutover before-image primary key mismatch")
        columns = tuple(_identifier(column) for column in before_image)
        column_sql = ", ".join(_quoted(column) for column in columns)
        placeholder_sql = ", ".join("%s" for _column in columns)
        conflict_sql = ", ".join(_quoted(column) for column in primary_key)
        update_columns = tuple(column for column in columns if column not in primary_key)
        assignment_sql = ", ".join(
            f"{_quoted(column)} = excluded.{_quoted(column)}" for column in update_columns
        )
        conflict_action = (
            f"do update set {assignment_sql}" if assignment_sql else "do nothing"
        )
        values = tuple(
            PostgresCutoverTargetAdapter._copy_value(before_image[column])
            for column in columns
        )
        with connection.cursor() as cursor:
            cursor.execute(
                f"insert into public.{_quoted(target_table)} ({column_sql}) "
                f"values ({placeholder_sql}) on conflict ({conflict_sql}) "
                f"{conflict_action}",
                values,
            )
        before_hash = str(journal.get("before_content_hash") or "").strip()
        if not before_hash or _current_journal_hash(
            connection,
            target_table=target_table,
            primary_key=primary_key,
        ) != before_hash:
            raise RuntimeError(f"cutover before-image restore hash failed: {target_table}")
    else:
        raise ValueError(f"unsupported cutover journal action: {action}")

    with connection.cursor() as cursor:
        cursor.execute(
            """
            update public.business_cutover_before_images
               set restored_at = now()
             where cutover_run_id = %s and journal_sequence = %s
               and restored_at is null
            """,
            (cutover_run_id, sequence),
        )
        if int(cursor.rowcount or 0) != 1:
            raise RuntimeError("cutover journal restore marker was not written")
