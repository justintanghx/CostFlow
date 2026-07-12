from __future__ import annotations

import json
import shutil
import sqlite3
from copy import deepcopy
from pathlib import Path

import pytest

from business_api.durable_history import (
    DEFAULT_HISTORY_SPECS,
    DeltaManifest,
    HistoryRecord,
    PostgresDurableTargetAdapter,
    SQLiteDurableSourceAdapter,
    classify_history,
    run_durable_delta,
)
from scripts.phase9_durable_delta import (
    _validate_nonproduction_baseline,
)
from scripts.phase9_durable_delta import (
    main as durable_delta_main,
)


class FixtureSource:
    def __init__(self, durable_rows, archive_rows):
        self.durable_rows = deepcopy(durable_rows)
        self.archive_rows = deepcopy(archive_rows)

    def extract_durable_rows(self, source_name: str):
        return deepcopy(self.durable_rows.get(source_name, []))

    def extract_archive_rows(self, source_name: str):
        return deepcopy(self.archive_rows.get(source_name, []))


class FixtureTarget:
    def __init__(self, initial=None):
        self.tables = deepcopy(initial or {})
        self.manifests: dict[str, DeltaManifest] = {}
        self.inserted_keys: list[str] = []
        self.commits = 0
        self.rollbacks = 0
        self._snapshot = None

    def begin(self):
        self._snapshot = (deepcopy(self.tables), deepcopy(self.manifests), list(self.inserted_keys))

    def fetch_records(self, spec, source_keys):
        wanted = set(source_keys)
        return tuple(
            record
            for key, record in self.tables.get(spec.target_name, {}).items()
            if key in wanted
        )

    def insert_missing(self, spec, records):
        table = self.tables.setdefault(spec.target_name, {})
        written = 0
        for record in records:
            if record.source_key not in table:
                table[record.source_key] = record
                self.inserted_keys.append(record.source_key)
                written += 1
        return written

    def upsert_manifest(self, manifest):
        key = manifest.manifest_key
        if self.manifests.get(key) == manifest:
            return 0
        self.manifests[key] = manifest
        return 1

    def commit(self):
        self.commits += 1
        self._snapshot = None

    def rollback(self):
        self.rollbacks += 1
        if self._snapshot is not None:
            self.tables, self.manifests, self.inserted_keys = self._snapshot
        self._snapshot = None


def _source_rows():
    return {
        "audit_log": [
            {
                "id": 1,
                "entity_type": "project",
                "entity_key": "P1",
                "field_key": "name",
                "new_value": "approved",
                "created_at": 10.0,
            },
            {
                "id": 2,
                "entity_type": "project",
                "entity_key": "P2",
                "field_key": "name",
                "new_value": "missing",
                "created_at": 20.0,
            },
        ],
        "adjustment_log": [
            {
                "id": 7,
                "record_id": 42,
                "row_id": "row-42",
                "column_key": "amount",
                "new_value": "12.50",
                "adjusted_at": 30.0,
            }
        ],
        "necessary_conflict_history": [
            {
                "id": "server-conflict-1",
                "entity_type": "budget",
                "entity_key": "B1",
                "field_key": "amount",
                "durable_classification": "necessary_business_conflict",
                "created_at": "2026-07-11T01:00:00Z",
            }
        ],
    }


def _existing_record(source_rows) -> HistoryRecord:
    return classify_history(
        DEFAULT_HISTORY_SPECS["audit_log"],
        [source_rows["audit_log"][0]],
    )[0]


def test_durable_delta_applies_missing_only_verifies_manifest_and_reruns_with_zero_writes():
    source_rows = _source_rows()
    approved = _existing_record(source_rows)
    target = FixtureTarget(
        {"business_audit_history": {approved.source_key: approved}}
    )
    source = FixtureSource(
        source_rows,
        {
            "conflict_log": [
                {"id": 91, "entity_key": "legacy-a", "created_at": 1.0},
                {"id": 92, "entity_key": "legacy-b", "created_at": 2.0},
            ]
        },
    )

    first = run_durable_delta(source, target)

    assert first.applied_rows == 3
    assert first.manifest_writes == 4
    assert first.total_writes == 7
    assert target.tables["business_audit_history"][approved.source_key].payload["new_value"] == "approved"
    assert approved.source_key not in target.inserted_keys
    audit = next(item for item in first.tables if item.source_name == "audit_log")
    adjustment = next(item for item in first.tables if item.source_name == "adjustment_log")
    assert audit.source_metrics == audit.target_metrics
    assert audit.source_metrics.count == 2
    assert audit.source_metrics.reference_count == 2
    assert adjustment.source_metrics.key_amount == "12.5"
    assert first.archive.count == 2
    assert first.archive.archive_only is True

    second = run_durable_delta(source, target)

    assert second.applied_rows == 0
    assert second.manifest_writes == 0
    assert second.total_writes == 0
    assert target.commits == 2
    assert target.rollbacks == 0


