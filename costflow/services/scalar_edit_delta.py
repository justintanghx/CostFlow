"""Verify committed scalar patches without treating a partial view as complete."""

import hashlib
import json
import math
import re
from dataclasses import dataclass, replace

from .flow_row_store import FlowValueDict, FlowValueList, freeze_flow_value


class ScalarDeltaBaseMismatch(ValueError):
    """The verified cache is not the baseline named by this committed event."""


@dataclass(frozen=True)
class FinancialCandidate:
    org_id: str
    project_id: str
    base_value_hash: str
    target_value_hash: str
    values: FlowValueDict
    presentation_leaf: FlowValueDict | None = None
    presentation_authority: FlowValueDict | None = None
    ledger_comparison_delta: FlowValueDict | None = None
    ledger_comparisons: FlowValueList | None = None
    project_leaves: FlowValueList | None = None
    source_records: FlowValueList | None = None
    flow_identity: FlowValueDict | None = None
    supplier_masters: FlowValueList | None = None
    authority: FlowValueDict | None = None
    project_facts: FlowValueDict | None = None
    metadata_changes: FlowValueDict | None = None
    content_index: object | None = None
    project_store: object | None = None


def value_hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def assemble_scalar_project_candidate(candidate, item, payload):
    """Assemble complete display inputs, still awaiting the committed root check.

    No content hash is manufactured here and no cache is activated. The full
    snapshot's old manifest must not be attached to these changed values.
    """
    binding = item.get("project_binding")
    if binding is None:
        return candidate
    from datetime import datetime

    if (not isinstance(binding, dict) or binding.get("schema_version") != "project_scalar_binding.v1"
            or binding.get("project_id") != candidate.project_id
            or any(type(binding.get(key)) is not int or binding[key] < 1 for key in ("project_revision", "flow_revision"))
            or not isinstance(binding.get("generated_at"), str)):
        raise ValueError("scalar project publication binding is invalid")
    if datetime.fromisoformat(binding["generated_at"]).utcoffset() is None:
        raise ValueError("scalar project publication time requires a timezone")
    if any(getattr(candidate, name) is None for name in
           ("project_leaves", "source_records", "flow_identity", "supplier_masters", "authority")):
        raise ScalarDeltaBaseMismatch("scalar project candidate inputs are incomplete")
    if (payload.get("org_id") != candidate.org_id or payload.get("project_id") != candidate.project_id
            or payload.get("schema_version") != "project_facts.v3"):
        raise ValueError("scalar project candidate scope is invalid")
    revision, flow_revision = binding["project_revision"], binding["flow_revision"]
    components = payload["component_revisions"]
    if revision < components["project_rollup"] or flow_revision < components.get("flow", 0):
        raise ScalarDeltaBaseMismatch("scalar project publication is older than its cached baseline")
    if candidate.flow_identity["flow_projection_revision"] != str(flow_revision):
        raise ValueError("scalar project publication FLOW identity disagrees")
    financial_rows = payload["scope"]["project_financial_rows"]
    if len(financial_rows) != 1 or financial_rows[0]["project_id"] != candidate.project_id:
        raise ValueError("scalar project financial scope is invalid")
    native = payload["presentation_context"]["native"]
    if native.get("financial_metadata_schema") != "project_values.v1":
        raise ScalarDeltaBaseMismatch("scalar project metadata is not canonical")
    from .project_bucket_hash import advance_project_edit_metadata, project_edit_metadata

    base_metadata = project_edit_metadata(payload)
    metadata_changes = None
    if base_metadata is not None:
        try:
            metadata_changes = advance_project_edit_metadata(base_metadata, binding, project_id=candidate.project_id,
                record_count_delta=item["flow_identity_delta"]["record_count_delta"])
        except ValueError as exc:
            raise ScalarDeltaBaseMismatch("scalar project metadata baseline cannot advance") from exc
        if metadata_changes["flow_identity"] != candidate.flow_identity:
            raise ValueError("scalar metadata and leaf-derived FLOW counts disagree")
    components = {**components, "project_rollup": revision, "flow": flow_revision}
    scope = {**payload["scope"], "project_financial_rows": [
        {**financial_rows[0], "output_revision": revision, "values": candidate.values}]}
    if candidate.ledger_comparisons is not None:
        scope.update(ledger_comparisons=candidate.ledger_comparisons,
                     ledger_comparison_hash=candidate.ledger_comparison_delta["target_hash"])
    facts = {**payload, "revision": str(revision), "component_revisions": components,
        "source_records": candidate.source_records, "leaves": candidate.project_leaves,
        "supplier_masters": candidate.supplier_masters, "authority": candidate.authority, "scope": scope,
        "presentation_context": {**payload["presentation_context"], "native": {
            **native, "projection_revision": str(revision), "component_revisions": components,
            "generated_at": binding["generated_at"], "scope_status_flow_identity": candidate.flow_identity}}}
    facts.pop("bucket_manifest", None)
    return replace(candidate, project_facts=freeze_flow_value(facts), metadata_changes=freeze_flow_value(metadata_changes))


