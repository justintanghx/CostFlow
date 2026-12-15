"""Complete SFH source import through the existing authorized file-import transaction.

No schedule, grant, identity, or production connection is created here. The
caller owns authorization/session validation. Source contents are re-read using
the registered reader before publication; business mapping uses current masters.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from functools import cache
from types import SimpleNamespace

from costflow.integrations.lark_api_registry import BitableTarget, registered_sources
from costflow.integrations.sfh_contract_mapping import SFHContractMapper
from costflow.services.contract_source_records import mapped_contract_packets

PROTOCOL = "costflow.source-contract-import.v1"
SOURCE_KIND = "verified_lark_contract_capture"
TARGET = BitableTarget("z1wxnr4c1l", "V58pbeYEaahd9HsGjKdu1ifgsCc", "tblFzApsj6DGcpo0")
_DIGEST_MAX_SAFE_DEPTH = 64
_DIGEST_MAX_SAFE_INT_BITS = 63


def _digest_safe_shape(value):
    """Recognize bounded plain JSON without copying data or calling user code."""
    active = set()

    def normal_string(text):
        return not any("\ud800" <= char <= "\udfff" for char in text)

    def visit(item, depth):
        if depth > _DIGEST_MAX_SAFE_DEPTH:
            return False
        kind = type(item)
        if kind is str:
            return normal_string(item)
        if item is None or kind is bool:
            return True
        if kind is int:
            return item.bit_length() <= _DIGEST_MAX_SAFE_INT_BITS
        if kind is float:
            return math.isfinite(item)
        if kind not in (dict, list, tuple):
            return False
        identity = id(item)
        if identity in active:
            return False
        active.add(identity)
        try:
            if kind is dict:
                for key, child in item.items():
                    if (
                        type(key) is not str
                        or not normal_string(key)
                        or not visit(child, depth + 1)
                    ):
                        return False
            else:
                for child in item:
                    if not visit(child, depth + 1):
                        return False
            return True
        finally:
            active.remove(identity)

    try:
        return visit(value, 0)
    except RecursionError:
        return False


def _digest_chunks(value):
    encoder = json.JSONEncoder(
        sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    for chunk in encoder.iterencode(value):
        yield chunk.encode()


def digest(value):
    """Hash canonical bytes without whole-document copies for plain JSON."""
    if not _digest_safe_shape(value):
        # Preserve native acceptance, callbacks and error priority for other shapes.
        return hashlib.sha256(
            json.dumps(
                value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            ).encode()
        ).hexdigest()
    result = hashlib.sha256()
    try:
        for chunk in _digest_chunks(value):
            result.update(chunk)
    except RecursionError:
        # The streaming encoder can reach the stack limit before the native one.
        # Never catch MemoryError or change the caller's recursion limit.
        return hashlib.sha256(
            json.dumps(
                value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            ).encode()
        ).hexdigest()
    return result.hexdigest()


def validate_replacement_operation(metadata):
    """Operation boundary only; no change to contract/flow eligibility."""
    if metadata.get("mode", "upsert") != "replace_all_recoverable":
        return
    scope = metadata.get("operation_scope")
    if scope == "source":
        raise ValueError("source_contract_source_scoped_replacement_not_supported")
    if scope != "organization":
        raise ValueError("source_contract_explicit_replacement_scope_required")


def capture_receipt_payload(receipt):
    """Serialize a native TableCapture using the file import's JSON types."""
    payload = asdict(receipt)
    payload["pages"] = list(payload["pages"])
    payload["started_at"] = receipt.started_at.isoformat()
    payload["finished_at"] = receipt.finished_at.isoformat()
    return payload


