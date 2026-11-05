"""Full project-name directory through the shared master-directory transaction."""
from __future__ import annotations

import copy
import json
import uuid

from psycopg.types.json import Jsonb

from costflow.integrations.lark_master_candidates import validate_project_parent_ids

from .api_entity_bindings import upgrade_project_source_identity
SOURCE = 'project_master'

def parse_project_directory_json(payload, *, source_binding):
    """Parse the registered complete JSON capture inside the original import."""
    import hashlib
    from .file_imports import ParsedImportFile

    if not isinstance(payload, bytes) or hashlib.sha256(payload).hexdigest() != source_binding.get("file_hash"):
        raise ValueError("api_project_directory_capture_changed")
    packet = json.loads(payload)
    validated = validate_project_directory_capture(packet)
    namespace = source_binding.get("provider_namespace")
    if any(row["identity"][:4] != namespace for row in packet["candidates"]):
        raise ValueError("api_project_directory_parent_namespace_changed")
    rows = [dict(row["values"]) | {
        "_source_identity": row["identity"], "_parent_source_id": row["parent_source_id"],
        "source_sheet": source_binding["worksheet_title"],
    } for row in packet["candidates"]]
    return ParsedImportFile(
        import_type=SOURCE, entity_type=SOURCE, source_kind="project_directory_json",
        source_key=SOURCE, source_detail="lark-project-json:" + validated["source_version"],
        source_columns=["Project ID", "Project Name", "Parent ID"],
        matched_columns={"source_version": validated["source_version"],
                         "packet_sha256": packet["packet_sha256"],
                         "complete_receipt_hash": digest(packet["complete_receipt"])},
        rows=rows)

from .api_project_directory_capture import (
    LEGACY_PROTOCOL,
    MAX_MEMBERS,
    PROTOCOL,
    PREVIOUS_PROTOCOL,
    validate_project_directory_capture,
)
from .api_source_staging import digest
from .api_source_nightly_worker import OriginalMasterImportAdapter



def _project_rename_evidence(previous_name, current_name, *, reappeared=False,
                             other_current_names=()):
    """Use original address normalization as evidence, never as a UID join."""
    import re
    from costflow.project_map import normalize_address_core, _STREET_SUFFIX_VALUES

    def caption(value):
        return " ".join(str(value or "").split()).casefold()

    def address(value):
        tokens = normalize_address_core(str(value or "")).split()
        doors = []
        while tokens and re.fullmatch(
                r"\(?\d+[a-z]?(?:[()/]\d+[a-z]?)*\)?", tokens[0], re.IGNORECASE):
            doors.extend(re.findall(r"\d+[a-z]?", tokens.pop(0), re.IGNORECASE))
        if not doors or len(tokens) < 2 or tokens[-1] not in (
                set(_STREET_SUFFIX_VALUES) | {"way", "cir", "ter", "pkwy"}):
            return None
        return frozenset(doors), " ".join(tokens)

    before, after = caption(previous_name), caption(current_name)
    if before == after:
        return None
    # The original address normalizer intentionally stops at a street suffix.
    # That is sufficient for recognition, not proof that a combined address
    # or a numbered unit is the same subject as the shortened first address.
    generic = re.fullmatch(r"(?:horizontal|lot\s*[0-9]+)", after)
    if not generic and after in {caption(name) for name in other_current_names}:
        return "source_identifier_other_subject"

    def boundaries(value):
        text = caption(value)
        units = tuple(sorted(re.findall(
            r"\b(lot|unit|apt|suite)\s*#?\s*([0-9]+[a-z]?)\b", text)))
        extra = tuple(sorted(re.findall(
            r"(?:&|\band\b|\+)\s*([0-9]+[a-z]?)\b", text)))
        return units, extra

    old_address, new_address = address(previous_name), address(current_name)
    if old_address and new_address:
        if old_address[0].isdisjoint(new_address[0]) or old_address[1] != new_address[1]:
            return "source_identifier_address_conflict"
        if boundaries(previous_name) != boundaries(current_name):
            return "source_identifier_address_boundary_changed"
        # Ordinary spelling, suffix and city/postal expansion at one address
        # retains the bound identity, including after an observed source gap.
        return None
    if reappeared:
        return "source_identifier_reappearance_changed"
    return None


