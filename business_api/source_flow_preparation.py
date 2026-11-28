"""Operation-bound old FLOW images for asynchronous source publication.

Preparation belongs to the source import transaction, before source writes. It
does not authorize a write or admit a later patch: the publisher must recheck the
saved roots and account for every intervening input transition before using it.
"""

import gzip
import hashlib
import json
import os
import re
import zlib

from costflow.services.flow_row_store import freeze_flow_value

from .flow_content_publication import FlowContentRead, FlowContentScope
from .read_models import ReadModelUnavailable


async def prepare_source_flow_images(cur, *, user, operation_id, audit_id, source_records, project_ids):
    """Persist one compressed, content-deduplicated candidate in caller's transaction.

    The caller holds the source import gate. Empty/no valid read baselines are a
    no-op. No current row is reconstructed after source changes, and no complete
    FLOW body or historical dependency task list is copied here.
    """
    if not isinstance(operation_id, str) or not operation_id or operation_id != operation_id.strip():
        raise ValueError("FLOW source preparation operation identity is malformed")
    if (not isinstance(source_records, tuple) or any(not isinstance(pair, tuple) or len(pair) != 2
            or any(not isinstance(key, str) or not key or key != key.strip() for key in pair)
            for pair in source_records)):
        raise ValueError("FLOW source preparation record identities are malformed")
    if not source_records:
        return None
    # Rolling upgrades retain the old source import path until migration 084.
    await cur.execute("select to_regclass('business_source_flow_preparations') is not null as supported")
    if not (await cur.fetchone())["supported"]:
        return None
    await cur.execute("select 1 from business_mutations where audit_id=%s and operation_id=%s "
        "and operation='import' and entity_type='source_rows'", (audit_id, operation_id))
    if await cur.fetchone() is None:
        raise ValueError("FLOW source preparation has no matching import operation")
    records = tuple(sorted(set(source_records)))
    from .scalar_flow_content import capture_flow_change_baselines

    baselines = await capture_flow_change_baselines(cur, user=user, project_ids=project_ids)
    if not baselines:
        return None
    images = {}
    selections = {}
    scopes = []
    for read, root in baselines:
        scope = read.scope
        selected = scope.project_ids or ((scope.scope_key,) if scope.scope_key != "__org__" else ())
        if selected not in selections:
            rows = await _source_images(cur, user.org_id, selected, records)
            refs = []
            for row in rows:
                key = hashlib.sha256(_encode(row)).hexdigest()
                images.setdefault(key, row)
                refs.append(key)
            selections[selected] = refs
        scopes.append({"identity": scope.identity, "scope_hash": scope.scope_hash, "root": root,
            "data_input_hash": read.data_input_hash, "generation_hash": read.generation_hash,
            "event_scope_keys": list(read.event_scope_keys), "event_sequence": read.event_sequence,
            "inputs": {key: read.inputs[key] for key in ("projections", "sources", "dependencies")},
            "rows": selections[selected]})
    body = _encode({"schema": "source_flow_preparation.v1", "org_id": user.org_id,
        "operation_id": operation_id, "source_records": records, "scopes": scopes, "images": images})
    digest = hashlib.sha256(body).hexdigest()
    compressed = gzip.compress(body, mtime=0)
    # An operation cannot silently replace its own before-state on replay.
    await cur.execute("insert into business_source_flow_preparations(org_id,operation_id,audit_id,content_hash,body_gzip) "
        "values(%s,%s,%s,%s,%s)", (user.org_id, operation_id, audit_id, digest, compressed))
    if os.environ.get("BUSINESS_SOURCE_FLOW_DELTAS", "").strip().lower() in {"1", "true", "yes"}:
        from psycopg.types.json import Jsonb

        for binding in scopes:
            identity = binding["identity"]
            marker = {"schema_version": "source_flow_prepared.v1", "org_id": user.org_id,
                "operation_id": operation_id, "source_key": records[0][0], "preparation_hash": digest,
                "scope_key": identity["scope_key"], "project_ids": identity["project_ids"],
                "scope_hash": binding["scope_hash"], "base_root": binding["root"]}
            event_id = "source-flow-prepared:" + hashlib.sha256(_encode({"org_id": user.org_id,
                "operation_id": operation_id, "scope_hash": binding["scope_hash"]})).hexdigest()
            payload = {"source_flow_prepared": marker}
            await cur.execute("insert into business_change_events(event_id,org_id,scope_key,audit_id,operation_id,diagnostics_id,"
                "operation,entity_type,entity_id,field_key,revision_scope,revision,actor_id,actor_display_name,"
                "authoritative_result,content_hash,is_deleted) values(%s,%s,%s,%s,%s,%s,"
                "'source_flow_prepared','source_rows',%s,'','collection',1,%s,%s,%s,%s,false) returning event_sequence",
                (event_id, user.org_id, identity["scope_key"], event_id, operation_id, event_id, records[0][0],
                 user.user_id, str(user.display_name or user.user_id), Jsonb(payload), hashlib.sha256(_encode(payload)).hexdigest()))
            sequence = (await cur.fetchone())["event_sequence"]
            await cur.execute("select pg_notify('costflow_business_events',%s)", (str(sequence),))
    return {"content_hash": digest, "scope_count": len(scopes), "unique_image_count": len(images),
            "decoded_bytes": len(body), "compressed_bytes": len(compressed)}


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