def parse_capture_manifest(payload):
    if not isinstance(payload, dict) or payload.get("schema") != PROTOCOL:
        raise ValueError("source_contract_import_protocol_invalid")
    mode = payload.get("mode", "upsert")
    if mode not in {"upsert", "replace_all_recoverable"}:
        raise ValueError("source_contract_import_mode_invalid")
    if mode == "replace_all_recoverable" and (
        not isinstance(payload.get("expected_ledger_hash"), str)
        or len(payload["expected_ledger_hash"]) != 64
        or any(c not in "0123456789abcdef" for c in payload["expected_ledger_hash"])
    ):
        raise ValueError("source_contract_rebuild_preview_required")
    data = payload.get("capture")
    if not isinstance(data, dict):
        raise ValueError("source_contract_capture_missing")
    receipt, records, schema = data.get("capture"), data.get("records"), data.get("schema")
    if not isinstance(receipt, dict) or receipt.get("target") != asdict(TARGET):
        raise ValueError("source_contract_capture_target_invalid")
    if not isinstance(records, list) or not records or not isinstance(schema, list):
        raise ValueError("source_contract_capture_empty_or_invalid")
    ids = [r.get("record_id") for r in records if isinstance(r, dict)]
    if (
        len(ids) != len(records)
        or any(not isinstance(i, str) or not i for i in ids)
        or len(set(ids)) != len(ids)
        or receipt.get("duplicate_count") != 0
        or receipt.get("unique_count") != len(ids)
        or receipt.get("provider_total") != len(ids)
        or receipt.get("state") != "captured"
    ):
        raise ValueError("source_contract_capture_incomplete")
    pages = receipt.get("pages")
    if (
        not isinstance(pages, list)
        or not pages
        or [p.get("page") for p in pages] != list(range(1, len(pages) + 1))
        or any(type(p.get("records")) is not int or p["records"] < 0 for p in pages)
        or sum(p["records"] for p in pages) != len(records)
    ):
        raise ValueError("source_contract_capture_pages_invalid")
    SFHContractMapper(TARGET, schema)  # Exact IDs, types, and unique names.
    amounts = [field for field in schema if field.get("field_id") in {"flddMhMiHK", "fld73ZYkks"}]
    if len(amounts) != 2 or any(
        field.get("property", {}).get("currency_code") != "USD" for field in amounts
    ):
        raise ValueError("source_contract_currency_not_verified_usd")
    for row in records:
        TARGET.record_identity(row["record_id"])
        if not isinstance(row.get("fields"), dict):
            raise ValueError("source_contract_record_fields_invalid")
    rows = sorted(records, key=lambda r: r["record_id"])
    metadata = {
        "schema": schema,
        "receipt": receipt,
        "source_hash": digest(rows),
        "schema_digest": digest(schema),
        "mode": mode,
        "expected_ledger_hash": payload.get("expected_ledger_hash", ""),
    }
    if "operation_scope" in payload:
        if type(payload["operation_scope"]) is not str or payload["operation_scope"] not in {"source", "organization"}:
            raise ValueError("source_contract_operation_scope_invalid")
        metadata["operation_scope"] = payload["operation_scope"]
    reset = payload.get("historical_contract_reset")
    if reset is not None:
        if mode != "replace_all_recoverable" or not isinstance(reset, dict):
            raise ValueError("historical_contract_reset_requires_explicit_replacement")
        metadata["historical_contract_reset"] = reset
    validate_replacement_operation(metadata)
    return rows, metadata


async def verify_current_capture(parsed):
    """Read the whole registered table, not a supplied view, filter, or endpoint."""
    from costflow.integrations.lark_live_capture import LarkLiveCapture
    from costflow.integrations.lark_read_transport import LarkReadTransport

    source = next(s for s in registered_sources() if s.source_id == "sfh_contracts")
    if source.document_token != TARGET.app_token or source.table_id != TARGET.table_id:
        raise ValueError("source_contract_registered_target_changed")
    records = []

    async def page(_number, _cursor, envelope, _receipt):
        records.extend(
            {"record_id": r["record_id"], "fields": r["fields"]} for r in envelope["data"]["items"]
        )

    async with LarkReadTransport() as transport:
        _, schema, receipt, _ = await LarkLiveCapture(transport).base(source, page)
    rows, metadata = parse_capture_manifest(
        {
            "schema": PROTOCOL,
            "capture": {"schema": schema, "records": records, "capture": capture_receipt_payload(receipt)},
        }
    )
    if (
        metadata["source_hash"] != parsed.source_metadata.get("source_hash")
        or metadata["schema_digest"] != parsed.source_metadata.get("schema_digest")
        or digest(parsed.rows) != metadata["source_hash"]
    ):
        raise ValueError("source_contract_source_changed_repreview_required")
    return rows


