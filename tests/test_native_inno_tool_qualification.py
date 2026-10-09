"""Offline diagnostic contracts; command doubles are not native Windows evidence."""
import datetime
import importlib.util
import json
import shutil
import struct
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('native_inno', ROOT / '.github/diagnostics/native-inno-tool-qualification.py')
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)


def pe_bytes(signed=False):
    value = bytearray(4096)
    value[:2] = b'MZ'
    struct.pack_into('<I', value, 60, 128)
    value[128:132] = b'PE\0\0'
    struct.pack_into('<H', value, 132, 0x8664)
    struct.pack_into('<H', value, 152, 0x20B)
    struct.pack_into('<II', value, 152 + 112 + 32, 512 if signed else 0, 20 if signed else 0)
    return bytes(value)


def row(path, data):
    return {'path': path, 'bytes': len(data), 'sha256': native.hashlib.sha256(data).hexdigest()}


def budget_env():
    return {'CF_ZERO_INCREMENTAL_SPEND': 'true', 'CF_ZERO_SPEND_SHA256': 'a' * 64,
            'CF_BUDGET_REVIEWED_AT': '2026-10-09T10:00:00Z', 'CF_INCLUDED_MINUTES': '20',
            'CF_INCLUDED_ARTIFACT_BYTES': '2097152'}


@pytest.mark.parametrize('field,value', [
    ('CF_ZERO_INCREMENTAL_SPEND', 'false'), ('CF_ZERO_SPEND_SHA256', 'A' * 64),
    ('CF_INCLUDED_MINUTES', '19'), ('CF_INCLUDED_ARTIFACT_BYTES', '2097151'),
    ('CF_BUDGET_REVIEWED_AT', '2026-10-09T08:00:00Z'),
    ('CF_BUDGET_REVIEWED_AT', '2026-10-09T11:00:00Z'),
    ('CF_BUDGET_REVIEWED_AT', '2026-10-09T10:00:00'),
])
def test_budget_rejects_missing_authority_or_insufficient_fresh_allowance(field, value):
    env = budget_env()
    now = datetime.datetime(2026, 10, 9, 10, 30, tzinfo=datetime.UTC)
    native.budget_review(env, now)
    env[field] = value
    with pytest.raises((native.inno.ExtractionError, ValueError)):
        native.budget_review(env, now)


@pytest.mark.parametrize('field,value', [('GITHUB_RUN_ATTEMPT', '2'), ('GITHUB_REF', 'refs/heads/main'),
    ('CF_WORKFLOW_SHA', 'b' * 40), ('CF_CONFIRM_TOOL_CHECK', 'false'), ('GITHUB_ACTOR', 'someone-else')])
def test_native_authority_refuses_replay_source_and_scope(monkeypatch, field, value):
    env = {**budget_env(), 'GITHUB_ACTIONS': 'true', 'RUNNER_OS': 'Windows', 'RUNNER_ARCH': 'X64',
           'RUNNER_ENVIRONMENT': 'github-hosted', 'GITHUB_REPOSITORY': 'justintanghx/CostFlow',
           'GITHUB_ACTOR': 'justintanghx', 'GITHUB_TRIGGERING_ACTOR': 'justintanghx',
           'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_EVENT_NAME': 'workflow_dispatch',
           'GITHUB_REF': native.BRANCH, 'CF_CONFIRM_TOOL_CHECK': 'true',
           'GITHUB_SHA': 'a' * 40, 'CF_WORKFLOW_SHA': 'a' * 40}
    monkeypatch.setattr(native, 'sys', SimpleNamespace(platform='win32', version='3.13.7'))
    monkeypatch.setattr(native, 'os', SimpleNamespace(name='nt'))
    monkeypatch.setattr(native, 'budget_review', lambda env: None)
    native.host(env)
    env[field] = value
    with pytest.raises(native.inno.ExtractionError):
        native.host(env)


@pytest.mark.parametrize('text', ['3 app/payload.txt\n3 app/payload.txt\n', '4 app/payload.txt\n',
                                  '3 tmp/payload.txt\n', '3 app/payload.txt\n1 app/extra.txt\n'])
