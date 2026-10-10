"""Inert outer installer/store objects; never Windows, certificate or UI calls."""

import copy
import hashlib
import json
import sys
import time
from collections import Counter
from types import SimpleNamespace

import pytest

from scripts import cloud_windows_acceptance as qa
from scripts import cloud_windows_outer_acceptance as outer
from tests import test_cloud_windows_payload_functional as native_fixtures

native_flow_simulation = native_fixtures.native_flow_simulation


class FakeStores(outer.MachinePublicStores):
    def __init__(self, records=None):
        self.records = copy.deepcopy(records or {"Root": Counter({"inert existing root": 1}), "TrustedPublisher": Counter()})
        if any(rows[outer.PUBLIC_ROOT_SHA256] for rows in self.records.values()):
            raise outer.OuterRejected("PREEXISTING_PUBLIC_CA")
        self.baseline = copy.deepcopy(self.records)
        self.handles = {name: name for name in outer.STORES}
        self.owned, self.freed, self.deleted, self.tokens = {}, [], [], {}
        self.started, self.closed, self.installs, self._cleanup_result = False, False, 0, None
        self.deadline, self.delete_failure, self.close_failure, self.replacement = time.monotonic() + 10, False, False, False
        self.api = SimpleNamespace(CertFreeCertificateContext=self.free, CertCloseStore=self.close_store,
                                   CertDeleteCertificateFromStore=self.delete)
        self.generation = 0

    def before_install(self):
        # Native host enumeration is a separate inert contract below.
        for name in outer.STORES:
            expected = self.baseline[name] + (Counter({outer.PUBLIC_ROOT_SHA256: 1}) if name in self.owned else Counter())
            outer.require(self.records[name] == expected, "PREINSTALL_STORE_DRIFT")

    def free(self, captured):
        self.freed.append(captured)
        return True

    def close_store(self, handle, _flags):
        return not self.close_failure

    def delete(self, captured):
        if self.delete_failure:
            return False
        store, generation = captured
        self.deleted.append(captured)
        if not self.replacement and self.tokens.get(store) == generation:
            self.records[store][outer.PUBLIC_ROOT_SHA256] -= 1
            self.records[store] += Counter()  # Remove zero rows like a real enumeration.
        return True

    def scan(self, name, *, retain=False):
        self.budget()
        count = self.records[name][outer.PUBLIC_ROOT_SHA256]
        held = [(name, self.tokens[name])] * count if retain and count else []
        return copy.deepcopy(self.records[name]), held

    def introduce(self, stores=outer.STORES):
        self.install_started()
        for name in stores:
            self.generation += 1
            self.tokens[name] = self.generation
            self.records[name][outer.PUBLIC_ROOT_SHA256] = 1


@pytest.mark.parametrize("change", [None, "partial", "foreign", "delete", "replacement", "duplicate", "close", "process_alive", "timeout"])
def test_only_new_held_public_contexts_are_removed_and_read_back(change):
    stores = FakeStores()
    baseline = copy.deepcopy(stores.records)
    stores.before_install()
    stores.introduce(("Root",) if change == "partial" else outer.STORES)
    if change not in {"partial", "duplicate"}:
        stores.after_install()
    if change == "foreign":
        stores.records["Root"]["inert unknown non-target root"] = 1
    elif change == "delete":
        stores.delete_failure = True
    elif change == "replacement":
        stores.replacement = True
    elif change == "duplicate":
        stores.records["Root"][outer.PUBLIC_ROOT_SHA256] = 2
    elif change == "close":
        stores.close_failure = True
    elif change == "timeout":
        stores.deadline = 0
    result = stores.cleanup(processes_closed=change != "process_alive")
    assert result["confirmed"] is (change in {None, "partial"})
    if change in {None, "partial"}:
        assert stores.records == baseline and result["baseline_preserved"] and result["introduced_absent"]
        assert result["deleted_contexts"] == (1 if change == "partial" else 2)
    if change == "foreign":
        assert stores.records["Root"]["inert unknown non-target root"] == 1
        assert result["baseline_preserved"] is False
    if change in {"process_alive", "timeout", "duplicate"}:
        assert not stores.deleted
    assert stores.closed and all(captured[0] in outer.STORES for captured in stores.deleted)


