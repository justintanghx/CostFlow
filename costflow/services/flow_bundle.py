"""Strict streaming reader for the complete FLOW gzip NDJSON protocol."""

import hashlib
import json
import zlib

from .bounded_json import CanonicalJsonFloat
from .flow_row_store import (
    FlowEditBindings,
    FlowRowStore,
    FlowValueList,
    freeze_flow_row,
    freeze_flow_value,
)

MAX_ENCODED_BYTES = 64 * 1024 * 1024
MAX_DECODED_BYTES = 512 * 1024 * 1024
CHUNK_BYTES = 64 * 1024


class FlowBundleError(ValueError):
    """No candidate from this transfer may be activated."""


class SharedStringList(FlowValueList):
    """Immutable JSON-compatible identity vector shared by verified rows."""


def _shared_vectors(raw):
    if not isinstance(raw, list):
        raise FlowBundleError("shared vector dictionary missing")
    vectors, seen = [], set()
    for value in raw:
        if not isinstance(value, list) or len(value) < 2 or any(not isinstance(item, str) for item in value):
            raise FlowBundleError("invalid shared identity vector")
        key = tuple(value)
        if key in seen:
            raise FlowBundleError("duplicate shared identity vector")
        seen.add(key)
        vectors.append(SharedStringList(value))
    return vectors


def _apply_vector_refs(target, fields, references, vectors):
    if not isinstance(references, list):
        raise FlowBundleError("invalid shared identity references")
    previous = -1
    for pair in references:
        if (not isinstance(pair, list) or len(pair) != 2 or any(type(index) is not int for index in pair)
                or pair[0] <= previous or pair[0] >= len(fields) or pair[1] < 0 or pair[1] >= len(vectors)):
            raise FlowBundleError("invalid shared identity reference")
        previous = pair[0]
        key = fields[pair[0]]
        if (key not in {"record_row_ids", "record_project_ids", "project_ids"}
                or key not in target or target[key] is not None):
            raise FlowBundleError("shared identity reference has invalid target")
        target[key] = vectors[pair[1]]


def _edit_templates(raw):
    if not isinstance(raw, list):
        raise FlowBundleError("edit template dictionary missing")
    allowed = {"recognized_project_name", "recognized_cost_code", "split_amount",
               "include_in_dynamic", "remark", "recognized_vendor_name", "attributed_contract"}
    for template in raw:
        if not isinstance(template, dict) or set(template) != {"field", "descriptor", "payload"}:
            raise FlowBundleError("invalid edit template")
        descriptor, payload = template["descriptor"], template["payload"]
        if (not isinstance(template["field"], str) or template["field"] not in allowed or not isinstance(descriptor, dict)
                or set(descriptor) - {"operation", "entity_type", "field_key", "revision_scope", "options_source"}
                or any(not isinstance(value, str) for value in descriptor.values())
                or not isinstance(payload, dict) or set(payload) - {"field_key"}
                or any(not isinstance(value, str) for value in payload.values())):
            raise FlowBundleError("invalid edit template fields")
    return freeze_flow_value(raw)


def _restore_edits(row, bindings, templates):
    if bindings is None:
        return
    if not isinstance(bindings, list) or "field_mutations" not in row or row["field_mutations"] is not None:
        raise FlowBundleError("invalid edit template target")
    mutations = {}
    shared_variables = []
    for binding in bindings:
        if (not isinstance(binding, list) or len(binding) != 4 or type(binding[0]) is not int
                or binding[0] < 0 or binding[0] >= len(templates) or not isinstance(binding[1], str)
                or type(binding[2]) is not int or binding[2] < 0 or not isinstance(binding[3], dict)):
            raise FlowBundleError("invalid edit template binding")
        template = templates[binding[0]]
        field = template["field"]
        if field in mutations or "field_key" in binding[3]:
            raise FlowBundleError("duplicate or overriding edit template binding")
        # Ordinary routes repeat the same row/project binding across fields.
        # Share only native string-valued payloads: Python equality must not
        # conflate JSON-distinct booleans, integers or signed floating zero.
        variable = binding[3]
        if all(type(value) is str for value in variable.values()):
            matched = next((item for item in shared_variables if item == variable), None)
            if matched is None:
                matched = freeze_flow_value(variable)
                shared_variables.append(matched)
            variable = matched
        else:
            variable = freeze_flow_value(variable)
        mutations[field] = (freeze_flow_value(template), binding[1], binding[2], variable)
    row["field_mutations"] = FlowEditBindings(mutations)



