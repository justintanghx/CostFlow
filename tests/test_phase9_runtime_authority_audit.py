from __future__ import annotations

import subprocess
from pathlib import Path

from scripts.phase9_runtime_authority_audit import (
    EXPECTED_IMPORT_TYPES,
    PROTECTED_LIVE_LOCAL_FILES,
    build_runtime_authority_report,
)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_protected_runtime_files(root: Path) -> None:
    for rel in PROTECTED_LIVE_LOCAL_FILES:
        _write(root / rel, "")


def test_runtime_authority_audit_flags_production_local_source_runtime(tmp_path):
    _write_protected_runtime_files(tmp_path)
    _write(
        tmp_path / "costflow" / "master_data_sync.py",
        "from costflow.db import FlowTransactionDAO\n",
    )
    _write(
        tmp_path / "business_api" / "app.py",
        '@app.post("/mutations")\ndef commit_mutation(): pass\n'
        '@app.post("/imports/files")\ndef import_file(): pass\n',
    )
    _write(
        tmp_path / "business_api" / "file_imports.py",
        "\n".join(f'"{item}"' for item in EXPECTED_IMPORT_TYPES),
    )
    _write(
        tmp_path / "costflow" / "services" / "business_api_client.py",
        'return self._request("POST", "/mutations")\n',
    )

    report = build_runtime_authority_report(tmp_path)

    assert not report.ready
    assert "desktop runtime still contains local flow_transactions source paths" in (
        report.blocking_issues
    )
    assert report.local_raw_source_findings[0].path == "costflow/master_data_sync.py"
    assert report.local_raw_source_findings[0].token == "FlowTransactionDAO"


def test_runtime_authority_audit_does_not_block_recovery_or_diagnostic_paths(tmp_path):
    _write_protected_runtime_files(tmp_path)
    _write(tmp_path / "costflow" / "loader.py", "from costflow.db import FlowTransactionDAO\n")
    _write(
        tmp_path / "costflow" / "services" / "correctness_oracle.py",
        "load_flow_transactions(db)\n",
    )
    _write(
        tmp_path / "costflow" / "recovery" / "legacy_master_recognition.py",
        "from costflow.db import FlowTransactionDAO\n",
    )
    _write(
        tmp_path / "costflow" / "recovery" / "legacy_flow_runtime.py",
        'db.fetchall("SELECT * FROM flow_transactions")\n',
    )
    _write(
        tmp_path / "costflow" / "recovery" / "legacy_master_flow_runtime.py",
        "from costflow.db import FlowTransactionDAO\n",
    )
    _write(
        tmp_path / "costflow" / "recovery" / "legacy_split_flow_runtime.py",
        'db.fetchall("SELECT record_key FROM flow_transactions")\n',
    )
    _write(
        tmp_path / "business_api" / "app.py",
        '@app.post("/mutations")\ndef commit_mutation(): pass\n'
        '@app.post("/imports/files")\ndef import_file(): pass\n',
    )
    _write(
        tmp_path / "business_api" / "file_imports.py",
        "\n".join(f'"{item}"' for item in EXPECTED_IMPORT_TYPES),
    )
    _write(tmp_path / "costflow" / "services" / "business_api_client.py", "")

    report = build_runtime_authority_report(tmp_path)

    assert report.ready
    assert report.local_raw_source_findings == ()
    assert {item.path for item in report.allowed_recovery_diagnostic_findings} == {
        "costflow/loader.py",
        "costflow/recovery/legacy_flow_runtime.py",
        "costflow/recovery/legacy_master_flow_runtime.py",
        "costflow/recovery/legacy_master_recognition.py",
        "costflow/recovery/legacy_split_flow_runtime.py",
        "costflow/services/correctness_oracle.py",
    }


def test_runtime_authority_audit_classifies_explicit_cloud_guarded_local_rescue(tmp_path):
    _write_protected_runtime_files(tmp_path)
    _write(
        tmp_path / "costflow" / "app" / "main_window.py",
        "def _v2_source_data_fingerprint(self):\n"
        "    db = self._costflow_db\n"
        "    if business_api_read_models_enabled(db):\n"
        '        return ""\n'
        '    return db.fetchall_ro("FROM flow_transactions")\n',
    )
    _write(
        tmp_path / "business_api" / "app.py",
        '@app.post("/mutations")\ndef commit_mutation(): pass\n',
    )
    _write(
        tmp_path / "business_api" / "secure_file_import_router.py",
        '@router.post("/imports/files")\nasync def secure_import(): pass\n',
    )
    _write(
        tmp_path / "business_api" / "file_imports.py",
        "\n".join(f'"{item}"' for item in EXPECTED_IMPORT_TYPES),
    )
    _write(tmp_path / "costflow" / "services" / "business_api_client.py", "")

    report = build_runtime_authority_report(tmp_path)

    assert report.ready
    assert report.local_raw_source_findings == ()
    assert len(report.allowed_recovery_diagnostic_findings) == 1
    assert report.allowed_recovery_diagnostic_findings[0].function == (
        "_v2_source_data_fingerprint"
    )


