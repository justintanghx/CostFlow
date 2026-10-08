"""Composed real entry/driver/JSON/intake; synthetic Windows/PE/tool facts only."""

import ctypes
import hashlib
import io
import json
import shutil
import subprocess
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs7
from test_cloud_windows_owned_product import product_transport as product_transport
from test_cloud_windows_payload_functional import native as native_fact
from test_cloud_windows_payload_functional import native_flow_simulation as native_flow_simulation
from test_cloud_windows_payload_functional import owned_materials as owned_materials
from test_cloud_windows_payload_functional import synthetic_intake as synthetic_intake

from scripts import cloud_velopack_fixture as packer
from scripts import cloud_windows_acceptance as qa
from scripts import cloud_windows_historical_diagnostic as native
from scripts import cloud_windows_owned_product as owned


@pytest.fixture
def composed(owned_materials, native_flow_simulation, product_transport, tmp_path, monkeypatch):
    """Never replace intake, OwnedProductUIA, run_json, invoke, close or total result.

    Linux stand-ins supply Win32 handles, COM facts, PE provider facts and
    nonexecuting product lifetimes. Tiny synthetic tool bytes are transported
    through the actual lock/download/extraction/packing validators. Actual
    Python CLI/observer children provide the public JSON interface boundaries.
    """
    material, sim = owned_materials, native_flow_simulation
    monkeypatch.setattr(qa.time, "monotonic", lambda: sim.originals["monotonic"]() + sim.clock[0])

    def sleep(seconds):
        if sys._getframe(1).f_code.co_filename == qa.__file__:
            sim.clock[0] += seconds if case[0] in role_cases and phase[0] < 5 else 20
        else:
            sim.originals["sleep"](seconds)

    monkeypatch.setattr(qa.time, "sleep", sleep)
    for name in ("uia", "native_close", "invoke_functional_update"):
        monkeypatch.setattr(qa, name, sim.originals[name])
    monkeypatch.setattr(qa, "observe_functional_pe", sim.originals["pe"])
    monkeypatch.setattr(native, "run_json", sim.originals["run_json"])
    monkeypatch.setattr(native, "valid_probe_receipt", sim.originals["valid_probe_receipt"])
    monkeypatch.setattr(native, "gui_target_native_identity", sim.originals["gui_identity"])
    fake_watcher = qa.threading.Thread
    monkeypatch.setattr(qa.threading, "Thread", sim.originals["thread"])
    monkeypatch.setattr(
        qa,
        "threading",
        SimpleNamespace(
            Thread=fake_watcher, RLock=native.threading.RLock, Event=native.threading.Event
        ),
    )
    for name in (
        "loopback_server",
        "start_loopback",
        "loopback_selfcheck",
        "loopback_health",
        "stop_loopback",
        "window_kind",
    ):
        monkeypatch.setattr(native, name, sim.originals[name])
    monkeypatch.setattr(qa, "sys", SimpleNamespace(platform="win32", executable=sys.executable))
    monkeypatch.setattr(packer, "sys", SimpleNamespace(platform="win32"))
    for key, value in {
        "GITHUB_ACTIONS": "true",
        "RUNNER_OS": "Windows",
        "RUNNER_ENVIRONMENT": "github-hosted",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_REPOSITORY": "justintanghx/CostFlow",
        "RUNNER_TEMP": str(tmp_path),
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    for asset, path in zip(
        (598034903, 598034912), (sim.baseline_setup, sim.baseline_full), strict=True
    ):
        monkeypatch.setitem(
            packer.cloud_release_assets.KNOWN_ASSETS,
            asset,
            {"bytes": path.stat().st_size, "sha256": qa.digest(path)},
        )

    # Native crypto facts only, including the existing exact owner DER/SPKI
    # checks. No key generation, signatures, certificate store or native trust.
    der, spki = b"D" * 1396, b"S" * 550
    original_hash = hashlib.sha256

    def crypto_hash(raw=b""):
        if raw == der:
            return SimpleNamespace(
                hexdigest=lambda: "7b250c5ba84981a81d2077fb3a5392be0d6610903c3e7bf6557e34e426b3e19e"
            )
        if raw == spki:
            return SimpleNamespace(
                hexdigest=lambda: "0dfc38d9cae8e1648b1c3076c5204956a55f9dcf6a4575265fbf501903265c87"
            )
        return original_hash(raw)

    monkeypatch.setattr(hashlib, "sha256", crypto_hash)

    class PublicKey(rsa.RSAPublicKey):
        key_size = 4096

        def public_bytes(self, *_args):
            return spki

        def public_numbers(self):
            return SimpleNamespace(e=65537)

        def encrypt(self, *_args):
            raise AssertionError("no encryption")

        def verify(self, *_args):
            raise AssertionError("no verification outside provider")

        def recover_data_from_signature(self, *_args):
            raise AssertionError("no signature")

        def __copy__(self):
            return self

        def __deepcopy__(self, _memo):
            return self

        def __eq__(self, other):
            return self is other

    certificate = SimpleNamespace(
        fingerprint=lambda _: bytes.fromhex(qa.SIGNER),
        public_bytes=lambda _: der,
        public_key=lambda: PublicKey(),
    )
    monkeypatch.setattr(pkcs7, "load_der_pkcs7_certificates", lambda _: [certificate])

    def trust(path):
        raw = path.read_bytes()
        return native_fact(
            "0x800b0100" if raw.startswith(b"generated") or raw.startswith(b"MZ") else "0x800b010a"
        )

    monkeypatch.setattr(native.signatures, "_native_trust", trust)
    monkeypatch.setattr(native.signatures, "_cms_payload", lambda _: b"synthetic provider CMS fact")
    monkeypatch.setattr(
        native.signatures,
        "_cms_assessment",
        lambda _: {"cms_signature": True, "code_signing_eku": True, "signer_thumbprint": qa.SIGNER},
    )

    state = tmp_path / "cli-state.json"
    state.write_text(json.dumps({"case": "", "invokes": 0, "old": None}))
    tool = tmp_path / "winapp.exe"
    cli = (
        """
import json,sys,time
from pathlib import Path
p=Path(STATE);s=json.loads(p.read_text());a=sys.argv[1:]
if a==['--version']:print(FIRST+'\\n0.7.0');raise SystemExit(0)
assert a[0]=='ui' and a[-3]=='-w' and a[-1]=='--json'
hwnd=int(a[-2]);pid=hwnd-1000;verb=a[1]
user={'selector':'user-runtime','name':'用户名','type':'Edit','isPassword':False,
 'isEnabled':True,'isOffscreen':False,'width':80,'height':24}
button={'selector':'update-runtime','name':'立即更新','type':'Button','isInvokable':s['case']!='pattern',
 'isEnabled':True,'isOffscreen':False,'width':80,'height':24}
if s['case']=='cli-timeout':time.sleep(2)
if verb=='inspect':v={'windows':[{'hwnd':hwnd,'elements':[user]}]}
elif verb=='search':
 rows=[button,button] if s['case']=='ambiguous' else [button]
 v={'matchCount':len(rows),'hasMore':False,'matches':rows}
elif verb=='get-property':v={'elementId':a[2],'element':user if a[2]=='user-runtime' else button}
elif verb=='get-value':v={'elementId':a[2],'text':USERNAME}
elif verb=='invoke':
 assert a[3:5]==['--action','invoke']
 s['invokes']+=1;s['old']=pid
 v={'elementId':a[2],'hwnd':hwnd,'requestedAction':'invoke','performedAction':'invoke','pattern':'InvokePattern'}
else:raise AssertionError(verb)
p.write_text(json.dumps(s));print(json.dumps(v))
""".replace("STATE", repr(str(state)))
        .replace("USERNAME", repr(qa.USERNAME))
        .replace("FIRST", repr(owned.capability.WINAPP_FIRST_RUN))
    )
    # Escaped newline belongs to the child source, not its string literal.
    cli = cli.replace("CLI\n0.7.0", "CLI\\n0.7.0")
    tool.write_text("#!" + sys._base_executable + "\n" + cli)
    tool.chmod(0o700)

    # Actual pack wrapper and package validators, fed tiny locked stand-ins;
    # this proves interface composition, never execution of official vpk.
    lock_root = tmp_path / "tool-controls"
    (lock_root / "scripts").mkdir(parents=True)
    lock = json.loads((Path(packer.__file__).parent / "cloud_velopack_tool_lock.json").read_text())
    members = {name: b"generated " + name.encode() for name in lock["members"]}
    members["tools/net8.0/any/vpk.runtimeconfig.json"] = json.dumps(
        {
            "runtimeOptions": {
                "tfm": "net8.0",
                "framework": {"name": "Microsoft.NETCore.App", "version": "8.0.0"},
            }
        }
    ).encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, raw in members.items():
            archive.writestr(name, raw)
        archive.writestr(
            "vpk.nuspec",
            f'<package><metadata><id>vpk</id><version>1.2.0</version><repository commit="{owned.VELOPACK_SOURCE}"/></metadata></package>',
        )
        archive.writestr(
            "tools/net8.0/any/vpk.deps.json",
            json.dumps(
                {
                    "runtimeTarget": {"name": ".NETCoreApp,Version=v8.0"},
                    "libraries": {"vpk/1.2.0": {}},
                }
            ),
        )
    raw_tool = buf.getvalue()
    lock["package"].update(bytes=len(raw_tool), sha256=qa.payload_canonical_sha256([]))
    lock["package"]["sha256"] = hashlib.sha256(raw_tool).hexdigest()
    lock["members"] = {
        name: {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        for name, raw in members.items()
    }
    (lock_root / packer.LOCK_NAME).write_text(json.dumps(lock))
    monkeypatch.setattr(packer, "ROOT", lock_root)

    class Response(io.BytesIO):
        status = 200
        headers = {"Content-Length": str(len(raw_tool))}

        def geturl(self):
            return packer.TOOL_URL

    monkeypatch.setattr(
        packer.cloud_release_assets.HttpTransport, "open", lambda *_: Response(raw_tool)
    )
    dotnet = tmp_path / "dotnet.exe"
    pack_program = (
        """
import hashlib,json,struct,sys,zipfile
from pathlib import Path
a=sys.argv[1:]
if a==['--list-runtimes']:print('Microsoft.NETCore.App 8.0.1');raise SystemExit(0)
assert a[1]=='pack' and '--signParams' not in a
out=Path(a[a.index('--outputDir')+1]);payload=Path(a[a.index('--packDir')+1]);version=a[a.index('--packVersion')+1]
ns=('<package><metadata><id>CostFlow</id><version>'+version+'</version><os>win</os><rid>win-x64</rid><machineArchitecture>x64</machineArchitecture><mainExe>CostFlow.exe</mainExe></metadata></package>').encode()
files={str(p.relative_to(payload)).replace('\\\\','/'):p.read_bytes() for p in payload.rglob('*') if p.is_file()}
files.update({'Squirrel.exe':UPDATE,'CostFlow_ExecutionStub.exe':STUB,'sq.version':ns})
extensions={Path(p).suffix.removeprefix('.') for p in files}|{'nuspec','rels'}
types='<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'+''.join('<Default Extension="'+e+'" ContentType="'+('application/vnd.openxmlformats-package.relationships+xml' if e=='rels' else 'application/octet')+'"/>' for e in sorted(extensions))+'</Types>'
rels=b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Type="http://schemas.microsoft.com/packaging/2010/07/manifest" Target="/CostFlow.nuspec" Id="R1"/></Relationships>'
full=out/('CostFlow-'+version+'-full.nupkg')
with zipfile.ZipFile(full,'w') as z:
 for p,b in files.items():z.writestr('lib/app/'+p,b)
 z.writestr('CostFlow.nuspec',ns);z.writestr('[Content_Types].xml',types);z.writestr('_rels/.rels',rels)
with zipfile.ZipFile(out/'CostFlow-win-Portable.zip','w') as z:
 for p,b in files.items():
  if p not in {'Squirrel.exe','CostFlow_ExecutionStub.exe'}:z.writestr('current/'+p,b)
 z.writestr('Update.exe',UPDATE);z.writestr('CostFlow.exe',STUB);z.writestr('.portable',b'')
blob=full.read_bytes();marker=MARKER
(out/'CostFlow-win-Setup.exe').write_bytes(b'MZ'+b'x'*62+struct.pack('<qq',128,len(blob))+marker+b'\\0'*16+blob)
row={'FileName':full.name,'PackageId':'CostFlow','Version':version,'Type':'Full','Size':len(blob),'SHA1':hashlib.sha1(blob).hexdigest(),'SHA256':hashlib.sha256(blob).hexdigest()}
(out/'releases.win.json').write_text(json.dumps({'Assets':[row]}))
""".replace("UPDATE", repr(members["vendor/update.exe"]))
        .replace("STUB", repr(members["vendor/stub.exe"]))
        .replace("MARKER", repr(packer.signing.VELOPACK_BUNDLE_MARKER))
    )
    dotnet.write_text("#!" + sys._base_executable + "\n" + pack_program)
    dotnet.chmod(0o700)
    monkeypatch.setattr(
        owned.shutil, "which", lambda name, **_: str(dotnet if name == "dotnet.exe" else tool)
    )

    transition = sim.transition
    phase = [0]
    role_cases = {"hooks-overlap", "hook-bad-argv", "hook-bad-parent", "hook-bad-source", "hook-extra-owner",
                  "hook-timeout", "hook-nonzero", "restart-overlap", "overlap-bad-argv", "overlap-bad-parent",
                  "overlap-extra-owner", "overlap-timeout", "hook-splash", "hook-extra-splash",
                  "hook-late-read", "overlap-late-read", "progress-extra-root", "progress-root-swap"}
    hook_cases = {name for name in role_cases if name.startswith("hook")}

    def start_transition():
        invoked = json.loads(state.read_text())
        if transition or invoked["old"] is None or invoked["case"] == "no-effect":
            return
        old = sim.processes[invoked["old"]]
        install = old.path.parent.parent
        full = output / "pack/packages/CostFlow-2.4.7-rc.1-full.nupkg"
        with zipfile.ZipFile(full) as archive:
            sim.candidate_files.clear()
            sim.candidate_files.update(
                {
                    n.removeprefix("lib/app/"): archive.read(n)
                    for n in archive.namelist()
                    if n.startswith("lib/app/")
                }
            )
        package = install / "packages" / full.name
        package.parent.mkdir()
        shutil.copyfile(full, package)
        args = [
            str(install / "Update.exe"),
            "--verbose",
            "--log",
            str(tmp_path / "fake-profile/CostFlow/velopack.log"),
            "apply",
            "--package",
            str(package),
            "--waitPid",
            str(old.pid),
        ]
        updater = sim.Process(install / "Update.exe", old.pid, args)
        transition.update(old=old, updater=updater, install=install, applied=False)

    def read(_api, proc, *, include_image=True, exit_times=False):
        start_transition()
        if transition and transition["updater"].held and phase[0] == 0:
            transition["old"].exit()
            phase[0] = 1
            if case[0] in hook_cases:
                image = transition["install"] / "current/CostFlow.exe"
                if case[0] == "hook-bad-source":
                    image.write_bytes(sim.candidate_files["CostFlow.exe"])
                argv = [str(image), "--veloapp-obsolete", "9.9" if case[0] == "hook-bad-argv" else "2.4.6"]
                parent = transition["old"].pid if case[0] == "hook-bad-parent" else transition["updater"].pid
                transition["obsolete"] = sim.Process(image, parent, argv)
        if (case[0] == "hook-timeout" and proc is transition.get("obsolete") and proc.held
                and not transition.get("timeout_injected")):
            transition["timeout_injected"] = True
            sim.clock[0] += 16
        if include_image:
            return {"pid": proc.pid, "creation": proc.creation, "path": proc.path}
        return {
            "pid": proc.pid,
            "creation": proc.creation,
            "exit_code": proc.returncode or 0,
            "exited": proc.returncode is not None,
            **({"exit_filetime": proc.exit_filetime} if exit_times else {}),
        }

    monkeypatch.setattr(native, "read_owned_handle", read)

    def windows(_checks):
        start_transition()
        visible = {
            p.pid + 1000: p.pid
            for p in sim.processes.values()
            if p.returncode is None and p.path.name == "CostFlow.exe" and not any(str(a).startswith("--veloapp-") for a in p.args)
        }
        if case[0] in role_cases and phase[0] in {1, 2, 3, 4}:
            updater, install = transition["updater"], transition["install"]
            image = install / "current/CostFlow.exe"
            if phase[0] == 1:
                if case[0] in {"hook-extra-owner", "hook-splash", "hook-extra-splash"}:
                    visible[transition["obsolete"].pid+1000] = transition["obsolete"].pid
                    if case[0] == "hook-extra-splash":
                        visible[transition["obsolete"].pid+2000] = transition["obsolete"].pid
                if case[0] == "progress-extra-root":
                    visible[updater.pid+2000] = updater.pid
                phase[0] = 2
            elif phase[0] == 2:
                if "obsolete" in transition:
                    transition["obsolete"].exit(1 if case[0] == "hook-nonzero" else 0)
                for name, raw in sim.candidate_files.items():
                    path = install / "current" / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(raw)
                if case[0] in hook_cases:
                    transition["updated"] = sim.Process(image, updater.pid, [str(image), "--veloapp-updated", "2.4.7-rc.1"])
                phase[0] = 3
            elif phase[0] == 3:
                if "updated" in transition:
                    transition["updated"].exit()
                parent = transition["old"].pid if case[0] == "overlap-bad-parent" else updater.pid
                argv = [str(image)] + (["--unknown"] if case[0] == "overlap-bad-argv" else [])
                new = sim.Process(image, parent, argv)
                transition["new"] = new
                visible[new.pid+1000] = new.pid
                if case[0] == "overlap-extra-owner":
                    extra = sim.Process(image, updater.pid, argv)
                    visible[extra.pid+1000] = extra.pid
                phase[0] = 4
            else:
                if case[0] == "overlap-timeout":
                    sim.clock[0] += 6
                else:
                    updater.exit()
                    phase[0] = 5
                    return visible
            visible[updater.pid+(2000 if case[0] == "progress-root-swap" and phase[0] > 2 else 1000)] = updater.pid
            return visible
        if phase[0] == 1:
            updater = transition["updater"]
            if case[0] == "overlapping-grandchild":
                install = transition["install"]
                for name, raw in sim.candidate_files.items():
                    path = install / "current" / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(raw)
                helper = sim.Process(install / "current/CostFlow.exe", updater.pid)
                child = sim.Process(install / "current/CostFlow.exe", helper.pid)
                helper.exit()
                visible[child.pid + 1000] = child.pid
            if case[0] != "absent-progress":
                visible[updater.pid + 1000] = updater.pid
            phase[0] = 2
        elif phase[0] == 2:
            sim.mode[0] = "missing_restart" if case[0] == "missing-restart" else None
            sim.apply_if_ready()
            phase[0] = 3
            visible = {
                p.pid + 1000: p.pid
                for p in sim.processes.values()
                if p.returncode is None and p.path.name == "CostFlow.exe"
            }
        return visible

    monkeypatch.setattr(native, "visible_windows", windows)
    context = {
        "session_query_succeeded": True,
        "session_id": 1,
        "station_available": True,
        "station_is_winsta0": True,
        "thread_desktop_available": True,
        "thread_desktop_is_default": True,
    }
    monkeypatch.setattr(native, "default_desktop", lambda _: None)
    monkeypatch.setattr(native, "desktop_context", lambda: context)
    monkeypatch.setattr(native, "local_process_session", lambda _: 1)
    monkeypatch.setattr(native, "local_session_active", lambda _: True)
    monkeypatch.setattr(
        native,
        "security_process_names",
        lambda *_a, **_k: {n: [] for n in native.SECURITY_PROCESSES},
    )

    def hwnd_pid(hwnd, pointer):
        pid = (transition["obsolete"].pid if case[0] == "hook-extra-splash" and hwnd == transition["obsolete"].pid+2000
            else transition["updater"].pid if case[0] in {"progress-extra-root","progress-root-swap"} and hwnd == transition["updater"].pid+2000
            else hwnd - 1000)
        ctypes.cast(pointer, ctypes.POINTER(ctypes.c_ulong))[0] = pid + (case[0] == "wrong-pid")
        return 11

    def classname(_hwnd, out, _size):
        out.value = "TkTopLevel" if case[0] in {"hook-splash","hook-extra-splash"} and transition.get("obsolete") is not None and _hwnd in {
            transition["obsolete"].pid+1000,transition["obsolete"].pid+2000} else "QtSynthetic"
        return len(out.value)

    def title(_hwnd, out, _size):
        out.value = "CostFlow_X"
        return len(out.value)

    def post(hwnd, *_args):
        if case[0] == "forced-cleanup":
            return False
        sim.processes[hwnd - 1000].exit()
        return True

    api = SimpleNamespace(
        GetWindowThreadProcessId=hwnd_pid,
        GetClassNameW=classname,
        GetWindowTextW=title,
        IsWindow=lambda h: h - 1000 in sim.processes,
        IsWindowVisible=lambda h: sim.processes[h - 1000].returncode is None,
        GetAncestor=lambda h, _: h,
        GetWindow=lambda *_: 0,
        GetParent=lambda _: 0,
        IsWindowEnabled=lambda _: True,
        PostMessageW=post,
    )
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_kw: api, raising=False)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=api), raising=False)
    health = native.loopback_health
    def elapsed_health(*args, **kwargs):
        result = health(*args, **kwargs)
        # Actual local feed health remains; only the lower clock fact advances
        # after reads, to exercise the production guard's final budget check.
        if (case[0] == "hook-late-read" and phase[0] == 2 and transition.get("obsolete") is not None
                and transition["obsolete"].held or case[0] == "overlap-late-read" and phase[0] == 4):
            sim.clock[0] += 16 if case[0] == "hook-late-read" else 6
        return result
    monkeypatch.setattr(native, "loopback_health", elapsed_health)
    # The actual bounded local feed/selfcheck/server cleanup also remain active.
    original_environment = native.environment
    monkeypatch.setattr(
        native,
        "environment",
        lambda: {**original_environment(), "COSTFLOW_TEST_PRODUCT_LEGACY": "1"},
    )
    output = tmp_path / "composed-run"
    case = [""]

    def popen(args, **kwargs):
        path = Path(args[0])
        if path.name == "CostFlow.exe" or "Setup.exe" in path.name:
            if "Setup.exe" in path.name and path != sim.baseline_setup:
                with zipfile.ZipFile(
                    output / "pack/packages/CostFlow-2.4.7-rc.1-full.nupkg"
                ) as archive:
                    sim.candidate_files.clear()
                    sim.candidate_files.update(
                        {
                            n.removeprefix("lib/app/"): archive.read(n)
                            for n in archive.namelist()
                            if n.startswith("lib/app/")
                        }
                    )
            return sim.popen(args, **kwargs)
        if "--probe" in args:
            proof = {
                "controller_pid": 1,
                "parent_pid": 1,
                "child_pid": 2,
                "controller_created": 1,
                "parent_created": 1,
                "child_created": 2,
                "launcher_hops": 0,
                "images_verified": True,
                "arguments_verified": True,
            }
            receipt = {
                "schema": native.PROBE_SCHEMA,
                "passed": True,
                "ownership_process": proof,
                "pid": 2,
                "dpapi_default_protector": True,
                "settings_preserved": True,
                "cache_canonical_hash": "d" * 64,
                "sqlite_integrity": "ok",
            }
            args = [
                sys._base_executable,
                "-I",
                "-S",
                "-c",
                "import json;print(json.dumps(" + repr(receipt) + "))",
            ]
        return sim.originals["popen"](args, **kwargs)

    monkeypatch.setattr(qa.subprocess, "Popen", popen)

    # Capture raw-byte signer hash via the existing lower fact fixture.
    def run(chosen=""):
        case[0] = chosen
        state.write_text(json.dumps({"case": chosen, "invokes": 0, "old": None}))
        product_transport.change[0] = "unknown-text" if chosen == "unknown-dialog" else ""
        verified = material.freeze()
        source = verified["controls_source"]
        monkeypatch.setattr(qa.cloud_dev, "check_python", lambda: None)
        monkeypatch.setattr(qa.cloud_dev, "check_locks", lambda: None)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "acceptance",
                "--profile",
                "payload-247",
                "--payload-scope",
                "owned-product",
                "--freeze",
                str(material.path),
                "--freeze-sha256",
                qa.digest(material.path),
                "--source-commit",
                source["commit"],
                "--source-tree",
                source["tree"],
                "--apply",
                "--confirm",
                qa.PAYLOAD_QA_CONFIRM,
                "--signed-archive",
                str(material.archive),
                "--baseline-setup",
                str(sim.baseline_setup),
                "--baseline-full",
                str(sim.baseline_full),
                "--output",
                str(output),
                "--batch-started-utc",
                datetime.now(UTC).isoformat(),
            ],
        )

        status = qa.main()
        return (
            status,
            json.loads((output / "reports/summary.json").read_text()),
            json.loads(state.read_text()),
        )

    return SimpleNamespace(run=run, output=output, sim=sim, material=material)