def test_listing_requires_exact_unique_fixed_paths_and_sizes(text):
    expected = {'app/payload.txt': {'bytes': 3, 'sha256': 'a' * 64}}
    native.listing('3 app/payload.txt\n', expected)
    with pytest.raises(native.inno.ExtractionError):
        native.listing(text, expected)


def test_unsigned_probe_rejects_embedded_signature(tmp_path):
    path = tmp_path / 'probe.exe'
    path.write_bytes(pe_bytes())
    assert native.unsigned_pe(path)['certificate_table_absent'] is True
    path.write_bytes(pe_bytes(signed=True))
    with pytest.raises(native.inno.ExtractionError, match='UNSIGNED_PE'):
        native.unsigned_pe(path)


@pytest.mark.parametrize('foreign', ['extra.txt', 'link'])
def test_literal_cleanup_preserves_unknown_or_link_state(tmp_path, foreign):
    work = tmp_path / 'owned'
    work.mkdir()
    (work / 'known.txt').write_bytes(b'public')
    if foreign == 'link':
        (work / foreign).symlink_to(work / 'known.txt')
    else:
        (work / foreign).write_bytes(b'foreign')
    with pytest.raises(native.inno.ExtractionError, match='CLEANUP'):
        native.cleanup(work, {'known.txt'}, {})
    assert (work / 'known.txt').read_bytes() == b'public'
    assert (work / foreign).exists()


def test_literal_cleanup_handles_empty_successful_command_log(tmp_path):
    work = tmp_path / 'owned'
    work.mkdir()
    (work / 'source-clean.txt').write_bytes(b'')
    report = {}
    native.cleanup(work, {'source-clean.txt'}, report)
    assert report['cleanup']['complete'] is True and not work.exists()


def test_actual_candidate_11_compiler_93_and_installer_95_pins_remain_disabled(monkeypatch):
    manifest = ROOT / native.INPUTS
    monkeypatch.setenv('CF_INPUTS_SHA256', native.hashlib.sha256(manifest.read_bytes()).hexdigest())
    candidate, payload, compiler = native.pins()
    assert len(candidate['members']) == 11 and len(payload) == 95 and len(compiler) == 93
    assert candidate['ready'] is False and candidate['windows_qualified'] is False
    installed = json.loads((ROOT / 'scripts/cloud_inno_extract_windows_lock.json').read_text())
    assert installed['ready'] is installed['enabled'] is installed['windows_qualified'] is False
    assert installed['signing_allowed'] is installed['installer_execution_allowed'] is False
    assert installed['binary'] == candidate['binary'] and installed['members'] == candidate['members']
    assert installed['qualified_setup_data_versions'] == ['6.4.0.1 (unicode)']


@pytest.mark.parametrize('change', ['license', 'extra-target', 'probe', 'compiler-lock'])
def test_complete_input_pins_reject_adjacent_candidate_and_public_input_drift(tmp_path, monkeypatch, change):
    manifest = json.loads((ROOT / native.INPUTS).read_text())
    for descriptor in manifest['files']:
        target = tmp_path / descriptor['path']
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / descriptor['path'], target)
    target_manifest = tmp_path / native.INPUTS
    target_manifest.write_bytes((ROOT / native.INPUTS).read_bytes())
    monkeypatch.setattr(native, 'ROOT', tmp_path)
    monkeypatch.setenv('CF_INPUTS_SHA256', native.hashlib.sha256(target_manifest.read_bytes()).hexdigest())
    native.pins()
    targets = {'license': native.CANDIDATE + '/licenses/innoextract-LICENSE.txt',
               'extra-target': native.CANDIDATE + '/Setup.exe',
               'probe': native.PROBE + '/payload.txt', 'compiler-lock': native.COMPILER_LOCK}
    (tmp_path / targets[change]).write_bytes(b'changed public input')
    with pytest.raises(native.inno.ExtractionError):
        native.pins()


