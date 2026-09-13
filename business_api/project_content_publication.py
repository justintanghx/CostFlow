"""Persist current project hash baselines inside the existing publication transaction."""

from dataclasses import dataclass, field

from psycopg.types.json import Jsonb

from costflow.services.flow_row_store import FlowValueDict, freeze_flow_value
from costflow.services.project_bucket_hash import (
    PROJECT_EDIT_METADATA_KEYS,
    project_edit_metadata,
    verify_project_bucket_manifest,
)


@dataclass(frozen=True)
class PreparedProjectContentPatch:
    org_id: str
    project_id: str
    base_publication_revision: int
    base_delta_sequence: int
    changes: FlowValueDict = field(repr=False)
    hash_rows_read: int
    rows_read: int
    sql_statement_count: int
    edit_metadata: FlowValueDict | None


async def prepare_project_content_patch(cur, *, org_id, project_id, expected_root, before_nodes, upserts=(), deletes=()):
    """Lock the scoped baseline and read only buckets needed by a server patch.

    The caller owns authorization, publication locks and the transaction. This
    does not persist or claim an edit: its target must accompany the financial
    writes/outbox and later be atomically stored under the same baseline lock.
    Before-images come from the server's locked financial inputs, never from a
    client's claimed old values. Missing images assert that nodes are new.
    """
    from costflow.services.flow_bucket_hash import bucket_id
    from costflow.services.project_bucket_hash import prepare_project_bucket_patch

    upserts, deletes, before_nodes = list(upserts), list(deletes), list(before_nodes)
    touched = sorted({bucket_id(row["row_key"]) for row in upserts} | {bucket_id(key) for key in deletes})
    await cur.execute("select publication_revision,delta_sequence,manifest,edit_metadata from business_project_content_heads "
                      "where org_id=%s and project_id=%s for update", (org_id, project_id))
    head = await cur.fetchone()
    if head is None or head["manifest"].get("root") != expected_root:
        raise ValueError("project content baseline has changed or is unavailable")
    buckets = {number: {} for number in touched}
    if touched:
        await cur.execute("select node_key,bucket_id,node_hash from business_project_content_nodes "
                          "where org_id=%s and project_id=%s and bucket_id=any(%s::smallint[]) "
                          "order by bucket_id,node_key", (org_id, project_id, touched))
        for row in await cur.fetchall():
            number, key = row["bucket_id"], row["node_key"]
            if number not in buckets or key in buckets[number]:
                raise ValueError("project content index contains an invalid node identity")
            buckets[number][key] = row["node_hash"]
    patch = prepare_project_bucket_patch(head["manifest"], org_id=org_id, project_id=project_id,
                                         buckets=buckets, before_nodes=before_nodes, upserts=upserts, deletes=deletes)
    metadata = head["edit_metadata"]
    if metadata is not None:
        if (not isinstance(metadata, dict) or set(metadata) - PROJECT_EDIT_METADATA_KEYS
                or any(not isinstance(row, dict) or row.get("row_key") != key for key, row in metadata.items())):
            raise ValueError("project edit metadata baseline is malformed")
        if any(row["row_key"] in PROJECT_EDIT_METADATA_KEYS and metadata.get(row["row_key"]) != row
               for row in before_nodes):
            raise ValueError("project edit metadata differs from the verified before-image")
        metadata = dict(metadata)
        for row in upserts:
            if row["row_key"] in PROJECT_EDIT_METADATA_KEYS:
                metadata[row["row_key"]] = row
        for key in deletes:
            metadata.pop(key, None)
    count = sum(map(len, buckets.values()))
    return PreparedProjectContentPatch(org_id, project_id, head["publication_revision"], head["delta_sequence"],
                                       freeze_flow_value(patch), count, count + 1, 2 if touched else 1,
                                       freeze_flow_value(metadata))


