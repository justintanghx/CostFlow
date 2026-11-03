"""Map retained API pages without assembling a whole-source request in memory.

Rows remain unpublished; only complete traversal produces a mapped manifest.
The existing source refresh fence owns each small transaction. A newer mapping
attempt supersedes an interrupted one without cancelling that capture's lease.
"""

import hashlib
import json
import uuid

from psycopg.types.json import Json, Jsonb

from costflow.integrations.lark_api_capture import CaptureError, capture_table_async
from costflow.integrations.source_ingestion import build_record_key
from costflow.services.source_delta import normalized_source_row

from .api_source_set_replay import RETAINED_HASH, RETAINED_MAPPING
from .api_source_staging import MAX_RUN_BYTES, _receipt, _targets, digest, encoded
from .lark_payment_mapper import _text
from .lark_source_identity import CONFLICT, coalesce_lark_parents, request_number

PAGE_ROWS = 500
ROW_BYTES = 1024 * 1024
PAGE_BYTES = 8 * 1024 * 1024
MAX_VERSIONS_PER_NUMBER = 32


async def _speed_parent_projects(stage, row, lease, require_attempt):
    """Index only direct project cells from verified pages of this Speed 1 run."""
    receipts = row["manifest"]["speed_1"].get("pages")
    if (not isinstance(receipts, list) or not 1 <= len(receipts) <= 10000
            or any(not isinstance(page, dict) or type(page.get("page")) is not int
                   or page["page"] != number for number, page in enumerate(receipts, 1))):
        raise CaptureError("api_speed_parent_pages_invalid")
    pages = len(receipts)
    projects = {}
    for number in range(1, pages + 1):
        async with stage.pool.connection() as conn:
            async with conn.cursor() as cur:
                await require_attempt(cur)
                await cur.execute(
                    "select request_cursor,envelope,content_hash from business_api_capture_pages "
                    "where run_id=%s and source_id='speed_1' and page_no=%s",
                    (lease.run_id, number),
                )
                page = await cur.fetchone()
        if (not page or page["content_hash"] != digest({
                "cursor": page["request_cursor"], "envelope": page["envelope"]})):
            raise CaptureError("api_capture_page_missing_or_changed")
        records = ((page["envelope"].get("data") or {}).get("items") or [])
        for record in records:
            if not isinstance(record, dict) or not isinstance(record.get("fields"), dict):
                raise CaptureError("api_speed_parent_record_invalid")
            fields = record["fields"]
            project = next((fields[name] for name in (
                "Project", "Project (Street #+Street Name Only)")
                if _text(fields.get(name))), None)
            if project is None:
                continue
            identity = record.get("record_id")
            if (not isinstance(identity, str) or not identity
                    or identity in projects and projects[identity] != project):
                raise CaptureError("api_speed_parent_identity_conflict")
            projects[identity] = project
    return projects


def _inherit_speed_parent_project(record, projects):
    """Use one captured parent name, then leave matching to shared FLOW logic."""
    fields = record["fields"]
    if _text(fields.get("Project")) or _text(fields.get("Project (Street #+Street Name Only)")):
        return record
    parent = (fields.get("__api_source_evidence") or {}).get("parent_items") or {}
    refs = parent.get("reference_ids")
    if (not isinstance(refs, list) or len(refs) != 1
            or parent.get("reference_count") != 1
            or parent.get("references_hash") != hashlib.sha256(
                json.dumps(refs, separators=(",", ":")).encode("utf-8")).hexdigest()
            or refs[0] not in projects):
        return record
    return {**record, "fields": {**fields, "Project": projects[refs[0]],
                                   "__api_parent_project_ref": refs[0]}}


