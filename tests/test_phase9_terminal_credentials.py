from __future__ import annotations

import json
import os
import subprocess
import sys
import traceback
from pathlib import Path

import pytest

from scripts import phase9_authority_job_receipts as jobs
from scripts import phase9_authority_mutation_scenarios as mutations
from scripts import phase9_full_cloud_authority_terminal as authority
from scripts import phase9_semantic_parity_evidence as business
from scripts.phase9_terminal_credentials import (
    TerminalCredentialError,
    assert_secret_free_command,
    load_dpapi_password,
    load_terminal_dsn,
    safe_error_payload,
)

CANARY_ENV = "COSTFLOW_TERMINAL_CANARY_SECRET"


def _canary() -> str:
    return "terminal-canary-never-serialize-7f4e"


def test_dpapi_and_dsn_failures_strip_secret_from_traceback_and_json(tmp_path: Path) -> None:
    canary = _canary()
    protected = tmp_path / "password.dpapi"
    protected.write_text("00", encoding="ascii")

    def fail_decode(_ciphertext: bytes) -> bytes:
        raise RuntimeError(f"decoder leaked {canary}")

    with pytest.raises(TerminalCredentialError) as caught:
        load_dpapi_password(
            protected,
            unprotect=fail_decode,
            acl_checker=lambda _path: True,
        )
    rendered = "\n".join(
        (
            str(caught.value),
            "".join(traceback.format_exception(caught.value)),
            json.dumps(safe_error_payload(caught.value), sort_keys=True),
        )
    )
    assert caught.value.code == "credential_dpapi_decode_failed"
    assert canary not in rendered

    with pytest.raises(TerminalCredentialError) as dsn_error:
        load_terminal_dsn(
            dsn_env="TERMINAL_DSN",
            database_prefix="costflow_staging",
            environment={
                "TERMINAL_DSN": (
                    f"postgresql://user:{canary}@127.0.0.1:not-a-port/costflow_staging"
                )
            },
        )
    dsn_rendered = "\n".join(
        (
            str(dsn_error.value),
            "".join(traceback.format_exception(dsn_error.value)),
            json.dumps(safe_error_payload(dsn_error.value), sort_keys=True),
        )
    )
    assert dsn_error.value.code == "staging_dsn_invalid"
    assert canary not in dsn_rendered


def test_password_file_builds_only_loopback_disposable_dsn(tmp_path: Path) -> None:
    protected = tmp_path / "password.dpapi"
    protected.write_text("00", encoding="ascii")
    credential = load_terminal_dsn(
        dsn_env="TERMINAL_DSN",
        password_file_env="TERMINAL_PASSWORD_FILE",
        database_prefix="costflow_staging",
        environment={
            "TERMINAL_DSN": "postgresql://costflow_business@127.0.0.1:51795/costflow_staging",
            "TERMINAL_PASSWORD_FILE": str(protected),
        },
        unprotect=lambda _ciphertext: "s@fe/password".encode("utf-16-le"),
        acl_checker=lambda _path: True,
    )
    assert credential.target.as_dict() == {
        "host": "127.0.0.1",
        "port": 51795,
        "database": "costflow_staging",
    }
    assert "s@fe/password" not in repr(credential)
    assert "%40" in credential.value() and "%2F" in credential.value()