def _restore_edit_groups(row, groups, templates):
    if groups is None:
        return
    if not isinstance(groups, list) or "field_mutations" not in row or row["field_mutations"] is not None:
        raise FlowBundleError("invalid edit group target")
    mutations = {}
    for group in groups:
        if (not isinstance(group, list) or len(group) != 4 or not isinstance(group[0], str)
                or type(group[1]) is not int or group[1] < 0 or not isinstance(group[2], dict)
                or "field_key" in group[2] or not isinstance(group[3], list) or not group[3]):
            raise FlowBundleError("invalid edit group")
        variable = freeze_flow_value(group[2])
        for index in group[3]:
            if type(index) is not int or index < 0 or index >= len(templates):
                raise FlowBundleError("invalid edit group template")
            template = templates[index]
            field = template["field"]
            if field in mutations:
                raise FlowBundleError("duplicate edit group field")
            mutations[field] = (template, group[0], group[1], variable)
    row["field_mutations"] = FlowEditBindings(mutations)


def _restore_mirrored_structure(row, fields, references):
    if type(references) is not int or references < 0 or references >> len(fields):
        raise FlowBundleError("invalid mirrored structure references")
    values = row["values"]
    while references:
        bit = references & -references
        key = fields[bit.bit_length() - 1]
        if key not in row or key not in values or values[key] is not None:
            raise FlowBundleError("invalid mirrored structure target")
        values[key] = row[key]
        references ^= bit


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise FlowBundleError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_constant(value):
    raise FlowBundleError("nonfinite JSON number")


def _decoded_chunks(chunks):
    decoder = zlib.decompressobj(31)
    encoded_count = decoded_count = 0
    try:
        for chunk in chunks:
            if not isinstance(chunk, bytes):
                raise FlowBundleError("bundle transport must yield bytes")
            if not chunk:
                continue
            encoded_count += len(chunk)
            if encoded_count > MAX_ENCODED_BYTES or decoder.eof:
                raise FlowBundleError("oversized or trailing gzip data")
            pending = chunk
            while pending:
                decoded = decoder.decompress(pending, CHUNK_BYTES)
                pending = decoder.unconsumed_tail
                decoded_count += len(decoded)
                if decoded_count > MAX_DECODED_BYTES or decoder.unused_data:
                    raise FlowBundleError("oversized or trailing gzip data")
                if decoded:
                    yield decoded
        if not decoder.eof:
            raise FlowBundleError("incomplete gzip stream")
    except zlib.error as exc:
        raise FlowBundleError("invalid gzip stream") from exc


def _fields(value):
    if (not isinstance(value, list) or any(not isinstance(key, str) for key in value)
            or len(set(value)) != len(value)):
        raise FlowBundleError("invalid bundle field order")
    return value


def _restore(fields, values, missing):
    if not isinstance(values, list) or len(values) != len(fields) or not isinstance(missing, list):
        raise FlowBundleError("invalid row array width")
    if (any(type(index) is not int or index < 0 or index >= len(fields) for index in missing)
            or missing != sorted(set(missing)) or any(values[index] is not None for index in missing)):
        raise FlowBundleError("invalid missing-field indices")
    if not missing:
        return dict(zip(fields, values, strict=True))
    absent = set(missing)
    return {key: values[index] for index, key in enumerate(fields) if index not in absent}