@pytest.fixture
def modeled_commands(tmp_path, monkeypatch):
    root = tmp_path / 'source'
    tool = root / native.CANDIDATE / 'innoextract.exe'
    tool.parent.mkdir(parents=True)
    tool.write_bytes(pe_bytes())
    probe = root / native.PROBE
    probe.mkdir(parents=True)
    (probe / 'payload.txt').write_bytes(b'public probe\n')
    (probe / 'probe.iss').write_bytes(b'fixed public modeled ISS')
    payload_data = b'public modeled compiler bytes'
    expected = native.inno.known_inventory([row('app/ISCC.exe', payload_data)])
    compiler = {'ISCC.exe': expected['app/ISCC.exe']}
    candidate = {'binary': native.wrapper.identity(tool), 'members': [row('innoextract.exe', pe_bytes())]}
    monkeypatch.setattr(native, 'ROOT', root)
    monkeypatch.setattr(native, 'pins', lambda diagnostics=None: (candidate, expected, compiler))
    monkeypatch.setattr(native, 'host', lambda env: None)
    monkeypatch.setattr(native, 'system_identity', lambda: {'modeled': True})
    monkeypatch.setattr(native, 'registry_guard', lambda: [])
    monkeypatch.setattr(native, 'registry_cleanup', lambda absent: None)
    deadline = (datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=380)).isoformat()
    public = {'GITHUB_ACTIONS': 'true', 'RUNNER_OS': 'Windows', 'RUNNER_ARCH': 'X64',
              'RUNNER_ENVIRONMENT': 'github-hosted', 'GITHUB_REPOSITORY': 'justintanghx/CostFlow',
              'GITHUB_ACTOR': 'justintanghx', 'GITHUB_TRIGGERING_ACTOR': 'justintanghx',
              'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_EVENT_NAME': 'workflow_dispatch',
              'GITHUB_REF': native.BRANCH, 'CF_CONFIRM_TOOL_CHECK': 'true',
              'CF_INPUTS_SHA256': 'a' * 64, 'RUNNER_TEMP': str(tmp_path)}
    for key, value in {**budget_env(), **public, 'GITHUB_SHA': 'a' * 40, 'CF_WORKFLOW_SHA': 'a' * 40,
                       'GITHUB_RUN_ID': '1', 'CF_DIAGNOSTIC_DEADLINE': deadline}.items():
        monkeypatch.setenv(key, value)
    installer_bytes = b'public modeled official input'
    monkeypatch.setattr(native, 'INSTALLER', {k: v for k, v in row('installer', installer_bytes).items() if k != 'path'})
    calls = []
    control = {'extra': False, 'cleanup': True, 'compile_drift': False, 'worker_failure': False,
               'windows_listing': False, 'extract_drift': False, 'drift_phase': '',
               'wrong_compiler_version': False, 'signed_output': False, 'extra_output': False,
               'wrong_probe_version': False}

    def owned_command(args, cwd, env, stream, timeout_seconds, diagnostics):
        calls.append(args)
        diagnostics['tree_cleanup_complete'] = control['cleanup']
        if '--download-official' in args:
            if control['worker_failure']:
                stream.write(json.dumps({'passed': False, 'failure_code': 'NATIVE_INNO_DOWNLOAD_CAP',
                                         'error_type': 'ExtractionError'}).encode())
                return 1
            Path(args[-1]).write_bytes(installer_bytes)
            text = ''
        elif args[0] == 'git':
            text = 'a' * 40 + '\n' if 'rev-parse' in args else ''
        elif args[0] == str(tool):
            if '--version' in args:
                text = 'innoextract 1.10-dev\nExtracts installers created by Inno Setup 1.2.10 to 6.3.3\n'
            elif '--data-version' in args:
                text = ('6.3.3 (unicode)' if control['wrong_probe_version']
                        and args[-1].endswith(native.OUTPUT_NAME) else native.VERSION) + '\n'
            elif '--list' in args:
                data = (probe / 'payload.txt').read_bytes() if args[-1].endswith(native.OUTPUT_NAME) else payload_data
                name = 'payload.txt' if args[-1].endswith(native.OUTPUT_NAME) else 'ISCC.exe'
                text = f'{len(data)} app/{name}\n'
                if control['windows_listing']:
                    text = text.replace('/', '\\').replace('\n', '\r\n')
            else:
                output = Path(args[args.index('--output-dir') + 1])
                (output / 'app').mkdir()
                is_probe = args[-1].endswith(native.OUTPUT_NAME)
                data = (probe / 'payload.txt').read_bytes() if is_probe else payload_data
                if control['extract_drift'] or output.name == control['drift_phase']:
                    data = b'X' * len(data)
                (output / 'app' / ('payload.txt' if is_probe else 'ISCC.exe')).write_bytes(data)
                if control['extra']:
                    (output / 'extra.txt').write_bytes(b'foreign')
                text = ''
        else:
            assert args[0].endswith('extract-a/app/ISCC.exe')
            output = Path(args[1][2:])
            (output / native.OUTPUT_NAME).write_bytes(pe_bytes(signed=control['signed_output']))
            if control['extra_output']:
                (output / 'unexpected.txt').write_bytes(b'public')
            if control['compile_drift']:
                (Path(args[0]).parent / 'ISCC.exe').write_bytes(b'drift')
            text = 'Compiler engine version: Inno Setup ' + ('6.4.1' if control['wrong_compiler_version'] else '6.4.0') + '\n'
        stream.write(text.encode())
        return 0

    monkeypatch.setattr(native.wrapper, 'owned_command', owned_command)
    return root, tmp_path / 'report', calls, control