def verify_scalar_candidate_content(candidate, item, payload, *, operation_id):
    """Bind the controlled same-project candidate to actual committed nodes."""
    from .project_fact_store import ProjectFactStore

    if not isinstance(payload, ProjectFactStore) or "content_delta" not in item:
        return candidate
    receipt = item["content_delta"]
    # A missed event must be recovered, not applied to a different base.
    if (receipt["base_root"] != payload.bucket_index.root
            or receipt["base_publication_revision"] != payload.publication_revision
            or receipt["base_delta_sequence"] != payload.delta_sequence):
        raise ScalarDeltaBaseMismatch("scalar content receipt follows another cached generation")
    if (item["edited_field"] not in {"split_amount", "recognized_cost_code", "remark", "attributed_contract",
                                      "recognized_vendor_name", "include_in_dynamic"}
            or candidate.project_facts is None or candidate.metadata_changes is None
            or len(item["upserted_leaves"]) != 1 or item["deleted_leaf_ids"]):
        raise ValueError("scalar content verification lacks a complete supported candidate")
    from .project_bucket_hash import (
        _node_changes,
        _project_leaf_node,
        project_comparison_node_changes,
        project_financial_node_changes,
        project_node_key,
        project_supplier_node_changes,
    )

    row_id = item["upserted_leaves"][0]["row_id"]
    position = payload.leaf_positions[row_id]
    facts = candidate.project_facts
    from costflow.constants import UNCATEGORIZED_COST_CODE_BUCKET_ID

    def leaf_nodes(body):
        leaf = body["leaves"][position]
        if leaf["row_id"] != row_id:
            raise ValueError("same-project scalar candidate moved an unrelated leaf")
        source = body["source_records"][leaf["source_index"]]
        identity = (source["source_key"], source["record_key"])
        yield {"row_key": project_node_key("source", *identity), "value": source}
        yield _project_leaf_node(leaf, identity)
        code = leaf["scope_cost_code"]
        code = UNCATEGORIZED_COST_CODE_BUCKET_ID if code == "(unrecognized)" else code
        authority_key = f"detail:{code}:{identity[0]}:{identity[1]}:{row_id}"
        descriptor = body["authority"].get("cost_code", {}).get(authority_key)
        if descriptor is not None:
            yield {"row_key": project_node_key("authority", "cost_code", authority_key), "value": descriptor}
    groups = [candidate.metadata_changes, _node_changes(leaf_nodes(payload), leaf_nodes(facts)),
        project_financial_node_changes(payload["scope"]["project_financial_rows"][0],
                                      facts["scope"]["project_financial_rows"][0])]
    groups.append(project_supplier_node_changes(payload["supplier_masters"], facts["supplier_masters"],
        before_authority=payload["authority"].get("supplier", {}),
        after_authority=facts["authority"].get("supplier", {})))
    if candidate.ledger_comparison_delta is not None:
        groups.append(project_comparison_node_changes(payload["scope"]["ledger_comparisons"], candidate.ledger_comparison_delta))
    index = payload.prepare_content_index(item["content_delta"], operation_id=operation_id,
        publication_revision=payload.publication_revision, delta_sequence=payload.delta_sequence,
        before_nodes=[row for group in groups for row in group["before_nodes"]],
        upserts=[row for group in groups for row in group["upserts"]],
        deletes=[key for group in groups for key in group.get("deletes", ())])
    return replace(candidate, content_index=index,
                   project_store=payload._retain_verified_successor(candidate.project_facts, index, receipt, changed_leaf_id=row_id))


