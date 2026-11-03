"""Atomic financial publication without copying unchanged project bodies."""

import hashlib
import json

from psycopg.types.json import Jsonb

from .change_events import canonical_content_hash
from .postgres_bulk import execute_values

REFERENCE_HASH_SCHEMA = "project_refs.v1"


def _carry_forward_after_retirement(prior, prepared, retired_project_ids):
    """Keep immutable prior versions but omit reviewed old owners from a new map.

    The caller must publish a freshly calculated canonical project in this
    generation. Merely hiding an old owner without a replacement is forbidden.
    """
    retired = set(retired_project_ids)
    if retired:
        if (not (prepared.copy_forward or getattr(prepared, "project_ids", ()))
                or not prepared.values_by_project
                or not retired.issubset(prior)
                or retired.intersection(prepared.values_by_project)):
            raise RuntimeError("legacy project retirement lacks a replacement publication")
    return {project_id: entry for project_id, entry in prior.items()
            if project_id not in retired}


def reference_content_hash(entries):
    return canonical_content_hash({"schema": REFERENCE_HASH_SCHEMA, "projects": [
        {"project_id": project, "financial_revision": entries[project]["financial_revision"],
         "financial_hash": entries[project]["financial_hash"],
         "presentation_hash": entries[project].get("presentation_hash")}
        for project in sorted(entries)]})


async def _load_prior_values(cur, org_id, output_revision, prior, projects):
    selected = sorted(set(projects) & prior.keys())
    if not selected:
        return
    await cur.execute("select publication.project_id,version.values as base_values,presentation.values as presentation_values,"
        "business_project_financial_display(version.values,presentation.values) as values "
        "from business_project_financial_publications publication join business_project_financial_versions version "
        "using(org_id,project_id,financial_revision) left join business_project_financial_presentations presentation "
        "on presentation.org_id=publication.org_id and presentation.content_hash=publication.presentation_hash "
        "where publication.org_id=%s and publication.output_revision=%s and publication.project_id=any(%s::text[])",
        (org_id, output_revision, selected))
    rows = await cur.fetchall()
    if len(rows) != len(selected):
        raise RuntimeError("financial version baseline is incomplete")
    for row in rows:
        entry = prior[row["project_id"]]
        if canonical_content_hash(row["base_values"]) != entry["financial_hash"]:
            raise RuntimeError("financial version body hash mismatch")
        if entry.get("presentation_hash") is not None and (
                row["presentation_values"] is None
                or canonical_content_hash(row["presentation_values"]) != entry["presentation_hash"]):
            raise RuntimeError("financial presentation body hash mismatch")
        entry["values"] = row["values"]


