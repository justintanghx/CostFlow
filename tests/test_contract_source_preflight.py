"""Original import-schema fixtures only; no real Lark or production qualification."""
import base64
import copy
import hashlib
import json
import re
import sys
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import contract_source_preflight as source  # noqa: E402
from contract_production_sessions import ExistingPsqlSession  # noqa: E402
from contract_transition_identity import ContractTransitionIdentity  # noqa: E402
from test_source_contract_import import manifest  # noqa: E402

from business_api.file_imports import ParsedImportFile  # noqa: E402
from business_api.import_lifecycle import PostgresImportLifecycleStore  # noqa: E402
from business_api.secure_file_imports import _parsed_fingerprint  # noqa: E402
from business_api.source_contract_import import SOURCE_KIND, parse_capture_manifest  # noqa: E402
from business_api.source_contract_rebuild import replacement_id  # noqa: E402


@pytest.fixture
def preview(tmp_path):
    payload = manifest()
    payload.update(mode='replace_all_recoverable', operation_scope='organization', expected_ledger_hash='a'*64)
    raw = json.dumps(payload).encode()
    rows, metadata = parse_capture_manifest(payload)
    parsed = ParsedImportFile(import_type='contract_ledger', entity_type='contract_ledger',
                              source_kind=SOURCE_KIND, rows=rows, source_metadata=metadata)
    identity = ContractTransitionIdentity('private-bearer', 'private-session', 'actor', 'local',
        '58a4462e-0931-4ed2-a11d-c3e0aa39345a', 'private-preview-token', 3, replacement_id(metadata))
    request = dict(import_type='contract_ledger', org_id='local', base_revision=3)
    row = dict(run_id=identity.run_id, org_id='local', user_id='actor', import_type='contract_ledger',
               status='awaiting_confirmation', base_revision=3,
               preview_token_hash=PostgresImportLifecycleStore._token_hash(identity.preview_token),
               file_hash=hashlib.sha256(raw).hexdigest(), file_bytes=len(raw),
               preview_metadata=json.dumps(dict(request=request, parsed_fingerprint=_parsed_fingerprint(parsed))),
               parsed_state=json.dumps(asdict(parsed)))
    path = tmp_path/'original-import.json'
    path.write_bytes(raw)
    reference = dict(path=str(path), sha256=hashlib.sha256(raw).hexdigest())
    return identity, row, raw, rows, metadata, reference


def test_original_schema_and_persisted_binding_before_and_after(preview):
    identity, row, raw, rows, metadata, reference = preview
    assert source._reviewed_capture(reference) == (raw, rows, metadata)
    proof = source._validate_preview(row, identity, raw, rows, metadata, terminal=False)
    row['status'] = 'succeeded'
    assert source._validate_preview(row, identity, raw, rows, metadata, terminal=True) == proof
    assert not any(s in repr(proof) for s in (identity.bearer, identity.actor_session_id, identity.preview_token))
    assert 'preview_token_hash' not in proof


@pytest.mark.parametrize('key,value', [('status','applying'), ('status','succeeded'), ('run_id','other'),
    ('org_id','other'), ('user_id','other'), ('base_revision',4), ('base_revision',True),
    ('preview_token_hash','bad'), ('file_hash','b'*64), ('file_bytes',1)])
def test_wrong_durable_binding_rejected(preview, key, value):
    identity, row, raw, rows, metadata, _ = preview
    row[key] = value
    with pytest.raises((ValueError, RuntimeError)):
        source._validate_preview(row, identity, raw, rows, metadata, terminal=False)


@pytest.mark.parametrize('change', ['rows','kind','source_hash','schema','reset','derived_reset','fingerprint','request','scheduled','source_binding'])
def test_parsed_and_request_tamper_rejected(preview, change):
    identity, row, raw, rows, metadata, _ = preview
    parsed = json.loads(row['parsed_state'])
    preview_metadata = json.loads(row['preview_metadata'])
    if change == 'rows':
        parsed['rows'][0]['fields']['final'] = 999
    if change == 'kind':
        parsed['source_kind'] = 'fixture'
    if change == 'source_hash':
        parsed['source_metadata']['source_hash'] = 'b'*64
    if change == 'schema':
        parsed['source_metadata']['schema'] = []
    if change == 'reset':
        parsed['source_metadata']['historical_contract_reset'] = {}
    if change == 'derived_reset':
        parsed['source_metadata']['historical_reset_rebuild_id'] = identity.rebuild_id
    if change == 'fingerprint':
        preview_metadata['parsed_fingerprint'] = 'b'*64
    if change == 'request':
        preview_metadata['request']['base_revision'] = 4
    if change in ('scheduled','source_binding'):
        preview_metadata['request']['scheduled_authorization' if change == 'scheduled' else 'source_binding'] = {}
    row['parsed_state'] = json.dumps(parsed)
    row['preview_metadata'] = json.dumps(preview_metadata)
    with pytest.raises((ValueError, RuntimeError)):
        source._validate_preview(row, identity, raw, rows, metadata, terminal=False)


