"""Fixed read-only receipt reconciliation, not whole-release qualification.

This module never returns the controller's terminal success flags. A receipt
proves job ownership/completion, not manual-field preservation or export parity.
"""

from __future__ import annotations

import json
import re
import uuid

TRANSACTION = "select current_setting('transaction_read_only') as readonly,current_setting('transaction_isolation') as isolation"
# All source inputs are protected byte-for-value, including their metadata.
PROTECTED = {
    name: (name, 'to_jsonb(t)', 'true') for name in (
        'source_transactions', 'cell_state', 'cloud_budget_rows',
        'cloud_budget_import_batches', 'cloud_project_budget_versions', 'cloud_project_budget_tabs')
}
OVERRIDES = "coalesce(nullif(t.leaf_overrides_json,''),'{}')::jsonb"
PROJECT_MANUAL = "t.recognized_project_state in ('user','manual_override','ignored')"
CODE_MANUAL = "t.recognized_cost_code_state in ('user','manual_override')"
AMOUNT_LEGACY = "coalesce(t.is_user_modified,0)<>0"
AMOUNT_ENABLED = ("case when " + OVERRIDES + "->>'__amount_origin_v1' in ('auto','manual','legacy_unknown') "
                  "then " + OVERRIDES + "->>'__amount_origin_v1'<>'auto' else " + AMOUNT_LEGACY + " end")


def _manual_spec(amount):
    # Match manual_source_amounts.amount_origin and the independent recognition
    # states. A row edited only for a note never freezes automatic project/code.
    expression = ("jsonb_build_object('row_id',t.row_id,'record_id',t.record_id,'is_deleted',t.is_deleted)"
        " || case when (" + amount + ") then jsonb_build_object('amount',t.split_amount) else '{}'::jsonb end"
        " || case when (" + PROJECT_MANUAL + ") then jsonb_build_object('project_id',t.recognized_project_id,"
        "'project_name',t.recognized_project_name,'project_state',t.recognized_project_state) else '{}'::jsonb end"
        " || case when (" + CODE_MANUAL + ") then jsonb_build_object('code',t.recognized_cost_code,"
        "'code_state',t.recognized_cost_code_state) else '{}'::jsonb end")
    return ('split_rows', expression, '(' + amount + ') or ' + PROJECT_MANUAL + ' or ' + CODE_MANUAL)


PROTECTED['manual_flow'] = _manual_spec(AMOUNT_LEGACY)
BUSINESS = {
    name: (name, "to_jsonb(t)-array['updated_at','created_at','revision','output_revision','input_revision','generated_at']", 'true')
    for name in ('cloud_contract_ledger', 'cloud_contract_ledger_lines',
        'business_contract_attribution_rows', 'business_flow_projection_leaf_rows',
        'business_project_financial_snapshot_read')
}
# Historical publication seals and revisions are not comparable business values.
BUSINESS['business_project_financial_snapshot_read'] = (
    'business_project_financial_current_read',
    "jsonb_build_object('org_id',t.org_id,'project_id',t.project_id,'values',"
    "(t.values - 'financial_output_revision') || case when jsonb_typeof(t.values->'financial_by_cost_code')='array' "
    "then jsonb_build_object('financial_by_cost_code',coalesce((select jsonb_agg(f.value-'pending_remark_override_revision' "
    "order by f.position) from jsonb_array_elements(t.values->'financial_by_cost_code') with ordinality f(value,position)),"
    "'[]'::jsonb)) else '{}'::jsonb end)", 'true')


def _projection_sql(table, expression, predicate):
    # All arguments come from the fixed module dictionaries, never a plan/request.
    return ("select count(*) as count,encode(sha256(convert_to(coalesce(string_agg(h,'' order by h),''),'UTF8')),'hex') as sha256 "
        "from (select encode(sha256(convert_to((" + expression + ")::text,'UTF8')),'hex') as h from public."
        + table + " t where coalesce(to_jsonb(t)->>'org_id','local')=%s and (" + predicate + ")) fixed")