def test_runtime_authority_audit_fails_if_live_runtime_file_was_deleted(tmp_path):
    _write(
        tmp_path / "business_api" / "app.py",
        '@app.post("/mutations")\ndef commit_mutation(): pass\n'
        '@app.post("/imports/files")\ndef import_file(): pass\n',
    )
    _write(
        tmp_path / "business_api" / "file_imports.py",
        "\n".join(f'"{item}"' for item in EXPECTED_IMPORT_TYPES),
    )
    _write(
        tmp_path / "costflow" / "services" / "business_api_client.py",
        'return self._request("POST", "/mutations")\n',
    )

    report = build_runtime_authority_report(tmp_path)

    assert not report.ready
    assert "protected live local runtime files are missing before migration proof" in (
        report.blocking_issues
    )
    assert "costflow/loader.py" in report.protected_live_local_files_missing


def test_runtime_authority_audit_fails_for_unclassified_deleted_files(tmp_path):
    _write_protected_runtime_files(tmp_path)
    _write(
        tmp_path / "business_api" / "app.py",
        '@app.post("/mutations")\ndef commit_mutation(): pass\n'
        '@app.post("/imports/files")\ndef import_file(): pass\n',
    )
    _write(
        tmp_path / "business_api" / "file_imports.py",
        "\n".join(f'"{item}"' for item in EXPECTED_IMPORT_TYPES),
    )
    _write(
        tmp_path / "costflow" / "services" / "business_api_client.py",
        'return self._request("POST", "/mutations")\n',
    )
    deleted = tmp_path / "costflow" / "services" / "not_migrated.py"
    _write(deleted, "def still_needed(): pass\n")
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "add", "costflow/services/not_migrated.py"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    deleted.unlink()

    report = build_runtime_authority_report(tmp_path)

    assert not report.ready
    assert "deleted files are not classified with migration evidence" in (report.blocking_issues)
    assert report.unclassified_deleted_files == ("costflow/services/not_migrated.py",)


def test_runtime_authority_audit_reports_api_granularity(tmp_path):
    _write_protected_runtime_files(tmp_path)
    _write(tmp_path / "costflow" / "loader.py", "")
    _write(
        tmp_path / "business_api" / "app.py",
        '@app.get("/read-models/cost-summary")\ndef read_cost_summary(): pass\n'
        '@app.get("/read-models/flow-projection")\ndef read_flow_projection(): pass\n'
        '@app.post("/mutations")\ndef commit_mutation(): pass\n'
        '@app.post("/diagnostics/client-errors")\ndef diagnostics(): pass\n',
    )
    _write(
        tmp_path / "business_api" / "secure_file_import_router.py",
        '@router.post("/imports/files")\nasync def secure_import(): pass\n',
    )
    _write(
        tmp_path / "business_api" / "file_imports.py",
        "\n".join(f'"{item}"' for item in EXPECTED_IMPORT_TYPES),
    )
    _write(
        tmp_path / "costflow" / "services" / "business_api_client.py",
        'return self._request("GET", "/read-models/cost-summary")\n'
        'return self._request("GET", "/read-models/flow-projection")\n',
    )

    report = build_runtime_authority_report(tmp_path)
    route_by_path = {route.path: route for route in report.business_api_routes}

    assert report.ready
    assert route_by_path["/mutations"].granularity.startswith("operation/entity-scoped")
    assert "not whole database upload" in route_by_path["/imports/files"].granularity
    assert "not field-level deltas" in route_by_path["/read-models/cost-summary"].granularity
    assert "keyset paging" in route_by_path["/read-models/flow-projection"].granularity
    assert "not whole-database uploads" in report.granularity_summary["desktop_to_cloud_writes"]
    assert "keyset paging" in report.granularity_summary["cloud_to_desktop_reads"]


def test_runtime_authority_audit_discovers_mounted_secure_import_router(tmp_path):
    _write_protected_runtime_files(tmp_path)
    _write(
        tmp_path / "business_api" / "app.py",
        '@app.post("/mutations")\ndef commit_mutation(): pass\n',
    )
    _write(
        tmp_path / "business_api" / "secure_file_import_router.py",
        '@router.post("/imports/files")\nasync def secure_import(): pass\n',
    )
    _write(
        tmp_path / "business_api" / "file_imports.py",
        "\n".join(f'"{item}"' for item in EXPECTED_IMPORT_TYPES),
    )
    _write(tmp_path / "costflow" / "services" / "business_api_client.py", "")

    report = build_runtime_authority_report(tmp_path)

    assert report.ready
    assert any(
        route.method == "POST"
        and route.path == "/imports/files"
        and route.function == "secure_import"
        for route in report.business_api_routes
    )
