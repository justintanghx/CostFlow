"""Contract orchestration and fail-closed owner-bound release adapter.

No retry of a mutation with an uncertain outcome; all such exceptions require
keeping the external writer drain. No exception here authorizes rollback.
"""
from __future__ import annotations

import importlib
import json
import re
import unicodedata
from datetime import datetime

from contract_transition_readback import (
    SET_REPEATABLE_READ,
    TRANSACTION,
    capture_before,
    read_receipt,
    verify_business,
)
from contract_transition_transport import CandidateAPI

RANKS = '''import json,sys
from business_api.compute_projection_jobs import compute_job_dependency_rank
raw=sys.stdin.buffer.read(8193)
if len(raw)>8192: raise ValueError('rank input too large')
types=json.loads(raw)
if type(types) is not list or not 1<=len(types)<=32 or any(type(t) is not str or len(t)>128 for t in types): raise ValueError('rank input invalid')
print(json.dumps([compute_job_dependency_rank(t) for t in types]))
'''


class TransitionOutcomeUnknown(RuntimeError):
    """Keep drain: committed state is not yet fully verified."""
    keep_drained = True
    rollback_safe = False


EXCHANGE_KEYS = frozenset(('nonce', 'client_source_hash', 'run_id', 'rebuild_id',
    'candidate_image', 'org_id', 'project_id', 'protocol', 'deadline'))


def _exchange(value, io, identity):
    """Validate public duplex binding, not the probe's financial qualification."""
    binding = value.get('binding') if type(value) is dict else None
    if type(binding) is not dict or set(binding) != EXCHANGE_KEYS:
        raise ValueError('Native export exchange binding missing')
    if (any(type(binding[k]) is not str or not re.fullmatch('[0-9a-f]{64}', binding[k])
            for k in ('nonce', 'client_source_hash', 'rebuild_id'))
            or binding['run_id'] != identity.run_id or binding['rebuild_id'] != identity.rebuild_id
            or binding['candidate_image'] != io.plan['candidate_image']
            or binding['org_id'] != identity.org_id
            or binding['protocol'] != 'costflow.native_export_duplex.live.v1'
            or type(binding['project_id']) is not str or not 1 <= len(binding['project_id']) <= 128
            or any(unicodedata.category(c).startswith('C') for c in binding['project_id'])):
        raise ValueError('Native export exchange identity rejected')
    deadline = datetime.fromisoformat(binding['deadline'])
    if deadline.tzinfo is None or deadline != io.deadline or deadline <= io.clock():
        raise ValueError('Native export exchange deadline rejected')
    return dict(binding)


def _bridge():
    try:
        bridge = importlib.import_module('contract_transition_export')
    except ImportError:
        raise ValueError('Native export bridge unavailable; confirmation prohibited') from None
    for name in ('preflight_native_export', 'validate_native_export_preflight',
                 'verify_live_native_export', 'validate_native_export_result'):
        if not callable(getattr(bridge, name, None)):
            raise ValueError('Native export bridge incomplete; confirmation prohibited')
    return bridge


def _binding(value, io, identity, schema):
    if (type(value) is not dict or value.get('schema') != schema
            or value.get('candidate_image') != io.plan['candidate_image']
            or value.get('run_id') != identity.run_id or value.get('rebuild_id') != identity.rebuild_id):
        raise ValueError('Native export evidence binding rejected')
    return value


def preflight_before_changes(io, owner, identity):
    """Pre-change static capture qualification; store no session credentials."""
    from contract_source_preflight import validate_reviewed_source

    validate_reviewed_source(io, owner, identity)
    bridge = _bridge()
    proof = _binding(bridge.preflight_native_export(io, owner, identity), io, identity,
                     'contract_native_export_preflight.v1')
    # Keep only the known non-secret binding, never arbitrary bridge payloads.
    exchange = _exchange(proof, io, identity)
    io.contract_export_preflight = {key: proof[key] for key in (
        'schema', 'candidate_image', 'run_id', 'rebuild_id')}
    io.contract_export_preflight['binding'] = exchange
    return dict(io.contract_export_preflight)


def _read(io, action):
    runtime = io.active_contract_sessions[1]
    with runtime.transaction(read_only=True):
        runtime.execute(SET_REPEATABLE_READ)
        if runtime.execute(TRANSACTION).fetchall() != [{'readonly': 'on', 'isolation': 'repeatable read'}]:
            raise ValueError('Readback transaction binding rejected')
        return action(runtime)


def _ranks(io, api, types):
    if not 1 <= len(types) <= 32 or len(set(types)) != len(types):
        raise ValueError('Receipt job types invalid')
    cid = api._target()
    remaining = int((io.deadline - io.clock()).total_seconds()) - 2
    if remaining <= 0:
        raise ValueError('Transition deadline expired')
    result = json.loads(io.run([io.cfg.get('docker_executable', 'docker'), 'exec', '-i',
        cid, 'python', '-c', RANKS], input=json.dumps(types).encode(), timeout=min(30, remaining)))
    if (type(result) is not list or len(result) != len(types) or len(set(result)) != len(result)
            or any(type(rank) is not int or rank < 0 or rank > 100 for rank in result)):
        raise ValueError('Candidate dependency ranks invalid')
    if api._target() != cid:
        raise ValueError('Candidate changed during dependency read')
    return dict(zip(types, result, strict=True))


