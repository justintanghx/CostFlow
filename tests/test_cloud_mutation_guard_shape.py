"""Authority fences reject unstructured probes before leaf command inspection."""
from types import MethodType, SimpleNamespace

from costflow.app.controllers.cloud_authority import CloudAuthorityMixin


def test_failed_leaf_fence_rejects_unstructured_command_without_grid_access():
    host = SimpleNamespace(_v2_isolated_failed_leaf_contexts=lambda: ({},))
    assert CloudAuthorityMixin._v2_isolated_failed_leaf_allows(host, object(), {}) is False
    assert not hasattr(host, "_v2_dyn_grid")


def test_last_known_fence_rejects_unstructured_command_without_queuing():
    host = SimpleNamespace(
        _v2_isolated_failed_leaf_contexts=lambda: (),
        _v2_cloud_runtime_instance=lambda: object(),
        _v2_cloud_showing_last_known=True,
    )
    host._v2_isolated_failed_leaf_allows = MethodType(
        CloudAuthorityMixin._v2_isolated_failed_leaf_allows, host
    )
    assert CloudAuthorityMixin._v2_dispatch_authoritative_mutation(host, object()) is False
    assert host._v2_cloud_last_mutation_error == {
        "message_key": "status.cloud.edit_rejected_incomplete"
    }
    assert "_v2_cloud_mutation_queue" not in host.__dict__


def test_waiting_draft_rejects_unstructured_payload_without_granting_exception():
    from costflow.services.waiting_draft_recovery import waiting_draft_supported

    for command in (object(), None, (), [], SimpleNamespace(payload=None),
                    SimpleNamespace(payload={"new_value": "x"}),
                    SimpleNamespace(payload={"new_value": "x"}, entity_type="project_profile")):
        assert waiting_draft_supported(command, {"field_key": "remark"}) is False


def test_waiting_draft_keeps_real_scalar_contracts_and_rejects_missing_fields():
    from costflow.services.cloud_runtime import MutationCommand
    from costflow.services.waiting_draft_recovery import waiting_draft_supported

    context = {"field_key": "summary_cost_owner",
               "scope_identity": ("alice", "org", "project", "cost_summary", ("project",))}
    base = dict(operation="upsert", entity_id="target", expected_revision="7",
                revision_scope="row", idempotency_key="new", client_mutation_id="new")
    profile = MutationCommand(**base, entity_type="project_profile", field_key="cost_owner",
                              payload={"field_key": "cost_owner", "new_value": "x"})
    scalar = MutationCommand(**base, entity_type="cost_code_override", field_key="cost",
                             payload={"new_value": "42"})
    assert waiting_draft_supported(profile, context) is True
    assert waiting_draft_supported(scalar, {"field_key": "cost"}) is True
    malformed = SimpleNamespace(entity_type="project_profile",
                                payload={"field_key": "cost_owner", "new_value": "x"})
    assert waiting_draft_supported(malformed, context) is False
