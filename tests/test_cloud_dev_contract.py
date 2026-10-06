"""Safety contracts for disposable cloud tooling; no real infrastructure writes."""

import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from scripts import cloud_dev


@pytest.fixture
def loopback(monkeypatch):
    for name in (
        "PGSERVICE",
        "PGSERVICEFILE",
        "PGHOSTADDR",
        "PGOPTIONS",
        "COSTFLOW_TEST_POSTGRES_SCHEMA",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(
        "COSTFLOW_TEST_POSTGRES_DSN",
        "postgresql://costflow_business@127.0.0.1:5432/costflow_shadow",
    )
    monkeypatch.setenv(
        "COSTFLOW_TEST_POSTGRES_ADMIN_DSN", "postgresql://postgres@127.0.0.1:5432/costflow_shadow"
    )


def test_disposable_roles_accepted(loopback):
    cloud_dev.check_test_database()


@pytest.mark.parametrize(
    "target",
    [
        "postgresql://costflow_business@production.invalid:5432/costflow_shadow",
        "postgresql://costflow_business@127.0.0.1:5432/production",
        "postgresql://postgres@127.0.0.1:5432/costflow_shadow",
        "postgresql://costflow_business@127.0.0.1:5432/costflow_shadow?hostaddr=1.2.3.4",
        "postgresql://costflow_business@127.0.0.1:6432/costflow_shadow",
        "",
    ],
)
def test_unsafe_database_routing_refused(loopback, monkeypatch, target):
    monkeypatch.delenv("COSTFLOW_TEST_POSTGRES_TARGET", raising=False)
    monkeypatch.setenv("COSTFLOW_TEST_POSTGRES_DSN", target)
    with pytest.raises(RuntimeError):
        cloud_dev.check_test_database()


@pytest.mark.parametrize(
    "name",
    ["PGSERVICE", "PGSERVICEFILE", "PGHOSTADDR", "PGOPTIONS", "COSTFLOW_TEST_POSTGRES_SCHEMA"],
)
def test_libpq_override_refused(loopback, monkeypatch, name):
    monkeypatch.setenv(name, "unexpected")
    with pytest.raises(RuntimeError):
        cloud_dev.check_test_database()


def test_evidence_does_not_overwrite(tmp_path):
    destination = tmp_path / "evidence"
    cloud_dev.fresh_output(str(destination))
    (destination / "keep.txt").write_text("preserve")
    with pytest.raises(FileExistsError):
        cloud_dev.fresh_output(str(destination))
    assert (destination / "keep.txt").read_text() == "preserve"


def test_evidence_must_be_outside_repo():
    with pytest.raises(RuntimeError):
        cloud_dev.fresh_output(str(cloud_dev.ROOT / "test-output"))


@pytest.mark.skipif(os.name != "nt", reason="Real Windows DPAPI required")
def test_real_cloud_windows_dpapi_roundtrip():
    from costflow.services.business_api_read_cache import DpapiPayloadProtector

    protector = DpapiPayloadProtector()
    value = b"synthetic cloud qualification; no credentials"
    ciphertext = protector.protect(value)
    assert ciphertext != value
    assert protector.unprotect(ciphertext) == value


def test_staging_target_refused(loopback, monkeypatch):
    monkeypatch.setenv("COSTFLOW_TEST_POSTGRES_TARGET", "staging")
    with pytest.raises(RuntimeError):
        cloud_dev.check_test_database()


def test_recorded_lock_inputs_match():
    cloud_dev.check_locks()


@pytest.mark.parametrize("command", ["locks", "doctor"])
def test_changed_lock_rejected(tmp_path, monkeypatch, command):
    recorded = json.loads((cloud_dev.ROOT / "requirements/cloud-locks.json").read_text())
    for name in recorded["sha256"]:
        destination = tmp_path / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((cloud_dev.ROOT / name).read_bytes())
    (tmp_path / "requirements/cloud-locks.json").write_text(json.dumps(recorded))
    with (tmp_path / "requirements.txt").open("a") as output:
        output.write("\n# changed input\n")
    monkeypatch.setattr(cloud_dev, "ROOT", tmp_path)
    monkeypatch.setattr(cloud_dev, "check_python", lambda: None)
    with pytest.raises(RuntimeError, match="Dependency input/lock drift"):
        if command == "doctor":
            monkeypatch.setattr(sys, "argv", ["cloud_dev.py", "doctor"])
            cloud_dev.main()
        else:
            cloud_dev.check_locks()


def test_doctor_rejects_wrong_python_before_reporting_identity(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["cloud_dev.py", "doctor"])
    monkeypatch.setattr(sys, "version_info", (3, 12, 14))
    monkeypatch.setattr(cloud_dev, "identity", lambda: pytest.fail("Wrong runtime reported success"))
    with pytest.raises(RuntimeError, match="Use Python 3.13.7"):
        cloud_dev.main()


@pytest.fixture
def locked_runtime(tmp_path, monkeypatch):
    (tmp_path / "requirements").mkdir()
    (tmp_path / "requirements/cloud-build.lock").write_text("pip==1.0 \\\n    --hash=sha256:synthetic\n")
    (tmp_path / "requirements/cloud-dev.lock").write_text(
        "numpy==2.3.3 \\\n    --hash=sha256:synthetic\n"
        "appscript==1.4.0 ; sys_platform == 'never' \\\n    --hash=sha256:synthetic\n"
    )
    versions = {"pip": "1.0", "numpy": "2.3.3"}

    def installed(name):
        if name not in versions:
            raise cloud_dev.importlib.metadata.PackageNotFoundError(name)
        return versions[name]

    monkeypatch.setattr(cloud_dev, "ROOT", tmp_path)
    monkeypatch.setattr(cloud_dev.importlib.metadata, "version", installed)
    monkeypatch.setattr(cloud_dev.subprocess, "run", lambda *_a, **_kw: SimpleNamespace(returncode=0))
    return versions


def test_runtime_honors_inactive_platform_dependency(locked_runtime):
    report = cloud_dev.check_runtime()
    assert report["active_locked_requirements"] == 2
    assert report["lock_mismatches"] == 0 and report["pip_check"] == "passed"


@pytest.mark.parametrize("replacement", [None, "2.3.4"])
def test_runtime_missing_or_changed_distribution_cannot_pass(locked_runtime, replacement):
    if replacement is None:
        locked_runtime.pop("numpy")
    else:
        locked_runtime["numpy"] = replacement
    with pytest.raises(RuntimeError, match="Locked runtime mismatch: 1 of 2 requirements"):
        cloud_dev.check_runtime()


def test_optional_host_sdk_stays_outside_application_runtime(locked_runtime):
    locked_runtime["tencentcloud-sdk-python-lighthouse"] = "3.0"
    with pytest.raises(RuntimeError, match="Optional Tencent SDK must remain outside"):
        cloud_dev.check_runtime()


@pytest.mark.parametrize("failure", ["conflict", "timeout"])
def test_runtime_consistency_failure_is_bounded_and_sanitized(locked_runtime, monkeypatch, failure):
    def invoke(args, **kwargs):
        assert args == [sys.executable, "-I", "-m", "pip", "--isolated", "--disable-pip-version-check", "check"]
        assert kwargs["timeout"] == 60 and kwargs["capture_output"] is True
        if failure == "timeout":
            raise subprocess.TimeoutExpired(args, 60, output=b"PRIVATE_DIAGNOSTIC_SENTINEL")
        return SimpleNamespace(returncode=1, stdout=b"PRIVATE_DIAGNOSTIC_SENTINEL")

    monkeypatch.setattr(cloud_dev.subprocess, "run", invoke)
    with pytest.raises(RuntimeError) as error:
        cloud_dev.check_runtime()
    assert str(error.value) == "Runtime dependency consistency check failed"