def _execute_transition(io, owner, identity):
    """Private mutation/readback sequence; its values are not release flags."""
    bridge = _bridge()  # All required implementations must exist before any write.
    early = _binding(getattr(io, 'contract_export_preflight', None), io, identity,
             'contract_native_export_preflight.v1')
    early_binding = _exchange(early, io, identity)
    # The identity/probe/TAR/export stream has exactly one probe response.
    # Revalidate saved evidence without initiating another stdin exchange.
    fresh = _binding(bridge.validate_native_export_preflight(io, owner, identity, early), io, identity,
             'contract_native_export_preflight.v1')
    if _exchange(fresh, io, identity) != early_binding:
        raise ValueError('Native export preflight exchange changed')
    api = CandidateAPI(io, owner, identity)
    api.authenticate()
    bound = {key: getattr(identity, key) for key in ('org_id', 'user_id', 'run_id', 'rebuild_id')}
    before = _read(io, lambda _: capture_before(io, owner, bound))
    # Once confirm is attempted, any failure retains the drain. Never infer an
    # aborted transaction from a missing receipt in a single fresh snapshot.
    try:
        try:
            response = api.confirm()
        except RuntimeError:
            response = None
        saved = _read(io, lambda conn: read_receipt(conn, bound, require_completed=False))
        original = {**saved['receipt'], 'source_hash': saved['source_hash']}
        if response is not None:
            for key in ('audit_id', 'operation_id', 'diagnostics_id', 'queued_jobs', 'contract_rebuild'):
                if response.get(key) != original.get(key):
                    raise ValueError('Confirm response differs from original receipt')
        ranks = _ranks(io, api, sorted({job['job_type'] for job in saved['jobs']}))
        ordered = sorted(saved['jobs'], key=lambda job: (ranks[job['job_type']], job['job_id']))
        for job in ordered:
            current = _read(io, lambda conn: read_receipt(conn, bound, original, require_completed=False))
            state = next(item['status'] for item in current['jobs'] if item['job_id'] == job['job_id'])
            if state == 'succeeded':
                continue
            if state != 'queued':
                raise ValueError('Original job is not safely runnable')
            try:
                reply = api.run_job(job['job_id'])
            except RuntimeError:
                reply = None
            current = _read(io, lambda conn: read_receipt(conn, bound, original, require_completed=False))
            if reply is not None and any(reply.get(key) != value for key, value in (
                    ('run_id', identity.run_id), ('rebuild_id', identity.rebuild_id), ('job_id', job['job_id']))):
                raise ValueError('Job response binding rejected')
            if next(item['status'] for item in current['jobs'] if item['job_id'] == job['job_id']) != 'succeeded':
                raise ValueError('Original job completion not established')
        # Bind the final read to the SAME original receipt, in a fresh snapshot.
        def terminal(conn):
            read_receipt(conn, bound, original, require_completed=True)
            return verify_business(io, owner, bound, before)
        business = _read(io, terminal)
        result = bridge.verify_live_native_export(io, owner, identity, api, business)
        verified = bridge.validate_native_export_result(io, owner, identity, business, result)
        _binding(verified, io, identity, 'contract_native_export_verified.v1')
        if _exchange(verified, io, identity) != early_binding:
            raise ValueError('Native export final exchange changed')
        if (any(type(verified.get(key)) is not str or not 1 <= len(verified[key]) <= 256
                or not verified[key].strip()
                or any(unicodedata.category(char).startswith('C') for char in verified[key])
                for key in ('facts_revision', 'summary_revision'))
                or any(type(verified.get(key)) is not str or not re.fullmatch('[0-9a-f]{64}', verified[key])
                       for key in ('facts_content_hash', 'summary_content_hash', 'xlsx_sha256', 'readback_content_hash'))):
            raise ValueError('Native export evidence incomplete')
        return business, verified
    except Exception:
        raise TransitionOutcomeUnknown('Transition not fully verified; keep drained and reconcile original receipt') from None



def run_transition(io, owner, identity):
    """Compatibility wrapper: offline evidence never authorizes release."""
    business, verified = _execute_transition(io, owner, identity)
    return {'scope': 'offline_transition_evidence_not_release_qualification',
            'business_readback': business, 'native_export': verified}


