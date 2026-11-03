"""Replay the actual published API membership, including previously retained rows."""

import hashlib

from .api_source_staging import digest, encoded

RETAINED_MAPPING = "__api_retained_mapping"
RETAINED_HASH = "__api_retained_hash"


async def member_digest(cur, revision):
    sha, count, last = hashlib.sha256(), 0, ""
    while True:
        await cur.execute(
            "select source_key,record_key,origin_run_id::text,mapped_key,source_id,mapped_hash "
            "from business_api_source_set_members where candidate_revision=%s and record_key>%s "
            "order by record_key limit 500",
            (revision, last),
        )
        rows = await cur.fetchall()
        if not rows:
            return {"count": count, "hash": sha.hexdigest()}
        for row in rows:
            sha.update(encoded(dict(row)))
        count += len(rows)
        last = rows[-1]["record_key"]


async def seal_members(cur, *, revision, run_id):
    await cur.execute(
        "insert into business_api_source_set_members "
        "select %s,'local',m.values->>'source_key',d.record_key,m.run_id,m.record_key,m.source_id,m.content_hash "
        "from business_api_identity_decisions d join business_api_mapped_rows m on m.run_id=%s and m.record_key=d.mapped_key "
        "where d.candidate_revision=%s",
        (revision, run_id, revision),
    )
    await cur.execute(
        "insert into business_api_source_set_members "
        "select distinct %s,'local',o.source_key,l.record_key,m.run_id,m.record_key,m.source_id,m.content_hash "
        "from business_api_leaf_candidates l join business_api_flow_ownership o "
        "on o.source_key=l.source_key and o.record_key=l.record_key and o.active "
        "join business_api_mapped_rows m on m.run_id=o.origin_run_id and m.record_key=o.mapped_key "
        "where l.output_revision=%s and not exists(select 1 from business_api_source_set_members s "
        "where s.candidate_revision=%s and s.record_key=l.record_key)",
        (revision, revision, revision),
    )
    await cur.execute(
        "insert into business_api_source_set_members(candidate_revision,org_id,source_key,record_key) "
        "select distinct %s,'local',l.source_key,l.record_key from business_api_leaf_candidates l "
        "join source_transactions s on s.org_id=l.org_id and s.source_key=l.source_key and s.record_key=l.record_key "
        "left join business_api_flow_ownership o on o.org_id=s.org_id and o.source_key=s.source_key and o.record_key=s.record_key "
        "where l.output_revision=%s and (o.record_key is not null or s.raw_json ? '__api_provider_identity') "
        "and not exists(select 1 from business_api_source_set_members m where m.candidate_revision=%s "
        "and m.record_key=l.record_key)",
        (revision, revision, revision),
    )
    return await member_digest(cur, revision)


