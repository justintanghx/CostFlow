from __future__ import annotations


def _conflict():
    from costflow.services.cloud_runtime import CloudRuntimeConflictError

    return CloudRuntimeConflictError(
        "field changed",
        current_value="云端值",
        current_revision="field-r8",
        modified_by="u2",
        modified_at="2026-07-13T12:00:00Z",
        diagnostics_id="diag-conflict",
    )


def test_conflict_dialog_exposes_authoritative_context_and_defaults_to_cancel(qapp):
    from costflow.views.cloud_revision_conflict_dialog import (
        CloudRevisionConflictDialog,
        ConflictDecision,
    )

    dialog = CloudRevisionConflictDialog(_conflict(), "我的值")
    try:
        assert dialog.decision is ConflictDecision.CANCEL
        assert dialog.cloud_value_label.text() == "云端值"
        assert dialog.proposed_value_label.text() == "我的值"
        visible = " ".join(
            label.text() for label in dialog.findChildren(type(dialog.cloud_value_label))
        )
        assert "field-r8" not in visible
        assert "修订" not in visible
    finally:
        dialog.close()


def test_conflict_dialog_requires_explicit_cloud_or_override_choice(qapp):
    from costflow.views.cloud_revision_conflict_dialog import (
        CloudRevisionConflictDialog,
        ConflictDecision,
    )

    use_cloud = CloudRevisionConflictDialog(_conflict(), "我的值")
    try:
        use_cloud.use_cloud_button.click()
        assert use_cloud.decision is ConflictDecision.USE_CLOUD
    finally:
        use_cloud.close()

    override = CloudRevisionConflictDialog(_conflict(), "我的值")
    try:
        override.override_button.click()
        assert override.decision is ConflictDecision.OVERRIDE
    finally:
        override.close()


def test_conflict_dialog_cancel_never_implies_override(qapp):
    from costflow.views.cloud_revision_conflict_dialog import (
        CloudRevisionConflictDialog,
        ConflictDecision,
    )

    dialog = CloudRevisionConflictDialog(_conflict(), {"value": "mine"})
    try:
        dialog.reject()
        assert dialog.decision is ConflictDecision.CANCEL
    finally:
        dialog.close()


def test_conflict_dialog_does_not_render_internal_preference_identity(qapp):
    from costflow.services.cloud_runtime import CloudRuntimeConflictError
    from costflow.views.cloud_revision_conflict_dialog import CloudRevisionConflictDialog

    internal_identity = "internal-user-identity-must-not-render"
    conflict = CloudRuntimeConflictError(
        "display preferences changed",
        current_value={
            "user_id": internal_identity,
            "view_key": "cost_code",
            "preferences": {"frozen_columns": 2},
        },
        current_revision="preference-r2",
        modified_by="Other User",
    )
    dialog = CloudRevisionConflictDialog(
        conflict,
        {
            "user_id": internal_identity,
            "view_key": "cost_code",
            "preferences": {"frozen_columns": 3},
        },
    )
    try:
        rendered = " ".join(
            (dialog.cloud_value_label.text(), dialog.proposed_value_label.text())
        )
        assert internal_identity not in rendered
        assert "user_id" not in rendered
        assert "frozen_columns" not in rendered
    finally:
        dialog.close()
