"""Reviewed original capture -> durable preview binding; no Lark/network writes.

The independent production qualification must reference an existing original
source-contract-import.v1 file. This module never manufactures that evidence.
"""
from __future__ import annotations

import hashlib
import json
import secrets
from pathlib import Path

SOURCE_BODY = "parsed_state::text"
SOURCE_WHERE = " from public.file_import_runs where org_id=%s and user_id=%s and run_id=%s and import_type='contract_ledger'"
SOURCE_PREVIEW_SQL = (
    "select run_id::text as run_id,org_id,user_id,import_type,status,base_revision,"
    "preview_token_hash,file_hash,file_bytes,filename,"
    "preview_metadata->>'parsed_fingerprint' as parsed_fingerprint,"
    "(preview_metadata->'request'->>'import_type'='contract_ledger' and "
    "preview_metadata->'request'->>'org_id'=org_id and "
    "preview_metadata->'request'->'base_revision'=to_jsonb(base_revision) and "
    "coalesce(preview_metadata->'request'->'source_binding','null'::jsonb)='null'::jsonb and "
    "coalesce(preview_metadata->'request'->'scheduled_authorization','null'::jsonb)='null'::jsonb) as request_bound,"
    "octet_length(convert_to("
    + SOURCE_BODY + ",'UTF8')) as body_length" + SOURCE_WHERE
)
SOURCE_CHUNK_SQL = (
    "select replace(encode(substring(convert_to(" + SOURCE_BODY
    + ",'UTF8') from %s::integer for %s::integer),'base64'),chr(10),'') as chunk" + SOURCE_WHERE
)
SOURCE_CHUNK_BYTES = 1024 * 1024



def _require(value):
    if not value:
        raise ValueError('Reviewed source preview binding rejected')


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result)
        result[key] = value
    return result


def _json(raw):
    return json.loads(raw, object_pairs_hook=_unique,
                      parse_constant=lambda _: _require(False))


def _reviewed_capture(reference):
    from business_api.file_imports import MAX_IMPORT_FILE_BYTES
    from business_api.source_contract_import import parse_capture_manifest

    _require(type(reference) is dict and set(reference) == {'path', 'sha256'})
    path = Path(reference['path'])
    _require(path.is_absolute() and path.is_file() and not path.is_symlink())
    _require(path.stat().st_size <= MAX_IMPORT_FILE_BYTES)
    with path.open('rb') as stream:
        raw = stream.read(MAX_IMPORT_FILE_BYTES + 1)
    _require(len(raw) <= MAX_IMPORT_FILE_BYTES
             and hashlib.sha256(raw).hexdigest() == reference['sha256'])
    payload = _json(raw)
    _require(type(payload) is dict)
    rows, metadata = parse_capture_manifest(payload)
    _require(metadata['mode'] == 'replace_all_recoverable')
    return raw, rows, metadata


def _validate_preview(row, identity, raw, rows, metadata, *, terminal):
    from business_api.file_imports import ParsedImportFile
    from business_api.import_lifecycle import PostgresImportLifecycleStore
    from business_api.secure_file_imports import _verify_durable_preview_binding
    from business_api.source_contract_import import SOURCE_KIND, digest
    from business_api.source_contract_rebuild import replacement_id

    _require(type(terminal) is bool and type(row) is dict)
    _require(row.get('status') == ('succeeded' if terminal else 'awaiting_confirmation'))
    _require(all(row.get(k) == getattr(identity, k) for k in ('run_id', 'org_id', 'user_id'))
             and row.get('import_type') == 'contract_ledger')
    _require(type(row.get('base_revision')) is int and row['base_revision'] == identity.base_revision)
    _require(type(row.get('preview_token_hash')) is str and secrets.compare_digest(
        row['preview_token_hash'], PostgresImportLifecycleStore._token_hash(identity.preview_token)))
    parsed_state = _json(row['parsed_state'])
    preview = _json(row['preview_metadata'])
    _require(type(parsed_state) is dict and type(preview) is dict)
    parsed = ParsedImportFile(**parsed_state)
    request = preview.get('request')
    _require(type(request) is dict and request.get('import_type') == 'contract_ledger'
             and request.get('org_id') == identity.org_id
             and type(request.get('base_revision')) is int
             and request['base_revision'] == identity.base_revision
             and request.get('source_binding') is None
             and request.get('scheduled_authorization') is None)
    _require(parsed.import_type == parsed.entity_type == 'contract_ledger'
             and parsed.source_kind == SOURCE_KIND and parsed.rows == rows
             and parsed.source_metadata == metadata)
    _require(replacement_id(metadata) == identity.rebuild_id
             and digest(parsed.rows) == metadata['source_hash'])
    _require(row.get('file_hash') == hashlib.sha256(raw).hexdigest()
             and type(row.get('file_bytes')) is int and row['file_bytes'] == len(raw))
    # Use the original immutable-upload + parsed fingerprint contract unchanged.
    _verify_durable_preview_binding({**row, 'preview_metadata': preview, 'upload_payload': raw}, parsed=parsed)
    return {'run_id': identity.run_id, 'rebuild_id': identity.rebuild_id,
            'org_id': identity.org_id, 'user_id': identity.user_id,
            'base_revision': identity.base_revision, 'source_hash': metadata['source_hash'],
            'schema_digest': metadata['schema_digest'], 'expected_ledger_hash': metadata['expected_ledger_hash'],
            'file_sha256': row['file_hash'], 'parsed_fingerprint': preview['parsed_fingerprint']}