def test_reset_parser_support_is_separate_from_controller_channel(preview):
    *_, reference = preview
    path = Path(reference['path'])
    payload = json.loads(path.read_bytes())
    payload['historical_contract_reset'] = {'plan_hash': 'a'*64}
    raw = json.dumps(payload).encode()
    path.write_bytes(raw)
    reference['sha256'] = hashlib.sha256(raw).hexdigest()
    _, _, metadata = source._reviewed_capture(reference)
    assert metadata['historical_contract_reset'] == payload['historical_contract_reset']
    with pytest.raises(ValueError, match='dedicated execution channel'):
        source._require_interactive_profile(metadata)


@pytest.mark.parametrize('fault', [None, 'maintenance', 'recovery', 'wrong_identity', 'active'])
def test_fixed_source_query_runtime_pair_only(monkeypatch, preview, fault):
    import contract_publication_queries as queries
    monkeypatch.setattr(queries, 'verify_original_sources', lambda: None)
    actual_identity, original, raw, _, _, reference = preview
    identity = {k: getattr(actual_identity,k) for k in ('org_id','user_id','run_id','rebuild_id')}
    body = original['parsed_state'].encode()
    header = {k:v for k,v in original.items() if k not in ('parsed_state','preview_metadata')}
    header.update(body_length=len(body), filename='source.json', request_bound=True,
        parsed_fingerprint=json.loads(original['preview_metadata'])['parsed_fingerprint'])
    session = object.__new__(ExistingPsqlSession)
    session.read_only = fault != 'maintenance'
    session._publication_identity = None if fault == 'recovery' else copy.deepcopy(identity)
    session.info = SimpleNamespace(transaction_status=2 if fault == 'active' else 0)
    session.guard = lambda: None
    calls = []
    @contextmanager
    def transaction(*, read_only):
        assert read_only is True
        calls.append('begin')
        yield
        calls.append('end')
    session.transaction = transaction
    session.execute = lambda sql: SimpleNamespace(fetchall=lambda: [{'readonly':'on','isolation':'repeatable read'}])
    def request(sql, *, rows):
        calls.append(sql)
        assert rows is True and "org_id=E'local' and user_id=E'actor'" in sql
        if ' as body_length' in sql:
            return [header]
        match = re.search(r" from ([0-9]+)::bigint::integer for ([0-9]+)::bigint::integer", sql)
        assert match
        offset, size = map(int, match.groups())
        return [{'chunk':base64.b64encode(body[offset-1:offset-1+size]).decode()}]
    session._request = request
    if fault == 'wrong_identity':
        identity['run_id'] = 'foreign'
    if fault:
        with pytest.raises(ValueError):
            session.read_contract_source_preview(identity, reference)
        assert calls == []
    else:
        result = session.read_contract_source_preview(identity, reference)
        assert source._validate_preview(result[0], actual_identity, *source._reviewed_capture(reference), terminal=False)['source_hash']

        assert calls[0] == 'begin' and calls[-1] == 'end'


@pytest.mark.parametrize('value', ['中😀\n\t"\\', 1e308, 1e-308, 1.0, 10**100, {'x':[True,None,'😀']}])
def test_jsonb_expansion_budget(value):
    from decimal import Decimal
    if type(value) is float:
        actual = format(Decimal(json.dumps(value)), 'f')
    else:
        actual = json.dumps(value, ensure_ascii=False)
    assert source._pg_json_text_bound(value) >= len(actual.encode())


def test_exact_original_upload_limit_not_reduced_to_line_size(preview):
    from business_api.file_imports import MAX_IMPORT_FILE_BYTES
    _, _, raw, _, _, reference = preview
    padded = raw + b' ' * (MAX_IMPORT_FILE_BYTES-len(raw))
    path = Path(reference['path'])
    path.write_bytes(padded)
    reference['sha256'] = hashlib.sha256(padded).hexdigest()
    assert len(source._reviewed_capture(reference)[0]) == MAX_IMPORT_FILE_BYTES
    with path.open('ab') as stream:
        stream.write(b' ')
    with pytest.raises(ValueError):
        source._reviewed_capture(reference)


