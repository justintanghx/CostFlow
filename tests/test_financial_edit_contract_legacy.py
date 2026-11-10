from __future__ import annotations

import asyncio

import pytest

from business_api.impact import ImpactGraph
from business_api.models import MutationDryRunRequest, UserContext
from business_api.repository import MutationRejected
from business_api.sqlite_repository import SQLiteBusinessRepository
from costflow.db import MasterDataMirrorDAO, open_db
from costflow.services.cost_code_override_service import CostCodeOverrideService
from costflow.services.project_views import CostSummaryPresenter, ProjectProfileService
from costflow.views.grid_columns import COLUMN_BY_KEY, GridRow, ViewMode


def test_formula_financial_columns_are_not_column_editable() -> None:
    assert COLUMN_BY_KEY["subject_dynamic_cost"].editable is False
    assert COLUMN_BY_KEY["subject_incurred_dynamic_cost"].editable is False
    assert COLUMN_BY_KEY["subject_unincurred_dynamic_cost"].editable is False
    assert COLUMN_BY_KEY["summary_dynamic_cost"].editable is False
    assert COLUMN_BY_KEY["summary_incurred_cost"].editable is False
    assert COLUMN_BY_KEY["summary_pending_cost"].editable is False


def test_cost_code_override_service_retains_l1_l2_locks_and_inactive_l3_history(
    tmp_path,
) -> None:
    db = open_db(str(tmp_path / "override-contract.db"))
    service = CostCodeOverrideService(db)
    try:
        # Formula-incurred and L3 pending history remain audit-only.
        service.dao.upsert("local", "P1", "01-00-0000", "incurred", override_value="999")
        service.dao.upsert("local", "P1", "01-10-0000", "unincurred", override_value="888")
        assert service.snapshot_overrides_for_project("P1") == {
            "cc-01-10-0000": {"subject_unincurred_dynamic_cost": "888"}
        }
        assert len(service.dao.list_for_project("local", "P1", include_deleted=True)) == 2

        with pytest.raises(ValueError, match="incurred"):
            service.set_parent(
                "P1",
                "01-00-0000",
                "incurred",
                "100",
                all_descendants=[],
            )
        assert service.set_parent(
            "P1",
            "02-00-0000",
            "unincurred",
            "150",
            all_descendants=["02-10-0000", "02-10-0010"],
        ) == []
        assert service.set_leaf("P1", "02-10-0000", "unincurred", "600") == []
        service.dao.upsert("local", "P1", "02-10-0010", "unincurred", override_value="99999")
        historical = service.dao.get("local", "P1", "02-10-0010", "unincurred")
        with pytest.raises(ValueError, match="standard L1/L2"):
            service.set_leaf("P1", "02-10-0010", "unincurred", "0")
        with pytest.raises(ValueError, match="standard L1/L2"):
            service.clear("P1", "02-10-0010", "unincurred")

        snapshot = service.snapshot_overrides_for_project("P1")
        assert snapshot["cc-02-00-0000"]["subject_unincurred_dynamic_cost"] == "150"
        assert snapshot["cc-02-10-0000"]["subject_unincurred_dynamic_cost"] == "600"
        assert "cc-02-10-0010" not in snapshot

        # Clearing creates an active zero lock on only that cell.  Ancestor and
        # descendant locks remain independent.
        assert service.set_leaf("P1", "02-10-0000", "unincurred", "") == []
        assert service.get("P1", "02-10-0000", "unincurred") == "0"
        assert service.get("P1", "02-00-0000", "unincurred") == "150"
        assert service.get("P1", "02-10-0010", "unincurred") is None
        assert service.dao.get("local", "P1", "02-10-0010", "unincurred") == historical
        assert historical in service.export_project("P1")
        stored = service.dao.get("local", "P1", "02-10-0000", "unincurred")
        assert stored is not None
        assert stored["override_value"] == "0"
        assert int(stored["is_deleted"]) == 0
        assert stored["deleted_at"] is None

        with pytest.raises(ValueError, match="standard L1/L2"):
            service.set_leaf("P1", "02", "unincurred", "10")
    finally:
        db.close()


def test_cost_code_override_service_rejects_non_numeric_and_non_finite_pending(
    tmp_path,
) -> None:
    db = open_db(str(tmp_path / "invalid-pending-contract.db"))
    service = CostCodeOverrideService(db)
    try:
        with pytest.raises(ValueError, match="numeric"):
            service.set_leaf("P1", "01-10-0000", "unincurred", "abc")
        with pytest.raises(ValueError, match="finite"):
            service.set_leaf("P1", "01-10-0000", "unincurred", "NaN")
        with pytest.raises(ValueError, match="finite"):
            service.set_parent(
                "P1",
                "01-00-0000",
                "unincurred",
                "Inf",
                all_descendants=[],
            )
        assert service.dao.list_for_project("local", "P1", include_deleted=True) == []
    finally:
        db.close()


