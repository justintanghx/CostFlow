"""Versioned, JSON-only project facts shared by publishers and local displays.

The server authorizes and selects the scope before packing. A caller must verify
the externally supplied content hash and project identity before materializing
any rows; a locally generated display hash is never source authority.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
from collections.abc import Mapping
from copy import deepcopy
from datetime import UTC, datetime

SCHEMA_VERSION = "project_facts.v2"
CANONICAL_FINANCIAL_SCHEMA = "project_facts.v3"
# v17: source-bound contract allocations and verified currency eligibility.
COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION = "costflow.project_cost_code_financial_fact.v17"
ASSEMBLER_VERSION = "project_fact_views.v1"
VIEW_KEYS = frozenset({"cost_code", "fee_category", "supplier", "cost_summary_detail", "payment", "cost_summary"})


class ReadModelUnavailable(Exception):
    """An authoritative read cannot safely produce a complete view."""


_LEGACY_SOURCE_FIELDS = frozenset({
    "source_key", "record_key", "record_id", "source_row", "flow_amount", "request_no",
    "flow_type", "flow_status", "flow_reason", "flow_details", "flow_project", "flow_cost_code",
    "payer", "payee", "has_attachment", "attachment_count", "attachment", "remark",
    "include_in_dynamic", "cell_state_revision", "remark_state_revision", "vendor_id", "vendor_name",
    "vendor_state", "vendor_override_revision", "flow_amount_override_revision", "record_project_ids",
})
# These are effective editable values, not immutable source-record fields.
# v1 remains readable, but new publishers keep them on each stable leaf.
_LEAF_VALUE_FIELDS = frozenset({
    "remark", "include_in_dynamic", "cell_state_revision", "remark_state_revision",
    "vendor_id", "vendor_name", "vendor_state", "vendor_override_revision",
})
_SOURCE_FIELDS = _LEGACY_SOURCE_FIELDS - _LEAF_VALUE_FIELDS
_SCOPE_FIELDS = (
    "facts", "contract_displays", "project_budgets_by_code", "ledger_comparison_hash",
    "contract_rows",
)
_PAYMENT_LINE_FIELDS = ("contract_id", "line_id", "line_project_id", "scope_cost_code")


def _json_default(value):
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    return str(value)


def _comparison_index(rows, expected_hash):
    from .financial_ledger import comparison_content_hash

    if not isinstance(rows, list):
        raise ReadModelUnavailable("project comparison baseline must be complete rows")
    indexed = {}
    for row in rows:
        if (not isinstance(row, Mapping) or row.get("row_kind") not in {"flow", "off_process"}
                or not isinstance(row.get("row_id"), str) or not row["row_id"]):
            raise ReadModelUnavailable("project comparison identity is invalid")
        key = (row["row_kind"], row["row_id"])
        if key in indexed:
            raise ReadModelUnavailable("project comparison identity is duplicated")
        indexed[key] = row
    if comparison_content_hash(rows) != expected_hash:
        raise ReadModelUnavailable("project comparison content hash mismatch")
    return indexed


def _flow_comparison_key(flow):
    return ("off_process", flow.get("off_process_id")) if flow.get("is_off_process") else ("flow", flow.get("row_id"))


def project_facts_content_hash(payload: Mapping) -> str:
    # Per-account preferences are independently verified transport overlays.
    # They cannot change the hash of shared project business facts.
    business = {key: value for key, value in payload.items() if key != "preferences"}
    data = json.dumps(business, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      default=_json_default, allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def cost_code_dictionary_ref(rows) -> dict:
    """Content version of the shared dictionary used by project displays."""
    fields = ("code", "description", "desc_zh", "scope_en", "scope_zh", "level", "sort_index")
    selected = [{key: row.get(key) for key in fields} for row in rows]
    identities = [row["code"] for row in selected]
    if any(not isinstance(code, str) or not code for code in identities) or len(set(identities)) != len(identities):
        raise ReadModelUnavailable("project dictionary identity is ambiguous")
    return {"schema_version": "cost_code_dictionary.v1", "content_hash": project_facts_content_hash(
        {"rows": sorted(selected, key=lambda row: row["code"])})}


def project_contract_display_rows(rows, *, project_id: str) -> list[dict]:
    """Detach project display fields from complete server-side contract proof."""
    rows = list(rows)
    if any(not isinstance(row, Mapping) for row in rows):
        raise ReadModelUnavailable("project contract context identity is ambiguous")
    keys = [(str(row.get("contract_id") or ""), str(row.get("line_id") or "")) for row in rows]
    if (not project_id or any(not key[0] for key in keys) or len(set(keys)) != len(keys)
            or any(str(row.get("line_project_id") or row.get("contract_project_id") or "") != project_id for row in rows)):
        raise ReadModelUnavailable("project contract context identity is ambiguous")
    # These are needed to validate a multi-project contract as a whole, but are
    # not part of any one project's authorized display context.
    server_fields = {"contract_raw_json", "physical_lines"}
    return [{key: value for key, value in row.items() if key not in server_fields} for row in rows]


def project_contract_context_ref(rows, *, project_id: str) -> dict:
    """Bind the exact project contract display rows, including effective amounts."""
    rows = project_contract_display_rows(rows, project_id=project_id)
    keys = [(str(row.get("contract_id") or ""), str(row.get("line_id") or "")) for row in rows]
    return {"schema_version": "project_contract_context.v1", "project_id": project_id,
            "content_hash": project_facts_content_hash({"rows": [row for _, row in sorted(zip(keys, rows, strict=True))]})}


def _scoped_paused_payment_lines(rows, project_id):
    """Validate the minimal project-local line bindings for already verified shares."""
    line_ids = set()
    for row in rows:
        if (not isinstance(row, Mapping) or set(row) != set(_PAYMENT_LINE_FIELDS)
                or any(not isinstance(value, str) or not value.strip() for value in row.values())
                or row["line_project_id"] != project_id or row["line_id"] in line_ids):
            raise ReadModelUnavailable("project payment line binding is invalid")
        line_ids.add(row["line_id"])
    return rows


def _pack_paused_payment_lines(rows, flows, project_id):
    from .contract_cost_shares import ContractAllocationError, _allocation_array

    selected = set()
    for flow in flows:
        contract_ids = flow.get("contract_ids") or ()
        if len(contract_ids) <= 1:
            continue
        try:
            shares = _allocation_array(flow.get("contract_allocations_json"))
        except ContractAllocationError as exc:
            raise ReadModelUnavailable(str(exc)) from exc
        for share in shares:
            if not isinstance(share, Mapping) or not isinstance(share.get("contract_id"), str):
                raise ReadModelUnavailable("project payment line binding is invalid")
            lines = share.get("contract_line_ids")
            if not isinstance(lines, (list, tuple)) or any(not isinstance(line, str) for line in lines):
                raise ReadModelUnavailable("project payment line binding is invalid")
            selected.update((share["contract_id"], line_id) for line_id in lines)
    bindings = [
        {**{key: row.get(key) for key in _PAYMENT_LINE_FIELDS},
         "line_project_id": row.get("line_project_id") or row.get("contract_project_id")}
        for row in rows if (row.get("contract_id"), row.get("line_id")) in selected
    ]
    return _scoped_paused_payment_lines(bindings, project_id)


def compact_project_native_metadata(native):
    """Keep financial identity in canonical values, retaining only FLOW identity."""
    native = dict(native)
    if "financial_contract" not in native:
        return native
    native.pop("financial_contract")
    native["financial_metadata_schema"] = "project_values.v1"
    status = native.pop("scope_status_summary", None)
    if status is not None:
        from .scope_status_summary import validate_scope_status_summary

        status = validate_scope_status_summary(status)
        native["scope_status_flow_identity"] = {**status["scope"],
            "flow_projection_revision": status["flow_projection_revision"], "flow_count": status["flow_count"]}
    return native


def project_native_metadata(payload):
    """Rebuild display contracts from this already-verified financial generation."""
    native = dict((payload.get("presentation_context") or {}).get("native") or {})
    marker = native.pop("financial_metadata_schema", None)
    if marker is None:
        return native
    if marker != "project_values.v1" or "financial_contract" in native or "scope_status_summary" in native:
        raise ReadModelUnavailable("project financial metadata is ambiguous")
    from .financial_contract import build_financial_contract
    from .scope_status_summary import build_scope_status_summary

    project = payload["project_id"]
    contract = build_financial_contract(payload["scope"]["project_financial_rows"], scope_key=project)
    native["financial_contract"] = contract
    flow_identity = native.pop("scope_status_flow_identity", None)
    if flow_identity is not None:
        native["scope_status_summary"] = build_scope_status_summary(scope_key=project,
            authorized_project_ids=(project,), flow_identity=flow_identity, financial_contract=contract)
    return native


def split_project_flow_values(raw):
    """Use one source/leaf field boundary for complete and incremental packing."""
    flow = dict(raw)
    source = {key: flow.pop(key) for key in tuple(flow) if key in _SOURCE_FIELDS}
    return source, flow


def pack_project_facts(scope, *, org_id, project_id, revision, component_revisions,
                       profile=None, supplier_masters=(), payment_facts=None, contract_links=None,
                       authority=None, presentation_context=None, canonical_financial_values=False):
    """Pack one already-authorized project without repeating source records per leaf."""
    org_id, project_id = str(org_id), str(project_id)
    if not org_id or not project_id or tuple(scope.get("project_ids") or ()) != (project_id,):
        raise ReadModelUnavailable("project facts must have exactly one authorized project")
    if int(revision) <= 0:
        raise ReadModelUnavailable("project facts revision is missing")
    sources, leaves, source_indices = [], [], {}
    comparisons = (_comparison_index(scope["ledger_comparisons"], scope.get("ledger_comparison_hash"))
                   if canonical_financial_values and "ledger_comparisons" in scope else None)
    row_ids = set()
    flow_inputs = list(scope.get("flows") or ())
    complete_leaf_scope = canonical_financial_values and "inactive_flows" in scope
    if complete_leaf_scope:
        flow_inputs.extend(scope["inactive_flows"])
    for raw in flow_inputs:
        flow = dict(raw)
        if comparisons is not None:
            if flow.pop("ledger_comparison", {}) != comparisons.get(_flow_comparison_key(flow), {}):
                raise ReadModelUnavailable("project leaf comparison differs from its shared baseline")
        row_id = str(flow.get("row_id") or "")
        identity = (str(flow.get("source_key") or ""), str(flow.get("record_key") or ""))
        if not all((*identity, row_id)) or row_id in row_ids:
            raise ReadModelUnavailable("project facts contain ambiguous leaf identity")
        if str(flow.get("project_id") or flow.get("recognized_project_id") or "") != project_id:
            raise ReadModelUnavailable("project facts contain an out-of-scope leaf")
        row_ids.add(row_id)
        source, flow = split_project_flow_values(flow)
        if identity not in source_indices:
            source_indices[identity] = len(sources)
            sources.append(source)
        elif sources[source_indices[identity]] != source:
            raise ReadModelUnavailable("project facts source fields disagree across split leaves")
        leaves.append({"source_index": source_indices[identity], **flow})
    financial_rows = []
    for raw in scope.get("project_financial_rows") or ():
        row = dict(raw)
        row["values"] = {key: value for key, value in dict(row.get("values") or {}).items()
                         if canonical_financial_values or key != "financial_by_cost_code"}
        financial_rows.append(row)
    # The final JSON freeze below detaches the complete payload, including all
    # nested scope values. Copy only the containers changed while assembling it.
    compact_scope = {key: scope[key] for key in _SCOPE_FIELDS if key in scope}
    if "contract_rows" in compact_scope:
        compact_scope["contract_rows"] = project_contract_display_rows(
            compact_scope["contract_rows"], project_id=project_id)
    if comparisons is not None:
        compact_scope["ledger_comparisons"] = [comparisons[key] for key in sorted(comparisons)]
    if canonical_financial_values:
        compact_scope.pop("facts", None)
        if "contract_display_inputs" in scope:
            compact_scope.pop("contract_displays", None)
            compact_scope["contract_display_schema"] = "project_contract_allocations.v1"
            compact_scope["contract_display_inputs"] = scope["contract_display_inputs"]
            if scope.get("paused_payment_lines"):
                bindings = _pack_paused_payment_lines(scope["paused_payment_lines"], scope.get("flows") or (), project_id)
                if bindings:
                    compact_scope["paused_payment_lines"] = bindings
    compact_scope.update(
        cost_code_rows=list(scope.get("cost_code_rows") or ()),
        # Publisher supplies an authorized candidate directory. This function
        # does not broaden that permission boundary by querying any directory.
        project_master_rows=list(scope.get("project_master_rows") or ()),
        project_financial_rows=financial_rows,
        cost_code_override_revisions=[{"cost_code": str(code), "field_key": str(field), "revision": int(value)}
                                      for (code, field), value in sorted(
                                          dict(scope.get("cost_code_override_revisions") or {}).items())],
    )
    payload = {
        "schema_version": CANONICAL_FINANCIAL_SCHEMA if canonical_financial_values else SCHEMA_VERSION, "assembler_version": ASSEMBLER_VERSION,
        "org_id": org_id, "project_id": project_id, "revision": str(revision),
        "component_revisions": dict(component_revisions), "source_records": sources, "leaves": leaves,
        "scope": compact_scope, "profile": dict(profile or {}), "supplier_masters": list(supplier_masters),
        "payment_facts": dict(payment_facts or {}), "contract_links": dict(contract_links or {}),
        "authority": dict(authority or {}), "presentation_context": dict(presentation_context or {}),
    }
    if canonical_financial_values:
        if complete_leaf_scope:
            payload["leaf_scope"] = "all_project_flows.v1"
        payload["dictionary_refs"] = {"cost_code_dict": cost_code_dictionary_ref(compact_scope["cost_code_rows"])}
        payload["display_context_refs"] = {"contracts": project_contract_context_ref(
            compact_scope.get("contract_rows") or (), project_id=project_id)}
        if payload["payment_facts"].get("schema_version") == "project_payment_facts.v1":
            from .project_fact_payment import FINANCIAL_CONTEXT_KEYS

            payload["payment_facts"]["financial_context_schema"] = "project_values.v1"
            payload["payment_facts"]["context"] = {key: value for key, value in
                (payload["payment_facts"].get("context") or {}).items() if key not in FINANCIAL_CONTEXT_KEYS}
        if "native" in payload["presentation_context"]:
            payload["presentation_context"]["native"] = compact_project_native_metadata(payload["presentation_context"]["native"])
    # Freeze database Decimals/dates into precisely the representation hashed
    # and transmitted by the API, without retaining database-owned objects.
    return json.loads(json.dumps(payload, ensure_ascii=False, default=_json_default, allow_nan=False))


def unpack_project_facts(payload, *, expected_hash, expected_org_id, expected_project_id,
                         content_hash_schema="snapshot_canonical.v1"):
    """Verify externally bound facts, then reconstruct display inputs losslessly."""
    _validate_project_identity(payload, expected_org_id, expected_project_id)
    if content_hash_schema == "project_bucket_root.v2":
        from .project_fact_store import ProjectFactStore

        if not isinstance(payload, ProjectFactStore) or payload.bucket_index.schema != content_hash_schema:
            raise ReadModelUnavailable("project root requires an immutable verified store")
        actual_hash = payload.bucket_index.root
    elif content_hash_schema == "snapshot_canonical.v1":
        actual_hash = project_facts_content_hash(payload)
    else:
        raise ReadModelUnavailable("project facts content hash schema is unsupported")
    if not expected_hash or not hmac.compare_digest(str(expected_hash), actual_hash):
        raise ReadModelUnavailable("project facts content hash does not match its manifest")
    return _unpack_project_scope(payload, expected_project_id)


def legacy_project_facts(payload):
    """Retain v1 reads only where its record-level display remains lossless."""
    if payload.get("schema_version") == "project_facts.v1":
        return deepcopy(payload)
    if payload.get("schema_version") == CANONICAL_FINANCIAL_SCHEMA:
        payload = project_facts_v2(payload)
    if payload.get("schema_version") != SCHEMA_VERSION:
        raise ReadModelUnavailable("project facts schema is unsupported")
    from .flow_row_store import thaw_flow_value

    result = thaw_flow_value(payload)
    shared = {}
    for leaf in result["leaves"]:
        source_index = leaf["source_index"]
        values = {key: leaf.pop(key) for key in tuple(leaf) if key in _LEAF_VALUE_FIELDS}
        # Old assemblers collapse these fields to the first record, before
        # applying row bindings. Do not forge source identity to hide that loss.
        if (source_index in shared and shared[source_index] != values) or (
            values.get("vendor_state") == "user" and not values.get("vendor_name")
        ):
            error = ReadModelUnavailable(
                "This project contains individual leaf edits that require a newer CostFlow client. "
                "请升级 CostFlow 后读取此项目的逐行编辑结果。"
            )
            error.code = "client_update_required"
            raise error
        shared[source_index] = values
    for index, values in shared.items():
        result["source_records"][index].update(values)
    result["schema_version"] = "project_facts.v1"
    return result


def project_facts_v2(payload):
    """Materialize the old display representation for a v2 reader only."""
    if payload.get("schema_version") == SCHEMA_VERSION:
        return deepcopy(payload)
    if payload.get("schema_version") != CANONICAL_FINANCIAL_SCHEMA:
        raise ReadModelUnavailable("canonical project facts schema is unsupported")
    scope = _unpack_project_scope(payload, payload["project_id"])
    from .flow_row_store import thaw_flow_value

    result = thaw_flow_value(payload)
    result["schema_version"] = SCHEMA_VERSION
    result.pop("bucket_manifest", None)
    if "native" in result["presentation_context"]:
        result["presentation_context"]["native"] = project_native_metadata(payload)
    if result.pop("leaf_scope", None) is not None:
        visible_ids = {flow["row_id"] for flow in scope["flows"]}
        result["leaves"] = [leaf for leaf in result["leaves"] if leaf["row_id"] in visible_ids]
    from .project_fact_payment import project_payment_facts

    result["payment_facts"] = deepcopy(project_payment_facts(payload))
    result["scope"]["facts"] = scope["facts"]
    if result["scope"].pop("contract_display_schema", None) is not None:
        result["scope"].pop("contract_display_inputs", None)
        result["scope"].pop("paused_payment_lines", None)
        result["scope"]["contract_displays"] = scope["contract_displays"]
    result.pop("dictionary_refs", None)
    result.pop("display_context_refs", None)
    if "ledger_comparisons" in result["scope"]:
        result["scope"].pop("ledger_comparisons")
        by_id = {flow["row_id"]: flow for flow in scope["flows"]}
        for leaf in result["leaves"]:
            leaf["ledger_comparison"] = by_id[leaf["row_id"]]["ledger_comparison"]
    for row in result["scope"]["project_financial_rows"]:
        row["values"].pop("financial_by_cost_code", None)
    return result


def decode_project_facts(raw_json, *, expected_hash, expected_org_id, expected_project_id):
    """Verify stored bytes and all fact constraints; legacy spelling hashes by value.

    This function owns both the decoded object and its byte proof. Callers
    cannot apply a trusted digest or a 'verified' flag to a different object.
    expected_hash must be independently trusted canonical semantic authority
    from the publication manifest, never a caller's hash of arbitrary bytes.
    """
    if not isinstance(raw_json, bytes):
        raise TypeError("stored project facts require JSON bytes")
    def finite_number(value):
        parsed = float(value)
        if not math.isfinite(parsed):
            raise ValueError("stored project facts contain a nonfinite number")
        return parsed

    payload = json.loads(raw_json.decode("utf-8"), parse_float=finite_number, parse_constant=finite_number)
    _validate_project_identity(payload, expected_org_id, expected_project_id)
    # The UTF-8 canonical producer never emits surrogate escapes. A literal
    # backslash may also match these bytes; safely use the legacy full check.
    canonical = bool(expected_hash and b"\\ud" not in raw_json and b"\\uD" not in raw_json
                     and hmac.compare_digest(str(expected_hash), hashlib.sha256(raw_json).hexdigest()))
    if not canonical and (not expected_hash or not hmac.compare_digest(str(expected_hash), project_facts_content_hash(payload))):
        raise ReadModelUnavailable("project facts content hash does not match its manifest")
    return payload, _unpack_project_scope(payload, expected_project_id), canonical


def _validate_project_identity(payload, expected_org_id, expected_project_id):
    if not isinstance(payload, Mapping) or payload.get("schema_version") not in {SCHEMA_VERSION, CANONICAL_FINANCIAL_SCHEMA, "project_facts.v1"}:
        raise ReadModelUnavailable("project facts schema is unsupported")
    if payload.get("assembler_version") != ASSEMBLER_VERSION:
        raise ReadModelUnavailable("project facts assembler is unsupported")
    if payload.get("org_id") != str(expected_org_id) or payload.get("project_id") != str(expected_project_id):
        raise ReadModelUnavailable("project facts authorization scope changed")


def _unpack_project_scope(payload, expected_project_id):
    scope = deepcopy(dict(payload.get("scope") or {}))
    comparisons = (_comparison_index(scope["ledger_comparisons"], scope.get("ledger_comparison_hash"))
                   if "ledger_comparisons" in scope else None)
    if "dictionary_refs" in payload and payload["dictionary_refs"] != {
        "cost_code_dict": cost_code_dictionary_ref(scope.get("cost_code_rows") or ())
    }:
        raise ReadModelUnavailable("project dictionary content version mismatch")
    if "display_context_refs" in payload and payload["display_context_refs"] != {
        "contracts": project_contract_context_ref(scope.get("contract_rows") or (), project_id=str(expected_project_id))
    }:
        raise ReadModelUnavailable("project display context version mismatch")
    sources = list(payload.get("source_records") or ())
    source_fields = _LEGACY_SOURCE_FIELDS if payload.get("schema_version") == "project_facts.v1" else _SOURCE_FIELDS
    flows, row_ids = [], set()
    for raw in payload.get("leaves") or ():
        leaf = dict(raw)
        index = leaf.pop("source_index", None)
        if type(index) is not int or not 0 <= index < len(sources):
            raise ReadModelUnavailable("project facts source reference is invalid")
        if source_fields.intersection(leaf):
            raise ReadModelUnavailable("project facts leaf overrides source fields")
        flow = {**sources[index], **leaf}
        if comparisons is not None:
            if "ledger_comparison" in flow:
                raise ReadModelUnavailable("project leaf duplicates its shared comparison baseline")
            flow["ledger_comparison"] = comparisons.get(_flow_comparison_key(flow), {})
        row_id = str(flow.get("row_id") or "")
        if not row_id or row_id in row_ids:
            raise ReadModelUnavailable("project facts leaf identity is ambiguous")
        if str(flow.get("project_id") or flow.get("recognized_project_id") or "") != str(expected_project_id):
            raise ReadModelUnavailable("project facts leaf is outside the authorized project")
        row_ids.add(row_id)
        flows.append(flow)
    if "leaf_scope" in payload:
        if payload["leaf_scope"] != "all_project_flows.v1" or payload.get("schema_version") != CANONICAL_FINANCIAL_SCHEMA:
            raise ReadModelUnavailable("project leaf scope schema is unsupported")
        flows = [row for row in flows if row.get("is_off_process") or row.get("include_in_dynamic") == "yes"]
    overrides = {}
    for item in scope.pop("cost_code_override_revisions", ()):
        key = (str(item["cost_code"]), str(item["field_key"]))
        if key in overrides:
            raise ReadModelUnavailable("project facts override identity is ambiguous")
        overrides[key] = int(item["revision"])
    entries = {}
    for row in scope.get("cost_code_rows") or ():
        code = str(row.get("code") or "").strip()
        if not code or code in entries:
            raise ReadModelUnavailable("project facts dictionary identity is ambiguous")
        entries[code] = {key: row.get(key, "") for key in
                         ("code", "description", "desc_zh", "scope_en", "scope_zh", "level", "sort_index")}
    scope.update(flows=flows, entries=entries, project_ids=(str(expected_project_id),),
                 cost_code_override_revisions=overrides)
    contract_schema = scope.pop("contract_display_schema", None)
    paused_payment_lines = scope.pop("paused_payment_lines", [])
    if not isinstance(paused_payment_lines, list) or (paused_payment_lines and contract_schema is None):
        raise ReadModelUnavailable("project payment line bindings are invalid")
    if contract_schema is not None:
        from .project_fact_views import build_contract_displays

        if (payload.get("schema_version") != CANONICAL_FINANCIAL_SCHEMA
                or contract_schema != "project_contract_allocations.v1" or "contract_displays" in scope
                or not isinstance(scope.get("contract_display_inputs"), list)):
            raise ReadModelUnavailable("project contract display inputs are invalid")
        scope["contract_displays"] = build_contract_displays(
            scope.pop("contract_display_inputs"), flow_rows=flows, contract_rows=scope.get("contract_rows") or (),
            paused_payment_lines=_scoped_paused_payment_lines(paused_payment_lines, str(expected_project_id)),
        )
    if payload.get("schema_version") == CANONICAL_FINANCIAL_SCHEMA:
        from .project_fact_views import _financial_facts_by_code

        if "facts" in scope:
            raise ReadModelUnavailable("canonical project facts duplicate financial display values")
        rows = scope.get("project_financial_rows") or []
        if len(rows) != 1:
            raise ReadModelUnavailable("canonical project facts require one financial baseline")
        scope["facts"] = _financial_facts_by_code(rows, project_ids=scope["project_ids"], entries=entries,
            expected_revision=int(payload["component_revisions"]["project_rollup"]),
            presented_codes=tuple(sorted({str(row.get("scope_cost_code") or "").strip() for row in flows})))
    return scope
