"""Shared supplier identity and serialization for master imports and refreshes."""

import hashlib
import uuid
from collections import defaultdict

from costflow.project_map import non_supplier_label
from costflow.services.supplier_identity import supplier_resolver, supplier_spelling_key

SUPPLIER_MASTER_LOCK = 0x4346_564D


async def lock_supplier_master(cur):
    # Take this before row/business-revision guards in every writer.
    await cur.execute("select pg_advisory_xact_lock(%s)", (SUPPLIER_MASTER_LOCK,))


async def supplier_import_identities(cur, rows, *, trusted_master_source=False):
    """Keep the stable UID when a file uses a display number or a known name."""
    await cur.execute("select vendor_id,vendor_number,vendor_name,is_deleted,recognition_aliases from cloud_vendor_master "
                      "where org_id=%s order by vendor_id", ("local",))
    masters = [dict(row) for row in await cur.fetchall()]
    by_id = {row["vendor_id"]: row for row in masters}
    numbers = defaultdict(list)
    active = [row for row in masters if not row["is_deleted"]]
    for row in active:
        if number := str(row.get("vendor_number") or "").strip().casefold():
            numbers[number].append(row)
    # Import identity lookup keeps every retained UID; standard-preference recognition is separate.
    # A registered directory owns numbered records. An expense spelling
    # suggestion must never transfer that number to a different master.
    literal = defaultdict(set)
    if trusted_master_source:
        for master in active:
            for value in (master["vendor_name"], *(master.get("recognition_aliases") or [])):
                if alias := str(value or "").strip().casefold():
                    literal[alias].add(master["vendor_id"])
    else:
        resolver = supplier_resolver(active, prefer_standard=False)
    resolved = {}
    created = {}
    imported_numbers = {}
    result = []
    for number, incoming in enumerate(rows, 1):
        name = str(incoming.get("vendor_name") or "").strip()
        source_id = str(incoming.get("vendor_id") or "").strip()
        display_number = str(incoming.get("vendor_number") or (source_id if source_id not in by_id else "")).strip()
        matches = numbers.get(display_number.casefold(), []) if display_number else []
        label = f"supplier_import_row_{incoming.get('source_row', number)}"
        if trusted_master_source and not source_id and not display_number:
            raise ValueError(f"{label}: supplier_source_identifier_required")
        if len(matches) > 1:
            raise ValueError(f"{label}: supplier_number_ambiguous")
        existing = by_id.get(source_id) or (matches[0] if matches else None)
        if existing is not None and matches and existing["vendor_id"] != matches[0]["vendor_id"]:
            raise ValueError(f"{label}: supplier_identity_conflict")
        key = name.casefold()
        if trusted_master_source:
            owners = literal[key]
            if existing is not None:
                if owners and existing["vendor_id"] not in owners:
                    raise ValueError(f"{label}: supplier_name_belongs_to_another_identity")
            elif len(owners) > 1:
                raise ValueError(f"{label}: supplier_name_ambiguous")
            elif owners:
                existing = by_id[next(iter(owners))]
        elif key not in resolved:
            resolved[key] = resolver.resolve(name)
        match = resolved.get(key)
        if match is not None and existing is None:
            if match.state == "ambiguous":
                raise ValueError(f"{label}: supplier_name_ambiguous: {name}")
            if match.state == "suggested":
                raise ValueError(f"{label}: supplier_name_requires_confirmation: {name}")
            existing = by_id.get(match.vendor_id) if match.state == "confirmed" else None
        elif match is not None and match.state == "confirmed" and match.method == "exact_name" and match.vendor_id != existing["vendor_id"]:
            raise ValueError(f"{label}: supplier_name_belongs_to_another_identity")
        if existing is not None:
            identity = existing["vendor_id"]
            display_number = display_number or str(existing.get("vendor_number") or "")
            if match is not None and not source_id and not incoming.get("vendor_number") and match.method != "exact_name":
                name = existing["vendor_name"]  # A scope-only alias does not rename the standard supplier.
        else:
            identity = created.setdefault(display_number.casefold() if trusted_master_source else key,
                                          f"supplier-{uuid.uuid4().hex}")
        if display_number:
            prior = imported_numbers.setdefault(display_number.casefold(), identity)
            if prior != identity:
                raise ValueError(f"{label}: supplier_number_ambiguous")
        result.append((identity, display_number, name))
    return result


