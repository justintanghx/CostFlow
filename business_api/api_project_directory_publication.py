"""Full project-name directory through the shared master-directory transaction."""
from __future__ import annotations

import json

from psycopg.types.json import Jsonb

from costflow.integrations.lark_master_candidates import validate_project_parent_ids

from .api_entity_bindings import upgrade_project_source_identity
from .api_master_source_publication import SOURCE
from .api_project_directory_capture import (
    LEGACY_PROTOCOL,
    MAX_MEMBERS,
    PROTOCOL,
    PREVIOUS_PROTOCOL,
    validate_project_directory_capture,
)
from .api_source_staging import digest
from .api_vendor_directory_publication import ApiVendorDirectoryPublication
from .api_vendor_source_publication import _verify_claim_binding


class ApiProjectDirectoryPublication(ApiVendorDirectoryPublication):
    def __init__(self, repository):
        super().__init__(repository, source=SOURCE, protocol=PROTOCOL,
                         validate=validate_project_directory_capture,
                         max_members=MAX_MEMBERS)

    def _payload(self, saved, claim, *, verify_claim=True):
        payload = saved["prepared_payload"]
        if (saved["state"] == "published" and isinstance(payload, dict)
                and payload.get("protocol") in {LEGACY_PROTOCOL, PREVIOUS_PROTOCOL}):
            if (payload.get("source_id") != self.source
                    or payload.get("scope_key") != self.scope_key
                    or digest(payload) != saved["request_hash"]):
                raise ValueError("api_project_directory_legacy_batch_changed")
            if verify_claim:
                _verify_claim_binding(payload, claim)
            return payload  # Immutable legacy receipts remain readable/idempotent.
        return super()._payload(saved, claim, verify_claim=verify_claim)

    async def _apply(self, cur, user, batch_id, payload, head, rows):
        # The caller already holds the source-head/global transaction lock.
        # Only the exact legacy provider name identity may be upgraded once;
        # subsequent renames are bound solely by the captured Project ID.
        upgraded = 0
        for row in rows:
            upgraded += bool(await upgrade_project_source_identity(
                cur, identity=row["identity"], values=row["values"],
                scope_key=self.scope_key, batch_id=batch_id,
                source_version=payload["source_version"]))
        result = await super()._apply(cur, user, batch_id, payload, head, rows)
        hierarchy = await self._apply_hierarchy(cur, rows)
        return result | hierarchy | {"changed": result["changed"] or bool(upgraded)
                                    or bool(hierarchy["parent_rows_updated"]),
                         "identity_upgraded_members": upgraded,
                         "source_identity_mode": "project-id"}


    async def _parent_bindings(self, cur, rows):
        await cur.execute(
            "select provider_key,provider_identity,entity_id from business_api_entity_bindings "
            "where org_id='local' and entity_type='project_master' and provider_key=any(%s::text[])",
            ([digest(row["identity"]) for row in rows],))
        bindings = {row["provider_key"]: row for row in await cur.fetchall()}
        ids = {}
        for row in rows:
            binding = bindings.get(digest(row["identity"]))
            if not binding or binding["provider_identity"] != row["identity"]:
                raise ValueError("api_project_directory_parent_binding_changed")
            ids[row["identity"][4][11:]] = binding["entity_id"]
        if len(set(ids.values())) != len(rows):
            raise ValueError("api_project_directory_parent_identity_ambiguous")
        return {ids[row["identity"][4][11:]]:
                ids[row["parent_source_id"]] if row["parent_source_id"] else ""
                for row in rows}

    async def _apply_hierarchy(self, cur, rows, *, desired_parent_uids=None, changed_rows=None):
        desired = (await self._parent_bindings(cur, rows)
                   if desired_parent_uids is None else desired_parent_uids)
        return await apply_project_parent_uids(cur, desired, changed_rows=changed_rows)

    async def _validate_unchanged(self, cur, user, head, rows):
        # A no-op source version must not hide a later conflicting parent edit.
        # This checks the current head in the same publication transaction.
        await cur.execute(
            "select state,result,prepared_payload,request_hash from business_api_atomic_batches "
            "where org_id=%s and batch_id=%s", (user.org_id, head["batch_id"]))
        saved = await cur.fetchone()
        if (not saved or saved["state"] != "published"
                or saved["prepared_payload"].get("protocol") != PROTOCOL):
            raise ValueError("api_project_directory_parent_head_unverified")
        self._payload(saved, None, verify_claim=False)
        await self._readback_metadata(cur, user, saved, rows)

    async def _readback_metadata(self, cur, user, saved, rows):
        if saved["prepared_payload"]["protocol"] != PROTOCOL:
            return {"hierarchy_verified": False}  # Old captures omitted Parent ID.
        desired = await self._parent_bindings(cur, rows)
        source_result = saved["result"]
        if "parent_binding_hash" not in source_result:
            await cur.execute(
                "select result from business_api_atomic_batches where org_id=%s and batch_id=%s",
                (user.org_id, source_result["source_head"]["batch_id"]))
            source_result = (await cur.fetchone())["result"]
        if digest(sorted(desired.items())) != source_result.get("parent_binding_hash"):
            raise ValueError("api_project_directory_parent_readback_changed")
        await cur.execute(
            "select project_id,raw_json from cloud_project_master where org_id=%s "
            "and project_id=any(%s::text[]) and coalesce(is_deleted,0)=0",
            (user.org_id, list(desired)))
        from .postgres_read_models import _project_is_sub_row

        actual = {}
        for row in await cur.fetchall():
            raw = row["raw_json"] or {}
            raw = json.loads(raw) if isinstance(raw, str) else raw
            actual[row["project_id"]] = str(raw.get("parent_id") or "")
            if _project_is_sub_row({"project_raw_json": raw}) != bool(desired[row["project_id"]]):
                raise ValueError("api_project_directory_subrow_readback_changed")
        if set(actual) != set(desired):
            raise ValueError("api_project_directory_parent_readback_missing")
        differences = sum(actual[key] != value for key, value in desired.items())
        if differences:
            raise ValueError("api_project_directory_parent_readback_changed")
        return {"hierarchy_verified": True,
                "source_parent_count": sum(bool(value) for value in desired.values()),
                "parent_binding_hash": source_result["parent_binding_hash"],
                "hierarchy_matches_source": differences == 0,
                "parent_current_differences": differences}

    async def _apply_members(self, cur, rows, *, bound_ids):
        await merge_project_name_aliases(cur, rows, bound_ids=bound_ids)
        return await super()._apply_members(cur, rows, bound_ids=bound_ids)


