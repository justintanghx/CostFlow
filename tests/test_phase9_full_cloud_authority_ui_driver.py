from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

from tests.test_file_import_goldens import GOLDENS

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "phase9_full_cloud_authority_ui_driver.py"
EXPECTED_IMPORT_TYPES = {
    "contract_ledger",
    "cost_code_dict",
    "off_process_cost",
    "project_area",
    "project_budget",
    "project_master",
    "source_payment_lark",
    "source_ramp",
    "source_speed_lark",
    "vendor_master",
    "worker_roster",
}


def _load_module():
    spec = importlib.util.spec_from_file_location("phase9_full_cloud_authority_ui_driver", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _scenario(tmp_path: Path) -> Path:
    fixtures = []
    for import_type in sorted(EXPECTED_IMPORT_TYPES):
        filename, factory = GOLDENS[import_type]
        fixture = tmp_path / f"{import_type}-{filename}"
        fixture.write_bytes(factory())
        fixtures.append(
            {
                "import_type": import_type,
                "file": str(fixture),
                "sha256": hashlib.sha256(fixture.read_bytes()).hexdigest(),
            }
        )
    payload = {
        "schema": "costflow.full_cloud_authority_terminal.v1",
        "runtime": {
            "api_url": "http://127.0.0.1:8089",
            "token_a_env": "TOKEN_A",
            "token_b_env": "TOKEN_B",
            "sessions": {"a": "session-a", "b": "session-b"},
            "project_id": "project-1",
        },
        "imports": fixtures,
        "ui_runtime": {
            "org_id": "org-1",
            "authority_view_key": "flow",
            "offline_probe_view_key": "cost_summary",
            "account_a_env": "ACCOUNT_A",
            "account_b_env": "ACCOUNT_B",
            "sse_probe_mutations": [
                {
                    "operation": "upsert",
                    "entity_type": "ai_cost_analysis",
                    "entity_id": f"probe-{index}-{{run_id}}",
                    "expected_revision": "0",
                    "payload": {"project_id": "project-1", "probe": index},
                    "idempotency_key": f"probe-{index}-{{run_id}}",
                    "client_mutation_id": f"probe-{index}-{{run_id}}",
                }
                for index in range(4)
            ],
        },
    }
    path = tmp_path / "scenario.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_contract_is_loopback_secret_indirect_and_requires_four_sse_mutations(
    tmp_path, monkeypatch
) -> None:
    mod = _load_module()
    path = _scenario(tmp_path)
    monkeypatch.setenv("TOKEN_A", "secret-a")
    monkeypatch.setenv("TOKEN_B", "secret-b")
    monkeypatch.setenv("ACCOUNT_A", "account-a")
    monkeypatch.setenv("ACCOUNT_B", "account-b")

    contract = mod.load_contract(path)

    assert contract.api_url == "http://127.0.0.1:8089"
    assert contract.accounts[0].account_id == "account-a"
    assert contract.accounts[1].account_id == "account-b"
    assert len(contract.sse_probe_mutations) == 4
    assert set(contract.imports) == EXPECTED_IMPORT_TYPES
    assert contract.imports["source_speed_lark"].path.name == "source_speed_lark-speed.xlsx"

    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["runtime"]["api_url"] = "https://api.costflowx.com/business-api"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(mod.DriverContractError, match="authority_target_not_loopback"):
        mod.load_contract(path)


def test_contract_requires_the_exact_eleven_shipping_import_identities(
    tmp_path, monkeypatch
) -> None:
    mod = _load_module()
    from costflow.services.business_api_source_imports import (
        BUSINESS_FILE_IMPORT_TYPES,
        SOURCE_FILE_IMPORT_TYPES,
    )

    assert EXPECTED_IMPORT_TYPES == set(BUSINESS_FILE_IMPORT_TYPES) | set(
        SOURCE_FILE_IMPORT_TYPES.values()
    )
    assert mod._UI_IMPORT_TYPES == EXPECTED_IMPORT_TYPES
    path = _scenario(tmp_path)
    monkeypatch.setenv("TOKEN_A", "secret-a")
    monkeypatch.setenv("TOKEN_B", "secret-b")
    monkeypatch.setenv("ACCOUNT_A", "account-a")
    monkeypatch.setenv("ACCOUNT_B", "account-b")
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["imports"].pop()
    path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(mod.DriverContractError, match="import_fixture_matrix_incomplete"):
        mod.load_contract(path)