def contract_project_identity(token, names, resolver, *, source_bound=False):
    # An SFH line and its verified packet already share a persisted scope.
    # Only a joint project rebuild may migrate it, never a supplier refresh.
    if source_bound and token.startswith("raw:"):
        return token, token[4:]
    if token in names:
        return getattr(resolver, "accounting_owners", {}).get(token, (token, names[token]))
    if not token:
        return "", ""
    result = resolver.resolve_token(token.removeprefix("raw:"))
    if result.project_id:
        return result.project_id, result.project_name
    return token, token.removeprefix("raw:")


def contract_project_resolver(project_rows):
    from costflow.project_map import ProjectResolution, ProjectResolver

    from .flow_leaf_projection import _project_recognition_authority_from_rows

    index, identities = _project_recognition_authority_from_rows(project_rows)
    resolver = ProjectResolver(index)

    @cache
    def field_projects(token, *, project_field=True):
        results = []
        for result in resolver.field_projects(token, project_field=project_field):
            identity = identities.get(result.project_id)
            if identity:
                results.append(replace(result, project_id=identity["project_id"], project_name=identity["project_name"]))
            elif result.original_name:
                results.append(replace(result, project_id=result.key, project_name=result.original_name))
        return results

    def resolve_project(token):
        matches = field_projects(token)
        if len(matches) == 1:
            return matches[0]
        return ProjectResolution(raw_token=token, state="ambiguous" if matches else "unmatched")

    owners = {}
    for key, identity in identities.items():
        owner = identities[index.accounting_project(index.by_id[key.upper()]).project_id]
        owners[identity["project_id"]] = owner["project_id"], owner["project_name"]
    return SimpleNamespace(resolve_token=resolve_project, field_projects=field_projects,
                           index=index, authority_identities=identities, accounting_owners=owners)


def prepare_packets(rows, schema, *, projects, vendors, codes, reviewed_lots=None):
    """One mapper for interactive imports and an authorized future source worker."""
    from costflow.integrations.lark_business_mapping import bind_fields
    from costflow.integrations.sfh_contract_mapping import SFH_BINDINGS
    from costflow.services.supplier_identity import supplier_resolver

    from .flow_leaf_projection import _cost_code_index_from_rows

    if reviewed_lots is not None:
        from costflow.services.reviewed_contract_lots import ReviewedLotRegistry
        if type(reviewed_lots) is not ReviewedLotRegistry:
            raise ValueError("reviewed_lot_registry_type")
        reviewed_lots.bind_source(rows, schema)
    field = bind_fields(schema, SFH_BINDINGS)["project"]
    captions = {(row.get("fields") or {}).get(field) for row in rows
                if isinstance(row.get("fields"), dict) and isinstance(row["fields"].get(field), str)}
    project_resolver = contract_project_resolver([*projects, *({"original_name": caption} for caption in sorted(captions))])
    vendor_resolver = supplier_resolver(vendors, prefer_standard=True)

    @cache
    def resolve_vendor(token):
        return vendor_resolver.resolve(token)

    dictionary = _cost_code_index_from_rows(codes)
    mapper = SFHContractMapper(
        TARGET,
        schema,
        project_resolver=project_resolver,
        vendor_resolver=SimpleNamespace(resolve=resolve_vendor),
        code_index=dictionary,
    )
    return mapped_contract_packets(
        [mapper.map_record(row) for row in rows], frozenset(dictionary.by_code), reviewed_lots=reviewed_lots,
        current_source_hash=digest(rows) if reviewed_lots is not None else None
    )


@dataclass(frozen=True)
class PreparedSourceContracts:
    """Process-local calculation, never accepted from an uploaded manifest."""

    source_hash: str
    schema_digest: str
    master_hash: str
    packets_hash: str
    packets: list
    reviewed_lots: object = None
    reviewed_lots_digest: str | None = None


async def _mapping_masters(cur):
    from .flow_leaf_projection import (
        _cost_code_rows,
        _project_authority_rows,
        _vendor_authority_rows,
    )

    return {"projects": await _project_authority_rows(cur, include_original_names=True),
            "vendors": await _vendor_authority_rows(cur), "codes": await _cost_code_rows(cur)}


