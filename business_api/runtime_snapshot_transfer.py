"""Publish JSON once and stream desktop envelopes without expanding row objects."""

import gzip
import hashlib
import io
import json
import re
import zlib
from operator import itemgetter

from fastapi.responses import StreamingResponse

from costflow.services.flow_column_values import FlowColumnValues, flow_json_default

from .read_models import ReadModelUnavailable

PAYLOAD_GZIP_KEY = "_published_payload_gzip"
CHUNK_BYTES = 256 * 1024
MAX_ENCODED_BYTES = 64 * 1024 * 1024
MAX_JSON_BYTES = 512 * 1024 * 1024


def flow_projection_data_revision(revision):
    """Separate the published FLOW generation from its delivery cursor.

    Used only by negotiated bucket-row bundles; notification ordering remains
    in the envelope's event_sequence, not in the immutable data identity.
    """
    value = str(revision)
    match = re.fullmatch(r"(?:flow:([1-9][0-9]*):[0-9]+|([1-9][0-9]*))", value)
    if match is None:
        raise ReadModelUnavailable("FLOW data revision is malformed")
    return match.group(1) or match.group(2)


def bind_flow_data_revision(payload):
    """Rebind validated small FLOW status metadata to its data generation."""
    from costflow.services.scope_status_summary import (
        ScopeStatusSummaryError,
        build_flow_only_status_summary,
        build_scope_status_summary,
        validate_flow_only_status_summary,
        validate_scope_status_summary,
    )

    old_revision = str(payload.get("projection_revision"))
    revision = flow_projection_data_revision(old_revision)
    presentation = dict(payload["presentation"])
    details = dict(presentation["metadata"])
    summary = details["scope_status_summary"]
    scope = summary["scope"]
    identity = {**scope, "flow_count": summary["flow_count"], "flow_projection_revision": old_revision}
    if summary.get("schema_version") == "scope_status_flow_only.v1":
        validate_flow_only_status_summary(summary, scope_key=scope["scope_key"], flow_revision=old_revision)
        if details.get("financial_contract") is not None:
            raise ScopeStatusSummaryError("flow-only summary unexpectedly carries a financial contract")
        rebound = build_flow_only_status_summary(
            scope_key=scope["scope_key"], authorized_project_ids=scope["authorized_project_ids"],
            flow_identity={**identity, "flow_projection_revision": revision})
    else:
        # Available finances remain available. Validate their exact binding
        # before changing only the FLOW data revision, never a financial value.
        validate_scope_status_summary(summary)
        financial = details.get("financial_contract")
        if not isinstance(financial, dict):
            raise ScopeStatusSummaryError("FLOW summary financial contract is missing")
        bound = build_scope_status_summary(scope_key=scope["scope_key"],
            authorized_project_ids=scope["authorized_project_ids"], flow_identity=identity,
            financial_contract=financial)
        if bound != summary:
            raise ScopeStatusSummaryError("FLOW summary financial binding is inconsistent")
        rebound = build_scope_status_summary(scope_key=scope["scope_key"],
            authorized_project_ids=scope["authorized_project_ids"],
            flow_identity={**identity, "flow_projection_revision": revision}, financial_contract=financial)
    details["scope_status_summary"] = rebound
    presentation["metadata"] = details
    return {**payload, "projection_revision": revision, "presentation": presentation,
            "content_revision_schema": "flow_projection_revision.v1"}


class CanonicalJsonSubtrees(dict):
    """Transaction-owned pieces produced with the project's canonical encoder."""


def _small_json_subtree(value, shared_subtrees=None, *, canonical=False, max_nodes=256):
    from costflow.services.bounded_json import small_json_subtree

    return small_json_subtree(value, shared_subtrees, canonical=canonical, chunk_bytes=CHUNK_BYTES, max_nodes=max_nodes)


def _json_key(key):
    if isinstance(key, str):
        return key
    if key is True:
        return "true"
    if key is False:
        return "false"
    if key is None:
        return "null"
    if isinstance(key, (int, float)):
        return json.dumps(key, allow_nan=False)
    raise TypeError("JSON object keys must be str, int, float, bool or None")