@pytest.mark.parametrize("module", [authority, mutations, jobs, business])
def test_terminal_cli_boundaries_never_print_unexpected_exception_secret(
    module: object,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    canary = _canary()

    if module is authority:
        monkeypatch.setattr(
            authority, "load_scenario", lambda _path: (_ for _ in ()).throw(RuntimeError(canary))
        )
        code = authority.main(
            ["--scenario", str(tmp_path / "scenario.json"), "--output-dir", str(tmp_path / "out")]
        )
    elif module is mutations:
        scenario = tmp_path / "scenario.json"
        scenario.write_text('{"mutation_setup_driver":["python","driver.py"]}', encoding="utf-8")
        monkeypatch.setattr(
            mutations,
            "load_scenario",
            lambda _path: (_ for _ in ()).throw(RuntimeError(canary)),
        )
        code = mutations.main(["--scenario", str(scenario), "--output", str(tmp_path / "out.json")])
    elif module is jobs:

        async def fail_run(_scenario: Path, _output: Path) -> bool:
            raise RuntimeError(canary)

        monkeypatch.setattr(jobs, "_run", fail_run)
        code = jobs.main(
            ["--scenario", str(tmp_path / "scenario.json"), "--output", str(tmp_path / "out.json")]
        )
    else:
        monkeypatch.setattr(
            business,
            "_release_identity",
            lambda *_args: (_ for _ in ()).throw(RuntimeError(canary)),
        )
        code = business.main(
            [
                "--active-source-manifest",
                str(tmp_path / "active.json"),
                "--parent-amounts",
                str(tmp_path / "parents.json"),
                "--canonical-raw",
                str(tmp_path / "raw.json"),
                "--legacy-root",
                str(tmp_path),
                "--legacy-db",
                str(tmp_path / "legacy.db"),
                "--operation-inputs",
                str(tmp_path / "operations.json"),
                "--runtime-scope",
                str(tmp_path / "scope.json"),
                "--expected-commit",
                "0" * 40,
                "--expected-tree",
                "1" * 40,
                "--expected-source-archive-sha256",
                "2" * 64,
                "--project-master-revision",
                "1",
                "--cost-code-dict-revision",
                "1",
                "--scenario-out",
                str(tmp_path / "scenario-out.json"),
                "--legacy-out",
                str(tmp_path / "legacy-out.json"),
                "--cloud-out",
                str(tmp_path / "cloud-out.json"),
                "--gate-out",
                str(tmp_path / "gate-out.json"),
            ]
        )
    streams = capsys.readouterr()
    assert code == 2
    assert canary not in streams.out
    assert canary not in streams.err
    assert json.loads(streams.out)["error_code"] == "terminal_execution_failed"


def test_canary_absent_from_subprocess_stdout_stderr_traceback_junit_and_json(
    tmp_path: Path,
) -> None:
    canary = _canary()
    probe = tmp_path / "test_canary_probe.py"
    probe.write_text(
        """
import json
import os
import traceback
from pathlib import Path
from scripts.phase9_terminal_credentials import (
    TerminalCredentialError,
    load_dpapi_password,
    safe_error_payload,
)

def test_failure_is_stable():
    secret = os.environ['COSTFLOW_TERMINAL_CANARY_SECRET']
    path = Path(os.environ['COSTFLOW_TERMINAL_CANARY_FILE'])
    def decoder(_payload):
        raise RuntimeError(secret)
    try:
        load_dpapi_password(path, unprotect=decoder, acl_checker=lambda _path: True)
    except TerminalCredentialError as exc:
        rendered = traceback.format_exc()
        payload = safe_error_payload(exc)
        Path(os.environ['COSTFLOW_TERMINAL_CANARY_JSON']).write_text(
            json.dumps({'error': payload, 'traceback': rendered}), encoding='utf-8'
        )
        assert secret not in rendered
        assert secret not in json.dumps(payload)
        return
    raise AssertionError('failure expected')
""".lstrip(),
        encoding="utf-8",
    )
    protected = tmp_path / "password.dpapi"
    protected.write_text("00", encoding="ascii")
    output_json = tmp_path / "failure.json"
    junit = tmp_path / "junit.xml"
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        str(probe),
        f"--junitxml={junit}",
    ]
    assert_secret_free_command(command)
    assert canary not in " ".join(command)
    environment = dict(os.environ)
    environment.update(
        {
            CANARY_ENV: canary,
            "COSTFLOW_TERMINAL_CANARY_FILE": str(protected),
            "COSTFLOW_TERMINAL_CANARY_JSON": str(output_json),
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        }
    )
    completed = subprocess.run(
        command,
        cwd=Path(__file__).resolve().parents[1],
        env=environment,
        text=True,
        capture_output=True,
        check=False,
        timeout=60,
    )
    assert completed.returncode == 0
    surfaces = {
        "stdout": completed.stdout,
        "stderr": completed.stderr,
        "junit": junit.read_text(encoding="utf-8"),
        "json": output_json.read_text(encoding="utf-8"),
    }
    assert all(canary not in content for content in surfaces.values())


def test_subprocess_command_rejects_embedded_secret() -> None:
    with pytest.raises(TerminalCredentialError, match="subprocess_command_contains_secret"):
        assert_secret_free_command(
            ["python", "driver.py", "--dsn=postgresql://user:secret@localhost/db"]
        )
