from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PyQt6.QtWidgets import QApplication, QMainWindow, QMessageBox

from scripts import phase9_product_behavior_parity as inventory_gate
from scripts import phase9_product_behavior_real_ui as harness

ROOT = Path(__file__).parents[1]


def _git_binding(root: Path = ROOT) -> dict[str, str]:
    return {
        "commit": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=root, text=True
        ).strip(),
        "tree": subprocess.check_output(
            ["git", "rev-parse", "HEAD^{tree}"], cwd=root, text=True
        ).strip(),
    }


def _write_json(path: Path, payload: dict) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _contract(path: Path) -> Path:
    return _write_json(
        path,
        {
            "schema": "costflow.product_behavior_parity.contract.v1",
            "required_views": ["flow"],
            "required_imports": [],
            "runtime_scenarios": [],
        },
    )


def _fixture(path: Path) -> Path:
    return _write_json(
        path,
        {
            "schema": "costflow.product_behavior_fixture.v1",
            "fixture_id": "fixture-real-ui-001",
            "seed": 222,
            "data": {"records": [{"record_id": "row-1", "amount": "10.00"}]},
        },
    )


def _inventory(path: Path) -> Path:
    return _write_json(
        path,
        {
            "schema": "costflow.product_behavior_entry_inventory.v1",
            "binding": _git_binding(),
            "ready": True,
            "scan_errors": [],
            "operations": [],
        },
    )