def _bounded_json_parts(value, active, shared_subtrees=None, *, canonical=False, max_nodes=256):
    encode_json = _canonical_json if canonical else _json
    if shared_subtrees:
        entry = shared_subtrees.get(id(value))
        if entry is not None and entry[0] is value:
            yield from entry[1]
            return
    if _small_json_subtree(value, shared_subtrees, canonical=canonical, max_nodes=max_nodes):
        yield encode_json(value)
    elif isinstance(value, str):
        yield b'"'
        characters = max(1, min(CHUNK_BYTES, 64 * 1024) // 6)
        for start in range(0, len(value), characters):
            yield encode_json(value[start:start + characters])[1:-1]
        yield b'"'
    elif isinstance(value, (dict, FlowColumnValues, list, tuple)):
        identity = id(value)
        if identity in active:
            raise ValueError("Circular reference detected")
        active.add(identity)
        try:
            mapping = isinstance(value, (dict, FlowColumnValues))
            yield b"{" if mapping else b"["
            items = value.items() if mapping else value
            if mapping and canonical:
                # Project facts are JSON-frozen before publication. Sorting
                # numeric keys after coercion would not match json.dumps.
                if any(not isinstance(key, str) for key in value):
                    raise TypeError("canonical project JSON requires string object keys")
                items = sorted(items)
            for index, item in enumerate(items):
                if index:
                    yield b","
                if mapping:
                    key, item = item
                    yield from _bounded_json_parts(_json_key(key), active, shared_subtrees, canonical=canonical, max_nodes=max_nodes)
                    yield b":"
                yield from _bounded_json_parts(item, active, shared_subtrees, canonical=canonical, max_nodes=max_nodes)
            yield b"}" if mapping else b"]"
        finally:
            active.remove(identity)
    else:
        yield encode_json(value)


def preencode_shared_json(values, *, max_bytes=8 * 1024 * 1024):
    """Encode transaction-owned, read-only directories once within a raw-byte cap.

    Entries retain the source object and immutable JSON parts; callers must not
    mutate these shared inputs while publishing. Identity reuse never crosses
    a transaction. Objects that exceed the optimization budget stay uncached.
    """
    return _preencode_json(values, max_bytes=max_bytes, canonical=False)


def preencode_project_json(values, *, max_bytes=8 * 1024 * 1024):
    """Replace the project directory cache with canonical pieces, at the same cap."""
    return _preencode_json(values, max_bytes=max_bytes, canonical=True)


def _preencode_json(values, *, max_bytes, canonical):
    capacity = min(8 * 1024 * 1024, max(0, int(max_bytes)))
    chunk_bytes = min(CHUNK_BYTES, 64 * 1024)
    shared, retained = CanonicalJsonSubtrees() if canonical else {}, 0
    for value in values:
        if retained >= capacity:
            break
        identity = id(value)
        if identity in shared:
            continue
        parts, pending, size = [], bytearray(), 0
        for part in _bounded_json_parts(value, set(), canonical=canonical):
            size += len(part)
            if retained + size > capacity:
                break
            pending.extend(part)
            while len(pending) >= chunk_bytes:
                parts.append(bytes(pending[:chunk_bytes]))
                del pending[:chunk_bytes]
        else:
            if pending:
                parts.append(bytes(pending))
            shared[identity] = (value, tuple(parts))
            retained += size
    return shared


def encode_published_payload(payload, *, shared_subtrees=None):
    """C-encode bounded subtrees without retaining another full JSON string."""
    return _encode_payload(payload, shared_subtrees=shared_subtrees, canonical=False)[0]


def encode_project_facts(payload, *, shared_subtrees=None, include_size=False):
    """Hash and compress precisely the same bounded canonical UTF-8 pieces."""
    if shared_subtrees is not None and not isinstance(shared_subtrees, CanonicalJsonSubtrees):
        raise TypeError("project publication requires a canonical subtree cache")
    result = _encode_payload(payload, shared_subtrees=shared_subtrees, canonical=True)
    return result if include_size else result[:2]


def _encode_payload(payload, *, shared_subtrees, canonical):
    target = io.BytesIO()
    pending = bytearray()
    total = 0
    digest = hashlib.sha256() if canonical else None
    with gzip.GzipFile(fileobj=target, mode="wb", compresslevel=1, mtime=0) as stream:
        for data in _bounded_json_parts({key: value for key, value in payload.items() if key != "preferences"},
                                        set(), shared_subtrees, canonical=canonical):
            total += len(data)
            if total > MAX_JSON_BYTES:
                raise ReadModelUnavailable("project desktop JSON exceeds its bounded byte capacity")
            if digest is not None:
                digest.update(data)
            offset = 0
            while offset < len(data):
                count = min(CHUNK_BYTES - len(pending), len(data) - offset)
                pending.extend(data[offset:offset + count])
                offset += count
                if len(pending) == CHUNK_BYTES:
                    stream.write(pending)
                    pending.clear()
                    if target.tell() > MAX_ENCODED_BYTES:
                        raise ReadModelUnavailable("project desktop transfer exceeds its bounded byte capacity")
        stream.write(pending)
    if target.tell() > MAX_ENCODED_BYTES:
        raise ReadModelUnavailable("project desktop transfer exceeds its bounded byte capacity")
    return target.getvalue(), digest.hexdigest() if digest is not None else None, total


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False, default=flow_json_default).encode("utf-8")


