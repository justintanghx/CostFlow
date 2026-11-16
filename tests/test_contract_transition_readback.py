import copy
from types import SimpleNamespace

import pytest

from scripts.contract_transition_readback import JOBS, JOURNAL, RUN, read_receipt


@pytest.mark.parametrize('failure', ['', 'run', 'journal', 'job', 'extra_job'])
def test_fixed_receipt_readback_rejects_drift_without_writing(failure):
    identity = dict(org_id='local', user_id='owner',
        run_id='a4ed0514-7d8f-4e93-8293-b59417049d27', rebuild_id='a' * 64)
    expected = dict(audit_id='audit', operation_id='op', diagnostics_id='diag', source_hash='b' * 64,
        queued_jobs=[dict(job_id='job', job_type='rebuild_split_rows')])
    saved = {**expected, 'import_type': 'contract_ledger',
        'contract_rebuild': {'rebuild_id': identity['rebuild_id']}}
    rows = {RUN: [dict(status='succeeded', result=saved)],
        JOURNAL: [dict(status='applied', actor_user_id='owner', source_hash='b' * 64)],
        JOBS: [dict(job_id='job', job_type='rebuild_split_rows', status='succeeded',
                    operation_id='op', diagnostics_id='diag')]}
    if failure == 'run':
        rows[RUN][0]['status'] = 'applying'
    if failure == 'journal':
        rows[JOURNAL][0]['actor_user_id'] = 'other'
    if failure == 'job':
        rows[JOBS][0]['status'] = 'running'
    if failure == 'extra_job':
        rows[JOBS].append(copy.deepcopy(rows[JOBS][0]))
    seen = []

    def execute(query, parameters):
        assert query.startswith('select ')
        seen.append((query, parameters))
        return SimpleNamespace(fetchall=lambda: rows[query])

    connection = SimpleNamespace(execute=execute)
    if failure:
        with pytest.raises(ValueError):
            read_receipt(connection, identity, expected)
        if failure == 'job':
            pending = read_receipt(connection, identity, require_completed=False)
            assert pending['completed_job_count'] == 0
            assert pending['jobs'][0]['status'] == 'running'
    else:
        result = read_receipt(connection, identity, expected)
        assert result['completed_job_count'] == 1
        assert 'result' not in result  # A receipt is not release qualification.
        assert len(seen) == 3


@pytest.mark.parametrize('failure', ['', 'transaction', 'expected'])
def test_protected_baseline_uses_fixed_queries_and_rejects_drift(failure):
    from scripts.contract_transition_readback import (
        PROTECTED_SQL,
        TRANSACTION,
        capture_before,
        read_snapshot,
    )

    identity = dict(org_id='local', user_id='owner',
        run_id='a4ed0514-7d8f-4e93-8293-b59417049d27', rebuild_id='a' * 64)
    queries = []

    def execute(query, parameters=()):
        queries.append(query)
        if query == TRANSACTION:
            return SimpleNamespace(fetchall=lambda: [{'readonly': 'off' if failure == 'transaction' else 'on',
                'isolation': 'repeatable read'}])
        assert query in PROTECTED_SQL.values() and parameters == ('local',)
        return SimpleNamespace(fetchall=lambda: [{'count': 3, 'sha256': 'b' * 64}])

    connection = SimpleNamespace(execute=execute)
    expected = {key: dict(count=3, sha256='b' * 64) for key in PROTECTED_SQL}
    if failure == 'expected':
        expected['manual_flow']['sha256'] = 'c' * 64
    io = SimpleNamespace(contract_manual_source_amounts_enabled=False, active_contract_sessions=(None, connection), contract_admission=SimpleNamespace(
        guard=lambda *_: None, qualification={'transition_readback': {'protected_before': expected, 'manual_source_amounts_enabled': False}}))
    if failure in {'transaction', 'expected'}:
        with pytest.raises(ValueError):
            capture_before(io, object(), identity)
    else:
        assert capture_before(io, object(), identity) == expected
        assert read_snapshot(connection, identity, manual_source_amounts_enabled=False) == expected