async def _source_images(cur, org_id, selected, records):
    from .postgres_read_models import PostgresReadModelProvider
    from .project_analysis_outputs import _build_with_transaction_reader
    from .runtime_snapshots import normalize_runtime_snapshot

    def build(fetchall):
        provider = PostgresReadModelProvider("", org_id=org_id, query_runner=fetchall, query_runner_trust_jsonb=True)
        rows = provider.flow_source_patch_rows(project_ids=selected, source_records=records)
        return normalize_runtime_snapshot("flow", {"details": rows})["rows"]

    return await _build_with_transaction_reader(cur, build)


async def load_source_flow_preparation(cur, *, org_id, operation_id, audit_id):
    """Read a verified candidate once; this does not admit a current publication.

    A missing candidate is a normal full-read fallback. Corruption or a different
    import identity is an explicit failure, never interpreted as an empty delta.
    The caller must separately fence current inputs and lock/verify old heads.
    """
    if any(not isinstance(key, str) or not key or key != key.strip() for key in (org_id, operation_id, audit_id)):
        raise ValueError("FLOW source preparation lookup identity is malformed")
    await cur.execute("select to_regclass('business_source_flow_preparations') is not null as supported")
    if not (await cur.fetchone())["supported"]:
        return None
    await cur.execute("select saved.audit_id,saved.content_hash,saved.body_gzip,audit.operation_id,audit.entity_id "
        "as source_key,audit.operation,audit.entity_type,audit.base_revision,audit.revision "
        "from business_source_flow_preparations saved join business_mutations audit on audit.audit_id=saved.audit_id "
        "where saved.org_id=%s and saved.operation_id=%s", (org_id, operation_id))
    saved = await cur.fetchone()
    if saved is None:
        return None
    if (saved["audit_id"] != audit_id or saved["operation_id"] != operation_id
            or saved["operation"] != "import" or saved["entity_type"] != "source_rows"
            or int(saved["revision"]) <= int(saved["base_revision"])):
        raise ReadModelUnavailable("source FLOW preparation import binding differs")
    try:
        raw = gzip.decompress(bytes(saved["body_gzip"]))
        if hashlib.sha256(raw).hexdigest() != saved["content_hash"]:
            raise ValueError("checksum")
        body = json.loads(raw)
        if (_encode(body) != raw or body["schema"] != "source_flow_preparation.v1"
                or body["org_id"] != org_id or body["operation_id"] != operation_id):
            raise ValueError("identity")
        records = body["source_records"]
        if (not isinstance(records, list) or not records or any(not isinstance(pair, list) or len(pair) != 2
                or pair[0] != saved["source_key"] or not isinstance(pair[1], str) or not pair[1]
                or pair[1] != pair[1].strip() for pair in records)
                or records != sorted(map(list, set(map(tuple, records))))):
            raise ValueError("sources")
        images = body["images"]
        if not isinstance(images, dict) or any(not _digest(key) or hashlib.sha256(_encode(row)).hexdigest() != key
                or not isinstance(row, dict) or not isinstance(row.get("row_key"), str) or not row["row_key"]
                for key, row in images.items()):
            raise ValueError("images")
        scopes, referenced, identities = body["scopes"], set(), set()
        if not isinstance(scopes, list) or not scopes:
            raise ValueError("scopes")
        for binding in scopes:
            identity = binding["identity"]
            scope = FlowContentScope(identity["org_id"], identity["scope_key"], identity["role"],
                tuple(identity["authorized_project_ids"]), tuple(identity["project_ids"]), tuple(identity["source_keys"]),
                identity["presentation_contract_version"], identity["row_content_hash_schema"])
            if (scope.org_id != org_id or scope.identity != identity or scope.scope_hash != binding["scope_hash"]
                    or scope.scope_hash in identities or not _digest(binding["root"]) or not _digest(binding["generation_hash"])):
                raise ValueError("scope identity")
            identities.add(scope.scope_hash)
            keys = binding["event_scope_keys"]
            if (not isinstance(keys, list) or not keys or any(not isinstance(key, str) or not key for key in keys)
                    or keys != sorted(set(keys)) or "__org__" not in keys
                    or type(binding["event_sequence"]) is not int or binding["event_sequence"] < 0):
                raise ValueError("event binding")
            read = FlowContentRead(scope, tuple(keys), binding["event_sequence"],
                {**binding["inputs"], "data_fence_supported": True}, binding["generation_hash"])
            if read.data_input_hash != binding["data_input_hash"]:
                raise ValueError("input binding")
            refs = binding["rows"]
            if (not isinstance(refs, list) or any(not isinstance(ref, str) or ref not in images for ref in refs)
                    or len({images[ref]["row_key"] for ref in refs}) != len(refs)):
                raise ValueError("row references")
            referenced.update(refs)
        if referenced != images.keys():
            raise ValueError("unreferenced images")
    except (ValueError, TypeError, KeyError, UnicodeError, OSError, EOFError, zlib.error) as exc:
        raise ReadModelUnavailable("source FLOW preparation content is invalid") from exc
    return freeze_flow_value(body)