def _canonical_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
                      sort_keys=True, default=flow_json_default).encode("utf-8")


def _envelope_parts(envelope, encoded, preferences):
    # The published payload is a nonempty JSON object. Retain only its last
    # byte so the request's own preferences can be inserted before its brace.
    yield _json(envelope)[:-1] + b',"payload":'
    tail = b""
    with gzip.GzipFile(fileobj=io.BytesIO(encoded), mode="rb") as stream:
        while chunk := stream.read(CHUNK_BYTES):
            data = tail + chunk
            yield data[:-1]
            tail = data[-1:]
    if tail != b"}":
        raise ReadModelUnavailable("published desktop transfer is malformed")
    yield b',"preferences":' + _json(preferences) + b"}}"


def _compressed(parts):
    # One standard gzip member works with both urllib and HTTP client decoders.
    # Compression runs in StreamingResponse's worker iterator, off the API loop.
    encoder = zlib.compressobj(level=1, wbits=31)
    pending = bytearray()
    for part in parts:
        if len(part) <= CHUNK_BYTES - len(pending):
            pending.extend(part)
            if len(pending) == CHUNK_BYTES:
                if chunk := encoder.compress(pending):
                    yield chunk
                pending.clear()
            continue
        view = memoryview(part)
        offset = 0
        while offset < len(view):
            count = min(CHUNK_BYTES - len(pending), len(view) - offset)
            pending.extend(view[offset:offset + count])
            offset += count
            if len(pending) == CHUNK_BYTES:
                if chunk := encoder.compress(pending):
                    yield chunk
                pending.clear()
    if pending:
        if chunk := encoder.compress(pending):
            yield chunk
    yield encoder.flush()


def accepts_gzip(header):
    for value in header.split(","):
        coding, *parameters = value.strip().lower().split(";")
        if coding != "gzip":
            continue
        try:
            return all(float(item.strip().split("=", 1)[1]) > 0
                       for item in parameters if item.strip().startswith("q="))
        except (ValueError, IndexError):
            return False
    return False


def published_snapshot_response(envelope, payload, *, accept_encoding):
    encoded = payload[PAYLOAD_GZIP_KEY]
    metadata = envelope.model_dump(mode="json", exclude={"payload"})
    parts = _envelope_parts(metadata, encoded, payload["preferences"])
    headers = {"Vary": "Accept-Encoding", "Cache-Control": "private, no-store"}
    if accepts_gzip(accept_encoding):
        headers["Content-Encoding"] = "gzip"
        parts = _compressed(parts)
    return StreamingResponse(parts, media_type="application/json", headers=headers)


FLOW_BUNDLE_GZIP_KEY = "_published_flow_bundle_gzip"
FLOW_BUNDLE_PROTOCOL = "flow_bundle.v1"
FLOW_BUNDLE_MEDIA_TYPE = "application/x-costflow-flow-bundle+ndjson"


_FLOW_SHARED_VECTOR_FIELDS = frozenset({"record_row_ids", "record_project_ids", "project_ids"})


def _flow_shared_vectors(rows):
    counts = {}
    for row in rows:
        for source in (row, row["values"]):
            for field in _FLOW_SHARED_VECTOR_FIELDS:
                value = source.get(field)
                if isinstance(value, (list, tuple)) and len(value) >= 2:
                    try:
                        sum(map(str.__len__, value))
                    except TypeError:
                        continue
                    key = tuple(value)
                    counts[key] = counts.get(key, 0) + 1
    vectors = [key for key, count in counts.items() if count > 1]
    return vectors, {key: index for index, key in enumerate(vectors)}


