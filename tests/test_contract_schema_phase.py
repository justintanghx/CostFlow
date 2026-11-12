"""Exercise the original transaction with a fixed isolated schema adapter."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import image_only_controller as controller  # noqa: E402
from phase9_business_api_deploy import _source_contract_preparation  # noqa: E402
from release_io import FixedContractSchemaPhase  # noqa: E402

from business_api import source_contract_schema as schema  # noqa: E402


class Owner:
    def assert_owned(self):
        pass


class Database:
    def __init__(self, plan, lost=False):
        self.rows = [dict(migration_version=r['version'], filename=r['filename'], sha256=r['ledger_sha256'])
                     for r in plan['baseline']]
        self.lost, self.calls = lost, 0

    def read_ledger(self):
        return list(self.rows)

    def read_baseline_schema_absent(self):
        return not any(row['migration_version'] == '091' for row in self.rows)

    def apply_fixed_091_092(self, contracts):
        self.calls += 1
        assert tuple(r['version'] for r in contracts) == ('091', '092')
        self.rows.extend(dict(migration_version=r['version'], filename=r['filename'], sha256=r['ledger_sha256']) for r in contracts)
        if self.lost:
            raise TimeoutError('commit response lost')

    def read_runtime_schema(self):
        body = schema.migration_contracts(ROOT)[1]['sql'].split('language plpgsql as $$', 1)[1].split('$$;', 1)[0]
        return dict(checks=dict.fromkeys(schema.schema_checks(), True), body=body)


class Backend:
    def __init__(self, phase, scope='isolated-rehearsal'):
        self.contract_schema_phase = phase
        self.plan = {'io': {'scope': scope}}
        self.lock_owner = Owner()
        self.events = []

    def __getattr__(self, name):
        def call(*args):
            self.events.append((name, args))
            if name == 'replace':
                self.replacement_started = True
        return call


def setup(lost=False):
    plan = _source_contract_preparation()
    database = Database(plan, lost)
    phase = FixedContractSchemaPhase(plan, database, root=ROOT, scope='isolated-rehearsal')
    return database, Backend(phase)


def test_original_transaction_applies_exact_pair_after_drain_before_replace():
    database, backend = setup()
    original = database.apply_fixed_091_092
    def apply(contracts):
        assert backend.events[-1][0] == 'drained_readback'
        assert not any(name == 'replace' for name, _ in backend.events)
        original(contracts)
    database.apply_fixed_091_092 = apply
    controller.transaction(backend)
    assert database.calls == 1
    assert backend.events[-1] == ('record', ('deployed',))
    assert backend.contract_schema_phase.progress.state == 'candidate_observed'


def test_lost_commit_reply_never_retries_or_enters_image_recovery():
    database, backend = setup(lost=True)
    with pytest.raises(controller.UncertainCommandOutcome):
        controller.transaction(backend)
    assert database.calls == 1
    assert not any(name in {'replace', 'resume_original', 'recover_ingress'} for name, _ in backend.events)
    backend.contract_schema_phase.reconcile(backend.lock_owner)
    assert backend.contract_schema_phase.progress.state == 'additive_schema_verified'
    with pytest.raises(RuntimeError, match='retried'):
        backend.contract_schema_phase.apply(backend.lock_owner)


def test_fixed_phase_cannot_enter_production_or_fake_compatible_recovery():
    database, backend = setup()
    backend.plan['io']['scope'] = 'production'
    with pytest.raises(RuntimeError, match='not admitted'):
        controller.transaction(backend)
    assert database.calls == 0
    with pytest.raises(RuntimeError, match='isolated'):
        FixedContractSchemaPhase(_source_contract_preparation(), database, root=ROOT, scope='production')
    backend.plan['io']['scope'] = 'isolated-rehearsal'
    backend.contract_schema_phase.apply(backend.lock_owner)
    with pytest.raises(RuntimeError, match='not qualified'):
        backend.contract_schema_phase.require_retained_schema_recovery(backend.lock_owner)


def test_lost_rollback_reply_can_only_be_reconciled_to_exact_baseline():
    database, backend = setup()
    def rolled_back(contracts):
        database.calls += 1
        raise TimeoutError('rollback reply lost')
    database.apply_fixed_091_092 = rolled_back
    with pytest.raises(controller.UncertainCommandOutcome):
        controller.transaction(backend)
    backend.contract_schema_phase.reconcile(backend.lock_owner)
    assert backend.contract_schema_phase.progress.state == 'aborted_baseline_retained'
    assert not any(name in {'replace', 'resume_original'} for name, _ in backend.events)
    with pytest.raises(RuntimeError, match='retried'):
        backend.contract_schema_phase.apply(backend.lock_owner)


def test_candidate_unknown_is_recorded_and_readonly_reconciled():
    database, backend = setup()
    def replace(reverse):
        raise controller.UncertainCommandOutcome('daemon response lost')
    backend.replace = replace
    with pytest.raises(controller.UncertainCommandOutcome):
        controller.transaction(backend)
    assert backend.contract_schema_phase.progress.state == 'uncertain_candidate'
    backend.contract_schema_phase.reconcile_candidate(backend.lock_owner, 'unknown')
    assert backend.contract_schema_phase.progress.state == 'uncertain_candidate'
    backend.contract_schema_phase.reconcile_candidate(backend.lock_owner, 'exact_candidate_ready')
    assert backend.contract_schema_phase.progress.state == 'candidate_observed'