def test_import_adapter_rejects_hash_valid_but_semantically_invalid_fixture(tmp_path) -> None:
    mod = _load_module()
    fixture_path = tmp_path / "contract-ledger.csv"
    fixture_path.write_text("id,amount\n1,2\n", encoding="utf-8")
    fixture = mod.ImportFixture(
        "contract_ledger",
        fixture_path,
        hashlib.sha256(fixture_path.read_bytes()).hexdigest(),
        "incremental",
    )

    with pytest.raises(
        mod.DriverContractError,
        match="import_fixture_content_invalid:contract_ledger",
    ):
        mod.validate_import_fixture(fixture)


def test_import_adapter_accepts_all_eleven_canonical_source_fixtures(tmp_path) -> None:
    mod = _load_module()
    raw = json.loads(_scenario(tmp_path).read_text(encoding="utf-8"))

    validated = []
    for row in raw["imports"]:
        fixture = mod.ImportFixture(
            row["import_type"],
            Path(row["file"]),
            row["sha256"],
            "incremental",
        )
        mod.validate_import_fixture(fixture)
        validated.append(fixture.import_type)

    assert set(validated) == EXPECTED_IMPORT_TYPES


def test_each_shipping_import_identity_invokes_its_real_qt_entry() -> None:
    mod = _load_module()

    class FakeWindow:
        def __init__(self) -> None:
            self.calls: list[str] = []
            self._choose_ramp_import_mode = lambda: "unset"

        def _import_source_artifact_manual(self, source_key):
            self.calls.append(f"source:{source_key}:{self._choose_ramp_import_mode()}")
            return True

        def _v2_import_contract_ledger(self):
            self.calls.append("business:contract_ledger")

        def _v2_import_project_areas(self):
            self.calls.append("business:project_area")

        def _v2_import_worker_roster(self):
            self.calls.append("business:worker_roster")

        def _v2_import_off_process_cost(self):
            self.calls.append("business:off_process_cost")

        def _v2_import_scope_file(self):
            self.calls.append("business:cost_code_dict")

        def _v2_import_project_budget(self):
            self.calls.append("business:project_budget")

        def _v2_master_view_kind(self):
            return "unset"

        def _v2_master_import_excel(self):
            self.calls.append(f"business:{self._v2_master_view_kind()}_master")

    expected = {
        "source_speed_lark": "source:speed_lark:unset",
        "source_payment_lark": "source:payment_lark:unset",
        "source_ramp": "source:ramp:incremental",
        "contract_ledger": "business:contract_ledger",
        "project_area": "business:project_area",
        "worker_roster": "business:worker_roster",
        "off_process_cost": "business:off_process_cost",
        "cost_code_dict": "business:cost_code_dict",
        "project_budget": "business:project_budget",
        "project_master": "business:project_master",
        "vendor_master": "business:vendor_master",
    }
    for import_type, expected_call in expected.items():
        window = FakeWindow()
        fixture = mod.ImportFixture(import_type, Path("unused"), "0" * 64, "incremental")

        mod.invoke_import_ui_entry(window, fixture)

        assert window.calls == [expected_call]


def test_project_master_driver_clicks_real_combined_import_dialog(qapp, monkeypatch) -> None:
    mod = _load_module()
    from PyQt6.QtCore import QEventLoop, QTimer
    from PyQt6.QtWidgets import QApplication, QMessageBox, QWidget

    from costflow.app.controllers.analysis import AnalysisMixin

    class ProjectImportWindow(AnalysisMixin, QWidget):
        def __init__(self) -> None:
            super().__init__()
            self.imports = []

        def _v2_master_view_kind(self):
            return "project"

        def _v2_guard_import(self, *_args, **_kwargs):
            return True

        def _v2_upload_import_file_to_cloud(self, **kwargs):
            self.imports.append(dict(kwargs))

    window = ProjectImportWindow()
    window.show()
    qapp.processEvents()
    safety_cancelled = []

    def modal_exec(dialog) -> int:
        loop = QEventLoop(dialog)
        dialog.finished.connect(loop.quit)
        dialog.setModal(True)
        dialog.show()
        loop.exec()
        return int(dialog.result())

    monkeypatch.setattr(QMessageBox, "exec", modal_exec)

    def cancel_stuck_dialog() -> None:
        dialog = QApplication.activeModalWidget()
        if dialog is not None and dialog.objectName() == "project_info_import_choice_dialog":
            safety_cancelled.append(True)
            dialog.reject()

    QTimer.singleShot(250, cancel_stuck_dialog)
    fixture = mod.ImportFixture("project_master", Path("unused"), "0" * 64, "incremental")

    mod.invoke_import_ui_entry(window, fixture)
    qapp.processEvents()

    assert not safety_cancelled
    assert window.imports == [
        {
            "import_type": "project_master",
            "title": "Import project master",
        }
    ]


