"""Complete compact source proof; raw bodies remain limited to the selected chunk.

Collection revisions alone are insufficient: retained/imported databases and
direct SQL can change a row without advancing that revision. PostgreSQL xmin
and the existing migration-085 input version bind every active row, including
unselected rows. Insert/delete/identity ambiguity changes the complete proof.
"""
import asyncio
import hashlib
import json

SCHEMA = "costflow.original-form-source-state.v1"


def _hash(rows):
    value = hashlib.sha256()
    for row in rows:
        value.update(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode())
        value.update(b"\n")
    return value.hexdigest()


def _state(rows, revision, selected):
    rows.sort(key=lambda row: row["record_key"])
    identities = [[r["record_key"], r["source_record_id"], r["request_no"]] for r in rows]
    versions = [[r["record_key"], r["source_xmin"], r["input_version"]] for r in rows]
    proof = {"schema": SCHEMA, "revision": revision, "row_count": len(rows),
             "identity_hash": _hash(identities), "input_hash": _hash(versions)}
    return proof, _hash(v for v in versions if v[0] not in selected)


async def read_source_state(cur, source_key, org_id, *, selected=()):
    """Caller uses a repeatable-read snapshot or the existing source write gate."""
    await cur.execute("select revision from business_revisions where entity_key=%s",
                      ("source_rows:" + source_key,))
    revision = await cur.fetchone()
    await cur.execute("select record_key,source_key,source_record_id,request_no,"
        "xmin::text as source_xmin,fingerprint_input_version::text as input_version "
        "from source_transactions where org_id=%s and source_key=%s "
        "and coalesce(is_deleted,0)=0 order by record_key", (org_id, source_key))
    rows = [dict(row) for row in await cur.fetchall()]
    proof, remainder = await asyncio.to_thread(_state, rows, int(revision["revision"]) if revision else 0, set(selected))
    return proof, rows, remainder


async def prepare_content_fingerprints(cur, source_key, org_id, identities):
    """Cold cache fallback happens once, outside the source write fence.

    The immutable receipt carries hashes, never complete raw rows. Admission
    validates the complete input proof before installing these cache entries.
    The ordinary content-root publisher then needs only compact inventories.
    """
    from .original_form_refresh import _read_sources
    from .source_import_changes import source_content_hash
    await cur.execute("select record_key,source_xmin from business_source_content_fingerprints "
        "where org_id=%s and source_key=%s and schema_version='source.content.v1'", (org_id, source_key))
    cached = {row["record_key"]: row["source_xmin"] for row in await cur.fetchall()}
    versions = {row["record_key"]: row["source_xmin"] for row in identities}
    missing = [key for key, version in versions.items() if cached.get(key) != version]
    prepared = []
    for offset in range(0, len(missing), 512):
        rows = await _read_sources(cur, source_key, org_id, missing[offset:offset + 512])
        hashes = await asyncio.to_thread(lambda rows=rows: [(r["record_key"], source_content_hash(r, source_key),
                                                  versions[r["record_key"]]) for r in rows])
        prepared.extend(hashes)
    return prepared


async def install_content_fingerprints(cur, source_key, org_id, prepared):
    # The caller has checked the complete source proof under the write fence.
    for offset in range(0, len(prepared), 512):
        batch = prepared[offset:offset + 512]
        await cur.execute("insert into business_source_content_fingerprints "
            "(org_id,source_key,record_key,schema_version,content_hash,source_xmin) "
            "select %s,%s,record_key,'source.content.v1',content_hash,source_xmin "
            "from unnest(%s::text[],%s::text[],%s::text[]) values(record_key,content_hash,source_xmin) "
            "on conflict(org_id,source_key,record_key) do update set "
            "content_hash=excluded.content_hash,source_xmin=excluded.source_xmin",
            (org_id, source_key, [r[0] for r in batch], [r[1] for r in batch], [r[2] for r in batch]))


def receipt_state(result):
    value = (result.get("authoritative_readback") or {}).get("original_form_refresh")
    if not isinstance(value, dict) or value.get("schema") != SCHEMA:
        raise ValueError("original_form_receipt_state_missing")
    return value


def progress_source_proof(progress):
    """Chain existing committed receipts, including nonincrementing audit-only runs."""
    scope = progress["scope"]
    expected = scope["source_proof"]
    for chunk in progress.get("chunks", []):
        state = receipt_state(chunk["result"])
        if (state["before"] != expected or state["run_id"] != chunk["run_id"]
                or state["record_keys"] != chunk["record_keys"]
                or state["after"]["identity_hash"] != expected["identity_hash"]
                or state["after"]["row_count"] != expected["row_count"]
                or state["after"]["revision"] != chunk["result"]["revision"]
                or state["after"]["revision"] != expected["revision"] + int(chunk["result"]["business_changed"])):
            raise ValueError("scheduled_original_form_receipt_chain_changed")
        expected = state["after"]
    return expected
