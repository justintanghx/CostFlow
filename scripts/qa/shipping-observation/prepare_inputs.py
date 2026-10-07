"""Local preparation for one manual UI diagnostic; no dispatch or API client."""
import contextlib
import datetime as dt
import hashlib
import importlib.util
import io
import json
import math
import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
ROOT = BASE / 'frozen-materials'  # Portable local bundle; hashes below authenticate these files.
BRANCH = 'qa-shipping-observed-unqualified-20261007-v10'
CONSUMED_BRANCHES = {'qa-shipping-observed-unqualified-20261006-v1',
                     'qa-shipping-observed-unqualified-20261007-v2',
                     'qa-shipping-observed-unqualified-20261007-v3',
                     'qa-shipping-observed-unqualified-20261007-v4',
                     'qa-shipping-observed-unqualified-20261007-v5',
                     'qa-shipping-observed-unqualified-20261007-v6',
                     'qa-shipping-observed-unqualified-20261007-v7',
                     'qa-shipping-observed-unqualified-20261007-v8',
                     'qa-shipping-observed-unqualified-20261007-v9'}
V1_PENDING_CHARGE_ID = 'consumed-v1-pending-official-charge-37560214001'
V2_PENDING_CHARGE_ID = 'consumed-v2-pending-official-charge-37562285388'
V3_PENDING_CHARGE_ID = 'consumed-v3-pending-official-charge-37564573983'
V4_PENDING_CHARGE_ID = 'consumed-v4-pending-official-charge-37567103511'
V5_PENDING_CHARGE_ID = 'consumed-v5-reserve-pending-official-charge-37573988089'
V6_PENDING_CHARGE_ID = 'consumed-v6-pending-official-charge-37579063865'
V7_PENDING_CHARGE_ID = 'consumed-v7-pending-official-charge-37582703968'
# Frozen parent-approved retained ledger. Release/change requires an explicit
# parent-confirmed update before any new intent; omission in a form is refused.
REQUIRED_EXISTING_RESERVATIONS = {
    'approved-background-second-attempt-20261007': 40,
    'consumed-v9-pending-official-charge-37599327693': 14,
    'consumed-v8-pending-official-charge-37587065078': 12,
    'consumed-linux-success-24s-pending-official-charge-20261007': 1,
    V7_PENDING_CHARGE_ID: 6,  # User-approved temporary unattributed reserve after terminal v7; not official charge.
    'approved-existing-other-reservations-20261006': 252.7,
    'signing-retained-22-windows-minutes-20261006': 44,
    V1_PENDING_CHARGE_ID: 2,
    V2_PENDING_CHARGE_ID: 6,
    V3_PENDING_CHARGE_ID: 8,
    V4_PENDING_CHARGE_ID: 8,
    V6_PENDING_CHARGE_ID: 8,  # User-approved temporary unattributed reserve after terminal v6; not official charge.
    V5_PENDING_CHARGE_ID: 2,  # User-approved unattributed reserve after terminal admission-only failure; not official charge.
}
HEAD = None  # Fill the new verified installed HEAD during slow preparation, then freeze this checker before refreshing finance.
MAIN = '181cc0703fece4a6dbe187c068a3945497b437bc'
TEMPLATE = '60420f310742427f9307afe0d758fad8c75c3f8985429539e09e9a4ed2d4734c'
ARTIFACT_FLOOR = 470103957
INTENT = BASE / 'manual-ui-once-intent.json'


def require(condition, code):
    if not condition:
        raise RuntimeError(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False).encode('utf-8')


def load_materials():
    engine_path = ROOT / 'scripts/cloud_shipping_admission.py'
    plan_raw = (ROOT / 'scripts/qa/shipping-observation/dispatch-plan.json').read_bytes()
    require(sha(plan_raw) == '6882e0ee98d3c37c2983c795b041eecc1d1c93707a2645b29bd3017a7ab7d109', 'plan-drift')
    require(sha(engine_path.read_bytes()) == '79859ff8ad00e7f62dd2c2d939ea80f2520f95bdd3ae2e19ed4085bb16d284bd', 'engine-drift')
    require(sha((ROOT / 'scripts/qa/shipping-observation/signing-shipping-dispatch-only.yml').read_bytes()) == TEMPLATE, 'template-drift')
    spec = importlib.util.spec_from_file_location('frozen_admission_engine', engine_path)
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    return engine, engine.decode(plan_raw.decode('utf-8'))['admission_policy']


