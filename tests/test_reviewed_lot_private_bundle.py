"""Private server bundle content consistency, not user authorization."""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from business_api import config


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    document = tmp_path / "fixture.pdf"
    document.write_bytes(b"%PDF-1.4 synthetic configuration fixture only")
    doc_sha = hashlib.sha256(document.read_bytes()).hexdigest()
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({
        "schema": "costflow.reviewed-drive-lots.v1",
        "document": {"provider": "Drive", "file_id": "fixture", "sha256": doc_sha, "currency": "USD"},
        "source_hash": "a" * 64, "schema_digest": "b" * 64,
        "items": [{}, {}], "total_minor": 3,
    }), encoding="utf8")
    manifest = tmp_path / "manifest.json"
    data = {"schema": "costflow.reviewed-lot-private-bundle.v1",
            "registry": {"basename": registry.name, "sha256": hashlib.sha256(registry.read_bytes()).hexdigest()},
            "document": {"basename": document.name, "sha256": doc_sha}}
    manifest.write_text(json.dumps(data), encoding="utf8")
    monkeypatch.setattr(config, "_reviewed_lot_bundle_path", lambda: manifest)
    return manifest, data


def test_bundle_and_absence(bundle):
    path, _ = bundle
    assert config.Settings().reviewed_lot_registry() is not None
    path.unlink()
    assert config.Settings().reviewed_lot_registry() is None


def test_env_conflict_and_original_env(bundle):
    path, data = bundle
    settings = config.Settings(
        reviewed_lot_registry_path=str(path.parent / "registry.json"),
        reviewed_lot_registry_sha256=data["registry"]["sha256"],
        reviewed_lot_document_path=str(path.parent / "fixture.pdf"),
        reviewed_lot_document_sha256=data["document"]["sha256"],
    )
    with pytest.raises(ValueError, match="deployment_bundle_conflict"):
        settings.reviewed_lot_registry()
    path.unlink()
    assert settings.reviewed_lot_registry() is not None


@pytest.mark.parametrize("change", ["escape", "missing", "document_hash", "registry_hash", "approved", "duplicate"])
def test_invalid_bundle_rejected(bundle, change):
    path, data = bundle
    if change == "escape":
        data["registry"]["basename"] = "../registry.json"
    elif change == "missing":
        data["registry"]["basename"] = "absent.json"
    elif change == "document_hash":
        data["document"]["sha256"] = "0" * 64
    elif change == "registry_hash":
        data["registry"]["sha256"] = "0" * 64
    elif change == "approved":
        data["approved"] = True
    path.write_text(json.dumps(data) if change != "duplicate" else '{"schema":"x","schema":"y"}', encoding="utf8")
    with pytest.raises(ValueError):
        config.Settings().reviewed_lot_registry()


def test_default_import_in_new_process(bundle):
    path, _ = bundle
    source = Path(config.__file__).resolve().parents[1]
    # Only the private fixed-path resolver is redirected to synthetic fixture data.
    # Product modules are imported directly from this repository, not overlaid.
    code = r"""
import importlib.util, importlib, socket, sys
from pathlib import Path
class NoNetwork(socket.socket):
    def connect(self, *args, **kwargs): raise AssertionError('network forbidden')
    def connect_ex(self, *args, **kwargs): raise AssertionError('network forbidden')
socket.socket = NoNetwork
spec = importlib.util.spec_from_file_location('business_api.config', sys.argv[1])
c = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = c
spec.loader.exec_module(c)
c._reviewed_lot_bundle_path = lambda: Path(sys.argv[2])
m = importlib.import_module('business_api.app')
r = m.app.state.repository._reviewed_contract_lots
assert r is not None
assert m.app.state.secure_import_service._repository is m.app.state.repository
try:
    m.create_app(m.app.state.settings, reviewed_contract_lots=r)
except ValueError as error:
    assert str(error) == 'reviewed_lot_deployment_keyword_conflict'
else:
    raise AssertionError('keyword conflict accepted')
print('default_entry_verified')
"""
    env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP", "USERPROFILE"}}
    env.update(PYTHONPATH=str(source), PYTHONDONTWRITEBYTECODE="1")
    result = subprocess.run([sys.executable, "-B", "-c", code, str(source / "business_api/config.py"), str(path)],
                            cwd=path.parent, env=env, capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip() == "default_entry_verified"
