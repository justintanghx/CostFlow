"""Operation-bound old FLOW images for asynchronous source publication.

Preparation belongs to the source import transaction, before source writes. It
does not authorize a write or admit a later patch: the publisher must recheck the
saved roots and account for every intervening input transition before using it.
"""

import gzip
import hashlib
import json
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
        changes[binding["scope_hash"]] = {
            "before_rows": [before[key][0] for key in affected_before],
            "upserts": [current[key][0] for key in updated], "deletes": deleted,
        }
    return freeze_flow_value(changes)