@pytest.mark.parametrize('windows_listing', [False, True])
def test_modeled_complete_flow_only_executes_reader_and_extracted_compiler(modeled_commands, windows_listing):
    root, output, calls, control = modeled_commands
    control['windows_listing'] = windows_listing
    report = native.qualify(output)
    assert report['passed'] is True and report['cleanup']['complete'] is True
    assert report['ready'] is False and report['full_signing_chain_qualified'] is False
    assert not (output / 'owned').exists() and (root / native.CANDIDATE / 'innoextract.exe').exists()
    assert sum('--extract' in args for args in calls) == 3
    # UTC preservation uses the fixed reader's explicit close path; none loses buffered tails.
    assert all(args[args.index('--timestamps') + 1] == 'utc' for args in calls if '--extract' in args)
    assert all(args[0] == 'git' or '--download-official' in args or args[0].endswith('innoextract.exe')
               or args[0].endswith('extract-a/app/ISCC.exe') for args in calls)
    assert len((output / 'summary.json').read_bytes()) <= 32768


@pytest.mark.parametrize('failure', ['extra', 'cleanup', 'compile_drift'])
def test_modeled_failure_cannot_qualify_and_preserves_small_actual_failure_report(modeled_commands, failure):
    _, output, _, control = modeled_commands
    control[failure] = False if failure == 'cleanup' else True
    report = native.qualify(output)
    assert report['passed'] is False and report['native_tool_qualified'] is False
    assert report['ready'] is False and report['installer_executed'] is False
    assert report['failure_code'] and (output / 'summary.json').is_file()
    if failure == 'extra':
        assert report['cleanup']['complete'] is False
        assert (output / 'owned/extract-a/extra.txt').read_bytes() == b'foreign'
    if failure == 'cleanup':
        assert report['cleanup']['complete'] is False and (output / 'owned').exists()


def test_modeled_global_deadline_never_renews(modeled_commands, monkeypatch):
    _, output, _, _ = modeled_commands
    deadlines = []
    def budget(deadline, cap=90):
        deadlines.append(deadline)
        if len(deadlines) >= 7:
            raise native.inno.ExtractionError('MODELED_DEADLINE')
        return min(cap, 60)
    monkeypatch.setattr(native.wrapper, 'budget', budget)
    report = native.qualify(output)
    assert report['passed'] is False and report['failure_code'] == 'MODELED_DEADLINE'
    assert len(set(deadlines)) == 1 and report['cleanup']['complete'] is True


