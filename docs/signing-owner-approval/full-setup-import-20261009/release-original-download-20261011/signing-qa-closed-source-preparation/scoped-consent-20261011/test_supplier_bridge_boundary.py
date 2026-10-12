"""Actual inert supplier loader and emitted preparation boundary; no native/API work."""

import hashlib
import importlib.util
import os
import socket
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parent
SUPPLIER = ROOT / "candidate/scripts/qa/exact-run/input_delivery.py"
BRIDGE = ROOT / "candidate/scripts/qa/exact-run/exact_run_delivery.py"


def module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


@pytest.fixture(autouse=True)
def deny_effects(monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError("No external, process or native execution")
    monkeypatch.setattr(socket, "socket", denied)
    monkeypatch.setattr(socket, "create_connection", denied)
    monkeypatch.setattr(subprocess, "run", denied)
    monkeypatch.setattr(subprocess, "Popen", denied)


@pytest.fixture
def boundary(tmp_path):
    supplier = module(SUPPLIER, "inert_supplier")
    path = tmp_path / "bridge.py"
    original = BRIDGE.read_bytes()
    path.write_bytes(original)
    assert supplier.BRIDGE_BYTES == len(original) > 65536
    assert supplier.BRIDGE_SHA256 == hashlib.sha256(original).hexdigest()
    return supplier, path, original


def stop_at_controller(monkeypatch, supplier):
    actual = supplier.load_bridge
    loaded = []
    def inert(path):
        bridge = actual(path)
        loaded.append(bridge)
        def stop(root):
            raise RuntimeError("Offline controller boundary reached")
        bridge.load_modules = stop
        return bridge
    monkeypatch.setattr(supplier, "load_bridge", inert)
    return loaded


@pytest.mark.parametrize("mode", ["prepare", "verify"])
def test_actual_supplier_entry_accepts_exact_large_bridge_before_controller(boundary, monkeypatch, capsys, mode):
    supplier, path, original = boundary
    loaded = stop_at_controller(monkeypatch, supplier)
    assert supplier.main([mode, "--bridge", str(path), "--controller-root", str(path.parent), "--apply"]) == 2
    assert len(loaded) == 1
    assert "stage=controller" in capsys.readouterr().err
    assert path.read_bytes() == original


def test_actual_reader_is_bounded_to_independent_size_plus_one(boundary, monkeypatch):
    supplier, path, original = boundary
    opened = Path.open
    counts = []
    class Reader:
        def __init__(self, stream): self.stream = stream
        def __enter__(self): return self
        def __exit__(self, *args): self.stream.close()
        def fileno(self): return self.stream.fileno()
        def read(self, count):
            counts.append(count)
            assert count == supplier.BRIDGE_BYTES + 1
            return self.stream.read(count)
    def bounded(self, *args, **kwargs):
        stream = opened(self, *args, **kwargs)
        return Reader(stream) if self == path else stream
    monkeypatch.setattr(Path, "open", bounded)
    bridge = supplier.load_bridge(path)
    assert bridge.digest(original) == supplier.BRIDGE_SHA256
    assert counts == [supplier.BRIDGE_BYTES + 1]


@pytest.mark.parametrize("mutation", ["truncated", "extra", "wrong_hash"])
def test_supplier_entry_rejects_length_or_hash_before_controller(boundary, monkeypatch, capsys, mutation):
    supplier, path, original = boundary
    wrong = {"truncated": original[:-1], "extra": original + b" ", "wrong_hash": b" " + original[1:]}[mutation]
    path.write_bytes(wrong)
    loaded = stop_at_controller(monkeypatch, supplier)
    assert supplier.main(["prepare", "--bridge", str(path), "--controller-root", str(path.parent), "--apply"]) == 2
    assert loaded == [] and "stage=bridge" in capsys.readouterr().err


def test_symlink_substitution_rejected(boundary, tmp_path):
    supplier, path, original = boundary
    link = tmp_path / "substituted.py"
    link.symlink_to(path)
    with pytest.raises(ValueError): supplier.load_bridge(link)


def test_regular_file_substitution_before_open_rejected(boundary, monkeypatch, tmp_path):
    supplier, path, original = boundary
    replacement = tmp_path / "replacement.py"
    replacement.write_bytes(original)
    opened = Path.open
    def substitute(self, *args, **kwargs):
        if self == path: os.replace(replacement, path)
        return opened(self, *args, **kwargs)
    monkeypatch.setattr(Path, "open", substitute)
    with pytest.raises(ValueError): supplier.load_bridge(path)


def test_source_mutation_during_read_rejected(boundary, monkeypatch):
    supplier, path, original = boundary
    opened = Path.open
    class Reader:
        def __init__(self, stream): self.stream = stream
        def __enter__(self): return self
        def __exit__(self, *args): self.stream.close()
        def fileno(self): return self.stream.fileno()
        def read(self, count):
            raw = self.stream.read(count)
            with opened(path, "wb") as changed: changed.write(b" " + original[1:])
            return raw
    def mutate(self, *args, **kwargs):
        stream = opened(self, *args, **kwargs)
        return Reader(stream) if self == path else stream
    monkeypatch.setattr(Path, "open", mutate)
    with pytest.raises(ValueError): supplier.load_bridge(path)


def test_import_uses_verified_bytes_despite_postverification_substitution(boundary, monkeypatch):
    supplier, path, original = boundary
    create = supplier.importlib.util.module_from_spec
    poison = b"raise AssertionError('Unverified substituted code executed')\n"
    def substitute(spec):
        path.write_bytes(poison + b" " * (len(original) - len(poison)))
        return create(spec)
    monkeypatch.setattr(supplier.importlib.util, "module_from_spec", substitute)
    bridge = supplier.load_bridge(path)
    assert bridge.digest(original) == supplier.BRIDGE_SHA256
    assert not hasattr(bridge, "unverified_substituted_code")
    assert hashlib.sha256(path.read_bytes()).hexdigest() != supplier.BRIDGE_SHA256


def test_emitted_workflow_step_writes_exact_supplier_and_loadable_bridge(tmp_path, monkeypatch, capsys):
    workflow = yaml.safe_load((ROOT / "candidate/.github/workflows/cloud-signing-prepared.yml").read_text())
    job = workflow["jobs"]["completed_package_qa"]
    step = next(s for s in job["steps"] if s.get("name", "").startswith("Select prior grant"))
    assert job["if"] is False and job["permissions"] == {"actions": "read"}
    assert set(step) <= {"id", "name", "shell", "env", "run"}
    assert step["shell"] == "python"
    for key, value in {"RUNNER_TEMP": str(tmp_path), "RUNNER_OS": "Windows", "QA_PYTHON": "/inert/python",
                       "GITHUB_WORKSPACE": str(tmp_path), "ISSUER_PIN_JSON": "{}",
                       "ISSUER_PIN_SHA256": hashlib.sha256(b"{}").hexdigest()}.items():
        monkeypatch.setenv(key, value)
    commands = []
    def record(command, *, check):
        commands.append(command)
        assert check is True and command[0] == "/inert/python" and command[4] == "materialize"
    monkeypatch.setattr(subprocess, "run", record)  # records only; never spawns
    for part in job["steps"]:
        if part.get("name", "").startswith(("Stage fixed costflow-exact-run-bridge.py part ",
                                                 "Stage fixed costflow-qa-input-delivery.py part ")):
            exec(compile(part["run"], "<actual-emitted-fixed-chunk>", "exec"), {})
    exec(compile(step["run"], "<actual-emitted-closed-workflow-step>", "exec"), {})
    assert len(commands) == 1
    path = tmp_path / "costflow-exact-run-bridge.py"
    emitted_supplier = tmp_path / "costflow-qa-input-delivery.py"
    assert path.read_bytes() == BRIDGE.read_bytes()
    assert emitted_supplier.read_bytes() == SUPPLIER.read_bytes()
    supplier = module(emitted_supplier, "emitted_inert_supplier")
    loaded = stop_at_controller(monkeypatch, supplier)
    assert supplier.main(["verify", "--bridge", str(path), "--controller-root", str(tmp_path), "--apply"]) == 2
    assert len(loaded) == 1 and "stage=controller" in capsys.readouterr().err