def verified_scalar_delta(authoritative, content_hash, *, client_mutation_id=None):
    delta = authoritative.get("committed_delta")
    if delta is None:
        return None
    if value_hash(authoritative) != content_hash:
        raise ValueError("scalar commit content hash mismatch")
    if (not isinstance(delta, dict) or delta.get("schema_version") != "scalar_edit.v1"
            or not isinstance(delta.get("operation_id"), str) or not delta["operation_id"]
            or not isinstance(delta.get("client_mutation_id"), str) or not delta["client_mutation_id"]
            or client_mutation_id is not None and delta["client_mutation_id"] != client_mutation_id):
        raise ValueError("scalar commit operation identity mismatch")
    publication = delta.get("flow_publication")
    if publication is not None:
        from datetime import datetime

        if (not isinstance(publication, dict) or publication.get("schema_version") != "flow_publication_binding.v1"
                or type(publication.get("output_revision")) is not int or publication["output_revision"] < 1
                or not isinstance(publication.get("generated_at"), str)):
            raise ValueError("scalar FLOW publication binding is invalid")
        try:
            published_at = datetime.fromisoformat(publication["generated_at"])
        except ValueError as exc:
            raise ValueError("scalar FLOW publication timestamp is invalid") from exc
        if published_at.utcoffset() is None:
            raise ValueError("scalar FLOW publication timestamp requires a timezone")
    projects = delta.get("projects")
    if not isinstance(projects, dict) or not 1 <= len(projects) <= 2:
        raise ValueError("scalar commit project scope is invalid")
    for project, item in projects.items():
        if not isinstance(project, str) or not project or not isinstance(item, dict):
            raise ValueError("scalar commit project identity is invalid")
        if "content_delta" in item:
            from .project_bucket_hash import validate_project_content_receipt

            validate_project_content_receipt(item["content_delta"], operation_id=delta["operation_id"])
        if "flow_identity_delta" in item:
            _verify_flow_identity_delta(item["flow_identity_delta"], project)
        if publication is not None and (item.get("flow_identity_delta") or {}).get("target_revision") != str(publication["output_revision"]):
            raise ValueError("scalar FLOW publication revision disagrees with its project")
        if "dictionary_refs" in item:
            refs = item["dictionary_refs"]
            ref = refs.get("cost_code_dict") if isinstance(refs, dict) else None
            digest = ref.get("content_hash") if isinstance(ref, dict) else None
            if (not isinstance(ref, dict) or set(refs) != {"cost_code_dict"}
                    or ref.get("schema_version") != "cost_code_dictionary.v1"
                    or not isinstance(digest, str) or len(digest) != 64
                    or any(char not in "0123456789abcdef" for char in digest)):
                raise ValueError("scalar dictionary content version is invalid")
        if "display_context_refs" in item:
            refs = item["display_context_refs"]
            ref = refs.get("contracts") if isinstance(refs, dict) else None
            digest = ref.get("content_hash") if isinstance(ref, dict) else None
            if (not isinstance(ref, dict) or set(refs) != {"contracts"}
                    or ref.get("schema_version") != "project_contract_context.v1" or ref.get("project_id") != project
                    or not isinstance(digest, str) or len(digest) != 64
                    or any(char not in "0123456789abcdef" for char in digest)):
                raise ValueError("scalar contract context version is invalid")
        if item.get("edited_field") not in {"recognized_cost_code", "recognized_project_name", "split_amount",
                                           "include_in_dynamic", "recognized_vendor_name", "remark", "attributed_contract"}:
            raise ValueError("scalar commit edited field is invalid")
        upserts, deletes = item.get("upserted_leaves"), item.get("deleted_leaf_ids")
        if (not isinstance(upserts, list) or len(upserts) > 1 or not isinstance(deletes, list)
                or len(deletes) > 1 or upserts and deletes
                or any(not isinstance(identity, str) or not identity for identity in deletes)):
            raise ValueError("scalar commit leaf scope is invalid")
        if "flow_footer_delta" in item:
            footer_delta = item["flow_footer_delta"]
            expected_count = int(bool(upserts) and item.get("base_leaf_revision") is None) - len(deletes)
            if (not isinstance(footer_delta, dict)
                    or set(footer_delta) != {"schema_version", "project_id", "flow_amount", "split_amount", "leaf_count_delta"}
                    or footer_delta["schema_version"] != "project_flow_footer_delta.v1"
                    or footer_delta["project_id"] != project
                    or type(footer_delta["leaf_count_delta"]) is not int or footer_delta["leaf_count_delta"] != expected_count
                    or any(not isinstance(footer_delta[key], str)
                           or re.fullmatch(r"-?(?:0|[1-9][0-9]*)\.[0-9]{2}", footer_delta[key]) is None
                           for key in ("flow_amount", "split_amount"))):
                raise ValueError("scalar FLOW footer delta binding is invalid")
        if "flow_rollup_after" in item:
            rollup = item["flow_rollup_after"]
            if rollup is None:
                if upserts:
                    raise ValueError("scalar FLOW rollup omits its edited leaf")
            elif (not isinstance(rollup, dict)
                    or set(rollup) != {"recognized_project_id", "split_amount", "row_count", "output_revision"}
                    or rollup["recognized_project_id"] != project
                    or type(rollup["row_count"]) is not int or rollup["row_count"] < 1
                    or type(rollup["output_revision"]) is not int or rollup["output_revision"] < 1
                    or type(rollup["split_amount"]) not in {int, float} or not math.isfinite(rollup["split_amount"])
                    or publication is None or rollup["output_revision"] > publication["output_revision"]
                    or upserts and rollup["output_revision"] != publication["output_revision"]):
                raise ValueError("scalar FLOW rollup binding is invalid")
        if any(not isinstance(leaf, dict) or leaf.get("project_id") != project
               or not isinstance(leaf.get("row_id"), str) or not leaf["row_id"] for leaf in upserts):
            raise ValueError("scalar commit leaf ownership mismatch")
        if "base_leaf_revision" in item or "target_leaf_revision" in item:
            base, target = item.get("base_leaf_revision"), item.get("target_leaf_revision")
            if (type(target) is not int or target < 1 or base is not None and
                    (type(base) is not int or base < 1 or base >= target)
                    or upserts and upserts[0].get("output_revision") != target):
                raise ValueError("scalar leaf revision transition is invalid")
        if "flow_leaf_change" in item:
            _verify_flow_leaf_change(item, project)
        if "flow_scope_patches" in item:
            from .scalar_flow_delta import verify_scalar_flow_patches

            verify_scalar_flow_patches(item, operation_id=delta["operation_id"], publication=publication, project=project)
        if "presentation_schema" in item or "presentation_leaf" in item:
            display = item.get("presentation_leaf")
            if item.get("presentation_schema") != "project_flow_input.v1":
                raise ValueError("scalar display leaf schema is invalid")
            if deletes:
                if display is not None:
                    raise ValueError("scalar deleted leaf carries another project's display")
            elif (len(upserts) != 1 or not isinstance(display, dict)
                  or display.get("project_id") != project
                  or any(not isinstance(display.get(key), str) or not display[key]
                         for key in ("row_id", "source_key", "record_key"))
                  or any(display.get(key) != upserts[0].get(key)
                         for key in ("row_id", "source_key", "record_key", "output_revision", "split_amount"))
                  or type(display.get("row_revision")) is not int or display["row_revision"] < 1
                  or display["row_revision"] != (upserts[0].get("manual_revision") or upserts[0].get("output_revision"))):
                raise ValueError("scalar display leaf authority mismatch")
            if "presentation_authority" in item:
                _verify_presentation_authority(item["presentation_authority"], display)
        if "financial" in item:
            patch = item["financial"]
            if not isinstance(patch, dict) or patch.get("value_hash_schema") != "project_values.v1":
                raise ValueError("scalar financial patch schema is invalid")
            for key in ("base_value_hash", "target_value_hash"):
                digest = patch.get(key)
                if not isinstance(digest, str) or len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
                    raise ValueError("scalar financial hash identity is invalid")
        if "unchanged_financial_ref" in item:
            ref = item["unchanged_financial_ref"]
            digest = ref.get("value_hash") if isinstance(ref, dict) else None
            if ("financial" in item or not isinstance(ref, dict) or ref.get("value_hash_schema") != "project_values.v1"
                    or type(ref.get("revision")) is not int or ref["revision"] < 1
                    or not isinstance(digest, str) or len(digest) != 64
                    or any(char not in "0123456789abcdef" for char in digest)):
                raise ValueError("unchanged scalar financial reference is invalid")
        if "ledger_comparison_delta" in item:
            _verify_comparison_delta(item["ledger_comparison_delta"], project)
    return delta