def test_cli_releases_qt_cycles_before_disposable_profile_cleanup(tmp_path, monkeypatch) -> None:
    mod = _load_module()
    events = []

    class DisposableProfile:
        def __enter__(self):
            events.append("profile_enter")
            return str(tmp_path / "profile")

        def __exit__(self, *_args):
            events.append("profile_exit")
            assert events[-2] == "resources_released"

    monkeypatch.setattr(mod, "load_contract", lambda _path: object())
    monkeypatch.setattr(
        mod,
        "run_import",
        lambda _contract, _identity, _work_dir: events.append("import_run") or {"ready": True},
    )
    monkeypatch.setattr(
        mod,
        "_release_ui_runtime_resources",
        lambda: events.append("resources_released"),
    )
    monkeypatch.setattr(mod.tempfile, "TemporaryDirectory", lambda **_kwargs: DisposableProfile())
    monkeypatch.setattr(mod, "_atomic_write", lambda _path, _payload: events.append("written"))

    assert (
        mod.main(
            [
                "--action",
                "import",
                "--identity",
                "project_master",
                "--scenario",
                str(tmp_path / "scenario.json"),
                "--output",
                str(tmp_path / "receipt.json"),
            ]
        )
        == 0
    )
    assert events == [
        "profile_enter",
        "import_run",
        "resources_released",
        "profile_exit",
        "written",
    ]


def test_contract_rejects_caller_results_and_incomplete_probe_matrix(tmp_path, monkeypatch) -> None:
    mod = _load_module()
    path = _scenario(tmp_path)
    monkeypatch.setenv("TOKEN_A", "secret-a")
    monkeypatch.setenv("TOKEN_B", "secret-b")
    monkeypatch.setenv("ACCOUNT_A", "account-a")
    monkeypatch.setenv("ACCOUNT_B", "account-b")
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["ui_runtime"]["sse_probe_mutations"] = raw["ui_runtime"]["sse_probe_mutations"][:3]
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(mod.DriverContractError, match="sse_probe_matrix_incomplete"):
        mod.load_contract(path)

    raw["ui_runtime"]["sse_probe_mutations"].append(
        {
            "operation": "upsert",
            "entity_type": "ai_cost_analysis",
            "entity_id": "probe-3-{run_id}",
            "expected_revision": "0",
            "payload": {"project_id": "project-1"},
            "idempotency_key": "probe-3-{run_id}",
            "client_mutation_id": "probe-3-{run_id}",
            "passed": True,
        }
    )
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(mod.DriverContractError, match="caller_result_field_forbidden"):
        mod.load_contract(path)


def test_import_receipt_requires_actual_three_event_lifecycle() -> None:
    mod = _load_module()
    preview = {
        "run_id": "run-1",
        "operation_id": "op-1",
        "source_key": "speed_lark",
    }
    confirmed = {
        "source_batch_id": "batch-1",
        "source_key": "speed_lark",
        "revision": 7,
        "operation_id": "op-1",
    }

    receipt = mod.build_import_receipt(
        "source_speed_lark",
        [
            {"event": "preview_ready", "payload": preview},
            {"event": "confirm_submitted", "run_id": "run-1"},
            {"event": "confirmed", "payload": confirmed},
        ],
    )

    assert receipt["schema"] == "costflow.authority_ui_driver_receipt.v1"
    assert [row["event"] for row in receipt["events"]] == [
        "preview_ready",
        "confirm_submitted",
        "confirmed",
    ]
    assert receipt["run_id"] == "run-1"
    assert receipt["source_batch_id"] == "batch-1"
    assert receipt["revision"] == 7

    with pytest.raises(mod.RuntimeEvidenceError, match="import_ui_lifecycle_incomplete"):
        mod.build_import_receipt(
            "source_speed_lark",
            [
                {"event": "preview_ready", "payload": preview},
                {"event": "confirmed", "payload": confirmed},
            ],
        )


def test_business_import_receipt_uses_audit_identity_instead_of_source_batch() -> None:
    mod = _load_module()
    receipt = mod.build_import_receipt(
        "vendor_master",
        [
            {"event": "preview_ready", "payload": {"run_id": "run-business"}},
            {"event": "confirm_submitted", "run_id": "run-business"},
            {
                "event": "confirmed",
                "payload": {
                    "audit_id": "audit-business",
                    "operation_id": "operation-business",
                    "entity_type": "vendor_master",
                    "revision": 4,
                },
            },
        ],
    )

    assert receipt["audit_id"] == "audit-business"
    assert receipt["entity_type"] == "vendor_master"
    assert "source_batch_id" not in receipt
    assert "source_key" not in receipt