def test_repeated_teardown_preserves_the_first_result_without_another_delete():
    stores = FakeStores()
    stores.introduce()
    stores.after_install()
    first = stores.cleanup(processes_closed=True)
    deletions = list(stores.deleted)
    assert first["confirmed"] is True
    assert stores.cleanup(processes_closed=True) == first
    assert stores.deleted == deletions


def test_two_installs_refresh_contexts_and_preserve_existing_other_roots():
    stores = FakeStores()
    stores.before_install()
    stores.introduce()
    stores.after_install()
    initial = dict(stores.owned)
    stores.before_install()
    stores.introduce()  # Inert model of certutil replacing this run's own context.
    stores.after_install()
    assert stores.installs == 2 and stores.owned != initial
    assert stores.freed == list(initial.values())
    assert stores.cleanup(processes_closed=True)["confirmed"] is True
    assert not any(item in stores.deleted for item in initial.values())


def test_cleanup_never_refreshes_an_owned_context_to_a_later_replacement():
    stores = FakeStores()
    stores.introduce()
    stores.after_install()
    introduced = dict(stores.owned)
    stores.generation += 1
    stores.tokens["Root"] = stores.generation  # A foreign identical replacement, not this held object.
    result = stores.cleanup(processes_closed=True)
    assert result["confirmed"] is False and stores.records["Root"][outer.PUBLIC_ROOT_SHA256] == 1
    assert result["failure_code"] == "OWNED_CONTEXT_REPLACED" and not stores.deleted
    assert all(item in stores.freed for item in introduced.values())
    assert ("Root", stores.generation) not in stores.deleted


def test_preexisting_exact_ca_and_intermediate_store_drift_block():
    with pytest.raises(outer.OuterRejected, match="PREEXISTING_PUBLIC_CA"):
        FakeStores({"Root": Counter({outer.PUBLIC_ROOT_SHA256: 1}), "TrustedPublisher": Counter()})
    stores = FakeStores()
    stores.records["Root"]["unowned change"] = 1
    with pytest.raises(outer.OuterRejected, match="PREINSTALL_STORE_DRIFT"):
        stores.before_install()
    assert not stores.started and not stores.deleted


def test_committed_approval_blocks_before_host_inputs_store_or_output(tmp_path, monkeypatch):
    path = outer.ROOT / "scripts/cloud_windows_outer_approval.disabled.json"
    policy = json.loads(path.read_bytes())
    assert all(policy[key] is False for key in ("enabled", "installer_execution_allowed",
        "machine_public_trust_mutation_allowed", "owner_elevation_approved", "owner_interaction_approved",
        "signing_allowed", "production_allowed"))
    assert policy["code"] == {name: hashlib.sha256((outer.ROOT / name).read_bytes()).hexdigest() for name in outer.CODE}
    monkeypatch.setattr(outer.acquisition, "payload_qa_host", lambda *_: pytest.fail("No host/credential reads"))
    monkeypatch.setattr(outer, "MachinePublicStores", lambda *_: pytest.fail("No native store calls"))
    with pytest.raises(outer.OuterRejected, match="DISABLED"):
        outer.run_outer_functional(None, None, tmp_path / "uncreated", None, None, path, outer.gate._sha256(path), None, "")
    assert not (tmp_path / "uncreated").exists()


