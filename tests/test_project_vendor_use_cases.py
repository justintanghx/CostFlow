from __future__ import annotations

from dataclasses import dataclass, field

from costflow.services.ports import (
    AuditEvent,
    PermissionCheck,
    ProjectIdentity,
    VendorIdentity,
)
from costflow.services.use_cases import (
    ProjectMasterEditCommand,
    ProjectMasterEditUseCase,
    VendorMasterEditCommand,
    VendorMasterEditUseCase,
)


@dataclass
class FakeProjectRepository:
    projects: dict[str, ProjectIdentity]
    mutations: list[tuple[str, str, str | bool]] = field(default_factory=list)

    def get_project(self, project_uid: str) -> ProjectIdentity | None:
        return self.projects.get(project_uid)

    def list_projects(self) -> tuple[ProjectIdentity, ...]:
        return tuple(self.projects.values())

    def rename_project(self, *, project_uid: str, project_name: str) -> ProjectIdentity:
        current = self.projects[project_uid]
        updated = ProjectIdentity(
            project_uid=current.project_uid,
            project_number=current.project_number,
            project_name=project_name,
            explicit_parent_uid=current.explicit_parent_uid,
            is_sub_row=current.is_sub_row,
        )
        self.projects[project_uid] = updated
        self.mutations.append(("rename", project_uid, project_name))
        return updated

    def set_project_number(self, *, project_uid: str, project_number: str) -> ProjectIdentity:
        current = self.projects[project_uid]
        updated = ProjectIdentity(
            project_uid=current.project_uid,
            project_number=project_number,
            project_name=current.project_name,
            explicit_parent_uid=current.explicit_parent_uid,
            is_sub_row=current.is_sub_row,
        )
        self.projects[project_uid] = updated
        self.mutations.append(("number", project_uid, project_number))
        return updated

    def set_project_sub_row(self, *, project_uid: str, is_sub_row: bool) -> ProjectIdentity:
        current = self.projects[project_uid]
        updated = ProjectIdentity(
            project_uid=current.project_uid,
            project_number=current.project_number,
            project_name=current.project_name,
            explicit_parent_uid=current.explicit_parent_uid,
            is_sub_row=is_sub_row,
        )
        self.projects[project_uid] = updated
        self.mutations.append(("sub_row", project_uid, is_sub_row))
        return updated


@dataclass
class FakeVendorRepository:
    vendors: dict[str, VendorIdentity]
    next_id: int = 1
    mutations: list[tuple[str, str, str]] = field(default_factory=list)

    def get_vendor(self, vendor_uid: str) -> VendorIdentity | None:
        return self.vendors.get(vendor_uid)

    def list_vendors(self) -> tuple[VendorIdentity, ...]:
        return tuple(self.vendors.values())

    def create_vendor(self, *, vendor_number: str = "", vendor_name: str = "") -> VendorIdentity:
        vendor_uid = f"vendor-{self.next_id}"
        self.next_id += 1
        created = VendorIdentity(
            vendor_uid=vendor_uid,
            vendor_number=vendor_number,
            vendor_name=vendor_name,
        )
        self.vendors[vendor_uid] = created
        self.mutations.append(("create", vendor_uid, vendor_number or vendor_name))
        return created

    def rename_vendor(self, *, vendor_uid: str, vendor_name: str) -> VendorIdentity:
        current = self.vendors[vendor_uid]
        updated = VendorIdentity(
            vendor_uid=current.vendor_uid,
            vendor_number=current.vendor_number,
            vendor_name=vendor_name,
            payee_name=current.payee_name,
            scope_of_work=current.scope_of_work,
        )
        self.vendors[vendor_uid] = updated
        self.mutations.append(("rename", vendor_uid, vendor_name))
        return updated

    def set_vendor_number(self, *, vendor_uid: str, vendor_number: str) -> VendorIdentity:
        current = self.vendors[vendor_uid]
        updated = VendorIdentity(
            vendor_uid=current.vendor_uid,
            vendor_number=vendor_number,
            vendor_name=current.vendor_name,
            payee_name=current.payee_name,
            scope_of_work=current.scope_of_work,
        )
        self.vendors[vendor_uid] = updated
        self.mutations.append(("number", vendor_uid, vendor_number))
        return updated

    def set_vendor_scope(self, *, vendor_uid: str, scope_of_work: str) -> VendorIdentity:
        current = self.vendors[vendor_uid]
        updated = VendorIdentity(
            vendor_uid=current.vendor_uid,
            vendor_number=current.vendor_number,
            vendor_name=current.vendor_name,
            payee_name=current.payee_name,
            scope_of_work=scope_of_work,
        )
        self.vendors[vendor_uid] = updated
        self.mutations.append(("scope", vendor_uid, scope_of_work))
        return updated