def read_flow_bundle(chunks, *, measurements=None, expected_row_encoding=None):
    """Return only after end, gzip checksum/EOF and both content hashes verify."""
    from .cloud_runtime import canonical_flow_content_hash, canonical_snapshot_content_hash

    buffer = bytearray()
    digest = hashlib.sha256()
    header = payload = end = None
    rows = []
    value_layouts = {}
    identities = set()
    decoded_bytes = 0
    for chunk in _decoded_chunks(chunks):
        decoded_bytes += len(chunk)
        # An unfinished frame's existing prefix was already searched. Long
        # business text can span many chunks; only scan newly received bytes.
        search_from = len(buffer)
        buffer.extend(chunk)
        while (newline := buffer.find(b"\n", search_from)) >= 0:
            line = bytes(buffer[:newline + 1])
            del buffer[:newline + 1]
            search_from = 0
            if end is not None:
                raise FlowBundleError("frame after bundle end")
            try:
                frame = json.loads(line.decode("utf-8"), object_pairs_hook=_unique_object,
                                   parse_constant=_reject_constant, parse_float=CanonicalJsonFloat)
            except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
                raise FlowBundleError("invalid bundle JSON frame") from exc
            if not isinstance(frame, dict):
                raise FlowBundleError("bundle frame must be an object")
            kind = frame.get("type")
            if header is None:
                if (kind != "header" or frame.get("protocol") != "flow_bundle.v1"
                        or frame.get("row_encoding") not in {"normalized-row-arrays.v1", "normalized-row-arrays.v2", "normalized-row-arrays.v3", "normalized-row-arrays.v4", "normalized-row-arrays.v5", "normalized-row-arrays.v6"}
                        or frame.get("preferences_resource") != "/runtime/flow/preferences"
                        or frame.get("bucket_root_schema") not in (None, "flow_bucket_root.v1")
                        or not isinstance(frame.get("envelope"), dict)
                        or type(frame.get("expected_rows")) is not int or frame["expected_rows"] < 0):
                    raise FlowBundleError("invalid bundle header")
                header = frame
                if expected_row_encoding is not None and header["row_encoding"] != expected_row_encoding:
                    raise FlowBundleError("server did not honor the negotiated FLOW row encoding")
                hash_schema = header["envelope"].get("content_hash_schema", "snapshot_canonical.v1")
                if (not isinstance(hash_schema, str) or hash_schema not in {"snapshot_canonical.v1", "flow_bucket_root.v1"}
                        or (hash_schema == "flow_bucket_root.v1" and header.get("bucket_root_schema") != hash_schema)):
                    raise FlowBundleError("unsupported bundle content hash schema")
                shared_encoding = frame["row_encoding"] != "normalized-row-arrays.v1"
                profile_encoding = frame["row_encoding"] in {"normalized-row-arrays.v4", "normalized-row-arrays.v5", "normalized-row-arrays.v6"}
                grouped_edits = frame["row_encoding"] in {"normalized-row-arrays.v5", "normalized-row-arrays.v6"}
                mirrored_structure = frame["row_encoding"] == "normalized-row-arrays.v6"
                template_encoding = frame["row_encoding"] in {"normalized-row-arrays.v3", "normalized-row-arrays.v4", "normalized-row-arrays.v5", "normalized-row-arrays.v6"}
                row_fields = _fields(header.get("row_fields"))
                value_fields = _fields(header.get("value_fields"))
                mirrored_fields = ()
                if mirrored_structure:
                    from .flow_row_profiles import MIRRORED_STRUCTURE_FIELDS

                    mirrored_fields = tuple(key for key in value_fields
                                            if key in MIRRORED_STRUCTURE_FIELDS and key in row_fields)
                if "values" in row_fields:
                    raise FlowBundleError("nested values field in row schema")
            elif payload is None:
                if kind != "dictionary" or not isinstance(frame.get("payload_metadata"), dict):
                    raise FlowBundleError("bundle dictionary missing")
                payload = {key: freeze_flow_value(value) for key, value in frame["payload_metadata"].items()}
                vectors = _shared_vectors(frame.get("shared_vectors")) if shared_encoding else []
                templates = _edit_templates(frame.get("edit_templates")) if template_encoding else []
                if profile_encoding:
                    from .flow_row_profiles import read_profiles, restore_profile

                    try:
                        profiles = read_profiles(frame.get("row_profiles"))
                    except ValueError as exc:
                        raise FlowBundleError(str(exc)) from exc
                if "rows" in payload:
                    raise FlowBundleError("dictionary contains rows")
            elif kind == "rows":
                if not isinstance(frame.get("rows"), list) or not frame["rows"]:
                    raise FlowBundleError("invalid rows frame")
                for entry in frame["rows"]:
                    if not isinstance(entry, list) or len(entry) != (9 if mirrored_structure else 8 if profile_encoding else 7 if template_encoding else 6 if shared_encoding else 4):
                        raise FlowBundleError("invalid bundle row")
                    row = _restore(row_fields, entry[0], entry[2])
                    row["values"] = _restore(value_fields, entry[1], entry[3])
                    if shared_encoding:
                        _apply_vector_refs(row, row_fields, entry[4], vectors)
                        _apply_vector_refs(row["values"], value_fields, entry[5], vectors)
                    if template_encoding:
                        (_restore_edit_groups if grouped_edits else _restore_edits)(row, entry[6], templates)
                    if profile_encoding:
                        try:
                            restore_profile(row, entry[7], profiles)
                        except ValueError as exc:
                            raise FlowBundleError(str(exc)) from exc
                    if mirrored_structure:
                        _restore_mirrored_structure(row, mirrored_fields, entry[8])
                    identity = row.get("row_key")
                    if not isinstance(identity, str) or not identity or identity in identities:
                        raise FlowBundleError("invalid or duplicate row identity")
                    identities.add(identity)
                    rows.append(freeze_flow_row(row, value_layouts))
                    if len(rows) > header["expected_rows"]:
                        raise FlowBundleError("bundle row count exceeded")
            elif kind == "end":
                if (frame.get("complete") is not True or type(frame.get("actual_rows")) is not int
                        or frame["actual_rows"] != len(rows) or len(rows) != header["expected_rows"]
                        or frame.get("body_sha256") != digest.hexdigest()):
                    raise FlowBundleError("bundle end count or digest mismatch")
                end = frame
            else:
                raise FlowBundleError("unexpected bundle frame")
            if kind != "end":
                digest.update(line)
    if buffer or end is None or payload is None:
        raise FlowBundleError("incomplete bundle")
    metadata = header["envelope"]
    if "paging" in payload and not isinstance(payload["paging"], dict):
        raise FlowBundleError("invalid bundle paging identity")
    if (metadata.get("view_key") != "flow" or payload.get("view_key") != "flow"
            or payload.get("complete") is not True or metadata.get("next_cursor")
            or (payload.get("paging") or {}).get("has_more")
            or (payload.get("paging") or {}).get("next_cursor")
            or metadata.get("total_count") != len(rows) or payload.get("total_count") != len(rows)):
        raise FlowBundleError("bundle completion identity mismatch")
    payload["rows"] = rows
    bucket_rows = (metadata.get("authoritative_footer") or {}).get("schema_version") == "flow_footer.bucket.v1"
    if payload.get("row_hash_schema") and not bucket_rows:
        raise FlowBundleError("versioned FLOW rows require bucket checksum authority")
    if bucket_rows and hash_schema != "flow_bucket_root.v1":
        raise FlowBundleError("bucket row checksum requires root authority")
    content_hash = None if bucket_rows else canonical_flow_content_hash(rows)
    if (not bucket_rows and (end.get("full_content_hash") != content_hash or metadata.get("full_content_hash") != content_hash)
            or (hash_schema == "snapshot_canonical.v1"
                and canonical_snapshot_content_hash(payload) != metadata.get("content_hash"))):
        raise FlowBundleError("bundle content hash mismatch")
    if header.get("bucket_root_schema") is not None or "bucket_manifest" in end:
        from .flow_bucket_hash import bundle_root_context

        if not isinstance(end.get("bucket_manifest"), dict):
            raise FlowBundleError("bundle bucket root manifest missing")
        try:
            payload["rows"] = FlowRowStore(bundle_root_context(metadata, payload), rows,
                                           expected_manifest=end["bucket_manifest"], parsed_floats=True)
        except ValueError as exc:
            raise FlowBundleError("bundle bucket root mismatch") from exc
    if hash_schema == "flow_bucket_root.v1" and payload["rows"].bucket_index.root != metadata.get("content_hash"):
        raise FlowBundleError("bundle authoritative content root mismatch")
    if bucket_rows:
        from .flow_bucket_hash import row_checksum_schema

        content_hash = payload["rows"].bucket_index.row_content_hash
        footer = metadata["authoritative_footer"]
        if (footer.get("row_content_hash_schema") != row_checksum_schema(payload)
                or footer.get("result_content_hash") != content_hash
                or footer != payload.get("presentation", {}).get("metadata", {}).get("authoritative_footer")
                or payload.get("paging", {}).get("full_content_hash") != content_hash
                or payload.get("paging", {}).get("result_content_hash") != content_hash
                or metadata.get("full_content_hash") != content_hash or end.get("full_content_hash") != content_hash):
            raise FlowBundleError("bundle bucket row checksum mismatch")
    if measurements is not None:
        measurements["response_decoded_bytes"] = decoded_bytes
    return {**metadata, "payload": payload}
