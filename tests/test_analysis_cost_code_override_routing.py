from __future__ import annotations

from costflow.app.controllers.analysis import AnalysisMixin


class _SingleTargetOverrideService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, str, str]] = []

    def set_leaf(
        self,
        project_id: str,
        cost_code: str,
        field_key: str,
        value: str,
        *,
        user_id: str,
    ) -> list[str]:
        self.calls.append((project_id, cost_code, field_key, value, user_id))
        return []

    def set_parent(self, *_args, **_kwargs) -> list[str]:
        raise AssertionError("controller must not use the cascading parent API")

    def clear(self, *_args, **_kwargs) -> bool:
        raise AssertionError("controller must not clear any separate hierarchy node")


class _HierarchyMustStayOpaque:
    @property
    def ordered(self):
        raise AssertionError("controller must not enumerate descendants")


class _Controller(AnalysisMixin):
    def __init__(self, service: _SingleTargetOverrideService) -> None:
        self._service = service
        self._costflow_cost_codes = _HierarchyMustStayOpaque()

    @staticmethod
    def _v2_cloud_authority_active() -> bool:
        return False

    @staticmethod
    def _v2_active_scope_single_project_id() -> str:
        return "project-1"

    def _v2_cost_code_override_service(self) -> _SingleTargetOverrideService:
        return self._service

    @staticmethod
    def _current_user_id() -> str:
        return "editor-1"


def test_local_controller_writes_or_clears_only_the_target_l1_l2_lock() -> None:
    service = _SingleTargetOverrideService()
    controller = _Controller(service)

    assert not controller._v2_save_cost_code_override(
        "flow-101", "subject_unincurred_dynamic_cost", "900"
    )
    assert not controller._v2_save_cost_code_override(
        "split-101-1", "subject_unincurred_dynamic_cost", "900"
    )
    assert service.calls == []

    assert controller._v2_save_cost_code_override(
        "cc-01-00-0000", "subject_unincurred_dynamic_cost", "100"
    )
    assert controller._v2_save_cost_code_override(
        "cc-01-10-0000", "subject_unincurred_dynamic_cost", "500"
    )
    assert not controller._v2_save_cost_code_override(
        "cc-01-10-0010", "subject_unincurred_dynamic_cost", ""
    )
    assert controller._v2_last_cost_code_override_error == "level_required"

    assert service.calls == [
        ("project-1", "01-00-0000", "unincurred", "100", "editor-1"),
        ("project-1", "01-10-0000", "unincurred", "500", "editor-1"),
    ]