def read_json(engine, path):
    return engine.decode(Path(path).read_bytes().decode('utf-8'))


def exact_fields(value, fields):
    require(isinstance(value, dict) and set(value) == set(fields), 'input-form-schema')


def validate_files(engine, policy):
    raw = (BASE / 'resource_admission.json').read_bytes()
    expected = (BASE / 'resource_admission.sha256').read_text(encoding='ascii')
    require(b'\n' not in raw and b'\r' not in raw and not raw.startswith(b'\xef\xbb\xbf'), 'single-line-utf8-required')
    value = engine.validate(raw, dt.datetime.now(dt.UTC), policy, expected)
    require(value['artifact_existing_bytes'] >= ARTIFACT_FLOOR, 'artifact-below-known-cumulative-floor')
    proof_raw = (BASE / 'official-readback.bound.json').read_bytes()
    bound_raw, _ = build_admission(engine, policy, engine.decode(proof_raw.decode('utf-8')))
    require(raw == bound_raw, 'admission-does-not-match-actual-readback-and-signing-coverage')
    return raw, value, proof_raw


def build_admission(engine, policy, form):
    exact_fields(form, ['checked_utc', 'fresh_free_units_remaining', 'artifact_existing_bytes',
                        'official_billable_usd', 'official_budget_usd', 'official_stop_usage',
                        'owner_reviewed', 'old_signing_triggers_disjoint',
                        'approved_existing_reservations', 'signing_44_covered_by_reservation_ids'])
    require(all(value is not None for value in form.values()), 'actual-readback-and-ledger-pending')
    fixed = policy['fixed_fields']
    for key in ['official_billable_usd', 'official_budget_usd', 'official_stop_usage',
                'owner_reviewed', 'old_signing_triggers_disjoint']:
        actual = form[key]
        require((type(actual) in {int, float} and actual == 0) if key.endswith('_usd')
                else type(actual) is type(fixed[key]) and actual == fixed[key], 'actual-controls-do-not-match')
    entries = form['approved_existing_reservations']
    covered = form['signing_44_covered_by_reservation_ids']
    require(isinstance(entries, list) and entries, 'actual-existing-ledger-pending')
    require(isinstance(covered, list) and covered and all(isinstance(item, str) for item in covered)
            and len(covered) == len(set(covered)), 'actual-signing-reserve-coverage-pending')
    for entry in entries:
        exact_fields(entry, ['reservation_id', 'free_units', 'purpose'])
        require(entry['reservation_id'] not in ({BRANCH} | CONSUMED_BRANCHES) and entry['purpose'] == 'approved-existing-work',
                'existing-ledger-must-exclude-this-observation')
        if entry['reservation_id'] == V1_PENDING_CHARGE_ID:
            require(entry['free_units'] == 2, 'consumed-v1-pending-reserve-must-be-two-units')
        if entry['reservation_id'] == V2_PENDING_CHARGE_ID:
            require(entry['free_units'] == 6, 'consumed-v2-pending-reserve-must-be-six-units')
        if entry['reservation_id'] == V3_PENDING_CHARGE_ID:
            require(entry['free_units'] == 8, 'consumed-v3-pending-reserve-must-be-eight-units')
        if entry['reservation_id'] == V4_PENDING_CHARGE_ID:
            require(entry['free_units'] == 8, 'consumed-v4-pending-reserve-must-be-eight-units')
        if entry['reservation_id'] == V5_PENDING_CHARGE_ID:
            require(entry['free_units'] == 2, 'consumed-v5-pending-reserve-must-be-two-units')
        if entry['reservation_id'] == V7_PENDING_CHARGE_ID:
            require(entry['free_units'] == 6, 'consumed-v7-pending-reserve-must-be-six-units')
        if entry['reservation_id'] == V6_PENDING_CHARGE_ID:
            require(entry['free_units'] == 8, 'consumed-v6-pending-reserve-must-be-eight-units')
    value = dict(fixed)
    value.update(checked_utc=form['checked_utc'], fresh_free_units_remaining=form['fresh_free_units_remaining'],
                 artifact_existing_bytes=form['artifact_existing_bytes'], reservation_ledger={
                     'schema': 'costflow.resource_reservation_ledger.v1',
                     'source': 'owner-reviewed-actual-ledger', 'owner_login': 'justintanghx',
                     'checked_utc': form['checked_utc'], 'basis': 'official-remaining-before-reservations',
                     'entries': entries + [{'reservation_id': BRANCH, 'free_units': 40, 'purpose': 'this-observation'}]})
    raw = encode(value)
    engine.validate(raw, dt.datetime.now(dt.UTC), policy, sha(raw))
    by_id = {entry['reservation_id']: entry for entry in entries}
    require(set(REQUIRED_EXISTING_RESERVATIONS) <= set(by_id)
            and all(type(by_id[key]['free_units']) in {int, float}
                    and by_id[key]['free_units'] == units
                    for key, units in REQUIRED_EXISTING_RESERVATIONS.items()),
            'frozen-retained-ledger-missing-or-changed')
    require(covered == ['signing-retained-22-windows-minutes-20261006'],
            'signing-44-must-use-distinct-frozen-reservation')
    require(set(covered) <= set(by_id) and math.fsum(by_id[item]['free_units'] for item in covered) >= 44,
            'signing-44-not-covered-by-actual-existing-ledger')
    require(value['artifact_existing_bytes'] >= ARTIFACT_FLOOR, 'artifact-below-known-cumulative-floor')
    return raw, value