async def publish_versions(cur, *, job_id, prepared, seals, current_revision, output_revision,
                           retired_project_ids=()):
    org_id = "local"
    await cur.execute("select storage_schema,row_count,content_hash,content_hash_schema from business_project_rollup_outputs "
                      "where output_revision=%s", (current_revision,))
    prior_output = await cur.fetchone()
    prior = {}
    new_versions, new_seals, presentations = [], {}, {}
    if prior_output and prior_output["storage_schema"] == "project_versions.v1":
        await cur.execute("select publication.project_id,publication.financial_revision,publication.input_hash,"
            "publication.presentation_hash,version.content_hash as financial_hash "
            "from business_project_financial_publications publication join business_project_financial_versions version "
            "using(org_id,project_id,financial_revision) "
            "where publication.org_id=%s and output_revision=%s",
            (org_id, current_revision))
        prior = {row["project_id"]: dict(row) for row in await cur.fetchall()}
        await _load_prior_values(cur, org_id, current_revision, prior,
            prior if prior_output["content_hash_schema"] == "project_values.v1" else prepared.values_by_project)
    elif current_revision:
        # One-time conversion of the latest old output; old historical rows stay
        # untouched. Subsequent publications copy only the small version map.
        await cur.execute("select project_id,values,input_proof,input_hash from business_project_financial_snapshot_read "
                          "where org_id=%s and output_revision=%s", (org_id, current_revision))
        for row in await cur.fetchall():
            entry = dict(row)
            entry["financial_revision"] = int(entry["values"].get("financial_output_revision") or current_revision)
            _collect_seal(new_seals, entry.get("input_proof"), entry.get("input_hash"))
            new_versions.append(entry)
            prior[entry["project_id"]] = entry
    if (prepared.copy_forward and prior_output is None) or (prior_output and len(prior) != prior_output["row_count"]):
        raise RuntimeError("financial version copy-forward requires a complete prior output")
    if prior_output:
        if prior_output["content_hash_schema"] == REFERENCE_HASH_SCHEMA:
            digest = reference_content_hash(prior)
        else:
            digest = canonical_content_hash([{"project_id": key, "values": prior[key]["values"]} for key in sorted(prior)])
        if digest != prior_output["content_hash"]:
            raise RuntimeError("financial version baseline content hash mismatch")
    # Validate historical bytes before adding the explicit independent version.
    # Older snapshots legitimately lack this field; their stored hash remains
    # authoritative and their immutable history must not be rewritten.
    for entry in new_versions:
        entry["values"] = {**entry["values"], "financial_output_revision": entry["financial_revision"]}
        entry["financial_hash"] = canonical_content_hash(_financial_body(entry["values"]))
        presentation = _presentation(entry["values"])
        entry["presentation_hash"] = canonical_content_hash(presentation)
        presentations[entry["presentation_hash"]] = presentation
    if retired_project_ids:
        merged = _carry_forward_after_retirement(prior, prepared, retired_project_ids)
    else:
        merged = dict(prior) if prepared.project_ids or prepared.copy_forward else {}
    for project_id, computed in prepared.values_by_project.items():
        previous = prior.get(project_id)
        same = previous is not None and _business_values(previous["values"]) == _business_values(computed)
        if not prepared.financial_changed and not same:
            raise RuntimeError("note-only publication changed financial facts")
        revision = previous["financial_revision"] if same else output_revision
        values = {**computed, "financial_output_revision": revision}
        seal = (seals or {}).get(project_id)
        proof, input_hash = (seal["proof"], seal["hash"]) if seal else (None, None)
        _collect_seal(new_seals, proof, input_hash)
        entry = {"project_id": project_id, "financial_revision": revision, "values": values,
                 "input_proof": proof, "input_hash": input_hash,
                 "financial_hash": previous["financial_hash"] if same else canonical_content_hash(_financial_body(values))}
        presentation = _presentation(values)
        entry["presentation_hash"] = canonical_content_hash(presentation)
        presentations[entry["presentation_hash"]] = presentation
        if not same:
            new_versions.append(entry)
        merged[project_id] = entry
    await _insert_batches(cur, "insert into business_project_financial_seals(org_id,input_hash,input_proof) values{values} "
        "on conflict(org_id,input_hash) do nothing", [(org_id, digest, Jsonb(proof, dumps=lambda value, raw=raw: raw)) for digest, (proof, raw) in new_seals.items()], 3)
    await _insert_batches(cur, "insert into business_project_financial_versions "
        "(org_id,project_id,financial_revision,values,input_proof,input_hash,content_hash) values{values}",
        [(org_id, entry["project_id"], entry["financial_revision"], Jsonb(_financial_body(entry["values"])),
          Jsonb(entry["input_proof"], dumps=lambda value, raw=new_seals[entry["input_hash"]][1]: raw)
          if entry.get("input_proof") is not None else None,
          entry.get("input_hash"), entry["financial_hash"]) for entry in new_versions], 7)
    # Immutable mappings contain no financial body. Heads only change for
    # changed financial versions; proof-only publication uses its seal reference.
    mappings, heads = [], []
    for project_id in sorted(merged):
        entry = merged[project_id]
        mappings.append((org_id, output_revision, project_id, entry["financial_revision"], entry.get("input_hash"),
                         entry.get("presentation_hash")))
        if (not prior_output or prior_output["storage_schema"] != "project_versions.v1"
                or project_id not in prior or prior[project_id]["financial_revision"] != entry["financial_revision"]):
            heads.append((org_id, project_id, entry["financial_revision"]))
    await _insert_batches(cur, "insert into business_project_financial_presentations(org_id,content_hash,values) values{values} "
        "on conflict(org_id,content_hash) do nothing",
        [(org_id, digest, Jsonb(value)) for digest, value in presentations.items()], 3)
    await _insert_batches(cur, "insert into business_project_financial_publications "
        "(org_id,output_revision,project_id,financial_revision,input_hash,presentation_hash) values{values}", mappings, 6)
    await _insert_batches(cur, "insert into business_project_financial_heads(org_id,project_id,financial_revision) values{values} "
        "on conflict(org_id,project_id) do update set financial_revision=excluded.financial_revision "
        "where business_project_financial_heads.financial_revision<>excluded.financial_revision", heads, 3)
    await cur.execute("delete from business_project_financial_heads where org_id=%s and project_id<>all(%s::text[])",
                      (org_id, sorted(merged)))
    digest = reference_content_hash(merged)
    await cur.execute("update business_projection_revisions set revision=%s,updated_at=now() "
        "where projection_key='project_rollup' and revision=%s", (output_revision, current_revision))
    if cur.rowcount != 1:
        raise RuntimeError("stale financial publication cannot advance the current pointer")
    await cur.execute("insert into business_project_rollup_outputs "
        "(output_revision,job_id,job_type,project_ids,row_count,content_hash,storage_schema,content_hash_schema) "
        "values(%s,%s,'recalculate_project_rollups',%s,%s,%s,'project_versions.v1','project_refs.v1')",
        (output_revision, job_id, Jsonb(sorted(merged)), len(merged), digest))
    return len(merged)


def _business_values(values):
    return {key: value for key, value in _financial_body(values).items() if key != "financial_output_revision"}


_NOTE_FIELDS = frozenset({"pending_remark", "pending_remark_override_value", "pending_remark_override_revision"})


def _financial_body(values):
    body = {key: value for key, value in values.items() if key != "summary_pending_cost_note"}
    if isinstance(body.get("financial_by_cost_code"), list):
        body["financial_by_cost_code"] = [
            {key: value for key, value in fact.items() if key not in _NOTE_FIELDS}
            for fact in body["financial_by_cost_code"]]
    return body


def _presentation(values):
    return {
        "summary": {key: values[key] for key in ("summary_pending_cost_note",) if key in values},
        "cost_codes": {str(index): {key: value for key, value in fact.items() if key in _NOTE_FIELDS}
                       for index, fact in enumerate(values.get("financial_by_cost_code", []))
                       if any(key in fact for key in _NOTE_FIELDS)},
    }


def _collect_seal(seals, proof, digest):
    if proof is None and digest is None:
        return
    if not isinstance(proof, dict):
        raise RuntimeError("financial publication seal is invalid")
    encoded = json.dumps(proof, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if hashlib.sha256(encoded.encode("utf-8")).hexdigest() != digest:
        raise RuntimeError("financial publication seal is invalid")
    seals[digest] = (proof, encoded)


async def _insert_batches(cur, query, rows, width):
    template = "(" + ",".join(["%s"] * width) + ")"
    for start in range(0, len(rows), 100):
        await execute_values(cur, query, rows[start:start + 100], template=template)
