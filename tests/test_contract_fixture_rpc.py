"""No subprocesses or connections: bounded fixture protocol preparation."""
import hashlib
import io
import json
from types import SimpleNamespace

import pytest

from scripts.contract_fixture_rpc import FixtureRPC, render_client


def test_renderer_only_admits_exact_query_hashes_and_fixed_ledger_values():
    source = render_client(['select 1'], [['092', 'fixed.sql', 'fixed-hash']])
    compile(source, '<fixture-only-client>', 'exec')
    assert hashlib.sha256(b'select 1').hexdigest() in source
    assert 'assert params in LEDGER_RECORDS' in source
    assert 'contract_schema_fixture' in source
    assert 'subprocess' not in source and 'docker' not in source


def test_closed_client_pipe_fails_without_reconnect_or_retry():
    hello = {'event': 'connected', 'info': {'maintenance': dict(host='fixture', port=5432,
              dbname='contract_schema_fixture', transaction_status=0)}}
    process = SimpleNamespace(stdout=io.StringIO(json.dumps(hello) + '\n'), stdin=io.StringIO())
    rpc = FixtureRPC(process)
    with pytest.raises(RuntimeError, match='FixturePipeClosed'):
        rpc.connection('maintenance').execute('select 1')
    assert len(process.stdin.getvalue().splitlines()) == 1


def test_remaining_budget_expiry_marks_rpc_unknown_without_retry():
    import queue
    rpc = FixtureRPC.__new__(FixtureRPC)
    rpc.messages = queue.Queue()
    rpc.uncertain = False
    def expired(maximum):
        raise TimeoutError('execution deadline')
    rpc.remaining = expired
    with pytest.raises(TimeoutError, match='do not retry'):
        rpc._next()
    assert rpc.uncertain