def test_durable_delta_never_overwrites_existing_non_parity_row_and_rolls_back():
    source_rows = _source_rows()
    approved = _existing_record(source_rows)
    changed = HistoryRecord(
        source_name=approved.source_name,
        target_name=approved.target_name,
        source_key=approved.source_key,
        payload={**approved.payload, "new_value": "different-target-value"},
        reference_key=approved.reference_key,
        key_amount=approved.key_amount,
    )
    target = FixtureTarget(
        {"business_audit_history": {changed.source_key: changed}}
    )
    source = FixtureSource(source_rows, {"conflict_log": []})

    with pytest.raises(RuntimeError, match="parity-approved"):
        run_durable_delta(source, target)

    stored = target.tables["business_audit_history"][changed.source_key]
    assert stored.payload["new_value"] == "different-target-value"
    assert target.inserted_keys == []
    assert target.commits == 0
    assert target.rollbacks == 1


def test_sqlite_source_extracts_durable_rows_and_archives_legacy_conflicts_only():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(
        """
        create table audit_log(id integer primary key, entity_type text, entity_key text, created_at real);
        create table adjustment_log(id integer primary key, record_id integer, new_value text, adjusted_at real);
        create table conflict_log(id integer primary key, entity_key text, created_at real);
        insert into audit_log values(1, 'project', 'P1', 10);
        insert into adjustment_log values(2, 42, '12.5', 20);
        insert into conflict_log values(3, 'legacy', 30);
        """
    )
    adapter = SQLiteDurableSourceAdapter(
        db,
        necessary_conflicts=[
            {
                "id": "server-1",
                "durable_classification": "necessary_business_conflict",
            }
        ],
    )

    assert adapter.extract_durable_rows("audit_log")[0]["entity_key"] == "P1"
    assert adapter.extract_durable_rows("adjustment_log")[0]["new_value"] == "12.5"
    assert adapter.extract_durable_rows("necessary_conflict_history")[0]["id"] == "server-1"
    assert adapter.extract_archive_rows("conflict_log")[0]["entity_key"] == "legacy"
    with pytest.raises(ValueError, match="must not be migrated"):
        adapter.extract_durable_rows("conflict_log")


class RecordingCursor:
    def __init__(self):
        self.calls = []
        self.rowcount = 0

    def execute(self, sql, params=()):
        self.calls.append(("execute", sql, params))
        self.rowcount = 1

    def executemany(self, sql, params):
        materialized = list(params)
        self.calls.append(("executemany", sql, materialized))
        self.rowcount = len(materialized)

    def fetchall(self):
        return []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class RecordingConnection:
    def __init__(self):
        self.cursor_instance = RecordingCursor()
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return self.cursor_instance

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


def test_postgres_apply_is_parameterized_missing_only_and_manifest_upsert_is_change_only():
    source_row = {
        "id": 2,
        "entity_type": "project",
        "entity_key": "P2",
        "field_key": "name",
        "new_value": "sensitive-value-never-in-sql",
    }
    spec = DEFAULT_HISTORY_SPECS["audit_log"]
    record = classify_history(spec, [source_row])[0]
    connection = RecordingConnection()
    adapter = PostgresDurableTargetAdapter(connection)

    adapter.begin()
    assert adapter.insert_missing(spec, (record,)) == 1
    manifest = DeltaManifest(
        manifest_key=spec.target_name,
        source_name=spec.source_name,
        target_name=spec.target_name,
        archive_only=False,
        source_count=1,
        target_count=1,
        source_hash="source-hash",
        target_hash="source-hash",
        reference_count=1,
        key_amount="0",
    )
    assert adapter.upsert_manifest(manifest) == 1

    insert_call = next(call for call in connection.cursor_instance.calls if call[0] == "executemany")
    assert "on conflict (source_key) do nothing" in insert_call[1].lower()
    assert "%s" in insert_call[1]
    assert "sensitive-value-never-in-sql" not in insert_call[1]
    assert "sensitive-value-never-in-sql" in str(insert_call[2])
    manifest_call = connection.cursor_instance.calls[-1]
    assert "is distinct from" in manifest_call[1].lower()
    assert "%s" in manifest_call[1]