@dataclass
class FakePermissions:
    allowed: bool = True
    reason: str = ""
    checks: list[tuple[str, str]] = field(default_factory=list)

    def can_edit_business(self, *, actor_user_id: str, project_uid: str = "") -> PermissionCheck:
        self.checks.append((actor_user_id, project_uid))
        return PermissionCheck(allowed=self.allowed, reason=self.reason)


@dataclass
class FakeBusiness:
    sync_events: list[dict[str, object]] = field(default_factory=list)
    audit_events: list[AuditEvent] = field(default_factory=list)

    def enqueue_sync(
        self,
        *,
        entity_type: str,
        entity_key: str,
        action: str,
        payload,
    ) -> None:
        self.sync_events.append(
            {
                "entity_type": entity_type,
                "entity_key": entity_key,
                "action": action,
                "payload": dict(payload),
            }
        )

    def append_audit(self, event: AuditEvent) -> None:
        self.audit_events.append(event)


@dataclass
class FakeCache:
    invalidations: list[str] = field(default_factory=list)

    def invalidate(self, *, reason: str) -> None:
        self.invalidations.append(reason)


def _project_use_case(
    project_repo: FakeProjectRepository,
    permissions: FakePermissions | None = None,
    business: FakeBusiness | None = None,
    cache: FakeCache | None = None,
) -> tuple[ProjectMasterEditUseCase, FakePermissions, FakeBusiness, FakeCache]:
    perms = permissions or FakePermissions()
    writes = business or FakeBusiness()
    caches = cache or FakeCache()
    return (
        ProjectMasterEditUseCase(
            projects=project_repo,
            mutations=project_repo,
            permissions=perms,
            business=writes,
            cache=caches,
        ),
        perms,
        writes,
        caches,
    )


def _vendor_use_case(
    vendor_repo: FakeVendorRepository,
    permissions: FakePermissions | None = None,
    business: FakeBusiness | None = None,
    cache: FakeCache | None = None,
) -> tuple[VendorMasterEditUseCase, FakePermissions, FakeBusiness, FakeCache]:
    perms = permissions or FakePermissions()
    writes = business or FakeBusiness()
    caches = cache or FakeCache()
    return (
        VendorMasterEditUseCase(
            vendors=vendor_repo,
            mutations=vendor_repo,
            permissions=perms,
            business=writes,
            cache=caches,
        ),
        perms,
        writes,
        caches,
    )


def test_project_number_edit_is_light_refresh() -> None:
    repo = FakeProjectRepository(
        {
            "proj-1": ProjectIdentity("proj-1", "P-001", "Alpha"),
            "proj-2": ProjectIdentity("proj-2", "P-002", "Beta"),
        }
    )
    use_case, _, business, cache = _project_use_case(repo)
    result = use_case.execute(
        ProjectMasterEditCommand(
            actor_user_id="user-1",
            project_uid="proj-1",
            field_key="project_info_project_id",
            old_value="P-001",
            new_value="P-009",
        )
    )
    assert result.ok is True
    assert result.changed is True
    assert result.refresh_hint == "current_row_only"
    assert repo.projects["proj-1"].project_number == "P-009"
    assert len(business.sync_events) == 1
    assert len(business.audit_events) == 1
    assert cache.invalidations == ["master.display_number"]


def test_project_rename_triggers_master_refresh() -> None:
    repo = FakeProjectRepository({"proj-1": ProjectIdentity("proj-1", "P-001", "Alpha")})
    use_case, _, business, cache = _project_use_case(repo)
    result = use_case.execute(
        ProjectMasterEditCommand(
            actor_user_id="user-1",
            project_uid="proj-1",
            field_key="project_info_project_name",
            old_value="Alpha",
            new_value="Alpha Prime",
        )
    )
    assert result.ok is True
    assert result.refresh_hint == "master_data_changed"
    assert repo.projects["proj-1"].project_name == "Alpha Prime"
    assert len(business.sync_events) == 1
    assert len(business.audit_events) == 1
    assert cache.invalidations == ["master.business_name"]


