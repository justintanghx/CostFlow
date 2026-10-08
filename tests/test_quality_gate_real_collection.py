"""Collect real retained files; an omitted Unix dependency must fail the guard."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

from scripts import ci_postgres_partition as partition

ROOT = Path(__file__).resolve().parents[1]
LINUX_CASES = {
    "tests/test_real_auth_stack.py": {
        "test_owned_tls_relay_forwards_to_same_endpoint_and_reaps",
        "test_observer_access_denied_preserves_safe_capture_without_bypassing_ownership",
    },
    "tests/test_cloud_windows_catalog.py": {"test_linux_is_not_native_qualification"},
    "tests/test_public_root_confirmation.py": {
        "test_actual_ps_and_native_confirm_observed_exact_owned_root_delete_only",
        "test_actual_discovery_and_native_confirmation_scope_complete_thread_enumeration",
        "test_actual_observation_loop_waits_only_before_reservation_within_same_deadline",
    },
    "tests/test_server_rebuild_reference.py": {
        "test_compose_native_parser_accepts_generated_synthetic_config_without_daemon_or_environment_reads",
        "test_native_compose_preserves_pooler_shell_and_stops_failed_stages",
        "test_native_compose_waits_for_health_and_blocks_dependents_on_failure",
    },
}


def _real_collection(output, owner_platform, *, deny_unix):
    # Keep the actual OS identity: changing sys.platform also changes third-party
    # and standard-library behaviour and would not model the collection boundary.
    script = textwrap.dedent('''
        import builtins
        import contextlib
        import io
        import json
        import sys
        from pathlib import Path
        import pytest

        root, output, owner_platform = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
        deny_unix = sys.argv[4] == '1'
        sys.path.insert(0, str(root))
        original_import = builtins.__import__
        failures, denied = [], []
        class Probe:
            def pytest_configure(self, config):
                suite = config.pluginmanager.get_plugin(str(root / 'tests/conftest.py'))
                assert suite is not None
                assert suite._non_linux_owner_collect_ignore('linux') == []
                suite.collect_ignore.extend(suite._non_linux_owner_collect_ignore(owner_platform))
                def importing(name, globals=None, locals=None, fromlist=(), level=0):
                    origin = (globals or {}).get('__file__', '')
                    if deny_unix and name in {'resource', 'fcntl'} and origin.startswith(str(root) + '/'):
                        denied.append({'module': name, 'origin': str(Path(origin).relative_to(root))})
                        raise ModuleNotFoundError(f"No module named '{name}'", name=name)
                    return original_import(name, globals, locals, fromlist, level)
                builtins.__import__ = importing
            def pytest_collectreport(self, report):
                if report.failed:
                    failures.append(report.nodeid)
            def pytest_sessionfinish(self, session, exitstatus):
                builtins.__import__ = original_import
                output.write_text(json.dumps({
                    'host_platform': sys.platform, 'owner_platform': owner_platform,
                    'exit_code': int(exitstatus), 'failures': failures, 'denied': denied,
                    'nodes': [item.nodeid for item in session.items],
                    'native_test_execution_claimed': False,
                }))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            status = pytest.main(['--collect-only', '-q', '--continue-on-collection-errors',
                '--strict-markers', '-p', 'no:cacheprovider', '-o', 'addopts='], plugins=[Probe()])
        raise SystemExit(status)
    ''')
    result = subprocess.run(
        [sys.executable, "-B", "-c", script, str(ROOT), str(output), owner_platform,
         "1" if deny_unix else "0"],
        cwd=ROOT, capture_output=True, text=True, timeout=150, check=False,
        env=os.environ | {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert output.is_file(), result.stderr[-2000:]
    report = json.loads(output.read_text())
    assert result.returncode == report["exit_code"] == 0, {
        "failures": report["failures"], "denied": report["denied"],
    }
    assert not report["native_test_execution_claimed"]
    assert len(report["nodes"]) == len(set(report["nodes"])) > 10000
    return set(report["nodes"])


def test_real_retained_collection_excludes_unix_imports_and_preserves_linux_universe(tmp_path):
    non_linux = _real_collection(tmp_path / "non-linux.json", "win32", deny_unix=True)
    assert not {node.split("::", 1)[0] for node in non_linux} & partition.LINUX_OWNER_MODULES
    # These portable modules must still collect all their mixed platform nodes.
    for module, functions in LINUX_CASES.items():
        actual = [node for node in non_linux if node.split("::", 1)[0] == module
                  and partition.split_pytest_nodeid(node)[2].split("[", 1)[0] in functions]
        assert actual, module
        assert all(partition.node_platform(node, "a") == "linux" for node in actual), module
    cases = [node for node in non_linux if node.split("::", 1)[0] in LINUX_CASES
             and partition.split_pytest_nodeid(node)[2].split("[", 1)[0]
             in LINUX_CASES[node.split("::", 1)[0]]]
    assert len(cases) == 51
    if sys.platform == "linux":
        linux = _real_collection(tmp_path / "linux.json", "linux", deny_unix=False)
        assert partition.LINUX_OWNER_MODULES <= {node.split("::", 1)[0] for node in linux}
        assert non_linux == {node for node in linux
                             if node.split("::", 1)[0] not in partition.LINUX_OWNER_MODULES}