def test_successful_crc_command_cannot_hide_same_size_hash_drift_or_its_scope(modeled_commands):
    _, output, calls, control = modeled_commands
    control['windows_listing'] = control['extract_drift'] = True
    report = native.qualify(output)
    assert report['passed'] is False and report['cleanup']['complete'] is True
    assert report['failure_code'] == 'NATIVE_INNO_INVENTORY'
    assert report['inventory_failure']['scope'] == 'compiler-after-extract-a-crc'
    assert report['commands'][-1]['role'] == 'extract-a-crc' and report['commands'][-1]['exit_code'] == 0
    delta = report['inventory_difference']
    assert delta['expected_count'] == delta['actual_count'] == 1
    assert delta['missing_count'] == delta['unexpected_count'] == delta['size_mismatch_count'] == 0
    assert delta['sha256_mismatch_count'] == 1 and delta['sha256_mismatches'][0]['path'] == 'ISCC.exe'
    assert sum('--extract' in args for args in calls) == 1
    assert report['ready'] is False and report['full_signing_chain_qualified'] is False
    assert len((output / 'summary.json').read_bytes()) <= 32768


@pytest.mark.parametrize('phase,scope', [('extract-b', 'extract-b-payload'),
                                       ('probe-readback', 'probe-readback-payload')])
def test_later_readbacks_keep_exact_hash_checks_and_failure_location(modeled_commands, phase, scope):
    _, output, _, control = modeled_commands
    control['windows_listing'] = True
    control['drift_phase'] = phase
    report = native.qualify(output)
    assert report['passed'] is False and report['cleanup']['complete'] is True
    assert report['inventory_failure']['scope'] == scope
    assert report['inventory_difference']['sha256_mismatch_count'] == 1
    assert report['inventory_difference']['size_mismatch_count'] == 0
    assert report['failure_code'] == 'NATIVE_INNO_INVENTORY'


@pytest.mark.parametrize('change,code', [('wrong_compiler_version', 'COMPILER_VERSION'),
    ('signed_output', 'UNSIGNED_PE'), ('extra_output', 'COMPILE_OUTPUT_SCOPE'),
    ('wrong_probe_version', 'DATA_VERSION')])
def test_micro_compile_and_probe_readback_still_refuse_version_signature_or_extra_output(modeled_commands, change, code):
    _, output, _, control = modeled_commands
    control[change] = True
    control['windows_listing'] = True
    report = native.qualify(output)
    assert report['passed'] is False and report['ready'] is False and report['signing_allowed'] is False
    assert report['failure_code'] == 'NATIVE_INNO_' + code
    assert report['cleanup']['complete'] is (change != 'extra_output')


@pytest.mark.parametrize('change,code,field', [
    ('missing', 'INVENTORY', 'missing_count'), ('extra', 'INVENTORY', 'unexpected_count'),
    ('size', 'INVENTORY', 'size_mismatch_count'), ('hash', 'INVENTORY', 'sha256_mismatch_count'),
    ('case', 'INVENTORY', 'case_name_pairs'), ('directory', 'DIRECTORY_SCOPE', 'unexpected_directory_count'),
])
def test_inventory_difference_keeps_strict_bytes_names_and_directories(tmp_path, change, code, field):
    (tmp_path / 'app').mkdir()
    target = tmp_path / 'app/payload.txt'
    target.write_bytes(b'aaa')
    expected = native.inno.known_inventory([row('app/payload.txt', b'aaa')])
    native.exact_inventory(tmp_path, expected)
    if change == 'missing':
        target.unlink()
    elif change == 'extra':
        (tmp_path / 'app/extra.txt').write_bytes(b'public')
    elif change == 'size':
        target.write_bytes(b'aaaa')
    elif change == 'hash':
        target.write_bytes(b'bbb')
    elif change == 'case':
        target.rename(tmp_path / 'app/Payload.txt')
    else:
        (tmp_path / 'empty-extra-directory').mkdir()
    report = {}
    with pytest.raises(native.inno.ExtractionError, match='NATIVE_INNO_' + code):
        native.exact_inventory(tmp_path, expected, report, 'fixed-fixture')
    assert report['inventory_failure']['scope'] == 'fixed-fixture'
    assert report['inventory_difference'][field] == 1
    assert str(tmp_path) not in json.dumps(report)


