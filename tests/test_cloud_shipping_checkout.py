"""Real Git checkout conversion of byte-bound inputs; no remote or native work."""

import hashlib
import json
import socket
import subprocess
from pathlib import Path

import pytest

from scripts import cloud_dev, cloud_release_assets, cloud_windows_acceptance

ROOT = Path(__file__).resolve().parents[1]
SHIPPING = ROOT / "scripts/qa/shipping-observation"
INPUTS = (
    *json.loads((ROOT / "requirements/cloud-locks.json").read_bytes())["sha256"],
    "requirements/cloud-locks.json",
    "scripts/cloud_windows_payload_qa_binding.json",
    "scripts/cloud_velopack_tool_lock.json",
    "scripts/cloud_shipping_admission.py",
    *(path.relative_to(ROOT).as_posix() for path in sorted(SHIPPING.glob("*.json"))),
    *(path.relative_to(ROOT).as_posix() for path in sorted(SHIPPING.glob("*.yml"))),
)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", lambda *args: pytest.fail("Real network forbidden"))


def checkout(tmp_path, autocrlf, eol):
    repository = tmp_path / "synthetic-repository"
    destination = tmp_path / "checkout"
    repository.mkdir()
    destination.mkdir()

    def git(*args):
        return subprocess.run(
            ["git", "-C", str(repository), *args], check=True, capture_output=True, text=True
        )

    git("-c", "init.defaultBranch=synthetic", "init", "--template=")
    for name in (".gitattributes", *INPUTS):
        path = repository / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((ROOT / name).read_bytes())
    git("-c", "core.autocrlf=false", "add", "--", ".gitattributes", *INPUTS)
    git("-c", f"core.autocrlf={autocrlf}", "-c", f"core.eol={eol}",
        "checkout-index", f"--prefix={destination.as_posix()}/", "--all")
    return destination


@pytest.mark.parametrize("autocrlf,eol", [("true", "crlf"), ("false", "crlf"), ("input", "lf")])
def test_checkout_preserves_every_shipping_input_blob(tmp_path, monkeypatch, autocrlf, eol):
    destination = checkout(tmp_path, autocrlf, eol)
    for name in INPUTS:
        original = (ROOT / name).read_bytes()
        checked_out = (destination / name).read_bytes()
        assert b"\r\n" not in original, name
        assert checked_out == original, name
        assert hashlib.sha256(checked_out).digest() == hashlib.sha256(original).digest(), name
    monkeypatch.setattr(cloud_dev, "ROOT", destination)
    cloud_dev.check_locks()
    cloud_windows_acceptance.payload_qa_binding(
        destination / "scripts/cloud_windows_payload_qa_binding.json",
        cloud_windows_acceptance.PAYLOAD_QA_BINDING_SHA256,
    )


def test_checked_out_binding_passes_dry_intake_and_crlf_drift_still_fails(
    tmp_path, monkeypatch, capsys
):
    destination = checkout(tmp_path, "true", "crlf")
    binding = destination / "scripts/cloud_windows_payload_qa_binding.json"
    monkeypatch.setattr(cloud_release_assets, "_source_check", lambda *args: {"clean": True})
    arguments = ["--payload-qa", "--manifest", str(binding), "--manifest-sha256",
                 cloud_windows_acceptance.PAYLOAD_QA_BINDING_SHA256,
                 "--source-commit", "a" * 40, "--source-tree", "b" * 40]
    assert cloud_release_assets.main(arguments) == 0
    assert json.loads(capsys.readouterr().out)["network_executed"] is False
    binding.write_bytes(binding.read_bytes().replace(b"\n", b"\r\n"))
    output = tmp_path / "must-not-exist"
    assert cloud_release_assets.main(arguments + ["--apply", "--output", str(output)]) == 2
    failure = json.loads(capsys.readouterr().err)
    assert failure == {
        "schema": "costflow.cloud_release_asset_failure.v1", "stage": "manifest-file",
        "kind": "hash", "asset_id": None, "http_status": None, "get_attempt": None,
        "response_close_request": "not-requested", "staging_cleanup": "not-created",
    }
    assert not output.exists()