class ApiProjectDirectoryPublication:
    """Project identity policy inside the original import transaction."""

    def __init__(self, repository, *, initial_bindings=None):
        self.repo = repository
        self.source = SOURCE
        self.protocol = PROTOCOL
        self.scope_key = digest([SOURCE, "complete_directory"])
        self._initial_bindings = copy.deepcopy(initial_bindings)

    @staticmethod
    def candidate_rows(parsed):
        if parsed.import_type != SOURCE or parsed.source_kind != "project_directory_json":
            raise ValueError("api_project_directory_native_input_invalid")
        return [{"identity": row["_source_identity"],
                 "values": {key: row[key] for key in ("project_name", "project_number")},
                 "parent_source_id": row["_parent_source_id"]} for row in parsed.rows]


    async def _directory_selection(self, cur, *, user, payload, rows, masters, head, plan=None):
        """Qualify the whole capture, then defer only unsafe identities/dependents."""
        from .api_entity_bindings import inspect_project_source_identity, entity_values
        from .postgres_read_models import _project_parent_uid
        from costflow.project_map import normalize_address_core, _STREET_SUFFIX_MAP
        import re
        if plan is None:
            plan = self._initial_bindings
        if plan is not None and (not isinstance(plan, dict) or set(plan) != {"source_version", "entries"}
                or not isinstance(plan["entries"], list)):
            raise ValueError("api_project_directory_initial_binding_invalid")
        entries = (plan["entries"] if plan and plan["source_version"] == payload["source_version"] else [])
        by_key = {digest(row["identity"]): row for row in rows}
        entry_by_key = {}
        for entry in entries:
            if not isinstance(entry, dict) or digest(entry.get("identity")) not in by_key:
                raise ValueError("api_project_directory_initial_binding_changed")
            key = digest(entry["identity"])
            if key in entry_by_key:
                raise ValueError("api_project_directory_initial_binding_changed")
            entry_by_key[key] = entry
        await cur.execute("select provider_key,provider_identity,entity_id,aliases from business_api_entity_bindings "
                          "where org_id=%s and entity_type='project_master'", (user.org_id,))
        bindings = {row["provider_key"]:dict(row) for row in await cur.fetchall()}
        occupied = {row["entity_id"]:key for key,row in bindings.items()}
        aliases = {}
        for binding in bindings.values():
            aliases.setdefault(binding["entity_id"],set()).update(binding["aliases"] or [])
        def raw(row):
            value=row.get("raw_json") or {}
            return json.loads(value) if isinstance(value,str) else value
        def same(old, new):
            left=" ".join(str(old or "").split()).casefold()
            right=" ".join(str(new or "").split()).casefold()
            if left==right:return True
            core=normalize_address_core(str(old or ""))
            def full_tokens(value):
                return tuple(_STREET_SUFFIX_MAP.get(token,token) for token in
                             re.findall(r"[a-z0-9]+|[&+/()#-]",str(value or "").casefold()))
            return (bool(re.match(r"^\d",core)) and core==normalize_address_core(str(new or ""))
                    and full_tokens(old)==full_tokens(new) and _project_rename_evidence(old,new) is None)
        source_ids = {row["identity"][4][11:]:digest(row["identity"]) for row in rows}
        qualified, unresolved, effective_entries, resolved = {}, {}, {}, {}
        def suggestions(row):
            name=row["values"]["project_name"]
            return [{"project_id":uid,"project_name":m["project_name"],"project_number":m["project_number"],"revision":m["revision"]}
                    for uid,m in masters.items() if not m["is_deleted"]
                    and any(same(old,name) for old in {m["project_name"],*aliases.get(uid,set()),
                                                     *(raw(m).get("_api_name_aliases") or [])})]
        async def visit(key):
            if key in resolved or key in unresolved:return
            row=by_key[key];parent=row["parent_source_id"]
            if parent:await visit(source_ids[parent])
            binding=bindings.get(key);chosen=None
            entry=entry_by_key.get(key)
            reason=None
            if binding:
                if binding["provider_identity"]!=row["identity"]:
                    raise ValueError("api_project_directory_initial_binding_changed")
                chosen=binding["entity_id"]
                if entry and ("new" in entry or (entry.get("adoption") or {}).get("entity_id")!=chosen):
                    raise ValueError("api_project_directory_review_binding_conflict")
                if chosen not in masters or masters[chosen]["is_deleted"]:
                    reason="bound_project_missing_or_deleted"
                else:
                    checker=ApiProjectDirectoryPublication(self.repo,initial_bindings={
                        "source_version":payload["source_version"],"entries":[entry] if entry else []})
                    try:await checker._validate_bound_renames(cur,user,payload,head,[row],masters)
                    except ValueError as error:
                        if not str(error).startswith("api_project_directory_bound_identity_review_required:"):raise
                        reason=str(error).split(":",1)[1]
            elif entry:
                checker=ApiProjectDirectoryPublication(self.repo,initial_bindings={
                    "source_version":payload["source_version"],"entries":[entry]})
                await checker._initial_adoptions(cur,payload,[row],existing_project_ids=set(masters),inspect_legacy=True)
                if "adoption" in entry:
                    adoption=entry["adoption"];chosen=adoption["entity_id"]
                    actual=await entity_values(cur,SOURCE,chosen)
                    if (not actual or actual["is_deleted"] or actual["revision"]!=adoption["revision"]
                            or any(actual[field]!=value for field,value in adoption["source_values"].items())):
                        reason="reviewed_target_revision_or_values_changed"
                else:chosen=str(uuid.uuid5(uuid.NAMESPACE_URL,f"costflow:local:project_master:{key}"))
            else:
                legacy=await inspect_project_source_identity(cur,identity=row["identity"],
                    values=row["values"],scope_key=self.scope_key)
                if legacy:
                    chosen=legacy["entity_id"]
                else:
                    matches=suggestions(row)
                    # Generic child captions require their original parent UID;
                    # they are never global alias or name joins.
                    generic=re.fullmatch(r"(?:horizontal|lot\s*[0-9]+)",row["values"]["project_name"].strip(),re.I)
                    if generic:
                        parent_uid=resolved.get(source_ids.get(parent))
                        matches=[m for m in matches if parent_uid and _project_parent_uid(
                            {"project_raw_json":raw(masters[m["project_id"]])})==parent_uid]
                    if len(matches)==1 and occupied.get(matches[0]["project_id"],key)==key:
                        chosen=matches[0]["project_id"];m=masters[chosen]
                        entry={"identity":row["identity"],"adoption":{"entity_id":chosen,"revision":m["revision"],
                            "source_values":{"project_name":m["project_name"],"project_number":m["project_number"]}}}
                    elif not matches:
                        # Receiving an authoritative directory member does not
                        # assert that it owns any historical project or flows.
                        # Bind a fresh deterministic source identity; adoption
                        # of an old UID still requires the existing evidence.
                        chosen=str(uuid.uuid5(uuid.NAMESPACE_URL,f"costflow:local:project_master:{key}"))
                        entry={"identity":row["identity"],"new":True}
                    else:reason=("existing_project_already_bound_to_other_source" if len(matches)==1
                                 else "multiple_existing_projects")
            if not reason and chosen and not binding and occupied.get(chosen,key)!=key:
                reason="existing_project_already_bound_to_other_source"
            if parent and source_ids[parent] in unresolved:
                reason="parent_identity_pending_review"
            if reason:
                unresolved[key]={"identity":row["identity"],"source_key":key,
                    "standard_name":row["values"]["project_name"],"parent_source_id":parent,
                    "previous_name":masters.get(chosen,{}).get("project_name"),
                    "reason":reason,"candidates":suggestions(row)}
            else:
                resolved[key]=chosen;qualified[key]=row
                if entry:effective_entries[key]=entry
        for key in by_key:await visit(key)
        # Two source records must never win one old UID by iteration order.
        duplicates={}
        for key,uid in resolved.items():duplicates.setdefault(uid,[]).append(key)
        for keys in duplicates.values():
            if len(keys)>1:
                for key in keys:
                    row=by_key[key];unresolved[key]={"identity":row["identity"],"source_key":key,
                        "standard_name":row["values"]["project_name"],"parent_source_id":row["parent_source_id"],
                        "previous_name":masters.get(resolved[key],{}).get("project_name"),
                        "reason":"multiple_source_records_for_one_project","candidates":suggestions(row)}
        while True:
            added=False
            for key,row in by_key.items():
                if key not in unresolved and row["parent_source_id"] and source_ids[row["parent_source_id"]] in unresolved:
                    unresolved[key]={"identity":row["identity"],"source_key":key,
                        "standard_name":row["values"]["project_name"],"parent_source_id":row["parent_source_id"],
                        "previous_name":masters.get(resolved.get(key),{}).get("project_name"),
                        "reason":"parent_identity_pending_review","candidates":suggestions(row)}
                    added=True
            if not added:break
        accepted=[row for key,row in by_key.items() if key not in unresolved]
        return accepted,{"source_version":payload["source_version"],
            "entries":[entry for key,entry in effective_entries.items() if key not in unresolved]},list(unresolved.values())

    async def _run_review_plan(self, cur, run_id):
        await cur.execute("select preview_metadata from file_import_runs where run_id=%s and org_id='local'",(run_id,))
        row=await cur.fetchone()
        metadata=(row or {}).get("preview_metadata") or {}
        review=(metadata.get("request") or {}).get("project_directory_review")
        return ({"source_version":review["source_version"],"entries":review["entries"]}
                if isinstance(review,dict) else None)


    async def validate_review_origin(self, *, user, request, cursor=None):
        """Human review references a complete persisted capture, never an upload claim."""
        from .secure_file_imports import _request_from_durable
        value=request.project_directory_review
        if (user.org_id!="local" or user.role not in {"admin","super_admin"}
                or request.import_type!=SOURCE or request.scheduled_authorization is not None
                or not request.actor_session_id or not isinstance(value,dict)
                or set(value)!={"origin_run_id","source_version","entries"}
                or str(uuid.UUID(value["origin_run_id"]))!=value["origin_run_id"]
                or not isinstance(value["entries"],list) or not value["entries"]):
            raise ValueError("api_project_directory_review_invalid")
        async def check(cur):
            await cur.execute("select * from file_import_runs where run_id=%s and org_id=%s",
                              (value["origin_run_id"],user.org_id))
            origin=await cur.fetchone()
            if (not origin or origin["status"]!="succeeded"
                    or (origin.get("parsed_state") or {}).get("source_kind")!="project_directory_json"):
                raise ValueError("api_project_directory_review_origin_unverified")
            origin_request=_request_from_durable(origin)
            parsed=parse_project_directory_json(bytes(origin["upload_payload"]),
                                                source_binding=origin_request.source_binding)
            if (parsed.matched_columns["source_version"]!=value["source_version"]
                    or request.source_binding!=origin_request.source_binding):
                raise ValueError("api_project_directory_review_source_changed")
            await cur.execute("select status,preview_metadata from file_import_runs where org_id=%s and user_id=%s "
                              "and import_type=%s and idempotency_key=%s",
                              (user.org_id,user.user_id,SOURCE,request.idempotency_key))
            replay=await cur.fetchone()
            if replay and (replay.get("preview_metadata") or {}).get("request",{}).get("project_directory_review")!=value:
                raise ValueError("api_project_directory_review_request_conflict")
            if replay and replay["status"]=="succeeded":
                return dict(origin)  # Read original immutable success, never reapply.
            head=await self.current_head(cur,user)
            if not head or head["source_version"]!=value["source_version"]:
                raise ValueError("api_project_directory_review_source_changed")
            await cur.execute("select parsed_state from file_import_runs where run_id=%s",(head["batch_id"],))
            latest=await cur.fetchone()
            if (latest or {}).get("parsed_state")!=origin["parsed_state"]:
                raise ValueError("api_project_directory_review_source_changed")
            pending={row["source_key"] for row in (origin.get("result") or {}).get("pending_review",[])}
            keys=[digest(entry.get("identity")) for entry in value["entries"] if isinstance(entry,dict)]
            current_pending={row["source_key"] for row in head.get("pending_review",[])}
            if (len(keys)!=len(value["entries"]) or len(set(keys))!=len(keys)
                    or not set(keys)<=pending or not set(keys)<=current_pending):
                raise ValueError("api_project_directory_review_identity_changed")
            return dict(origin)
        if cursor is not None:return await check(cursor)
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:return await check(cur)

    async def review_preview(self, *, service, user, actor_session_id, origin_run_id, request_id, entries):
        from .secure_file_imports import ImportRequest,_request_from_durable
        # Read one original immutable capture. No re-export or replacement input.
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select * from file_import_runs where run_id=%s and org_id=%s",
                                  (str(origin_run_id),user.org_id))
                origin=await cur.fetchone()
                if not origin:raise KeyError(str(origin_run_id))
                source=_request_from_durable(origin).source_binding
                await cur.execute("select revision from business_revisions where entity_key='file_import:project_master'")
                revision=await cur.fetchone()
        expected_review={"origin_run_id":str(origin_run_id),
                "source_version":(origin.get("result") or {}).get("source_version"),"entries":entries}
        existing=await service._durable_lifecycle.find_idempotent_preview(org_id=user.org_id,user_id=user.user_id,
            import_type=SOURCE,idempotency_key=str(request_id))
        if existing:
            request=_request_from_durable(existing)
            if request.project_directory_review!=expected_review or request.actor_session_id!=actor_session_id:
                raise ValueError("api_project_directory_review_request_conflict")
            resumed=await service.resume_preview(user=user,request=request)
            return dict(resumed,base_revision=request.base_revision)
        request=ImportRequest(import_type=SOURCE,filename="project-directory-review.json",org_id=user.org_id,
            actor_session_id=actor_session_id,idempotency_key=str(request_id),
            operation_id=uuid.uuid4().hex,diagnostics_id=uuid.uuid4().hex,
            base_revision=int((revision or {}).get("revision",0)),source_binding=source,
            project_directory_review={"origin_run_id":str(origin_run_id),
                "source_version":(origin.get("result") or {}).get("source_version"),"entries":entries})
        await self.validate_review_origin(user=user,request=request)
        async def chunks():yield bytes(origin["upload_payload"])
        async def unused(*args):raise RuntimeError("preview_must_not_apply")
        preview=await service.preview_async_stream(user=user,request=request,stream=chunks(),apply=unused)
        if preview.get("status")=="awaiting_confirmation" and not preview.get("preview_token"):
            preview=await service.resume_preview(user=user,request=request)
        return dict(preview,base_revision=request.base_revision)

    async def review_confirm(self, *, service, user, actor_session_id, run_id, token, base_revision):
        from .secure_file_imports import _request_from_durable
        from .file_imports import apply_business_file_import
        from .impact import ImpactGraph
        store=service._durable_lifecycle
        original=await store.load(str(run_id),org_id=user.org_id,user_id=user.user_id)
        request=_request_from_durable(original)
        if not request.project_directory_review or request.actor_session_id!=actor_session_id:
            raise ValueError("api_project_directory_review_owner_changed")
        await service.authorize(user=user,request=request)
        async def apply(parsed,run,key):
            if run.request!=request or not run.apply_claim_id:
                raise ValueError("api_project_directory_review_owner_changed")
            async def validate(cur):
                await service.authorize(user=user,request=request)
                await self.validate_review_origin(user=user,request=request,cursor=cur)
            async def finalize(cur,result):
                result["review_origin_run_id"]=request.project_directory_review["origin_run_id"]
                result["review_decision_hash"]=digest(request.project_directory_review)
                await store.mark_succeeded_in_transaction(cur,run_id=run.run_id,org_id=user.org_id,
                    user_id=user.user_id,claim_id=run.apply_claim_id,result=result)
            return await apply_business_file_import(self.repo,parsed,user=user,
                impact=ImpactGraph().resolve("import",SOURCE),operation_id=request.operation_id,
                diagnostics_id=request.diagnostics_id,idempotency_key=key,
                actor_session_id=request.actor_session_id,base_revision=request.base_revision,
                source_binding=request.source_binding,project_directory=self,import_run_id=run.run_id,
                validate_in_transaction=validate,finalize_in_transaction=finalize)
        result=await service.confirm(run_id=str(run_id),token=token,base_revision=base_revision,
                                     user=user,org_id=user.org_id,apply=apply)
        return dict(result,run_id=str(run_id),status="succeeded")

    async def current_head(self, cur, user):
        # Original durable import result is the source receipt; no second head.
        await cur.execute(
            "select run_id,result from file_import_runs where org_id=%s and import_type=%s "
            "and status='succeeded' and parsed_state->>'source_kind'='project_directory_json' "
            "and result->>'directory_scope'=%s "
            "order by (result->>'directory_revision')::bigint desc limit 1",
            (user.org_id, SOURCE, self.scope_key))
        saved = await cur.fetchone()
        if saved is None:
            return None
        result=saved["result"]
        if (not isinstance(result,dict) or type(result.get("directory_revision")) is not int
                or result["directory_revision"]<1):
            raise ValueError("api_project_directory_previous_source_receipt_unverified")
        return dict(result) | {"batch_id":str(saved["run_id"])}

    async def verify_preview(self, *, user, claim, run, cursor=None):
        from .file_imports import ParsedImportFile
        from .secure_file_imports import _request_from_durable
        if user.org_id!=run["org_id"] or user.user_id!=run["user_id"]:
            raise ValueError("api_project_directory_preview_owner_changed")
        request = _request_from_durable(run)
        parsed = parse_project_directory_json(run["upload_payload"], source_binding=request.source_binding)
        if parsed != ParsedImportFile(**run["parsed_state"]):
            raise ValueError("api_project_directory_native_input_changed")
        async def check(cur):
            rows = self.candidate_rows(parsed)
            await cur.execute(
                "select project_id,project_name,project_number,raw_json,revision,is_deleted "
                "from cloud_project_master where org_id=%s", (run["org_id"],))
            masters = {row["project_id"]: row for row in await cur.fetchall()}
            payload = {"source_version": parsed.matched_columns["source_version"]}
            head = await self.current_head(cur, user)
            await self._directory_selection(cur,user=user,payload=payload,rows=rows,masters=masters,head=head,
                plan=await self._run_review_plan(cur,run["run_id"]))
            return True
        if cursor is not None:
            return await check(cursor)
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                return await check(cur)

    async def apply_native(self, cur, *, user, parsed, changed_rows, run_id):
        from .api_entity_bindings import bind_source_entity, entity_values, seal_effective_entity
        from .file_imports import _apply_project_master
        from .legacy_project_owners import load_source_owners, source_owner_binding

        rows = self.candidate_rows(parsed)
        payload = {"source_version": parsed.matched_columns["source_version"]}
        await cur.execute(
            "select project_id,project_name,project_number,raw_json,revision,is_deleted "
            "from cloud_project_master where org_id=%s order by project_id for update", (user.org_id,))
        masters = {row["project_id"]: row for row in await cur.fetchall()}
        head = await self.current_head(cur, user)
        captured_rows = rows
        review_plan=await self._run_review_plan(cur,run_id)
        rows, selected_plan, pending = await self._directory_selection(cur,user=user,payload=payload,rows=rows,
            masters=masters,head=head,plan=review_plan)
        if review_plan and not {digest(entry["identity"]) for entry in review_plan["entries"]} <= {
                digest(row["identity"]) for row in rows}:
            raise ValueError("api_project_directory_review_unit_unresolved")
        selected_policy=ApiProjectDirectoryPublication(self.repo,initial_bindings=selected_plan)
        identity_checks = await selected_policy._validate_bound_renames(cur,user,payload,head,rows,masters)
        for candidate in rows:
            await upgrade_project_source_identity(cur,identity=candidate["identity"],values=candidate["values"],
                scope_key=self.scope_key,batch_id=run_id,source_version=payload["source_version"])
        adoptions = await selected_policy._initial_adoptions(cur,payload,rows,existing_project_ids=set(masters))
        await cur.execute(
            "select provider_key from business_api_entity_bindings where org_id=%s "
            "and entity_type=%s and source_active and source_origin->>'directory_scope'=%s",
            (user.org_id,SOURCE,self.scope_key))
        previous = {row["provider_key"] for row in await cur.fetchall()}
        new_keys = {digest(row["identity"]) for row in captured_rows}
        missing = sorted(previous-new_keys)
        writes, ids, expected_values, write_rows, write_ids = [], [], [], [], []
        name_updated = 0
        for candidate in rows:
            key = digest(candidate["identity"])
            entity_id,values,_changed = await bind_source_entity(cur,kind=SOURCE,
                identity=candidate["identity"],values=candidate["values"],adoption=adoptions.get(key))
            prior = await entity_values(cur,SOURCE,entity_id)
            old_name = prior.get("project_name") if prior else None
            name_updated += old_name != values["project_name"]
            if old_name:
                await cur.execute(
                    "update business_api_entity_bindings set aliases=(select jsonb_agg(distinct value order by value) "
                    "from jsonb_array_elements_text(aliases || %s::jsonb)) "
                    "where org_id=%s and entity_type=%s and provider_key=%s",
                    (Jsonb([old_name]),user.org_id,SOURCE,key))
            await cur.execute(
                "select aliases from business_api_entity_bindings where org_id=%s and entity_type=%s and provider_key=%s",
                (user.org_id,SOURCE,key))
            aliases=(await cur.fetchone())["aliases"]
            writes.append(dict(values) | {"_api_name_aliases":aliases});ids.append(entity_id)
            if _changed:
                write_rows.append(dict(values) | {"_api_name_aliases":aliases});write_ids.append(entity_id)
            expected_values.append(dict(values) | {"project_number":prior["project_number"] if prior else ""})
        if write_rows:
            await _apply_project_master(cur,write_rows,bound_ids=tuple(write_ids),changed_rows=changed_rows,allow_bound_manual=True)
        await merge_project_name_aliases(cur,writes,bound_ids=tuple(ids),changed_rows=changed_rows)
        count=len(rows)
        hierarchy=await self._apply_hierarchy(cur,rows,changed_rows=changed_rows,
            existing_project_ids=set(masters),independent_source_keys=selected_policy._reviewed_independent_keys(payload,rows))
        owner_before=source_owner_binding(await load_source_owners(cur,org_id=user.org_id))
        ownership=await selected_policy._apply_reviewed_source_owners(cur,user,payload,rows)
        for candidate,entity_id,expected in zip(rows,ids,expected_values,strict=True):
            await seal_effective_entity(cur,SOURCE,entity_id,expected=expected)
            await cur.execute(
                "update business_api_entity_bindings set source_origin=%s::jsonb || "
                "case when source_origin ? 'identity_upgrade' then jsonb_build_object("
                "'identity_upgrade',source_origin->'identity_upgrade') else '{}'::jsonb end "
                "where org_id=%s and entity_type=%s and provider_key=%s",
                (Jsonb({"batch_id":str(run_id),"source":SOURCE,"directory_scope":self.scope_key,
                        "source_version":payload["source_version"],"hash":digest(candidate)}),
                 user.org_id,SOURCE,digest(candidate["identity"])))
        owner_hash=source_owner_binding(await load_source_owners(cur,org_id=user.org_id))
        from .flow_leaf_projection import _project_authority_rows,project_source_alias_owners
        project_source_alias_owners(await _project_authority_rows(cur))
        return count,dict(directory_scope=self.scope_key,source_version=payload["source_version"],
            directory_revision=int((head or {}).get("directory_revision",0))+1,
            source_identity_mode="project-id",member_count=len(captured_rows),member_hash=digest(sorted(new_keys)),
            directory_sync_status="pending_review" if pending else "complete",
            captured_count=len(captured_rows),applied_count=len(rows),
            name_updated_count=name_updated,name_unchanged_count=len(rows)-name_updated,
            pending_count=len(pending),pending_review=pending,
            applied_source_keys=[digest(row["identity"]) for row in rows],
            retained_missing_member_keys=missing,retained_missing_count=len(missing),
            effective_source_owner_hash=owner_hash,source_owner_changed=owner_before!=owner_hash,
            **hierarchy,**ownership,**identity_checks)

    async def pending_reviews(self, *, user):
        if user.org_id!="local" or user.role not in {"admin","super_admin"}:
            raise ValueError("api_project_directory_read_forbidden")
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select run_id,result from file_import_runs where org_id=%s and import_type=%s "
                    "and status='succeeded' and parsed_state->>'source_kind'='project_directory_json' "
                    "and result->>'directory_scope'=%s order by (result->>'directory_revision')::bigint desc",
                    (user.org_id,SOURCE,self.scope_key))
                history=await cur.fetchall()
                current={}
                if history:
                    await cur.execute("select parsed_state from file_import_runs where run_id=%s",(history[0]["run_id"],))
                    state=(await cur.fetchone())["parsed_state"]
                    current={digest(row["_source_identity"]):row for row in state.get("rows",[])}
                decided=set();pending=[]
                for run in history:
                    result=run["result"]
                    for item in result.get("pending_review",[]):
                        key=item["source_key"]
                        if key not in decided:
                            observed=current.get(key)
                            unchanged=(observed is not None
                                and observed["project_name"]==item["standard_name"]
                                and observed["_parent_source_id"]==item["parent_source_id"])
                            state="pending" if unchanged else "source_missing" if observed is None else "source_changed"
                            pending.append(dict(item,origin_run_id=str(run["run_id"]),
                                source_version=result["source_version"],review_state=state,
                                actionable=state=="pending",current_standard_name=(observed or {}).get("project_name")))
                            decided.add(key)
                    decided.update(result.get("applied_source_keys",[]))
                await cur.execute("select b.provider_key,b.entity_id,b.source_values,m.revision,m.is_deleted "
                    "from business_api_entity_bindings b join cloud_project_master m "
                    "on m.org_id=b.org_id and m.project_id=b.entity_id "
                    "where b.org_id=%s and b.entity_type='project_master'",(user.org_id,))
                bound={row["provider_key"]:row for row in await cur.fetchall()}
                source_names={row["_source_identity"][4][11:]:row["project_name"] for row in current.values()}
                for item in pending:
                    item["parent_standard_name"]=source_names.get(item["parent_source_id"],"")
                    existing=bound.get(item["source_key"])
                    if existing and not existing["is_deleted"]:
                        item["bound_adoption"]={"entity_id":existing["entity_id"],"revision":existing["revision"],
                                                "source_values":existing["source_values"]}
                return pending

    async def financial_status(self, *, user):
        # Report persisted source/run/jobs; financial currentness remains owned
        # by the original runtime input proofs, never a private ready marker.
        if user.org_id != "local" or not user.user_id:
            raise ValueError("api_project_directory_read_forbidden")
        async with self.repo._pool.connection() as conn:
            async with conn.cursor() as cur:
                head=await self.current_head(cur,user)
                if head is None:
                    return {"source_head":None,"post_commit_compute":{"status":"not_loaded","jobs":[]}}
                ids=[row["job_id"] for row in head.get("queued_jobs",[])]
                await cur.execute("select job_id,status from business_compute_jobs "
                                  "where job_id=any(%s::text[]) order by job_id",(ids,))
                jobs=[dict(row) for row in await cur.fetchall()]
                complete=len(jobs)==len(ids) and all(row["status"] in {"succeeded","done"} for row in jobs)
                return {"source_head":{"batch_id":head["batch_id"],"source_version":head["source_version"],
                        "revision":head["directory_revision"],"business_revision":head["revision"]},"post_commit_compute":{
                            "status":"succeeded" if complete else "pending","jobs":jobs},
                        "directory_sync_status":head.get("directory_sync_status","complete"),
                        "captured_count":head.get("captured_count",head.get("member_count")),
                        "applied_count":head.get("applied_count",head.get("rows_imported")),
                        "pending_count":head.get("pending_count",0),"pending_review":head.get("pending_review",[]),
                        "financial_currentness":"original_runtime_input_proofs"}

    async def _apply_reviewed_source_owners(self, cur, user, payload, rows):
        from .dependency_scopes import lock_global_scope
        from .legacy_project_owners import register_reviewed_source_owners

        plan = self._initial_bindings
        if not isinstance(plan, dict) or plan.get("source_version") != payload["source_version"]:
            return {"source_owner_count": 0}
        if set(plan) != {"source_version", "entries"} or not isinstance(plan["entries"], list):
            raise ValueError("api_project_directory_initial_binding_invalid")
        by_key = {digest(row["identity"]): row["identity"] for row in rows}
        await cur.execute(
            "select provider_key,provider_identity,entity_id from business_api_entity_bindings "
            "where org_id=%s and entity_type='project_master' "
            "and provider_key=any(%s::text[])", (user.org_id, list(by_key)))
        bindings = {row["provider_key"]: row for row in await cur.fetchall()}
        if set(bindings) != set(by_key):
            raise ValueError("api_project_directory_initial_binding_changed")
        count, proofs, seen = 0, [], set()
        live_targets = {row["entity_id"] for row in bindings.values()}
        for entry in plan["entries"]:
            if not isinstance(entry, dict) or "legacy_adoptions" not in entry:
                continue
            key = digest(entry.get("identity"))
            adoption = entry.get("adoption")
            if (set(entry) - {"independent", "confirm_source_identity"} != {"identity", "adoption", "legacy_adoptions"}
                    or key not in bindings or entry["identity"] != by_key[key]
                    or bindings[key]["provider_identity"] != entry["identity"]
                    or not isinstance(adoption, dict)
                    or bindings[key]["entity_id"] != adoption.get("entity_id")
                    or not isinstance(entry["legacy_adoptions"], list)
                    or not entry["legacy_adoptions"]):
                raise ValueError("api_project_directory_source_owner_review_changed")
            old_ids = [item.get("project_id") if isinstance(item, dict) else None
                       for item in entry["legacy_adoptions"]]
            if any(not isinstance(old, str) or old in live_targets or old in seen for old in old_ids):
                raise ValueError("api_project_directory_source_owner_review_changed")
            seen.update(old_ids)
            guard = await lock_global_scope(cur, org_id=user.org_id)
            receipt = await register_reviewed_source_owners(
                cur, guard=guard, canonical_id=bindings[key]["entity_id"],
                legacy_rows=entry["legacy_adoptions"])
            count += receipt["source_owner_count"]
            proofs.append(receipt["source_owner_hash"])
        return {"source_owner_count": count, "source_owner_review_hash": digest(sorted(proofs))}


    async def _validate_bound_renames(self, cur, user, payload, head, rows, masters):
        by_key = {digest(row["identity"]): row for row in rows}
        await cur.execute(
            "select provider_key,provider_identity,entity_id,source_values "
            "from business_api_entity_bindings where org_id=%s "
            "and entity_type='project_master' and provider_key=any(%s::text[])",
            (user.org_id, list(by_key)))
        bound = {row["provider_key"]: row for row in await cur.fetchall()}
        missing = (head or {}).get("retained_missing_member_keys", [])
        if not isinstance(missing, list) or any(not isinstance(key,str) for key in missing):
            raise ValueError("api_project_directory_previous_source_receipt_unverified")
        previous_missing = set(missing)
        plan = self._initial_bindings
        reviewed = {}
        if isinstance(plan, dict) and plan.get("source_version") == payload["source_version"]:
            if set(plan) != {"source_version", "entries"} or not isinstance(plan["entries"], list):
                raise ValueError("api_project_directory_initial_binding_invalid")
            for entry in plan["entries"]:
                if isinstance(entry, dict) and entry.get("confirm_source_identity") is True:
                    key = digest(entry.get("identity"))
                    if key in reviewed:
                        raise ValueError("api_project_directory_initial_binding_changed")
                    reviewed[key] = entry
        from .legacy_project_owners import load_source_owners

        owner_map = await load_source_owners(cur, org_id=user.org_id)
        confirmed = 0
        for key, binding in bound.items():
            candidate = by_key[key]
            if binding["provider_identity"] != candidate["identity"]:
                raise ValueError("api_project_directory_initial_binding_changed")
            prior = binding["source_values"]
            if not isinstance(prior, dict):
                raise ValueError("api_project_directory_previous_source_receipt_unverified")
            old_id = binding["entity_id"]
            reason = _project_rename_evidence(
                prior.get("project_name"), candidate["values"]["project_name"],
                reappeared=key in previous_missing,
                other_current_names=[row["project_name"] for uid, row in masters.items()
                                     if owner_map.get(uid, uid) != owner_map.get(old_id, old_id)
                                     and not row["is_deleted"]])
            if not reason:
                continue
            entry = reviewed.get(key)
            adoption = entry.get("adoption") if isinstance(entry, dict) else None
            current = masters.get(old_id)
            if (not entry or entry.get("identity") != candidate["identity"]
                    or not isinstance(adoption, dict)
                    or set(adoption) != {"entity_id", "revision", "source_values"}
                    or adoption["entity_id"] != old_id
                    or not current or current["is_deleted"]
                    or type(adoption["revision"]) is not int
                    or adoption["revision"] != current["revision"]
                    or adoption["source_values"] != prior):
                raise ValueError("api_project_directory_bound_identity_review_required:" + reason)
            confirmed += 1
        return {"observed_source_reappearance_count": len(previous_missing & set(by_key)),
                "reviewed_identity_conflict_count": confirmed}



    async def _initial_adoptions(self, cur, payload, rows, *, existing_project_ids, inspect_legacy=False):
        """Resolve first bindings through the original revision/baseline contract."""
        by_key = {digest(row["identity"]): row for row in rows}
        await cur.execute(
            "select provider_key,provider_identity,entity_id from business_api_entity_bindings "
            "where org_id='local' and entity_type='project_master' "
            "and provider_key=any(%s::text[])", (list(by_key),))
        bound = {item["provider_key"]: item for item in await cur.fetchall()}
        if any(item["provider_identity"] != by_key[key]["identity"] for key, item in bound.items()):
            raise ValueError("api_project_directory_initial_binding_changed")
        unbound = set(by_key) - set(bound)
        if inspect_legacy:
            from .api_entity_bindings import inspect_project_source_identity
            eligible=set()
            for key in unbound:
                row=by_key[key]
                if await inspect_project_source_identity(cur,identity=row["identity"],
                        values=row["values"],scope_key=self.scope_key) is not None:
                    eligible.add(key)
            unbound-=eligible
        if not unbound:
            return {}
        plan = self._initial_bindings
        if (not isinstance(plan, dict) or set(plan) != {"source_version", "entries"}
                or plan["source_version"] != payload["source_version"]
                or not isinstance(plan["entries"], list)):
            raise ValueError("api_project_directory_identity_resolution_required")
        reviewed, old_ids = {}, set()
        for entry in plan["entries"]:
            if (not isinstance(entry, dict) or set(entry) - {"independent", "legacy_adoptions", "confirm_source_identity"} not in (
                    {"identity", "adoption"}, {"identity", "new"})
                    or ("independent" in entry and entry["independent"] is not True)
                    or ("confirm_source_identity" in entry and (
                        entry["confirm_source_identity"] is not True or "adoption" not in entry))):
                raise ValueError("api_project_directory_initial_binding_invalid")
            identity = entry["identity"]
            if (not isinstance(identity, list) or not identity
                    or any(not isinstance(value, str) or not value for value in identity)):
                raise ValueError("api_project_directory_initial_binding_invalid")
            key = digest(identity)
            if key in reviewed or key not in by_key or identity != by_key[key]["identity"]:
                raise ValueError("api_project_directory_initial_binding_changed")
            if "adoption" in entry:
                adoption = entry["adoption"]
                if (not isinstance(adoption, dict)
                        or set(adoption) != {"entity_id", "revision", "source_values"}
                        or not isinstance(adoption["entity_id"], str)
                        or adoption["entity_id"] not in existing_project_ids
                        or isinstance(adoption["revision"], bool)
                        or not isinstance(adoption["revision"], int)
                        or adoption["revision"] < 1
                        or not isinstance(adoption["source_values"], dict)
                        or set(adoption["source_values"]) != set(by_key[key]["values"])
                        or adoption["entity_id"] in old_ids):
                    raise ValueError("api_project_directory_initial_adoption_invalid")
                old_ids.add(adoption["entity_id"])
                if key in bound and bound[key]["entity_id"] != adoption["entity_id"]:
                    raise ValueError("api_project_directory_initial_binding_changed")
                reviewed[key] = adoption
            else:
                # "new" authorizes a separate source member, never adoption of
                # historical identity. The selection is pinned to this capture.
                if entry["new"] is not True:
                    raise ValueError("api_project_directory_initial_binding_invalid")
                proposed = str(uuid.uuid5(
                    uuid.NAMESPACE_URL, f"costflow:local:project_master:{key}"))
                if proposed in existing_project_ids:
                    raise ValueError("api_project_directory_initial_binding_changed")
                reviewed[key] = None
        if unbound - set(reviewed):
            raise ValueError("api_project_directory_identity_resolution_required")
        if any(adoption is not None and adoption["entity_id"] in {
                item["entity_id"] for key, item in bound.items() if key != provider_key
                } for provider_key, adoption in reviewed.items()):
            raise ValueError("api_project_directory_initial_binding_changed")
        return {key: reviewed[key] for key in unbound if reviewed[key] is not None}


    def _reviewed_independent_keys(self, payload, rows):
        plan = self._initial_bindings
        if not isinstance(plan, dict) or plan.get("source_version") != payload["source_version"]:
            return set()  # Old bootstrap data never overrides a later user edit.
        by_key = {digest(row["identity"]): row["identity"] for row in rows}
        result = {}
        if set(plan) != {"source_version", "entries"} or not isinstance(plan["entries"], list):
            raise ValueError("api_project_directory_initial_binding_invalid")
        for entry in plan["entries"]:
            if not isinstance(entry, dict):
                raise ValueError("api_project_directory_initial_binding_invalid")
            if "independent" not in entry:
                continue
            key = digest(entry.get("identity"))
            if (entry["independent"] is not True or key not in by_key
                    or entry["identity"] != by_key[key]):
                raise ValueError("api_project_directory_initial_binding_changed")
            if set(entry) - {"independent", "confirm_source_identity", "legacy_adoptions"} == {"identity", "adoption"}:
                adoption = entry["adoption"]
                target = adoption.get("entity_id") if isinstance(adoption, dict) else None
                if not isinstance(target, str) or not target:
                    raise ValueError("api_project_directory_initial_binding_invalid")
            elif set(entry) == {"identity", "new", "independent"} and entry["new"] is True:
                target = str(uuid.uuid5(
                    uuid.NAMESPACE_URL, f"costflow:local:project_master:{key}"))
            else:
                raise ValueError("api_project_directory_initial_binding_invalid")
            if key in result:
                raise ValueError("api_project_directory_initial_binding_changed")
            result[key] = target
        return result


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


    async def _apply_hierarchy(self, cur, rows, *, desired_parent_uids=None, changed_rows=None,
                               existing_project_ids=None, independent_source_keys=()):
        desired = (await self._parent_bindings(cur, rows)
                   if desired_parent_uids is None else desired_parent_uids)
        new_ids = (() if existing_project_ids is None
                   else set(desired) - set(existing_project_ids))
        independent_ids = set()
        if independent_source_keys:
            await cur.execute(
                "select provider_key,provider_identity,entity_id from business_api_entity_bindings "
                "where org_id='local' and entity_type='project_master' "
                "and provider_key=any(%s::text[])", (list(independent_source_keys),))
            independent = {row["provider_key"]: row for row in await cur.fetchall()}
            identities = {digest(row["identity"]): row["identity"] for row in rows}
            if (set(independent) != set(independent_source_keys)
                    or any(row["provider_identity"] != identities.get(key)
                           or row["entity_id"] != independent_source_keys[key]
                           for key, row in independent.items())):
                raise ValueError("api_project_directory_initial_binding_changed")
            independent_ids = {row["entity_id"] for row in independent.values()}
        return await apply_project_parent_uids(
            cur, desired, changed_rows=changed_rows, new_project_ids=new_ids,
            independent_project_ids=independent_ids)


    async def _readback_metadata(self, cur, user, saved, rows):
        if saved["prepared_payload"]["protocol"] != PROTOCOL:
            return {"hierarchy_verified": False}  # Old captures omitted Parent ID.
        desired = await self._parent_bindings(cur, rows)
        source_result = saved["result"]
        if "parent_binding_hash" not in source_result:
            raise ValueError("api_project_directory_parent_readback_changed")
        from .legacy_project_owners import load_source_owners, source_owner_binding

        owner_map = await load_source_owners(cur, org_id=user.org_id)
        owner_hash = source_owner_binding(owner_map)
        if (source_result.get("effective_source_owner_hash") != owner_hash
                and (owner_map or "effective_source_owner_hash" in source_result)):
            raise ValueError("api_project_directory_source_owner_readback_changed")
        if digest(sorted(desired.items())) != source_result.get("parent_binding_hash"):
            raise ValueError("api_project_directory_parent_readback_changed")
        await cur.execute(
            "select project_id,raw_json from cloud_project_master where org_id=%s "
            "and project_id=any(%s::text[]) and coalesce(is_deleted,0)=0",
            (user.org_id, list(desired)))
        from .postgres_read_models import _project_is_sub_row, _project_parent_uid

        actual, subrows = {}, {}
        preserve_existing = source_result.get("parent_settings_policy") in {
            "preserve_existing", "source_hierarchy_preserve_manual"}
        for row in await cur.fetchall():
            raw = row["raw_json"] or {}
            raw = json.loads(raw) if isinstance(raw, str) else raw
            actual[row["project_id"]] = (_project_parent_uid({"project_raw_json": raw})
                                        if preserve_existing else str(raw.get("parent_id") or ""))
            subrows[row["project_id"]] = _project_is_sub_row({"project_raw_json": raw})
            if not preserve_existing and subrows[row["project_id"]] != bool(desired[row["project_id"]]):
                raise ValueError("api_project_directory_subrow_readback_changed")
        if set(actual) != set(desired):
            raise ValueError("api_project_directory_parent_readback_missing")
        differences = sum(actual[key] != value for key, value in desired.items())
        subrow_differences = sum(subrows[key] != bool(value) for key, value in desired.items())
        if differences and not preserve_existing:
            raise ValueError("api_project_directory_parent_readback_changed")
        settings = {}
        if preserve_existing:
            for key in ("effective_parent_binding_hash", "effective_subrow_binding_hash"):
                value = source_result.get(key)
                if (not isinstance(value, str) or len(value) != 64
                        or any(character not in "0123456789abcdef" for character in value)):
                    raise ValueError("api_project_directory_settings_receipt_invalid")
            # Source parent observations are independently bound above. The
            # existing editable product settings remain authoritative, even if
            # the user has since changed them through the original UI/API.
            parent_hash = digest(sorted(actual.items()))
            subrow_hash = digest(sorted(subrows.items()))
            settings = {
                "parent_settings_policy": source_result["parent_settings_policy"],
                "effective_parent_binding_hash": parent_hash,
                "effective_subrow_binding_hash": subrow_hash,
                "effective_settings_changed_since_publication": (
                    parent_hash != source_result["effective_parent_binding_hash"]
                    or subrow_hash != source_result["effective_subrow_binding_hash"]),
            }
        return {"hierarchy_verified": True,
                "effective_source_owner_hash": owner_hash,
                "source_owner_readback_verified": True,
                "source_parent_count": sum(bool(value) for value in desired.values()),
                "parent_binding_hash": source_result["parent_binding_hash"],
                "hierarchy_matches_source": differences == 0 and subrow_differences == 0,
                "parent_current_differences": differences,
                "subrow_current_differences": subrow_differences,
                **settings}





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