def test_existing_held_process_gui_cleanup_is_reused_for_outer_and_fresh_root_recovery(native_flow_simulation, monkeypatch):
    sim = native_flow_simulation
    stores = FakeStores()
    stores.after_install = lambda: setattr(stores, "installs", stores.installs + 1)
    monkeypatch.setattr(outer, "MachinePublicStores", FakeStores)
    monkeypatch.setattr(qa, "payload_pack_manifest", lambda *_: {"full_setup_signature_import_verified": True})
    original = qa.functional_native_flow
    monkeypatch.setattr(qa, "functional_native_flow", lambda *args, **kwargs:
                        original(*args, **kwargs, outer_trust=stores, recovery=True))
    version = sim.packed.get("version", "2.4.7-rc.1")
    target = sim.root / "pack/full-setup/signed" / f"CostFlow-Full-Setup-{version}.exe"
    target.parent.mkdir(parents=True)
    target.write_bytes(sim.setup.read_bytes())
    sim.packed.update(wrapper_import={"signature_import_verified": True},
        full_setup_import={"signed": outer.identity(target)})
    original_popen = qa.subprocess.Popen
    calls = []
    def popen(args, **kwargs):
        if args[0] == str(target):
            calls.append(list(args))
            install = next(item[5:] for item in args if item.startswith("/DIR="))
            translated = [str(sim.setup), "--silent", "--installto", install]
            process = original_popen(translated, **kwargs)
            process.path = target
            def poll():
                if process.returncode is None:
                    process.exit()
                return process.returncode
            process.poll = poll
            return process
        return original_popen(args, **kwargs)
    monkeypatch.setattr(qa.subprocess, "Popen", popen)
    sim.run()
    assert stores.installs == len(calls) == 2
    assert all(args[1:3] == ["/SILENT", "/NORESTART"] and not any("SUPPRESS" in arg for arg in args) for args in calls)
    assert sim.stages["candidate_first_install"] == sim.stages["ordinary_setup_upgrade"] == "passed"
    assert sim.stages["old_version_reinstall"] == sim.stages["cleanup"] == "passed"
    assert any("recovery" in str(process.path) for process in sim.processes.values())


def test_report_is_bounded_and_terminal_bytes_are_durable(tmp_path):
    path = tmp_path / "receipt.json"
    path.touch()
    outer.write_receipt(path, {"passed": False})
    assert json.loads(path.read_bytes()) == {"passed": False}
    with pytest.raises(outer.OuterRejected, match="REPORT_BOUNDARY"):
        outer.write_receipt(path, {"private": "x" * 65536})
    assert json.loads(path.read_bytes()) == {"passed": False}


@pytest.fixture
def child_images(tmp_path, monkeypatch):
    stores = FakeStores()
    stores.temp = tmp_path / "installer-temp"
    stores.temp.mkdir()
    stores.preexisting_temp = set()
    directory = stores.temp / "is-INERT.tmp"
    directory.mkdir()
    stores.system = tmp_path / "inert-windows/System32"
    stores.outer = tmp_path / "signed-outer.exe"
    profile = tmp_path / "inert-profile"
    monkeypatch.setenv("APPDATA", str(profile))
    paths = {"inno_runtime": directory / "inert-runtime.tmp", "powershell": stores.system / "WindowsPowerShell/v1.0/powershell.exe",
             "certutil": stores.system / "certutil.exe", "inner_setup": directory / "CostFlow-Setup.exe",
             "cmd": stores.system / "cmd.exe", "taskkill": stores.system / "taskkill.exe", "icacls": stores.system / "icacls.exe",
             "script": directory / "InstallCert.ps1", "ca": directory / "costflow_ca.cer"}
    for role, path in paths.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(("inert never executed " + role).encode())
    monkeypatch.setattr(outer, "PUBLIC_ROOT_SHA256", outer.identity(paths["ca"])["sha256"])
    stores.policy = {"runtime_images": {role: outer.identity(paths[role]) for role in outer.RUNTIME_IMAGES},
                     "code": {"velopack_poc/InstallCert.ps1": outer.identity(paths["script"])["sha256"]}}
    stores.packed = {"wrapper_import": {"setup": outer.identity(paths["inner_setup"])}}
    install = tmp_path / "owned-install"
    commands = {"inno_runtime": [str(paths["inno_runtime"])],
        "powershell": ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
            str(paths["script"]), str(paths["ca"]), str(profile / "CostFlow/install-cert.log")],
        "certutil": ["certutil.exe", "-addstore", "-f", "Root", str(paths["ca"])],
        "inner_setup": [str(paths["inner_setup"]), "--silent", "--installto", str(install)],
        "cmd": ["cmd.exe", "/c", "taskkill", "/IM", "CostFlow.exe", "/F", "/T", ">nul", "2>nul"],
        "taskkill": ["taskkill.exe", "/IM", "CostFlow.exe", "/F", "/T"],
        "icacls": ["icacls.exe", str(install), "/grant", "*S-1-5-32-545:(OI)(CI)M", "/T", "/C", "/Q"]}
    parents = {"inno_runtime": stores.outer, "powershell": paths["inno_runtime"],
               "certutil": paths["powershell"], "inner_setup": paths["inno_runtime"],
               "cmd": paths["inno_runtime"], "taskkill": paths["cmd"], "icacls": paths["cmd"]}
    return stores, paths, install, commands, parents


