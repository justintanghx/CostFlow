"""Extractor boundaries and all three embedded public files; never execute Setup."""
import hashlib
import json
import struct
from pathlib import Path

import pytest

from scripts import read_inno_payload as inno
from scripts import release_signing_preflight as signing


def descriptor(path):
    return {'bytes': path.stat().st_size, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


@pytest.fixture
def extracted(tmp_path, monkeypatch):
    tool = tmp_path / 'tools/innoextract'
    tool.parent.mkdir()
    tool.write_bytes(b'reviewed synthetic extractor bytes, never executed')
    setup = tmp_path / 'public.exe'
    setup.write_bytes(b'MZ public fixture bytes, never executed')
    rows = [{'path': 'tmp/CostFlow-Setup.exe', 'bytes': 3, 'sha256': hashlib.sha256(b'MZ!').hexdigest()}]
    manifest = {'schema': 'costflow.inno_known_input.v1', 'installer': descriptor(setup), 'files': rows}
    lock = {'schema': 'costflow.inno_extract_tool.v1', 'platform': 'linux-x86_64',
            'binary': descriptor(tool), 'qualified_setup_data_versions': ['6.4.0.1 (unicode)']}
    (tmp_path / 'scripts').mkdir()
    (tmp_path / 'scripts/cloud_inno_extract_lock.json').write_text(json.dumps(lock))
    monkeypatch.setattr(inno, 'ROOT', tmp_path)
    calls = []
    def run(executable, args):
        assert executable == tool
        calls.append(args)
        if '--data-version' in args:
            return '6.4.0.1 (unicode)\n'
        if '--list' in args:
            return ('3 tmp\\CostFlow-Setup.exe\r\n' if inno.sys.platform == 'win32'
                    else '3 tmp/CostFlow-Setup.exe\n')
        output = Path(args[args.index('--output-dir')+1])
        (output / 'tmp').mkdir()
        (output / rows[0]['path']).write_bytes(b'MZ!')
        return ''
    monkeypatch.setattr(inno, 'run_read', run)
    return tool, lock, setup, manifest, tmp_path / 'out', calls


@pytest.mark.parametrize('windows', [False, True])
def test_only_pinned_extractor_runs_and_extracted_programs_are_data(extracted, monkeypatch, windows):
    if windows:
        lock = extracted[1]
        lock.update(platform='windows-x86_64', ready=True, enabled=True, windows_qualified=True,
                    members=[{'path': extracted[0].name, **descriptor(extracted[0])}])
        (inno.ROOT / 'scripts/cloud_inno_extract_windows_lock.json').write_text(json.dumps(lock))
        monkeypatch.setattr(inno, 'sys', type('Platform', (), {'platform': 'win32'}))
    result = inno.extract_known(*extracted[:5], run=inno.run_read if windows else None)
    assert result['file_count'] == 1 and result['passed'] is True
    assert result['installer_executed'] is False and result['trust_store_changed'] is False
    assert len(extracted[5]) == 3
    assert all('--gog' not in args for args in extracted[5])
    assert '--test' in extracted[5][-1] and '--no-extract-unknown' in extracted[5][-1]
    command = extracted[5][-1]
    assert command[command.index('--timestamps') + 1] == ('utc' if windows else 'none')


@pytest.mark.parametrize('pending', ['ready', 'enabled', 'windows_qualified', 'runner'])
def test_pending_windows_reader_refuses_before_any_command(extracted, monkeypatch, pending):
    lock = extracted[1]
    lock.update(platform='windows-x86_64', ready=True, enabled=True, windows_qualified=True,
                members=[{'path': extracted[0].name, **descriptor(extracted[0])}])
    if pending != 'runner':
        lock[pending] = False
    (inno.ROOT / 'scripts/cloud_inno_extract_windows_lock.json').write_text(json.dumps(lock))
    monkeypatch.setattr(inno, 'sys', type('Platform', (), {'platform': 'win32'}))
    with pytest.raises(inno.ExtractionError, match='INNO_PLATFORM_REJECTED'):
        inno.extract_known(*extracted[:5], run=None if pending == 'runner' else inno.run_read)
    assert not extracted[5] and not extracted[4].exists()


@pytest.fixture
def windows_cli(extracted, monkeypatch):
    from scripts import cloud_wrapper_checkpoint as wrapper

    tool, lock, setup, manifest, output, _ = extracted
    lock.update(platform='windows-x86_64', ready=True, enabled=True, windows_qualified=True,
                members=[{'path': tool.name, **descriptor(tool)}])
    lock_path = inno.ROOT / 'scripts/cloud_inno_extract_windows_lock.json'
    lock_path.write_text(json.dumps(lock))
    manifest_path = inno.ROOT / 'input.json'
    manifest_path.write_text(json.dumps(manifest))
    monkeypatch.setattr(inno, 'sys', type('Platform', (), {'platform': 'win32'}))
    control = {'mode': '', 'commands': [], 'deadlines': []}
    original_budget = wrapper.budget

    def budget(deadline, cap=90):
        control['deadlines'].append(deadline)
        if control['mode'] == 'deadline_before' or (
                control['mode'] == 'deadline_after' and len(control['deadlines']) == 2) or (
                control['mode'] == 'deadline_completion' and len(control['deadlines']) == 7):
            raise signing.PreparationError('explicit expired deadline model', 'WRAPPER_DEADLINE')
        return original_budget(deadline, cap)

    def owned(args, cwd, env, stream, timeout_seconds, diagnostics):
        assert Path(args[0]).samefile(tool) and cwd == inno.ROOT and 0 < timeout_seconds <= 120
        assert not any(name.startswith(('COSTFLOW_', 'GITHUB_', 'AWS_')) for name in env)
        control['commands'].append(args)
        diagnostics['tree_cleanup_complete'] = control['mode'] != 'cleanup'
        if control['mode'] == 'timeout':
            raise inno.subprocess.TimeoutExpired('explicit owned-command model', timeout_seconds)
        text = 'A' * (inno.MAX_LOG + 1) if control['mode'] == 'cap' else inno.run_read(tool, args[1:])
        stream.write(text.encode())
        return 2 if control['mode'] == 'exit' else 0

    monkeypatch.setattr(wrapper, 'budget', budget)
    monkeypatch.setattr(wrapper, 'owned_command', owned)
    arguments = ['--tool', str(tool), '--lock', str(lock_path), '--lock-sha256', descriptor(lock_path)['sha256'],
                 '--installer', str(setup), '--manifest', str(manifest_path),
                 '--manifest-sha256', descriptor(manifest_path)['sha256'], '--output', str(output)]
    return arguments, control, extracted


def test_windows_cli_reuses_job_owner_for_every_command_and_one_deadline(windows_cli, capsys):
    arguments, control, extracted = windows_cli
    assert inno.main(arguments) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['passed'] is True and result['real_signing_qualified'] is False
    assert result['installer_executed'] is False and result['full_setup_qualified'] is False
    assert len(control['commands']) == 3 and len(control['deadlines']) == 7
    assert len(set(control['deadlines'])) == 1
    assert control['commands'][-1][control['commands'][-1].index('--timestamps') + 1] == 'utc'
    assert (extracted[4] / 'tmp/CostFlow-Setup.exe').read_bytes() == b'MZ!'


def test_windows_cli_binds_caller_relative_paths_before_root_cwd_launch(windows_cli, monkeypatch, capsys):
    arguments, control, extracted = windows_cli
    caller = inno.ROOT / 'caller'
    caller.mkdir()
    monkeypatch.chdir(caller)
    # Every CLI path is relative to the caller; ROOT has a different cwd.
    for name in ('--tool', '--lock', '--installer', '--manifest', '--output'):
        index = arguments.index(name) + 1
        arguments[index] = '../' + Path(arguments[index]).relative_to(inno.ROOT).as_posix()
    arguments[arguments.index('--output') + 1] = 'out'
    verified = []
    original = signing._sha256

    def readback(path):
        verified.append(path)
        return original(path)

    monkeypatch.setattr(signing, '_sha256', readback)
    assert inno.main(arguments) == 0 and json.loads(capsys.readouterr().out)['passed'] is True
    for args in control['commands']:
        assert Path(args[0]).is_absolute() and Path(args[-1]).is_absolute()
        assert Path(args[0]) in verified and Path(args[-1]) in verified
        assert Path(args[0]) == caller / '../tools/innoextract'
        assert Path(args[-1]) == caller / '../public.exe'
    assert (caller / 'out/tmp/CostFlow-Setup.exe').read_bytes() == b'MZ!'


def test_windows_cli_relative_link_is_not_resolved_away(windows_cli, monkeypatch):
    arguments, control, extracted = windows_cli
    caller = inno.ROOT / 'caller'
    caller.mkdir()
    (caller / 'linked').symlink_to(extracted[0].parent, target_is_directory=True)
    monkeypatch.chdir(caller)
    arguments[arguments.index('--tool') + 1] = 'linked/' + extracted[0].name
    with pytest.raises(signing.PreparationError, match='Link input refused'):
        inno.main(arguments)
    assert not control['commands'] and not extracted[4].exists()


@pytest.mark.parametrize('mode,code', [
    ('exit', 'INNO_TOOL_EXIT_REJECTED'), ('cleanup', 'INNO_TREE_CLEANUP_INCOMPLETE'),
    ('cap', 'INNO_TOOL_OUTPUT_CAP'), ('timeout', 'INNO_TOOL_TIMEOUT'),
    ('deadline_before', 'WRAPPER_DEADLINE'), ('deadline_after', 'WRAPPER_DEADLINE'),
])
def test_windows_cli_rejects_job_exit_cleanup_output_cap_and_expired_budget(windows_cli, mode, code):
    arguments, control, extracted = windows_cli
    control['mode'] = mode
    with pytest.raises(inno.ExtractionError, match=code):
        inno.main(arguments)
    assert not extracted[4].exists()
    assert len(set(control['deadlines'])) == 1
    assert len(control['commands']) == (0 if mode == 'deadline_before' else 1)


def test_windows_cli_disabled_operational_lock_refuses_before_owned_command(extracted, monkeypatch):
    from scripts import cloud_wrapper_checkpoint as wrapper

    root = Path(__file__).resolve().parents[1]
    lock = json.loads((root / 'scripts/cloud_inno_extract_windows_lock.json').read_text())
    lock_path = inno.ROOT / 'scripts/cloud_inno_extract_windows_lock.json'
    lock_path.write_text(json.dumps(lock))
    manifest_path = inno.ROOT / 'input.json'
    manifest_path.write_text(json.dumps(extracted[3]))
    monkeypatch.setattr(inno, 'sys', type('Platform', (), {'platform': 'win32'}))
    monkeypatch.setattr(wrapper, 'owned_command', lambda *a, **k: pytest.fail('disabled lock started a command'))
    with pytest.raises(inno.ExtractionError, match='INNO_PLATFORM_REJECTED'):
        inno.main(['--tool', str(extracted[0]), '--lock', str(lock_path),
                   '--lock-sha256', descriptor(lock_path)['sha256'], '--installer', str(extracted[2]),
                   '--manifest', str(manifest_path), '--manifest-sha256', descriptor(manifest_path)['sha256'],
                   '--output', str(extracted[4])])
    assert not extracted[4].exists() and not extracted[5]


def test_windows_cli_final_readback_cannot_outlive_original_deadline(windows_cli, capsys):
    arguments, control, _ = windows_cli
    control['mode'] = 'deadline_completion'
    with pytest.raises(inno.ExtractionError, match='WRAPPER_DEADLINE'):
        inno.main(arguments)
    assert capsys.readouterr().out == '' and len(control['commands']) == 3
    assert len(set(control['deadlines'])) == 1


@pytest.mark.parametrize('change', ['extra', 'drift', 'link', 'final_extra', 'final_drift'])
def test_windows_complete_tool_distribution_checked_before_commands_and_after_readback(
        extracted, monkeypatch, change):
    tool, lock, _, _, output, calls = extracted
    dependency = tool.parent / 'license.txt'
    dependency.write_bytes(b'fixed public distribution member')
    lock.update(platform='windows-x86_64', ready=True, enabled=True, windows_qualified=True,
                members=[{'path': path.name, **descriptor(path)} for path in (tool, dependency)])
    (inno.ROOT / 'scripts/cloud_inno_extract_windows_lock.json').write_text(json.dumps(lock))
    monkeypatch.setattr(inno, 'sys', type('Platform', (), {'platform': 'win32'}))
    if change == 'extra':
        (tool.parent / 'extra.txt').write_bytes(b'unapproved')
    elif change == 'drift':
        dependency.write_bytes(b'changed')
    elif change == 'link':
        (tool.parent / 'link').symlink_to(dependency)
    else:
        original = inno.run_read

        def run(tool, args):
            result = original(tool, args)
            if '--extract' in args:
                if change == 'final_extra':
                    (tool.parent / 'extra.txt').write_bytes(b'unapproved')
                else:
                    dependency.write_bytes(b'changed')
            return result

        monkeypatch.setattr(inno, 'run_read', run)
    with pytest.raises(inno.ExtractionError):
        inno.extract_known(*extracted[:5], run=inno.run_read)
    if not change.startswith('final_'):
        assert not calls and not output.exists()


def test_retained_exact_95_accepts_real_windows_listing_shape():
    root = Path(__file__).resolve().parents[1]
    packet = root / 'docs/signing-owner-approval/full-setup-import-20261009'
    expected = inno.known_inventory(json.loads(
        (packet / 'tool-byte-locks-20261009/official-compiler-byte-readback.json').read_text())['payload_members'])
    raw = (packet / 'native-listing-diagnosis-20261009/reused-linux-original-listing.txt').read_bytes()
    assert hashlib.sha256(raw).hexdigest() == 'cb1b971d04aa8df948f28c07a626a9b2d0e5137c40626a2948e8150825f7900b'
    linux = raw.decode('ascii')
    windows = linux.replace('/', '\\').replace('\n', '\r\n')
    assert inno.listed_inventory(linux, expected) == inno.listed_inventory(windows, expected)
    assert len(expected) == 95 and sum(row['bytes'] for row in expected.values()) == 15554931


@pytest.mark.parametrize('name', [
    '/tmp/CostFlow-Setup.exe', r'\tmp\CostFlow-Setup.exe', 'C:/tmp/CostFlow-Setup.exe',
    r'C:tmp\CostFlow-Setup.exe', r'\\server\tmp\CostFlow-Setup.exe',
    r'\\?\C:\tmp\CostFlow-Setup.exe', '//server/tmp/CostFlow-Setup.exe',
    'tmp//CostFlow-Setup.exe', r'tmp\\CostFlow-Setup.exe', 'tmp/\\CostFlow-Setup.exe',
    'tmp/', 'tmp\\', './tmp/CostFlow-Setup.exe', 'tmp/./CostFlow-Setup.exe',
    r'tmp\..\tmp\CostFlow-Setup.exe', 'tmp/../tmp/CostFlow-Setup.exe',
    'tmp/CostFlow-Setup.exe.', 'tmp/CostFlow-Setup.exe ', 'tmp/CON.exe', r'tmp\AUX\payload.txt',
    'tmp/CostFlow-Setup.exe:stream', 'tmp/pay?load.exe', 'tmp/pay*load.exe', 'tmp/pay|load.exe',
    'tmp/pay<load.exe', 'tmp/pay>load.exe', 'tmp/pay"load.exe', 'tmp/pay\tload.exe',
    'tmp/CostFlow-Setup.exe\x00', 'tmp/CostFlow-Setup.exe\x7f', 'tmp/CostFlow-Setup.exe\v',
    'tmp/CostFlow-Setup.exe\u0085', 'tmp/pay\rload.exe', 'tmp/' + 'x' * 237,
])
def test_unsafe_raw_listing_refused_before_output(extracted, monkeypatch, name):
    original = inno.run_read

    def run(tool, args):
        return '3 ' + name + '\n' if '--list' in args else original(tool, args)

    monkeypatch.setattr(inno, 'run_read', run)
    with pytest.raises(inno.ExtractionError, match='INNO_LIST_(PATH_REJECTED|REJECTED)'):
        inno.extract_known(*extracted[:5])
    assert not extracted[4].exists() and len(extracted[5]) == 1


@pytest.mark.parametrize('names', [
    ['app/payload.txt', 'app/payload.txt'], ['app/payload.txt', r'app\payload.txt'],
    [r'app\dir\payload.txt', r'app/dir\payload.txt'], ['app/payload.txt', r'app\Payload.txt'],
    ['app/Dir/a.txt', r'app\dir\b.txt'], ['app/payload.txt', r'app\payload.txt\child.txt'],
    [r'app\payload.txt\child.txt', 'app/payload.txt'],
])
def test_listing_refuses_duplicate_case_prefix_and_file_directory_collisions(names):
    with pytest.raises(inno.ExtractionError, match='INNO_LIST_COLLISION'):
        inno.listed_inventory('\r\n'.join('3 ' + name for name in names), {})


@pytest.mark.parametrize('listing', [
    '4 tmp\\CostFlow-Setup.exe\r\n', '3 tmp\\costflow-setup.exe\r\n',
    '3 Tmp\\CostFlow-Setup.exe\r\n', '3 tmp\\CostFlow-Setup.exe\r\n1 tmp\\extra.exe\r\n', '',
])
def test_normalized_listing_still_requires_exact_case_set_and_sizes(extracted, monkeypatch, listing):
    original = inno.run_read

    def run(tool, args):
        return listing if '--list' in args else original(tool, args)

    monkeypatch.setattr(inno, 'run_read', run)
    with pytest.raises(inno.ExtractionError, match='INNO_LIST_COVERAGE_DIFFER'):
        inno.extract_known(*extracted[:5])
    assert not extracted[4].exists() and len(extracted[5]) == 1


@pytest.mark.parametrize('listing', [
    f'{inno.MAX_BYTES + 1} app/payload.txt',
    f'{inno.MAX_BYTES} app/one.txt\n1 app/two.txt',
    '\n'.join(f'0 app/{index}.txt' for index in range(inno.MAX_FILES + 1)),
])
def test_listing_caps_apply_before_exact_inventory_comparison(listing):
    with pytest.raises(inno.ExtractionError, match='INNO_LIST_CAP'):
        inno.listed_inventory(listing, {})


def test_extracted_bytes_rechecked_after_final_tool_readback(extracted, monkeypatch):
    tool, _, _, _, output, _ = extracted
    original = signing._sha256
    calls = 0

    def reread(path):
        nonlocal calls
        digest = original(path)
        if path == tool:
            calls += 1
            if calls == 2:
                (output / 'tmp/CostFlow-Setup.exe').write_bytes(b'MZ?')
        return digest

    monkeypatch.setattr(signing, '_sha256', reread)
    with pytest.raises(inno.ExtractionError):
        inno.extract_known(*extracted[:5])


@pytest.mark.parametrize('change', ['tool', 'installer', 'lock', 'unknown', 'listing', 'missing', 'tamper', 'extra', 'link'])
@pytest.mark.parametrize('windows', [False, True])
def test_extractor_drift_and_unknown_formats_cannot_qualify(extracted, monkeypatch, change, windows):
    tool, lock, setup, manifest, output, calls = extracted
    if windows:
        lock.update(platform='windows-x86_64', ready=True, enabled=True, windows_qualified=True,
                    members=[{'path': extracted[0].name, **descriptor(extracted[0])}])
        (inno.ROOT / 'scripts/cloud_inno_extract_windows_lock.json').write_text(json.dumps(lock))
        monkeypatch.setattr(inno, 'sys', type('Platform', (), {'platform': 'win32'}))
    original = inno.run_read
    if change == 'tool':
        tool.write_bytes(b'changed')
    elif change == 'installer':
        setup.write_bytes(b'changed')
    elif change == 'lock':
        lock['qualified_setup_data_versions'].append('6.4.3 (unicode)')
    elif change in {'unknown', 'listing'}:
        def run(tool, args):
            if '--data-version' in args and change == 'unknown':
                return '6.4.3 (unicode)\n'
            if '--list' in args and change == 'listing':
                return '3 tmp/other.exe\n'
            return original(tool, args)
        monkeypatch.setattr(inno, 'run_read', run)
    else:
        def run(tool, args):
            result = original(tool, args)
            if '--extract' in args:
                path = output / 'tmp/CostFlow-Setup.exe'
                if change == 'missing':
                    path.unlink()
                elif change == 'tamper':
                    path.write_bytes(b'MZ?')
                elif change == 'extra':
                    (output / 'extra.txt').write_bytes(b'unapproved')
                else:
                    (output / 'link').symlink_to(path)
            return result
        monkeypatch.setattr(inno, 'run_read', run)
    with pytest.raises((inno.ExtractionError, signing.PreparationError)):
        inno.extract_known(tool, lock, setup, manifest, output, run=inno.run_read if windows else None)
    if change in {'tool', 'installer', 'lock'}:
        assert not calls and not output.exists()
    if change in {'unknown', 'listing'}:
        assert not output.exists()


@pytest.mark.parametrize('name', ['../escape.exe', '/absolute.exe', 'tmp/CON.exe', 'tmp/alias:stream',
                                'tmp/a\\b', 'tmp/synthetic.pfx', 'tmp/file.'])
def test_unsafe_manifest_member_refused_before_extraction(name):
    with pytest.raises(ValueError):
        inno.known_inventory([{'path': name, 'bytes': 1, 'sha256': 'a'*64}])


@pytest.fixture
def full_payload(tmp_path, monkeypatch):
    full = tmp_path / 'full.nupkg'
    full.write_bytes(b'PK synthetic complete package')
    setup = tmp_path / 'CostFlow-Setup.exe'
    offset = 64
    setup.write_bytes(b'MZ'+b'\x00'*14+struct.pack('<qq', offset, full.stat().st_size)
                      +signing.VELOPACK_BUNDLE_MARKER+full.read_bytes())
    ca, script = tmp_path / 'ca.cer', tmp_path / 'InstallCert.ps1'
    ca.write_bytes(b'synthetic public root')
    script.write_bytes(b'# public bootstrap script, never executed')
    monkeypatch.setitem(signing.SIGNER, 'root_sha256', descriptor(ca)['sha256'])
    root = tmp_path / 'extracted'
    (root / 'tmp').mkdir(parents=True)
    for name, path in [('CostFlow-Setup.exe', setup), ('costflow_ca.cer', ca), ('InstallCert.ps1', script)]:
        (root / 'tmp' / name).write_bytes(path.read_bytes())
    return root, setup, ca, script, full


def test_all_three_embedded_files_and_nested_velopack_match(full_payload):
    result = signing.verify_inno_payload_bound(*full_payload)
    assert result['embedded_files_match'] is True and result['file_count'] == 3
    assert result['velopack_setup']['embedded_package_matches'] is True
    assert result['installer_executed'] is False and result['trust_store_changed'] is False


def test_public_inputs_rechecked_after_nested_package_readback(full_payload, monkeypatch):
    original = signing.verify_velopack_setup_bound
    ca = full_payload[2]

    def reread(*args):
        result = original(*args)
        ca.write_bytes(b'changed public input after nested readback')
        return result

    monkeypatch.setattr(signing, 'verify_velopack_setup_bound', reread)
    with pytest.raises(signing.PreparationError):
        signing.verify_inno_payload_bound(*full_payload)


@pytest.mark.parametrize('change', ['setup', 'ca', 'script', 'package', 'extra', 'missing'])
def test_full_setup_cannot_substitute_any_public_payload(full_payload, change):
    root, setup, ca, script, full = full_payload
    if change in {'setup', 'ca', 'script'}:
        name = {'setup': 'CostFlow-Setup.exe', 'ca': 'costflow_ca.cer', 'script': 'InstallCert.ps1'}[change]
        (root / 'tmp' / name).write_bytes(b'changed')
    elif change == 'package':
        full.write_bytes(b'PK wrong complete package')
    elif change == 'extra':
        (root / 'tmp/extra.exe').write_bytes(b'MZ forbidden addition')
    else:
        (root / 'tmp/InstallCert.ps1').unlink()
    with pytest.raises(signing.PreparationError):
        signing.verify_inno_payload_bound(*full_payload)


def test_rc_inno_binary_resource_uses_numeric_version_and_text_keeps_rc():
    text = (Path(__file__).resolve().parents[1] / 'installer/CostFlow-Full-Setup.iss').read_text()
    assert 'VersionInfoVersion={#MyAppNumericVersion}' in text
    assert 'VersionInfoProductVersion={#MyAppNumericVersion}' in text
    assert 'VersionInfoTextVersion={#MyAppVersion}' in text
    assert 'VersionInfoProductTextVersion={#MyAppVersion}' in text


def test_rc_compiler_parameters_preserve_candidate_identity(tmp_path, monkeypatch):
    from scripts import build_full_setup as builder
    setup, ca = tmp_path/'setup.exe', tmp_path/'public.cer'
    setup.write_bytes(b'MZ synthetic, never executed')
    ca.write_bytes(b'synthetic public root')
    output = tmp_path/'out'
    commands = []
    def call(args):
        commands.append(args)
        if args[0] == 'synthetic-iscc':
            (output/'CostFlow-Full-Setup-2.4.7-rc.1.exe').write_bytes(b'MZ synthetic wrapper')
        return 0
    monkeypatch.setattr(builder, 'find_iscc', lambda: 'synthetic-iscc')
    monkeypatch.setattr(builder.subprocess, 'call', call)
    assert builder.main(['build_full_setup', '2.4.7-rc.1', '--velopack-setup', str(setup),
                         '--ca-cer', str(ca), '--output-dir', str(output),
                         '--staging-dir', str(tmp_path/'stage')]) == 0
    compile_args = next(args for args in commands if args[0] == 'synthetic-iscc')
    assert '/dMyAppVersion=2.4.7-rc.1' in compile_args
    assert '/dMyAppNumericVersion=2.4.7' in compile_args
    assert all('CostFlow-Full-Setup-2.4.7-rc.1.exe' not in args[0] for args in commands)
