"""Cloud source names, kept outside the authoritative project master."""

from __future__ import annotations

from typing import Any

from costflow.project_identity import (
    PROVISIONAL_PREFIX,
    ProjectIdentity,
    resolve_project_identity,
)
from costflow.schema import split_multi_token

from .models import UserContext
from .permissions import ROLE_SUPER_ADMIN


def merge_source_project_profiles(
    rows: list[dict[str, Any]], source_profiles: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Read source profile values under the confirmed owner without moving history.

    A direct standard-project value wins. Conflicting source aliases are read in
    newest-first order; the source rows remain separate for human review.
    """
    by_id = {str(row.get("project_id") or ""): row for row in rows}
    source_owners: set[str] = set()
    metadata = {"org_id", "project_id", "owner_project_id", "revision", "created_at",
                "updated_at", "is_deleted", "deleted_at", "profile_revision"}
    for source in source_profiles:
        owner = str(source.get("owner_project_id") or "")
        source_owners.add(owner)
        target = by_id.get(owner)
        if target is None:
            continue
        for key, value in source.items():
            if key not in metadata and key in target and target[key] in (None, "") and value not in (None, ""):
                target[key] = value
        target["profile_revision"] = max(
            int(target.get("profile_revision") or 0), int(source.get("revision") or 0),
        )
    for row in rows:
        if (not row.get("show_in_cost_summary")
                and (str(row.get("project_id") or "").startswith(PROVISIONAL_PREFIX)
                     or row.get("project_id") in source_owners)):
            row["show_in_cost_summary"] = "yes"
    return rows


async def resolve_import_project(cur: Any, source_name: Any) -> ProjectIdentity:
    await cur.execute(
        """select project_id,project_name,raw_json from cloud_project_master
        where org_id=%s and coalesce(is_deleted,0)=0 order by project_id""",
        ("local",),
    )
    return resolve_project_identity(source_name, await cur.fetchall())


async def reserve_import_project(cur: Any, identity: ProjectIdentity, user: UserContext) -> str:
    """Persist a source identity inside the caller's authorized transaction.

    An unknown project cannot inherit the permissions of a similarly named
    standard project. Only an explicit project grant or the existing super-admin
    role can create/use it; no authentication or action gate is bypassed.
    """
    project_id = identity.project_id
    allowed = {str(value or "").strip() for value in user.project_ids}
    if identity.state == "confirmed":
        if user.role != ROLE_SUPER_ADMIN and project_id not in allowed:
            from .repository import MutationRejected

            raise MutationRejected(403, "project_access_denied", "project is outside the import scope")
        return project_id
    if not project_id.startswith(PROVISIONAL_PREFIX):
        raise ValueError("invalid_provisional_project_identity")
    if user.role != ROLE_SUPER_ADMIN and project_id not in allowed:
        from .repository import MutationRejected

        raise MutationRejected(403, "project_access_denied", "provisional project needs an explicit scope")
    await cur.execute(
        """insert into cloud_provisional_project_names(org_id,project_id,source_project_name)
        values(%s,%s,%s) on conflict(org_id,project_id) do nothing""",
        (user.org_id, project_id, identity.source_name),
    )
    await cur.execute(
        """select source_project_name from cloud_provisional_project_names
        where org_id=%s and project_id=%s for update""",
        (user.org_id, project_id),
    )
    if await cur.fetchone() is None:
        raise RuntimeError("provisional_project_reservation_missing")
    return project_id


async def refresh_project_name_ownership(cur: Any) -> bool:
    """Rebind only unique confirmed names/aliases; retain every source row."""
    await cur.execute(
        """select project_id,project_name,raw_json from cloud_project_master
        where org_id=%s and coalesce(is_deleted,0)=0 order by project_id""",
        ("local",),
    )
    masters = [dict(row) for row in await cur.fetchall()]
    await cur.execute(
        """select project_id,source_project_name,resolved_project_id
        from cloud_provisional_project_names where org_id=%s order by project_id for update""",
        ("local",),
    )
    changed = False
    for row in await cur.fetchall():
        identity = resolve_project_identity(row["source_project_name"], masters)
        target = identity.project_id if identity.state == "confirmed" else ""
        if target != (row["resolved_project_id"] or ""):
            await cur.execute(
                """update cloud_provisional_project_names
                set resolved_project_id=%s,updated_at=now(),revision=revision+1
                where org_id=%s and project_id=%s""",
                (target, "local", row["project_id"]),
            )
            changed = True
    return changed


async def reserve_source_row_names(cur: Any, rows: list[dict[str, Any]]) -> bool:
    """Register changed flow source names under its existing import authorization.

    This runs after the source import has passed its permission, preview and
    conflict checks, but before project candidate scopes are captured. It does
    not infer identity from a project number or an address-only field.
    """
    names = sorted({
        token.strip()
        for row in rows
        for token in split_multi_token(str(row.get("desc_project") or ""))
        if token.strip()
    })
    if not names:
        return False
    await cur.execute(
        """select project_id,project_name,raw_json from cloud_project_master
        where org_id=%s and coalesce(is_deleted,0)=0 order by project_id""",
        ("local",),
    )
    masters = [dict(row) for row in await cur.fetchall()]
    pending = {
        identity.project_id: identity.source_name
        for name in names
        if (identity := resolve_project_identity(name, masters)).state != "confirmed"
    }
    if not pending:
        return False
    await cur.execute(
        """select project_id from cloud_provisional_project_names
        where org_id=%s and project_id=any(%s::text[])""",
        ("local", sorted(pending)),
    )
    existing = {str(row["project_id"]) for row in await cur.fetchall()}
    missing = sorted(set(pending) - existing)
    if not missing:
        return False
    from .dependency_scopes import lock_global_scope

    await lock_global_scope(cur, org_id="local")
    for project_id in missing:
        await cur.execute(
            """insert into cloud_provisional_project_names(org_id,project_id,source_project_name)
            values(%s,%s,%s) on conflict(org_id,project_id) do nothing""",
            ("local", project_id, pending[project_id]),
        )
    return True