def _verify_flow_leaf_change(item, project):
    """Validate an authoritative row image without certifying a complete cache."""
    from .runtime_presentation import PRESENTATION_CONTRACT_VERSION

    change = item["flow_leaf_change"]
    upserts, deletes = item["upserted_leaves"], item["deleted_leaf_ids"]
    row_id = upserts[0]["row_id"] if upserts else deletes[0] if deletes else None
    if (not isinstance(change, dict) or change.get("schema_version") != "flow_leaf_change.v1"
            or change.get("project_id") != project or change.get("row_id") != row_id
            or change.get("normalization_scope") != {"scope_key": project, "project_ids": [project],
                "presentation_contract_version": PRESENTATION_CONTRACT_VERSION}):
        raise ValueError("scalar FLOW image identity is invalid")
    for key in ("base_row_hash", "target_row_hash"):
        digest = change.get(key)
        if digest is not None and (not isinstance(digest, str) or len(digest) != 64
                or any(char not in "0123456789abcdef" for char in digest)):
            raise ValueError("scalar FLOW image hash is invalid")
    if (change.get("base_row_hash") is None) != (item.get("base_leaf_revision") is None):
        raise ValueError("scalar FLOW image baseline is invalid")
    row = change.get("upsert")
    if deletes:
        if row is not None or change.get("target_row_hash") is not None:
            raise ValueError("scalar deleted FLOW image contains destination data")
    elif (not isinstance(row, dict) or row.get("row_key") != row_id
            or not isinstance(row.get("values"), dict)
            or row["values"].get("recognized_project_id") != project
            or row.get("row_revision") != (upserts[0].get("manual_revision") or upserts[0].get("output_revision"))
            or value_hash(row) != change.get("target_row_hash")):
        raise ValueError("scalar FLOW image content or ownership is invalid")


def _verify_comparison_delta(delta, project):
    from decimal import Decimal, InvalidOperation

    if (not isinstance(delta, dict) or delta.get("schema_version") != "ledger_comparison_delta.v1"
            or delta.get("project_id") != project):
        raise ValueError("scalar comparison scope is invalid")
    for key in ("base_hash", "target_hash"):
        digest = delta.get(key)
        if not isinstance(digest, str) or len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            raise ValueError("scalar comparison hash is invalid")
    identities = set()
    for action in ("upserts", "deletes"):
        rows = delta.get(action)
        if not isinstance(rows, list):
            raise ValueError("scalar comparison changes are invalid")
        for row in rows:
            if (not isinstance(row, dict) or row.get("row_kind") not in {"flow", "off_process"}
                    or not isinstance(row.get("row_id"), str) or not row["row_id"]):
                raise ValueError("scalar comparison identity is invalid")
            identity = (row["row_kind"], row["row_id"])
            if identity in identities:
                raise ValueError("scalar comparison changes repeat an identity")
            identities.add(identity)
            if action == "upserts" and (not isinstance(row.get("status"), str) or not row["status"]
                    or not isinstance(row.get("line_refs"), list) or not isinstance(row.get("project_names"), list)
                    or not isinstance(row.get("reason"), str)):
                raise ValueError("scalar comparison annotation is invalid")
            if action == "upserts":
                for key in ("ledger_amount", "flow_amount"):
                    if key not in row or row[key] is not None and not isinstance(row[key], str):
                        raise ValueError("scalar comparison money representation is invalid")
                    if row[key] is not None:
                        try:
                            finite = Decimal(row[key]).is_finite()
                        except InvalidOperation:
                            finite = False
                        if not finite:
                            raise ValueError("scalar comparison money must be finite")


def require_scalar_leaf_base(payload, item):
    """Fence delayed ACK/SSE even when financial values did not change."""
    if "base_leaf_revision" not in item or "target_leaf_revision" not in item:
        raise ScalarDeltaBaseMismatch("scalar receipt lacks a leaf baseline")
    identities = [row["row_id"] for row in item["upserted_leaves"]] + item["deleted_leaf_ids"]
    if len(identities) != 1:
        raise ValueError("scalar receipt requires exactly one changed leaf")
    from .project_fact_store import ProjectFactStore

    if isinstance(payload, ProjectFactStore):
        leaves = [payload.leaf(identities[0])] if identities[0] in payload.leaf_positions else []
    else:
        leaves = [row for row in payload.get("leaves", ()) if row.get("row_id") == identities[0]]
    if len(leaves) > 1:
        raise ValueError("cached scalar leaf identity is ambiguous")
    base = item["base_leaf_revision"]
    if base is None:
        if leaves:
            raise ScalarDeltaBaseMismatch("incoming scalar leaf already exists in the cached generation")
        return
    if len(leaves) != 1 or leaves[0].get("output_revision") != base:
        raise ScalarDeltaBaseMismatch("scalar leaf baseline has changed")
    if item["upserted_leaves"]:
        index = leaves[0].get("source_index")
        sources = payload.get("source_records", ())
        if type(index) is not int or not 0 <= index < len(sources):
            raise ValueError("cached scalar source reference is invalid")
        if any(sources[index].get(key) != item["upserted_leaves"][0].get(key) for key in ("source_key", "record_key")):
            raise ValueError("scalar leaf changed its immutable source identity")


