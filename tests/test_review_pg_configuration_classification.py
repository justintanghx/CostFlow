"""Actual PostgreSQL15 configuration error shapes; no native server or Docker."""
import json

import pytest

from scripts import phase9_synthetic_api_rehearsal as runtime
from scripts import real_auth_stack as stack
from scripts import ten_service_cloud_ci as controller


@pytest.mark.parametrize('raw,configuration_failed', [
    (b'FATAL: configuration file "/private/private-secret.conf" contains errors\n', True),
    (b'LOG: syntax error in file "/private/private-secret.conf" line 4, near token "private-secret"\n'
     b'FATAL: configuration file "/private/private-secret.conf" contains errors\n', True),
    (b'FATAL: configuration file contains errors\n', True),
    (b'FATAL: could not open configuration file "/private/private-secret.conf": No such file or directory\n', False),
])
def test_actual_pg_config_failure_classification_survives_public_transport_without_private_text(raw, configuration_failed, capsys):
    command = {'operation': 'start', 'exit_code': 1, **stack.docker_error_diagnostic(b'', raw)}
    assert ('postgres_configuration_failed' in command['codes']) is configuration_failed
    record = {'failure_diagnostic': {'stage': 'db_start', 'exception_type': 'RehearsalBlocked',
        'reason': 'docker:command_rejected', 'command': command}}
    reduced = controller.runtime_evidence_diagnostics(runtime.ROOT, record)
    reduced = controller.runtime_evidence_diagnostics(runtime.ROOT, reduced)
    assert reduced['failure_diagnostic']['command']['codes'] == command['codes']
    controller.public_diagnostic({'status': 'failed', 'runtime_evidence': reduced})
    public = capsys.readouterr().out
    assert 'private-secret' not in public + json.dumps(reduced)
    assert '/private/' not in public + json.dumps(reduced)
    if configuration_failed:
        assert 'command_code=postgres_configuration_failed' in public
    else:
        assert 'file_not_found' in command['codes']