async def apply_project_parent_uids(cur, desired, *, changed_rows=None, validate_only=False,
                                  new_project_ids=(), independent_project_ids=()):
    """Apply validated internal-UID edges through the existing ownership guard."""
    if (not isinstance(desired, dict)
            or any(not isinstance(child, str) or not child
                   or not isinstance(parent, str) for child, parent in desired.items())):
        raise ValueError("api_project_directory_parent_binding_changed")
    from .postgres_read_models import _project_is_sub_row, _project_parent_uid

    new_ids = set(new_project_ids)
    if (isinstance(new_project_ids, (str, bytes)) or not new_ids <= set(desired)
            or any(not isinstance(key, str) or not key for key in new_ids)):
        raise ValueError("api_project_directory_new_project_set_invalid")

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
    actual = {key: _project_parent_uid({"project_raw_json": raw}) for key, raw in raw_by_id.items()}
    independent_ids = set(independent_project_ids)
    if (isinstance(independent_project_ids, (str, bytes))
            or not independent_ids <= set(desired)):
        raise ValueError("api_project_directory_independent_set_invalid")
    updates, removals, preserved, existing_preserved, manual_conflicts = {}, {}, 0, 0, 0
    for entity_id, parent_id in desired.items():
        if entity_id not in projects or (parent_id and parent_id not in projects):
            raise ValueError("api_project_directory_parent_entity_missing")
        raw = raw_by_id[entity_id]
        current = actual[entity_id]
        raw_parent = str(raw.get("parent_id") or "")
        owned = "_api_parent_id" in raw and raw_parent == raw["_api_parent_id"]
        raw_flag = raw.get("is_sub_row")
        api_flag = raw.get("_api_is_sub_row")
        api_flag_owned = isinstance(api_flag, bool) and api_flag is raw_flag
        manual_flag = isinstance(raw_flag, bool) and not api_flag_owned
        if entity_id in independent_ids:
            # Explicit user-reviewed independence is retained as the existing
            # original product's Boolean override, not a name-specific exception.
            if ((manual_flag and raw_flag is True)
                    or (raw_parent and raw_parent != "__child__" and not owned)):
                raise ValueError("api_project_directory_independent_manual_conflict")
            parent_id = ""
            patch = {"is_sub_row": False, "parent_id": ""}
            removals[entity_id] = [key for key in ("_api_is_sub_row", "_api_parent_id") if key in raw]
        elif (manual_flag and raw_flag is False) or (
                raw_parent and raw_parent != "__child__" and not owned):
            # Actual manual independence/real parent wins. Empty fields or
            # source='manual' alone are not proof of a manual hierarchy choice.
            preserved += 1
            manual_conflicts += int(
                current != parent_id
                or _project_is_sub_row({"project_raw_json": raw}) != bool(parent_id))
            existing_preserved += int(entity_id not in new_ids)
            continue
        elif raw_parent == "__child__" and not parent_id:
            preserved += 1
            manual_conflicts += int(
                current != parent_id
                or _project_is_sub_row({"project_raw_json": raw}) != bool(parent_id))
            existing_preserved += int(entity_id not in new_ids)
            continue
        else:
            patch = {}
            if current != parent_id:
                patch = {"parent_id": parent_id, "_api_parent_id": parent_id}
            if manual_flag and _project_is_sub_row({"project_raw_json": raw}) != bool(parent_id):
                manual_conflicts += 1
            if api_flag_owned:
                patch.update(is_sub_row=bool(parent_id), _api_is_sub_row=bool(parent_id))
        actual[entity_id] = parent_id
        if removals.get(entity_id) or any(key not in raw or raw[key] != value for key, value in patch.items()):
            updates[entity_id] = patch
            raw_by_id[entity_id] = {key: value for key, value in raw.items()
                                    if key not in removals.get(entity_id, ())} | patch
        else:
            existing_preserved += int(entity_id not in new_ids)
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
        return {"parent_rows_to_update": len(updates), "parent_manual_rows_retained": preserved,
                "parent_manual_conflict_count": manual_conflicts,
                "parent_existing_rows_retained": existing_preserved}
    for entity_id, patch in updates.items():
        await cur.execute(
            "update cloud_project_master set raw_json=(coalesce(raw_json::jsonb,'{}'::jsonb) "
            "- %s::text[]) || %s::jsonb,revision=revision+1,updated_at=clock_timestamp() "
            "where org_id='local' and project_id=%s returning revision",
            (removals.get(entity_id, []), Jsonb(patch), entity_id))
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
            "parent_manual_conflict_count": manual_conflicts,
            "parent_existing_rows_retained": existing_preserved,
            "source_parent_count": sum(bool(value) for value in desired.values()),
            "parent_binding_hash": digest(sorted(desired.items())),
            "parent_settings_policy": "source_hierarchy_preserve_manual",
            "effective_parent_binding_hash": digest(sorted((key, actual[key]) for key in desired)),
            "effective_subrow_binding_hash": digest(sorted(
                (key, _project_is_sub_row({"project_raw_json": raw_by_id[key]})) for key in desired)),
            "independent_override_count": len(independent_ids),
            "independent_override_binding_hash": digest(sorted(independent_ids)),
            "hierarchy_matches_source": all(
                actual[key] == value
                and _project_is_sub_row({"project_raw_json": raw_by_id[key]}) == bool(value)
                for key, value in desired.items())}