def test_cost_code_override_service_clear_api_keeps_pending_as_active_zero(tmp_path) -> None:
    db = open_db(str(tmp_path / "clear-api-zero-lock.db"))
    service = CostCodeOverrideService(db)
    try:
        service.set_parent(
            "P1",
            "01-00-0000",
            "unincurred",
            "150",
            all_descendants=[],
        )

        assert service.clear("P1", "01-00-0000", "unincurred") is True
        assert service.get("P1", "01-00-0000", "unincurred") == "0"
        stored = service.dao.get("local", "P1", "01-00-0000", "unincurred")
        assert stored is not None
        assert stored["override_value"] == "0"
        assert int(stored["is_deleted"]) == 0
        assert stored["deleted_at"] is None
        assert service.clear("P1", "01-00-0000", "unincurred") is False
    finally:
        db.close()


def test_repeated_ui_clear_of_zero_lock_is_a_true_noop(tmp_path) -> None:
    db = open_db(str(tmp_path / "repeated-clear-zero-lock.db"))
    enqueued: list[tuple[object, ...]] = []
    service = CostCodeOverrideService(
        db,
        enqueue_sync=lambda *args: enqueued.append(args),
    )
    try:
        service.set_leaf("P1", "01-10-0000", "unincurred", "")
        first = service.dao.get("local", "P1", "01-10-0000", "unincurred")
        assert first is not None
        assert first["override_value"] == "0"
        assert len(enqueued) == 1

        service.set_leaf("P1", "01-10-0000", "unincurred", "")
        second = service.dao.get("local", "P1", "01-10-0000", "unincurred")
        assert second is not None
        assert second["revision"] == first["revision"]
        assert len(enqueued) == 1
    finally:
        db.close()


@pytest.mark.parametrize(
    ("override_code", "override_value"),
    (
        ("01-00-0000", "150"),
        ("01-10-0000", "500"),
    ),
)
def test_total_only_cost_summary_applies_l1_l2_pending_lock(
    tmp_path,
    override_code: str,
    override_value: str,
) -> None:
    from costflow.services.project_views import _proj_level_three

    db = open_db(str(tmp_path / f"total-only-{override_code}.db"))
    presenter = CostSummaryPresenter(db)
    try:
        own_incurred = {
            "01-00-0000": 400.0,
            "01-10-0000": 300.0,
            "01-10-0010": 1200.0,
        }
        level_three = _proj_level_three(
            own_incurred,
            {},
            {override_code: override_value},
        )
        assert level_three is not None
        assert level_three[0] == float(override_value)

        values, _lineage = presenter._summary_row(
            {"project_id": "P1", "project_name": "Alpha"},
            {},
            2000.0,
            (),
            0.0,
            (),
            {},
            [],
            set(),
            commitment_incurred=1900.0,
            level_three=level_three,
            total_only_pending_override=True,
        )
        expected_pending = float(override_value)
        expected_dynamic = 1900.0 + expected_pending
        assert values["summary_pending_cost"] == expected_pending
        assert values["summary_dynamic_cost"] == expected_dynamic
        assert values["summary_budget_overrun"] == max(expected_dynamic - 2000.0, 0.0)
        assert values["summary_budget_surplus"] == max(2000.0 - expected_dynamic, 0.0)
    finally:
        db.close()


def test_project_level_pending_amount_write_is_rejected_and_history_is_ignored(
    tmp_path,
) -> None:
    db = open_db(str(tmp_path / "project-pending-contract.db"))
    service = ProjectProfileService(db)
    presenter = CostSummaryPresenter(db)
    try:
        with pytest.raises(ValueError, match="L1"):
            service.set_pending_cost_override("P1", "999")

        values, lineage = presenter._summary_row(
            {"project_id": "P1", "project_name": "Alpha"},
            {},
            100.0,
            (),
            40.0,
            (),
            {
                "override_pending_cost": {
                    "id": "legacy-project-pending",
                    "override_value": "999",
                    "is_deleted": 0,
                }
            },
            [],
            set(),
            commitment_incurred=40.0,
            level_three=(60.0, 0.0, 0.0),
        )
        assert values["summary_pending_cost"] == 60.0
        assert values["summary_dynamic_cost"] == 100.0
        assert "legacy-project-pending" not in lineage["summary_pending_cost"].included_override_ids
    finally:
        db.close()