def _flow_column_array(fields, source, layouts):
    """Project immutable stored cells with a bounded, shared position plan."""
    if not isinstance(source, FlowColumnValues):
        return list(map(source.get, fields)), [index for index, key in enumerate(fields) if key not in source]
    entry = layouts.get(id(source.layout))
    if entry is None:
        missing_slot = len(source.cells)
        positions = tuple(source.layout.get(key, missing_slot) for key in fields)
        missing = [index for index, position in enumerate(positions) if position == missing_slot]
        entry = (source.layout, itemgetter(*positions) if positions else None, missing)
        if len(layouts) < 256:
            layouts[id(source.layout)] = entry
    _, getter, missing = entry
    if getter is None:
        return [], missing
    cells = source.cells + (None,) if missing else source.cells
    projected = getter(cells)
    return ([projected] if len(fields) == 1 else list(projected)), missing


def _flow_row_array(fields, source, vector_indices, vector_positions, *, prepared_values=None):
    values = list(map(source.get, fields)) if prepared_values is None else prepared_values
    references = []
    # The field layout is shared by the whole bundle. Ordinary scalar columns
    # never need a vector lookup or a fresh field-type decision on each row.
    for index in vector_positions:
        value = values[index]
        if isinstance(value, (list, tuple)):
            # Validate strings through their native descriptor, avoiding one
            # Python generator/type-dispatch call per sibling. Keep validation:
            # custom objects may compare equal to strings without being JSON.
            try:
                sum(map(str.__len__, value))
                reference = vector_indices.get(tuple(value))
            except TypeError:
                reference = None
            if reference is not None:
                references.append([index, reference])
                values[index] = None
    return values, references


_FLOW_EDIT_FIXED = frozenset({"operation", "entity_type", "field_key", "revision_scope", "options_source"})
_FLOW_EDIT_FIXED_ORDER = tuple(sorted(_FLOW_EDIT_FIXED))
_FLOW_EDIT_ALLOWED = _FLOW_EDIT_FIXED | {"entity_id", "expected_revision", "payload"}
_FLOW_EDIT_FIELDS = frozenset({"recognized_project_name", "recognized_cost_code", "split_amount",
                              "include_in_dynamic", "remark", "recognized_vendor_name", "attributed_contract"})


def _flow_edit_template_key(field, descriptor):
    """Validate each binding without rebuilding its shared template objects."""
    if (field not in _FLOW_EDIT_FIELDS or not isinstance(descriptor, dict)
            or not _FLOW_EDIT_ALLOWED.issuperset(descriptor)
            or not isinstance(descriptor.get("payload"), dict)
            or not isinstance(descriptor.get("entity_id"), str)
            or type(descriptor.get("expected_revision")) is not int):
        return None
    # A fixed-position internal key avoids allocating a (name, value) tuple for
    # every field of every descriptor, twice per row (catalog and bindings).
    # None represents absence only; an explicitly non-string field stays inline.
    fixed = []
    for key in _FLOW_EDIT_FIXED_ORDER:
        if key in descriptor:
            value = descriptor[key]
            if not isinstance(value, str):
                return None
        else:
            value = None
        fixed.append(value)
    payload_field = descriptor["payload"].get("field_key")
    if payload_field is not None and not isinstance(payload_field, str):
        return None
    fixed_payload = (("field_key", payload_field),) if "field_key" in descriptor["payload"] else ()
    return field, tuple(fixed), fixed_payload


def compact_flow_edit_routes(mutations, templates):
    """Release repeated server route dictionaries as owned rows are normalized.

    The cache belongs to one complete construction. Unknown descriptors remain
    untouched; no permission, route or value is inferred by this representation.
    """
    from costflow.services.flow_row_store import FlowEditBindings, freeze_flow_value

    if not isinstance(mutations, dict):
        return mutations
    bindings, variables = {}, {}
    for field, descriptor in mutations.items():
        key = _flow_edit_template_key(field, descriptor)
        if key is None:
            return mutations
        template = templates.get(key)
        if template is None:
            template = freeze_flow_value({"field": field, "descriptor": {
                name: value for name, value in descriptor.items() if name in _FLOW_EDIT_FIXED},
                "payload": dict(key[2])})
            templates[key] = template
        variable = {name: value for name, value in descriptor["payload"].items() if name != "field_key"}
        if all(type(value) is str for value in variable.values()):
            variable_key = tuple(sorted(variable.items()))
            if variable_key not in variables:
                variables[variable_key] = freeze_flow_value(variable)
            variable = variables[variable_key]
        else:
            variable = freeze_flow_value(variable)
        bindings[field] = (template, descriptor["entity_id"], descriptor["expected_revision"], variable)
    return FlowEditBindings(bindings)