@pytest.mark.parametrize(
    "case",
    [
        "",
        "absent-progress",
        "unknown-dialog",
        "missing-restart",
        "forced-cleanup",
        "wrong-pid",
        "ambiguous",
        "pattern",
        "no-effect",
        "overlapping-grandchild",
        "hooks-overlap", "hook-bad-argv", "hook-bad-parent", "hook-bad-source", "hook-extra-owner",
        "hook-timeout", "hook-nonzero", "restart-overlap", "overlap-bad-argv", "overlap-bad-parent",
        "overlap-extra-owner", "overlap-timeout",
        "hook-splash", "hook-extra-splash", "hook-late-read", "overlap-late-read", "progress-extra-root", "progress-root-swap",
    ],
)
def test_actual_cli_intake_driver_json_and_fourteen_stage_total(composed, case, capsys):
    exit_code, summary, cli = composed.run(case)
    assert len(summary["stages"]) == 14
    assert summary["schema"] == "costflow.windows_payload_functional_summary.v3"
    assert (summary["failure"]["failure_code"] is None) == summary["functional_passed"]
    if case in {"", "absent-progress", "hooks-overlap", "restart-overlap", "hook-splash"}:
        assert exit_code == 0 and summary["functional_passed"]
        assert set(summary["stages"].values()) == {"passed"}
        assert summary["updater_progress_ui_observed"] == (case != "absent-progress")
        assert cli["invokes"] == 1 and summary["diagnostic"]["forced_owned_stops"] == 0
        if case in {"hooks-overlap", "hook-splash"}:
            for role in ("obsolete", "updated"):
                assert composed.sim.transition[role].held and composed.sim.transition[role].returncode == 0
    else:
        assert exit_code == 1 and not summary["functional_passed"]
        assert "blocked" in summary["stages"].values() or summary["stages"]["cleanup"] == "failed"
        if case == "overlapping-grandchild":
            assert summary["stages"]["shipping_update_now"] == "passed"
            assert summary["stages"]["updater_progress"] != "passed"
            assert summary["stages"]["automatic_restart"] != "passed"
    assert not summary["formal_trust_acceptance_qualified"] and not summary["release_qualified"]
    raw = (composed.output / "reports/summary.json").read_bytes()
    assert not any(
        item in raw
        for item in (b"Installing Update", b"API body", str(composed.material.root).encode())
    )
    assert qa.check_safe_functional_summary(
        composed.output / "reports/summary.json",
        qa.digest(composed.output / "reports/summary.json"),
        summary["source"],
    )["safe_public_summary"]