class ProjectDirectoryWorkerAdapter(OriginalMasterImportAdapter):
    """Keep JSON capture and reuse the original durable import and queue."""
    def __init__(self, repository, *, user, fetch_packet, schedule, import_service,
                 session_checker, impact_graph, initial_bindings=None):
        self.publication=ApiProjectDirectoryPublication(repository,initial_bindings=initial_bindings)
        self.fetch_packet=fetch_packet
        authorizer=import_service._scheduled_authorizer
        super().__init__(repository,user=user,source_id=SOURCE,import_service=import_service,
            session_checker=session_checker,actor_session_id="",capture_excel=None,
            verify_preview=self._verify_native_preview,impact_graph=impact_graph,
            schedule=schedule,scheduled_authorizer=authorizer)
        self.project_directory=self.publication


    async def reconcile_review_jobs(self):
        # Human review runs are original imports, not fabricated nightly slots.
        # Reload their immutable receipts so process loss cannot hide their jobs.
        async with self.repository._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("select * from file_import_runs r where r.org_id=%s and r.import_type=%s "
                    "and r.status='succeeded' and r.parsed_state->>'source_kind'='project_directory_json' "
                    "and jsonb_typeof(r.preview_metadata->'request'->'project_directory_review')='object' "
                    "and exists(select 1 from jsonb_array_elements(r.result->'queued_jobs') q "
                    "join business_compute_jobs j on j.job_id=q->>'job_id' "
                    "where j.status not in ('succeeded','done')) order by r.created_at,r.run_id",
                    ("local",SOURCE))
                rows=[dict(row) for row in await cur.fetchall()]
        reviews=[]
        for row in rows:
            try:result=await self._consume_review_run(row)
            except PermissionError:
                result={"status":"blocked","jobs":[],"error":"api_project_directory_review_actor_unavailable"}
            reviews.append({"run_id":str(row["run_id"]),"result":result})
        if not reviews:return {"status":"not_loaded","jobs":[],"review_runs":[]}
        return {"status":"succeeded" if all(item["result"].get("status")=="succeeded" for item in reviews) else "pending",
                "jobs":[],"review_runs":reviews}

    async def _consume_review_run(self, row):
        from .secure_file_imports import _request_from_durable
        from .models import UserContext
        from .permissions import check_business_permission
        from .secure_file_imports import IMPORT_MANIFEST
        request=_request_from_durable(row)
        resolver=self.schedule.current_actor_resolver
        if not callable(resolver):raise PermissionError("api_project_directory_review_actor_unavailable")
        owner=await resolver(row["user_id"])
        if not isinstance(owner,UserContext) or owner.user_id!=row["user_id"] or owner.org_id!=row["org_id"]:
            raise PermissionError("api_project_directory_review_actor_unavailable")
        async def authorize(cursor=None,job_types=()):
            # This is a committed human import, not a scheduled source claim.
            # Resolve its current owner; old session text is audit, not a login.
            current=await resolver(row["user_id"])
            if (not isinstance(current,UserContext) or current.user_id!=row["user_id"]
                    or current.org_id!=row["org_id"] or current.force_password_change):
                raise PermissionError("api_project_directory_review_actor_unavailable")
            decision=await check_business_permission(self.repository,current,
                action=IMPORT_MANIFEST[SOURCE].permission_action,project_ids=[])
            if not decision.allowed:raise PermissionError("api_project_directory_review_actor_unavailable")
            async def proof(cur):
                await cur.execute("select * from file_import_runs where run_id=%s and org_id=%s and user_id=%s",
                    (row["run_id"],row["org_id"],row["user_id"]))
                saved=await cur.fetchone()
                if not saved or saved["status"]!="succeeded" or saved["result"]!=row["result"]:
                    raise ValueError("api_project_directory_review_commit_unverified")
                stored=_request_from_durable(saved)
                from costflow.integrations.lark_api_registry import registered_sources
                import hashlib
                registration=next(item for item in registered_sources() if item.source_id==SOURCE)
                binding=stored.source_binding or {}
                if (stored.import_type!=SOURCE or stored.org_id!=saved["org_id"] or stored.project_ids
                        or stored.import_mode!="incremental" or not stored.actor_session_id
                        or binding.get("source_id")!=SOURCE or binding.get("registered_sheet_id")!=registration.sheet_id
                        or binding.get("registration_hash")!=registration.registration_hash
                        or binding.get("file_hash")!=saved["file_hash"]
                        or hashlib.sha256(bytes(saved["upload_payload"])).hexdigest()!=saved["file_hash"]
                        or len(saved["upload_payload"])!=saved["file_bytes"]):
                    raise ValueError("api_project_directory_review_commit_unverified")
                parsed=parse_project_directory_json(bytes(saved["upload_payload"]),source_binding=stored.source_binding)
                review=stored.project_directory_review;result=saved["result"]
                if (stored!=request or stored.scheduled_authorization is not None or not review
                        or parsed.source_kind!=(saved["parsed_state"] or {}).get("source_kind")
                        or result.get("review_origin_run_id")!=review["origin_run_id"]
                        or result.get("review_decision_hash")!=digest(review)
                        or result.get("operation_id")!=stored.operation_id
                        or result.get("diagnostics_id")!=stored.diagnostics_id):
                    raise ValueError("api_project_directory_review_commit_unverified")
                await cur.execute("select status,parsed_state from file_import_runs where run_id=%s and org_id=%s",
                                  (review["origin_run_id"],saved["org_id"]))
                origin=await cur.fetchone()
                if (not origin or origin["status"]!="succeeded" or origin["parsed_state"]!=saved["parsed_state"]
                        or result.get("source_version")!=parsed.matched_columns["source_version"]
                        or result.get("directory_scope")!=self.publication.scope_key):
                    raise ValueError("api_project_directory_review_commit_unverified")
                from dataclasses import asdict
                if asdict(parsed)!=saved["parsed_state"]:
                    raise ValueError("api_project_directory_review_commit_unverified")
                await cur.execute("select * from business_mutations where audit_id=%s",(result["audit_id"],))
                audit=await cur.fetchone()
                if (not audit or audit["operation_id"]!=stored.operation_id
                        or audit["diagnostics_id"]!=stored.diagnostics_id or audit["user_id"]!=owner.user_id
                        or audit["idempotency_key"]!=stored.idempotency_key
                        or audit["actor_session_id"]!=stored.actor_session_id
                        or audit["operation"]!="import" or audit["entity_type"]!=SOURCE
                        or audit["payload"].get("source_detail")!=parsed.source_detail):
                    raise ValueError("api_project_directory_review_audit_unverified")
            if cursor is not None:await proof(cursor)
            else:
                async with self.repository._pool.connection() as conn:
                    async with conn.cursor() as cur:await proof(cur)
        return await self._consume_committed_import_jobs(row=row,user=owner,authorize=authorize)

    async def _verify_native_preview(self, **kwargs):
        return await self.publication.verify_preview(user=self.user,**kwargs)

    async def _capture_source(self, claim):
        import hashlib
        from costflow.integrations.lark_api_registry import registered_sources
        packet=await self.fetch_packet(claim)
        validate_project_directory_capture(packet)
        registration=next(row for row in registered_sources() if row.source_id==SOURCE)
        payload=json.dumps(packet,ensure_ascii=False,separators=(",",":"),sort_keys=True).encode("utf-8")
        return {"payload":payload,"filename":SOURCE+".json","source_binding":{
            "source_id":SOURCE,"registered_sheet_id":registration.sheet_id,
            "worksheet_title":registration.sheet_id,"registration_hash":registration.registration_hash,
            "file_hash":hashlib.sha256(payload).hexdigest(),
            "provider_namespace":packet["candidates"][0]["identity"][:4]}}