def _retained_flow_bindings(mutations):
    from costflow.services.flow_row_store import FlowEditBindings

    if not isinstance(mutations, FlowEditBindings):
        return None
    # These guards retain the ordinary descriptor path for custom bindings.
    # Permission/template validation still runs once for each shared template.
    for binding in dict.values(mutations):
        if (not isinstance(binding, tuple) or len(binding) != 4
                or not isinstance(binding[1], str) or type(binding[2]) is not int
                or not isinstance(binding[3], dict) or "field_key" in binding[3]):
            return None
    return dict.items(mutations)


def _flow_edit_catalog(rows):
    templates, indices = [], {}
    for row in rows:
        mutations = row.get("field_mutations")
        if not isinstance(mutations, dict):
            continue
        if "flow_amount" in mutations:
            raise ReadModelUnavailable("FLOW bundle cannot publish an original amount edit route")
        retained = _retained_flow_bindings(mutations)
        entries = mutations.items() if retained is None else retained
        for field, entry in entries:
            reference = (id(entry[0]), field) if retained is not None else None
            if reference is not None and reference in indices:
                continue
            descriptor = mutations[field] if retained is not None else entry
            key = _flow_edit_template_key(field, descriptor)
            if key is not None and key not in indices:
                indices[key] = len(templates)
                # Preserve the first descriptor's wire ordering as well as its
                # values. Materialize only unique templates, never per row.
                templates.append({"field": field, "descriptor": {
                    name: value for name, value in descriptor.items() if name in _FLOW_EDIT_FIXED},
                    "payload": dict(key[2])})
            if reference is not None:
                indices[reference] = indices[key] if key is not None else None
    return templates, indices


def _flow_edit_bindings(mutations, indices):
    if not isinstance(mutations, dict):
        return None
    bindings = []
    retained = _retained_flow_bindings(mutations)
    if retained is not None:
        for field, (template, identity, revision, variable) in retained:
            index = indices.get((id(template), field))
            if index is None:
                return None
            bindings.append([index, identity, revision, variable])
        return bindings
    for field, descriptor in mutations.items():
        key = _flow_edit_template_key(field, descriptor)
        if key is None:
            return None  # Unrecognized legacy descriptors remain lossless inline values.
        bindings.append([indices[key], descriptor["entity_id"], descriptor["expected_revision"],
                         {key: value for key, value in descriptor["payload"].items() if key != "field_key"}])
    return bindings



def _group_flow_edit_bindings(bindings):
    """Store identical row/OCC/payload bindings once without merging JSON types."""
    if bindings is None:
        return None
    groups, positions = [], {}
    for template, identity, revision, variable in bindings:
        # Ordinary bindings are row/project strings. Unusual extensions stay
        # separate; Python equality alone conflates bool/int and signed zeros.
        key = ((identity, revision, tuple(sorted(variable.items())))
               if all(type(value) is str for value in variable.values()) else None)
        position = positions.get(key) if key is not None else None
        if position is None:
            position = len(groups)
            groups.append([identity, revision, variable, []])
            if key is not None:
                positions[key] = position
        groups[position][3].append(template)
    return groups