async def persist_project_content_patch(cur, prepared, *, operation_id):
    """CAS a prepared target inside the caller's financial/outbox transaction."""
    if not isinstance(prepared, PreparedProjectContentPatch) or not isinstance(operation_id, str) or not operation_id.strip():
        raise ValueError("project content commit requires a prepared patch and operation")
    changes = prepared.changes
    upserts, deletes = changes["upserted_hashes"], changes["deleted_node_keys"]
    target = changes["target_manifest"]
    sequence = prepared.base_delta_sequence
    scope = (prepared.org_id, prepared.project_id, prepared.base_publication_revision, sequence, changes["base_root"])
    rows_written = 0
    if upserts or deletes:
        await cur.execute("update business_project_content_heads set manifest=%s,delta_sequence=delta_sequence+1,last_operation_id=%s,edit_metadata=%s "
            "where org_id=%s and project_id=%s and publication_revision=%s and delta_sequence=%s and manifest->>'root'=%s "
            "returning delta_sequence", (Jsonb(target), operation_id,
                Jsonb(prepared.edit_metadata) if prepared.edit_metadata is not None else None, *scope))
        updated = await cur.fetchone()
        if updated is None:
            raise ValueError("project content commit lost its baseline")
        sequence = updated["delta_sequence"]
        rows_written = 1
        if upserts:
            await cur.execute("insert into business_project_content_nodes(org_id,project_id,node_key,bucket_id,node_hash) "
                "select %s,%s,node_key,bucket_id,node_hash from jsonb_to_recordset(%s::jsonb) "
                "as input(node_key text,bucket_id smallint,node_hash text) "
                "on conflict(org_id,project_id,node_key) do update set bucket_id=excluded.bucket_id,node_hash=excluded.node_hash "
                "where business_project_content_nodes.node_hash is distinct from excluded.node_hash "
                "or business_project_content_nodes.bucket_id is distinct from excluded.bucket_id",
                (prepared.org_id, prepared.project_id, Jsonb(upserts)))
            rows_written += cur.rowcount
        if deletes:
            await cur.execute("delete from business_project_content_nodes where org_id=%s and project_id=%s "
                              "and node_key=any(%s::text[])", (prepared.org_id, prepared.project_id, list(deletes)))
            if cur.rowcount != len(deletes):
                raise ValueError("project content deletion lost its baseline")
            rows_written += cur.rowcount
    else:
        await cur.execute("select 1 from business_project_content_heads where org_id=%s and project_id=%s "
            "and publication_revision=%s and delta_sequence=%s and manifest->>'root'=%s for update", scope)
        if await cur.fetchone() is None:
            raise ValueError("project content commit lost its baseline")
    return {"operation_id": operation_id, "base_publication_revision": prepared.base_publication_revision,
            "base_delta_sequence": prepared.base_delta_sequence, "target_delta_sequence": sequence,
            "base_root": changes["base_root"], "target_root": target["root"],
            "changed_bucket_hashes": changes["changed_bucket_hashes"], "node_count": target["row_count"],
            "rows_written": rows_written}


async def persist_project_content_index(cur, *, org_id, project_id, revision, facts, digest):
    if (facts.get("org_id") != org_id or facts.get("project_id") != project_id
            or facts.get("revision") != str(revision)):
        raise ValueError("project content index publication identity differs from its facts")
    if "bucket_manifest" not in facts:
        # A legacy publication cannot leave a newer-protocol hash baseline ready.
        await cur.execute("delete from business_project_content_heads where org_id=%s and project_id=%s",
                          (org_id, project_id))
        return
    index = verify_project_bucket_manifest(facts)
    rows = [{"node_key": key, "bucket_id": number, "node_hash": node_hash}
            for number in range(256) for key, node_hash in index.row_hashes(number).items()]
    metadata = project_edit_metadata(facts)
    await cur.execute("insert into business_project_content_heads"
        "(org_id,project_id,publication_revision,transfer_content_hash,manifest,edit_metadata) values(%s,%s,%s,%s,%s,%s) "
        "on conflict(org_id,project_id) do update set publication_revision=excluded.publication_revision,"
        "transfer_content_hash=excluded.transfer_content_hash,manifest=excluded.manifest,edit_metadata=excluded.edit_metadata,delta_sequence=0,last_operation_id=null "
        "where (business_project_content_heads.publication_revision,business_project_content_heads.transfer_content_hash,"
        "business_project_content_heads.manifest,business_project_content_heads.edit_metadata) is distinct from "
        "(excluded.publication_revision,excluded.transfer_content_hash,excluded.manifest,excluded.edit_metadata) "
        "or business_project_content_heads.delta_sequence<>0",
        (org_id, project_id, revision, digest, Jsonb(index.manifest()),
         Jsonb(metadata) if metadata is not None else None))
    await cur.execute("insert into business_project_content_nodes(org_id,project_id,node_key,bucket_id,node_hash) "
        "select %s,%s,node_key,bucket_id,node_hash from jsonb_to_recordset(%s::jsonb) "
        "as input(node_key text,bucket_id smallint,node_hash text) "
        "on conflict(org_id,project_id,node_key) do update set bucket_id=excluded.bucket_id,node_hash=excluded.node_hash "
        "where business_project_content_nodes.node_hash is distinct from excluded.node_hash "
        "or business_project_content_nodes.bucket_id is distinct from excluded.bucket_id",
        (org_id, project_id, Jsonb(rows)))
    await cur.execute("delete from business_project_content_nodes where org_id=%s and project_id=%s "
                      "and not(node_key=any(%s::text[]))", (org_id, project_id, [row["node_key"] for row in rows]))