def verify_source_preview(io, owner, identity, *, terminal=False):
    from contract_transition_export import _guard

    _guard(io, owner, identity)
    reference = io.contract_admission.qualification.get('source_capture')
    try:
        raw, rows, metadata = _reviewed_capture(reference)
        bound = {k: getattr(identity, k) for k in ('org_id', 'user_id', 'run_id', 'rebuild_id')}
        _require_interactive_profile(metadata)
        saved = io.active_contract_sessions[1].read_contract_source_preview(bound, reference)
        _require(len(saved) == 1)
        result = _validate_preview(saved[0], identity, raw, rows, metadata, terminal=terminal)
    except (ValueError, TypeError, KeyError, OSError, AttributeError):
        raise ValueError('Reviewed source preview binding rejected') from None
    _guard(io, owner, identity)
    return result


def validate_reviewed_source(io, owner, identity):
    """Static source reference validation under the original pre-change owner."""
    from contract_transition_export import _guard

    from business_api.source_contract_rebuild import replacement_id

    _guard(io, owner, identity)
    try:
        _, _, metadata = _reviewed_capture(io.contract_admission.qualification.get('source_capture'))
        _require_interactive_profile(metadata)
        _require(replacement_id(metadata) == identity.rebuild_id)
    except (ValueError, TypeError, KeyError, OSError, AttributeError):
        raise ValueError('Reviewed source preview binding rejected') from None
    _guard(io, owner, identity)


def _require_interactive_profile(metadata):
    # Original run_replacement_job rejects reset jobs: they have a dedicated route.
    if metadata.get('historical_contract_reset') is not None:
        raise ValueError('Historical reset requires its original dedicated execution channel')


def _pg_json_text_bound(value):
    """Upper jsonb text bytes: escaped Unicode and expanded exponent numbers."""
    from decimal import Decimal

    if value is None or type(value) is bool:
        return len(json.dumps(value))
    if type(value) is str:
        return len(json.dumps(value, ensure_ascii=True).encode('ascii'))
    if type(value) in (int, float):
        wire = json.dumps(value, allow_nan=False)
        return max(len(wire), len(format(Decimal(wire), 'f')))
    if type(value) is list:
        return 2 + sum(_pg_json_text_bound(v) for v in value) + 2 * max(0, len(value)-1)
    if type(value) is dict and all(type(k) is str for k in value):
        return 2 + sum(_pg_json_text_bound(k)+2+_pg_json_text_bound(v) for k,v in value.items()) + 2*max(0,len(value)-1)
    raise ValueError('Original source JSON shape rejected')


def durable_source_limit(reference, filename):
    """Bound the original native ParsedImportFile, not arbitrary durable metadata.

    Reviewed rows/schema/receipt occur once, source_columns repeats schema names,
    filename is the durable original name, other parser fields are fixed defaults.
    The request is checked in the header and is NOT included in this large body.
    """
    from dataclasses import asdict

    from business_api.file_imports import ParsedImportFile
    from business_api.source_contract_import import SOURCE_KIND

    _require(type(filename) is str)
    _, rows, metadata = _reviewed_capture(reference)
    parsed = ParsedImportFile(import_type='contract_ledger', entity_type='contract_ledger',
        source_kind=SOURCE_KIND, source_key='sfh_contracts', source_detail=filename,
        source_columns=[field['field_name'] for field in metadata['schema']],
        rows=rows, source_metadata=metadata,
        warnings=['Full recoverable ledger replacement: old ledger edits are replaced; '
                  'manual flow choices are preserved or retained as pending.'])
    return _pg_json_text_bound(asdict(parsed))