def _digest(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


async def source_flow_dependency_step(cur, job):
    """Record only this fresh transaction's actual relevant version increments.

    Keep the small step in the existing task result. A replay or borrowed guard
    cannot fabricate a new transition; missing evidence must later prevent delta
    admission. Read dependencies never become claimed writes.
    """
    from .dependency_scopes import ScopeGuard, validate_projection_scope

    request = job.get("request_scope") or {}
    guard = job.get("_dependency_guard")
    if (request.get("scope_version") != 2 or not job.get("source_batch_id")
            or not isinstance(guard, ScopeGuard) or guard.locks_preheld):
        return None
    await cur.execute("select to_regclass('business_source_flow_preparations') is not null as supported")
    if not (await cur.fetchone())["supported"]:
        return None
    await cur.execute("select audit_id,content_hash from business_source_flow_preparations where org_id=%s and operation_id=%s",
        (guard.scope.org_id, job["operation_id"]))
    prepared = await cur.fetchone()
    if prepared is None:
        return None
    if prepared["audit_id"] != job["audit_id"]:
        raise ReadModelUnavailable("source FLOW dependency step import binding differs")
    held = getattr(cur.connection, "_costflow_dependency_scope", None)
    if (held is None or held[0] != guard.transaction_id or held[1] != guard.scope or type(held[2]) is not bool):
        raise ReadModelUnavailable("source FLOW dependency step has no owning guard")
    await validate_projection_scope(cur, guard)
    keys = (("global",) if guard.scope.global_write else guard.scope.write_keys) if held[2] else ()
    versions = dict(guard.versions)
    writes = []
    for key in keys:
        if key == "global" or key.startswith(("project:", "comparison:")):
            after = versions[key]
            if after <= 0:
                raise ReadModelUnavailable("source FLOW dependency step version is invalid")
            writes.append([key, after - 1, after])
    return {"schema": "source_flow_dependency_step.v1", "preparation_hash": prepared["content_hash"],
            "writes": writes}


def _dependency_chain_matches(binding, steps, current_dependencies):
    """Compare relevant version intervals, independently of task completion time."""
    identity = binding["identity"]
    projects = set(identity["project_ids"] or ([identity["scope_key"]] if identity["scope_key"] != "__org__" else []))

    def relevant(key):
        return key == "global" or not projects or key.partition(":")[2] in projects

    before = {row["scope_key"]: row["revision"] for row in binding["inputs"]["dependencies"] if relevant(row["scope_key"])}
    current = {row["scope_key"]: row["revision"] for row in current_dependencies if relevant(row["scope_key"])}
    transitions = {}
    for step in steps:
        for key, start, end in step["writes"]:
            if relevant(key):
                transitions.setdefault(key, []).append((start, end))
    for key in before.keys() | current.keys() | transitions.keys():
        version = before.get(key, 0)
        for start, end in sorted(transitions.get(key, ())):
            if start != version:
                return False
            version = end
        if version != current.get(key, 0):
            return False
    return True


async def matching_source_dependency_scopes(cur, *, preparation):
    """Return scopes whose dependency changes are explained by this import.

    Read under the caller's publication fence. This checks dependency continuity
    only; it does not validate source/projection revisions or authorize head writes.
    All five v2 source stages must have complete, preparation-bound evidence.
    """
    stages = ("fingerprint_source_rows", "rebuild_split_rows", "rebuild_vendor_resolution",
              "recalculate_supplier_rollups", "recalculate_project_rollups")
    digest = hashlib.sha256(_encode(preparation)).hexdigest()
    await cur.execute("select job.job_type,job.status,job.output_revision,job.audit_id,job.source_batch_id,job.source_key,"
        "job.output_detail,saved.audit_id as preparation_audit_id,saved.content_hash,"
        "audit.entity_id as import_source_key,audit.payload->>'source_batch_id' as import_batch_id "
        "from business_compute_jobs job join business_source_flow_preparations saved "
        "on saved.operation_id=job.operation_id join business_mutations audit on audit.audit_id=saved.audit_id "
        "where saved.org_id=%s and saved.operation_id=%s "
        "and job.job_type=any(%s::text[])", (preparation["org_id"], preparation["operation_id"], list(stages)))
    jobs = await cur.fetchall()
    if (len(jobs) != len(stages) or {job["job_type"] for job in jobs} != set(stages)
            or any(job["status"] != "succeeded" or type(job["output_revision"]) is not int or job["output_revision"] <= 0 for job in jobs)):
        return ()
    if (len({job["source_batch_id"] for job in jobs}) != 1 or not jobs[0]["source_batch_id"]
            or any(job["audit_id"] != job["preparation_audit_id"] or job["content_hash"] != digest
                   or job["source_batch_id"] != job["import_batch_id"] or job["source_key"] != job["import_source_key"] for job in jobs)):
        raise ReadModelUnavailable("source FLOW dependency stages have different import bindings")
    steps = []
    for job in jobs:
        if not isinstance(job["output_detail"], dict):
            raise ReadModelUnavailable("source FLOW dependency stage output is invalid")
        step = job["output_detail"].get("source_flow_dependency_step")
        if step is None:
            return ()
        if (not isinstance(step, dict) or step.get("schema") != "source_flow_dependency_step.v1"
                or step.get("preparation_hash") != digest or not isinstance(step.get("writes"), list)):
            raise ReadModelUnavailable("source FLOW dependency stage evidence is invalid")
        keys = set()
        for entry in step["writes"]:
            if (not isinstance(entry, list) or len(entry) != 3 or not isinstance(entry[0], str)
                    or (entry[0] != "global" and (entry[0].partition(":")[0] not in {"project", "comparison"}
                        or not entry[0].partition(":")[2] or entry[0].partition(":")[2] != entry[0].partition(":")[2].strip()))
                    or entry[0] in keys or type(entry[1]) is not int or type(entry[2]) is not int
                    or entry[1] < 0 or entry[2] != entry[1] + 1):
                raise ReadModelUnavailable("source FLOW dependency stage interval is invalid")
            keys.add(entry[0])
        steps.append(step)
    await cur.execute("select scope_key,revision from business_dependency_revisions where org_id=%s "
        "and (scope_key='global' or scope_key like 'project:%%' or scope_key like 'comparison:%%')",
        (preparation["org_id"],))
    current = await cur.fetchall()
    return tuple(binding["scope_hash"] for binding in preparation["scopes"]
                 if _dependency_chain_matches(binding, steps, current))


async def matching_source_manifest_scopes(cur, *, preparation):
    """Check source transitions against the immutable import event, under a fence.

    This is one admission condition only. Projection continuity and root/context
    publication remain the caller's responsibility. An intervening source update
    makes the candidate ineligible rather than silently absorbing another import.
    """
    await cur.execute("select audit.base_revision,audit.revision,audit.entity_id as source_key,"
        "audit.payload->>'source_batch_id' as source_batch_id,event.authoritative_result,event.content_hash "
        "from business_source_flow_preparations saved join business_mutations audit on audit.audit_id=saved.audit_id "
        "join business_change_events event on event.audit_id=audit.audit_id and event.operation_id=saved.operation_id "
        "and event.org_id=saved.org_id and event.operation='import' and event.entity_id=audit.entity_id "
        "and event.revision=audit.revision where saved.org_id=%s and saved.operation_id=%s",
        (preparation["org_id"], preparation["operation_id"]))
    events = await cur.fetchall()
    if len(events) != 1:
        raise ReadModelUnavailable("source FLOW import event is missing or ambiguous")
    event = events[0]
    result = event["authoritative_result"]
    if (not isinstance(result, dict) or hashlib.sha256(_encode(result)).hexdigest() != event["content_hash"]
            or result.get("source_key") != event["source_key"]
            or result.get("source_batch_id") != event["source_batch_id"]
            or not event["source_batch_id"] or not _digest(result.get("content_hash"))
            or type(result.get("row_count")) is not int or result["row_count"] < 0
            or {pair[0] for pair in preparation["source_records"]} != {event["source_key"]}):
        raise ReadModelUnavailable("source FLOW import event binding is invalid")
    # Historical Ramp imports use the explicitly retained legacy manifest hash.
    schema = result.get("hash_schema", "legacy" if event["source_key"] == "ramp" else None)
    if schema not in {"legacy", "source.content.root.v1"}:
        raise ReadModelUnavailable("source FLOW import hash schema is unsupported")
    await cur.execute("select source_key,revision,content_hash,row_count,hash_schema,source_batch_id "
        "from business_source_snapshot_manifests")
    rows = await cur.fetchall()
    current = {row["source_key"]: {key: row[key] for key in
        ("source_key", "revision", "content_hash", "row_count", "hash_schema")} for row in rows}
    expected = {"source_key": event["source_key"], "revision": event["revision"],
        "content_hash": result["content_hash"], "row_count": result["row_count"], "hash_schema": schema}
    if (current.get(event["source_key"]) != expected or not any(row["source_key"] == event["source_key"]
            and row["source_batch_id"] == event["source_batch_id"] for row in rows)):
        return ()
    matches = []
    for binding in preparation["scopes"]:
        before = {row["source_key"]: dict(row) for row in binding["inputs"]["sources"]}
        if before.get(event["source_key"], {}).get("revision", 0) != event["base_revision"]:
            continue
        before[event["source_key"]] = expected
        if before == current:
            matches.append(binding["scope_hash"])
    return tuple(matches)


async def matching_source_projection_scopes(cur, *, preparation):
    """Require exactly this import's five counter advances and persisted outputs.

    Each source stage reserves one transactional counter value. A replay reuses
    that value; an intervening publisher consumes another value and disqualifies
    this candidate. This does not replace dependency/source or head admission.
    """
    source = preparation["source_records"][0][0]
    keys = {"fingerprint_source_rows": "source_fingerprint:" + source,
        "rebuild_split_rows": "flow", "rebuild_vendor_resolution": "vendor_resolution",
        "recalculate_supplier_rollups": "supplier_rollup", "recalculate_project_rollups": "project_rollup"}
    await cur.execute("""select job.job_type,job.status,job.output_revision,
        case job.job_type
          when 'fingerprint_source_rows' then exists(select 1 from business_source_fingerprint_outputs output
            where output.job_id=job.job_id and output.output_revision=job.output_revision
              and output.source_key=job.source_key and output.source_batch_id=job.source_batch_id)
          when 'rebuild_split_rows' then exists(select 1 from business_flow_projection_outputs output
            where output.output_revision=job.output_revision and output.source_key=job.source_key
              and output.source_batch_id=job.source_batch_id)
          when 'rebuild_vendor_resolution' then exists(select 1 from business_vendor_resolution_outputs output
            where output.job_id=job.job_id and output.output_revision=job.output_revision)
          when 'recalculate_supplier_rollups' then exists(select 1 from business_supplier_rollup_outputs output
            where output.job_id=job.job_id and output.output_revision=job.output_revision)
          when 'recalculate_project_rollups' then exists(select 1 from business_project_rollup_outputs output
            where output.job_id=job.job_id and output.output_revision=job.output_revision)
        end as persisted
        from business_compute_jobs job join business_source_flow_preparations saved
          on saved.operation_id=job.operation_id and saved.audit_id=job.audit_id
        where saved.org_id=%s and saved.operation_id=%s and job.job_type=any(%s::text[])""",
        (preparation["org_id"], preparation["operation_id"], list(keys)))
    jobs = await cur.fetchall()
    if (len(jobs) != len(keys) or {job["job_type"] for job in jobs} != keys.keys()
            or any(job["status"] != "succeeded" or not job["persisted"]
                   or type(job["output_revision"]) is not int or job["output_revision"] <= 0 for job in jobs)):
        return ()
    outputs = {keys[job["job_type"]]: job["output_revision"] for job in jobs}
    await cur.execute("select projection_key,revision from business_projection_revisions")
    current = {row["projection_key"]: row["revision"] for row in await cur.fetchall()}
    matches = []
    for binding in preparation["scopes"]:
        before = {row["projection_key"]: row["revision"] for row in binding["inputs"]["projections"]}
        if any(revision != before.get(key, 0) + 1 for key, revision in outputs.items()):
            continue
        if {**before, **outputs} == current:
            matches.append(binding["scope_hash"])
    return tuple(matches)


async def lock_source_flow_baselines(cur, *, preparation):
    """Fence inputs and lock still-current prepared heads in canonical order.

    Call in the source finalizer transaction before any project/head locks, after
    all source tasks commit. The brief organization read fence increments no
    dependency and grants no financial write scope. Returned heads still require
    current context/row verification and atomic patch/outbox publication.
    """
    from .dependency_scopes import DependencyScope, acquire_scope, validate_projection_scope
    from .flow_content_publication import _read_head

    guard = await acquire_scope(cur, DependencyScope(org_id=preparation["org_id"], global_write=True), write=False)
    matches = set(await matching_source_dependency_scopes(cur, preparation=preparation))
    if not matches:
        return ()
    matches.intersection_update(await matching_source_manifest_scopes(cur, preparation=preparation))
    if not matches:
        return ()
    matches.intersection_update(await matching_source_projection_scopes(cur, preparation=preparation))
    admitted = []
    for binding in sorted(preparation["scopes"], key=lambda value: value["scope_hash"]):
        if binding["scope_hash"] not in matches:
            continue
        identity = binding["identity"]
        scope = FlowContentScope(identity["org_id"], identity["scope_key"], identity["role"],
            tuple(identity["authorized_project_ids"]), tuple(identity["project_ids"]), tuple(identity["source_keys"]),
            identity["presentation_contract_version"], identity["row_content_hash_schema"])
        await cur.execute("select pg_advisory_xact_lock(hashtextextended(%s,0))",
            ("flow-content:" + scope.org_id + ":" + scope.scope_hash,))
        head = await _read_head(cur, scope)
        if (head is None or head["manifest"].get("root") != binding["root"]
                or head["data_input_hash"] != binding["data_input_hash"]):
            continue
        read = FlowContentRead(scope, tuple(binding["event_scope_keys"]), binding["event_sequence"],
            {**binding["inputs"], "data_fence_supported": True}, binding["generation_hash"])
        admitted.append((read, binding["root"], head))
    await validate_projection_scope(cur, guard)
    return tuple(admitted)


def _rollup_project_id(values):
    """Mirror the persisted leaf grouping. Older partial images need a full rollup read."""
    from costflow.constants import EMPTY_PROJECT_BUCKET_ID

    project = values.get("recognized_project_id")
    if not isinstance(project, str) or project.strip():
        return project
    if values.get("recognized_project_state") == "ignored":
        return ""
    name = values.get("split_project_name")
    if not isinstance(name, str) or "recognized_project_state" not in values:
        return None
    return "raw:" + (name.strip() or EMPTY_PROJECT_BUCKET_ID)


async def read_source_flow_row_changes(cur, *, preparation):
    """Build unpublished row differences inside the caller's publication fence.

    Accept the result of load_source_flow_preparation. Only recorded source
    identities are read, once per distinct project selection. The caller still
    owns current-input admission, context/footer calculation and atomic publish.
    """
    current_by_selection = {}
    changes = {}
    records = tuple(tuple(pair) for pair in preparation["source_records"])
    for binding in preparation["scopes"]:
        identity = binding["identity"]
        selected = tuple(identity["project_ids"]) or ((identity["scope_key"],) if identity["scope_key"] != "__org__" else ())
        if selected not in current_by_selection:
            rows = await _source_images(cur, preparation["org_id"], selected, records)
            current = {row["row_key"]: (row, hashlib.sha256(_encode(row)).hexdigest()) for row in rows}
            if len(current) != len(rows):
                raise ReadModelUnavailable("source FLOW current rows have duplicate identities")
            current_by_selection[selected] = current
        current = current_by_selection[selected]
        before = {preparation["images"][ref]["row_key"]: (preparation["images"][ref], ref) for ref in binding["rows"]}
        deleted = sorted(before.keys() - current.keys())
        updated = sorted(key for key, (_, digest) in current.items() if key not in before or before[key][1] != digest)
        affected_before = sorted(set(deleted) | set(updated).intersection(before))
        rollup_projects = [_rollup_project_id(image["values"])
                           for collection in (before, current) for image, _ in collection.values()]
        changes[binding["scope_hash"]] = {
            "before_rows": [before[key][0] for key in affected_before],
            "upserts": [current[key][0] for key in updated], "deletes": deleted,
            "source_totals_before": _source_image_totals(value[0] for value in before.values()),
            "source_totals_after": _source_image_totals(value[0] for value in current.values()),
            # Include all leaves of changed source records, even a sibling
            # whose display image is unchanged. Its output revision can move.
            # Older images lacking this identity use the full scoped reader;
            # missing identity must never be mistaken for the empty bucket.
            "rollup_project_ids": (sorted({project.strip() for project in rollup_projects})
                                   if all(isinstance(project, str) for project in rollup_projects) else None),
        }
    return freeze_flow_value(changes)


def _source_image_totals(images):
    """Summarize complete affected records, including their unchanged leaves.

    The full FLOW footer domain function supplies money rounding and per-source
    record deduplication. Never derive raw-flow totals from changed leaves alone.
    """
    from .postgres_read_models import _flow_footer_totals

    rows = [image["values"] for image in images]
    records = set()
    for row in rows:
        if not row.get("source_key") or not row.get("record_key") or row.get("is_leaf") is not True:
            raise ReadModelUnavailable("source FLOW aggregate image identity is invalid")
        records.add((row["source_key"], row["record_key"]))
    return {"row_count": len(rows), "flow_count": len(records), "values": _flow_footer_totals(rows)}