def bind_flow_bucket_row_hash(metadata, payload, bucket_manifest):
    """Replace flat row checksums only for explicitly negotiated bucket rows.

    Source-to-normalized parity has already been checked. This binds the footer
    to the same row digests as the final root without hashing business rows again.
    """
    from costflow.services.flow_bucket_hash import (
        CONTEXT_SCHEMA,
        _hash,
        row_checksum_schema,
        row_content_hash,
    )
    from costflow.services.flow_row_store import freeze_flow_value

    expected_schema = row_checksum_schema(payload)
    if row_checksum_schema(bucket_manifest) != expected_schema:
        raise ReadModelUnavailable("FLOW row hash algorithm binding mismatch")
    presentation = dict(payload["presentation"])
    details = dict(presentation["metadata"])
    footer = dict(details["authoritative_footer"])
    if (footer.get("schema_version") not in {"flow_footer.v1", "flow_footer.bucket.v1"}
            or footer.get("schema_version") == "flow_footer.bucket.v1" and footer.get("row_content_hash_schema") != expected_schema):
        raise ReadModelUnavailable("bucket row publication requires a validated FLOW footer")
    row_hash = row_content_hash(bucket_manifest)
    if payload.get("total_count") != bucket_manifest["row_count"]:
        raise ReadModelUnavailable("bucket row publication count is inconsistent")
    footer.pop("content_hash", None)
    footer.update(schema_version="flow_footer.bucket.v1", row_content_hash_schema=expected_schema,
                  result_content_hash=row_hash, projection_revision=metadata["revision"], total_count=bucket_manifest["row_count"])
    footer["content_hash"] = _hash(footer)
    for key in ("full_content_hash", "result_content_hash"):
        if key in details:
            details[key] = row_hash
    details["authoritative_footer"] = footer
    presentation["metadata"] = details
    paging = {**payload["paging"], "full_content_hash": row_hash, "result_content_hash": row_hash}
    prepared = {**payload, "paging": paging, "presentation": presentation, "content_context_schema": CONTEXT_SCHEMA}
    # Metadata is shared by the index and encoder. Freezing once lets context
    # verification reuse shared-subtree hashes without copying business rows.
    return {key: value if key == "rows" else freeze_flow_value(value) for key, value in prepared.items()}