def _blank_speed(fields):
    """Only an empty/status-only provider row can be excluded from FLOW."""
    parent = (fields.get("__api_source_evidence") or {}).get("parent_items") or {}
    if parent.get("kind") not in (None, "null", "empty_object", "empty_list"):
        return False  # A linked parent with no number is not a blank template.
    ignored = {"Request No.", "Status", "Submitted at", "Completed at",
               "__api_source_evidence"}
    return not any(value not in (None, "", [], 0) for name, value in fields.items()
                   if name not in ignored)


def _speed_version_entry(rows):
    """One business parent, retaining all real provider versions in bounded form."""
    if len(rows) > 1 and not request_number(rows[0].get("request_no")):
        # The shared content fingerprint has no source request authority to
        # merge distinct provider records. Never discard a collision.
        raise CaptureError("api_mapping_fingerprint_collision")
    providers = sum(len((row.get("raw_json") or {}).get("__lark_source_versions") or [row])
                    for row in rows)
    if providers > MAX_VERSIONS_PER_NUMBER:
        raise CaptureError("api_mapping_source_version_bound")
    selected, = coalesce_lark_parents(rows)
    raw = selected["raw_json"]
    if isinstance(raw, str):
        import json

        raw = json.loads(raw)
    if raw.get(CONFLICT):
        raise CaptureError("api_mapping_ambiguous_source_version")
    identity = raw.get("__api_provider_identity")
    origin = raw.get("__api_origin")
    if (not isinstance(identity, list) or len(identity) != 5
            or not isinstance(origin, list) or len(origin) != 2):
        raise CaptureError("api_mapping_provider_origin_missing")
    selected["raw_json"] = raw
    blob = encoded(selected)
    if len(blob) > ROW_BYTES:
        raise CaptureError("api_mapping_row_byte_limit")
    return (selected["record_key"], digest(identity), digest(selected), selected,
            len(blob), origin[0], origin[1])


def _mapped_business_number(value, source_key, *, retained=False):
    """Keep blank Speed request numbers blank; validate their shared key."""
    raw_number = str(value.get("request_no") or "").strip()
    number = request_number(raw_number)
    if (len(raw_number.encode("utf-8")) > 256
            or value.get("source_key") != source_key):
        raise CaptureError("api_mapping_invalid_business_identity")
    if number:
        key = value.get("record_key")
        if (key != f"{source_key}:request:{number}"
                and not (retained and source_key == "speed_lark"
                         and isinstance(key, str)
                         and key.startswith("speed_lark:fingerprint:"))):
            raise CaptureError("api_mapping_invalid_business_identity")
        return number
    if (source_key != "speed_lark"
            or value.get("record_key") != build_record_key(value)
            or not value["record_key"].startswith("speed_lark:fingerprint:")):
        raise CaptureError("api_mapping_invalid_business_identity")
    return None


async def mapped_page(cur, run_id, last):
    """Choose bodies only after bounding their retained byte sizes in SQL."""
    await cur.execute(
        "with keys as (select record_key,byte_count from business_api_mapped_rows "
        "where run_id=%s and record_key>%s order by record_key limit %s), "
        "bounded as (select record_key,sum(byte_count) over(order by record_key) as size from keys) "
        "select item.record_key,item.values,item.content_hash,item.byte_count "
        "from bounded join business_api_mapped_rows item using(record_key) "
        "where item.run_id=%s and bounded.size<=%s order by record_key",
        (run_id, last, PAGE_ROWS, run_id, PAGE_BYTES),
    )
    rows = await cur.fetchall()
    for row in rows:
        blob = encoded(row["values"])
        if (
            len(blob) != row["byte_count"]
            or hashlib.sha256(blob).hexdigest() != row["content_hash"]
        ):
            raise CaptureError("api_mapped_row_changed")
    return rows


async def verify_mapped(cur, run_id, manifest):
    """Re-read bounded bodies, binding a sealed manifest to its complete content."""
    sha, count, size, last = hashlib.sha256(), 0, 0, ""
    while rows := await mapped_page(cur, run_id, last):
        for row in rows:
            sha.update(encoded([row["record_key"], row["content_hash"]]))
            count += 1
            size += row["byte_count"]
        last = rows[-1]["record_key"]
    if (count, size, sha.hexdigest()) != (
        manifest["count"],
        manifest["bytes"],
        manifest["content_hash"],
    ):
        raise CaptureError("api_mapped_manifest_changed")


