"""Verify cloud-migration export bundle integrity from its manifest."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from ..paths import diagnostics_dir

VALID_BUNDLE_KINDS = {"inventory", "comparison"}
CANONICAL_TEXT_SUFFIXES = {".json", ".jsonl"}


def canonical_file_sha256(path: str | os.PathLike[str]) -> str:
    """Hash fixture text after LF normalization; binary inputs retain exact bytes."""
    source = os.fspath(path)
    with open(source, "rb") as handle:
        raw = handle.read()
    if os.path.splitext(source)[1].lower() in CANONICAL_TEXT_SUFFIXES:
        raw = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return hashlib.sha256(raw).hexdigest()


def _canonical_text_line_count(path: str) -> int:
    with open(path, "rb") as handle:
        raw = handle.read().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return raw.count(b"\n") + int(bool(raw) and not raw.endswith(b"\n"))


@dataclass(frozen=True)
class BundleTableVerification:
    table_name: str
    file_name: str
    file_exists: bool
    manifest_row_count: int
    actual_row_count: int
    manifest_sha256: str
    actual_sha256: str
    ok: bool
    issues: tuple[str, ...]


@dataclass(frozen=True)
class CloudMigrationBundleVerification:
    generated_at: str
    manifest_path: str
    bundle_kind: str
    machine_label: str
    ok: bool
    issues: tuple[str, ...]
    tables_checked: int
    tables_ok: int
    table_results: tuple[BundleTableVerification, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "manifest_path": self.manifest_path,
            "bundle_kind": self.bundle_kind,
            "machine_label": self.machine_label,
            "ok": self.ok,
            "issues": list(self.issues),
            "tables_checked": self.tables_checked,
            "tables_ok": self.tables_ok,
            "table_results": [asdict(item) for item in self.table_results],
        }


def verify_cloud_migration_bundle(manifest_path: str) -> CloudMigrationBundleVerification:
    payload = _load_json_object(manifest_path)
    bundle_kind = str(payload.get("bundle_kind") or "").strip()
    machine_label = str(payload.get("machine_label") or "").strip()
    raw_tables = payload.get("tables")
    if not isinstance(raw_tables, list):
        raise ValueError("bundle manifest is missing the tables list")
    base_dir = os.path.dirname(os.path.abspath(manifest_path))

    issues: list[str] = []
    if bundle_kind not in VALID_BUNDLE_KINDS:
        issues.append(
            f"bundle_kind must be one of {sorted(VALID_BUNDLE_KINDS)}, got {bundle_kind or '-'}"
        )

    table_results: list[BundleTableVerification] = []
    for row in raw_tables:
        if not isinstance(row, dict):
            issues.append("manifest contains a non-object table entry")
            continue
        table_name = str(row.get("table_name") or "").strip()
        file_name = str(row.get("file_name") or "").strip()
        if not table_name:
            issues.append("manifest contains a table entry without table_name")
            continue
        if not file_name:
            table_results.append(
                BundleTableVerification(
                    table_name=table_name,
                    file_name=file_name,
                    file_exists=False,
                    manifest_row_count=int(row.get("row_count") or 0),
                    actual_row_count=0,
                    manifest_sha256=str(row.get("sha256") or ""),
                    actual_sha256="",
                    ok=False,
                    issues=("missing file_name in manifest",),
                )
            )
            continue
        table_results.append(_verify_table_row(base_dir, row, table_name=table_name, file_name=file_name))

    tables_ok = sum(1 for item in table_results if item.ok)
    issues.extend(
        f"{item.table_name}: {'; '.join(item.issues)}"
        for item in table_results
        if not item.ok
    )
    return CloudMigrationBundleVerification(
        generated_at=datetime.now(UTC).isoformat(),
        manifest_path=os.path.abspath(manifest_path),
        bundle_kind=bundle_kind,
        machine_label=machine_label,
        ok=not issues,
        issues=tuple(issues),
        tables_checked=len(table_results),
        tables_ok=tables_ok,
        table_results=tuple(table_results),
    )


def render_cloud_migration_bundle_verification_markdown(
    report: CloudMigrationBundleVerification,
) -> str:
    lines = [
        "# Cloud Migration Bundle Verification",
        "",
        f"- Generated at: `{report.generated_at}`",
        f"- Manifest: `{report.manifest_path}`",
        f"- Bundle kind: `{report.bundle_kind or '-'}`",
        f"- Machine label: `{report.machine_label or '-'}`",
        f"- OK: `{'yes' if report.ok else 'no'}`",
        f"- Tables checked: `{report.tables_checked}`",
        f"- Tables OK: `{report.tables_ok}`",
    ]
    if report.issues:
        lines.extend(["", "## Issues", ""])
        for item in report.issues:
            lines.append(f"- {item}")
    lines.extend(
        [
            "",
            "## Table Results",
            "",
            "| Table | Exists | Manifest rows | Actual rows | OK | Issues |",
            "| --- | --- | ---: | ---: | --- | --- |",
        ]
    )
    for item in report.table_results:
        lines.append(
            "| "
            + " | ".join(
                [
                    f"`{item.table_name}`",
                    "`yes`" if item.file_exists else "`no`",
                    str(item.manifest_row_count),
                    str(item.actual_row_count),
                    "`yes`" if item.ok else "`no`",
                    item.issues[0] if item.issues else "-",
                ]
            )
            + " |"
        )
    return "\n".join(lines) + "\n"


def write_cloud_migration_bundle_verification_report(
    report: CloudMigrationBundleVerification,
    *,
    root: str | None = None,
    output_dir: str | None = None,
    timestamp: str | None = None,
) -> tuple[str, str]:
    stamp = timestamp or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    base_dir = output_dir or diagnostics_dir(root)
    os.makedirs(base_dir, exist_ok=True)
    json_path = os.path.join(base_dir, f"cloud_migration_bundle_verify_{stamp}.json")
    markdown_path = os.path.join(base_dir, f"cloud_migration_bundle_verify_{stamp}.md")
    with open(json_path, "w", encoding="utf-8") as handle:
        json.dump(report.to_dict(), handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    with open(markdown_path, "w", encoding="utf-8") as handle:
        handle.write(render_cloud_migration_bundle_verification_markdown(report))
    return json_path, markdown_path


def _verify_table_row(
    base_dir: str,
    row: dict[str, Any],
    *,
    table_name: str,
    file_name: str,
) -> BundleTableVerification:
    table_path = os.path.abspath(os.path.join(base_dir, file_name))
    manifest_row_count = int(row.get("row_count") or 0)
    manifest_sha256 = str(row.get("sha256") or "")
    if not os.path.isfile(table_path):
        return BundleTableVerification(
            table_name=table_name,
            file_name=file_name,
            file_exists=False,
            manifest_row_count=manifest_row_count,
            actual_row_count=0,
            manifest_sha256=manifest_sha256,
            actual_sha256="",
            ok=False,
            issues=("referenced table file is missing",),
        )

    actual_sha256 = canonical_file_sha256(table_path)
    actual_row_count = _canonical_text_line_count(table_path)
    issues: list[str] = []
    if actual_row_count != manifest_row_count:
        issues.append("row_count mismatch")
    if actual_sha256 != manifest_sha256:
        issues.append("sha256 mismatch")
    return BundleTableVerification(
        table_name=table_name,
        file_name=file_name,
        file_exists=True,
        manifest_row_count=manifest_row_count,
        actual_row_count=actual_row_count,
        manifest_sha256=manifest_sha256,
        actual_sha256=actual_sha256,
        ok=not issues,
        issues=tuple(issues),
    )


def _load_json_object(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise ValueError(f"expected JSON object at {path}")
    return payload