@pytest.mark.parametrize("role,change", [(role, change)
    for role in ("inno_runtime", "powershell", "certutil", "inner_setup", "cmd", "taskkill", "icacls")
    for change in (None, "bytes", "parent", "arguments", "preexisting_temp")
    if not (role in {"taskkill", "icacls"} and change == "preexisting_temp")])
def test_installer_descendants_have_finite_source_image_argument_and_temp_scope(child_images, role, change):
    stores, paths, install, commands, parents = child_images
    path, argv, parent = paths[role], list(commands[role]), parents[role]
    if change == "bytes":
        path.write_bytes(b"inert substituted image")
    elif change == "parent":
        parent = stores.system / "unowned-parent.exe"
    elif change == "arguments":
        if role == "inno_runtime":
            argv[0] = "another-program.exe"
        else:
            argv.append("unapproved")
    elif change == "preexisting_temp":
        stores.preexisting_temp = {paths["inno_runtime"].parent.name}
    if change:
        with pytest.raises(outer.OuterRejected):
            stores.child_proof(path, argv, parent, install)
    else:
        assert stores.child_proof(path, argv, parent, install) == outer.identity(path)


@pytest.mark.parametrize("scenario", ["clean", "registry", "app", "stub", "process_cap", "registry_denied"])
def test_preinstall_host_is_read_only_and_rejects_existing_apps_or_old_uninstallers(monkeypatch, scenario):
    import psutil

    calls, closed = [], []
    class Handle:
        def __enter__(self):
            return self
        def __exit__(self, *_):
            closed.append(True)
    def open_key(hive, path, reserved, access):
        calls.append((hive, path, reserved, access))
        assert path == outer.OLD_UNINSTALL_KEY and reserved == 0
        if scenario == "registry":
            return Handle()
        if scenario == "registry_denied":
            raise PermissionError("inert unreadable registry")
        raise FileNotFoundError("inert absent key")
    registry = SimpleNamespace(HKEY_CURRENT_USER=1, HKEY_LOCAL_MACHINE=2,
        KEY_WOW64_32KEY=0x200, KEY_WOW64_64KEY=0x100, KEY_READ=0x20019, OpenKey=open_key)
    monkeypatch.setitem(sys.modules, "winreg", registry)
    names = (["COSTFLOW.EXE"] if scenario == "app" else ["CostFlow_ExecutionStub.exe"]
             if scenario == "stub" else ["inert.exe"] * (513 if scenario == "process_cap" else 1))
    monkeypatch.setattr(psutil, "process_iter", lambda _fields: [SimpleNamespace(info={"name": name}) for name in names])
    if scenario == "clean":
        outer.preinstall_host()
        assert len(calls) == 4 and not closed
    else:
        with pytest.raises((outer.OuterRejected, PermissionError)):
            outer.preinstall_host()
        assert bool(closed) is (scenario == "registry")
        if scenario in {"app", "stub", "process_cap"}:
            assert not calls