PROTECTED_SQL = {name: _projection_sql(*spec) for name, spec in PROTECTED.items()}
MANUAL_ENABLED_SQL = _projection_sql(*_manual_spec(AMOUNT_ENABLED))
SET_REPEATABLE_READ = 'set transaction isolation level repeatable read'
BUSINESS_SQL = {name: _projection_sql(*spec) for name, spec in BUSINESS.items()}


def snapshot_statement_package(identity):
    validate_identity(identity)
    statements, parameters = fixed_statement_package(identity)
    return [*statements, TRANSACTION, SET_REPEATABLE_READ, MANUAL_ENABLED_SQL,
            *PROTECTED_SQL.values(), *BUSINESS_SQL.values()], [*parameters, (identity['org_id'],)]


def read_snapshot(connection, identity, *, business=False, manual_source_amounts_enabled=None):
    validate_identity(identity)
    state = connection.execute(TRANSACTION).fetchall()
    if state != [{'readonly': 'on', 'isolation': 'repeatable read'}]:
        raise ValueError('Readback requires an owned repeatable-read read-only transaction')
    queries = dict(BUSINESS_SQL if business else PROTECTED_SQL)
    if not business:
        if type(manual_source_amounts_enabled) is not bool:
            raise ValueError('Bound runtime manual-source-amounts configuration required')
        if manual_source_amounts_enabled:
            queries['manual_flow'] = MANUAL_ENABLED_SQL
    result = {}
    for key, query in queries.items():
        rows = connection.execute(query, (identity['org_id'],)).fetchall()
        if (len(rows) != 1 or type(rows[0]['count']) is not int or rows[0]['count'] < 0
                or not re.fullmatch('[0-9a-f]{64}', rows[0]['sha256'])):
            raise ValueError('Invalid fixed projection result')
        result[key] = rows[0]
    return result


def capture_before(io, owner, identity):
    io.contract_admission.guard(io, owner)
    observed = read_snapshot(io.active_contract_sessions[1], identity,
                             manual_source_amounts_enabled=_bound_amount_mode(io))
    expected = io.contract_admission.qualification.get('transition_readback', {}).get('protected_before')
    if observed != expected:
        raise ValueError('Protected pre-transition inputs differ from reviewed baseline')
    return observed


def verify_business(io, owner, identity, before):
    """Partial proof only. Native XLSX export readback remains separately required."""
    io.contract_admission.guard(io, owner)
    proof = io.contract_admission.qualification.get('transition_readback', {})
    connection = io.active_contract_sessions[1]
    if before != proof.get('protected_before') or read_snapshot(connection, identity,
            manual_source_amounts_enabled=_bound_amount_mode(io)) != before:
        raise ValueError('Protected source, budget or manual FLOW inputs changed')
    business = read_snapshot(connection, identity, business=True)
    if business != proof.get('business_after'):
        raise ValueError('Business terminal differs from reviewed projections')
    receipt = read_receipt(connection, identity, require_completed=True)
    return {'scope': 'database_only_not_export_qualification', 'protected': before,
            'business': business, 'receipt': receipt, 'export_verified': False}


def _bound_amount_mode(io):
    mode = getattr(io, 'contract_manual_source_amounts_enabled', None)
    reviewed = io.contract_admission.qualification.get('transition_readback', {}).get('manual_source_amounts_enabled')
    if type(mode) is not bool or type(reviewed) is not bool or mode != reviewed:
        raise ValueError('Runtime amount mode differs from reviewed configuration')
    return mode

RUN = ("select status,result from public.file_import_runs "
       "where org_id=%s and user_id=%s and run_id=%s and import_type='contract_ledger'")
JOURNAL = ("select status,actor_user_id,source_hash from public.business_source_contract_rebuilds "
           "where org_id=%s and rebuild_id=%s")