@pytest.mark.parametrize(
    ("import_type", "receipt", "expected_kind", "expected_key"),
    [
        (
            "source_speed_lark",
            {"source_key": "speed_lark", "revision": 7},
            "source_rows",
            "speed_lark",
        ),
        (
            "vendor_master",
            {"revision": 4},
            "file_import",
            "vendor_master",
        ),
    ],
)
def test_import_revision_is_read_through_real_second_account_client(
    monkeypatch,
    import_type,
    receipt,
    expected_kind,
    expected_key,
) -> None:
    mod = _load_module()
    calls = []

    class Client:
        def source_revision(self, *, source_kind, source_key):
            calls.append((source_kind, source_key))
            return int(receipt["revision"])

    monkeypatch.setattr(
        "costflow.services.business_api_client.build_business_api_client_from_cloud",
        lambda db, facade, **kwargs: Client(),
    )
    desktop = type(
        "SecondDesktop",
        (),
        {
            "db": object(),
            "facade": object(),
            "contract": type("Contract", (), {"timeout_seconds": 30.0})(),
        },
    )()

    revision = mod._second_client_import_revision(
        desktop,
        import_type=import_type,
        receipt=receipt,
    )

    assert revision == receipt["revision"]
    assert calls == [(expected_kind, expected_key)]


def test_import_revision_fails_closed_when_second_account_is_stale(monkeypatch) -> None:
    mod = _load_module()

    class Client:
        def source_revision(self, **_kwargs):
            return 6

    monkeypatch.setattr(
        "costflow.services.business_api_client.build_business_api_client_from_cloud",
        lambda db, facade, **kwargs: Client(),
    )
    desktop = type(
        "SecondDesktop",
        (),
        {
            "db": object(),
            "facade": object(),
            "contract": type("Contract", (), {"timeout_seconds": 30.0})(),
        },
    )()

    with pytest.raises(
        mod.RuntimeEvidenceError,
        match="import_second_client_revision_mismatch:source_ramp",
    ):
        mod._second_client_import_revision(
            desktop,
            import_type="source_ramp",
            receipt={"source_key": "ramp", "revision": 7},
        )


def test_cli_writes_structured_red_when_runtime_capability_is_missing(tmp_path) -> None:
    mod = _load_module()
    output = tmp_path / "driver.json"
    missing = tmp_path / "missing.json"

    exit_code = mod.main(
        [
            "--action",
            "authority-trace",
            "--identity",
            "",
            "--scenario",
            str(missing),
            "--output",
            str(output),
        ]
    )

    assert exit_code == 2
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["schema"] == "costflow.authority_ui_driver_receipt.v1"
    assert payload["ready"] is False
    assert payload["classification"] == "UNRESOLVED"
    assert payload["error_code"] == "scenario_unreadable"
    assert "traceback" not in payload


def test_drop_first_adapter_forwards_real_events_but_drops_exactly_one() -> None:
    mod = _load_module()

    class Adapter:
        marker = "real-adapter"

        def stream_scope_changes(self, scope, *, last_event_id, stop_event=None):
            assert scope == "scope"
            assert last_event_id == 10
            assert stop_event == "stop"
            yield "event-11"
            yield "event-12"

    adapter = mod.DropFirstEventAdapter(Adapter())

    assert list(adapter.stream_scope_changes("scope", last_event_id=10, stop_event="stop")) == [
        "event-12"
    ]
    assert adapter.dropped == "event-11"
    assert adapter.marker == "real-adapter"


def test_drop_first_adapter_skips_dropped_sequence_after_single_event_reconnect() -> None:
    mod = _load_module()

    class Event:
        def __init__(self, sequence: int) -> None:
            self.sequence = sequence

    calls: list[int] = []

    class Adapter:
        def stream_scope_changes(self, _scope, *, last_event_id, stop_event=None):
            del stop_event
            calls.append(last_event_id)
            yield Event(last_event_id + 1)

    adapter = mod.DropFirstEventAdapter(Adapter())

    assert list(adapter.stream_scope_changes("scope", last_event_id=10)) == []
    replay = list(adapter.stream_scope_changes("scope", last_event_id=10))

    assert [event.sequence for event in replay] == [12]
    assert adapter.dropped.sequence == 11
    assert calls == [10, 11]


def test_offline_edit_counter_is_true_only_when_ui_accepts_or_starts_work() -> None:
    mod = _load_module()
    before = object()

    assert mod.offline_edit_was_enabled(False, before, before) is False
    assert mod.offline_edit_was_enabled(None, before, before) is False
    assert mod.offline_edit_was_enabled(True, before, before) is True
    assert mod.offline_edit_was_enabled(False, before, object()) is True
