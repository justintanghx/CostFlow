"""Inert outer installer/store objects; never Windows, certificate or UI calls."""

import copy
import hashlib
import json
import sys
import time
import zipfile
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

    def persisted(self, name):
        self.budget()
        return copy.deepcopy(self.records[name])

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


@pytest.mark.parametrize("change", [None, "root_bytes", "root_arguments", "root_parent", "root_birth", "source_bytes",
    "taskkill_success", "taskkill_access_denied", "taskkill_target_lost", "taskkill_still_running",
    "taskkill_hang", "taskkill_cleanup_failed", "ca_failure", "nested_failure",
    "ca_cleanup_failed", "nested_cleanup_failed"])
def test_source_defined_outer_runtime_root_stub_and_current_gui_tree(native_flow_simulation, monkeypatch, change):
    import psutil

    sim = native_flow_simulation
    stores = FakeStores()
    stores.after_install = lambda: setattr(stores, "installs", stores.installs + 1)
    monkeypatch.setattr(outer, "MachinePublicStores", FakeStores)
    original = qa.functional_native_flow
    monkeypatch.setattr(qa, "functional_native_flow", lambda *args, **kwargs:
                        original(*args, **kwargs, outer_trust=stores, recovery=True))
    version = "2.4.7-rc.1"
    target = sim.root / "pack/full-setup/signed" / f"CostFlow-Full-Setup-{version}.exe"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"inert outer FullSetup, never the inner Setup double")
    full = sim.root / "pack/packages" / f"CostFlow-{version}-full.nupkg"
    with zipfile.ZipFile(full) as package:
        blobs = {name.removeprefix("lib/app/"): package.read(name) for name in package.namelist()}
    stub_proof = {"bytes": len(blobs["CostFlow_ExecutionStub.exe"]),
                  "sha256": hashlib.sha256(blobs["CostFlow_ExecutionStub.exe"]).hexdigest()}
    sim.packed.update(version=version, wrapper_import={"signature_import_verified": True},
        readback={"fixture_files": [{"path": "CostFlow_ExecutionStub.exe", **stub_proof}],
                  "generated_stub_sha256": stub_proof["sha256"]},
        full_setup_import={"signed": outer.identity(target)})
    monkeypatch.setattr(qa, "payload_pack_manifest", lambda *_:
        {"full_setup_signature_import_verified": True, "assets": {"stub": stub_proof}})
    pe_calls, original_pe = [], qa.observe_functional_pe
    def observe_pe(path, proof, signer, **kwargs):
        pe_calls.append((path, proof, signer, kwargs))
        return original_pe(path, proof, signer, **kwargs)
    monkeypatch.setattr(qa, "observe_functional_pe", observe_pe)
    if change == "source_bytes":
        sim.packed["readback"]["fixture_files"][0]["sha256"] = "f" * 64
    stores.root, stores.outer, stores.packed = sim.root, target, sim.packed
    stores.temp = sim.root / "inert-temp"
    stores.temp.mkdir()
    stores.preexisting_temp = set()
    stores.system = sim.root / "inert-windows/System32"
    runtime_bytes = b"inert Inno runtime never executed"
    stores.policy = {"runtime_images": {"inno_runtime": {"bytes": len(runtime_bytes),
                      "sha256": hashlib.sha256(runtime_bytes).hexdigest()}}}
    termination_children = []
    install_children = []
    install_failure = change in {"ca_failure", "nested_failure", "ca_cleanup_failed", "nested_cleanup_failed"}
    if install_failure:
        for role, relative in (("powershell", "WindowsPowerShell/v1.0/powershell.exe"), ("certutil", "certutil.exe")):
            path = stores.system / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(("inert never executed " + role).encode())
            stores.policy["runtime_images"][role] = outer.identity(path)
    if change and change.startswith("taskkill_"):
        for role in ("cmd", "taskkill"):
            path = stores.system / f"{role}.exe"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(("inert never executed " + role).encode())
            stores.policy["runtime_images"][role] = outer.identity(path)
    controller = next(iter(sim.processes.values()))
    process_type = type(controller)
    original_popen = qa.subprocess.Popen
    calls, trees = [], []
    def popen(args, **kwargs):
        if args[0] == str(target):
            calls.append(list(args))
            assert args[1:3] == ["/VERYSILENT", "/NORESTART"]
            install = outer.Path(next(item[5:] for item in args if item.startswith("/DIR=")))
            process = process_type(target, controller.pid, args)
            sim.launches.append(process)
            temporary = stores.temp / f"is-INERT-{len(calls)}.tmp"
            temporary.mkdir()
            runtime_path = temporary / "inert-runtime.tmp"
            runtime_path.write_bytes(runtime_bytes)
            runtime = process_type(runtime_path, process.pid, [str(runtime_path)])
            if install_failure:
                # Source-bound inert CA/inner children, not Pascal or native execution.
                script, ca = temporary / "InstallCert.ps1", temporary / "costflow_ca.cer"
                script.write_bytes(b"inert never executed certificate script")
                ca.write_bytes(b"inert public fixture, no certificate or key operation")
                stores.policy["code"] = {"velopack_poc/InstallCert.ps1": outer.identity(script)["sha256"]}
                monkeypatch.setattr(outer, "PUBLIC_ROOT_SHA256", outer.identity(ca)["sha256"])
                stores.introduce(("Root",) if change.startswith("ca_") else outer.STORES)
                powershell = process_type(stores.system / "WindowsPowerShell/v1.0/powershell.exe", runtime.pid,
                    ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), str(ca),
                     str(outer.Path(outer.os.environ["APPDATA"]) / "CostFlow/install-cert.log")])
                certutil = process_type(stores.system / "certutil.exe", powershell.pid,
                    ["certutil.exe", "-addstore", "-f", "Root", str(ca)])
                install_children.extend((powershell, certutil))
                if change.startswith("nested_"):
                    nested = temporary / "CostFlow-Setup.exe"
                    nested.write_bytes(b"inert never executed signed nested Setup")
                    sim.packed["wrapper_import"]["setup"] = outer.identity(nested)
                    install_children.append(process_type(nested, runtime.pid,
                        [str(nested), "--silent", "--installto", str(install)]))
                    current = install / "current"
                    current.mkdir(parents=True)
                    (current / "partial-install.dat").write_bytes(b"inert partial install, never a successful inventory")
                def failed_poll():
                    if process.returncode is None and all(p.held for p in (runtime, *install_children)):
                        if not change.endswith("cleanup_failed"):
                            for child in install_children:
                                child.exit(1 if child is install_children[-1] else 0)
                            runtime.exit()
                            process.exit(5)  # Inert nonzero outcome; exact native exit still needs Windows.
                    return process.returncode
                process.poll = failed_poll
                return process
            current = install / "current"
            current.mkdir(parents=True, exist_ok=True)
            for name, raw in blobs.items():
                (current / name).write_bytes(raw)
            root_stub = install / "CostFlow.exe"
            root_stub.write_bytes(b"inert substituted root" if change == "root_bytes" else blobs["CostFlow_ExecutionStub.exe"])
            children = []
            if change and change.startswith("taskkill_"):
                # Actual QA bookkeeping, inert children; this is not Inno/WMI execution.
                cmd = process_type(stores.system / "cmd.exe", runtime.pid,
                    ["cmd.exe", "/c", "taskkill", "/IM", "CostFlow.exe", "/F", "/T", ">nul", "2>nul"])
                taskkill = process_type(stores.system / "taskkill.exe", cmd.pid,
                    ["taskkill.exe", "/IM", "CostFlow.exe", "/F", "/T"])
                children.extend((cmd, taskkill))
                termination_children.extend(children)
            stub = process_type(root_stub, process.pid if change == "root_parent" else runtime.pid,
                                [str(root_stub), "unapproved"] if change == "root_arguments" else [str(root_stub)])
            if change == "root_parent":
                # This parent is owned, but is neither the verified outer nor Inno runtime.
                wrong = process_type(sim.setup, runtime.pid, [str(sim.setup)])
                stub.parent = wrong.pid
            if change == "root_birth":
                stub.creation = runtime.creation - 1
            gui = process_type(current / "CostFlow.exe", stub.pid, [str(current / "CostFlow.exe")])
            trees.append((process, runtime, stub, gui))
            def poll():
                if process.returncode is None and all(p.held for p in (runtime, stub, gui, *children)):
                    for child in children:
                        if change not in {"taskkill_hang", "taskkill_cleanup_failed"}:
                            child.exit({"taskkill_access_denied": 5, "taskkill_target_lost": 128}.get(change, 0))
                    stub.exit()
                    runtime.exit()
                    process.exit(5 if change in {"taskkill_access_denied", "taskkill_target_lost", "taskkill_still_running"} else 0)
                return process.returncode
            process.poll = poll
            return process
        return original_popen(args, **kwargs)
    monkeypatch.setattr(qa.subprocess, "Popen", popen)
    if change == "taskkill_cleanup_failed" or install_failure and change.endswith("cleanup_failed"):
        from scripts import cloud_windows_historical_diagnostic as historical
        original_stop = historical.stop_owned_handle
        def stop_owned(binding, timeout):
            if binding["handle"] in termination_children or install_children and binding["handle"] is install_children[-1]:
                raise RuntimeError("inert termination cleanup failure")
            return original_stop(binding, timeout)
        monkeypatch.setattr(historical, "stop_owned_handle", stop_owned)
    # A process enumeration need not return parents before children.
    monkeypatch.setattr(psutil, "process_iter", lambda *_: list(reversed(list(sim.processes.values()))))
    from scripts import cloud_windows_historical_diagnostic as historical
    original_observer = historical.observe_windows
    def observe(*args, **kwargs):
        value = original_observer(*args, **kwargs)
        stubs = {tree[2].pid for tree in trees}
        value["windows"] = {key: row for key, row in value["windows"].items() if row["pid"] not in stubs}
        return value
    monkeypatch.setattr(historical, "observe_windows", observe)
    if change and change not in {"taskkill_success", "taskkill_hang", "taskkill_cleanup_failed"}:
        with pytest.raises((RuntimeError, AssertionError)):
            sim.run()
        assert sim.stages["candidate_first_install"] != "passed"
        assert sim.stages["profile_preserved"] == "not-executed"
        if install_failure:
            assert stores.installs == 0 and len(calls) == 1
            assert sim.stages["cleanup"] == "failed" and sim.diagnostic["owned_cleanup_completed"] is False
            assert all(child.held and child.pid in sim.handles for child in install_children)
            if change.startswith("ca_"):
                assert not any(child.path.name == "CostFlow-Setup.exe" for child in install_children)
                assert not (sim.root / "first/current").exists()
            else:
                assert (sim.root / "first/current/partial-install.dat").is_file()
            assert not (sim.root / "first/CostFlow.exe").exists()
            assert not any(child.path == sim.root / "first/current/CostFlow.exe" for child in sim.processes.values())
            assert not (outer.Path(outer.os.environ["APPDATA"]) / "CostFlow/inno_migrated.marker").exists()
            if change.endswith("cleanup_failed"):
                assert install_children[-1].returncode is None and sim.diagnostic["cleanup_failures"] > 0
            else:
                assert all(child.returncode is not None for child in install_children)
                assert install_children[-1].returncode == 1
            cleanup = stores.cleanup(processes_closed=sim.diagnostic["owned_cleanup_completed"])
            assert cleanup["confirmed"] is False and cleanup["failure_code"] == "PROCESS_CLEANUP_FIRST"
            assert not stores.deleted and stores.records["Root"][outer.PUBLIC_ROOT_SHA256] == 1
        if change.startswith("taskkill_"):
            assert sim.stages["cleanup"] == "failed" and sim.diagnostic["owned_cleanup_completed"] is False
        return
    sim.run()
    if change in {"taskkill_hang", "taskkill_cleanup_failed"}:
        assert sim.stages["cleanup"] == "failed"
        assert all(child.held and child.pid in sim.handles for child in termination_children)
        if change == "taskkill_hang":
            assert sim.diagnostic["forced_owned_stops"] == len(termination_children) > 0
            assert sim.diagnostic["owned_cleanup_completed"] is True
            assert all(child.returncode == 1 for child in termination_children)
        else:
            assert sim.diagnostic["owned_cleanup_completed"] is False and sim.diagnostic["cleanup_failures"] > 0
            assert any(child.returncode is None for child in termination_children)
        return
    assert stores.installs == len(calls) == 2
    assert all(not any("SUPPRESS" in arg for arg in args) for args in calls)
    assert all(p.held and p.returncode == 0 and p.pid in sim.handles for tree in trees for p in tree)
    checked_stub = [row for row in pe_calls if row[0] == sim.root / "candidate-template/CostFlow_ExecutionStub.exe"]
    assert len(checked_stub) == 1 and checked_stub[0][2] == qa.SIGNER
    assert checked_stub[0][3]["bind_owner_certificate"] is True and checked_stub[0][3]["unsigned_generated"] is False
    assert sim.stages["candidate_first_install"] == sim.stages["ordinary_setup_upgrade"] == "passed"
    assert sim.stages["old_version_reinstall"] == sim.stages["cleanup"] == "passed"
    assert sim.diagnostic["forced_owned_stops"] == sim.diagnostic["cleanup_failures"] == 0
    assert bool(termination_children) is (change == "taskkill_success")
    assert all(child.held and child.returncode == 0 and child.pid in sim.handles for child in termination_children)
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
    stores.root = tmp_path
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
             "script": directory / "InstallCert.ps1", "ca": directory / "costflow_ca.cer",
             "root_stub": tmp_path / "first/CostFlow.exe", "source_stub": tmp_path / "candidate-template/CostFlow_ExecutionStub.exe"}
    for role, path in paths.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(("inert never executed " + role).encode())
    paths["root_stub"].write_bytes(paths["source_stub"].read_bytes())
    monkeypatch.setattr(outer, "PUBLIC_ROOT_SHA256", outer.identity(paths["ca"])["sha256"])
    stores.policy = {"runtime_images": {role: outer.identity(paths[role]) for role in outer.RUNTIME_IMAGES},
                     "code": {"velopack_poc/InstallCert.ps1": outer.identity(paths["script"])["sha256"]}}
    stub = outer.identity(paths["source_stub"])
    stores.packed = {"wrapper_import": {"setup": outer.identity(paths["inner_setup"]), "signature_import_verified": True},
                     "readback": {"fixture_files": [{"path": "CostFlow_ExecutionStub.exe", **stub}],
                                  "generated_stub_sha256": stub["sha256"]}}
    install = tmp_path / "first"
    commands = {"inno_runtime": [str(paths["inno_runtime"])],
        "powershell": ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
            str(paths["script"]), str(paths["ca"]), str(profile / "CostFlow/install-cert.log")],
        "certutil": ["certutil.exe", "-addstore", "-f", "Root", str(paths["ca"])],
        "inner_setup": [str(paths["inner_setup"]), "--silent", "--installto", str(install)],
        "cmd": ["cmd.exe", "/c", "taskkill", "/IM", "CostFlow.exe", "/F", "/T", ">nul", "2>nul"],
        "taskkill": ["taskkill.exe", "/IM", "CostFlow.exe", "/F", "/T"],
        "icacls": ["icacls.exe", str(install), "/grant", "*S-1-5-32-545:(OI)(CI)M", "/T", "/C", "/Q"],
        "root_stub": [str(paths["root_stub"])]}
    parents = {"inno_runtime": stores.outer, "powershell": paths["inno_runtime"],
               "certutil": paths["powershell"], "inner_setup": paths["inno_runtime"],
               "cmd": paths["inno_runtime"], "taskkill": paths["cmd"], "icacls": paths["cmd"], "root_stub": paths["inno_runtime"]}
    return stores, paths, install, commands, parents