def _schema_versions(io, owner):
    from release_io import FixedContractSchemaPhase

    from business_api import source_contract_schema as schema

    phase = io.backend.contract_schema_phase
    if (type(phase) is not FixedContractSchemaPhase or phase.admission is not io.contract_admission
            or phase.progress.owner is not owner or phase.progress.state != 'candidate_outcome_pending'
            or phase.database.owner is not owner
            or phase.database.release_io is not io):
        raise ValueError('Production schema owner binding rejected')
    io.contract_admission.guard(io, owner)
    owner.assert_owned()
    rows = phase.database.read_ledger()
    schema.validate_ledger(rows, phase.baseline, applied=True)
    runtime = phase.database.read_runtime_schema()
    schema.validate_schema_readback(runtime['checks'], trigger_body=runtime['body'], root=phase.root)
    contracts = schema.migration_contracts(phase.root)
    # Derive from the actual complete, validated ledger, never a passed constant.
    wanted = {row['version'] for row in contracts}
    return sorted(row['migration_version'] for row in rows if row['migration_version'] in wanted)


def _terminal_release_proof(io, owner, identity, business, native, versions):
    from contract_transition_export import _guard, validate_native_export_result
    from contract_transition_readback import BUSINESS_SQL, PROTECTED_SQL

    _guard(io, owner, identity)
    if (type(business) is not dict
            or business.get('scope') != 'database_only_not_export_qualification'
            or set(business.get('protected', {})) != set(PROTECTED_SQL)
            or set(business.get('business', {})) != set(BUSINESS_SQL)):
        raise ValueError('Complete original business projections required')
    for collection in ('protected', 'business'):
        for row in business[collection].values():
            if (type(row) is not dict or set(row) != {'count', 'sha256'}
                    or type(row['count']) is not int or row['count'] < 0
                    or type(row['sha256']) is not str
                    or not re.fullmatch('[0-9a-f]{64}', row['sha256'])):
                raise ValueError('Invalid original projection shape')
    bound = {key: getattr(identity, key) for key in ('org_id', 'user_id', 'run_id', 'rebuild_id')}
    # A new RO/RR snapshot, not a comparison to the pre-export transaction.
    fresh = _read(io, lambda conn: verify_business(io, owner, bound, business['protected']))
    if fresh != business:
        raise ValueError('Business terminal changed after native export')
    jobs = fresh['receipt']['jobs']
    types = {job['job_type'] for job in jobs}
    # Original producer always queues these three; split/vendor are conditional
    # on source records, so do not impose them on an empty-source transition.
    if not {'recalculate_contract_rollups', 'recalculate_supplier_rollups',
            'recalculate_project_rollups'} <= types:
        raise ValueError('Original contract terminal jobs incomplete')
    verified = validate_native_export_result(io, owner, identity, fresh, native)
    if (verified.get('scope') != 'current_native_artifact_and_original_contract_db_readback'
            or io.contract_input_phase != 'complete'):
        raise ValueError('Original native terminal proof missing')
    actual_versions = _schema_versions(io, owner)
    if actual_versions != versions:
        raise ValueError('Migration ledger changed during business transition')
    expected = io.contract_admission.qualification['transition_readback']
    protected = fresh['protected']
    observed = fresh['business']
    flags = {
        'current_manual_choices_preserved': protected == expected['protected_before'],
        'ledger_replacement_readback': all(observed[k] == expected['business_after'][k]
            for k in ('cloud_contract_ledger', 'cloud_contract_ledger_lines')),
        'reidentification_readback': all(observed[k] == expected['business_after'][k]
            for k in ('business_contract_attribution_rows', 'business_flow_projection_leaf_rows')),
        'summary_export_readback': (verified == native and
            observed['business_project_financial_snapshot_read'] ==
            expected['business_after']['business_project_financial_snapshot_read']),
    }
    if not all(flags.values()):
        raise ValueError('Production terminal projections differ')
    io.contract_admission.guard(io, owner)
    return {'result': 'passed', 'candidate_image': verified['candidate_image'],
            'migration_versions': actual_versions, **flags}


def make_owner_bound_transition(io):
    """Fixed owner hook; external production admission remains mandatory."""
    def owner_bound_transition(owner):
        from contract_transition_export import (
            _guard,
            _require_registered_dependencies,
            validate_native_export_preflight,
        )

        identity = getattr(io, 'contract_transition_identity', None)
        _guard(io, owner, identity)
        early = getattr(io, 'contract_export_preflight', None)
        validate_native_export_preflight(io, owner, identity, early)
        _require_registered_dependencies()  # Unchanged production qualification gate.
        from contract_source_preflight import verify_source_preview

        CandidateAPI(io, owner, identity).authenticate()
        source = verify_source_preview(io, owner, identity)
        versions = _schema_versions(io, owner)  # Read-only, before any confirm.
        try:
            business, native = _execute_transition(io, owner, identity)
            terminal_source = verify_source_preview(io, owner, identity, terminal=True)
            if (terminal_source != source
                    or business['receipt']['source_hash'] != source['source_hash']):
                raise ValueError('Reviewed source changed across confirmation')
            return _terminal_release_proof(io, owner, identity, business, native, versions)
        except BaseException:
            raise TransitionOutcomeUnknown(
                'Production terminal unverified; keep drained and reconcile original receipt') from None

    return owner_bound_transition