@pytest.mark.parametrize("scenario", ["passed", "flow_failed", "process_cleanup_failed", "forced_closed", "store_cleanup_failed", "source_drift"])
def test_outer_entry_retains_negative_receipt_and_never_qualifies_uac(tmp_path, monkeypatch, scenario):
    root = tmp_path / "owned-root"
    (root / "reports").mkdir(parents=True)
    source = {"commit": "a" * 40, "tree": "b" * 40}
    context = {"binding": {"source": {**source, "release_version": "2.4.7-rc.1"}}}
    stores = FakeStores()
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setattr(outer, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(outer, "ctypes", SimpleNamespace(windll=SimpleNamespace(shell32=SimpleNamespace(IsUserAnAdmin=lambda: 1))))
    monkeypatch.setattr(outer, "approval", lambda *_: {"fixture_only": True})
    monkeypatch.setattr(outer.acquisition, "payload_qa_host", lambda *_: None)
    monkeypatch.setattr(outer.qa, "payload_pack_manifest", lambda *_: {"wrapper_signed": True, "full_setup_signature_import_verified": True})
    monkeypatch.setattr(outer, "MachinePublicStores", lambda *_: stores)
    checks = []
    def check_source(**pins):
        checks.append(pins)
        if scenario == "source_drift" and len(checks) == 2:
            raise RuntimeError("inert changed source")
    monkeypatch.setattr(outer.cloud_dev, "check_source", check_source)
    def flow(_context, _packed, _root, _source, _started, stages, _readings, **kwargs):
        receipt = json.loads((root / "reports/outer-installation.json").read_bytes())
        assert receipt["passed"] is False and receipt["trust_cleanup"]["confirmed"] is False
        assert kwargs["outer_trust"] is stores and kwargs["recovery"] is True
        stores.introduce()
        stores.after_install()
        stores.before_install()
        stores.introduce()
        stores.after_install()
        for name in stages:
            stages[name] = "passed"
        kwargs["diagnostic"]["owned_cleanup_completed"] = True
        if scenario == "store_cleanup_failed":
            stores.delete_failure = True
        if scenario == "process_cleanup_failed":
            stages["cleanup"] = "failed"
            kwargs["diagnostic"]["owned_cleanup_completed"] = False
            kwargs["diagnostic"]["cleanup_failures"] = 1
        if scenario == "forced_closed":
            stages["cleanup"] = "failed"
            kwargs["diagnostic"]["forced_owned_stops"] = 1
        if scenario == "flow_failed":
            stages["ordinary_setup_upgrade"] = "blocked"
            raise RuntimeError("private fixture text must not be retained")
    monkeypatch.setattr(outer.qa, "functional_native_flow", flow)
    result = outer.run_outer_functional(context, {}, root, source, time.monotonic(), None, "c" * 64, {}, outer.CONFIRMATION)
    assert result["passed"] is (scenario == "passed")
    assert result["consumer_uac_qualified"] is False and result["complete_installer_chain_qualified"] is False
    assert result["release_qualified"] is result["product_acceptance_qualified"] is result["production_changed"] is False
    assert result["recovery_kind"] == "original-2.4.6-reinstall-fresh-owned-root"
    assert "private fixture text" not in (root / "reports/outer-installation.json").read_text()
    if scenario == "process_cleanup_failed":
        assert not stores.deleted and result["trust_cleanup"]["confirmed"] is False
    if scenario == "forced_closed":
        assert stores.deleted and result["trust_cleanup"]["confirmed"] is True
        assert result["passed"] is False and result["stages"]["cleanup"] == "failed"
        assert result["owned_process_cleanup"]["forced_owned_stops"] == 1