def test_sqlite_business_repository_rejects_project_pending_amount(tmp_path) -> None:
    repository = SQLiteBusinessRepository(str(tmp_path / "bridge.db"))
    try:
        MasterDataMirrorDAO(repository.db).upsert_project(
            "local", "P1", "Alpha", "", project_number="P-001"
        )
        body = MutationDryRunRequest(
            operation="upsert",
            entity_type="project_cost_override",
            entity_id="P1:override_pending_cost",
            payload={
                "project_id": "P1",
                "field_key": "override_pending_cost",
                "new_value": "500",
            },
            client_mutation_id="pending-is-l1-only",
        )
        with pytest.raises(MutationRejected) as exc_info:
            repository._apply_project_cost_override(
                body,
                user=UserContext(user_id="editor", project_ids=["P1"]),
            )
        assert exc_info.value.code == "unsupported_field"
    finally:
        repository.db.close()


def test_sqlite_business_repository_commits_l1_l2_and_preserves_l3_history(tmp_path) -> None:
    repository = SQLiteBusinessRepository(str(tmp_path / "cost-code-bridge.db"))
    try:
        MasterDataMirrorDAO(repository.db).upsert_project(
            "local", "P1", "Alpha", "", project_number="P-001"
        )
        for code, description, level in (
            ("01-00-0000", "General requirements", 1),
            ("01-10-0000", "General requirements group", 2),
            ("01-10-0010", "General requirements detail", 3),
        ):
            repository.db.execute(
                """
                INSERT INTO cloud_cost_code_dict(
                    org_id, code, description, level, created_at, updated_at
                ) VALUES('local',?,?,?,?,?)
                """,
                (code, description, level, "1", "1"),
            )

        service = CostCodeOverrideService(repository.db)
        service.dao.upsert("local", "P1", "01-10-0010", "unincurred", override_value="0")

        async def _commit_all() -> None:
            impact = ImpactGraph().resolve("upsert", "cost_code_override")
            user = UserContext(user_id="editor", project_ids=["P1"])
            for index, (code, level, value) in enumerate(
                (
                    ("01-00-0000", 1, "150"),
                    ("01-10-0000", 2, "600"),
                ),
                start=1,
            ):
                body = MutationDryRunRequest(
                    operation="upsert",
                    entity_type="cost_code_override",
                    entity_id=f"P1:{code}:unincurred",
                    base_revision=0,
                    payload={
                        "project_id": "P1",
                        "cost_code": code,
                        "field_key": "unincurred",
                        "cost_code_level": level,
                        "new_value": value,
                    },
                    client_mutation_id=f"sqlite-cost-code-{index}",
                    idempotency_key=f"sqlite-cost-code-{index}",
                )
                response = await repository.commit_mutation(
                    body,
                    user=user,
                    impact=impact,
                    operation_id=f"sqlite-operation-{index}",
                    diagnostics_id=f"sqlite-diagnostics-{index}",
                )
                assert response.revision == 1

        asyncio.run(_commit_all())
        with pytest.raises(MutationRejected) as rejected:
            repository._apply_cost_code_override(
                MutationDryRunRequest(
                    operation="upsert", entity_type="cost_code_override",
                    entity_id="P1:01-10-0010:unincurred", base_revision=1,
                    payload={"project_id": "P1", "cost_code": "01-10-0010",
                             "field_key": "unincurred", "cost_code_level": 3,
                             "new_value": "888"},
                    client_mutation_id="reject-l3", idempotency_key="reject-l3",
                ), user=UserContext(user_id="editor", project_ids=["P1"]),
            )
        assert rejected.value.code == "unsupported_cost_code_level"
        rows = repository.db.fetchall(
            """
            SELECT cost_code, override_value, revision, is_deleted
            FROM cloud_cost_code_overrides
            WHERE org_id='local' AND project_id='P1' AND field_key='unincurred'
            ORDER BY cost_code
            """
        )
        assert [tuple(row) for row in rows] == [
            ("01-00-0000", "150", 1, 0),
            ("01-10-0000", "600", 1, 0),
            ("01-10-0010", "0", 1, 0),
        ]

        async def _clear_l2_only() -> None:
            body = MutationDryRunRequest(
                operation="upsert",
                entity_type="cost_code_override",
                entity_id="P1:01-10-0000:unincurred",
                base_revision=1,
                payload={
                    "project_id": "P1",
                    "cost_code": "01-10-0000",
                    "field_key": "unincurred",
                    "cost_code_level": 2,
                    "new_value": "",
                },
                client_mutation_id="sqlite-clear-l2",
                idempotency_key="sqlite-clear-l2",
            )
            response = await repository.commit_mutation(
                body,
                user=UserContext(user_id="editor", project_ids=["P1"]),
                impact=ImpactGraph().resolve("upsert", "cost_code_override"),
                operation_id="sqlite-operation-clear-l2",
                diagnostics_id="sqlite-diagnostics-clear-l2",
            )
            assert response.revision == 2

        asyncio.run(_clear_l2_only())
        rows = repository.db.fetchall(
            """
            SELECT cost_code, override_value, revision, is_deleted, deleted_at
            FROM cloud_cost_code_overrides
            WHERE org_id='local' AND project_id='P1' AND field_key='unincurred'
            ORDER BY cost_code
            """
        )
        assert [tuple(row)[:4] for row in rows] == [
            ("01-00-0000", "150", 1, 0),
            ("01-10-0000", "0", 2, 0),
            ("01-10-0010", "0", 1, 0),
        ]
        assert rows[0]["deleted_at"] is None
        assert rows[1]["deleted_at"] is None
        assert rows[2]["deleted_at"] is None
    finally:
        repository.db.close()


