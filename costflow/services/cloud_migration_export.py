"""One-time SQLite export bundle for full-cloud migration."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from ..db import Database
from ..paths import diagnostics_dir
from .cloud_migration_readiness import build_cloud_migration_readiness

EXPORTABLE_CLASSES = {
    "cloud_authoritative_now",
    "future_cloud_authoritative",
    "migration_required_user_data",
}
BUNDLE_KINDS = {"inventory", "comparison"}

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_.-]+")


@dataclass(frozen=True)
class ExportedTable:
    table_name: str
    classification: str
    cloud_target: str
    row_count: int
    file_name: str
    sha256: str


@dataclass(frozen=True)
class CloudMigrationExportBundle:
    directory: str
    manifest_path: str
    generated_at: str
    database_path: str
    schema_version: int
    bundle_kind: str
    machine_label: str
    exported_table_count: int
    exported_row_count: int
    readiness_summary: dict[str, Any]
    tables: tuple[ExportedTable, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "directory": self.directory,
            "manifest_path": self.manifest_path,
            "generated_at": self.generated_at,
            "database_path": self.database_path,
            "schema_version": self.schema_version,
            "bundle_kind": self.bundle_kind,
            "machine_label": self.machine_label,
            "exported_table_count": self.exported_table_count,
            "exported_row_count": self.exported_row_count,
            "readiness_summary": dict(self.readiness_summary),
            "tables": [asdict(table) for table in self.tables],
        }


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _safe_file_stem(table_name: str) -> str:
    value = _SAFE_NAME_RE.sub("_", table_name.strip())
    return value or "table"


def _json_safe(value: Any) -> Any:
    if isinstance(value, bytes):
        return {"__bytes_hex__": value.hex()}
    return value


def _row_to_dict(row: Any) -> dict[str, Any]:
    keys = row.keys() if hasattr(row, "keys") else []
    return {str(key): _json_safe(row[key]) for key in keys}


def write_cloud_migration_export_bundle(
    db: Database,
    *,
    database_path: str = "",
    root: str | None = None,
    output_dir: str | None = None,
    timestamp: str | None = None,
    bundle_kind: str = "inventory",
    machine_label: str = "",
    include_empty: bool = False,
) -> CloudMigrationExportBundle:
    normalized_bundle_kind = str(bundle_kind or "inventory").strip() or "inventory"
    if normalized_bundle_kind not in BUNDLE_KINDS:
        raise ValueError(
            f"bundle_kind must be one of {sorted(BUNDLE_KINDS)}, got {normalized_bundle_kind!r}"
        )
    report = build_cloud_migration_readiness(db, database_path=database_path)
    stamp = timestamp or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    base_dir = output_dir or os.path.join(diagnostics_dir(root), f"cloud_migration_export_{stamp}")
    tables_dir = os.path.join(base_dir, "tables")
    os.makedirs(tables_dir, exist_ok=True)

    exported: list[ExportedTable] = []
    total_rows = 0
    for table in report.tables:
        if table.classification not in EXPORTABLE_CLASSES:
            continue
        if table.row_count == 0 and not include_empty:
            continue
        file_name = f"{_safe_file_stem(table.table_name)}.jsonl"
        file_path = os.path.join(tables_dir, file_name)
        digest = hashlib.sha256()
        written_rows = 0
        with open(file_path, "w", encoding="utf-8", newline="\n") as handle:
            for row in db.fetchall_ro(f"select * from {_ident(table.table_name)}"):
                payload = json.dumps(_row_to_dict(row), ensure_ascii=False, sort_keys=True)
                line = payload + "\n"
                encoded = line.encode("utf-8")
                digest.update(encoded)
                handle.write(line)
                written_rows += 1
        exported.append(
            ExportedTable(
                table_name=table.table_name,
                classification=table.classification,
                cloud_target=table.recommended_cloud_target,
                row_count=written_rows,
                file_name=os.path.join("tables", file_name),
                sha256=digest.hexdigest(),
            )
        )
        total_rows += written_rows

    bundle = CloudMigrationExportBundle(
        directory=base_dir,
        manifest_path=os.path.join(base_dir, "manifest.json"),
        generated_at=report.generated_at,
        database_path=database_path,
        schema_version=report.schema_version,
        bundle_kind=normalized_bundle_kind,
        machine_label=str(machine_label or "").strip(),
        exported_table_count=len(exported),
        exported_row_count=total_rows,
        readiness_summary=dict(report.summary),
        tables=tuple(exported),
    )
    with open(bundle.manifest_path, "w", encoding="utf-8") as handle:
        json.dump(bundle.to_dict(), handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    return bundle