def apply_scalar_project_leaves(candidate, item, payload):
    """Prepare source-indexed rows without changing the cached project generation."""
    from .project_facts import split_project_flow_values

    if "source_record" not in item:
        return candidate
    if payload.get("leaf_scope") != "all_project_flows.v1":
        raise ScalarDeltaBaseMismatch("scalar project requires the complete leaf baseline")
    require_scalar_leaf_base(payload, item)
    source = item["source_record"]
    if not isinstance(source, dict) or split_project_flow_values(source)[1]:
        raise ValueError("scalar source record contains leaf fields")
    identity = (source.get("source_key"), source.get("record_key"))
    if any(not isinstance(value, str) or not value for value in identity):
        raise ValueError("scalar source record identity is invalid")
    sources = list(payload["source_records"])
    from .project_fact_store import ProjectFactStore

    if isinstance(payload, ProjectFactStore):
        matches = [payload.source_positions[identity]] if identity in payload.source_positions else []
    else:
        matches = [index for index, row in enumerate(sources)
                   if (row.get("source_key"), row.get("record_key")) == identity]
    if len(matches) > 1:
        raise ValueError("scalar cached source identity is duplicated")
    if matches:
        index = matches[0]
        if {key: value for key, value in sources[index].items() if key != "record_project_ids"} != {
                key: value for key, value in source.items() if key != "record_project_ids"}:
            raise ScalarDeltaBaseMismatch("scalar source values differ from the cached generation")
        sources[index] = source
    else:
        index = len(sources)
        sources.append(source)
    rows = list(payload["leaves"])
    changed_id = (item["deleted_leaf_ids"] or [item["upserted_leaves"][0]["row_id"]])[0]
    positions = [position for position, row in enumerate(rows) if row["row_id"] == changed_id]
    if positions and rows[positions[0]]["source_index"] != index:
        raise ValueError("scalar leaf source reference changed identity")
    if item["deleted_leaf_ids"]:
        rows.pop(positions[0])
    else:
        normalized = candidate.presentation_leaf
        if normalized is None:
            raise ScalarDeltaBaseMismatch("scalar normalized project leaf is unavailable")
        actual_source, leaf = split_project_flow_values(normalized)
        if actual_source != source:
            raise ValueError("scalar source record differs from its normalized leaf")
        if "ledger_comparisons" in payload.get("scope", {}):
            leaf.pop("ledger_comparison", None)
        leaf["source_index"] = index
        if positions:
            rows[positions[0]] = leaf
        else:
            rows.append(leaf)
    # Retire unreferenced records; remap only leaves whose source index moved.
    referenced = {row["source_index"] for row in rows}
    indices = {old: new for new, old in enumerate(sorted(referenced))}
    sources = [row for old, row in enumerate(sources) if old in referenced]
    rows = [row if indices[row["source_index"]] == row["source_index"] else
            {**row, "source_index": indices[row["source_index"]]} for row in rows]
    return replace(candidate, project_leaves=freeze_flow_value(rows), source_records=freeze_flow_value(sources))


def attach_scalar_supplier_masters(candidate, item, payload):
    """Resolve only the changed active supplier, retaining other bound masters."""
    if candidate.project_leaves is None:
        return candidate
    masters = {}
    for row in payload.get("supplier_masters", ()):
        identity = row.get("vendor_id")
        if not isinstance(identity, str) or not identity or identity in masters:
            raise ValueError("scalar supplier baseline has invalid identities")
        masters[identity] = row
    needs_patch = item.get("edited_field") in {"recognized_vendor_name", "recognized_project_name", "include_in_dynamic"}
    patch = item.get("supplier_master_delta")
    if needs_patch and patch is None:
        raise ScalarDeltaBaseMismatch("scalar supplier master receipt is unavailable")
    if patch is not None:
        leaf = candidate.presentation_leaf
        expected = [leaf["vendor_id"]] if leaf and leaf.get("vendor_id") and leaf.get("include_in_dynamic") == "yes" else []
        if (not isinstance(patch, dict) or patch.get("schema_version") != "project_supplier_delta.v1"
                or patch.get("checked_vendor_ids") != expected or not isinstance(patch.get("masters"), list)):
            raise ValueError("scalar supplier receipt differs from the changed active leaf")
        checked = set()
        for identity in expected:
            masters.pop(identity, None)  # An explicitly absent/retired master must not survive.
        for row in patch["masters"]:
            identity = row.get("vendor_id") if isinstance(row, dict) else None
            if identity not in expected or identity in checked:
                raise ValueError("scalar supplier receipt contains an unrelated or duplicate master")
            checked.add(identity)
            masters[identity] = row
    active = {row.get("vendor_id") for row in candidate.project_leaves if row.get("include_in_dynamic") == "yes"}
    return replace(candidate, supplier_masters=freeze_flow_value([masters[key] for key in sorted(masters) if key in active]))