@pytest.mark.parametrize(
    "change", ["sha", "source", "bytes", "missing-proof", "proof-drift", "arbitrary-path", "dirty"]
)
def test_trusted_controls_cannot_be_replaced_by_caller(owned_materials, change, tmp_path):
    m = owned_materials
    verified = m.freeze()
    path, sha, source = m.path, verified["sha256"], dict(verified["controls_source"])
    if change == "sha":
        sha = "0" * 64
    elif change == "source":
        source["commit"] = "0" * 40
    elif change == "bytes":
        m.trusted[0]["manifest_bytes"] += 1
    elif change == "missing-proof":
        m.proof_path.unlink()
    elif change == "proof-drift":
        m.proof_path.write_bytes(b"private API body")
    elif change == "arbitrary-path":
        path = tmp_path / "arbitrary.json"
        path.write_bytes(m.path.read_bytes())
    elif change == "dirty":
        m.path.write_bytes(m.path.read_bytes() + b"\n")
    with pytest.raises((RuntimeError, ValueError)):
        owned.read_input_binding(path, sha, source)


@pytest.mark.parametrize("change", ["", "inputs", "event", "actor", "sha", "missing"])
def test_production_controls_provider_reads_only_fixed_workflow_literals(
    tmp_path, monkeypatch, change
):
    root = tmp_path / "repo"
    (root / ".github/workflows").mkdir(parents=True)
    env = {
        "FROZEN_SOURCE_SHA": "a" * 40,
        "FROZEN_SOURCE_TREE": "b" * 40,
        "FROZEN_OWNED_BINDING_SHA256": "c" * 64,
        "FROZEN_OWNED_BINDING_BYTES": "123",
        "FROZEN_OWNED_UPDATER_PROOF_SHA256": "d" * 64,
    }
    if change == "inputs":
        env["FROZEN_OWNED_BINDING_SHA256"] = "${{ inputs.hash }}"
    if change == "missing":
        env.pop("FROZEN_OWNED_UPDATER_PROOF_SHA256")
    (root / owned.CONTROLS_WORKFLOW).write_text(
        yaml.safe_dump({"on": {"workflow_dispatch": {}}, "jobs": {"capability": {"env": env}}})
    )
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Synthetic",
            "-c",
            "user.email=synthetic@example.invalid",
            "commit",
            "-qm",
            "Synthetic workflow",
        ],
        check=True,
    )
    head = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    monkeypatch.setattr(qa.cloud_dev, "ROOT", root)
    ref = "refs/heads/cloud/windows-owned-product-acceptance-20261007"
    facts = {
        "GITHUB_ACTIONS": "true",
        "GITHUB_REPOSITORY": "justintanghx/CostFlow",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_ACTOR": "justintanghx",
        "GITHUB_TRIGGERING_ACTOR": "justintanghx",
        "GITHUB_REF": ref,
        "GITHUB_WORKFLOW_REF": "justintanghx/CostFlow/" + owned.CONTROLS_WORKFLOW + "@" + ref,
        "GITHUB_WORKFLOW_SHA": head,
        "GITHUB_SHA": head,
        "GITHUB_JOB": "capability",
    }
    if change == "event":
        facts["GITHUB_EVENT_NAME"] = "push"
    if change == "actor":
        facts["GITHUB_ACTOR"] = "unknown"
    if change == "sha":
        facts["GITHUB_SHA"] = "e" * 40
    for name, value in facts.items():
        monkeypatch.setenv(name, value)
    if change:
        with pytest.raises(RuntimeError):
            owned.trusted_controls(owned.time.monotonic() + 12)
    else:
        assert owned.trusted_controls(owned.time.monotonic() + 12) == {
            "source": {"commit": "a" * 40, "tree": "b" * 40},
            "manifest_sha256": "c" * 64,
            "manifest_bytes": 123,
            "updater_proof_sha256": "d" * 64,
        }