async def prepare_source_contract_import(repository, parsed):
    """Calculate without holding the shared business writer fence or a DB lease."""
    from costflow.services.reviewed_contract_lots import require_preview_binding
    registry = require_preview_binding(repository, parsed)
    async with repository._pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("set transaction isolation level repeatable read read only")
            masters = await _mapping_masters(cur)
    source_hash, schema_digest = digest(parsed.rows), digest(parsed.source_metadata["schema"])
    packets = await asyncio.to_thread(
        prepare_packets, parsed.rows, parsed.source_metadata["schema"], **masters, reviewed_lots=registry
    )
    return PreparedSourceContracts(source_hash, schema_digest, digest(masters), digest(packets), packets,
                                   registry, registry.registry_sha256 if registry else None)


async def apply_source_contract_rows(cur, parsed, *, user, changed_rows, prepared=None, changed_owners=None):
    """Upsert every source head; pending evidence is retained without invented lines.

    Ordinary imports update source-owned rows. An explicit replacement mode
    snapshots current inputs, checks preview freshness and retires old heads
    while preserving or marking manual references in the same transaction.
    """
    from costflow.services.contract_source_records import assess_source_contract_packet

    from .contract_edit_history import publish_cascade_line_revisions
    from .dependency_scopes import lock_global_scope, lock_source_import_inputs
    from .models import UserContext
    from .source_contract_rebuild import begin_replacement, finish_replacement

    if (
        type(user) is not UserContext
        or not user.user_id
        or user.user_id == "local"
        or user.org_id != "local"
        or user.role not in {"admin", "super_admin"}
        or user.force_password_change
    ):
        raise ValueError("source_contract_global_import_actor_required")
    validate_replacement_operation(parsed.source_metadata)
    # This complete replacement is already a global input mutation. Acquire
    # the same guard here for direct callers too; avoid per-contract scope
    # discovery while retaining the shared writer fence and current masters.
    if changed_owners is None:
        await lock_global_scope(cur, org_id=user.org_id)
    else:
        await lock_source_import_inputs(cur, org_id=user.org_id)
    masters = await _mapping_masters(cur)
    if prepared is None:
        if parsed.source_metadata.get("reviewed_lot_registry_sha256") is not None:
            raise ValueError("reviewed_lot_preparation_required")
        # Internal transaction-level callers retain a safe bounded-fixture path.
        # The user-facing import always prepares before taking this fence.
        packets = prepare_packets(parsed.rows, parsed.source_metadata["schema"], **masters)
    else:
        if (type(prepared) is not PreparedSourceContracts
                or prepared.master_hash != digest(masters)
                or prepared.source_hash != digest(parsed.rows)
                or prepared.schema_digest != digest(parsed.source_metadata["schema"])
                or prepared.packets_hash != digest(prepared.packets)):
            raise ValueError("source_contract_preparation_changed_retry_required")
        registry = prepared.reviewed_lots
        bound = parsed.source_metadata.get("reviewed_lot_registry_sha256")
        if registry is None:
            if bound is not None or prepared.reviewed_lots_digest is not None:
                raise ValueError("reviewed_lot_preparation_changed")
        else:
            from costflow.services.reviewed_contract_lots import ReviewedLotRegistry
            if (type(registry) is not ReviewedLotRegistry
                    or registry.bind_source(parsed.rows, parsed.source_metadata["schema"]) != bound
                    or bound != prepared.reviewed_lots_digest):
                raise ValueError("reviewed_lot_preparation_changed")
            # Recompute all original mapper/dedup evidence under current masters
            # before any source write. Process-local mutated packets are rejected.
            expected_packets = prepare_packets(parsed.rows, parsed.source_metadata["schema"],
                                               **masters, reviewed_lots=registry)
            if digest(expected_packets) != prepared.packets_hash:
                raise ValueError("reviewed_lot_packets_changed")
        packets = prepared.packets
    dictionary = frozenset(r["code"] for r in masters["codes"])
    replacement = await begin_replacement(cur, parsed, user=user)
    if replacement is not None and replacement[1] is None:
        return len(packets)
    contract_ids = [packet["source_contract"]["contract_id"] for packet in packets]
    expected = {
        packet["source_contract"]["contract_id"]: packet["source_identity"] for packet in packets
    }
    await cur.execute(
        "select * from cloud_contract_ledger where id=any(%s::text[]) order by id for update",
        (contract_ids,),
    )
    from .source_contract_changes import contract_owners
    old_owners = {}
    existing = {}
    for old in await cur.fetchall():
        raw = old.get("raw_json") or {}
        raw = json.loads(raw) if isinstance(raw, str) else raw
        if changed_owners is not None:
            old_owners[old["id"]] = contract_owners(old, raw.get("_source_contract") or {})
        identity = (raw.get("_source_contract") or {}).get("source_identity") or raw.get(
            "source_identity"
        )
        if old["org_id"] != user.org_id or identity != expected[old["id"]]:
            raise ValueError("source_contract_existing_identity_collision")
        existing[old["id"]] = (old, raw)
    line_owners = {
        line["line_id"]: packet["source_contract"]["contract_id"]
        for packet in packets
        for line in packet["source_contract"]["details"]
    }
    await cur.execute(
        "select id,org_id,contract_id from cloud_contract_ledger_lines where id=any(%s::text[]) for update",
        (list(line_owners),),
    )
    for old in await cur.fetchall():
        if old["org_id"] != user.org_id or old["contract_id"] != line_owners[old["id"]]:
            raise ValueError("source_contract_existing_line_identity_collision")
    now = datetime.now(UTC).isoformat()
    heads, lines = [], []
    for packet in packets:
        contract = packet["source_contract"]
        cid = contract["contract_id"]
        assessed = assess_source_contract_packet(packet, contract_id=cid, dictionary=dictionary)
        heads.append({
            "id": cid, "org_id": user.org_id, **_source_header_values(packet, assessed.reasons),
            "created_at": now, "updated_at": now, "revision": 1, "is_deleted": 0, "content_hash": "",
            "raw_json": json.dumps({"_source_contract": packet}, ensure_ascii=False, sort_keys=True),
        })
        for line in contract["details"] if assessed.eligible else ():
            lines.append({
                "id": line["line_id"], "org_id": user.org_id, "contract_id": cid,
                "scope_cost_code": line["code"], "split_amount": line["amount_minor"] / 100,
                "project_id": line["project_id"], "created_at": now, "updated_at": now,
                "revision": 1, "is_deleted": 0, "content_hash": "",
                "raw_json": json.dumps({"source_identity": packet["source_identity"],
                                        "source_detail": line}, ensure_ascii=False, sort_keys=True),
            })
    review_changes = []
    if replacement is None and existing:
        held, review_changes = await _protect_source_upserts(
            cur, existing, heads, lines, packets, dictionary, org_id=user.org_id, now=now,
        )
        heads = [row for row in heads if row["id"] not in held]
        lines = [row for row in lines if row["contract_id"] not in held]
        contract_ids = [row["id"] for row in heads]
    head_changes = await _upsert_source_rows(cur, "cloud_contract_ledger", heads)
    changed_rows.extend(row["id"] for row in head_changes)
    # Retire obsolete source-owned details once, not once per source record.
    await cur.execute(
        """update cloud_contract_ledger_lines set is_deleted=1,
        deleted_at=%s,updated_at=%s,revision=revision+1
        where org_id=%s and contract_id=any(%s::text[]) and coalesce(is_deleted,0)=0
        and not(id=any(%s::text[])) returning id,revision,contract_id""",
        (now, now, user.org_id, contract_ids, [line["id"] for line in lines]),
    )
    line_changes = [dict(row) for row in await cur.fetchall()]
    line_changes.extend(await _upsert_source_rows(cur, "cloud_contract_ledger_lines", lines))
    changed_rows.extend(row["contract_id"] for row in line_changes)
    await publish_cascade_line_revisions(cur, head_changes + review_changes, entity_type="contract_ledger")
    await publish_cascade_line_revisions(cur, line_changes, entity_type="contract_ledger_line")
    if changed_owners is not None:
        changed_ids = set(changed_rows)
        by_id = {packet["source_contract"]["contract_id"]: packet for packet in packets}
        for head in heads:
            cid = head["id"]
            if cid in changed_ids:
                changed_owners[cid] = old_owners.get(cid, set()) | contract_owners(head, by_id[cid])
    del heads, lines, head_changes, line_changes
    await finish_replacement(
        cur, replacement, packets, dictionary, user=user, changed_rows=changed_rows
    )
    changed_rows[:] = sorted(set(changed_rows))
    return len(packets)