def test_project_duplicate_number_and_name_are_rejected() -> None:
    repo = FakeProjectRepository(
        {
            "proj-1": ProjectIdentity("proj-1", "P-001", "Alpha"),
            "proj-2": ProjectIdentity("proj-2", "P-002", "Beta"),
        }
    )
    use_case, _, business, cache = _project_use_case(repo)
    duplicate_number = use_case.execute(
        ProjectMasterEditCommand(
            actor_user_id="user-1",
            project_uid="proj-1",
            field_key="project_info_project_id",
            old_value="P-001",
            new_value="P-002",
        )
    )
    duplicate_name = use_case.execute(
        ProjectMasterEditCommand(
            actor_user_id="user-1",
            project_uid="proj-1",
            field_key="project_info_project_name",
            old_value="Alpha",
            new_value="Beta",
        )
    )
    assert duplicate_number.ok is False
    assert "already exists" in duplicate_number.message
    assert duplicate_number.diagnostics == {
        "reason_code": "project_duplicate_number",
        "reason_params": {"value": "P-002"},
    }
    assert duplicate_name.ok is False
    assert "already exists" in duplicate_name.message
    assert duplicate_name.diagnostics == {
        "reason_code": "project_duplicate_name",
        "reason_params": {"value": "Beta"},
    }
    assert business.sync_events == []
    assert business.audit_events == []
    assert cache.invalidations == []


def test_project_hidden_uid_edit_is_rejected() -> None:
    repo = FakeProjectRepository({"proj-1": ProjectIdentity("proj-1", "P-001", "Alpha")})
    use_case, _, business, cache = _project_use_case(repo)
    result = use_case.execute(
        ProjectMasterEditCommand(
            actor_user_id="user-1",
            project_uid="proj-1",
            field_key="project_uid",
            old_value="proj-1",
            new_value="proj-2",
        )
    )
    assert result.ok is False
    assert "hidden" in result.message
    assert result.diagnostics["reason_code"] == "project_hidden_uid"
    assert business.sync_events == []
    assert business.audit_events == []
    assert cache.invalidations == []


def test_project_permission_denied_does_not_write() -> None:
    repo = FakeProjectRepository({"proj-1": ProjectIdentity("proj-1", "P-001", "Alpha")})
    permissions = FakePermissions(allowed=False, reason="Denied for test.")
    use_case, perms, business, cache = _project_use_case(repo, permissions=permissions)
    result = use_case.execute(
        ProjectMasterEditCommand(
            actor_user_id="user-2",
            project_uid="proj-1",
            field_key="project_info_project_name",
            old_value="Alpha",
            new_value="Gamma",
        )
    )
    assert result.ok is False
    assert result.message == "Denied for test."
    assert result.diagnostics == {
        "reason_code": "permission_denied",
        "reason_params": {},
    }
    assert perms.checks == [("user-2", "proj-1")]
    assert repo.mutations == []
    assert business.sync_events == []
    assert business.audit_events == []
    assert cache.invalidations == []


def test_project_noop_skips_sync_and_audit() -> None:
    repo = FakeProjectRepository({"proj-1": ProjectIdentity("proj-1", "P-001", "Alpha")})
    use_case, _, business, cache = _project_use_case(repo)
    result = use_case.execute(
        ProjectMasterEditCommand(
            actor_user_id="user-1",
            project_uid="proj-1",
            field_key="project_info_project_id",
            old_value="P-001",
            new_value="P-001",
        )
    )
    assert result.ok is True
    assert result.changed is False
    assert result.refresh_hint == "current_row_only"
    assert repo.mutations == []
    assert business.sync_events == []
    assert business.audit_events == []
    assert cache.invalidations == []


def test_vendor_number_edit_is_light_refresh() -> None:
    repo = FakeVendorRepository(
        {
            "vendor-1": VendorIdentity("vendor-1", "V-001", "Acme"),
            "vendor-2": VendorIdentity("vendor-2", "V-002", "Beacon"),
        }
    )
    use_case, _, business, cache = _vendor_use_case(repo)
    result = use_case.execute(
        VendorMasterEditCommand(
            actor_user_id="user-1",
            vendor_uid="vendor-1",
            vendor_number="V-001",
            vendor_name="Acme",
            field_key="vendor_id",
            old_value="V-001",
            new_value="V-009",
        )
    )
    assert result.ok is True
    assert result.refresh_hint == "current_row_only"
    assert repo.vendors["vendor-1"].vendor_number == "V-009"
    assert len(business.sync_events) == 1
    assert len(business.audit_events) == 1
    assert cache.invalidations == ["master.display_number"]


def test_vendor_name_edit_triggers_master_refresh() -> None:
    repo = FakeVendorRepository({"vendor-1": VendorIdentity("vendor-1", "V-001", "Acme")})
    use_case, _, business, cache = _vendor_use_case(repo)
    result = use_case.execute(
        VendorMasterEditCommand(
            actor_user_id="user-1",
            vendor_uid="vendor-1",
            vendor_number="V-001",
            vendor_name="Acme",
            field_key="supplier_name",
            old_value="Acme",
            new_value="Acme Prime",
        )
    )
    assert result.ok is True
    assert result.refresh_hint == "master_data_changed"
    assert repo.vendors["vendor-1"].vendor_name == "Acme Prime"
    assert len(business.sync_events) == 1
    assert len(business.audit_events) == 1
    assert cache.invalidations == ["master.business_name"]