@pytest.mark.parametrize(
    "field,value",
    [
        ("control_type_id", 50000),
        ("window_pattern", False),
        ("window_pattern", None),
        ("is_modal", True),
        ("is_dialog", False),
    ],
)
def test_owned_summary_rejects_nonproducer_progress_shape(tmp_path, field, value):
    observation = {
        "window_identity_sha256": "a" * 64,
        "class_sha256": "b" * 64,
        "control_type_id": 50032,
        "window_pattern": True,
        "is_modal": None,
        "is_dialog": None,
    }
    observation[field] = value
    path = tmp_path / "summary.json"
    with pytest.raises(RuntimeError, match="progress projection"):
        qa.write_functional_summary(
            path,
            {"commit": "c" * 40, "tree": "d" * 40},
            {"owner_binding_sha256": "e" * 64},
            {"owner_binding": "passed"},
            [],
            scope="owned-product",
            updater_observations=[observation],
        )
    assert not path.exists()


def test_missing_production_controls_has_fixed_public_code(monkeypatch):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    with pytest.raises(owned.InputRefusal) as error:
        owned.read_input_binding(
            Path("/untrusted/arbitrary.json"), "a" * 64, {"commit": "b" * 40, "tree": "c" * 40}
        )
    assert error.value.code == "controls-required"


