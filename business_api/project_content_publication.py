"""Persist current project hash baselines inside the existing publication transaction."""

from psycopg.types.json import Jsonb

from costflow.services.project_bucket_hash import verify_project_bucket_manifest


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
    await cur.execute("insert into business_project_content_heads"
        "(org_id,project_id,publication_revision,transfer_content_hash,manifest) values(%s,%s,%s,%s,%s) "
        "on conflict(org_id,project_id) do update set publication_revision=excluded.publication_revision,"
        "transfer_content_hash=excluded.transfer_content_hash,manifest=excluded.manifest "
        "where (business_project_content_heads.publication_revision,business_project_content_heads.transfer_content_hash,"
        "business_project_content_heads.manifest) is distinct from "
        "(excluded.publication_revision,excluded.transfer_content_hash,excluded.manifest)",
        (org_id, project_id, revision, digest, Jsonb(index.manifest())))
    await cur.execute("insert into business_project_content_nodes(org_id,project_id,node_key,bucket_id,node_hash) "
        "select %s,%s,node_key,bucket_id,node_hash from jsonb_to_recordset(%s::jsonb) "
        "as input(node_key text,bucket_id smallint,node_hash text) "
        "on conflict(org_id,project_id,node_key) do update set bucket_id=excluded.bucket_id,node_hash=excluded.node_hash "
        "where business_project_content_nodes.node_hash is distinct from excluded.node_hash "
        "or business_project_content_nodes.bucket_id is distinct from excluded.bucket_id",
        (org_id, project_id, Jsonb(rows)))
    await cur.execute("delete from business_project_content_nodes where org_id=%s and project_id=%s "
                      "and not(node_key=any(%s::text[]))", (org_id, project_id, [row["node_key"] for row in rows]))