def attach_scalar_project_authority(candidate, item, payload):
    """Replace server-issued routes for the changed row and supplier groups."""
    if candidate.project_leaves is None or candidate.supplier_masters is None:
        return candidate
    from costflow.constants import UNCATEGORIZED_COST_CODE_BUCKET_ID

    from .project_fact_views import _scope_cost_code

    authority = {key: dict(section) for key, section in payload.get("authority", {}).items()}
    cost_code = authority.setdefault("cost_code", {})
    headers = item.get("scope_header_authority")
    if headers is not None:
        key = f"scope:{UNCATEGORIZED_COST_CODE_BUCKET_ID}"
        if not isinstance(headers, dict) or set(headers) != {key}:
            raise ValueError("scalar scope header identity is invalid")
        descriptor = headers[key]
        if (not isinstance(descriptor, dict) or descriptor != {"entity_type": "projection_row", "entity_id": key,
                "row_revision": 0, "field_revisions": {}, "editable_fields": [], "field_mutations": {}, "row_actions": {}}):
            raise ValueError("scalar unrecognized scope header must remain read-only")
        cost_code[key] = descriptor
    leaf_id = (item["deleted_leaf_ids"] or [item["upserted_leaves"][0]["row_id"]])[0]
    old = [row for row in payload["leaves"] if row["row_id"] == leaf_id]
    if len(old) > 1:
        raise ValueError("scalar authority baseline repeats its leaf")
    if old:
        leaf = old[0]
        source = payload["source_records"][leaf["source_index"]]
        code = leaf["scope_cost_code"]
        code = UNCATEGORIZED_COST_CODE_BUCKET_ID if code == "(unrecognized)" else code
        key = f"detail:{code}:{source['source_key']}:{source['record_key']}:{leaf_id}"
        previous = cost_code.pop(key, None)
        if leaf.get("include_in_dynamic") == "yes" and previous is None:
            raise ScalarDeltaBaseMismatch("scalar authority baseline lacks the visible leaf")
    current = candidate.presentation_leaf
    if current and current.get("include_in_dynamic") == "yes":
        binding = candidate.presentation_authority
        _verify_presentation_authority(binding, current)
        entries = {row["code"]: row for row in payload["scope"].get("cost_code_rows", ())}
        code = _scope_cost_code(current.get("recognized_cost_code") or current.get("cost_code") or "", entries)
        code = UNCATEGORIZED_COST_CODE_BUCKET_ID if code == "(unrecognized)" else code
        expected_key = f"detail:{code}:{current['source_key']}:{current['record_key']}:{leaf_id}"
        if binding["row_key"] != expected_key or expected_key in cost_code:
            raise ValueError("scalar authority row key conflicts with its canonical leaf")
        cost_code[expected_key] = binding["descriptor"]
    suppliers = authority.setdefault("supplier", {})
    patch = item.get("supplier_master_delta")
    if patch is not None:
        incoming = patch.get("authority")
        if not isinstance(incoming, dict):
            raise ScalarDeltaBaseMismatch("scalar supplier authority is unavailable")
        for identity in patch["checked_vendor_ids"]:
            suppliers.pop(identity, None)
            suppliers.pop(f"supplier:master:{identity}", None)
        required = set()
        for master in patch["masters"]:
            identity = master["vendor_id"]
            key = f"supplier:master:{identity}"
            required.update((key, identity))
            descriptor = incoming.get(key)
            if (not isinstance(descriptor, dict) or descriptor != incoming.get(identity)
                    or descriptor.get("entity_type") != "vendor_master" or descriptor.get("entity_id") != identity
                    or descriptor.get("row_revision") != master["revision"]):
                raise ValueError("scalar supplier authority differs from the committed master")
            fields = {"vendor_id", "supplier_name", "vendor_scope_of_work", "vendor_scope_cost_codes"}
            mutations = descriptor.get("field_mutations", {})
            revisions = descriptor.get("field_revisions", {})
            if (set(descriptor.get("editable_fields", ())) != fields or mutations.keys() != fields
                    or revisions.keys() != fields or any(revisions[field] != master["revision"] for field in fields)):
                raise ValueError("scalar supplier authority fields are invalid")
            for field, route in mutations.items():
                if (route.get("entity_type") != "vendor_master" or route.get("entity_id") != identity
                        or route.get("field_key") != field or route.get("expected_revision") != master["revision"]
                        or route.get("operation") != "upsert" or route.get("revision_scope") != "row"
                        or route.get("payload") != {"field_key": field}):
                    raise ValueError("scalar supplier authority route is invalid")
        if incoming.keys() != required:
            raise ValueError("scalar supplier authority contains unrelated routes")
        suppliers.update(incoming)
    retained = {key for master in candidate.supplier_masters for key in (master["vendor_id"], f"supplier:master:{master['vendor_id']}")}
    authority["supplier"] = {key: descriptor for key, descriptor in suppliers.items() if key in retained}
    if authority["supplier"].keys() != retained:
        raise ScalarDeltaBaseMismatch("scalar supplier authority baseline is incomplete")
    return replace(candidate, authority=freeze_flow_value(authority))


def _verify_flow_identity_delta(patch, project):
    revision = patch.get("target_revision") if isinstance(patch, dict) else None
    change = patch.get("record_count_delta") if isinstance(patch, dict) else None
    if (not isinstance(patch, dict) or patch.get("schema_version") != "project_flow_identity_delta.v1"
            or patch.get("project_id") != project or type(change) is not int or change not in {-1, 0, 1}
            or not isinstance(revision, str) or not revision.isascii() or not revision.isdecimal()
            or int(revision) <= 0 or str(int(revision)) != revision):
        raise ValueError("scalar FLOW identity delta is invalid")
    return revision, change