@pytest.mark.parametrize('case', ['unicode', 'large', 'short', 'extra', 'base64', 'length', 'request'])
def test_fixed_chunks_full_utf8_then_original_fingerprint(monkeypatch, tmp_path, case):
    import contract_publication_queries as queries
    monkeypatch.setattr(queries, 'verify_original_sources', lambda: None)
    payload = manifest()
    payload.update(mode='replace_all_recoverable', operation_scope='organization', expected_ledger_hash='a'*64)
    payload['capture']['records'][0]['fields']['extra'] = ('x'*(17*1024*1024) if case == 'large' else '') + '中😀汉字'
    raw = json.dumps(payload, ensure_ascii=False).encode()
    path = tmp_path/'chunk-source.json'
    path.write_bytes(raw)
    ref = {'path':str(path), 'sha256':hashlib.sha256(raw).hexdigest()}
    rows, metadata = parse_capture_manifest(payload)
    parsed = ParsedImportFile(import_type='contract_ledger', entity_type='contract_ledger',
        source_kind=SOURCE_KIND, rows=rows, source_metadata=metadata)
    body = json.dumps(asdict(parsed), ensure_ascii=False).encode()
    if case == 'large':
        assert len(body) > 16*1024*1024
    chunk_size = 1024*1024 if case == 'large' else 7
    monkeypatch.setattr(source, 'SOURCE_CHUNK_BYTES', chunk_size)
    if case == 'unicode':
        assert any(_split_utf8(body[i:i+chunk_size]) for i in range(0,len(body),chunk_size))
    identity = ContractTransitionIdentity('bearer','session','actor','local',
        '58a4462e-0931-4ed2-a11d-c3e0aa39345a','token',0,replacement_id(metadata))
    bound = {k:getattr(identity,k) for k in ('org_id','user_id','run_id','rebuild_id')}
    header = dict(run_id=identity.run_id,org_id='local',user_id='actor',import_type='contract_ledger',
        status='awaiting_confirmation',base_revision=0,preview_token_hash=PostgresImportLifecycleStore._token_hash('token'),
        file_hash=ref['sha256'],file_bytes=len(raw),filename='chunk-source.json',
        parsed_fingerprint=_parsed_fingerprint(parsed),request_bound=case!='request',
        body_length=len(body)+(1 if case=='length' else 0))
    session=object.__new__(ExistingPsqlSession)
    session.read_only=True
    session._publication_identity=bound
    session.info=SimpleNamespace(transaction_status=0)
    session.guard=lambda: None
    @contextmanager
    def transaction(*,read_only):
        assert read_only
        yield
    session.transaction=transaction
    session.execute=lambda sql:SimpleNamespace(fetchall=lambda:[{'readonly':'on','isolation':'repeatable read'}])
    calls=[]
    def request(sql,*,rows):
        assert rows
        if ' as body_length' in sql:
            return [header]
        match=re.search(r' from ([0-9]+)::bigint::integer for ([0-9]+)::bigint::integer',sql)
        start,size=map(int,match.groups())
        calls.append((start,size))
        chunk=body[start-1:start-1+size]
        if case=='short':
            chunk=chunk[:-1]
        if case=='extra':
            chunk+=b'x'
        return [{'chunk':'!' if case=='base64' else base64.b64encode(chunk).decode()}]
    session._request=request
    if case in ('unicode','large'):
        saved=session.read_contract_source_preview(bound,ref)
        assert source._validate_preview(saved[0],identity,raw,rows,metadata,terminal=False)['source_hash']==metadata['source_hash']
        assert calls==[(i+1,min(chunk_size,len(body)-i)) for i in range(0,len(body),chunk_size)]
    else:
        with pytest.raises(ValueError):
            session.read_contract_source_preview(bound,ref)


def _split_utf8(raw):
    try:
        raw.decode('utf-8')
    except UnicodeDecodeError:
        return True
    return False


@pytest.mark.parametrize('kind', ['missing', 'reset'])
def test_static_source_rejection_precedes_probe_or_confirm(monkeypatch, preview, kind):
    import contract_transition_callback as callback
    import contract_transition_export as export
    identity, _, _, _, _, reference = preview
    if kind == 'reset':
        path=Path(reference['path'])
        payload=json.loads(path.read_bytes())
        payload['historical_contract_reset']={'plan_hash':'a'*64}
        raw=json.dumps(payload).encode()
        path.write_bytes(raw)
        reference['sha256']=hashlib.sha256(raw).hexdigest()
    io=SimpleNamespace(contract_admission=SimpleNamespace(qualification={'source_capture':reference} if kind=='reset' else {}))
    monkeypatch.setattr(export,'_guard',lambda *a:None)
    monkeypatch.setattr(callback,'_bridge',lambda:pytest.fail('probe reached after source rejection'))
    with pytest.raises(ValueError):
        callback.preflight_before_changes(io,object(),identity)
