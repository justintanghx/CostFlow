"""One fixed, opt-in isolated source verification after genuine desktop login."""
from __future__ import annotations

import os
import threading
import time
import weakref
from datetime import UTC, datetime, timedelta
from pathlib import Path

from PyQt6.QtCore import QObject, QThread, pyqtSignal, pyqtSlot

from costflow.services.i18n import t

SOURCES = ('project_master', 'vendor_master', 'speed_lark', 'payment',
           'sfh_budget', 'budget_directory', 'sfh_contracts', 'adu_contracts')
CLEANUP_AT = datetime(2026, 11, 4, 14, 7, 57, tzinfo=UTC)
TARGET = {'database': 'costflow_api_shadow', 'role': 'costflow_api_shadow_task5',
          'unix_socket': True, 'org_id': 'local',
          'source_commit': '2c36a6aecc4bbb948bd8c8e059098c89e9c9b05a'}


TEST_PLAN_SHA256 = '7f0b5b9f88881253d5132f84e088d387ec5fa945b7cda317df5320fb42c9db4d'


def verification_plan_for_bridge(module, now=None):
    """Only the reviewed008 bridge selects immutable117 test slots."""
    if getattr(module, 'PLAN_SHA256', None) != TEST_PLAN_SHA256:
        return verification_plan(now)
    now = now or datetime.now(UTC)
    if now.tzinfo is None or now.astimezone(UTC) + timedelta(hours=1) >= CLEANUP_AT:
        raise ValueError('isolated_test_window_not_available')
    return module.load_plan(Path(module.__file__).resolve().parent / 'source-test-plan.json')


def verification_plan(now=None):
    """Use real future UTC times; never forge the date or reopen an old slot."""
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        raise ValueError('isolated_clock_requires_aware_time')
    now = now.astimezone(UTC)
    first = now.replace(second=0, microsecond=0) + timedelta(minutes=2)
    last = first + timedelta(minutes=25)
    if first.date() != last.date() or now + timedelta(hours=1) >= CLEANUP_AT:
        raise ValueError('isolated_clock_window_not_available')
    return {source: {'time_zone': 'UTC', 'local_time':
                     (first + timedelta(minutes=delay)).strftime('%H:%M:%S')}
            for source, delay in zip(SOURCES, (0, 2, 5, 13, 16, 19, 22, 25), strict=True)}