def generate(engine, policy, path):
    require(not INTENT.exists() and not INTENT.is_symlink(), 'campaign-intent-already-exists-no-repeat')
    form = read_json(engine, path)
    raw, _ = build_admission(engine, policy, form)
    proof_raw = encode(form)
    for name, data in [('resource_admission.json', raw), ('resource_admission.sha256', sha(raw).encode('ascii')),
                       ('official-readback.bound.json', proof_raw)]:
        target = BASE / name
        require(not target.is_symlink(), 'output-link')
        target.write_bytes(data)
    # Validate the exact saved bytes, using actual current UTC again.
    saved, _, saved_proof = validate_files(engine, policy)
    require(saved == raw and saved_proof == proof_raw, 'generated-input-readback-mismatch')
    print('resource_admission_json=' + saved.decode('utf-8'))
    print('resource_admission_sha256=' + sha(saved))
    print('local_engine_validated=true; ui_submission_observed=false; control_qualified=false')


def validate_ui_gate(engine, path):
    gate_raw = Path(path).read_bytes()
    gate = engine.decode(gate_raw.decode('utf-8'))
    exact_fields(gate, ['checked_utc', 'target_head', 'main_head', 'template_sha256',
                        'qa_history_run_count', 'qa_active_run_count', 'sole_operator_confirmed',
                        'observation_access_confirmed', 'evidence_reference'])
    require(gate['target_head'] == HEAD and gate['main_head'] == MAIN
            and gate['template_sha256'] == TEMPLATE, 'ui-target-readback-mismatch')
    require(all(type(gate[key]) is int and gate[key] == 0
                for key in ['qa_history_run_count', 'qa_active_run_count']), 'ui-history-or-active-runs')
    require(gate['sole_operator_confirmed'] is True and gate['observation_access_confirmed'] is True
            and isinstance(gate['evidence_reference'], str) and gate['evidence_reference'].strip(), 'ui-observation-evidence-pending')
    require(0 <= (dt.datetime.now(dt.UTC) - engine.utc(gate['checked_utc'])).total_seconds() <= 300, 'ui-gate-readback-stale')
    return gate, gate_raw


