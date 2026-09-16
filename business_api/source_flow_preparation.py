"""Operation-bound old FLOW images for asynchronous source publication.

Preparation belongs to the source import transaction, before source writes. It
does not authorize a write or admit a later patch: the publisher must recheck the
saved roots and account for every intervening input transition before using it.
"""

import gzip
import hashlib
import json

from .postgres_read_models import PostgresReadModelProvider
from .project_analysis_outputs import _build_with_transaction_reader
from .runtime_snapshots import normalize_runtime_snapshot
from .scalar_flow_content import capture_flow_change_baselines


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
            def build(fetchall, selected=selected):
                provider = PostgresReadModelProvider("", org_id=user.org_id,
                    query_runner=fetchall, query_runner_trust_jsonb=True)
                native = provider.flow_source_patch_rows(project_ids=selected, source_records=records)
                return normalize_runtime_snapshot("flow", {"details": native})["rows"]

            rows = await _build_with_transaction_reader(cur, build)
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