def test_local_controller_routes_only_standard_cost_code_header_pending_writes() -> None:
    from costflow.app.main_window import MainWindow

    window = MainWindow.__new__(MainWindow)
    window._v2_cloud_authority_active = lambda: False
    window._v2_active_scope_single_project_id = lambda: "P1"
    calls: list[tuple] = []
    window._v2_save_cost_code_override = lambda *args: calls.append(("code", *args)) or True
    window._v2_save_analysis_override = lambda *args: calls.append(("legacy", *args))
    window._v2_save_cost_summary_field = lambda *args: calls.append(("summary", *args))
    window._v2_bump_data_gen = lambda: calls.append(("bump",))
    window._v2_optimistic_three_cols_patch = lambda *args: calls.append(("patch", *args))
    window._v2_refresh_grid = lambda *args, **kwargs: calls.append(("refresh",))
    window._v2_row_id_to_record_id = lambda _row_id: -1

    window._v2_apply_cell_edit(
        "cc-01-00-0000", "subject_incurred_dynamic_cost", "123", "100"
    )
    window._v2_apply_cell_edit(
        "cc-01", "subject_unincurred_dynamic_cost", "123", "100"
    )
    window._v2_apply_cell_edit(
        "flow-101", "subject_unincurred_dynamic_cost", "123", "100"
    )
    window._v2_apply_cell_edit(
        "split-101-1", "subject_unincurred_dynamic_cost", "123", "100"
    )
    window._v2_apply_cell_edit("summary-P1", "summary_pending_cost", "123", "100")
    assert calls == []

    for row_id, value in (
        ("cc-01-00-0000", "150"),
        ("cc-01-10-0000", "600"),
    ):
        window._v2_apply_cell_edit(
            row_id,
            "subject_unincurred_dynamic_cost",
            value,
            "100",
        )

    assert [call[1] for call in calls if call[0] == "code"] == [
        "cc-01-00-0000",
        "cc-01-10-0000",
    ]
    assert not any(call[0] == "legacy" for call in calls)


def test_multi_project_cost_code_pending_is_visibly_read_only(request) -> None:
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("zh")

    from costflow.app.main_window import MainWindow

    window = MainWindow.__new__(MainWindow)
    window._v2_view_mode = ViewMode.COST_CODE
    window._v2_active_scope_single_project_id = lambda: None
    row = GridRow("cc-01-10-0000", -1, 0, is_group=True)
    row.raw_cells["cc_code"] = "01-10-0000"
    row.editable_override.add("subject_unincurred_dynamic_cost")

    window._v2_apply_cost_code_pending_edit_scope([row])

    assert "subject_unincurred_dynamic_cost" not in row.editable_override
    assert "subject_unincurred_dynamic_cost" in row.readonly_override
    assert "single project" in row.tooltips["subject_unincurred_dynamic_cost"].lower() or "单个项目" in row.tooltips["subject_unincurred_dynamic_cost"]


def test_failed_pending_save_restores_cell_and_shows_failure(monkeypatch, request) -> None:
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("zh")

    import costflow.app.controllers.editing as editing
    from costflow.app.main_window import MainWindow

    patched = []
    messages = []

    class _Model:
        def patch_cells(self, updates):
            patched.append(updates)

    class _Grid:
        @staticmethod
        def grid_model():
            return _Model()

    window = MainWindow.__new__(MainWindow)
    window._v2_cloud_authority_active = lambda: False
    window._v2_active_scope_single_project_id = lambda: "P1"
    window._v2_row_id_to_record_id = lambda _row_id: -1
    window._v2_dyn_grid = _Grid()
    window._v2_save_cost_code_override = lambda *_args: False
    window._v2_last_cost_code_override_error = "save_failed"
    monkeypatch.setattr(
        editing.QMessageBox,
        "warning",
        lambda _parent, title, message: messages.append((title, message)),
    )

    window._v2_apply_cell_edit(
        "cc-01-10-0000", "subject_unincurred_dynamic_cost", "900", "800"
    )

    assert patched == [
        {"cc-01-10-0000": {"subject_unincurred_dynamic_cost": "800"}}
    ]
    assert messages and "原值已恢复" in messages[0][1]