async def merge_project_name_aliases(cur, rows, *, bound_ids, changed_rows=None):
    # The generic import deliberately skips manual master rows. Only merge
    # verified source aliases for these exact bound IDs; all human fields,
    # raw metadata and the manual ownership marker remain authoritative.
    for row, entity_id in zip(rows, bound_ids, strict=True):
        aliases = Jsonb(row["_api_name_aliases"])
        await cur.execute(
            "update cloud_project_master p set raw_json=jsonb_set("
            "coalesce(p.raw_json::jsonb,'{}'::jsonb),'{_api_name_aliases}',"
            "(select jsonb_agg(distinct value order by value) from "
            "jsonb_array_elements_text(coalesce(p.raw_json::jsonb->'_api_name_aliases',"
            "'[]'::jsonb) || %s::jsonb))),revision=p.revision+1,updated_at=clock_timestamp() "
            "where p.org_id='local' and p.project_id=%s and p.source='manual' "
            "and coalesce(p.is_deleted,0)=0 and not ("
            "coalesce(p.raw_json::jsonb->'_api_name_aliases','[]'::jsonb) @> %s::jsonb) "
            "returning revision", (aliases, entity_id, aliases))
        changed = await cur.fetchone()
        if changed:
            if changed_rows is not None and entity_id not in changed_rows:
                changed_rows.append(entity_id)
            await cur.execute(
                "insert into business_revisions(entity_key,revision,entity_type,entity_id,"
                "revision_scope,updated_at) values(%s,%s,'project_master',%s,'row',now()) "
                "on conflict(entity_key) do update set revision=excluded.revision,"
                "entity_type=excluded.entity_type,entity_id=excluded.entity_id,"
                "revision_scope=excluded.revision_scope,updated_at=excluded.updated_at",
                ("project_master:" + entity_id, changed["revision"], entity_id))