def _source_header_values(packet, reasons):
    contract = packet["source_contract"]
    display = packet["display"]
    return {
        "contract_name": contract["scope"],
        "contract_no": "", "payment_terms": "", "contract_plan_no": "",
        "contract_plan_name": "", "contract_type": "", "contract_status": "",
        "contract_kind": "", "attachment_url": "", "preview_url": display.get("preview_url", ""), "download_url": "",
        "vendor_id": contract["supplier_key"], "vendor_name": display["vendor_name"],
        "contract_amount": contract["total_minor"] / 100 if contract["total_minor"] is not None else None,
        "signed_date": contract["signed_date"], "remark": " | ".join(reasons),
        "project_id": contract["projects"][0] if len(contract["projects"]) == 1 else "",
        "contracting_method": display["contracting_method"],
        "award_status": "中标" if contract["awarded"] is True else "",
    }


async def _protect_source_upserts(cur, existing, heads, lines, packets, dictionary, *, org_id, now):
    """Keep the effective contract intact when a verified capture conflicts with manual authority."""
    from collections import defaultdict
    from decimal import Decimal

    from psycopg.types.json import Jsonb

    from costflow.services.contract_source_records import assess_source_contract_packet

    def normalized(key, value):
        if key == "contract_amount":
            return Decimal(str(value)) if value is not None else None
        return str(value or "")

    def line_values(project, code, amount):
        return project, code, Decimal(str(amount)) if amount is not None else None

    ids = list(existing)
    incoming_lines = defaultdict(dict)
    stored_lines = defaultdict(dict)
    for line in lines:
        incoming_lines[line["contract_id"]][line["id"]] = line_values(
            line["project_id"], line["scope_cost_code"], line["split_amount"],
        )
    await cur.execute(
        """select id,contract_id,project_id,scope_cost_code,split_amount,raw_json
        from cloud_contract_ledger_lines where org_id=%s and contract_id=any(%s::text[])
          and coalesce(is_deleted,0)=0 order by contract_id,id for update""", (org_id, ids),
    )
    explicit_lines = set()
    for row in await cur.fetchall():
        cid = row["contract_id"]
        stored_lines[cid][row["id"]] = line_values(row["project_id"], row["scope_cost_code"], row["split_amount"])
        raw = json.loads(row["raw_json"] or "{}")
        if not isinstance(raw, dict) or raw.get("user_edited") or "source_detail" not in raw:
            explicit_lines.add(cid)

    await cur.execute(
        """select entity_id,payload->>'field_key' as field from business_mutations
        where entity_type='contract_ledger' and entity_id=any(%s::text[])
          and operation in ('upsert','update') and payload ? 'field_key'""", (ids,),
    )
    manual_fields = defaultdict(set)
    for row in await cur.fetchall():
        manual_fields[row["entity_id"]].add(row["field"])
    await cur.execute(
        """select row_key from cloud_custom_cell_values where org_id=%s and view_key='contract_ledger'
          and column_key='recognized_vendor_id' and coalesce(is_deleted,0)=0 and row_key=any(%s::text[])""", (org_id, ids),
    )
    manual_vendors = {row["row_key"] for row in await cur.fetchall()}
    await cur.execute(
        """select distinct choice.contract_id from cloud_contract_row_overrides r
        cross join lateral jsonb_array_elements_text(coalesce(nullif(r.contract_ids_json,''),'[]')::jsonb) choice(contract_id)
        where r.org_id=%s and coalesce(r.is_deleted,0)=0 and choice.contract_id=any(%s::text[])""", (org_id, ids),
    )
    manual_payments = {row["contract_id"] for row in await cur.fetchall()}

    held, reviews = set(), []
    for head, packet in zip(heads, packets, strict=True):
        cid = head["id"]
        if cid not in existing:
            continue
        old, raw = existing[cid]
        previous = raw.get("_source_contract")
        reasons = set()
        if previous is None or old["is_deleted"]:
            reasons.add("local_contract_identity_requires_review")
        else:
            prior = assess_source_contract_packet(previous, contract_id=cid, dictionary=dictionary)
            baseline = _source_header_values(previous, prior.reasons)
            different = {key for key in baseline if normalized(key, old.get(key)) != normalized(key, head[key])}
            overridden = {key for key in baseline if normalized(key, old.get(key)) != normalized(key, baseline[key])}
            reasons.update(different & (overridden | manual_fields[cid]))
            if "award_status" in different and raw.get("_manual_award_status") is not None:
                reasons.add("award_status")
            if previous["source_contract"]["awarded"] is not True and packet["source_contract"]["awarded"] is True:
                reasons.add("source_award_requires_review")
            old_lines = {line.line_id: line_values(line.project_id, line.code, Decimal(line.amount_minor) / 100)
                         for line in prior.contract.details} if prior.eligible else {}
            details_changed = stored_lines[cid] != incoming_lines[cid]
            if stored_lines[cid] != old_lines or cid in explicit_lines:
                reasons.add("manual_contract_lines")
            if cid in manual_vendors and different & {"vendor_id", "vendor_name"}:
                reasons.add("manual_vendor")
            if cid in manual_payments and (details_changed or different & {"award_status", "project_id", "vendor_id", "contract_amount"}):
                reasons.add("manual_payment_assignment")
        if reasons:
            held.add(cid)
            evidence = {"reasons": sorted(reasons), "incoming_source": packet}
            reviews.append({"id": cid, "raw_json": json.dumps(
                {**raw, "_source_contract_upsert_review": evidence}, ensure_ascii=False, sort_keys=True,
            )})
        else:
            kept = {key: value for key, value in raw.items() if key != "_source_contract_upsert_review"}
            head["raw_json"] = json.dumps({**kept, "_source_contract": packet}, ensure_ascii=False, sort_keys=True)

    if not reviews:
        return held, []
    await cur.execute(
        """update cloud_contract_ledger c set raw_json=i.raw_json, updated_at=%s, revision=c.revision+1
        from jsonb_to_recordset(%s) as i(id text,raw_json text)
        where c.org_id=%s and c.id=i.id and c.raw_json::jsonb is distinct from i.raw_json::jsonb
        returning c.id,c.revision""", (now, Jsonb(reviews), org_id),
    )
    return held, [dict(row) for row in await cur.fetchall()]