def test_vendor_duplicate_number_and_name_are_rejected() -> None:
    repo = FakeVendorRepository(
        {
            "vendor-1": VendorIdentity("vendor-1", "V-001", "Acme"),
            "vendor-2": VendorIdentity("vendor-2", "V-002", "Beacon"),
        }
    )
    use_case, _, business, cache = _vendor_use_case(repo)
    duplicate_number = use_case.execute(
        VendorMasterEditCommand(
            actor_user_id="user-1",
            vendor_uid="vendor-1",
            vendor_number="V-001",
            vendor_name="Acme",
            field_key="vendor_id",
            old_value="V-001",
            new_value="V-002",
        )
    )
    duplicate_name = use_case.execute(
        VendorMasterEditCommand(
            actor_user_id="user-1",
            vendor_uid="vendor-1",
            vendor_number="V-001",
            vendor_name="Acme",
            field_key="supplier_name",
            old_value="Acme",
            new_value="Beacon",
        )
    )
    assert duplicate_number.ok is False
    assert duplicate_number.diagnostics["reason_code"] == "vendor_duplicate_number"
    assert duplicate_number.diagnostics["reason_params"] == {"value": "V-002"}
    assert duplicate_name.ok is False
    assert duplicate_name.diagnostics["reason_code"] == "vendor_duplicate_name"
    assert duplicate_name.diagnostics["reason_params"] == {"value": "Beacon"}
    assert business.sync_events == []
    assert business.audit_events == []
    assert cache.invalidations == []


def test_vendor_hidden_uid_edit_and_permission_denial_do_not_write() -> None:
    repo = FakeVendorRepository({"vendor-1": VendorIdentity("vendor-1", "V-001", "Acme")})
    use_case, _, business, cache = _vendor_use_case(repo)
    hidden = use_case.execute(
        VendorMasterEditCommand(
            actor_user_id="user-1",
            vendor_uid="vendor-1",
            vendor_number="V-001",
            vendor_name="Acme",
            field_key="vendor_uid",
            old_value="vendor-1",
            new_value="vendor-2",
        )
    )
    assert hidden.ok is False
    assert hidden.diagnostics["reason_code"] == "vendor_hidden_uid"
    permissions = FakePermissions(allowed=False, reason="No vendor edit.")
    use_case, _, denied_business, denied_cache = _vendor_use_case(
        repo,
        permissions=permissions,
    )
    denied = use_case.execute(
        VendorMasterEditCommand(
            actor_user_id="user-2",
            vendor_uid="vendor-1",
            vendor_number="V-001",
            vendor_name="Acme",
            field_key="supplier_name",
            old_value="Acme",
            new_value="Other",
        )
    )
    assert denied.ok is False
    assert denied.message == "No vendor edit."
    assert denied.diagnostics["reason_code"] == "permission_denied"
    assert business.sync_events == []
    assert business.audit_events == []
    assert cache.invalidations == []
    assert denied_business.sync_events == []
    assert denied_business.audit_events == []
    assert denied_cache.invalidations == []


def test_vendor_noop_skips_sync_and_audit() -> None:
    repo = FakeVendorRepository({"vendor-1": VendorIdentity("vendor-1", "V-001", "Acme")})
    use_case, _, business, cache = _vendor_use_case(repo)
    result = use_case.execute(
        VendorMasterEditCommand(
            actor_user_id="user-1",
            vendor_uid="vendor-1",
            vendor_number="V-001",
            vendor_name="Acme",
            field_key="vendor_id",
            old_value="V-001",
            new_value="V-001",
        )
    )
    assert result.ok is True
    assert result.changed is False
    assert business.sync_events == []
    assert business.audit_events == []
    assert cache.invalidations == []


def test_vendor_non_identity_field_requires_vendor_id_with_stable_reason() -> None:
    repo = FakeVendorRepository({})
    use_case, _, business, cache = _vendor_use_case(repo)
    result = use_case.execute(
        VendorMasterEditCommand(
            actor_user_id="user-1",
            vendor_uid="",
            vendor_number="",
            vendor_name="",
            field_key="vendor_scope_of_work",
            old_value="",
            new_value="Electrical",
        )
    )
    assert result.ok is False
    assert result.diagnostics == {
        "reason_code": "vendor_id_required",
        "reason_params": {},
    }
    assert repo.mutations == []
    assert business.sync_events == []
    assert cache.invalidations == []