JOBS = ("select job_id,job_type,status,operation_id,diagnostics_id from public.business_compute_jobs "
        "where audit_id=(select result->>'audit_id' from public.file_import_runs "
        "where org_id=%s and user_id=%s and run_id=%s) order by job_id")


def fixed_statement_package(identity, audit_id=None):
    """Register these exact statements/parameters before opening the transport."""
    validate_identity(identity)

    return [RUN, JOURNAL, JOBS], [
        (identity['org_id'], identity['user_id'], identity['run_id']),
        (identity['org_id'], identity['rebuild_id']),
        (identity['org_id'], identity['user_id'], identity['run_id']),
    ]


def validate_identity(identity):
    try:
        valid = (identity['org_id'] == 'local'
                 and isinstance(identity['user_id'], str) and identity['user_id'] not in {'', 'local'}
                 and str(uuid.UUID(identity['run_id'])) == identity['run_id']
                 and re.fullmatch('[0-9a-f]{64}', identity['rebuild_id']))
    except (KeyError, ValueError, TypeError, AttributeError):
        valid = False
    if not valid:
        raise ValueError("Invalid transition identity binding")


def read_receipt(connection, identity, expected=None, *, require_completed=True):
    """Read saved values; expected is the reviewed original receipt identity.

The owner must place the connection in a read-only repeatable-read transaction
and independently authenticate the live actor before invoking this function.
Missing/changed/unfinished results fail closed; no writes or replay occur.
"""
    _, parameters = fixed_statement_package(identity)
    rows = connection.execute(RUN, parameters[0]).fetchall()
    if len(rows) != 1 or rows[0]['status'] != 'succeeded':
        raise ValueError("Transition import outcome not confirmed")
    result = rows[0]['result']
    if isinstance(result, str):
        result = json.loads(result)
    if not isinstance(result, dict):
        raise ValueError('Invalid transition persisted result')
    expected = expected or {**result, 'source_hash': None}
    keys = ('audit_id', 'operation_id', 'diagnostics_id', 'queued_jobs')
    if (not isinstance(result, dict) or any(result.get(k) != expected.get(k) for k in keys)
            or result.get('import_type') != 'contract_ledger'
            or (result.get('contract_rebuild') or {}).get('rebuild_id') != identity['rebuild_id']):
        raise ValueError("Transition receipt binding changed")
    journal = connection.execute(JOURNAL, parameters[1]).fetchall()
    if (len(journal) != 1 or journal[0]['status'] != 'applied'
            or journal[0]['actor_user_id'] != identity['user_id']
            or (expected.get('source_hash') is not None
                and journal[0]['source_hash'] != expected['source_hash'])):
        raise ValueError("Transition journal binding changed")
    jobs = connection.execute(JOBS, parameters[2]).fetchall()
    queued = expected.get('queued_jobs') or []
    by_id = {job['job_id']: job['job_type'] for job in queued}
    if (not queued or len(by_id) != len(queued) or len(jobs) != len(queued)
            or not set(by_id.values()) <= {'rebuild_split_rows', 'rebuild_vendor_resolution',
                'recalculate_contract_rollups', 'recalculate_supplier_rollups', 'recalculate_project_rollups'}
            or {job['job_id'] for job in jobs} != set(by_id)
            or any(job['job_type'] != by_id[job['job_id']]
                   or job['operation_id'] != expected['operation_id']
                   or job['diagnostics_id'] != expected['diagnostics_id']
                   or (require_completed and job['status'] != 'succeeded') for job in jobs)):
        raise ValueError("Transition jobs incomplete or changed")
    return {'run_id': identity['run_id'], 'rebuild_id': identity['rebuild_id'],
            'audit_id': expected['audit_id'], 'completed_job_count': sum(j['status']=='succeeded' for j in jobs),
            'receipt': result, 'jobs': jobs, 'source_hash': journal[0]['source_hash']}