def attach_scalar_flow_identity(candidate, item, payload):
    """Bind distinct source counts to the committed project leaf candidate."""
    patch = item.get("flow_identity_delta")
    if patch is None or candidate.project_leaves is None or candidate.source_records is None:
        return candidate
    revision, change = _verify_flow_identity_delta(patch, candidate.project_id)
    identity = (payload.get("presentation_context") or {}).get("native", {}).get("scope_status_flow_identity")
    if not isinstance(identity, dict):
        raise ScalarDeltaBaseMismatch("scalar project lacks a FLOW count baseline")
    if identity.get("scope_key") != candidate.project_id or identity.get("authorized_project_ids") != [candidate.project_id]:
        raise ValueError("scalar FLOW count baseline is outside the project")

    def count(sources, rows):
        identities = set()
        for row in rows:
            if row.get("is_off_process"):
                continue
            index = row.get("source_index")
            if type(index) is not int or not 0 <= index < len(sources):
                raise ValueError("scalar FLOW count source reference is invalid")
            identities.add((sources[index]["source_key"], sources[index]["record_key"]))
        return len(identities)

    before = count(payload["source_records"], payload["leaves"])
    if type(identity.get("flow_count")) is not int or identity["flow_count"] != before:
        raise ScalarDeltaBaseMismatch("scalar FLOW count differs from the complete baseline")
    target_count = count(candidate.source_records, candidate.project_leaves)
    if target_count != before + change:
        raise ValueError("scalar FLOW count delta differs from the leaf change")
    if int(revision) <= int(identity["flow_projection_revision"]):
        raise ScalarDeltaBaseMismatch("scalar FLOW count baseline has advanced")
    return replace(candidate, flow_identity=freeze_flow_value({**identity,
        "flow_count": target_count, "flow_projection_revision": revision}))


def apply_comparison_delta(rows, delta):
    from .financial_ledger import comparison_content_hash

    if comparison_content_hash(rows) != delta["base_hash"]:
        raise ScalarDeltaBaseMismatch("scalar comparison baseline content mismatch")
    current = {(row["row_kind"], row["row_id"]): row for row in rows}
    if len(current) != len(rows):
        raise ValueError("scalar comparison baseline repeats an identity")
    for row in delta["deletes"]:
        if current.pop((row["row_kind"], row["row_id"]), None) is None:
            raise ValueError("scalar comparison deletion is absent from its baseline")
    for row in delta["upserts"]:
        current[(row["row_kind"], row["row_id"])] = row
    candidate = [current[key] for key in sorted(current)]
    if comparison_content_hash(candidate) != delta["target_hash"]:
        raise ValueError("scalar comparison target hash mismatch")
    return freeze_flow_value(candidate)


def retain_financial_values(base, reference, *, org_id, project_id):
    """Retain only the exact financial generation named by a display-only ACK."""
    if (not isinstance(base, dict) or base.get("summary_project_id") != project_id
            or base.get("financial_output_revision") != reference["revision"]
            or value_hash(base) != reference["value_hash"]):
        raise ScalarDeltaBaseMismatch("unchanged scalar financial generation mismatch")
    return FinancialCandidate(org_id, project_id, reference["value_hash"], reference["value_hash"], freeze_flow_value(base))


def attach_scalar_presentation(candidate, item, scope):
    """Bind final labels and current ledger annotation to a verified candidate.

    Scope dictionaries/contracts must already match the receipt's content refs.
    This prepares one row; it does not activate an incomplete project snapshot.
    """
    if "ledger_comparison_delta" in item:
        changes = item["ledger_comparison_delta"]
        if changes["base_hash"] != scope.get("ledger_comparison_hash") or "ledger_comparisons" not in scope:
            raise ScalarDeltaBaseMismatch("scalar comparison baseline has changed")
        candidate = replace(candidate, ledger_comparison_delta=freeze_flow_value(changes),
                            ledger_comparisons=apply_comparison_delta(scope["ledger_comparisons"], changes))
    if "normalized_presentation_leaf" not in item:
        return candidate
    normalized = item["normalized_presentation_leaf"]
    if item["deleted_leaf_ids"]:
        if normalized is not None:
            raise ValueError("deleted leaf carries destination display values")
        return candidate
    if not isinstance(normalized, dict) or not isinstance(item.get("presentation_leaf"), dict):
        raise ValueError("scalar normalized display is missing")
    annotation = normalized.get("ledger_comparison")
    if (not isinstance(annotation, dict) or annotation and
            (annotation.get("row_kind") != "flow" or annotation.get("row_id") != item["presentation_leaf"]["row_id"])):
        raise ValueError("scalar ledger annotation belongs to another leaf")
    if candidate.ledger_comparison_delta is not None:
        identity = ("flow", item["presentation_leaf"]["row_id"])
        for row in candidate.ledger_comparison_delta["upserts"]:
            if (row["row_kind"], row["row_id"]) == identity and row != annotation:
                raise ValueError("scalar display and comparison delta disagree")
        if any((row["row_kind"], row["row_id"]) == identity for row in candidate.ledger_comparison_delta["deletes"]) and annotation:
            raise ValueError("scalar display retains a deleted comparison")
    from .project_fact_views import normalize_project_flow_input, project_contract_entries

    expected = normalize_project_flow_input(item["presentation_leaf"],
        entries={row["code"]: row for row in scope.get("cost_code_rows", ())},
        contract_entries=project_contract_entries(scope.get("contract_rows", ())),
        ledger_annotations={("flow", item["presentation_leaf"]["row_id"]): annotation})
    if expected != normalized:
        raise ValueError("scalar normalized display disagrees with its authority inputs")
    _verify_presentation_authority(item.get("presentation_authority"), normalized)
    return replace(candidate, presentation_leaf=freeze_flow_value(normalized),
                   presentation_authority=freeze_flow_value(item["presentation_authority"]))