async def prepare_pages(stage, run, *, mapper, mapper_version, user, session_id, progress=None):
    attempt = str(uuid.uuid4())
    async with stage.pool.connection() as conn:
        async with conn.cursor() as cur:
            row, lease = await stage._load(cur, run, user=user, session_id=session_id, active=True)
            if row["state"] != "captured" or row["definition"]["mapper_version"] != mapper_version:
                raise CaptureError("api_capture_incomplete_or_mapper_changed")
            replay = row.get("replay_origin") or {}
            retained_replay = (replay.get("kind") == "retained_source_compensation"
                               and replay.get("source_set") is not None)
            targets = _targets(lease.source_key)
            if isinstance(mapper, dict):
                if set(mapper) != set(targets) or any(not callable(item) for item in mapper.values()):
                    raise CaptureError("api_mapper_source_set_incomplete")
                mappers = mapper
            elif callable(mapper):
                mappers = {source_id: mapper for source_id in targets}
            else:
                raise CaptureError("api_mapper_invalid")
            previous = row["normalized_manifest"]
            if previous and previous.get("state") == "mapped":
                await verify_mapped(cur, lease.run_id, previous)
                return previous
            await cur.execute(
                "delete from business_api_mapped_rows where run_id=%s", (lease.run_id,)
            )
            await cur.execute(
                "update business_api_capture_runs set normalized_manifest=%s where run_id=%s",
                (Jsonb({"state": "mapping", "attempt": attempt}), lease.run_id),
            )

    async def require_attempt(cur):
        current, _ = await stage._load(cur, run, user=user, session_id=session_id, active=True)
        if current["normalized_manifest"] != {"state": "mapping", "attempt": attempt}:
            raise CaptureError("api_mapping_superseded")

    parent_projects = (await _speed_parent_projects(stage, row, lease, require_attempt)
                       if lease.source_key == "speed_lark" and not retained_replay else {})

    total_bytes = 0
    max_page_rows = max_page_bytes = 0
    skipped_count = 0
    skipped_hash = hashlib.sha256()
    for source_id, target in _targets(lease.source_key).items():
        page_no = 0

        async def replay(url, *, params, body, source_id=source_id):
            nonlocal page_no
            page_no += 1
            if progress is not None:
                await progress()
            async with stage.pool.connection() as conn:
                async with conn.cursor() as cur:
                    await require_attempt(cur)
                    await cur.execute(
                        "select request_cursor,envelope,content_hash from business_api_capture_pages "
                        "where run_id=%s and source_id=%s and page_no=%s",
                        (lease.run_id, source_id, page_no),
                    )
                    page = await cur.fetchone()
            if (
                page is None
                or page["request_cursor"] != params.get("page_token")
                or page["content_hash"]
                != digest({"cursor": page["request_cursor"], "envelope": page["envelope"]})
            ):
                raise CaptureError("api_capture_page_missing_or_changed")
            return page["envelope"]

        async def normalize(number, cursor, envelope, receipt, target=target, source_id=source_id):
            nonlocal total_bytes, max_page_rows, max_page_bytes, skipped_count
            values = {}
            numbers = set()
            size = 0
            for record in envelope["data"]["items"]:
                if source_id == "speed_1" and parent_projects:
                    record = _inherit_speed_parent_project(record, parent_projects)
                identity = target.record_identity(record["record_id"])
                if (lease.source_key == "speed_lark"
                        and _blank_speed(record["fields"])
                        and record["fields"].get("Request No.") in (None, "", [], 0)):
                    skipped_hash.update(encoded([identity, digest(record["fields"])]))
                    skipped_count += 1
                    continue
                retained = record["fields"].get(RETAINED_MAPPING)
                if retained is not None:
                    if (not retained_replay or set(record["fields"]) != {
                            RETAINED_MAPPING, RETAINED_HASH}
                            or not isinstance(retained, dict)
                            or digest(retained) != record["fields"][RETAINED_HASH]):
                        raise CaptureError("api_retained_mapping_unverified")
                    value = normalized_source_row(retained)
                    if value != retained:
                        raise CaptureError("api_retained_mapping_changed")
                else:
                    if retained_replay:
                        raise CaptureError("api_retained_mapping_missing")
                    value = normalized_source_row(mappers[source_id](lease.source_key, record))
                business_number = _mapped_business_number(
                    value, lease.source_key, retained=retained is not None)
                raw = value.get("raw_json")
                if not isinstance(raw, dict):
                    raise CaptureError("api_mapping_invalid_raw_values")
                if retained is not None:
                    if (raw.get("__api_provider_identity") != list(identity)
                            or raw.get("__api_mapper_version") != mapper_version):
                        raise CaptureError("api_retained_provider_mismatch")
                else:
                    value["raw_json"] = raw | {
                        "__api_provider_identity": list(identity),
                        "__api_mapper_version": mapper_version,
                        "__api_origin": [source_id, number],
                    }
                blob = encoded(value)
                if len(blob) > ROW_BYTES:
                    raise CaptureError("api_mapping_row_byte_limit")
                provider = digest(identity)
                if any(len(part.encode("utf-8")) > 512 for part in identity):
                    raise CaptureError("api_mapping_provider_identity_bound")
                entry = (value["record_key"], provider, digest(value), value,
                         len(blob), source_id, number)
                if provider in values and values[provider] != entry:
                    raise CaptureError("api_mapping_provider_changed")
                if provider not in values:
                    if (business_number in numbers
                            and lease.source_key != "speed_lark"):
                        raise CaptureError("api_mapping_duplicate_business_identity")
                    if business_number is not None:
                        numbers.add(business_number)
                    size += len(blob)
                    if len(values) >= PAGE_ROWS or size > PAGE_BYTES:
                        raise CaptureError("api_mapping_page_or_run_bound")
                values[provider] = entry
            total_bytes += size
            if len(values) > PAGE_ROWS or size > PAGE_BYTES or total_bytes > MAX_RUN_BYTES:
                raise CaptureError("api_mapping_page_or_run_bound")
            max_page_rows = max(max_page_rows, len(values))
            max_page_bytes = max(max_page_bytes, size)
            async with stage.pool.connection() as conn:
                async with conn.cursor() as cur:
                    await require_attempt(cur)
                    from .api_storage_admission import admit_storage

                    await admit_storage(cur, kind="capture", owner_id=str(lease.run_id))
                    keys = [entry[0] for entry in values.values()]
                    await cur.execute(
                        "select record_key,provider_key,content_hash,values from business_api_mapped_rows "
                        "where run_id=%s and (record_key=any(%s::text[]) or provider_key=any(%s::text[]))",
                        (lease.run_id, keys, list(values)),
                    )
                    prior = {item["record_key"]: item for item in await cur.fetchall()}
                    if lease.source_key == "speed_lark":
                        groups = {}
                        for entry in values.values():
                            groups.setdefault(entry[0], []).append(entry)
                        selected, replace_keys = [], []
                        for key, entries in groups.items():
                            existing = prior.get(key)
                            if existing is None and len(entries) == 1:
                                selected.append(entries[0])
                                continue
                            members = ([existing["values"]] if existing else []) + [
                                entry[3] for entry in entries]
                            chosen = _speed_version_entry(members)
                            if existing is not None:
                                replace_keys.append(key)
                            selected.append(chosen)
                        if replace_keys:
                            await cur.execute(
                                "delete from business_api_mapped_rows where run_id=%s "
                                "and record_key=any(%s::text[])", (lease.run_id, replace_keys),
                            )
                    else:
                        selected = list(values.values())
                        for key, provider, sha, _value, _count, _source, _page in selected:
                            if key in prior and (
                                prior[key]["provider_key"], prior[key]["content_hash"]
                            ) != (provider, sha):
                                raise CaptureError("api_mapping_duplicate_business_identity")
                    try:
                        await cur.executemany(
                            "insert into business_api_mapped_rows(run_id,org_id,record_key,provider_key,"
                            "source_id,page_no,content_hash,values,byte_count,business_number) values(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                            "on conflict(run_id,record_key) do nothing",
                            [
                                (
                                    lease.run_id,
                                    user.org_id,
                                    key,
                                    provider,
                                    origin_source,
                                    origin_page,
                                    sha,
                                    Json(value),
                                    count,
                                    request_number(value["request_no"]) or None,
                                )
                                for key, provider, sha, value, count, origin_source, origin_page
                                in selected
                            ],
                        )
                    except Exception as exc:
                        from psycopg.errors import UniqueViolation

                        if isinstance(exc, UniqueViolation):
                            raise CaptureError("api_mapping_duplicate_provider_identity") from None
                        raise

        replayed = await capture_table_async(target, replay, normalize)
        if _receipt(replayed) != {
            k: v
            for k, v in row["manifest"][source_id].items()
            if k not in {"started_at", "finished_at"}
        }:
            raise CaptureError("api_capture_manifest_changed")
    # Only small identity/hash pages are held here. Row bodies remain in PG.
    count = byte_count = mapped_providers = missing_amount_count = 0
    sha = hashlib.sha256()
    last = ""
    async with stage.pool.connection() as conn:
        async with conn.cursor() as cur:
            await require_attempt(cur)
            while True:
                await cur.execute(
                    "select record_key,content_hash,byte_count,values from business_api_mapped_rows "
                    "where run_id=%s and record_key>%s order by record_key limit %s",
                    (lease.run_id, last, PAGE_ROWS),
                )
                chunk = await cur.fetchall()
                if not chunk:
                    break
                for item in chunk:
                    sha.update(encoded([item["record_key"], item["content_hash"]]))
                    count += 1
                    byte_count += item["byte_count"]
                    raw = item["values"].get("raw_json") or {}
                    if (lease.source_key == "speed_lark"
                            and item["values"].get("amount") in (None, "")):
                        missing_amount_count += 1
                    versions = raw.get("__lark_source_versions")
                    version_count = len(versions) if isinstance(versions, list) else 1
                    if not 1 <= version_count <= MAX_VERSIONS_PER_NUMBER:
                        raise CaptureError("api_mapping_source_version_bound")
                    mapped_providers += 1 if retained_replay else version_count
                last = chunk[-1]["record_key"]
            expected = sum(part["unique_count"] for part in row["manifest"].values())
            if mapped_providers + skipped_count != expected or byte_count > MAX_RUN_BYTES:
                raise CaptureError("api_mapped_count_mismatch")
            manifest = {
                "state": "mapped",
                "schema": "api.normalized-pages.v1",
                "count": count,
                "provider_count": mapped_providers,
                "skipped_empty_count": skipped_count,
                "skipped_empty_hash": skipped_hash.hexdigest(),
                "missing_amount_count": missing_amount_count,
                "bytes": byte_count,
                "content_hash": sha.hexdigest(),
                "mapper_version": mapper_version,
                "max_page_rows": max_page_rows,
                "max_page_bytes": max_page_bytes,
                "capture_hash": digest(
                    {"definition": row["definition"], "manifest": row["manifest"]}
                ),
                "replay_origin": row.get("replay_origin"),
            }
            await cur.execute(
                "update business_api_capture_runs set normalized_manifest=%s where run_id=%s",
                (Jsonb(manifest), lease.run_id),
            )
            return manifest