async def _upsert_source_rows(cur, table, rows):
    """Bound SQL payloads while keeping the source replacement atomic."""
    from psycopg import sql
    from psycopg.types.json import Jsonb

    if table not in {"cloud_contract_ledger", "cloud_contract_ledger_lines"}:
        raise ValueError("source_contract_table_invalid")
    if not rows:
        return []
    line_table = table == "cloud_contract_ledger_lines"
    fields = tuple(rows[0])
    immutable = {"id", "org_id", "created_at", "revision", "is_deleted"}
    if line_table:
        immutable.add("contract_id")
    updates = [field for field in fields if field not in immutable]
    compared = [field for field in updates if field not in {"updated_at", "raw_json"}]
    columns = sql.SQL(",").join(map(sql.Identifier, fields))
    assignments = sql.SQL(",").join(
        sql.SQL("{}=excluded.{}").format(sql.Identifier(field), sql.Identifier(field))
        for field in updates
    )
    current_values = sql.SQL(",").join(sql.SQL("current.{}").format(sql.Identifier(field)) for field in compared)
    new_values = sql.SQL(",").join(sql.SQL("excluded.{}").format(sql.Identifier(field)) for field in compared)
    statement = sql.SQL("""insert into {table} as current ({columns})
      select {columns} from jsonb_populate_recordset(null::{table},%s)
      on conflict(id) do update set {assignments},revision=current.revision+1,is_deleted=0,deleted_at=null
      where current.org_id=excluded.org_id {owner}
      and (coalesce(current.is_deleted,0)<>0
        or coalesce(nullif(current.raw_json,''),'{{}}')::jsonb is distinct from excluded.raw_json::jsonb
        or ({current_values}) is distinct from ({new_values}))
      returning id,revision{parent}""").format(
        table=sql.Identifier(table), columns=columns, assignments=assignments,
        owner=sql.SQL("and current.contract_id=excluded.contract_id" if line_table else ""),
        current_values=current_values, new_values=new_values,
        parent=sql.SQL(",contract_id" if line_table else ""),
    )
    changed = []
    for offset in range(0, len(rows), 256):
        await cur.execute(statement, (Jsonb(rows[offset:offset + 256]),))
        changed.extend(dict(row) for row in await cur.fetchall())
    return changed