def _verify_presentation_authority(authority, display):
    if display is None:
        if authority is not None:
            raise ValueError("deleted leaf carries destination edit authority")
        return
    if (not isinstance(authority, dict) or authority.get("schema_version") != "project_leaf_authority.v1"
            or not isinstance(authority.get("row_key"), str) or not authority["row_key"]):
        raise ValueError("scalar presentation edit schema is invalid")
    descriptor = authority.get("descriptor")
    if (not isinstance(descriptor, dict) or descriptor.get("entity_type") != "projection_row"
            or descriptor.get("entity_id") != authority["row_key"]
            or descriptor.get("row_revision") != display["row_revision"]):
        raise ValueError("scalar presentation edit identity mismatch")
    mutations, revisions = descriptor.get("field_mutations"), descriptor.get("field_revisions")
    fields = descriptor.get("editable_fields")
    allowed = {"recognized_project_name", "recognized_cost_code", "split_amount", "include_in_dynamic",
               "remark", "recognized_vendor_name", "attributed_contract"}
    if (not isinstance(mutations, dict) or not isinstance(revisions, dict) or not isinstance(fields, list)
            or any(not isinstance(field, str) for field in fields) or len(fields) != len(set(fields))
            or set(fields) != mutations.keys() or set(fields) != revisions.keys() or set(fields) - allowed):
        raise ValueError("scalar presentation edit fields are invalid")
    for field, route in mutations.items():
        if (not isinstance(route, dict) or route.get("entity_type") != "split_row"
                or route.get("entity_id") != display["row_id"] or route.get("field_key") != field
                or route.get("operation") != "update" or route.get("revision_scope") != "row"
                or route.get("expected_revision") != display["row_revision"]
                or revisions[field] != display["row_revision"]
                or not isinstance(route.get("payload"), dict)
                or route["payload"].get("project_id") != display["project_id"]
                or route["payload"].get("row_id") != display["row_id"]):
            raise ValueError("scalar presentation edit route mismatch")


def apply_financial_values(base, patch, *, org_id, project_id):
    """Verify and prepare exact values; no arithmetic or view/cache activation."""
    if (not isinstance(base, dict) or not isinstance(patch, dict) or patch.get("value_hash_schema") != "project_values.v1"
            or base.get("summary_project_id") != project_id):
        raise ValueError("scalar financial scope or schema mismatch")
    if value_hash(base) != patch.get("base_value_hash"):
        raise ScalarDeltaBaseMismatch("scalar financial base hash mismatch")
    if (type(patch.get("base_revision")) is not int or patch["base_revision"] < 1
            or patch["base_revision"] != base.get("financial_output_revision")
            or type(patch.get("target_revision")) is not int
            or patch["target_revision"] < patch["base_revision"]):
        raise ValueError("scalar financial revision mismatch")
    changes, removed_values = patch.get("changed_values"), patch.get("deleted_value_keys")
    if (not isinstance(changes, dict) or "financial_by_cost_code" in changes
            or not isinstance(removed_values, list) or any(not isinstance(key, str) for key in removed_values)
            or len(set(removed_values)) != len(removed_values)
            or any(key not in base or key in changes or key == "financial_by_cost_code" for key in removed_values)):
        raise ValueError("scalar financial value patch is invalid")
    original = base.get("financial_by_cost_code")
    upserts, deleted, positions = patch.get("upserted_cost_facts"), patch.get("deleted_cost_codes"), patch.get("cost_fact_positions")
    if not isinstance(original, list) or not isinstance(upserts, list) or not isinstance(deleted, list) or not isinstance(positions, dict):
        raise ValueError("scalar financial facts patch is invalid")

    def indexed(rows):
        result = {}
        for row in rows:
            code = row.get("cost_code") if isinstance(row, dict) else None
            if not isinstance(code, str) or not code or code in result:
                raise ValueError("scalar financial cost identity is invalid")
            result[code] = row
        return result

    old, new = indexed(original), indexed(upserts)
    if (any(not isinstance(code, str) for code in deleted) or len(set(deleted)) != len(deleted)
            or set(deleted) - old.keys() or set(deleted) & new.keys() or positions.keys() != new.keys()
            or any(type(position) is not int or position < 0 for position in positions.values())
            or len(set(positions.values())) != len(positions)):
        raise ValueError("scalar financial cost positions are invalid")
    removed = set(deleted) | new.keys()
    facts = [row for row in original if row["cost_code"] not in removed]
    for code in sorted(new, key=positions.__getitem__):
        if positions[code] > len(facts):
            raise ValueError("scalar financial cost position is outside the target")
        facts.insert(positions[code], new[code])
    values = {key: value for key, value in base.items() if key not in removed_values}
    values.update(changes)
    values["financial_by_cost_code"] = facts
    if (values.get("summary_project_id") != project_id or values.get("financial_output_revision") != patch["target_revision"]
            or value_hash(values) != patch.get("target_value_hash")):
        raise ValueError("scalar financial target hash or revision mismatch")
    return FinancialCandidate(org_id, project_id, patch["base_value_hash"], patch["target_value_hash"], freeze_flow_value(values))