async def apply_project_parent_uids(cur, desired, *, changed_rows=None, validate_only=False):
    """Apply validated internal-UID edges through the existing ownership guard."""
    if (not isinstance(desired, dict)
            or any(not isinstance(child, str) or not child
                   or not isinstance(parent, str) for child, parent in desired.items())):
        raise ValueError("api_project_directory_parent_binding_changed")
    from .postgres_read_models import _project_is_sub_row

    # Resolve source IDs only through the same transaction's verified binding.
    # Parent labels and ID prefixes never participate in project recognition.
    await cur.execute(
        "select project_id,source,raw_json,revision from cloud_project_master "
        "where org_id='local' and coalesce(is_deleted,0)=0 order by project_id for update")
    projects = {row["project_id"]: row for row in await cur.fetchall()}
    raw_by_id = {}
    for key, row in projects.items():
        raw = row["raw_json"] or {}
        raw = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(raw, dict):
            raise ValueError("api_project_directory_parent_metadata_invalid")
        raw_by_id[key] = raw
    actual = {key: str(raw.get("parent_id") or "") for key, raw in raw_by_id.items()}
    updates, preserved = {}, 0
    for entity_id, parent_id in desired.items():
        if entity_id not in projects or (parent_id and parent_id not in projects):
            raise ValueError("api_project_directory_parent_entity_missing")
        raw = raw_by_id[entity_id]
        # Parent publication never takes ownership of the editable child flag.
        # Retain its exact value and reject a conflicting effective meaning.
        if _project_is_sub_row({"project_raw_json": raw | {"parent_id": parent_id}}) != bool(parent_id):
            raise ValueError("api_project_directory_subrow_manual_conflict")
        current = actual[entity_id]
        owned = "_api_parent_id" in raw and current == raw["_api_parent_id"]
        untouched = "_api_parent_id" not in raw and not current
        if projects[entity_id]["source"] == "manual" or not (owned or untouched):
            if current != parent_id:
                raise ValueError("api_project_directory_parent_manual_conflict")
            preserved += 1
            continue
        actual[entity_id] = parent_id
        patch = {"parent_id": parent_id, "_api_parent_id": parent_id}
        if any(raw.get(key) != value for key, value in patch.items()):
            updates[entity_id] = patch
    # Validate each affected chain, including preserved manual edges. Other
    # unrelated legacy rows do not create a new global publication gate.
    relevant = {}
    for entity_id in desired:
        cursor = entity_id
        while cursor and cursor not in relevant:
            if cursor not in actual:
                raise ValueError("api_project_directory_parent_entity_missing")
            relevant[cursor] = actual[cursor]
            cursor = actual[cursor]
    validate_project_parent_ids(relevant)
    if validate_only:
        return {"parent_rows_to_update": len(updates), "parent_manual_rows_retained": preserved}
    for entity_id, patch in updates.items():
        await cur.execute(
            "update cloud_project_master set raw_json=coalesce(raw_json::jsonb,'{}'::jsonb) "
            "|| %s::jsonb,revision=revision+1,updated_at=clock_timestamp() "
            "where org_id='local' and project_id=%s returning revision",
            (Jsonb(patch), entity_id))
        revision = (await cur.fetchone())["revision"]
        await cur.execute(
            "insert into business_revisions(entity_key,revision,entity_type,entity_id,"
            "revision_scope,updated_at) values(%s,%s,'project_master',%s,'row',now()) "
            "on conflict(entity_key) do update set revision=excluded.revision,"
            "entity_type=excluded.entity_type,entity_id=excluded.entity_id,"
            "revision_scope=excluded.revision_scope,updated_at=excluded.updated_at",
            ("project_master:" + entity_id, revision, entity_id))
        if changed_rows is not None and entity_id not in changed_rows:
            changed_rows.append(entity_id)
    return {"parent_rows_updated": len(updates),
            "parent_manual_rows_retained": preserved,
            "source_parent_count": sum(bool(value) for value in desired.values()),
            "parent_binding_hash": digest(sorted(desired.items())),
            "hierarchy_matches_source": all(actual[key] == value for key, value in desired.items())}


class ProjectDirectoryWorkerAdapter:
    """Default-off worker contract; capture is injected from the trusted process."""

    def __init__(self, repository, *, user, fetch_packet):
        self.publication = ApiProjectDirectoryPublication(repository)
        self.user = user
        self.fetch_packet = fetch_packet

    async def collect(self, claim):
        if claim.source_id != SOURCE:
            raise ValueError("api_project_directory_claim_source_changed")
        packet = await self.fetch_packet(claim)
        staged = await self.publication.stage(
            packet, user=self.user, owner_claim=str(claim.claim_id))
        return await self.publication.prepare_for_claim(
            packet, staged, claim=claim, user=self.user)

    async def publish(self, *, claim, captured, receipt, user, mark_published):
        if user != self.user:
            raise ValueError("api_project_directory_worker_user_changed")
        return await self.publication.publish_for_claim(
            claim=claim, captured=captured, receipt=receipt, user=user,
            mark_published=mark_published)

    async def reconcile_pending(self):
        return await self.publication.resume_pending_financial(user=self.user)