async def refresh_contract_suppliers(cur, *, org_id):
    """Refresh only derived fields under the global contract writer fence.

    Keep the raw SFH record, review proof, line IDs, manual selections and
    contract eligibility intact. Ordinary Excel heads retain their input name.
    """
    from psycopg.types.json import Jsonb

    from costflow.services.contract_matching import ordinary_vendor_ambiguity
    from costflow.services.contract_source_records import source_contract_packet_from_raw
    from costflow.services.supplier_directory import (
        resolve_ordinary_contract_supplier,
        source_contract_supplier,
    )

    from .contract_edit_history import publish_cascade_line_revisions
    from .flow_leaf_projection import _vendor_authority_rows, _vendor_resolver_from_rows

    await cur.execute("""
        select c.id,c.vendor_id,c.vendor_name,c.raw_json,c.revision
        from cloud_contract_ledger c
        where c.org_id=%s and coalesce(c.is_deleted,0)=0
          and not exists (select 1 from cloud_custom_cell_values v where v.org_id=c.org_id
              and v.view_key='contract_ledger' and v.row_key=c.id
              and v.column_key='recognized_vendor_id' and coalesce(v.is_deleted,0)=0)
        order by c.id""", (org_id,))
    heads = await cur.fetchall()
    if not heads:
        return 0
    resolver = _vendor_resolver_from_rows(await _vendor_authority_rows(cur))
    changes = []
    for head in heads:
        raw = head["raw_json"]
        packet = source_contract_packet_from_raw(raw)
        old_id = head["vendor_id"] or ""
        old_name = head["vendor_name"] or ""
        caption = old_name
        evidence = None
        if packet is not None:
            caption, uid, refreshed = source_contract_supplier(head, packet, resolver)
            if refreshed is packet:
                continue
            evidence = refreshed["source_supplier"]
        else:
            ordinary = json.loads(raw or "{}") if isinstance(raw, str) else raw or {}
            if (not old_name or ordinary_vendor_ambiguity(ordinary)
                    or "vendor_id" in (ordinary.get("_manual_contract_fields") or ())):
                continue
            _, uid, _ = resolve_ordinary_contract_supplier(old_name, resolver)
            if uid == old_id:
                continue
        changes.append(dict(id=head["id"], revision=head["revision"], uid=uid, caption=caption,
                            evidence=evidence))
    updated = []
    for offset in range(0, len(changes), 256):
        await cur.execute("""
            with inputs as (
              select * from jsonb_to_recordset(%s::jsonb)
                as t(id text,revision bigint,uid text,caption text,evidence jsonb)
            )
            update cloud_contract_ledger c set vendor_id=t.uid, vendor_name=t.caption,
              raw_json=case when t.evidence is not null then
                jsonb_set(jsonb_set(jsonb_set(c.raw_json::jsonb,'{_source_contract,source_supplier}',t.evidence),
                    '{_source_contract,source_contract,supplier_key}',to_jsonb(t.uid)),
                    '{_source_contract,display,vendor_name}',to_jsonb(t.caption))::text
                else c.raw_json end,revision=c.revision+1,updated_at=now()
            from inputs t where c.id=t.id and c.revision=t.revision and c.org_id=%s and coalesce(c.is_deleted,0)=0
            returning c.id,c.revision""", (Jsonb(changes[offset:offset+256]), org_id))
        updated.extend(await cur.fetchall())
    if len(updated) != len(changes):
        raise RuntimeError("contract supplier authority changed during recognition")
    await publish_cascade_line_revisions(cur, updated, entity_type="contract_ledger")
    return len(updated)
