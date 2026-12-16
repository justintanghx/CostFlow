"""Bounded source comparison using the same normalization as source persistence."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from .source_identity import record_id_for_key


def source_content_hash(row, source_key):
    from .change_events import canonical_content_hash

    return canonical_content_hash({"schema": "source.content.v1",
                                   "values": source_business_values(row, source_key)})


def _matches_source_upload_hash(row, source_key, uploaded_hash):
    """Compare a client inventory without letting it erase server-only evidence."""
    if source_content_hash(row, source_key) == uploaded_hash:
        return True
    raw = _flow_raw_json_payload(row.get("raw_json"), row)
    if "_original_form" not in raw:
        return False
    client_raw = dict(raw)
    client_raw.pop("_original_form")
    return source_content_hash({**row, "raw_json": client_raw}, source_key) == uploaded_hash


async def compare_source_inventory(cur, body, *, org_id):
    from .change_events import canonical_content_hash
    from .models import SourceInventoryResponse
    from .repository import RevisionConflict

    entity_key = f"source_rows:{body.source_key}"
    await cur.execute("select revision from business_revisions where entity_key=%s", (entity_key,))
    current = await cur.fetchone()
    revision = int(current["revision"]) if current else 0
    if revision != body.base_revision:
        raise RevisionConflict(revision, entity_key=entity_key, expected_revision=body.base_revision)
    incoming = {item.record_key: item.content_hash for item in body.items}
    keys = sorted(incoming)
    # Complete imports need all active identities to find deletions. Partial
    # imports must retain absent records and only need the submitted identities.
    # Keep separate narrow reads instead of a repeated source/fingerprint join.
    partial = body.import_mode == "incremental"
    predicate = " and record_key=any(%s::text[])" if partial else ""
    params = (org_id, body.source_key, keys) if partial else (org_id, body.source_key)
    await cur.execute("""select record_key,xmin::text as source_xmin from source_transactions
        where org_id=%s and source_key=%s and coalesce(is_deleted,0)=0""" + predicate, params)
    current_rows = {row["record_key"]: row["source_xmin"] for row in await cur.fetchall()}
    await cur.execute("""select record_key,content_hash,source_xmin from business_source_content_fingerprints
        where org_id=%s and source_key=%s and schema_version='source.content.v1'""" + predicate, params)
    trusted = {row["record_key"]: row["content_hash"] for row in await cur.fetchall()
               if row["record_key"] in incoming
               and row["record_key"] in current_rows
               and row["source_xmin"] == current_rows[row["record_key"]]}
    matched = {key for key, content_hash in trusted.items() if content_hash == incoming[key]}
    # A missing/stale cache entry does not prove that a source changed. Legacy
    # databases may have no entries at all. Compare their stored business values
    # in this same read-only snapshot, without backfilling or requesting every
    # unchanged body from the desktop. Valid cached mismatches need no reread.
    uncached = [key for key in keys if key in current_rows and key not in trusted]
    for offset in range(0, len(uncached), 512):
        await cur.execute(f"select {', '.join(FLOW_TRANSACTION_COLUMNS)} "
            "from source_transactions where org_id=%s and source_key=%s "
            "and record_key=any(%s::text[]) and coalesce(is_deleted,0)=0",
            (org_id, body.source_key, uncached[offset:offset + 512]))
        matched.update(row["record_key"] for row in await cur.fetchall()
            if _matches_source_upload_hash(dict(row), body.source_key, incoming[row["record_key"]]))
    # A server-only evidence cache is intentionally absent from old 16-column
    # inventories. Only fetch mismatched keys carrying that cache, in bounded
    # batches; retain the complete authoritative hash for OCC and refresh.
    evidence_mismatches = [key for key in keys if key in trusted and key not in matched]
    for offset in range(0, len(evidence_mismatches), 512):
        await cur.execute(f"select {', '.join(FLOW_TRANSACTION_COLUMNS)} "
            "from source_transactions where org_id=%s and source_key=%s "
            "and record_key=any(%s::text[]) and coalesce(is_deleted,0)=0 "
            "and raw_json ? '_original_form'",
            (org_id, body.source_key, evidence_mismatches[offset:offset + 512]))
        matched.update(row["record_key"] for row in await cur.fetchall()
            if _matches_source_upload_hash(dict(row), body.source_key, incoming[row["record_key"]]))
    if body.source_key in {"speed_lark", "payment_lark"} and matched:
        # Even unchanged content must reconcile a legacy alias/cross-source
        # collision. Keep ordinary unique parents on the hash-only path.
        await cur.execute("""with numbered as (
            select record_key,lower(btrim(request_no)) as number from source_transactions
            where org_id=%s and source_key=%s and record_key=any(%s::text[])
              and coalesce(is_deleted,0)=0 and lower(btrim(request_no)) not in ('','0','0.0','none','null','nan')
        ), duplicated as (
            select lower(btrim(request_no)) as number from source_transactions
            where org_id=%s and source_key=any(%s::text[]) and coalesce(is_deleted,0)=0
              and lower(btrim(request_no)) in (select number from numbered)
            group by lower(btrim(request_no)) having count(*)>1
        ) select numbered.record_key from numbered join duplicated using(number)""",
            (org_id, body.source_key, list(matched), org_id, ["speed_lark", "payment_lark"]))
        matched.difference_update(row["record_key"] for row in await cur.fetchall())
    removed = sorted(set(current_rows) - incoming.keys()) if body.import_mode == "snapshot" else []
    removed = await _removable_mirror_keys(cur, org_id, body.source_key, removed)
    identity = {"protocol": body.protocol, "org_id": org_id, "source_key": body.source_key,
                "base_revision": revision, "import_mode": body.import_mode,
                "items": [[key, incoming[key]] for key in keys]}
    if body.capture is not None:
        identity["capture"] = body.capture.model_dump()
    if body.lark_import_intent is not None:
        identity["lark_import_intent"] = body.lark_import_intent
    return SourceInventoryResponse(source_key=body.source_key, base_revision=revision,
        inventory_hash=canonical_content_hash(identity), upload_record_keys=sorted(set(keys) - matched),
        removed_record_keys=removed, unchanged_count=len(matched), preview_supported=body.source_key != "ramp")


async def persist_source_content_fingerprints(cur, *, source_key, record_keys):
    for offset in range(0, len(record_keys), 512):
        await cur.execute(f"select {', '.join(FLOW_TRANSACTION_COLUMNS)},xmin::text as source_xmin "
            "from source_transactions where source_key=%s and record_key=any(%s::text[]) "
            "and coalesce(is_deleted,0)=0", (source_key, record_keys[offset:offset + 512]))
        rows = await cur.fetchall()
        if rows:
            await cur.execute("""insert into business_source_content_fingerprints
                (org_id,source_key,record_key,schema_version,content_hash,source_xmin)
                select 'local',%s,record_key,'source.content.v1',content_hash,source_xmin
                from unnest(%s::text[],%s::text[],%s::text[]) values(record_key,content_hash,source_xmin)
                on conflict(org_id,source_key,record_key) do update
                set content_hash=excluded.content_hash,source_xmin=excluded.source_xmin
                where (business_source_content_fingerprints.content_hash,business_source_content_fingerprints.source_xmin)
                  is distinct from (excluded.content_hash,excluded.source_xmin)""",
                (source_key, [row["record_key"] for row in rows],
                 [source_content_hash(dict(row), source_key) for row in rows], [row["source_xmin"] for row in rows]))


async def source_content_root(cur, *, org_id, source_key):
    """Hash compact identities; only legacy/stale fingerprints need source bodies."""
    # Read compact inventories independently. A source/fingerprint join can
    # choose a repeated full scan after a large import with stale statistics.
    # The enclosing source transaction owns the source write fence/snapshot.
    await cur.execute("""select record_key,xmin::text as source_xmin from source_transactions
        where org_id=%s and source_key=%s and coalesce(is_deleted,0)=0 order by record_key""",
        (org_id, source_key))
    sources = await cur.fetchall()
    await cur.execute("""select record_key,content_hash,source_xmin from business_source_content_fingerprints
        where org_id=%s and source_key=%s and schema_version='source.content.v1'""", (org_id, source_key))
    hashes = {row["record_key"]: row for row in await cur.fetchall()}
    missing = [row["record_key"] for row in sources
               if row["record_key"] not in hashes
               or hashes[row["record_key"]]["source_xmin"] != row["source_xmin"]]
    await persist_source_content_fingerprints(cur, source_key=source_key, record_keys=missing)
    for offset in range(0, len(missing), 512):
        await cur.execute("""select record_key,content_hash,source_xmin from business_source_content_fingerprints
            where org_id=%s and source_key=%s and schema_version='source.content.v1'
              and record_key=any(%s::text[])""", (org_id, source_key, missing[offset:offset + 512]))
        hashes.update((row["record_key"], row) for row in await cur.fetchall())
    digest = hashlib.sha256()
    def frame(value):
        digest.update(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")
    frame(["source.content.root.v1", org_id, source_key])
    count = 0
    for row in sources:
        fingerprint = hashes.get(row["record_key"])
        if fingerprint is None or fingerprint["source_xmin"] != row["source_xmin"]:
            raise ValueError("source content root lacks a current record fingerprint")
        frame([row["record_key"], fingerprint["content_hash"]])
        count += 1
    frame(["end", count])
    return digest.hexdigest(), count

FLOW_TRANSACTION_COLUMNS = (
    "record_key",
    "source_key",
    "flow_type",
    "request_no",
    "status",
    "desc_project",
    "has_attachment",
    "url",
    "attachment_count",
    "desc_reason",
    "desc_details",
    "desc_cost_code",
    "sw_cost_code",
    "payer",
    "payee",
    "amount",
    "flow_split_amount",
    "sw_split_amount",
    "d_door_numbers",
    "fg_door_numbers",
    "desc_project_addr",
    "sw_project_addr",
    "split_row_type",
    "split_basis",
    "remark",
    "source_artifact_path",
    "source_sheet",
    "source_row",
    "source_record_id",
    "imported_at",
    "updated_at",
    "raw_json",
)


def _flow_text(value: object) -> str:
    return str(value or "").strip()


def _flow_int(value: object) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _flow_float(value: object, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _flow_raw_json_payload(raw_json: object, fallback_row: dict[str, object]) -> dict[str, object]:
    from .currency import normalize_currency_mapping

    if isinstance(raw_json, dict):
        return normalize_currency_mapping(raw_json)
    if isinstance(raw_json, str) and raw_json.strip():
        try:
            data = json.loads(raw_json)
        except json.JSONDecodeError:
            return normalize_currency_mapping({"raw_text": raw_json})
        if isinstance(data, dict):
            return normalize_currency_mapping(data)
        return normalize_currency_mapping({"raw_value": data})
    return normalize_currency_mapping(fallback_row)



_RECEIPT_FIELDS = frozenset({"imported_at", "updated_at", "source_artifact_path", "source_batch_id"})
_LOCATION_FIELDS = frozenset({"source_sheet", "source_row"})


def source_business_values(row: dict, source_key: str) -> dict:
    """Keep business/raw values, excluding only transport timestamps and paths.

    Imported source text is never rewritten by this comparison. Provenance such
    as sheet, row and original record identity remains significant.
    """
    values = {key: _flow_text(row.get(key)) for key in FLOW_TRANSACTION_COLUMNS
              if key not in _RECEIPT_FIELDS and key not in {"raw_json", "source_row"}}
    values["source_key"] = source_key
    values["source_row"] = _flow_int(row.get("source_row"))
    values["source_record_id"] = values["source_record_id"] or str(record_id_for_key(values["record_key"]))
    raw = _flow_raw_json_payload(row.get("raw_json"), row)
    values["raw_json"] = {key: value for key, value in raw.items() if key not in _RECEIPT_FIELDS}
    return values


def retain_original_form_evidence(old: dict | None, incoming: dict, source_key: str) -> dict:
    """Ordinary source uploads cannot establish or replace API-verified evidence.

    Preserve an existing cache for the same source identity. A material source
    change retains its audit evidence but revokes the binding until the dedicated
    official-reader transaction refreshes it. Transport/location changes alone
    do not revoke it. This function grants no trust to a caller-supplied flag.
    """
    from copy import deepcopy

    new_raw = _flow_raw_json_payload(incoming.get("raw_json"), incoming)
    old_raw = _flow_raw_json_payload(old.get("raw_json"), old) if old else {}
    previous = old_raw.get("_original_form")
    if "_original_form" in new_raw and (
        previous is None or new_raw["_original_form"] != previous
    ):
        raise ValueError("original_form_requires_verified_server_refresh")
    if previous is None:
        return incoming
    from costflow.integrations.native_approval_source import SCHEMA
    if isinstance(previous, dict) and previous.get("schema") == SCHEMA:
        if (str(incoming.get("request_no") or "").strip() != previous["request_no"]
                or incoming["record_key"] != old["record_key"]):
            raise ValueError("original_form_source_identity_changed")
        # The ordinary table export may predate this verified native instance.
        # Its mirror cannot replace the canonical financial fields.
        return dict(old)
    before = source_business_values(old, source_key)
    after = source_business_values(incoming, source_key)
    identity = [source_key, before["source_record_id"]]
    if after["source_record_id"] != identity[1] or before["record_key"] != after["record_key"]:
        raise ValueError("original_form_source_identity_changed")
    for values in (before, after):
        values["raw_json"].pop("_original_form", None)
        for field in _LOCATION_FIELDS:
            values.pop(field, None)
            values["raw_json"].pop(field, None)
    retained = deepcopy(previous)
    if not isinstance(retained, dict):
        raise ValueError("original_form_existing_evidence_invalid")
    if retained.get("source_identity") != identity:
        raise ValueError("original_form_existing_identity_invalid")
    if before != after:
        retained["unique_request_match"] = False
        retained["binding_invalidated_reason"] = "source_business_values_changed"
    new_raw["_original_form"] = retained
    return {**incoming, "raw_json": new_raw}


@dataclass(frozen=True)
class SourceImportChanges:
    changed_rows: list[dict]
    removed_keys: list[str]
    accepted_count: int
    added_count: int = 0
    restored_count: int = 0
    content_changed_count: int = 0
    provenance_only_count: int = 0
    previous_project_captions: tuple[frozenset[str], frozenset[str]] | None = None

    def observation(self, *, input_rows: int) -> dict[str, int]:
        """Source differences are not a claim about changed financial output."""
        return {
            "input_rows": input_rows,
            "source_changed_rows": len(self.changed_rows) + len(self.removed_keys),
            "added_rows": self.added_count,
            "restored_rows": self.restored_count,
            "removed_rows": len(self.removed_keys),
            "content_changed_rows": self.content_changed_count,
            "provenance_only_rows": self.provenance_only_count,
        }

    @property
    def business_changed(self) -> bool:
        return bool(self.changed_rows or self.removed_keys)


async def _removable_mirror_keys(cur, org_id, source_key, keys):
    if not keys or source_key not in {"payment_lark", "speed_lark"}:
        return keys
    from costflow.integrations.native_approval_source import SCHEMA

    await cur.execute("""select record_key from source_transactions where org_id=%s and source_key=%s
        and record_key=any(%s::text[]) and raw_json::jsonb->'_original_form'->>'schema'=%s""",
        (org_id, source_key, keys, SCHEMA))
    protected = {row["record_key"] for row in await cur.fetchall()}
    return [key for key in keys if key not in protected]


async def plan_source_import_changes(cur, body, *, existing_rows=None) -> SourceImportChanges:
    """Caller holds the source lock; optional rows are its complete locked input."""
    source_key = str(body.source_key).strip()
    incoming = {}
    accepted = 0
    for row in body.rows:
        key = _flow_text(row.get("record_key"))
        if key:
            incoming[key] = row  # Retain the import's existing last-row-wins rule.
            accepted += 1
    keys = list(incoming)
    preloaded = ({row["record_key"]: row for row in existing_rows if row["source_key"] == source_key}
                 if existing_rows is not None else None)
    from costflow.services.source_flow_details import source_project_captions

    previous_names, previous_declared = set(), set()
    changed = []
    added = restored = content_changed = provenance_only = 0
    for offset in range(0, len(keys), 512):
        batch = keys[offset:offset + 512]
        if preloaded is None:
            await cur.execute("""select source.record_key,hash.content_hash
            from source_transactions source
            join business_source_content_fingerprints hash
              on hash.org_id=source.org_id and hash.source_key=source.source_key
              and hash.record_key=source.record_key and hash.source_xmin=source.xmin::text
            where source.source_key=%s and source.record_key=any(%s::text[])
              and coalesce(source.is_deleted,0)=0 and hash.schema_version='source.content.v1'""",
            (source_key, batch))
            trusted = {row["record_key"]: row["content_hash"] for row in await cur.fetchall()}
            batch = [key for key in batch if trusted.get(key) != source_content_hash(incoming[key], source_key)]
            if not batch:
                continue
            await cur.execute(f"select {', '.join(FLOW_TRANSACTION_COLUMNS)},is_deleted "
                              "from source_transactions where source_key=%s and record_key=any(%s::text[])",
                              (source_key, batch))
            current = {row["record_key"]: dict(row) for row in await cur.fetchall()}
        else:
            current = preloaded
        for key in batch:
            old = current.get(key)
            new_row = retain_original_form_evidence(old, incoming[key], source_key)
            if old is None:
                added += 1
            elif old.get("is_deleted"):
                restored += 1
            else:
                before = source_business_values(old, source_key)
                after = source_business_values(new_row, source_key)
                if before == after:
                    continue
                # Strip only known location keys for this diagnostic comparison.
                # Unknown raw fields and source record identity remain significant.
                for values in (before, after):
                    for field in _LOCATION_FIELDS:
                        values.pop(field, None)
                        values["raw_json"].pop(field, None)
                if before == after:
                    provenance_only += 1
                else:
                    content_changed += 1
                previous_names.update(source_project_captions([old]))
                previous_declared.update(source_project_captions([old], declared_only=True))
            changed.append(new_row)
    removed = []
    if body.import_mode == "snapshot":
        await cur.execute("select record_key from source_transactions where source_key=%s "
                          "and coalesce(is_deleted,0)=0 order by record_key", (source_key,))
        missing = [row["record_key"] for row in await cur.fetchall() if row["record_key"] not in incoming]
        removed = await _removable_mirror_keys(cur, "local", source_key, missing)
    return SourceImportChanges(changed, removed, accepted, added, restored,
                               content_changed, provenance_only, (frozenset(previous_names), frozenset(previous_declared)))


async def plan_source_delta_changes(cur, body, *, org_id):
    from dataclasses import replace

    checked = await compare_source_inventory(cur, body.inventory, org_id=org_id)
    if checked.inventory_hash != body.inventory_hash:
        raise ValueError("source delta inventory hash mismatch")
    supplied = [str(row.get("record_key") or "") for row in body.rows]
    if len(supplied) != len(set(supplied)) or sorted(supplied) != checked.upload_record_keys:
        raise ValueError("source delta must contain exactly the required record bodies")
    if sorted(body.removed_record_keys) != checked.removed_record_keys:
        raise ValueError("source delta deletion set mismatch")
    expected = {item.record_key: item.content_hash for item in body.inventory.items}
    if any(source_content_hash(row, body.source_key) != expected[row["record_key"]] for row in body.rows):
        raise ValueError("source delta record content hash mismatch")
    # Only supplied bodies need old/new comparison. Snapshot deletions have
    # already been derived from the complete, validated inventory above.
    changes = await plan_source_import_changes(cur, body.model_copy(update={"import_mode": "incremental"}))
    return replace(changes, removed_keys=checked.removed_record_keys, accepted_count=len(body.inventory.items))


def source_delta_preview(body, changes, conflicts, mappings):
    """Bind confirmation counts to the same reconciled rows used by commit."""
    from .change_events import canonical_content_hash
    from .models import SourceDeltaPreviewResponse

    counts = changes.observation(input_rows=len(body.inventory.items))
    counts["unchanged_rows"] = max(0, changes.accepted_count - len(changes.changed_rows))
    identity = {"source_key": body.source_key, "base_revision": body.base_revision,
                "inventory_hash": body.inventory_hash, "counts": counts,
                "changed": sorted((row["record_key"], source_content_hash(row, body.source_key))
                                  for row in changes.changed_rows),
                "removed": sorted(changes.removed_keys), "conflicts": conflicts, "mappings": mappings}
    return SourceDeltaPreviewResponse(source_key=body.source_key, base_revision=body.base_revision,
        preview_hash=canonical_content_hash(identity), counts=counts, source_conflicts=conflicts)


async def supports_resolved_source_scope(cur, *, org_id, source_key, record_keys):
    """Old heads/baselines must be resealed before precise source producers start."""
    from .canonical_cost_facts import canonical_flow_cost_facts_cte
    from .deferred_project_publication import deferred_publication_enabled
    from .project_publication_inputs import _FINANCIAL_SCOPE_RULES

    if not deferred_publication_enabled():
        return False
    await cur.execute(f"""with latest as (
        select max(output_revision) as revision from business_project_rollup_outputs
      ), {canonical_flow_cost_facts_cte(record_scoped=True)}
      select (select revision is not null from latest)
        and not exists(select 1 from business_project_financial_snapshot_read snapshot
          where snapshot.org_id=%s and snapshot.output_revision=(select revision from latest)
            and snapshot.input_proof#>>'{{inputs,rules}}' is distinct from %s)
        and not exists(select 1 from canonical_flow_cost_facts fact
          left join business_flow_leaf_financial_fingerprints baseline
            on baseline.org_id=fact.org_id and baseline.row_id=fact.row_id
          where fact.include_in_dynamic='yes' and baseline.output_hash is null) as supported""",
        (org_id, [source_key] * len(record_keys), list(record_keys), org_id, org_id, _FINANCIAL_SCOPE_RULES))
    return bool((await cur.fetchone())["supported"])


async def address_evidence_peers(cur, captions, *, directory_change=False):
    """Find dependents of changed address evidence, including previous positive matches.

    A door is a read fence, never a match. Only the normal resolver may choose
    a street, child or owner. A second street can invalidate a former unique hit.
    """
    from costflow.project_addresses import site_mentions

    doors = sorted({part for caption in captions for site in site_mentions(caption, project_field=True)
                    for part in site.door.split("-") if part.isdigit()})
    if not doors:
        return set()
    await cur.execute("""
        with evidence as (
            select l.source_key,l.record_key,l.recognized_project_name,l.recognized_project_id,
                   btrim(l.contract_allocation->'project_evidence'->>'extracted') as token,
                   s.sw_project_addr,s.desc_project,s.raw_json
            from business_flow_projection_leaf_rows l
            join source_transactions s using(org_id,source_key,record_key)
            where l.org_id='local' and l.is_leaf and coalesce(s.is_deleted,0)=0
              and coalesce(l.recognized_project_state,'') not in ('user','manual_override','ignored')
        ) select distinct source_key,record_key from evidence
          where (substring(token from '^([0-9]+)')=any(%s::text[])
                 or substring(recognized_project_name from '^([0-9]+)')=any(%s::text[])
                 or (lower(btrim(coalesce(recognized_project_name,''))) in ('','all projects') and (
                     substring(btrim(sw_project_addr) from '^([0-9]+)')=any(%s::text[])
                     or substring(btrim(desc_project) from '^([0-9]+)')=any(%s::text[])
                     or exists (select 1 from jsonb_array_elements(case when
                         jsonb_typeof(raw_json::jsonb#>'{_original_form,native_details}')='array'
                         then raw_json::jsonb#>'{_original_form,native_details}' else '[]'::jsonb end) item
                         where substring(btrim(item->>'project') from '^([0-9]+)')=any(%s::text[])))))
            and (%s or nullif(recognized_project_id,'') is null
                 or token is distinct from recognized_project_name)
        """, (doors, doors, doors, doors, doors, directory_change))
    return {(row["source_key"], row["record_key"]) for row in await cur.fetchall()}


async def incoming_project_candidates(cur, *, source_key, rows, allocation_groups=None, contract_candidates=None,
                                      recognition_peers=None, persisted=False, removed_keys=(), peers_only=False, previous_captions=None):
    """Read fences only: final financial ownership comes from resolved deltas."""
    from costflow.constants import EMPTY_PROJECT_BUCKET_ID

    from .flow_leaf_projection import (
        _contract_authority_rows,
        _cost_code_rows,
        _project_authority_rows,
        _project_recognition_authority_from_rows,
        _projection_engine_from_rows,
        _run_inline_projection_chunk,
        _vendor_authority_rows,
    )

    if not rows and not removed_keys:
        return ()
    projects = await _project_authority_rows(cur, include_original_names=True)
    from costflow.services.source_flow_details import source_project_captions

    # Database-loaded rows retain the original amount and cell override provenance
    # needed to validate a bound form after a manual amount edit.
    incoming = []
    for row in rows:
        if not persisted:
            incoming.append(source_business_values(row, source_key))
        elif row.get("source_record_id"):
            incoming.append(row)
        else:
            # Legacy workbook rows can predate physical source IDs. Use the
            # same key-derived identity as ordinary ingestion for both views.
            physical_id = str(record_id_for_key(row["record_key"]))
            original = dict(row["_original_source"], source_record_id=physical_id)
            incoming.append(dict(row, source_record_id=physical_id, _original_source=original))
    from costflow.services.source_flow_details import source_reference_captions

    incoming_keys = {(source_key, row["record_key"]) for row in incoming}
    incoming_keys.update((source_key, key) for key in removed_keys)
    affected_refs = {r["property_reference"] for r in projects
                     if r.get("property_reference") and tuple(r["reference_record"]) in incoming_keys}
    prior_ref_rows = [r for r in projects if r.get("property_reference")]
    projects = [r for r in projects if not r.get("property_reference") or tuple(r["reference_record"]) not in incoming_keys]
    for row in incoming:
        for ref, caption in source_reference_captions([row]):
            affected_refs.add(ref)
            projects.append({"original_name": caption, "property_reference": ref,
                             "reference_record": (source_key, row["record_key"])})
    if recognition_peers is not None:
        resubmissions = {ref.split(":")[1] for ref in affected_refs if ref.startswith("resubmit:")}
        for witness in prior_ref_rows:
            ref = witness["property_reference"]
            if ref in affected_refs or (ref.startswith("resubmit:") and ref.split(":")[1] in resubmissions):
                recognition_peers.add(tuple(witness["reference_record"]))
    observed = source_project_captions(incoming)
    declared = source_project_captions(incoming, declared_only=True)
    if recognition_peers is not None:
        # Compare both sides before upsert/delete. A correction can remove the
        # only witness for yesterday's abbreviated address.
        if previous_captions is None or removed_keys:
            await cur.execute("""select sw_project_addr,desc_project,desc_project_addr,desc_reason,desc_details,
                       remark,jsonb_build_object('_original_form',raw_json::jsonb->'_original_form') as raw_json
                from source_transactions where org_id='local' and source_key=%s
                  and record_key=any(%s::text[]) and coalesce(is_deleted,0)=0""",
                (source_key, sorted(key for _, key in incoming_keys)))
            previous = await cur.fetchall()
            previous_captions = source_project_captions(previous), source_project_captions(previous, declared_only=True)
        changed = (observed ^ previous_captions[0]) | (declared ^ previous_captions[1])
        # A duplicate declaration adds no address evidence. Replaying its
        # unchanged peers would invalidate unrelated manual ledger decisions.
        known = {r["original_name"] for r in projects if r.get("door_evidence")}
        changed -= (declared - previous_captions[1]) & known
        recognition_peers.update(await address_evidence_peers(cur, changed))
        recognition_peers.difference_update(incoming_keys)
    if peers_only or not rows:
        return ()
    projects.extend({"original_name": value, "door_evidence": value in declared} for value in sorted(observed))
    _, identities = _project_recognition_authority_from_rows(projects)
    codes = await _cost_code_rows(cur)
    vendors = await _vendor_authority_rows(cur)
    contracts = await _contract_authority_rows(cur)
    engine, resolver = _projection_engine_from_rows(project_rows=projects,
        cost_code_rows=codes, vendor_rows=vendors, contract_rows=contracts)
    candidates = set()
    for offset in range(0, len(rows), 128):
        sources = list(enumerate(incoming[offset:offset + 128]))
        projected = await _run_inline_projection_chunk(
            (sources, projects, codes, vendors, contracts, identities, 0, engine, resolver))
        if allocation_groups is not None:
            for index, leaves in projected:
                for leaf in leaves:
                    packet = leaf.contract_allocation
                    if leaf.is_leaf and packet.get("contract_id"):
                        supplier = packet.get("supplier_key") or packet.get("source_supplier_name") or ""
                        allocation_groups.add((rows[offset+index]["record_key"],packet["project_id"],supplier,packet["contract_id"]))
        for index, leaves in projected:
            for row in leaves:
                if not row.is_leaf or (not row.recognized_project_id and row.recognized_project_state == "ignored"):
                    continue
                project = row.recognized_project_id or "raw:" + (row.recognized_project_name.strip() or EMPTY_PROJECT_BUCKET_ID)
                candidates.add(project)
                if contract_candidates is not None:
                    from costflow.integrations.source_flow_evidence import source_supplier_name

                    source = sources[index][1]
                    allocation = row.contract_allocation or {}
                    name = allocation.get("source_supplier_name") or source_supplier_name(source)
                    contract_candidates.add((source["record_key"], project, allocation.get("supplier_key") or "",
                                             name or "", allocation.get("contract_id") or ""))
    return tuple(sorted(candidates))