def test_phase9_durable_delta_script_runs_through_injected_adapters_without_external_access(
    tmp_path,
):
    fixture_dir = Path("tests/fixtures/phase9_nonproduction_authority")
    source = FixtureSource(_source_rows(), {"conflict_log": []})
    target = FixtureTarget()
    report_path = tmp_path / "durable-delta.json"

    exit_code = durable_delta_main(
        [
            "--apply",
            "--target",
            "staging",
            "--source-sqlite",
            str(fixture_dir / "durable_source.sqlite"),
            "--necessary-conflicts-json",
            str(fixture_dir / "necessary_conflicts.json"),
            "--baseline-manifest",
            str(fixture_dir / "baseline.json"),
            "--json-out",
            str(report_path),
        ],
        source_adapter=source,
        target_adapter=target,
    )

    assert exit_code == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["applied_rows"] == 4
    assert report["manifest_writes"] == 4
    assert report["archive"]["source_name"] == "conflict_log"
    assert report["tables"][0]["source_metrics"]["content_hash"]


def test_nonproduction_baseline_rejects_fixture_or_target_mismatch() -> None:
    fixture_dir = Path("tests/fixtures/phase9_nonproduction_authority")
    baseline = fixture_dir / "baseline.json"
    _validate_nonproduction_baseline(
        baseline,
        source_sqlite=fixture_dir / "durable_source.sqlite",
        necessary_conflicts=fixture_dir / "necessary_conflicts.json",
        target="staging",
    )
    with pytest.raises(ValueError, match="source SQLite"):
        _validate_nonproduction_baseline(
            baseline,
            source_sqlite=baseline,
            necessary_conflicts=fixture_dir / "necessary_conflicts.json",
            target="staging",
        )
    with pytest.raises(ValueError, match="target"):
        _validate_nonproduction_baseline(
            baseline,
            source_sqlite=fixture_dir / "durable_source.sqlite",
            necessary_conflicts=fixture_dir / "necessary_conflicts.json",
            target="shadow",
        )


def test_nonproduction_baseline_normalizes_conflict_line_endings_but_rejects_content(
    tmp_path: Path,
    monkeypatch,
) -> None:
    fixture_dir = Path("tests/fixtures/phase9_nonproduction_authority")
    copied_root = tmp_path / "repo"
    copied_fixture = copied_root / "tests" / "fixtures" / fixture_dir.name
    copied_fixture.parent.mkdir(parents=True)
    shutil.copytree(fixture_dir, copied_fixture)
    conflicts = copied_fixture / "necessary_conflicts.json"
    canonical_conflicts = (
        conflicts.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    )
    conflicts.write_bytes(canonical_conflicts.replace(b"\n", b"\r\n"))
    monkeypatch.setattr("scripts.phase9_durable_delta.ROOT", copied_root)

    _validate_nonproduction_baseline(
        copied_fixture / "baseline.json",
        source_sqlite=copied_fixture / "durable_source.sqlite",
        necessary_conflicts=conflicts,
        target="staging",
    )
    conflicts.write_bytes(conflicts.read_bytes().replace(b"server-1", b"server-2"))
    with pytest.raises(ValueError, match="frozen baseline hash"):
        _validate_nonproduction_baseline(
            copied_fixture / "baseline.json",
            source_sqlite=copied_fixture / "durable_source.sqlite",
            necessary_conflicts=conflicts,
            target="staging",
        )


def test_migration_025_creates_durable_targets_and_change_only_manifest_columns():
    sql = Path("business_api/sql/025_durable_missing_only_delta.sql").read_text(
        encoding="utf-8"
    ).lower()

    assert "create table if not exists public.business_audit_history" in sql
    assert "create table if not exists public.business_adjustment_history" in sql
    assert "create table if not exists public.business_conflict_history" in sql
    assert "source_key text primary key" in sql
    assert "payload jsonb not null" in sql
    assert "add column if not exists archive_only" in sql
    assert "add column if not exists manifest_hash" in sql
    assert not Path("business_api/sql/024_durable_missing_only_delta.sql").exists()