async def supplement_refresh_suppliers(cur, job, *, source_key=""):
    """Supplement active Flow payees on a refresh/upgrade, not on a page read."""
    from psycopg.types.json import Jsonb

    await lock_supplier_master(cur)
    await cur.execute("select vendor_id,vendor_number,vendor_name,recognition_aliases,is_supplemental from cloud_vendor_master "
                      "where org_id=%s and coalesce(is_deleted,0)=0 order by vendor_id", ("local",))
    masters = [dict(row) for row in await cur.fetchall()]
    resolver = supplier_resolver(masters, prefer_standard=True)
    exact_names = {str(row["vendor_name"]).strip().casefold() for row in masters}
    # Exact active labels never need supplementation, regardless of eligibility.
    # Eliminate them before probing leaves/manual state. Keep the remaining
    # lookup parameterized and bounded even on a fresh import without statistics.
    exact_labels = sorted({str(row["vendor_name"]).strip() for row in masters})
    await cur.execute(
        """with candidate_sources as materialized (
          select source.source_key,source.record_key,btrim(source.payee) as name
          from source_transactions source where source.org_id=%s and coalesce(source.is_deleted,0)=0
            and (%s='' or source.source_key=%s) and nullif(btrim(source.payee),'') is not null
            and not (btrim(source.payee)=any(%s::text[]))
        )
        select distinct source.name from candidate_sources source
        cross join lateral (
          select 1 from business_flow_projection_leaf_rows leaf
          where leaf.org_id=%s and leaf.is_leaf=true
            and leaf.source_key=source.source_key and leaf.record_key=source.record_key
            and not exists(select 1 from cell_state manual where manual.org_id=leaf.org_id
              and manual.record_id=leaf.record_id and manual."column" in ('recognized_vendor_id','recognized_vendor_name')
              and coalesce(manual.is_user_modified,0)=1 and coalesce(manual.is_deleted,0)=0)
          limit 1
        ) eligible
        order by source.name""", ("local", source_key, source_key, exact_labels, "local"),
    )
    # Keep the bounded eligibility query, but never create a supplier from
    # an unchecked label. The same payee can have different native evidence.
    from costflow.services.supplier_identity import observed_vendor_resolution

    from .vendor_supplier_jobs import _projected_source_rows

    labels = [row["name"] for row in await cur.fetchall()
              if row["name"].casefold() not in exact_names and not non_supplier_label(row["name"])]
    if not labels:
        return []
    sources = await _projected_source_rows(cur, source_key=source_key, source_records=None,
                                           supplement_payees=labels)
    groups = defaultdict(set)
    observations = defaultdict(set)
    for source in sources:
        result = observed_vendor_resolution(source, resolver)
        name = result.vendor_name
        if result.vendor_id or non_supplier_label(name) or name.casefold() in exact_names:
            continue
        key = supplier_spelling_key(name)
        groups[key].add(name)
        observations[key].add(source["payee"].strip())
    changed = []
    changed_names = []
    for key in sorted(groups):
        names = sorted(groups[key])
        raw_names = sorted(observations[key])
        identity = "supplier-auto-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
        await cur.execute(
            """insert into cloud_vendor_master(org_id,vendor_id,vendor_number,vendor_name,
            recognition_aliases,is_supplemental,source,raw_json,created_at,updated_at,revision,is_deleted)
            values('local',%s,'',%s,%s,true,'auto_supplier',%s,now(),now(),1,0)
            on conflict(org_id,vendor_id) do update set is_deleted=0,deleted_at=null,
            updated_at=now(),revision=cloud_vendor_master.revision+1
            where cloud_vendor_master.is_supplemental and coalesce(cloud_vendor_master.is_deleted,0)<>0
            returning vendor_id,vendor_name,revision""",
            (identity, names[0], Jsonb(names), Jsonb({"source_payee_names": raw_names})),
        )
        row = await cur.fetchone()
        if row is None:
            continue
        revision = int(row["revision"])
        await cur.execute(
            """insert into business_revisions(entity_key,revision,entity_type,entity_id,revision_scope,updated_at)
            values(%s,%s,'vendor_master',%s,'row',now()) on conflict(entity_key) do update set
            revision=excluded.revision,updated_at=excluded.updated_at""", (f"vendor_master:{identity}", revision, identity),
        )
        audit_key = f"supplier-refresh:{job['job_id']}:{identity}"
        await cur.execute(
            """insert into business_mutations(audit_id,operation_id,diagnostics_id,user_id,entity_key,
            client_mutation_id,actor_session_id,idempotency_key,operation,entity_type,entity_id,
            base_revision,revision,guard_revisions,payload,impact,authoritative_result,expected_revision,revision_scope,field_key)
            values(%s,%s,%s,'system:supplier-refresh',%s,%s,'',%s,'refresh','vendor_master',%s,
            %s,%s,'{}'::jsonb,%s,'{}'::jsonb,%s,%s,'row','is_supplemental')""",
            (uuid.uuid4().hex, str(job.get("operation_id") or ""), str(job.get("diagnostics_id") or ""),
             f"vendor_master:{identity}", audit_key, audit_key, identity, revision - 1, revision,
             Jsonb({"job_id": job["job_id"], "source_payee_names": raw_names, "action": "created" if revision == 1 else "restored"}),
             Jsonb(dict(row)), revision - 1),
        )
        changed.append(identity)
        changed_names.extend(raw_names)
    if changed:
        # Only matching raw names need recomputation; source/flow amounts stay intact.
        await cur.execute(
            """update business_vendor_resolution_rows set recognition_schema_version=''
            where org_id=%s and raw_payee=any(%s)
            returning source_key,record_key""",
            ("local", changed_names),
        )
        job["_supplemented_source_records"] = [dict(row) for row in await cur.fetchall()]
    return changed