def record_intent(engine, policy, path):
    raw, value, proof_raw = validate_files(engine, policy)
    gate, gate_raw = validate_ui_gate(engine, path)
    state = {'schema': 'costflow.manual_ui_diagnostic_intent.v1', 'execution_mode': 'manual-ui-diagnostic',
             'status': 'intent-persisted-submission-not-observed', 'created_utc': dt.datetime.now(dt.UTC).isoformat().replace('+00:00', 'Z'),
             'repository': 'justintanghx/CostFlow-Signing', 'workflow_id': 373900761,
             'workflow_path': '.github/workflows/cloud-signing-prepared.yml',
             'ref': 'refs/heads/' + BRANCH, 'head': HEAD, 'main_head': MAIN, 'template_sha256': TEMPLATE,
             'resource_admission_sha256': sha(raw), 'checked_utc': value['checked_utc'],
             'reservation_ledger_sha256': sha(encode(value['reservation_ledger'])),
             'actual_official_readback_evidence_sha256': sha(proof_raw),
             'ui_gate_evidence_sha256': sha(gate_raw), 'evidence_reference': gate['evidence_reference'],
             'maximum_ui_submissions': 1, 'unknown_result_requires_read_only_observation': True,
             'run_id': None, 'control_qualified': False, 'functional_passed': False,
             'formal_trust_acceptance_qualified': False, 'release_qualified': False}
    intent_raw = encode(state)
    fd = os.open(INTENT, os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    try:
        with os.fdopen(os.dup(fd), 'wb') as stream:
            stream.write(intent_raw)
            stream.flush()
        os.fsync(fd)
        directory_fd = os.open(BASE, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        os.lseek(fd, 0, os.SEEK_SET)
        require(os.read(fd, len(intent_raw) + 1) == intent_raw and INTENT.read_bytes() == intent_raw, 'intent-readback-mismatch')
    finally:
        os.close(fd)
    # Failure here preserves the intent and blocks submission; never delete or replace it.
    final_raw, _, final_proof = validate_files(engine, policy)
    require(final_raw == raw and final_proof == proof_raw and Path(path).read_bytes() == gate_raw,
            'intent-bound-input-changed-after-persistence')
    require(0 <= (dt.datetime.now(dt.UTC) - engine.utc(gate['checked_utc'])).total_seconds() <= 300, 'ui-gate-readback-stale-after-persistence')
    print(json.dumps({'intent_path': str(INTENT), 'intent_sha256': sha(intent_raw),
                      'local_intent_fsync_and_readback': True, 'ui_submission_observed': False,
                      'next': 'preserve intent in existing durable task evidence; recheck target/main and freshness; one authorized UI click only; never repeat after unknown result'}))
    return intent_raw


def check_existing_intent(engine, raw, value, proof_raw):
    if not INTENT.exists() and not INTENT.is_symlink():
        return False
    require(not INTENT.is_symlink(), 'intent-link')
    state = read_json(engine, INTENT)
    expected = {'schema': 'costflow.manual_ui_diagnostic_intent.v1', 'execution_mode': 'manual-ui-diagnostic',
                'status': 'intent-persisted-submission-not-observed', 'repository': 'justintanghx/CostFlow-Signing',
                'workflow_id': 373900761, 'workflow_path': '.github/workflows/cloud-signing-prepared.yml',
                'ref': 'refs/heads/' + BRANCH, 'head': HEAD, 'main_head': MAIN, 'template_sha256': TEMPLATE,
                'resource_admission_sha256': sha(raw), 'checked_utc': value['checked_utc'],
                'reservation_ledger_sha256': sha(encode(value['reservation_ledger'])),
                'actual_official_readback_evidence_sha256': sha(proof_raw), 'maximum_ui_submissions': 1,
                'unknown_result_requires_read_only_observation': True, 'control_qualified': False,
                'functional_passed': False, 'formal_trust_acceptance_qualified': False, 'release_qualified': False}
    require(isinstance(state, dict) and all(type(state.get(key)) is type(item) and state[key] == item
                                           for key, item in expected.items()), 'existing-intent-input-or-target-mismatch')
    return True


def prepare_once(engine, policy, official_path, gate_path):
    """Same operator's local seal; emits inputs only after the original fsync/readback."""
    official_raw = Path(official_path).read_bytes()
    gate_raw = Path(gate_path).read_bytes()
    form = engine.decode(official_raw.decode('utf-8'))
    checked = engine.utc(form['checked_utc'])
    # A stricter local output target leaves time to paste/click within 60 seconds,
    # then at least 240 seconds for the unchanged 300-second runner gate.
    require(0 <= (dt.datetime.now(dt.UTC) - checked).total_seconds() < 30,
            'same-session-local-output-window')
    validate_ui_gate(engine, gate_path)
    with contextlib.redirect_stdout(io.StringIO()):
        generate(engine, policy, official_path)
        intent_raw = record_intent(engine, policy, gate_path)
    raw, value, proof_raw = validate_files(engine, policy)
    require(check_existing_intent(engine, raw, value, proof_raw), 'intent-required-before-output')
    require(proof_raw == encode(form) and Path(official_path).read_bytes() == official_raw
            and Path(gate_path).read_bytes() == gate_raw,
            'sealed-input-changed')
    require(INTENT.read_bytes() == intent_raw, 'intent-readback-mismatch')
    intent = engine.decode(intent_raw.decode('utf-8'))
    require(intent['ui_gate_evidence_sha256'] == sha(gate_raw), 'sealed-input-changed')
    intent_hash = sha(intent_raw)
    age = (dt.datetime.now(dt.UTC) - checked).total_seconds()
    require(0 <= age < 30, 'same-session-local-output-window')
    lines = ['resource_admission_json=' + raw.decode('utf-8'), 'resource_admission_sha256=' + sha(raw),
             json.dumps({'intent_sha256': intent_hash, 'local_intent_fsync_and_readback': True,
                         'read_to_local_output_seconds': age,
                         'manual_click_target_before_utc': (checked + dt.timedelta(seconds=60)).isoformat().replace('+00:00', 'Z'),
                         'unchanged_runner_admission_deadline_utc': (checked + dt.timedelta(seconds=300)).isoformat().replace('+00:00', 'Z'),
                         'ui_submission_observed': False, 'control_qualified': False})]
    print('\n'.join(lines))


def main():
    require(len(sys.argv) in {2, 3, 4}, 'usage-generate-READBACK-or-record-intent-UI-GATE-or-recheck-or-prepare-once-READBACK-UI-GATE')
    require(isinstance(HEAD, str) and len(HEAD) == 40 and all(c in '0123456789abcdef' for c in HEAD),
            'actual-installed-head-pending')
    engine, policy = load_materials()
    mode = sys.argv[1]
    if mode == 'prepare-once' and len(sys.argv) == 4:
        prepare_once(engine, policy, sys.argv[2], sys.argv[3])
    elif mode == 'generate' and len(sys.argv) == 3:
        generate(engine, policy, sys.argv[2])
    elif mode == 'record-intent' and len(sys.argv) == 3:
        record_intent(engine, policy, sys.argv[2])
    elif mode == 'recheck' and len(sys.argv) == 2:
        raw, value, proof_raw = validate_files(engine, policy)
        intent_bound = check_existing_intent(engine, raw, value, proof_raw)
        print(json.dumps({'local_engine_validated': True, 'resource_admission_sha256': sha(raw),
                          'checked_utc': value['checked_utc'], 'existing_manual_intent_bound': intent_bound,
                          'ui_submission_observed': False, 'control_qualified': False}))
    else:
        raise RuntimeError('usage-generate-READBACK-or-record-intent-UI-GATE-or-recheck-or-prepare-once-READBACK-UI-GATE')


if __name__ == '__main__':
    sys.dont_write_bytecode = True
    try:
        main()
    except Exception as error:
        safe_errors = {'actual-readback-and-ledger-pending', 'plan-drift', 'engine-drift', 'template-drift',
                       'campaign-intent-already-exists-no-repeat', 'actual-installed-head-pending',
                       'same-session-local-output-window', 'admission-json', 'admission-utc', 'admission-type',
                       'admission-number', 'admission-size', 'admission-hash', 'admission-schema', 'admission-budget',
                       'admission-age', 'admission-artifact-expired', 'admission-artifact-cap', 'admission-ledger',
                       'admission-ledger-source', 'admission-ledger-duplicate', 'admission-ledger-observation',
                       'admission-ledger-floor', 'admission-runtime', 'admission-policy'}
        # Never dump input forms, credentials or exception arguments.
        print(json.dumps({'prepared_input_validated': False,
                          'failure': str(error) if str(error) in safe_errors else 'local-preparation-blocked',
                          'ui_submission_observed': False, 'control_qualified': False}))
        raise SystemExit(1) from None