@pytest.mark.parametrize('unsafe', ['link', 'hardlink', 'private'])
def test_inventory_security_failure_retains_scope_without_reading_or_reporting_unsafe_paths(tmp_path, unsafe):
    target = tmp_path / 'payload.txt'
    target.write_bytes(b'public')
    expected = native.inno.known_inventory([row('payload.txt', b'public')])
    if unsafe == 'link':
        (tmp_path / 'unrelated').symlink_to(target)
    elif unsafe == 'hardlink':
        (tmp_path / 'unrelated').hardlink_to(target)
    else:
        (tmp_path / 'private.pfx').write_bytes(b'not a real credential')
    report = {}
    with pytest.raises(ValueError):
        native.exact_inventory(tmp_path, expected, report, 'fixed-fixture')
    assert report['inventory_failure']['scope'] == 'fixed-fixture'
    assert 'inventory_difference' not in report and 'private.pfx' not in json.dumps(report)
    assert str(tmp_path) not in json.dumps(report)


def test_inventory_diagnostic_samples_are_bounded_and_withhold_nonpublic_names():
    expected = {f'app/{"a" * 210}{index:03d}.txt': {'bytes': 3, 'sha256': 'a' * 64} for index in range(50)}
    expected.update({f'app/{"b" * 210}{index:03d}.txt': {'bytes': 3, 'sha256': 'b' * 64} for index in range(50)})
    actual = {name: {'bytes': 4, 'sha256': 'c' * 64} for name in expected if '/a' in name}
    actual.update({name.upper(): {'bytes': 3, 'sha256': 'b' * 64} for name in expected if '/b' in name})
    actual.update({r'C:\Users\private.pfx': {'bytes': 1, 'sha256': 'd' * 64},
                   'app/key.pfx': {'bytes': 1, 'sha256': 'd' * 64}})
    delta = native.inventory_difference(actual, expected, {'x' * 230 + str(i) for i in range(30)},
                                         {'y' * 230 + str(i) for i in range(30)})
    assert delta['size_mismatch_count'] == delta['sha256_mismatch_count'] == 50
    assert delta['missing_count'] == delta['case_name_pairs'] == 50 and delta['unexpected_count'] == 52
    assert delta['withheld_nonpublic_names'] == 2 and delta['samples_truncated_for_bytes'] is True
    encoded = json.dumps(delta)
    assert 'Users' not in encoded and 'key.pfx' not in encoded and len(encoded.encode()) <= 12288


def test_model_exhausted_setup_window_refuses_before_tool_or_download(modeled_commands, monkeypatch):
    _, output, calls, _ = modeled_commands
    deadline = (datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=59)).isoformat()
    monkeypatch.setenv('CF_DIAGNOSTIC_DEADLINE', deadline)
    report = native.qualify(output)
    assert report['passed'] is False and not calls and report['cleanup']['complete'] is True
    assert report['failure_code'] == 'NATIVE_INNO_JOB_REMAINING_BUDGET'


def test_modeled_download_worker_preserves_fixed_public_error_code(modeled_commands):
    _, output, _, control = modeled_commands
    control['worker_failure'] = True
    report = native.qualify(output)
    assert report['passed'] is False and report['failure_code'] == 'NATIVE_INNO_DOWNLOAD_CAP'
    assert report['commands'][-1]['worker_failure_code'] == 'NATIVE_INNO_DOWNLOAD_CAP'
    assert report['cleanup']['complete'] is True


def test_failure_report_preserves_owned_process_cleanup_and_timeout_codes():
    error = native.wrapper.gate.PreparationError('public fixed message', code='WRAPPER_TREE_CLEANUP_INCOMPLETE')
    assert native.failure(error)['failure_code'] == 'WRAPPER_TREE_CLEANUP_INCOMPLETE'
    assert native.failure(native.subprocess.TimeoutExpired('owned public command', 60))['failure_code'] == 'NATIVE_INNO_PROCESS_TIMEOUT'