@pytest.fixture
def real_main_window(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    monkeypatch.setenv("HOME", str(tmp_path / "Home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "Home"))
    app = QApplication.instance() or QApplication(["product-behavior-identity-test"])
    assert app is not None
    from costflow.app.main_window import MainWindow

    window = MainWindow()
    yield window
    with patch.object(
        QMessageBox,
        "question",
        return_value=QMessageBox.StandardButton.Yes,
    ):
        window.close()


def test_real_window_identity_rejects_generic_qmainwindow() -> None:
    app = QApplication.instance() or QApplication(["product-behavior-fake-window-test"])
    assert app is not None
    fake = QMainWindow()

    with pytest.raises(harness.HarnessError, match="exact CostFlow MainWindow"):
        harness._real_window_identity(fake, runtime_root=ROOT)


def test_real_window_identity_binds_actual_costflow_class_and_source(real_main_window) -> None:
    identity = harness._real_window_identity(real_main_window, runtime_root=ROOT)

    assert identity["class"] == "costflow.app.main_window.MainWindow"
    assert Path(identity["source"]) == (ROOT / "costflow/app/main_window.py").resolve()
    assert len(identity["source_sha256"]) == 64


def test_tracked_probe_clicks_real_costflow_view_control(real_main_window, tmp_path: Path) -> None:
    binding = _git_binding()
    context = harness.HarnessContext(
        kind="current",
        phase="behavior",
        fixture={
            "real_ui_bindings": {
                "view:flow:enter": {
                    "object_path": "_v2_home_view_buttons.flow",
                    "control_id": "home.view.flow",
                    "interaction": {"kind": "click"},
                }
            }
        },
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=binding,
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
    )

    control_id, snapshot = harness._perform(
        probe.operation_binding({"operation_id": "view:flow:enter"}),
        real_main_window,
    )

    assert control_id == "home.view.flow"
    assert snapshot["class_name"] == "QToolButton"
    assert real_main_window._v2_view_mode.value == "flow"


def test_static_unique_control_uses_exact_inventory_identity_when_qt_id_is_absent(
    real_main_window, tmp_path: Path
) -> None:
    button = real_main_window.btn_find
    context = harness.HarnessContext(
        kind="old",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="isolated_read_only_oracle",
    )
    operation = {
        "source": "static_inventory",
        "inventory_id": "static:button:costflow/app/main_window.py:search",
        "operation_id": "inventory:static:button:costflow/app/main_window.py:search",
        "static_attributes": {"label_or_key": button.text()},
    }

    binding = probe.operation_binding(operation)

    assert binding["target"] is button
    assert binding["semantic_control_id"] == "static:button:costflow/app/main_window.py:search"


def test_view_operation_binding_uses_exact_real_controller_entry(
    real_main_window, tmp_path: Path
) -> None:
    from costflow.services import i18n

    context = harness.HarnessContext(
        kind="current",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
    )

    expected = {"expand": "grid.splits.show"}
    for operation, control_id in expected.items():
        binding = probe.operation_binding({"operation_id": f"view:project_info:{operation}"})
        assert binding["control_id"] == control_id
        assert harness._belongs_to_window(binding["target"], real_main_window)

    original_language = i18n.current_language()
    try:
        i18n.set_language("en")
        real_main_window._v2_top_toolbar.retranslate()
        binding = probe.operation_binding({"operation_id": "view:project_info:expand"})
        assert binding["target"].text() == "Show Split Rows"
    finally:
        i18n.set_language(original_language)
        real_main_window._v2_top_toolbar.retranslate()


def test_static_duplicate_label_binds_to_declared_view_owner(
    real_main_window, tmp_path: Path
) -> None:
    context = harness.HarnessContext(
        kind="old",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="isolated_read_only_oracle",
    )

    payment = real_main_window._v2_payment_widget._btn_jump
    budget = real_main_window._v2_budget_workbook.btn_jump
    assert payment.text() == budget.text()
    assert payment.objectName() == "payment_jump_project"
    assert payment.property("costflow_action_id") == "payment.jump_project"
    assert budget.objectName() == "budget_jump_project"
    assert budget.property("costflow_action_id") == "budget.jump_project"
    contract = json.loads(
        (ROOT / "scripts" / "product_behavior_parity_contract_v1.json").read_text(encoding="utf-8")
    )
    inventories = [inventory_gate.build_entry_inventory(repo=ROOT, ref="HEAD", contract=contract)]
    generated = [
        row
        for inventory in inventories
        for row in inventory["operations"]
        if row.get("source") == "static_inventory"
        and row.get("static_attributes", {}).get("path")
        in {"costflow/views/payment_widget.py", "costflow/views/budget_workbook.py"}
        and row.get("static_attributes", {}).get("translation_key")
        in {"wd.payment.jump", "wd.budget.jump"}
    ]
    assert {
        row["static_attributes"].get("action_id")
        for row in generated
        if row["static_attributes"].get("action_id")
    } == {"payment.jump_project", "budget.jump_project"}
    for operation in generated:
        binding = probe.operation_binding(operation)
        assert binding["target"] is real_main_window
        assert binding["semantic_control_id"] == operation["inventory_id"]
        assert binding["interaction"]["kind"] == "source_hierarchy"
        assert binding["inventory_hierarchy"] == {
            "path": operation["static_attributes"]["path"],
            "owner": operation["static_attributes"]["owner"],
            "category": operation["static_category"],
        }


def test_grid_state_fails_closed_on_non_numeric_visible_amount(
    real_main_window, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = harness.HarnessContext(
        kind="old",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="isolated_read_only_oracle",
    )
    model = SimpleNamespace(
        rows=lambda: [
            SimpleNamespace(row_id="row-1", cells={"amount": "$10.00"}),
            SimpleNamespace(row_id="row-2", cells={"amount": "(1.50)"}),
        ],
        columns=lambda: [SimpleNamespace(key="amount", is_amount=True)],
    )
    monkeypatch.setattr(
        real_main_window,
        "_v2_dyn_grid",
        SimpleNamespace(grid_model=lambda: model),
    )

    assert probe._grid_state()["totals"] == {"amount": "8.50"}
    model.rows = lambda: [SimpleNamespace(row_id="row-1", cells={"amount": "invalid"})]

    with pytest.raises(harness.HarnessError, match="visible amount cell is not numeric"):
        probe._grid_state()


def test_harness_has_no_arbitrary_adapter_cli() -> None:
    parser = harness.build_parser()

    with pytest.raises(SystemExit):
        parser.parse_args(
            [
                "--kind",
                "current",
                "--contract",
                "contract.json",
                "--entry-inventory",
                "inventory.json",
                "--runtime-root",
                str(ROOT),
                "--adapter",
                "fake.py",
            ]
        )


def test_current_harness_fails_closed_without_staging_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    with pytest.raises(harness.HarnessError, match="COSTFLOW_PRODUCT_BEHAVIOR_TOKEN"):
        harness.run_harness(
            kind="current",
            contract_path=_contract(tmp_path / "contract.json"),
            fixture_path=_fixture(tmp_path / "fixture.json"),
            entry_inventory_path=_inventory(tmp_path / "inventory.json"),
            runtime_root=ROOT,
            output_path=tmp_path / "observations.json",
        )


def test_current_probe_reuses_loopback_cloud_runtime_driver(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import phase9_full_cloud_authority_ui_driver as authority

    values = {
        "COSTFLOW_PRODUCT_BEHAVIOR_TOKEN": "token-a",
        "COSTFLOW_PRODUCT_BEHAVIOR_SESSION_ID": "session-a",
        "COSTFLOW_PRODUCT_BEHAVIOR_ACCOUNT_ID": "account-a",
        "COSTFLOW_PRODUCT_BEHAVIOR_ORG_ID": "org-a",
        "COSTFLOW_PRODUCT_BEHAVIOR_PROJECT_ID": "project-a",
        "COSTFLOW_PRODUCT_BEHAVIOR_BUSINESS_URL": "http://127.0.0.1:51823",
        "COSTFLOW_PRODUCT_BEHAVIOR_ADMIN_URL": "http://127.0.0.1:51823",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("COSTFLOW_PRODUCT_BEHAVIOR_HTTPS_PROXY", raising=False)

    observed: dict[str, object] = {}

    class FakeFactory:
        def __init__(self, app) -> None:
            observed["app"] = app

        def build(self, **kwargs):
            observed.update(kwargs)
            return SimpleNamespace(window=real_main_window, close=lambda: None)

        def close(self) -> None:
            observed["closed"] = True

    monkeypatch.setattr(authority, "DesktopFactory", FakeFactory)
    context = harness.HarnessContext(
        kind="current",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )

    probe = harness._build_current_probe(context, QApplication.instance())
    contract = observed["contract"]

    assert contract.api_url == "http://127.0.0.1:51823"
    assert contract.org_id == "org-a"
    assert contract.project_id == "project-a"
    assert observed["cache_path"] == tmp_path / "verified-cloud-snapshot.json"
    assert probe.environment_evidence()["backend"] == "postgres_staging"
    probe.close()
    assert observed["closed"] is True


def test_unresolved_preflight_closes_real_probe_before_failing(
    real_main_window,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = False

    class FakeProbe:
        window = real_main_window

        @staticmethod
        def environment_evidence():
            return {
                "backend": "postgres_staging",
                "production": False,
                "dangerous_actions_isolated": True,
                "runtime_binding": _git_binding(),
            }

        @staticmethod
        def available_views():
            return ["flow"]

        @staticmethod
        def available_imports():
            return []

        @staticmethod
        def operation_binding(_operation):
            raise harness.HarnessError("unresolved")

        @staticmethod
        def can_capture_scenario(_scenario):
            return False

        @staticmethod
        def scenario_binding(_scenario):
            raise harness.HarnessError("unresolved")

        def close(self):
            nonlocal closed
            closed = True

    monkeypatch.setattr(harness, "_build_current_probe", lambda _context, _app: FakeProbe())
    inventory = json.loads(_inventory(tmp_path / "inventory.json").read_text())
    inventory["operations"] = [
        {
            "operation_id": "view:flow:enter",
            "scenario_id": "view.flow.structure",
            "source": "contract_view_operation",
        }
    ]
    _write_json(tmp_path / "inventory.json", inventory)

    with pytest.raises(harness.HarnessError, match="view:flow:enter"):
        harness.run_harness(
            kind="current",
            contract_path=_contract(tmp_path / "contract.json"),
            fixture_path=_fixture(tmp_path / "fixture.json"),
            entry_inventory_path=tmp_path / "inventory.json",
            runtime_root=ROOT,
            output_path=tmp_path / "observations.json",
        )

    assert closed is True


def test_contract_view_and_scenario_preflight_bindings_are_complete(
    real_main_window,
    tmp_path: Path,
) -> None:
    contract = json.loads(
        (ROOT / "scripts/product_behavior_parity_contract_v1.json").read_text(
            encoding="utf-8"
        )
    )
    context = harness.HarnessContext(
        kind="current",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract=contract,
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="postgres_staging",
    )
    not_applicable = {
        (view, operation)
        for row in contract["not_applicable_view_operations"]
        for view in row["views"]
        for operation in row["operations"]
    }

    for view in contract["required_views"]:
        for operation in (
            "enter",
            "filter",
            "search",
            "sort",
            "expand",
            "column_display",
            "create",
            "edit",
            "delete",
            "restore",
            "refresh",
            "export",
        ):
            if (view, operation) in not_applicable:
                continue
            binding = probe.operation_binding(
                {"operation_id": f"view:{view}:{operation}"}
            )
            assert binding["target"] is not None
            assert binding["interaction"]["kind"] != "inspect"

    for scenario in harness._expanded_scenarios(contract):
        assert probe.scenario_binding(scenario)["target"] is not None
        assert probe.can_capture_scenario(scenario) is True


def test_static_inventory_without_runtime_label_uses_source_hierarchy(
    real_main_window,
    tmp_path: Path,
) -> None:
    context = harness.HarnessContext(
        kind="old",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="isolated_read_only_oracle",
    )
    operation = {
        "source": "static_inventory",
        "inventory_id": "static:context_menu:main_window:copy",
        "operation_id": "inventory:static:context_menu:main_window:copy",
        "static_category": "context_menu",
        "static_attributes": {
            "path": "costflow/app/main_window.py",
            "owner": "MainWindow.show_table_context_menu",
            "definition": "Call(addAction)",
        },
    }

    binding = probe.operation_binding(operation)

    assert binding["target"] is real_main_window
    assert binding["interaction"] == {
        "kind": "source_hierarchy",
        "source": str((ROOT / "costflow/app/main_window.py").resolve()),
        "owner": "MainWindow.show_table_context_menu",
        "definition": "Call(addAction)",
    }
    assert binding["inventory_hierarchy"] == {
        "path": "costflow/app/main_window.py",
        "owner": "MainWindow.show_table_context_menu",
        "category": "context_menu",
    }


def test_static_source_hierarchy_is_not_counted_as_runtime_pass() -> None:
    operation = {"source": "static_inventory"}

    assert harness._metadata_only_runtime_error(
        operation,
        {"interaction": {"kind": "source_hierarchy"}},
    ) == "static_inventory_runtime_operation_unresolved"
    assert (
        harness._metadata_only_runtime_error(
            operation,
            {"interaction": {"kind": "click"}},
        )
        == ""
    )


def test_structured_scenario_readback_uses_executed_view_operation_states(
    real_main_window,
    tmp_path: Path,
) -> None:
    context = harness.HarnessContext(
        kind="old",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": []},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="isolated_read_only_oracle",
    )
    state = probe._grid_state()
    for operation in ("filter", "search", "sort", "expand", "column_display"):
        probe._operation_states[f"view:flow:{operation}"] = dict(state)

    observed = probe.capture_scenario_state({"id": "view.flow.filter_query_sort"})

    assert observed["operations"]["filter"] == state
    assert observed["operations"]["query"] == state
    assert observed["operations"]["sort"] == state
    assert observed["operations"]["expand"] == state
    assert observed["operations"]["column_display"] == state


def test_import_fixture_requires_exact_declared_sha(
    real_main_window,
    tmp_path: Path,
    monkeypatch,
) -> None:
    fixture = tmp_path / "fixture.xlsx"
    fixture.write_bytes(b"not-the-declared-fixture")
    scenario = tmp_path / "scenario.json"
    _write_json(
        scenario,
        {
            "imports": [
                {
                    "import_type": "source_speed_lark",
                    "file": str(fixture),
                    "sha256": "0" * 64,
                }
            ]
        },
    )
    monkeypatch.setenv("COSTFLOW_PRODUCT_BEHAVIOR_IMPORT_SCENARIO", str(scenario))
    context = harness.HarnessContext(
        kind="old",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": ["source_speed_lark"]},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="isolated_read_only_oracle",
    )

    with pytest.raises(harness.HarnessError, match="hash-bound import fixture mismatched"):
        probe._fixture_for_import("source_speed_lark")


def test_import_fixture_is_bound_without_current_runtime_driver(
    real_main_window,
    tmp_path: Path,
    monkeypatch,
) -> None:
    fixture = tmp_path / "fixture.xlsx"
    fixture.write_bytes(b"exact-product-import-fixture")
    declared = harness._sha256(fixture)
    scenario = tmp_path / "scenario.json"
    _write_json(
        scenario,
        {
            "imports": [
                {
                    "import_type": "source_speed_lark",
                    "file": str(fixture),
                    "sha256": declared,
                    "import_mode": "incremental",
                }
            ]
        },
    )
    monkeypatch.setenv("COSTFLOW_PRODUCT_BEHAVIOR_IMPORT_SCENARIO", str(scenario))
    context = harness.HarnessContext(
        kind="old",
        phase="behavior",
        fixture={},
        fixture_path=tmp_path / "fixture.json",
        profile_root=tmp_path,
        contract={"required_imports": ["source_speed_lark"]},
        entry_inventory={},
        runtime_root=ROOT,
        runtime_binding=_git_binding(),
    )
    probe = harness._TrackedCostFlowProbe(
        context=context,
        window=real_main_window,
        close_callback=lambda: None,
        cleanup_callback=lambda: None,
        backend="isolated_read_only_oracle",
    )

    bound = probe._fixture_for_import("source_speed_lark")

    assert bound == harness.ProductImportFixture(
        import_type="source_speed_lark",
        path=fixture.resolve(),
        sha256=declared,
        import_mode="incremental",
    )


def test_old_runtime_binding_is_fixed_to_confirmed_2_1_27() -> None:
    with pytest.raises(harness.HarnessError, match="old runtime binding mismatch"):
        harness._runtime_binding(kind="old", runtime_root=ROOT, inventory={})