def _flow_bundle_parts(metadata, payload, *, bucket_index=None, row_encoding="normalized-row-arrays.v3", before_end=None):
    """Emit lossless row arrays; the end digest covers exact preceding frame bytes."""
    rows = payload["rows"]
    row_fields = sorted({key for row in rows for key in row if key != "values"})
    value_fields = sorted({key for row in rows for key in row["values"]})
    mirrored_positions = ()
    if row_encoding == "normalized-row-arrays.v6":
        from costflow.services.flow_row_profiles import MIRRORED_STRUCTURE_FIELDS

        mirrored_positions = tuple((position, key) for position, key in enumerate(value_fields)
                                   if key in MIRRORED_STRUCTURE_FIELDS and key in row_fields)
    row_vector_positions = tuple(index for index, key in enumerate(row_fields) if key in _FLOW_SHARED_VECTOR_FIELDS)
    value_vector_positions = tuple(index for index, key in enumerate(value_fields) if key in _FLOW_SHARED_VECTOR_FIELDS)
    vectors, vector_indices = _flow_shared_vectors(rows)
    edit_templates, edit_indices = _flow_edit_catalog(rows)
    profiles, profile_references, profile_positions = [], (), ()
    if row_encoding in {"normalized-row-arrays.v4", "normalized-row-arrays.v5", "normalized-row-arrays.v6"}:
        from costflow.services.flow_row_profiles import build_profiles

        profiles, profile_references = build_profiles(rows)
        positions = {key: position for position, key in enumerate(row_fields)}
        profile_positions = [tuple(positions[key] for key in profile) for profile in profiles]
    digest = hashlib.sha256()
    decoded_bytes = 0

    def emit(frame, *, hashed=True):
        nonlocal decoded_bytes
        # Admit an ordinary nested row as one bounded C encoding operation.
        # The byte cap is unchanged; large frames/text still stream in pieces.
        for part in _bounded_json_parts(frame, set(), max_nodes=4096):
            decoded_bytes += len(part)
            if decoded_bytes > MAX_JSON_BYTES:
                raise ReadModelUnavailable("complete FLOW bundle exceeds its decoded byte limit")
            if hashed:
                digest.update(part)
            yield part
        decoded_bytes += 1
        if decoded_bytes > MAX_JSON_BYTES:
            raise ReadModelUnavailable("complete FLOW bundle exceeds its decoded byte limit")
        if hashed:
            digest.update(b"\n")
        yield b"\n"

    yield from emit({"type": "header", "protocol": FLOW_BUNDLE_PROTOCOL,
        "bucket_root_schema": "flow_bucket_root.v1",
        "row_encoding": row_encoding, "envelope": metadata,
        "preferences_resource": "/runtime/flow/preferences",
        "expected_rows": len(rows), "row_fields": row_fields, "value_fields": value_fields})
    yield from emit({"type": "dictionary", "payload_metadata": {
        key: value for key, value in payload.items() if key != "rows"}, "shared_vectors": vectors, "edit_templates": edit_templates,
        **({"row_profiles": profiles} if row_encoding in {"normalized-row-arrays.v4", "normalized-row-arrays.v5", "normalized-row-arrays.v6"} else {})})
    column_layouts = {}
    for row_position, row in enumerate(rows):
        values = row["values"]
        row_array, row_refs = _flow_row_array(row_fields, row, vector_indices, row_vector_positions)
        value_array, value_missing = _flow_column_array(value_fields, values, column_layouts)
        value_array, value_refs = _flow_row_array(value_fields, values, vector_indices, value_vector_positions,
                                                 prepared_values=value_array)
        edit_bindings = _flow_edit_bindings(row.get("field_mutations"), edit_indices)
        if row_encoding in {"normalized-row-arrays.v5", "normalized-row-arrays.v6"}:
            edit_bindings = _group_flow_edit_bindings(edit_bindings)
        if edit_bindings is not None:
            row_array[row_fields.index("field_mutations")] = None
        profile_ref = None
        if row_encoding in {"normalized-row-arrays.v4", "normalized-row-arrays.v5", "normalized-row-arrays.v6"}:
            reference = profile_references[row_position]
            if reference >= 0:
                profile_ref = reference
                for position in profile_positions[reference]:
                    row_array[position] = None
        entry = [
            row_array, value_array,
            [index for index, key in enumerate(row_fields) if key not in row],
            value_missing,
            row_refs, value_refs, edit_bindings,
        ]
        if row_encoding in {"normalized-row-arrays.v4", "normalized-row-arrays.v5", "normalized-row-arrays.v6"}:
            entry.append(profile_ref)
        if row_encoding == "normalized-row-arrays.v6":
            mirrored = 0
            for bit, (position, key) in enumerate(mirrored_positions):
                if key in values and key in row and values[key] is row[key]:
                    value_array[position] = None
                    mirrored |= 1 << bit
            entry.append(mirrored)
        yield from emit({"type": "rows", "rows": [entry]})
    from costflow.services.flow_bucket_hash import FlowBucketIndex, _hash, bundle_root_context

    context = bundle_root_context(metadata, payload)
    buckets = bucket_index if bucket_index is not None else FlowBucketIndex(context, rows)
    if (not isinstance(buckets, FlowBucketIndex) or buckets.row_count != len(rows)
            or buckets.manifest()["context_hash"] != _hash(context)):
        raise ReadModelUnavailable("FLOW bundle bucket preparation binding mismatch")
    hash_schema = metadata.get("content_hash_schema", "snapshot_canonical.v1")
    if hash_schema not in {"snapshot_canonical.v1", FlowBucketIndex.schema}:
        raise ReadModelUnavailable("FLOW bundle content hash schema is unsupported")
    if hash_schema == FlowBucketIndex.schema and metadata.get("content_hash") != buckets.root:
        raise ReadModelUnavailable("FLOW bundle content root mismatch")
    footer = metadata.get("authoritative_footer") or {}
    if context.get("row_hash_schema") and (hash_schema != FlowBucketIndex.schema
            or footer.get("schema_version") != "flow_footer.bucket.v1"):
        raise ReadModelUnavailable("versioned FLOW rows require bucket checksum authority")
    if footer.get("schema_version") == "flow_footer.bucket.v1":
        from costflow.services.flow_bucket_hash import row_checksum_schema

        if (hash_schema != FlowBucketIndex.schema or footer.get("row_content_hash_schema") != row_checksum_schema(context)
                or metadata.get("full_content_hash") != buckets.row_content_hash
                or footer.get("result_content_hash") != buckets.row_content_hash
                or footer != payload.get("presentation", {}).get("metadata", {}).get("authoritative_footer")):
            raise ReadModelUnavailable("FLOW bundle row checksum binding mismatch")
    if before_end is not None:
        before_end()
    yield from emit({"type": "end", "bucket_manifest": buckets.manifest(), "actual_rows": len(rows),
        "full_content_hash": metadata["full_content_hash"],
        "body_sha256": digest.hexdigest(), "complete": True}, hashed=False)