@pytest.fixture
def modeled_registry(monkeypatch):
    keys, queried, deleted = {}, [], []
    class Handle:
        def __init__(self, name):
            self.name = name
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
    def open_key(root, name, reserved, access):
        if name not in keys:
            raise FileNotFoundError
        return Handle(name)
    def info(handle):
        queried.append(handle.name)
        return (*keys[handle.name], 0)
    def delete(root, name, view, reserved):
        deleted.append(name)
        del keys[name]
    api = SimpleNamespace(HKEY_CURRENT_USER=1, KEY_WOW64_32KEY=32, KEY_WOW64_64KEY=64, KEY_READ=1,
                          OpenKey=open_key, QueryInfoKey=info, DeleteKeyEx=delete)
    monkeypatch.setitem(sys.modules, 'winreg', api)
    return keys, queried, deleted


def test_existing_iscc_config_refused_without_reading_values(modeled_registry):
    keys, queried, deleted = modeled_registry
    keys[r'Software\Jordan Russell\Inno Setup'] = (0, 1)
    with pytest.raises(native.inno.ExtractionError, match='ISCC_CONFIG_PRESENT'):
        native.registry_guard()
    assert not queried and not deleted


def test_registry_cleanup_only_removes_new_literal_empty_keys(modeled_registry):
    keys, _, deleted = modeled_registry
    parents = native.registry_guard()
    parent = r'Software\Jordan Russell'
    root = parent + r'\Inno Setup'
    keys.update({parent: (0, 0), root: (0, 0), root + r'\SignTools': (0, 0)})
    native.registry_cleanup(parents)
    assert not keys and set(deleted) == {parent, root, root + r'\SignTools'}
    keys[root] = (0, 1)
    with pytest.raises(native.inno.ExtractionError, match='ISCC_CONFIG_CLEANUP_SCOPE'):
        native.registry_cleanup([])
    assert root in keys


@pytest.mark.parametrize('url', ['http://release-assets.githubusercontent.com/file',
    'https://library-download.example/file', 'https://user:password@release-assets.githubusercontent.com/file'])
def test_official_download_refuses_credentials_library_and_unreviewed_origins(url):
    request = native.urllib.request.Request(native.INSTALLER_URL)
    with pytest.raises(native.inno.ExtractionError, match='DOWNLOAD_REDIRECT'):
        native.OfficialRedirect().redirect_request(request, None, 302, 'found', {}, url)


def test_retained_linux_original_and_windows_separator_model_are_the_same_exact_95():
    packet = ROOT / native.READBACK
    expected = native.inno.known_inventory(json.loads(packet.read_text())['payload_members'])
    original = (ROOT / native.PACKET / 'native-listing-diagnosis-20261009/reused-linux-original-listing.txt').read_bytes()
    assert native.hashlib.sha256(original).hexdigest() == 'cb1b971d04aa8df948f28c07a626a9b2d0e5137c40626a2948e8150825f7900b'
    linux = original.decode('ascii')
    windows = linux.replace('/', '\\').replace('\n', '\r\n')
    report = {}
    left = native.listing(linux, expected, report, 'linux-model')
    right = native.listing(windows, expected, report, 'windows-model')
    assert left == right == {name: value['bytes'] for name, value in expected.items()}
    assert len(left) == 95 and sum(left.values()) == 15554931 and report == {}
    # A real byte difference still fails after the separator transform.
    first = windows.splitlines()[0]
    changed = windows.replace(first, str(int(first.split(' ', 1)[0]) + 1) + ' ' + first.split(' ', 1)[1], 1)
    with pytest.raises(native.inno.ExtractionError, match='LIST_COVERAGE'):
        native.listing(changed, expected, report, 'extract-a-listing')
    delta = report['listing_differences']['extract-a-listing']
    assert delta['expected_count'] == delta['actual_count'] == 95
    assert delta['missing_count'] == delta['unexpected_count'] == delta['case_name_pairs'] == 0
    assert delta['size_mismatch_count'] == 1 and delta['separator_same_size_pairs'] == 94
    assert delta['normalization_accepted'] is True and delta['separator_name_pairs'] == 95
    assert delta['actual_members_complete'] is True and len(delta['actual_members']) == 95
    assert len(json.dumps(delta).encode()) <= 12288 and len(delta['separator_examples']) == 6