class IsolatedSourceVerificationWorker(QThread):
    """Owned by the existing window's close coordinator until cleanup finishes."""
    outcome = pyqtSignal(object)

    def __init__(self, *, client, target, driver, plan, recorder=None, parent=None,
                 source_test_plan=False, standard_names_only=False,
                 retained_payment_repair=False, job_scope=None, cleanup_previous027=False):
        super().__init__(parent)
        self._client = client
        self._target = dict(target)
        self._driver = driver
        self._plan = plan
        self._source_test_plan = source_test_plan
        self._standard_names_only = standard_names_only
        self._retained_payment_repair = retained_payment_repair
        self._job_scope = dict(job_scope or {})
        self._cleanup_previous027 = cleanup_previous027
        self._original_master_results = {}
        self._project_published = False
        self._project_cleanup_confirmed = False
        self._project_cleanup_error_class = None
        self._cancelled = threading.Event()
        self._recorder = recorder or (lambda record: None)

    def cancel(self):
        self._cancelled.set()
        self.requestInterruption()

    def _project_status(self, source='project_master'):
        if source not in {'project_master', 'vendor_master'}:
            raise ValueError('isolated_directory_source_changed')
        route = 'project-master' if source == 'project_master' else 'vendor-master'
        value = self._client._request('GET', '/api-sources/' + route + '/nightly',
                                      timeout_seconds=10)
        if not isinstance(value, dict) or value.get('source_id') != source:
            raise ValueError('isolated_project_status_changed')
        return value

    @staticmethod
    def _project_clock(status, revision, clock, *, enabled):
        config = status.get('config') or {}
        return (type(config.get('config_revision')) is int
                and config['config_revision'] == revision
                and config.get('enabled') is enabled
                and config.get('publish_enabled') is enabled
                and all(config.get(key) == value for key, value in clock.items()))

    def _disable_project_clock(self, baseline, revision, clock):
        source = getattr(self, '_directory_source', 'project_master')
        route = 'project-master' if source == 'project_master' else 'vendor-master'
        current = self._project_status(source)
        # A failed enable may still be unresolved. Never turn a read of the
        # old disabled baseline into a claim that a timed-out write cannot commit.
        if current.get('config') == baseline.get('config'):
            return
        if not self._project_clock(current, revision, clock, enabled=True):
            raise ValueError('isolated_project_clock_ownership_changed')
        try:
            disabled = self._client._request(
                'PUT', '/api-sources/' + route + '/nightly',
                payload=dict(clock, enabled=False, expected_config_revision=revision),
                timeout_seconds=10)
        except Exception:
            # Resolve an uncertain acknowledgement by readback; never reissue PUT.
            disabled = self._project_status(source)
        if (not isinstance(disabled, dict)
                or not self._project_clock(disabled, revision + 1, clock, enabled=False)):
            raise ValueError('isolated_project_clock_cleanup_unverified')
        self._project_cleanup_confirmed = True

    def _run_project_directory(self):
        if self._source_test_plan:
            return self._run_project_directory_test()
        from costflow.services.business_api_client import BusinessApiClient

        if self._target != TARGET or not isinstance(self._client, BusinessApiClient):
            raise ValueError('isolated_verified_client_required')
        workflow = self._plan.get('workflow') if isinstance(self._plan, dict) else None
        if workflow not in {None, 'project_directory_only', 'vendor_directory_only'}:
            raise ValueError('isolated_directory_source_changed')
        source = 'vendor_master' if workflow == 'vendor_directory_only' else 'project_master'
        self._directory_source = source
        reconciliation_only = isinstance(self._plan, dict) and self._plan.get('execution') == 'reconciliation'
        if reconciliation_only and source != 'vendor_master':
            raise ValueError('isolated_directory_source_changed')
        self._reconciliation_only = reconciliation_only
        route = 'project-master' if source == 'project_master' else 'vendor-master'
        baseline = self._project_status(source)
        config = baseline.get('config') or {}
        revision = config.get('config_revision')
        if (baseline.get('worker_state') != 'running' or type(revision) is not int
                or revision < 1 or config.get('enabled') is not False
                or config.get('publish_enabled') is not False):
            raise ValueError('isolated_project_disabled_baseline_required')
        now = datetime.now(UTC)
        due = (now + timedelta(minutes=2)).replace(microsecond=0)
        if now + timedelta(minutes=56) >= CLEANUP_AT:
            raise ValueError('isolated_project_window_not_available')
        # Carry the real due date as well as its clock across UTC midnight.
        # The server rejects any prior day's due_at before configuration activation.
        clock = {'time_zone': 'UTC', 'local_time': due.strftime('%H:%M:%S')}
        previous_receipt = (baseline.get('latest_slot') or {}).get('publication_receipt') or {}
        previous_head = (baseline.get('financial') or {}).get('source_head') or {}
        if reconciliation_only and (baseline.get('execution_mode') != 'reconciliation'
                or (baseline.get('latest_slot') or {}).get('state') != 'published'
                or previous_head != self._plan.get('retained_vendor_source')):
            raise ValueError('isolated_vendor_retained_source_unverified')
        deadline = time.monotonic() + 3300
        may_own_clock = True
        primary_error = None
        last_financial_failure = None
        try:
            if self._cancelled.is_set():
                raise ValueError('isolated_project_cancelled')
            try:
                enabled = self._client._request(
                    'PUT', '/api-sources/' + route + '/nightly',
                    payload=dict(clock, enabled=True, expected_config_revision=revision),
                    timeout_seconds=10)
            except Exception as error:
                if getattr(error, 'code', None) == 'api_source_schedule_config_revision_changed':
                    # A definite CAS rejection belongs to a concurrent actor,
                    # even if that actor selected the same clock by coincidence.
                    may_own_clock = False
                    raise
                enabled = self._project_status(source)
            if (not isinstance(enabled, dict)
                    or not self._project_clock(enabled, revision + 1, clock, enabled=True)):
                raise ValueError('isolated_project_enable_unverified')
            activated = datetime.fromisoformat(enabled['config']['activated_at'].replace('Z', '+00:00'))
            if activated.tzinfo is None or activated >= due or datetime.now(UTC) >= due:
                raise ValueError('isolated_project_fresh_clock_required')
            while time.monotonic() < deadline:
                if self._cancelled.is_set():
                    raise ValueError('isolated_project_cancelled')
                status = self._project_status(source)
                if not self._project_clock(status, revision + 1, clock, enabled=True):
                    raise ValueError('isolated_project_clock_ownership_changed')
                slot = status.get('latest_slot') or {}
                if reconciliation_only:
                    financial = status.get('financial') or {}
                    ready_revision = financial.get('ready_financial_revision')
                    failure = status.get('last_tick_failure')
                    if isinstance(failure, dict):
                        name = failure.get('error_class')
                        name = name if name in {'ValueError','TimeoutError','ReadModelUnavailable',
                            'InsufficientPrivilege','LockNotAvailable','QueryCanceled','OperationalError','PoolTimeout'} else 'OtherError'
                        code = failure.get('code')
                        code = code if code in {'api_vendor_retained_payment_unready',
                            'api_vendor_retained_payment_outcome_unknown','api_vendor_retained_payment_output_missing',
                            'api_atomic_prior_inputs_pending'} else None
                        state = failure.get('sqlstate')
                        state = state if state in {'42501','23505','40001','40P01','57014','55P03',
                            '42P01','42703','23502','23503','23514','25006','57P01','08006','08001','53300'} else None
                        fingerprint = (name,code,state)
                        if fingerprint != last_financial_failure:
                            self._recorder({'status':'financial_pending','code':'isolated_vendor_financial_pending',
                                'error_class':name,'safe_code':code,'sqlstate':state})
                            last_financial_failure = fingerprint
                    if (status.get('execution_mode') != 'reconciliation'
                            or slot != (baseline.get('latest_slot') or {})
                            or financial.get('source_head') != previous_head):
                        raise ValueError('isolated_vendor_retained_source_unverified')
                    if (financial.get('financial_state') == 'ready'
                            and financial.get('financial_is_current') is True
                            and type(ready_revision) is int and ready_revision > 0
                            and financial.get('displayed_financial_revision') == ready_revision):
                        self._project_published = True  # The source is retained, never recollected.
                        return
                    self._cancelled.wait(1)
                    continue
                if slot.get('config_revision') == revision + 1:
                    if slot.get('slot_date') != due.date().isoformat():
                        raise ValueError('isolated_project_slot_date_changed')
                    if slot.get('state') not in {'ready', 'running', 'published'}:
                        raise ValueError('isolated_project_source_failed')
                    if slot.get('state') == 'published':
                        receipt = slot.get('publication_receipt') or {}
                        head = (status.get('financial') or {}).get('source_head') or {}
                        source_hash = receipt.get('source_hash')
                        if (receipt.get('source_id') != source
                                or receipt.get('slot_date') != due.date().isoformat()
                                or not isinstance(receipt.get('claim_id'), str)
                                or not receipt['claim_id']
                                or receipt['claim_id'] == previous_receipt.get('claim_id')
                                or not isinstance(receipt.get('batch_id'), str)
                                or not receipt['batch_id']
                                or receipt['batch_id'] in {previous_receipt.get('batch_id'),
                                                           previous_head.get('batch_id')}
                                or not isinstance(source_hash, str) or len(source_hash) != 64
                                or any(ch not in '0123456789abcdef' for ch in source_hash)
                                or head.get('source_version') != source_hash
                                or type(head.get('revision')) is not int):
                            raise ValueError('isolated_project_new_publication_unverified')
                        changed_head = (
                            source_hash not in {previous_head.get('source_version'),
                                                previous_receipt.get('source_hash')}
                            and head.get('batch_id') == receipt['batch_id']
                            and head['revision'] > previous_head.get('revision', 0))
                        # A scheduled unchanged vendor capture owns a new receipt,
                        # while its immutable source head correctly stays put.
                        # The host reader separately verifies the batch payload and
                        # explicit changed=False result before any final audit.
                        retained_vendor_head = (
                            source == 'vendor_master' and head == previous_head
                            and source_hash == previous_head.get('source_version'))
                        if not (changed_head or retained_vendor_head):
                            raise ValueError('isolated_project_new_publication_unverified')
                        self._project_published = True
                        financial = status.get('financial') or {}
                        ready_revision = financial.get('ready_financial_revision')
                        # Source publication precedes its qualified output transaction.
                        # Keep this clock/child alive until that exact output is current.
                        if (financial.get('financial_state') == 'ready'
                                and financial.get('financial_is_current') is True
                                and type(ready_revision) is int and ready_revision > 0
                                and financial.get('displayed_financial_revision') == ready_revision):
                            return
                self._cancelled.wait(1)
            raise ValueError('isolated_project_source_timeout')
        except BaseException as error:
            primary_error = error
            raise
        finally:
            if may_own_clock:
                try:
                    self._disable_project_clock(baseline, revision + 1, clock)
                except BaseException as cleanup_error:
                    name = type(cleanup_error).__name__
                    classes = {'ValueError', 'BusinessApiAuthError', 'BusinessApiUnavailable',
                               'BusinessApiError', 'ForwardIdentityError', 'ReadTimeout',
                               'ConnectTimeout', 'ConnectError', 'PoolTimeout', 'RemoteProtocolError',
                               'TimeoutError', 'CancelledError'}
                    self._project_cleanup_error_class = name if name in classes else 'OtherError'
                    if primary_error is None:
                        raise

    def _run_project_directory_test(self):
        """Use the admitted directory test identity; never reopen a daily slot."""
        from urllib.parse import urlencode

        from costflow.services.business_api_client import BusinessApiClient

        if self._target != TARGET or not isinstance(self._client, BusinessApiClient):
            raise ValueError('isolated_verified_client_required')
        module = self._plan
        checked = module.FixedHostControl(cancel_event=self._cancelled).call('preflight')
        if (checked.get('status') != 'preflight_verified'
                or checked.get('baseline_sha256') != module.digest(checked.get('config_baseline'))):
            raise ValueError('isolated_project_preflight_unverified')
        plan = module.validate_plan(checked.get('plan'))
        source_id = {'project_directory_only': 'project_master',
                     'vendor_directory_only': 'vendor_master'}.get(plan.get('workflow'))
        if source_id is None or plan.get('execution') != 'source_test':
            raise ValueError('isolated_project_test_plan_required')
        identity = plan['sources'][source_id]
        baseline = self._project_status(source_id)
        config = baseline.get('config') or {}
        if config.get('enabled') is not False or config.get('publish_enabled') is not False:
            raise ValueError('isolated_project_disabled_baseline_required')
        base = '/api-sources/tests/' + source_id
        result_path = base + '/result?' + urlencode(identity)
        deadline = time.monotonic() + 3300
        posted, generation, claim = False, 0, None
        while time.monotonic() < deadline:
            if self._cancelled.is_set():
                raise ValueError('isolated_project_cancelled')
            if datetime.now(UTC) >= CLEANUP_AT:
                raise ValueError('isolated_project_window_not_available')
            result = self._client._request('GET', result_path, timeout_seconds=10)
            if (not isinstance(result, dict) or result.get('source_id') != source_id
                    or any(result.get(key) != value for key, value in identity.items())):
                raise ValueError('isolated_project_test_identity_changed')
            current = result.get('generation', 0)
            if (type(current) is not int or not generation <= current <= 3
                    or current == generation and claim is not None and result.get('claim_id') != claim):
                raise ValueError('isolated_project_test_claim_changed')
            generation, claim = current, result.get('claim_id')
            status = result.get('status')
            if status == 'published':
                module.validate_source(source_id, dict(identity, generation=generation,
                    claim_id=claim, publication_receipt=result.get('receipt')), plan)
                source = result.get('source_readback')
                if (not isinstance(source, dict) or source.get('batch_id') != result['receipt']['batch_id']
                        or source.get('source_id') != source_id
                        or source_id == 'project_master' and (source.get('hierarchy_verified') is not True
                            or source.get('hierarchy_matches_source') is not True
                            or source.get('parent_current_differences') != 0)
                        or type(source.get('member_count')) is not int or source['member_count'] < 1):
                    raise ValueError('isolated_project_readback_unverified')
                if self._project_status(source_id).get('config') != config:
                    raise ValueError('isolated_project_clock_ownership_changed')
                self._directory_source = source_id
                self._project_published = True
                self._project_cleanup_confirmed = True  # Daily clock stayed disabled.
                return result
            if status in {'failed', 'cancelled'}:
                raise ValueError('isolated_project_source_failed')
            if status == 'not_started' and result.get('run_state') == 'absent' and generation == 0 and not posted:
                posted = True  # A lost acknowledgement is resolved by GET, never another POST.
                try:
                    self._client._request('POST', base + '/start', payload=identity, timeout_seconds=10)
                except Exception:
                    pass
            elif status not in {'not_started', 'accepted', 'outcome_unknown', 'retry_wait'}:
                raise ValueError('isolated_project_test_state_changed')
            self._cancelled.wait(1)
        raise ValueError('isolated_project_timeout')

    def _run_cleanup_previous027(self):
        """Only the original cancel endpoint, never an old job retry or SQL write."""
        from costflow.services.business_api_client import BusinessApiClient
        original = {'job_id': '0d15d231a005416fb06fdb997edf93e4',
            'job_type': 'recalculate_project_rollups', 'audit_id': '0d9c0dc1555847a3b76136f31e25e640',
            'operation_id': 'ede41f024a2e4cfea0e8a9e04362664a',
            'diagnostics_id': 'cdd74a4538ae48f9ba4f4de0428c6ea2'}
        if (self._target != TARGET or not isinstance(self._client, BusinessApiClient)
                or os.environ.get('COSTFLOW_FIXED8_CANCEL_027') != '1'):
            raise ValueError('isolated_previous_cleanup_not_authorized')
        route = '/jobs/' + original['job_id']
        before = self._client._request('GET', route, timeout_seconds=10)
        def verify(value):
            return (isinstance(value, dict) and all(value.get(k) == v for k, v in original.items())
                and value.get('attempts') == 2 and value.get('output_revision') in (None, 0))
        if not verify(before) or before.get('status') not in {'failed', 'cancelled'}:
            raise ValueError('isolated_previous_job_state_changed')
        if before['status'] != 'cancelled':
            try:
                after = self._client._request('POST', route + '/cancel', timeout_seconds=10)
            except Exception:
                after = self._client._request('GET', route, timeout_seconds=10)
            if not verify(after) or after.get('status') != 'cancelled':
                raise ValueError('isolated_previous_cancel_unverified')
        self._recorder({'status': 'not_started', 'code': 'isolated_previous_job_cancelled',
            'cleanup_only': True, 'job_id': original['job_id'], 'job_status': 'cancelled'})

    def _record_original_master_error(self, error, phase):
        # Preserve the first failure before cleanup/readback can fail as well.
        # Exception messages and arbitrary arguments never leave this method.
        classes = {'ValueError', 'BindingBlocked', 'HostActionBlocked',
                   'BusinessApiAuthError', 'BusinessApiUnavailable', 'BusinessApiError',
                   'ReadTimeout', 'ConnectTimeout', 'ConnectError', 'PoolTimeout',
                   'RemoteProtocolError', 'TimeoutError', 'CancelledError', 'ForwardIdentityError'}
        codes = {'isolated_original_master_grant_unverified', 'isolated_original_master_timeout', 'isolated_original_master_import_unverified', 'isolated_original_master_receipt_changed', 'isolated_original_master_clock_changed', 'isolated_original_master_cleanup_owner_changed', 'isolated_original_master_job_cleanup_unverified', 'isolated_original_master_generation_changed', 'isolated_original_master_cancelled', 'isolated_original_master_clock_cleanup_unverified', 'isolated_original_master_disabled_baseline_required', 'isolated_original_master_fresh_clock_required', 'isolated_original_master_slot_changed', 'isolated_original_master_job_owner_changed', 'isolated_original_master_source_failed'}
        name = type(error).__name__
        record = {'status': 'unverified', 'code': 'isolated_verification_outcome_unverified',
                  'original_master_nightly': True, 'phase': phase,
                  'error_class': name if name in classes else 'OtherError'}
        args = BaseException.args.__get__(error)
        if len(args) == 1 and type(args[0]) is str and args[0] in codes:
            record['safe_code'] = args[0]
        try:
            self._recorder(record)
        except Exception:
            pass  # Diagnostic failure cannot replace the original failure.

    def _run_original_master_nightly(self):
        """Two existing clocks, original import/jobs, then exact host readback."""
        import asyncio
        from costflow.services.business_api_client import BusinessApiClient
        module = self._driver
        plan = module.validate_plan(self._plan)
        contract = plan.get('original_master_excel_nightly') or {}
        if (self._target != TARGET or not isinstance(self._client, BusinessApiClient)
                or plan.get('execution') != 'original_master_excel_nightly'
                or contract.get('active_sources') != ['vendor_master']
                or contract.get('max_slots_per_source') != 1 or contract.get('max_imports_per_source') != 1
                or os.environ.get('COSTFLOW_FIXED8_MASTER_NIGHTLY_028') != '1'):
            raise ValueError('isolated_original_master_plan_changed')
        principal = self._client.auth_me()
        if (not isinstance(principal, dict) or principal.get('org_id') != 'local'
                or principal.get('role') not in {'admin', 'super_admin'} or not principal.get('user_id')):
            raise ValueError('isolated_original_master_admin_required')
        now = datetime.now(UTC)
        if now + timedelta(minutes=35) >= CLEANUP_AT:
            raise ValueError('isolated_original_master_window_unavailable')
        deadline = time.monotonic() + 30 * 60
        supervisor = module.RemoteExistingSupervisor(self._cancelled, deadline, source_test_plan=plan)
        supervisor.preflight()
        reservation = supervisor.reserve_session(plan['session_id'])
        fields = ('slot_date', 'config_revision', 'generation', 'claim_id', 'grant_id', 'publication_receipt', 'run_id')
        results = {source: {'status': 'not_started', **{key: None for key in fields}, 'generation': 0}
                   for source in contract['active_sources']}
        owned = {}
        primary_error = None
        try:
            for source in contract['active_sources']:
                supervisor.check()
                if self._cancelled.is_set():
                    raise ValueError('isolated_original_master_cancelled')
                spec = contract['sources'][source]
                baseline = self._project_status(source)
                config = baseline.get('config') or {}
                revision = config.get('config_revision')
                if (baseline.get('execution_mode') != 'original_excel' or baseline.get('worker_state') != 'running'
                        or type(revision) is not int or revision < 1
                        or config.get('enabled') is not False or config.get('publish_enabled') is not False):
                    raise ValueError('isolated_original_master_disabled_baseline_required')
                due = (datetime.now(UTC) + timedelta(minutes=2)).replace(microsecond=0)
                clock = {'time_zone': 'UTC', 'local_time': due.strftime('%H:%M:%S')}
                payload = dict(clock, enabled=True, expected_config_revision=revision,
                    original_import_authorization={'enabled': True,
                        'expires_at': contract['authorization_deadline'], 'max_slots': 1,
                        'registration_hash': spec['registration_hash'], 'job_types': spec['job_types']})
                route = '/api-sources/' + source.replace('_', '-') + '/nightly'
                owned[source] = {'baseline': baseline, 'revision': revision, 'clock': clock, 'grant_id': None, 'jobs': []}
                try:
                    enabled = self._client._request('PUT', route, payload=payload, timeout_seconds=10)
                except Exception as error:
                    # Preserve the request failure before a status read can replace it.
                    self._record_original_master_error(error, 'source_execution')
                    try:
                        from costflow.services.isolated_acceptance import _record_stage
                        stage = ('forward_identity' if type(error).__name__ == 'ForwardIdentityError'
                                 else 'target_http')
                        _record_stage(stage, error=error)
                    except Exception:
                        pass  # Safe diagnostics cannot alter recovery or authority.
                    if getattr(error, 'code', None) in {'api_source_schedule_config_revision_changed', 'permission_denied'}:
                        owned.pop(source)
                        raise
                    enabled = self._project_status(source)
                grant = enabled.get('original_import_authorization') or {}
                if (not self._project_clock(enabled, revision + 1, clock, enabled=True)
                        or grant.get('enabled') is not True or grant.get('source_id') != source
                        or grant.get('subject_id') != spec['subject_id'] or grant.get('config_revision') != revision + 1
                        or grant.get('authorized_by') != principal['user_id']
                        or grant.get('registration_hash') != spec['registration_hash']
                        or datetime.fromisoformat(str(grant.get('expires_at')).replace('Z', '+00:00'))
                           != datetime.fromisoformat(contract['authorization_deadline'].replace('Z', '+00:00'))
                        or grant.get('max_slots') != 1 or grant.get('max_imports_per_slot') != 1
                        or set(grant.get('job_types') or []) != set(spec['job_types'])):
                    raise ValueError('isolated_original_master_grant_unverified')
                import uuid
                if str(uuid.UUID(grant['grant_id'])) != grant['grant_id']:
                    raise ValueError('isolated_original_master_grant_unverified')
                owned[source]['grant_id'] = grant['grant_id']
                activated = datetime.fromisoformat(enabled['config']['activated_at'].replace('Z', '+00:00'))
                if activated.tzinfo is None or activated >= due or datetime.now(UTC) >= due:
                    raise ValueError('isolated_original_master_fresh_clock_required')
                while time.monotonic() < deadline:
                    supervisor.check()
                    if self._cancelled.is_set():
                        raise ValueError('isolated_original_master_cancelled')
                    status = self._project_status(source)
                    if not self._project_clock(status, revision + 1, clock, enabled=True):
                        raise ValueError('isolated_original_master_clock_changed')
                    slot = status.get('latest_slot') or {}
                    if slot.get('config_revision') == revision + 1:
                        if slot.get('slot_date') != due.date().isoformat():
                            raise ValueError('isolated_original_master_slot_changed')
                        state = slot.get('state')
                        receipt = slot.get('publication_receipt') if state == 'published' else None
                        if type(slot.get('generation')) is not int or not 1 <= slot['generation'] <= 3:
                            raise ValueError('isolated_original_master_generation_changed')
                        results[source] = {key: slot.get(key) for key in ('slot_date', 'config_revision', 'generation', 'claim_id')}
                        results[source].update(status='published' if state == 'published' else
                            'failed' if state == 'failed' else 'cancelled' if state == 'cancelled' else 'outcome_unknown',
                            grant_id=grant['grant_id'], publication_receipt=receipt,
                            run_id=receipt.get('batch_id') if isinstance(receipt, dict) else None)
                        if state in {'failed', 'cancelled'}:
                            raise ValueError('isolated_original_master_source_failed')
                        if state == 'published':
                            if (not isinstance(receipt, dict) or receipt.get('source_id') != source
                                    or receipt.get('slot_date') != due.date().isoformat()
                                    or not isinstance(receipt.get('claim_id'), str)):
                                raise ValueError('isolated_original_master_receipt_changed')
                            # The status API exposes the committed claim in its
                            # receipt, not on latest_slot. The host independently
                            # binds this value to the actual durable slot/claim.
                            results[source]['claim_id'] = receipt['claim_id']
                            imported = status.get('original_import') or {}
                            if (imported.get('status') != 'committed' or imported.get('audit_id') in {
                                    None,(baseline.get('original_import') or {}).get('audit_id'),
                                    '0d9c0dc1555847a3b76136f31e25e640'}):
                                self._cancelled.wait(1)
                                continue  # Commit can be visible before this process finishes exact readback.
                            if imported.get('import_type') != source:
                                raise ValueError('isolated_original_master_import_unverified')
                            ids = (status.get('post_commit_compute') or {}).get('target_job_ids') or []
                            owned[source]['jobs'] = [{'job_id': job_id, **{key: imported.get(key)
                                for key in ('audit_id', 'operation_id', 'diagnostics_id')}} for job_id in ids]
                            terminal = True
                            for expected in owned[source]['jobs']:
                                job = self._client._request('GET', '/jobs/' + expected['job_id'], timeout_seconds=10)
                                if (not all(job.get(key) == value for key, value in expected.items())
                                        or job.get('job_type') not in spec['job_types']):
                                    raise ValueError('isolated_original_master_job_owner_changed')
                                terminal &= job.get('status') in {'succeeded', 'done', 'failed', 'dead', 'cancelled'}
                            if terminal:
                                break
                    self._cancelled.wait(1)
                else:
                    raise ValueError('isolated_original_master_timeout')
        except BaseException as error:
            primary_error = error
            self._record_original_master_error(error, 'source_execution')
        finally:
            for source, entry in owned.items():
                try:
                    current = self._project_status(source)
                    if current.get('config') == entry['baseline'].get('config'):
                        continue
                    grant = current.get('original_import_authorization') or {}
                    if (not self._project_clock(current, entry['revision'] + 1, entry['clock'], enabled=True)
                            or grant.get('grant_id') != entry['grant_id'] or grant.get('enabled') is not True):
                        raise ValueError('isolated_original_master_cleanup_owner_changed')
                    old = entry['baseline']['config']
                    restore = {'time_zone': old['time_zone'], 'local_time': old['local_time']}
                    body = dict(restore, enabled=False, expected_config_revision=entry['revision'] + 1,
                                original_import_authorization={'enabled': False})
                    route = '/api-sources/' + source.replace('_', '-') + '/nightly'
                    try:
                        closed = self._client._request('PUT', route, payload=body, timeout_seconds=10)
                    except Exception:
                        closed = self._project_status(source)
                    if (not self._project_clock(closed, entry['revision'] + 2, restore, enabled=False)
                            or (closed.get('original_import_authorization') or {}).get('enabled') is not False):
                        raise ValueError('isolated_original_master_clock_cleanup_unverified')
                    # Cancel only this receipt's unfinished derived jobs through
                    # the original admin endpoint; never the prior027 job.
                    for expected in entry['jobs']:
                        route = '/jobs/' + expected['job_id']
                        job = self._client._request('GET', route, timeout_seconds=10)
                        if not all(job.get(key) == value for key, value in expected.items()):
                            raise ValueError('isolated_original_master_job_owner_changed')
                        if job.get('status') not in {'succeeded', 'done', 'cancelled', 'dead'}:
                            try:
                                job = self._client._request('POST', route + '/cancel', timeout_seconds=10)
                            except Exception:
                                job = self._client._request('GET', route, timeout_seconds=10)
                            if job.get('status') not in {'cancelled', 'succeeded', 'done'}:
                                raise ValueError('isolated_original_master_job_cleanup_unverified')
                except BaseException as error:
                    self._record_original_master_error(error, 'clock_cleanup')
                    primary_error = primary_error or error
            self._original_master_results = results
        try:
            asyncio.run(supervisor.cleanup_child())
            proof = supervisor.resolve_outcomes(reservation, results, primary_error)
            supervisor.record_terminal(reservation, proof)
            self._project_cleanup_confirmed = True
        except BaseException as error:
            self._record_original_master_error(error, 'outcome_readback')
            supervisor.mark_uncertain(reservation)
            raise
        if primary_error is not None:
            raise primary_error
        self._project_published = all(item['status'] == 'published' for item in results.values())

    def _run_retained_payment_repair(self):
        """Use only the original authenticated queue and exact stored inputs."""
        import uuid
        from costflow.services.business_api_client import BusinessApiClient

        batch = '8a17cc3c-13e3-4e6a-b934-4aad176cbe92'
        original = {'job_id': '0d15d231a005416fb06fdb997edf93e4',
                    'job_type': 'recalculate_project_rollups',
                    'audit_id': '0d9c0dc1555847a3b76136f31e25e640',
                    'operation_id': 'ede41f024a2e4cfea0e8a9e04362664a',
                    'diagnostics_id': 'cdd74a4538ae48f9ba4f4de0428c6ea2'}
        operation = uuid.uuid5(uuid.NAMESPACE_URL,
            'costflow:027:retained-payment:' + batch + ':' + original['audit_id']).hex
        if (self._target != TARGET or not isinstance(self._client, BusinessApiClient)
                or not self._standard_names_only
                or self._plan != {'workflow': 'vendor_directory_only',
                                  'execution': 'original_file_import', 'number': 27}):
            raise ValueError('isolated_retained_payment_plan_changed')
        scope = dict(self._job_scope)
        projects = list(scope.pop('project_ids', ()))
        if (set(scope) != {'account_id', 'org_id', 'project_id', 'view_key'}
                or not scope.get('account_id') or scope.get('org_id') != 'local'
                or scope.get('project_id') != '__org__' or scope.get('view_key') != 'supplier'
                or projects):
            raise ValueError('isolated_retained_payment_scope_changed')
        scope.pop('project_id')  # UI organization sentinel is not an API project ID.

        def check():
            if self._cancelled.is_set():
                raise ValueError('isolated_retained_payment_cancelled')
            if datetime.now(UTC) >= CLEANUP_AT:
                raise ValueError('isolated_retained_payment_deadline')

        def record(job):
            self._recorder({'status': 'running', 'code': 'isolated_verification_started',
                'phase': job['job_type'], 'source_count': 1, 'source_reused': True,
                'derived_only': True, **{key: job.get(key) for key in
                    ('job_id', 'job_type', 'operation_id', 'audit_id', 'diagnostics_id')},
                'job_status': job.get('status')})

        def execute(job):
            check()
            result = self._client.run_jobs_once(max_jobs=1, target_job_ids=(job['job_id'],))
            items = result.get('items') if isinstance(result, dict) else None
            if (not isinstance(items, list) or len(items) != 1 or result.get('ok') is not True
                    or result.get('attempted') != 1 or items[0].get('job_id') != job['job_id']
                    or items[0].get('job_type') != job['job_type']):
                raise ValueError('isolated_retained_payment_runner_unknown')
            check()
            current = self._client.read_job(job['job_id'])
            if (not isinstance(current, dict) or any(current.get(key) != job[key] for key in
                    ('job_id', 'job_type', 'operation_id', 'audit_id', 'diagnostics_id'))):
                raise ValueError('isolated_retained_payment_job_changed')
            record(current)
            if (items[0].get('status') != 'succeeded' or result.get('completed') != 1
                    or result.get('failed') != 0 or current.get('status') != 'succeeded'):
                raise ValueError('isolated_retained_payment_job_not_succeeded')

        for job_type, source, source_batch in (
                ('fingerprint_source_rows', 'payment_lark', batch),
                ('rebuild_split_rows', 'payment_lark', batch),
                ('rebuild_vendor_resolution', 'payment_lark', ''),
                ('recalculate_supplier_rollups', '', '')):
            check()
            self._repair_phase = job_type
            if self._client.source_revision(source_kind='source_rows', source_key='payment_lark') != 4:
                raise ValueError('isolated_retained_payment_source_changed')
            check()
            identity = 'fixed8-retained-payment-027:' + batch + ':' + job_type
            job = self._client._request('POST', '/jobs', payload={
                'job_type': job_type, 'scope': scope, 'project_ids': projects,
                'source_key': source, 'source_batch_id': source_batch, 'payload': {},
                'idempotency_key': identity, 'client_job_id': identity})
            if (not isinstance(job, dict) or job.get('job_type') != job_type
                    or job.get('operation_id') != operation or job.get('source_key') != source
                    or job.get('source_batch_id') != source_batch or job.get('project_ids') != projects
                    or any(not isinstance(job.get(key), str) or len(job[key]) != 32
                           or any(ch not in '0123456789abcdef' for ch in job[key])
                           for key in ('job_id', 'operation_id', 'audit_id', 'diagnostics_id'))
                    or job.get('status') != 'queued'):
                raise ValueError('isolated_retained_payment_enqueue_unknown')
            record(job)
            execute(job)
        check()
        self._repair_phase = original['job_type']
        if self._client.source_revision(source_kind='source_rows', source_key='payment_lark') != 4:
            raise ValueError('isolated_retained_payment_source_changed')
        job = self._client.read_job(original['job_id'])
        if (not isinstance(job, dict) or any(job.get(key) != value for key, value in original.items())
                or job.get('project_ids') != [] or job.get('source_key') != ''
                or job.get('source_batch_id') != ''):
            raise ValueError('isolated_retained_payment_original_job_changed')
        record(job)
        if job.get('status') == 'succeeded':
            if self._client.source_revision(source_kind='source_rows', source_key='payment_lark') != 4:
                raise ValueError('isolated_retained_payment_source_changed')
            check()
            return
        if job.get('status') != 'failed' or job.get('attempts') != 1:
            raise ValueError('isolated_retained_payment_original_job_not_retryable')
        execute(job)
        check()
        if self._client.source_revision(source_kind='source_rows', source_key='payment_lark') != 4:
            raise ValueError('isolated_retained_payment_source_changed')
        check()

    def run(self):
        if self._cancelled.is_set():
            record = {'status': 'not_started', 'code': 'isolated_verification_cancelled'}
            if self._retained_payment_repair:
                record.update(source_count=1, source_reused=True, derived_only=True)
            elif self._standard_names_only:
                record.update(source_count=1, source_published=False, cleanup_confirmed=False)
            self._recorder(record)
            self.outcome.emit(record)
            return
        try:
            if self._cleanup_previous027:
                self._run_cleanup_previous027()
                record = {'status': 'not_started', 'code': 'isolated_previous_job_cancelled', 'cleanup_only': True, 'source_count': 0}
            elif self._standard_names_only and isinstance(self._plan, dict) and self._plan.get('execution') == 'original_master_excel_nightly':
                self._run_original_master_nightly()
                record = {'status': 'source_published', 'code': 'isolated_master_sources_published',
                    'source_count': 2, 'source_published': self._project_published,
                    'cleanup_confirmed': self._project_cleanup_confirmed, 'original_master_nightly': True}
            elif self._retained_payment_repair:
                self._run_retained_payment_repair()
                record = {'status': 'verified_committed', 'code': 'isolated_verification_completed',
                          'source_count': 1, 'source_reused': True, 'derived_only': True}
            elif self._standard_names_only:
                self._run_project_directory()
                record = {'status': 'source_published',
                          'code': ('isolated_vendor_source_published' if getattr(self, '_directory_source', None) == 'vendor_master'
                                   else 'isolated_project_source_published'),
                          'source_count': 1, 'source_published': True,
                          'cleanup_confirmed': self._project_cleanup_confirmed}
                if getattr(self, '_reconciliation_only', False):
                    record.update(source_reused=True, financial_is_current=True)
            else:
                plan_arg = {'source_test_plan' if self._source_test_plan else 'schedule_plan': self._plan}
                result = self._driver(self._client, self._target, **plan_arg,
                                      cancel_event=self._cancelled,
                                      max_polls=3600, poll_seconds=1)
                if (not isinstance(result, dict) or result.get('status') != 'verified_committed'
                        or result.get('sources') != list(SOURCES)):
                    raise ValueError('isolated_verification_result_unverified')
                record = {'status': 'verified_committed', 'code': 'isolated_verification_completed',
                          'source_count': len(SOURCES)}
        except BaseException as error:
            # Cancellation/SSH failure does not establish no-commit. Never
            # serialize exceptions, principals, tokens or HTTP/SQL responses.
            classes = {'BindingBlocked', 'HostActionBlocked', 'CancelledError',
                       'ValueError', 'BusinessApiAuthError', 'BusinessApiUnavailable',
                       'BusinessApiError', 'ForwardIdentityError', 'ReadTimeout',
                       'ConnectTimeout', 'ConnectError', 'PoolTimeout', 'RemoteProtocolError'}
            name = type(error).__name__
            record = {'status': 'unverified', 'code': 'isolated_verification_outcome_unverified',
                      'error_class': name if name in classes else 'OtherError'}
            if name == 'HostActionBlocked':
                try:
                    safe = error.diagnostics()
                    if safe.get('action') in {'preflight', 'check', 'reserve', 'freeze',
                                              'submit', 'terminal', 'uncertain', 'finish', 'inspect'}:
                        record['host_action'] = safe['action']
                    if safe.get('error_class') in {'TimeoutExpired', 'OSError', 'ValueError',
                                                   'JSONDecodeError', 'CalledProcessError'}:
                        record['host_error_class'] = safe['error_class']
                except Exception:
                    pass
        if self._retained_payment_repair:
            record.update(source_count=1, source_reused=True, derived_only=True)
            if getattr(self, '_repair_phase', None):
                record['phase'] = self._repair_phase
        elif self._standard_names_only and isinstance(self._plan, dict) and self._plan.get('execution') == 'original_master_excel_nightly':
            record.update(source_count=sum(item.get('status') == 'published' for item in self._original_master_results.values()),
                source_published=self._project_published, cleanup_confirmed=self._project_cleanup_confirmed,
                original_master_nightly=True)
        elif self._standard_names_only and not self._cleanup_previous027:
            record.update(source_count=1, source_published=self._project_published,
                          cleanup_confirmed=self._project_cleanup_confirmed)
            if self._project_cleanup_error_class is not None:
                record.update(cleanup_error_class=self._project_cleanup_error_class,
                              cleanup_code='isolated_project_clock_cleanup_unverified')
        self._recorder(record)
        self.outcome.emit(record)