def encode_flow_bundle(metadata, payload, *, bucket_index=None, row_encoding="normalized-row-arrays.v3", on_chunk=None, before_end=None):
    """Publish the protocol body once; request preferences are separate metadata."""
    if row_encoding not in {"normalized-row-arrays.v3", "normalized-row-arrays.v4", "normalized-row-arrays.v5", "normalized-row-arrays.v6"}:
        raise ReadModelUnavailable("unsupported FLOW row encoding")
    rows = payload.get("rows")
    paging = payload.get("paging") or {}
    if (payload.get("view_key") != "flow" or payload.get("complete") is not True
            or not isinstance(rows, list) or len(rows) != payload.get("total_count")
            or paging.get("has_more") or paging.get("next_cursor")
            or any(not isinstance(row, dict) or not isinstance(row.get("values"), (dict, FlowColumnValues)) for row in rows)):
        raise ReadModelUnavailable("FLOW bundle requires a verified complete row payload")
    output = io.BytesIO()
    for chunk in _compressed(_flow_bundle_parts(metadata, {**payload, "preferences": {}}, bucket_index=bucket_index, row_encoding=row_encoding, before_end=before_end)):
        output.write(chunk)
        if output.tell() > MAX_ENCODED_BYTES:
            raise ReadModelUnavailable("complete FLOW bundle exceeds its encoded byte limit")
        if on_chunk is not None:
            on_chunk(chunk)
    return output.getvalue()


async def streaming_flow_bundle_response(load):
    """Tee one shared cache construction through a bounded first-reader buffer.

    Disconnect detaches the reader; the existing cache build continues and can
    serve other readers. A cache hit follows the ordinary published-byte path.
    """
    import asyncio
    from collections import deque

    from anyio import CancelScope, from_thread

    changed = asyncio.Condition()
    chunks = deque()
    done = detached = emitted = False
    result = error = None

    async def send(chunk):
        nonlocal emitted
        async with changed:
            await changed.wait_for(lambda: detached or len(chunks) < 2)
            if not detached:
                chunks.append(chunk)
                emitted = True
                changed.notify_all()

    async def detach():
        nonlocal detached
        with CancelScope(shield=True):
            async with changed:
                detached = True
                chunks.clear()
                changed.notify_all()

    async def produce():
        nonlocal done, result, error
        try:
            result = await load(lambda chunk: from_thread.run(send, chunk))
        except Exception as exc:
            error = exc
        finally:
            async with changed:
                done = True
                changed.notify_all()

    producer = asyncio.create_task(produce())
    # Keep the task referenced throughout response iteration; construction is
    # additionally owned/shielded by RuntimeSnapshotCache, not the socket.
    try:
        async with changed:
            await changed.wait_for(lambda: emitted or done)
        if not emitted:
            await producer
            if error is not None:
                raise error
            return flow_bundle_response(result[0])
    except BaseException:
        await detach()
        raise

    async def body():
        try:
            while True:
                async with changed:
                    await changed.wait_for(lambda: chunks or done)
                    if chunks:
                        chunk = chunks.popleft()
                        changed.notify_all()
                    elif error is not None:
                        raise error
                    else:
                        break
                yield chunk
            await producer
        finally:
            await detach()

    class LiveBundleResponse(StreamingResponse):
        async def __call__(self, scope, receive, send):
            try:
                await super().__call__(scope, receive, send)
            finally:
                await detach()

    return LiveBundleResponse(body(), media_type=FLOW_BUNDLE_MEDIA_TYPE, headers={
        "Content-Encoding": "gzip", "X-CostFlow-Flow-Bundle": FLOW_BUNDLE_PROTOCOL,
        "Vary": "Accept-Encoding, X-CostFlow-Flow-Bundle, X-CostFlow-Flow-Row-Encoding",
        "Cache-Control": "private, no-store",
    })


def flow_bundle_response(payload):
    """Send published gzip directly; never decode it to add request preferences."""
    encoded = payload[FLOW_BUNDLE_GZIP_KEY]
    return StreamingResponse(
        (encoded[offset:offset + CHUNK_BYTES] for offset in range(0, len(encoded), CHUNK_BYTES)),
        media_type=FLOW_BUNDLE_MEDIA_TYPE, headers={
            "Content-Encoding": "gzip", "Content-Length": str(len(encoded)),
            "X-CostFlow-Flow-Bundle": FLOW_BUNDLE_PROTOCOL,
            "Vary": "Accept-Encoding, X-CostFlow-Flow-Bundle, X-CostFlow-Flow-Row-Encoding", "Cache-Control": "private, no-store",
        },
    )