@pytest.mark.parametrize('separator', ['/', '\\'])
@pytest.mark.parametrize('text,field', [('4 app/payload.txt', 'size_mismatch_count'),
    ('3 app/Payload.txt', 'case_name_pairs'), ('3 app/payload.txt\n1 app/extra.txt', 'unexpected_count'),
    ('', 'missing_count')])
def test_difference_diagnostic_never_ignores_size_case_extra_or_missing_mismatch(text, field, separator):
    expected = {'app/payload.txt': {'bytes': 3, 'sha256': 'a' * 64}}
    report = {}
    with pytest.raises(native.inno.ExtractionError, match='LIST_COVERAGE'):
        native.listing(text.replace('/', separator), expected, report, 'extract-a-listing')
    assert report['listing_differences']['extract-a-listing'][field] == 1


@pytest.mark.parametrize('name', [
    '/app/payload.txt', r'\app\payload.txt', 'C:/app/payload.txt', r'C:app\payload.txt',
    r'\\server\app\payload.txt', r'\\?\C:\app\payload.txt', '//server/app/payload.txt',
    'app//payload.txt', r'app\\payload.txt', 'app/\\payload.txt', 'app/', 'app\\',
    './app/payload.txt', 'app/./payload.txt', r'app\..\app\payload.txt', 'app/../app/payload.txt',
    'app/payload.txt.', 'app/payload.txt ', 'app/CON.txt', r'app\AUX\payload.txt',
    'app/payload.txt:stream', 'app/pay?load.txt', 'app/pay*load.txt', 'app/pay|load.txt',
    'app/pay<load.txt', 'app/pay>load.txt', 'app/pay"load.txt', 'app/pay\tload.txt',
    'app/payload.txt\x00', 'app/payload.txt\x7f', 'app/payload.txt\v', 'app/payload.txt\u0085',
    'app/pay\rload.txt', 'app/' + 'x' * 237,
])
def test_listing_rejects_unsafe_raw_paths_before_normalizing(name):
    expected = {'app/payload.txt': {'bytes': 3, 'sha256': 'a' * 64}}
    with pytest.raises(native.inno.ExtractionError, match='LIST_(PATH|FORMAT)'):
        native.listing('3 ' + name + '\n', expected)


@pytest.mark.parametrize('names', [
    ['app/payload.txt', 'app/payload.txt'], ['app/payload.txt', r'app\payload.txt'],
    [r'app\dir\payload.txt', r'app/dir\payload.txt'], ['app/payload.txt', r'app\Payload.txt'],
    ['app/Dir/a.txt', r'app\dir\b.txt'], ['app/payload.txt', r'app\payload.txt\child.txt'],
])
def test_listing_rejects_separator_case_and_file_directory_collisions(names):
    expected = {name.replace('\\', '/'): {'bytes': 3, 'sha256': 'a' * 64} for name in names}
    with pytest.raises(native.inno.ExtractionError, match='LIST_COLLISION'):
        native.listing('\n'.join('3 ' + name for name in names), expected)


def test_listing_diagnostic_withholds_host_private_and_overlarge_member_data():
    rows = {r'C:\Users\unrelated\private.pfx': 1, 'app/key.pfx': 1,
            'tmp/../host-file': 1, 'app/overlarge.txt': native.inno.MAX_BYTES + 1}
    rows.update({'app/' + 'x' * 230 + str(index): 1 for index in range(200)})
    delta = native.listing_difference(rows, {'app/payload.txt': 3})
    encoded = json.dumps(delta)
    assert 'Users' not in encoded and 'private.pfx' not in encoded and 'key.pfx' not in encoded
    assert delta['withheld_nonpublic_or_out_of_range_count'] >= 4
    assert delta['actual_members_complete'] is False and 'actual_members' not in delta
    assert len(encoded.encode()) <= 12288