async def composed_search(pool, *, source_id, revision, proof, definition):
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            if await member_digest(cur, revision) != proof:
                raise ValueError("api_compensation_source_set_changed")
            await cur.execute(
                "select exists(select 1 from business_api_source_set_members where candidate_revision=%s and origin_run_id is null) as unresolved",
                (revision,),
            )
            if (await cur.fetchone())["unresolved"]:
                raise ValueError("api_compensation_source_set_unresolved")
            await cur.execute(
                "select count(*) as n from business_api_source_set_members "
                "where candidate_revision=%s and source_id=%s",
                (revision, source_id),
            )
            count = (await cur.fetchone())["n"]

    async def search(_url, *, params, body):
        last = params.get("page_token", "")
        items, size, next_key = [], 0, last
        async with pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "select s.record_key,s.origin_run_id::text,s.mapped_key,s.mapped_hash,m.byte_count "
                    "from business_api_source_set_members s left join business_api_mapped_rows m "
                    "on m.run_id=s.origin_run_id and m.record_key=s.mapped_key where candidate_revision=%s "
                    "and s.source_id=%s and s.record_key>%s order by s.record_key limit 500",
                    (revision, source_id, last),
                )
                members, body_size = [], 0
                for row in await cur.fetchall():
                    if row["byte_count"] is None or row["byte_count"] > 1024 * 1024:
                        raise ValueError("api_compensation_member_missing_or_changed")
                    if body_size + row["byte_count"] > 8 * 1024 * 1024:
                        break
                    members.append(row)
                    body_size += row["byte_count"]
                runs = list({row["origin_run_id"] for row in members})
                await cur.execute(
                    "select coalesce(sum(octet_length(definition::text)+octet_length(manifest::text)),0) as bytes from business_api_capture_runs where run_id=any(%s::uuid[])",
                    (runs,),
                )
                if (await cur.fetchone())["bytes"] > 8 * 1024 * 1024:
                    raise ValueError("api_compensation_header_byte_bound")
                await cur.execute(
                    "select run_id::text,definition,manifest,state from business_api_capture_runs where run_id=any(%s::uuid[])",
                    (runs,),
                )
                headers = {row["run_id"]: row for row in await cur.fetchall()}
                await cur.execute(
                    "select m.run_id::text,m.record_key,m.values,m.content_hash,m.page_no,m.source_id "
                    "from business_api_mapped_rows m join unnest(%s::uuid[],%s::text[]) k(run_id,record_key) "
                    "using(run_id,record_key)",
                    (
                        [(row["origin_run_id"]) for row in members],
                        [row["mapped_key"] for row in members],
                    ),
                )
                mapped_rows = {
                    (row["run_id"], row["record_key"]): row for row in await cur.fetchall()
                }
                cached = None
                for member in members:
                    mapped = mapped_rows.get((member["origin_run_id"], member["mapped_key"]))
                    header = headers.get(member["origin_run_id"])
                    if (
                        not mapped
                        or not header
                        or header["state"] != "source_committed"
                        or mapped["source_id"] != source_id
                        or header["definition"] != definition
                        or digest(mapped["values"]) != member["mapped_hash"]
                        or mapped["content_hash"] != member["mapped_hash"]
                    ):
                        raise ValueError("api_compensation_member_missing_or_changed")
                    page_key = (member["origin_run_id"], source_id, mapped["page_no"])
                    if cached is None or cached[0] != page_key:
                        await cur.execute(
                            "select request_cursor,envelope,content_hash from business_api_capture_pages "
                            "where run_id=%s and source_id=%s and page_no=%s",
                            page_key,
                        )
                        page = await cur.fetchone()
                        if (
                            not page
                            or digest(
                                {"cursor": page["request_cursor"], "envelope": page["envelope"]}
                            )
                            != page["content_hash"]
                        ):
                            raise ValueError("api_compensation_retained_page_changed")
                        raw = page["envelope"].get("data", {}).get("items", [])
                        receipts = header["manifest"].get(source_id, {}).get("pages", [])
                        page_hash = hashlib.sha256()
                        for record in raw:
                            page_hash.update(
                                encoded([record["record_id"], digest(record["fields"])])
                            )
                        if (
                            not 0 < mapped["page_no"] <= len(receipts)
                            or page_hash.hexdigest()
                            != receipts[mapped["page_no"] - 1]["content_hash"]
                        ):
                            raise ValueError("api_compensation_retained_page_changed")
                        cached = page_key, {record["record_id"]: record for record in raw}
                    provider_id = mapped["values"]["raw_json"]["__api_provider_identity"][-1]
                    record = cached[1].get(provider_id)
                    if record is None:
                        raise ValueError("api_compensation_member_missing_or_changed")
                    retained = {"record_id": provider_id, "fields": {
                        RETAINED_MAPPING: mapped["values"],
                        RETAINED_HASH: mapped["content_hash"],
                    }}
                    length = len(encoded(retained))
                    if length > 1024 * 1024:
                        raise ValueError("api_compensation_record_byte_bound")
                    if size + length > 8 * 1024 * 1024:
                        break
                    size += length
                    items.append(retained)
                    next_key = member["record_key"]
                await cur.execute(
                    "select exists(select 1 from business_api_source_set_members where candidate_revision=%s "
                    "and source_id=%s and record_key>%s) as more",
                    (revision, source_id, next_key),
                )
                more = (await cur.fetchone())["more"]
        return {
            "code": 0,
            "data": {"total": count, "has_more": more, "page_token": next_key, "items": items},
        }

    return search
