from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import traceback
from pathlib import Path

import pytest

from scripts import phase9_authority_job_receipts as jobs
from scripts import phase9_authority_mutation_scenarios as mutations
from scripts import phase9_full_cloud_authority_terminal as authority
from scripts import phase9_semantic_parity_evidence as business
from scripts.phase7s_pytest_lanes import redact_postgres_userinfo
from scripts.phase9_terminal_credentials import (
    TerminalCredentialError,
    assert_secret_free_command,
    complete_red_evidence,
    enforce_red_evidence_completeness,
    load_dpapi_password,
    load_terminal_dsn,
    safe_error_payload,
    safe_exception_evidence,
    safe_subprocess_evidence,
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
            "_source_archive_binding",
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
                "--recognition-root",
                str(tmp_path),
                "--calculation-root",
                str(tmp_path),
                "--legacy-db",
                str(tmp_path / "legacy.db"),
                "--operation-inputs",
                str(tmp_path / "operations.json"),
                "--runtime-scope",
                str(tmp_path / "scope.json"),
                "--cloud-runtime-contract",
                str(tmp_path / "cloud-runtime.json"),
                "--expected-commit",
                "0" * 40,
                "--expected-tree",
                "1" * 40,
                "--source-archive",
                str(tmp_path / "source.zip"),
                "--canonical-snapshot",
                str(tmp_path / "snapshot.json"),
                "--migration-ledger",
                str(tmp_path / "migration.json"),
                "--fixture-manifest",
                str(tmp_path / "fixtures.json"),
                "--runtime-manifest",
                str(tmp_path / "runtime.json"),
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
        f"--rootdir={tmp_path}",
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


def test_quality_gate_evidence_redacts_postgres_userinfo() -> None:
    canary = _canary()
    rendered = redact_postgres_userinfo(
        f"dsn=postgresql://runtime:{canary}@127.0.0.1:5432/costflow_shadow"
    )

    assert rendered == "dsn=postgresql://[redacted]@127.0.0.1:5432/costflow_shadow"
    assert canary not in rendered


@pytest.mark.parametrize("quote", ("", "'", '"'))
def test_quality_gate_evidence_redacts_libpq_password(quote: str) -> None:
    canary = _canary()
    value = canary if not quote else canary + " with spaces"
    rendered = redact_postgres_userinfo(
        f"postgres_dsn = user=runtime password={quote}{value}{quote} "
        "dbname=costflow_shadow options='-c search_path=isolated'"
    )
    assert rendered == (
        "postgres_dsn = user=runtime password=[redacted] "
        "dbname=costflow_shadow options='-c search_path=isolated'"
    )
    assert canary not in rendered


@pytest.mark.parametrize(
    ("item_id", "message_kind"),
    (("early", "bearer"), ("middle", "postgres"), ("late", "cookie")),
)
def test_exception_evidence_redacts_runtime_early_middle_late_values(
    item_id: str,
    message_kind: str,
) -> None:
    env_name = f"COSTFLOW_TEST_RUNTIME_SECRET_{item_id.upper()}"
    secret = os.environ.get(env_name) or secrets.token_urlsafe(24)
    if message_kind == "bearer":
        message = f"Bearer {secret}"
    elif message_kind == "postgres":
        message = f"postgresql://runtime:{secret}@localhost/db"
    else:
        message = f"cookie={secret}"
    error = RuntimeError(message)
    error.code = f"{item_id}_failure"

    evidence = safe_exception_evidence(item_id, error)
    rendered = json.dumps(evidence, ensure_ascii=False, sort_keys=True)

    assert evidence["id"] == item_id
    assert evidence["stable_error_code"] == f"{item_id}_failure"
    assert evidence["error_type"] == "RuntimeError"
    assert evidence["message_redacted"] is True
    assert secret not in rendered


def test_exception_evidence_preserves_structured_diagnostic_without_secret() -> None:
    secret = secrets.token_urlsafe(24)
    error = RuntimeError("diagnostic sentinel")
    error.code = "diagnostic_failure"
    error.diagnostic = {
        "item": "view:cost_summary",
        "field": "snapshot_version",
        "expected": "revision-expected",
        "actual": f"Bearer {secret}",
        "provenance": "direct_postgres_vs_api_envelope",
        "blocked_by": [],
    }

    evidence = safe_exception_evidence("view:cost_summary", error)
    rendered = json.dumps(evidence, ensure_ascii=False, sort_keys=True)

    assert evidence["diagnostic"]["item"] == "view:cost_summary"
    assert evidence["diagnostic"]["field"] == "snapshot_version"
    assert evidence["diagnostic"]["actual"] == "[REDACTED]"
    assert secret not in rendered


def test_complete_red_evidence_mechanically_enforces_required_fields() -> None:
    error = RuntimeError("safe original failure")

    evidence = complete_red_evidence(
        "job:example",
        error,
        field="receipt",
        expected={"status": "succeeded"},
        actual={"status": "failed"},
        provenance={"producer": "unit-test"},
        first_failure_code_location="tests:test_complete_red_evidence",
    )

    assert evidence["classification"] == "EVIDENCE_METHOD_RED"
    assert evidence["diagnostic_completeness"] == {
        "complete": True,
        "missing": [],
    }
    assert evidence["diagnostic"]["item"] == "job:example"
    assert evidence["child_outcome"]["returncode"] is None
    assert evidence["child_outcome"]["stdout"]["bytes"] == 0
    assert evidence["child_outcome"]["stderr"]["bytes"] == 0

    incomplete = enforce_red_evidence_completeness({"classification": "BLOCKING_BUSINESS"})
    assert incomplete["classification"] == "EVIDENCE_METHOD_RED"
    assert incomplete["diagnostic_completeness"]["complete"] is False
    assert "diagnostic" in incomplete["diagnostic_completeness"]["missing"]

    generic = complete_red_evidence(
        "job:generic",
        RuntimeError("generic failure"),
        field="receipt",
        expected={"status": "succeeded"},
        provenance={"producer": "unit-test"},
    )
    assert generic["diagnostic"]["actual"] is None
    assert generic["first_failure_code_location"] == ""
    assert generic["diagnostic_completeness"]["complete"] is False
    assert "diagnostic.actual" in generic["diagnostic_completeness"]["missing"]
    assert "first_failure_code_location" in generic["diagnostic_completeness"]["missing"]

    unknown_location = {
        **evidence,
        "first_failure_code_location": "unknown",
    }
    rejected_unknown = enforce_red_evidence_completeness(unknown_location)
    assert rejected_unknown["diagnostic_completeness"]["complete"] is False
    assert "first_failure_code_location" in rejected_unknown["diagnostic_completeness"]["missing"]

    try:
        raise RuntimeError("traceback location sentinel")
    except RuntimeError as raised:
        traceback_evidence = complete_red_evidence(
            "job:traceback",
            raised,
            field="receipt",
            expected={"status": "succeeded"},
            actual={"status": "failed"},
            provenance={"producer": "unit-test"},
            first_failure_code_location="tests:incorrect_fallback",
        )
    assert traceback_evidence["first_failure_code_location"] != ("tests:incorrect_fallback")
    assert traceback_evidence["first_failure_code_location"].endswith(
        ":test_complete_red_evidence_mechanically_enforces_required_fields"
    )


def test_subprocess_evidence_preserves_child_shape_and_redacts_all_streams() -> None:
    secret = secrets.token_urlsafe(24)
    outcome = safe_subprocess_evidence(
        "real-runner",
        stage="child_execution",
        returncode=17,
        stdout=f"completed Bearer {secret}",
        stderr=f"password={secret}",
        error=RuntimeError(f"postgresql://runner:{secret}@localhost/db"),
    )
    rendered = json.dumps(outcome, ensure_ascii=False, sort_keys=True)

    assert outcome["id"] == "real-runner"
    assert outcome["stage"] == "child_execution"
    assert outcome["returncode"] == 17
    assert outcome["stdout"]["bytes"] > 0
    assert outcome["stderr"]["bytes"] > 0
    assert outcome["exception"]["error_type"] == "RuntimeError"
    assert secret not in rendered