@pytest.mark.parametrize(
    "code", [[], {}, True, None, "private path SID API body", "controls-required"]
)
def test_input_failure_code_projects_only_exact_safe_strings(code):
    error = owned.InputRefusal(code)
    expected = (
        "controls-required"
        if type(code) is str and code == "controls-required"
        else "operation-failed"
    )
    assert owned.input_failure_code(error) == expected
    error.__dict__["code"] = code
    assert owned.input_failure_code(error) == expected


def test_unknown_refusal_subclass_never_evaluates_untrusted_property():
    class Unknown(owned.capability.Refusal):
        @property
        def code(self):
            raise AssertionError("private API property must never be evaluated")

    error = Unknown.__new__(Unknown)
    RuntimeError.__init__(error, "private path SID API body")
    assert owned.input_failure_code(error) == "operation-failed"


def test_failure_projection_never_calls_dict_subclass_get():
    class Unknown(dict):
        def get(self, *_args):
            raise AssertionError("private path SID API body must never be evaluated")

    error = owned.InputRefusal("controls-required")
    error.__dict__ = Unknown(code="controls-required")
    assert owned.input_failure_code(error) == "operation-failed"


@pytest.mark.parametrize('case', ['pass','missing-module','module-version','distribution-version','pip-failed','pip-timeout','final-budget','unknown'])
def test_owned_interpreter_actual_pip_child_gate(tmp_path, monkeypatch, case, capsys):
    """Import/version and actual bounded subprocess, never installs packages."""
    import importlib.metadata
    tool = tmp_path/'pip-python'
    tool.write_text('#!'+sys._base_executable+'\nimport sys,time\n'
        + ('time.sleep(2)\n' if case=='pip-timeout' else '')
        + 'print("PRIVATE path SID API body")\nraise SystemExit('+('1' if case=='pip-failed' else '0')+')\n')
    tool.chmod(0o700)
    monkeypatch.setattr(owned,'sys',SimpleNamespace(executable=str(tool)))
    if case=='missing-module':
        monkeypatch.setitem(sys.modules,'yaml',None)
    if case=='module-version':
        monkeypatch.setattr(yaml,'__version__','6.0.2')
    if case=='distribution-version':
        monkeypatch.setattr(importlib.metadata,'version',lambda _: '6.0.2')
    if case=='unknown':
        def private_error(_name):
            raise RuntimeError('PRIVATE path SID API body')
        monkeypatch.setattr(importlib.metadata,'version',private_error)
    if case=='final-budget':
        remaining=owned.capability.remaining
        calls=[]
        def end_check(deadline):
            calls.append(True)
            if len(calls)==2:
                raise owned.capability.Refusal('timed-out')
            return remaining(deadline)
        monkeypatch.setattr(owned.capability,'remaining',end_check)
    if case=='pass':
        owned.product_interpreter_preflight(timeout=1)
    else:
        with pytest.raises(owned.capability.Refusal) as caught:
            owned.product_interpreter_preflight(timeout=.1 if case=='pip-timeout' else 1)
        assert owned.input_failure_code(caught.value)==('runtime-required' if case=='missing-module' else
            'timed-out' if case in {'pip-timeout','final-budget'} else 'operation-failed' if case=='unknown' else 'runtime-rejected')
        assert not any(x in str(caught.value) for x in ('PRIVATE','SID',str(tmp_path)))
    capture = capsys.readouterr()
    assert capture.out == capture.err == ''