@pytest.mark.parametrize("role,change", [(role, change)
    for role in ("inno_runtime", "powershell", "certutil", "inner_setup", "cmd", "taskkill", "icacls", "root_stub")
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


@pytest.mark.parametrize("change", ["unsigned", "readback", "duplicate", "template", "scope", "other_root_exe"])
def test_root_stub_cannot_borrow_an_unsigned_or_unrelated_source(child_images, change):
    stores, paths, install, commands, parents = child_images
    path, argv, parent = paths["root_stub"], commands["root_stub"], parents["root_stub"]
    if change == "unsigned":
        stores.packed["wrapper_import"]["signature_import_verified"] = False
    elif change == "readback":
        stores.packed["readback"]["generated_stub_sha256"] = "f" * 64
    elif change == "duplicate":
        stores.packed["readback"]["fixture_files"] *= 2
    elif change == "template":
        paths["source_stub"].write_bytes(b"inert substituted template")
    else:
        install = stores.root / "unowned" if change == "scope" else install
        path = install / ("CostFlow.exe" if change == "scope" else "another-root.exe")
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(paths["source_stub"].read_bytes())
        argv = [str(path)]
    with pytest.raises(outer.OuterRejected):
        stores.child_proof(path, argv, parent, install)


@pytest.mark.parametrize("name,visible", [("inert-inno.tmp", False), ("inert-inno.tmp", True),
    ("unexpected-prompt.exe", True), ("consent.exe", True), ("smartscreen.exe", True)])
def test_verysilent_has_no_progress_window_and_preserves_prompt_and_security_guards(tmp_path, name, visible):
    from scripts import cloud_windows_historical_diagnostic as historical
    from tests.test_cloud_windows_window_guard import SOURCE, payload, snapshot

    baseline = historical.validate_window_observation(payload(snapshot(tmp_path, name=None)), SOURCE)
    current = historical.validate_window_observation(payload(snapshot(tmp_path, name=name, hwnd=True, visible=visible)), SOURCE)
    if visible:
        with pytest.raises(historical.InfrastructureFailure):
            qa.functional_window_policy(current, baseline, {}, tmp_path / "CostFlow.exe", {}, {})
    else:
        qa.functional_window_policy(current, baseline, {}, tmp_path / "CostFlow.exe", {}, {})


class CachedStores(FakeStores):
    """External imports update persistence only; actual scan configures AUTO_RESYNC."""
    scan = outer.MachinePublicStores.scan
    persisted = outer.MachinePublicStores.persisted

    def __init__(self):
        super().__init__()
        self.disk = copy.deepcopy(self.records)
        self.disk_tokens, self.autoresync, self.fresh, self.controls, self.opened, self.closed_fresh = {}, set(), {}, [], [], []
        self.resync_failure, self.persistence_failure, self.fresh_failure = False, False, False
        self.api.CertControlStore = self.control
        self.api.CertOpenStore = self.open_fresh

    def control(self, handle, flags, mode, parameter):
        assert flags == 0 and mode == (1 if isinstance(handle, tuple) else 4) and parameter is None
        self.controls.append((handle, flags, mode))
        self.autoresync.add(handle)
        return not self.resync_failure

    def open_fresh(self, provider, encoding, key, flags, name):
        assert (provider, encoding, key, flags) == (10, 0, None, 0x2c000) and name in outer.STORES
        if self.fresh_failure:
            return None
        handle = ("readonly", name, len(self.opened))
        self.opened.append(handle)
        self.fresh[handle] = copy.deepcopy(self.disk[name])
        return handle

    def close_store(self, handle, flags):
        if isinstance(handle, tuple):
            self.closed_fresh.append(handle)
        return super().close_store(handle, flags)

    def enumerate(self, handle, *, retain=False):
        assert handle in self.autoresync
        if isinstance(handle, tuple):
            assert retain is False  # Fresh readonly contexts never become deletion targets.
            return copy.deepcopy(self.disk[handle[1]]), []
        self.records[handle] = copy.deepcopy(self.disk[handle])
        self.tokens = dict(self.disk_tokens)
        return FakeStores.scan(self, handle, retain=retain)

    def external_import(self, stores=outer.STORES):
        self.install_started()
        for name in stores:
            self.generation += 1
            self.disk_tokens[name] = self.generation
            self.disk[name][outer.PUBLIC_ROOT_SHA256] = 1

    def delete(self, captured):
        result = super().delete(captured)
        name, generation = captured
        if result and not self.persistence_failure and self.disk_tokens.get(name) == generation:
            self.disk[name][outer.PUBLIC_ROOT_SHA256] -= 1
            self.disk[name] += Counter()
        return result


@pytest.mark.parametrize("scenario", ["complete", "partial", "replacement", "persistence_failure", "resync_failure", "fresh_failure"])
def test_external_imports_and_cleanup_use_resynced_and_independent_persisted_views(scenario):
    stores = CachedStores()
    baseline = copy.deepcopy(stores.disk)
    stores.external_import(("Root",) if scenario == "partial" else outer.STORES)
    assert stores.records == baseline  # The old cache would incorrectly report no imported CA.
    if scenario != "partial":
        stores.after_install()
    held = dict(stores.owned)
    if scenario == "replacement":
        stores.external_import(("Root",))  # Same DER, different persisted object after capture.
    elif scenario == "persistence_failure":
        stores.persistence_failure = True
    elif scenario == "resync_failure":
        stores.resync_failure = True
    elif scenario == "fresh_failure":
        stores.fresh_failure = True
    result = stores.cleanup(processes_closed=True)
    assert result["confirmed"] is (scenario in {"complete", "partial"})
    assert stores.closed and stores.controls
    assert stores.opened == stores.closed_fresh
    if scenario in {"complete", "partial"}:
        assert stores.disk == baseline and result["introduced_absent"] and result["baseline_preserved"]
        assert result["deleted_contexts"] == (1 if scenario == "partial" else 2)
    if scenario == "replacement":
        assert not stores.deleted and result["failure_code"] == "OWNED_CONTEXT_REPLACED"
        assert all(context in stores.freed for context in held.values())
    if scenario == "persistence_failure":
        assert result["introduced_absent"] is False and result["failure_code"] == "STORE_CLEANUP_READBACK"
        assert all(rows[outer.PUBLIC_ROOT_SHA256] == 1 for rows in stores.disk.values())


def test_persisted_preinstall_drift_is_seen_even_when_cached_baseline_is_unchanged(monkeypatch):
    stores = CachedStores()
    stores.disk["Root"]["inert foreign persisted certificate"] = 1
    assert stores.records == stores.baseline
    monkeypatch.setattr(outer, "preinstall_host", lambda: None)
    with pytest.raises(outer.OuterRejected, match="PREINSTALL_STORE_DRIFT"):
        outer.MachinePublicStores.before_install(stores)
    assert not stores.started and not stores.deleted


def test_actual_enumeration_starts_with_null_after_auto_resync_using_inert_api(monkeypatch):
    import ctypes

    stores = object.__new__(outer.MachinePublicStores)
    stores.handles, stores.closed, stores.deadline = {"Root": 123}, False, time.monotonic() + 5
    raw = b"inert public bytes, not a native certificate"
    buffer = ctypes.create_string_buffer(raw)
    context = stores.Context(1, ctypes.addressof(buffer), len(raw), None, None)
    pointer, last_error, calls, controlled, duplicated = ctypes.addressof(context), [0], [], [], []
    monkeypatch.setattr(outer, "PUBLIC_ROOT_SHA256", hashlib.sha256(raw).hexdigest())
    monkeypatch.setattr(ctypes, "set_last_error", lambda code: last_error.__setitem__(0, code), raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: last_error[0], raising=False)
    def control(handle, flags, mode, parameter):
        assert (handle, flags, mode, parameter) == (123, 0, 4, None)
        controlled.append(True)
        return True
    def enum(handle, previous):
        assert controlled and handle == 123
        calls.append(previous)
        if previous is None:
            return pointer
        assert previous == pointer
        last_error[0] = 0x80092004
        return None
    def property_absent(*_):
        last_error[0] = 0x80092004
        return False
    stores.api = SimpleNamespace(CertControlStore=control, CertEnumCertificatesInStore=enum,
        CertGetCertificateContextProperty=property_absent,
        CertDuplicateCertificateContext=lambda value: duplicated.append(value) or value,
        CertFreeCertificateContext=lambda *_: True)
    rows, held = stores.scan("Root", retain=True)
    assert rows == Counter({outer.PUBLIC_ROOT_SHA256: 1}) and held == [pointer]
    assert calls == [None, pointer] and duplicated == [pointer]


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