class IsolatedSourceVerificationController(QObject):
    """Deliver only safe fixed task status to the main thread."""
    def __init__(self, window, worker):
        super().__init__(window)
        self._window = weakref.ref(window)
        worker.outcome.connect(self.completed)

    @pyqtSlot(object)
    def completed(self, record):
        window = self._window()
        if window is None:
            return
        window._costflow_isolated_acceptance_result = record
        if record.get('cleanup_only') or record.get('original_master_nightly'):
            if record.get('source_published'):
                try:
                    window._v2_reload_master_indexes()
                except Exception:
                    window.statusBar().showMessage(t('isolated.project_names.refresh_unavailable'))
                    return
            window.statusBar().showMessage(t('isolated.verification.unverified'))
            return  # Source receipts do not establish financial/UI completeness.
        key = ('isolated.verification.completed' if record['status'] == 'verified_committed'
               else 'isolated.verification.unverified')
        if record.get('derived_only') is True:
            if record['status'] == 'verified_committed':
                try:
                    from costflow.views.grid_columns import ViewMode
                    if not window._v2_request_authoritative_view(
                            ViewMode.SUPPLIER, restore_cached_surface=False):
                        raise ValueError('isolated_supplier_view_refresh_unavailable')
                except Exception:
                    key = 'isolated.vendor_names.refresh_unavailable'
            window.statusBar().showMessage(t(key))
            return
        if record.get('source_count') == 1:
            vendor = record.get('code') == 'isolated_vendor_source_published'
            key = ('isolated.project_names.published' if record['status'] == 'source_published'
                   else 'isolated.project_names.unverified')
            if record.get('source_published') is True:
                try:
                    from costflow.views.grid_columns import ViewMode

                    window._v2_reload_master_indexes()
                    if not window._v2_request_authoritative_view(
                            ViewMode.SUPPLIER if vendor else ViewMode.PROJECT_INFO, restore_cached_surface=False):
                        raise ValueError('isolated_project_view_refresh_unavailable')
                except Exception:
                    key = 'isolated.project_names.refresh_unavailable'
            if vendor:
                key = key.replace('isolated.project_names.', 'isolated.vendor_names.')
        window.statusBar().showMessage(t(key))


