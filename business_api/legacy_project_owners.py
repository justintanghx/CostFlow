"""Non-deleting ownership for explicitly reviewed duplicate project identities.

The original master keys and every business foreign key remain unchanged.
Readers use the existing source-owner relation; the ordinary dependency guard
and financial publishers still determine when a replacement result is current.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from .change_events import canonical_content_hash
from .dependency_scopes import ScopeGuard, validate_projection_scope


def checked_source_owners(rows):
    """Accept only one-level mappings to an existing canonical identity."""
    owners = {}
    for row in rows:
        old = row["project_id"]
        current = row["resolved_project_id"]
        if (not isinstance(old, str) or not old.strip()
                or not isinstance(current, str) or not current.strip()
                or old == current or old.startswith("raw-project:")
                or current.startswith("raw-project:")
                or old in owners and owners[old] != current):
            raise ValueError("project_source_owner_invalid")
        owners[old] = current
    if set(owners) & set(owners.values()):
        raise ValueError("project_source_owner_chain")
    return owners


def source_project_scope(owners, project_ids):
    """Close only the selected owner groups, preserving the stored identities."""
    selected = set(project_ids)
    targets = {owners.get(project, project) for project in selected}
    return tuple(sorted(selected | targets | {
        old for old, current in owners.items() if current in targets
    }))


def canonical_project_ids(owners, project_ids):
    return tuple(sorted({owners.get(project, project) for project in project_ids}))


def source_owner_binding(owners):
    return canonical_content_hash(sorted(owners.items()))


def effective_project_sql(alias):
    if not alias.isidentifier():
        raise ValueError("project_source_owner_sql_alias_invalid")
    return ("coalesce((select owner.resolved_project_id from business_project_source_owners owner "
            f"where owner.org_id={alias}.org_id and owner.project_id={alias}.recognized_project_id),"
            f"{alias}.recognized_project_id)")


def effective_project_name_sql(alias):
    if not alias.isidentifier():
        raise ValueError("project_source_owner_sql_alias_invalid")
    return ("coalesce((select master.project_name from business_project_source_owners owner "
            "join cloud_project_master master on master.org_id=owner.org_id "
            "and master.project_id=owner.resolved_project_id and coalesce(master.is_deleted,0)=0 "
            f"where owner.org_id={alias}.org_id and owner.project_id={alias}.recognized_project_id),"
            f"{alias}.recognized_project_name)")


def effective_master_rows(rows, owners, *, id_key="project_id", raw_key="raw_json"):
    """Present one existing master, keeping old complete names as aliases."""
    copied = [deepcopy(row) for row in rows]
    by_id = {row[id_key]: row for row in copied}
    for old, current in owners.items():
        if old not in by_id:
            continue
        if current not in by_id:
            raise ValueError("project_source_owner_master_missing")
        target = by_id[current]
        raw = target.get(raw_key) or {}
        raw = json.loads(raw) if isinstance(raw, str) else dict(raw)
        aliases = raw.get("_api_name_aliases", [])
        if not isinstance(aliases, list) or any(not isinstance(v, str) or not v.strip() for v in aliases):
            raise ValueError("project_source_aliases_invalid")
        name = by_id[old]["project_name"]
        if name and name not in aliases:
            aliases = [*aliases, name]
        raw["_api_name_aliases"] = aliases
        target[raw_key] = raw
    result = [row for row in copied if row[id_key] not in owners]
    if owners:
        binding = source_owner_binding(owners)
        for row in result:
            row["legacy_project_uids"] = sorted(old for old, current in owners.items()
                                                if current == row[id_key])
            row["owner_binding_hash"] = binding
    return result


def read_source_owners(fetchall, *, org_id):
    return checked_source_owners(fetchall(
        "select project_id,resolved_project_id from business_project_source_owners "
        "where org_id=%s order by project_id", (org_id,)))


async def load_source_owners(cur, *, org_id):
    await cur.execute(
        "select project_id,resolved_project_id from business_project_source_owners "
        "where org_id=%s order by project_id", (org_id,))
    return checked_source_owners(await cur.fetchall())


def merge_source_project_profiles(rows, source_profiles, owners):
    """Keep current canonical profile values; old profiles are fallback only.

    The reader already joined the active canonical profile by its stable UID.
    A stored canonical column remains authoritative when cleared or zero; a
    retained alias must neither repopulate it nor replace its editing revision.
    Without a canonical profile, conflicting retained profiles still reject.
    """
    targets = {row["project_id"]: row for row in rows}
    metadata = {"org_id", "project_id", "revision", "created_at", "updated_at",
                "is_deleted", "deleted_at", "profile_revision"}
    source_profiles = tuple(source_profiles)
    canonical_profiles = {source["project_id"]: source for source in source_profiles
                          if source["project_id"] in targets}
    for project_id, profile in canonical_profiles.items():
        target = targets[project_id]
        for key, value in profile.items():
            if key not in metadata and key in target:
                target[key] = value
    for source in source_profiles:
        project_id = owners.get(source["project_id"], source["project_id"])
        target = targets.get(project_id)
        if target is None or source["project_id"] == project_id:
            continue
        canonical = canonical_profiles.get(project_id, {})
        for key, value in source.items():
            if key in metadata or key not in target or key in canonical or value in (None, ""):
                continue
            if target[key] not in (None, "") and target[key] != value:
                raise ValueError("project_source_owner_profile_conflict")
            target[key] = value
        if project_id not in canonical_profiles:
            target["profile_revision"] = max(int(target.get("profile_revision") or 0),
                                             int(source.get("revision") or 0))
    return rows

async def register_reviewed_source_owners(cur, *, guard, canonical_id, legacy_rows):
    """Register exact old masters inside the original directory transaction.

    ``legacy_rows`` is trusted source-version-bound bootstrap review data, not
    an HTTP/source-cell input. No name matching, third master, source rebuild,
    business-row update or soft deletion is performed here.
    """
    if (not isinstance(guard, ScopeGuard) or not guard.scope.global_write
            or guard.scope.org_id != "local" or guard.connection != id(cur.connection)
            or not isinstance(canonical_id, str) or not canonical_id
            or canonical_id.startswith("raw-project:")
            or not isinstance(legacy_rows, list) or not legacy_rows):
        raise ValueError("project_source_owner_review_invalid")
    reviewed = {}
    for item in legacy_rows:
        if (not isinstance(item, Mapping)
                or set(item) != {"project_id", "project_name", "revision", "raw_hash"}
                or not isinstance(item["project_id"], str) or not item["project_id"]
                or item["project_id"] == canonical_id
                or item["project_id"].startswith("raw-project:")
                or item["project_id"] in reviewed
                or not isinstance(item["project_name"], str) or not item["project_name"]
                or type(item["revision"]) is not int or item["revision"] <= 0
                or not isinstance(item["raw_hash"], str)
                or len(item["raw_hash"]) != 64
                or any(c not in "0123456789abcdef" for c in item["raw_hash"])):
            raise ValueError("project_source_owner_review_invalid")
        reviewed[item["project_id"]] = item
    await validate_projection_scope(cur, guard)
    ids = sorted({canonical_id, *reviewed})
    await cur.execute(
        "select project_id,project_name,raw_json,revision,is_deleted "
        "from cloud_project_master where org_id=%s and project_id=any(%s::text[]) "
        "order by project_id for update", (guard.scope.org_id, ids))
    masters = {row["project_id"]: row for row in await cur.fetchall()}
    if set(masters) != set(ids) or any(row["is_deleted"] for row in masters.values()):
        raise ValueError("project_source_owner_master_changed")
    for old, expected in reviewed.items():
        row = masters[old]
        raw = json.loads(row["raw_json"]) if isinstance(row["raw_json"], str) else row["raw_json"]
        if (row["project_name"] != expected["project_name"]
                or int(row["revision"]) != expected["revision"]
                or canonical_content_hash(raw or {}) != expected["raw_hash"]):
            raise ValueError("project_source_owner_master_changed")
    await cur.execute(
        "select legacy_project_id as project_id,canonical_project_id as resolved_project_id "
        "from cloud_legacy_project_owners where org_id=%s and is_active "
        "order by legacy_project_id for update", (guard.scope.org_id,))
    existing = checked_source_owners(await cur.fetchall())
    proposed = existing | {old: canonical_id for old in reviewed}
    if any(old in existing and existing[old] != canonical_id for old in reviewed):
        raise ValueError("project_source_owner_changed")
    checked_source_owners([{"project_id": old, "resolved_project_id": current}
                          for old, current in proposed.items()])
    # Do not make one source member an alias of another independently bound
    # member. The old master remains present and directly addressable.
    await cur.execute(
        "select 1 from business_api_entity_bindings where org_id=%s "
        "and entity_type='project_master' and entity_id=any(%s::text[]) "
        "and source_active limit 1", (guard.scope.org_id, list(reviewed)))
    if await cur.fetchone():
        raise ValueError("project_source_owner_active_binding")
    # These are the original merge protections. A label update is not consent
    # to choose a budget, discard an override, or combine project permissions.
    for table, column in (("cloud_project_cost_overrides", "project_id"),
                          ("cloud_cost_code_overrides", "project_id"),
                          ("cloud_user_project_permissions", "project_id")):
        await cur.execute(
            f"select 1 from {table} where org_id=%s and {column}=any(%s::text[]) "
            "and coalesce(is_deleted,0)=0 limit 1", (guard.scope.org_id, ids))
        if await cur.fetchone():
            raise ValueError("project_source_owner_override_or_permission_conflict")
    await cur.execute(
        "select 1 from cloud_custom_cell_values where org_id=%s "
        "and coalesce(is_deleted,0)=0 and exists(select 1 from unnest(%s::text[]) id "
        "where position(id in row_key)>0) limit 1", (guard.scope.org_id, ids))
    if await cur.fetchone():
        raise ValueError("project_source_owner_custom_edit_conflict")
    await cur.execute(
        "select project_id,version_id from cloud_project_budget_versions where org_id=%s "
        "and project_id=any(%s::text[]) and is_current=1 and coalesce(is_deleted,0)=0 "
        "order by project_id,version_id for update", (guard.scope.org_id, ids))
    if len(await cur.fetchall()) > 1:
        raise ValueError("project_source_owner_budget_conflict")
    await cur.execute(
        "select to_jsonb(profile) as data from cloud_project_profile profile where org_id=%s "
        "and project_id=any(%s::text[]) and coalesce(is_deleted,0)=0 "
        "order by project_id for update", (guard.scope.org_id, ids))
    profiles = [dict(row["data"]) for row in await cur.fetchall()]
    # Validate all nonempty values even when the presentation does not select
    # the field; the original rows are retained rather than overwritten.
    metadata = {"org_id", "project_id", "created_at", "updated_at", "revision",
                "is_deleted", "deleted_at"}
    values = {}
    for profile in profiles:
        for key, value in profile.items():
            if key not in metadata and value not in (None, ""):
                values.setdefault(key, set()).add(json.dumps(value, sort_keys=True))
    if any(len(found) > 1 for found in values.values()):
        raise ValueError("project_source_owner_profile_conflict")
    for old, expected in reviewed.items():
        await cur.execute(
            "insert into cloud_legacy_project_owners "
            "(org_id,legacy_project_id,canonical_project_id,is_active,source_name,source_master_revision) "
            "values(%s,%s,%s,true,%s,%s) on conflict(org_id,legacy_project_id) do update set "
            "canonical_project_id=excluded.canonical_project_id,is_active=true,"
            "source_name=excluded.source_name,source_master_revision=excluded.source_master_revision,"
            "revision=cloud_legacy_project_owners.revision+1,updated_at=now() "
            "where not cloud_legacy_project_owners.is_active",
            (guard.scope.org_id, old, canonical_id, expected["project_name"], expected["revision"]))
    await validate_projection_scope(cur, guard)
    return {"source_owner_count": len(reviewed),
            "source_owner_hash": canonical_content_hash(sorted(proposed.items()))}


# Existing explicit cutover API retained unchanged; the directory path above
# does not call it. Its recognizer dependency is loaded only by that old API.

def _identity_set(canonical_id: str, legacy_ids: tuple[str, ...]) -> tuple[str, ...]:
    ids = (canonical_id, *legacy_ids)
    if (not canonical_id or not legacy_ids or any(not value for value in ids)
            or len(ids) != len(set(ids))
            or any(value.startswith("raw-project:") for value in ids)):
        raise ValueError("invalid_legacy_project_identity_set")
    return ids


async def publish_legacy_project_consolidation(
    cur: Any, job: dict[str, Any], prepared: Any, *, canonical_id: str,
    legacy_ids: tuple[str, ...], expected_master_revisions: Mapping[str, int],
    input_proofs_by_project: Mapping[str, Any],
    legacy_input_proofs_by_project: Mapping[str, Any] | None = None,
) -> Any:
    """Publish the replacement and switch ownership in one caller transaction.

    The candidate must have been calculated with these proposed source owners
    and independently sealed under the current input snapshot. This function
    never starts/commits a transaction or creates a project master.
    """
    _identity_set(canonical_id, legacy_ids)
    if (prepared.replay is not None
            or not (prepared.copy_forward or prepared.project_ids == (canonical_id,))
            or set(prepared.values_by_project) != {canonical_id}
            or set(input_proofs_by_project) != {canonical_id}
            or prepared.proposed_source_owners != tuple(sorted(
                (old_id, canonical_id) for old_id in legacy_ids
            ))):
        raise RuntimeError("legacy_identity_replacement_candidate_incomplete")
    guard = job.get("_dependency_guard")
    if (not isinstance(guard, ScopeGuard) or not guard.scope.global_write
            or not {canonical_id, *legacy_ids} <= set(guard.scope.project_ids)):
        raise RuntimeError("legacy_identity_publication_guard_missing")
    _require_legacy_input_proofs(
        guard, canonical_id, legacy_ids,
        input_proofs_by_project, legacy_input_proofs_by_project,
    )
    # Existing project readers still filter current FLOW/split rows by the
    # stored recognized ID. Retiring their owners before shared reprojection
    # would hide 25/4 currently observed Berlyn FLOW rows, among others.
    await _require_reprojected_sources(cur, legacy_ids)
    from .project_rollup_jobs import publish_prepared_project_rollup

    result = await publish_prepared_project_rollup(
        cur, job, prepared, input_proofs_by_project=input_proofs_by_project,
        retired_project_ids=legacy_ids,
    )
    activated = await activate_legacy_project_owners(
        cur, guard=guard, canonical_id=canonical_id, legacy_ids=legacy_ids,
        expected_master_revisions=expected_master_revisions,
        output_revision=result.output_revision,
    )
    if not activated:
        raise RuntimeError("legacy_identity_cutover_replayed")
    return result


def _require_legacy_input_proofs(
    guard: ScopeGuard, canonical_id: str, legacy_ids: tuple[str, ...],
    canonical_proofs: Mapping[str, Any], legacy_proofs: Mapping[str, Any] | None,
) -> None:
    """Bind prepared old-owner input versions to the final global fence."""
    if (not isinstance(legacy_proofs, Mapping)
            or set(legacy_proofs) != set(legacy_ids)
            or set(canonical_proofs) != {canonical_id}):
        raise RuntimeError("legacy_identity_source_input_proofs_missing")
    from .project_publication_inputs import _proof_versions
    from .read_models import ReadModelUnavailable

    versions = dict(guard.versions)
    for project_id, sealed in {**canonical_proofs, **legacy_proofs}.items():
        proof = sealed.get("proof") if isinstance(sealed, dict) else None
        if not isinstance(proof, dict) or canonical_content_hash(proof) != sealed.get("hash"):
            raise RuntimeError("legacy_identity_source_input_proof_invalid")
        try:
            expected = _proof_versions(proof, org_id="local", project_id=project_id)
        except ReadModelUnavailable as error:
            raise RuntimeError("legacy_identity_source_input_proof_invalid") from error
        if (set(expected) != {"global", f"project:{project_id}"}
                or any(versions.get(key) != value for key, value in expected.items())):
            raise RuntimeError("legacy_identity_source_inputs_changed")


async def _require_reprojected_sources(cur: Any, legacy_ids: tuple[str, ...]) -> None:
    """Never hide current FLOW/split facts by retiring their old project IDs."""
    for table, modified_condition in (
        ("business_flow_projection_leaf_rows", "is_user_modified=true"),
        ("split_rows", "is_user_modified<>0"),
    ):
        await cur.execute(
            f"select exists(select 1 from {table} where org_id=%s "
            f"and recognized_project_id=any(%s::text[]) "
            f"and {modified_condition}) as old_manual_present",
            ("local", list(legacy_ids)),
        )
        if (await cur.fetchone())["old_manual_present"]:
            raise RuntimeError("legacy_identity_manual_flow_needs_transfer")
    # The two migration-019 projection tables are retained historical caches;
    # no current product reader uses them. The current FLOW authority is the
    # leaf table and its active financial fingerprint. Do not rewrite those
    # historical cache rows merely to make an owner cutover appear complete.
    for table, column, active_condition in (
        ("business_flow_projection_leaf_rows", "recognized_project_id", "true"),
        ("business_flow_leaf_financial_fingerprints", "project_id", "input_active"),
        ("split_rows", "recognized_project_id", "coalesce(is_deleted,0)=0"),
        ("business_supplier_rollup_rows", "project_id", "true"),
    ):
        # Fixed schema identifiers; only bound IDs reach the SQL parameter.
        await cur.execute(
            f"select exists(select 1 from {table} where org_id=%s "
            f"and {column}=any(%s::text[]) and {active_condition}) as old_owner_present",
            ("local", list(legacy_ids)),
        )
        if (await cur.fetchone())["old_owner_present"]:
            raise RuntimeError("legacy_identity_current_projection_not_rebuilt")


async def _require_publication_guard(
    cur: Any, guard: ScopeGuard, ids: tuple[str, ...], output_revision: int,
    required_published_ids: set[str], absent_published_ids: set[str],
) -> None:
    if (not isinstance(guard, ScopeGuard) or guard.scope.org_id != "local"
            or not guard.scope.global_write or not set(ids) <= set(guard.scope.project_ids)
            or not {f"project:{value}" for value in ids} <= set(guard.scope.write_keys)
            or guard.connection != id(cur.connection) or output_revision <= 0):
        raise RuntimeError("legacy_identity_publication_guard_missing")
    await cur.execute("select txid_current() as transaction_id")
    if (await cur.fetchone())["transaction_id"] != guard.transaction_id:
        raise RuntimeError("legacy_identity_publication_transaction_changed")
    await cur.execute(
        "select revision from business_projection_revisions "
        "where projection_key='project_rollup' for update"
    )
    pointer = await cur.fetchone()
    if pointer is None or int(pointer["revision"]) != output_revision:
        raise RuntimeError("legacy_identity_financial_pointer_not_published")
    await cur.execute(
        "select project_id from business_project_financial_publications "
        "where org_id=%s and output_revision=%s and project_id=any(%s::text[])",
        ("local", output_revision, list(ids)),
    )
    published = {row["project_id"] for row in await cur.fetchall()}
    if not required_published_ids <= published or published & absent_published_ids:
        raise RuntimeError("legacy_identity_financial_membership_mismatch")


async def _locked_masters(cur: Any, ids: tuple[str, ...]) -> dict[str, dict[str, Any]]:
    await cur.execute(
        "select project_id,project_name,raw_json,revision,is_deleted "
        "from cloud_project_master where org_id=%s and project_id=any(%s::text[]) "
        "order by project_id for update", ("local", list(ids)),
    )
    rows = {str(row["project_id"]): dict(row) for row in await cur.fetchall()}
    if set(rows) != set(ids):
        raise RuntimeError("legacy_identity_master_missing")
    return rows


async def _require_unambiguous_inputs(
    cur: Any, canonical_id: str, legacy_ids: tuple[str, ...],
    masters: Mapping[str, Mapping[str, Any]],
) -> None:
    from costflow.project_identity import resolve_project_identity

    # The global scope fence prevents a concurrent name/alias edit while this
    # complete active-master authority is checked and the cutover is committed.
    await cur.execute(
        "select project_id,project_name,raw_json,is_deleted from cloud_project_master "
        "where org_id=%s and coalesce(is_deleted,0)=0 order by project_id", ("local",),
    )
    active = [dict(row) for row in await cur.fetchall()
              if row["project_id"] not in legacy_ids]
    for old_id in legacy_ids:
        identity = resolve_project_identity(masters[old_id]["project_name"], active)
        if identity.state != "confirmed" or identity.project_id != canonical_id:
            raise RuntimeError("legacy_identity_name_not_uniquely_confirmed")

    await cur.execute(
        "select project_id from cloud_project_cost_overrides "
        "where org_id=%s and project_id=any(%s::text[]) "
        "and coalesce(is_deleted,0)=0 for update",
        ("local", [canonical_id, *legacy_ids]),
    )
    for row in await cur.fetchall():
        if row["project_id"] in legacy_ids:
            # The financial overlay reader still reads the canonical key.
            # Even a single old manual value would be hidden by this cutover.
            raise RuntimeError("legacy_identity_manual_override_needs_transfer")

    for table, column, code in (
        ("cloud_custom_cell_values", "row_key", "legacy_identity_custom_edit_needs_transfer"),
        ("cloud_user_project_permissions", "project_id", "legacy_identity_grant_needs_review"),
    ):
        # These are fixed, reviewed identifiers, not user-controlled SQL.
        await cur.execute(
            f"select 1 from {table} where org_id=%s "
            f"and {column}=any(%s::text[]) and coalesce(is_deleted,0)=0 limit 1",
            ("local", list(legacy_ids)),
        )
        if await cur.fetchone() is not None:
            raise RuntimeError(code)

    await cur.execute(
        "select project_id,to_jsonb(profile) as data from cloud_project_profile profile "
        "where org_id=%s and project_id=any(%s::text[]) "
        "and coalesce(is_deleted,0)=0 for update",
        ("local", [canonical_id, *legacy_ids]),
    )
    profile_values: dict[str, set[str]] = {}
    metadata = {"org_id", "project_id", "created_at", "updated_at", "revision",
                "is_deleted", "deleted_at"}
    for row in await cur.fetchall():
        for key, value in row["data"].items():
            if key not in metadata and value not in (None, ""):
                profile_values.setdefault(key, set()).add(str(value))
    if any(len(values) > 1 for values in profile_values.values()):
        raise RuntimeError("legacy_identity_project_profile_conflict")

    await cur.execute(
        "select project_id,version_id from cloud_project_budget_versions "
        "where org_id=%s and project_id=any(%s::text[]) and is_current=1 "
        "and coalesce(is_deleted,0)=0 for update",
        ("local", [canonical_id, *legacy_ids]),
    )
    if len(await cur.fetchall()) > 1:
        # The normal calculation selects a current budget; two live versions
        # require a reviewed source/version choice, not a timestamp guess.
        raise RuntimeError("legacy_identity_budget_version_conflict")


async def activate_legacy_project_owners(
    cur: Any, *, guard: ScopeGuard, canonical_id: str,
    legacy_ids: tuple[str, ...], expected_master_revisions: Mapping[str, int],
    output_revision: int,
) -> bool:
    """Complete a prepared merger in the publisher's existing transaction.

    The new immutable publication must already contain the canonical owner
    and omit both old owners. A transaction rollback restores the old pointer,
    master visibility and owner map together. No commit is performed here.
    """
    ids = _identity_set(canonical_id, legacy_ids)
    await _require_publication_guard(cur, guard, ids, output_revision,
                                     {canonical_id}, set(legacy_ids))
    masters = await _locked_masters(cur, ids)
    await cur.execute(
        "select legacy_project_id,canonical_project_id,is_active "
        "from cloud_legacy_project_owners where org_id=%s "
        "and legacy_project_id=any(%s::text[]) order by legacy_project_id for update",
        ("local", list(legacy_ids)),
    )
    existing = {row["legacy_project_id"]: row for row in await cur.fetchall()}
    if existing:
        if (set(existing) == set(legacy_ids)
                and all(row["canonical_project_id"] == canonical_id and row["is_active"]
                        for row in existing.values())
                and all(masters[old_id]["is_deleted"] for old_id in legacy_ids)):
            return False
        raise RuntimeError("legacy_identity_partial_or_conflicting_owner")
    if (any(int(masters[project_id]["revision"]) != expected_master_revisions.get(project_id)
            for project_id in ids)
            or any(masters[project_id]["is_deleted"] for project_id in ids)):
        raise RuntimeError("legacy_identity_master_revision_changed")
    await _require_unambiguous_inputs(cur, canonical_id, legacy_ids, masters)
    for old_id in legacy_ids:
        await cur.execute(
            "insert into cloud_legacy_project_owners "
            "(org_id,legacy_project_id,canonical_project_id,is_active,source_name,"
            "source_master_revision) values(%s,%s,%s,true,%s,%s)",
            ("local", old_id, canonical_id, masters[old_id]["project_name"],
             expected_master_revisions[old_id]),
        )
    await cur.execute(
        "update cloud_project_master set is_deleted=1,deleted_at=now(),"
        "updated_at=now(),revision=revision+1 where org_id=%s "
        "and project_id=any(%s::text[]) and coalesce(is_deleted,0)=0",
        ("local", list(legacy_ids)),
    )
    if cur.rowcount != len(legacy_ids):
        raise RuntimeError("legacy_identity_master_cutover_incomplete")
    return True


async def verify_legacy_compensation_publication(
    cur: Any, *, guard: ScopeGuard, canonical_id: str,
    legacy_ids: tuple[str, ...], output_revision: int,
    non_deleting: bool = False,
    expected_master_revisions: Mapping[str, int] | None = None,
) -> None:
    """Require a fresh canonical publication before calling recovery complete.

    Directory recovery recalculates the committed source with the latest
    manual overlays and publishes another canonical version. It neither
    replays an older source packet nor deactivates the identity association.
    """
    ids = _identity_set(canonical_id, legacy_ids)
    await _require_publication_guard(cur, guard, ids, output_revision,
                                     {canonical_id}, set(legacy_ids))
    masters = await _locked_masters(cur, ids)
    await cur.execute(
        "select legacy_project_id,canonical_project_id,is_active "
        "from cloud_legacy_project_owners where org_id=%s "
        "and legacy_project_id=any(%s::text[]) order by legacy_project_id for update",
        ("local", list(legacy_ids)),
    )
    existing = {row["legacy_project_id"]: row for row in await cur.fetchall()}
    if set(existing) != set(legacy_ids) or any(
        row["canonical_project_id"] != canonical_id or not row["is_active"]
        for row in existing.values()
    ):
        raise RuntimeError("legacy_identity_compensation_owner_mismatch")
    if type(non_deleting) is not bool:
        raise RuntimeError("legacy_identity_compensation_mode_invalid")
    if non_deleting:
        if (not isinstance(expected_master_revisions, Mapping)
                or set(expected_master_revisions) != set(ids)
                or any(type(value) is not int or value <= 0
                       for value in expected_master_revisions.values())
                or any(masters[project]["is_deleted"]
                       or int(masters[project]["revision"]) != expected_master_revisions[project]
                       for project in ids)):
            raise RuntimeError("legacy_identity_compensation_master_changed")
    elif any(not masters[old_id]["is_deleted"] for old_id in legacy_ids):
        # The retained older cutover API still requires retired masters.
        raise RuntimeError("legacy_identity_compensation_master_changed")
