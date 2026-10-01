"""Safety contracts for disposable cloud tooling; no real infrastructure writes."""

import json
import os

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


def test_changed_lock_rejected(tmp_path, monkeypatch):
    recorded = json.loads((cloud_dev.ROOT / "requirements/cloud-locks.json").read_text())
    for name in recorded["sha256"]:
        destination = tmp_path / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((cloud_dev.ROOT / name).read_bytes())
    (tmp_path / "requirements/cloud-locks.json").write_text(json.dumps(recorded))
    with (tmp_path / "requirements.txt").open("a") as output:
        output.write("\n# changed input\n")
    monkeypatch.setattr(cloud_dev, "ROOT", tmp_path)
    with pytest.raises(RuntimeError, match="Dependency input/lock drift"):
        cloud_dev.check_locks()