def start_verification(window, module, recorder, *, standard_names_only=False,
                       retained_payment_repair=False, cleanup_previous027=False):
    """Called on Qt's main thread after real identity/runtime/target validation."""
    if window.__dict__.get('_costflow_isolated_acceptance_worker') is not None:
        return False
    if getattr(window, '_costflow_isolated_verified', None) != TARGET:
        raise ValueError('isolated_verified_target_required')
    client = getattr(window, '_costflow_isolated_client', None)
    if client is None:
        raise ValueError('isolated_verified_client_required')
    if retained_payment_repair and (not standard_names_only
            or os.environ.get('COSTFLOW_FIXED8_RETAINED_PAYMENT_027') != '1'):
        raise ValueError('isolated_retained_payment_opt_in_required')
    job_scope = None
    project_test = standard_names_only and getattr(module, 'DEFAULT_PLAN', {}).get('execution') == 'source_test'
    if cleanup_previous027:
        if not standard_names_only or os.environ.get('COSTFLOW_FIXED8_CANCEL_027') != '1':
            raise ValueError('isolated_previous_cleanup_not_authorized')
        plan = {'execution': 'cleanup_original_027', 'workflow': 'vendor_directory_only', 'number': 27}
    elif retained_payment_repair:
        from dataclasses import asdict
        from costflow.views.grid_columns import ViewMode
        job_scope = asdict(window._v2_cloud_scope_for_mode(ViewMode.SUPPLIER))
        plan = {'workflow': 'vendor_directory_only', 'execution': 'original_file_import', 'number': 27}
    elif project_test:
        plan = module
    elif standard_names_only:
        plan = dict(getattr(module, 'DEFAULT_PLAN', {}))
    else:
        plan = verification_plan_for_bridge(module)
    worker = IsolatedSourceVerificationWorker(
        client=client, target=TARGET,
        driver=(module if standard_names_only and isinstance(plan, dict)
                and plan.get('execution') == 'original_master_excel_nightly' else
                None if standard_names_only else module.drive_verified_desktop_fixed8),
        plan=plan, recorder=recorder, parent=window,
        source_test_plan=project_test or getattr(module, 'PLAN_SHA256', None) == TEST_PLAN_SHA256,
        standard_names_only=standard_names_only,
        retained_payment_repair=retained_payment_repair, job_scope=job_scope,
        cleanup_previous027=cleanup_previous027)
    controller = IsolatedSourceVerificationController(window, worker)
    window._costflow_isolated_acceptance_worker = worker
    window._costflow_isolated_acceptance_controller = controller
    workers = window.__dict__.setdefault('_v2_cloud_workers', [])
    workers.append(worker)
    recorder({'status': 'running', 'code': 'isolated_verification_started',
              'source_count': 1 if standard_names_only else 8})
    window.statusBar().showMessage(t(('isolated.vendor_names.running' if getattr(module, 'DEFAULT_PLAN', {}).get('workflow') == 'vendor_directory_only' else 'isolated.project_names.running') if standard_names_only
                                    else 'isolated.verification.running'))
    worker.start()
    return True
