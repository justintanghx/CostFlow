"""Owner installer transport is injected; tests never access GitHub or secrets."""

import base64
import copy
import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts import cloud_fixed_signing_controller as controller
from scripts import install_fixed_signing_entry as installer

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("mode,method,suffix,body", [
    ("RebindRead", "POST", "/git/blobs", {"encoding": "base64", "content": "YQ=="}),
    ("RebindTag", "PATCH", "/git/refs/heads/main", {"sha": "1" * 40, "force": False}),
    ("RebindTag", "POST", "/git/refs", {"ref": "refs/tags/costflow-signing-fixed-v4", "sha": "1" * 40}),
    ("RebindTag", "POST", "/git/refs", {"ref": "refs/heads/new", "sha": "1" * 40}),
    ("RebindTag", "POST", "/git/refs", {"ref": "refs/tags/costflow-signing-fixed-v5", "sha": "invalid"}),
    ("RebindVariables", "POST", "/actions/variables", {"name": installer.VARIABLES[0], "value": "1" * 40}),
    ("RebindVariables", "PATCH", "/actions/variables/" + installer.VARIABLES[0], {"name": "renamed", "value": "1" * 40}),
    ("RebindVariables", "PATCH", "/actions/variables/" + installer.VARIABLES[0], {"name": installer.VARIABLES[0], "value": "1", "extra": True}),
    ("RebindVariables", "PATCH", "/actions/variables/OTHER", {"name": "OTHER", "value": "1"}),
    ("RebindVariables", "GET", "/actions/secrets/ANY_SECRET", None),
    ("RebindTag", "POST", "/actions/workflows/cloud-signing-fixed.yml/dispatches", {"ref": "costflow-signing-fixed-v5"}),
])
def test_v5_owner_transport_rejects_writes_outside_explicit_mode_before_process_start(monkeypatch, mode, method, suffix, body):
    def forbidden(*_args, **_kwargs):
        pytest.fail("forbidden owner request reached gh")
    monkeypatch.setattr(installer.subprocess, "run", forbidden)
    with pytest.raises(installer.GhError):
        installer.Gh(mode).call(method, suffix, body)


def git(repo, *args, **kwargs):
    return subprocess.run(["git", "-c", "commit.gpgsign=false", "-C", str(repo), *args],
                          capture_output=True, check=True, timeout=30, **kwargs).stdout.decode().strip()


@pytest.fixture
def package(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "-q")
    for name in (*installer.carrier.FILES, *installer.carrier.DOCUMENTS.values(),
                 "scripts/fixed_signing_installation/cloud-signing-fixed.enabled.yml"):
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((ROOT / name).read_bytes())
    git(source, "add", "--all")
    git(source, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
    output = tmp_path / "package"
    installer.package(source, git(source, "rev-parse", "HEAD"), git(source, "rev-parse", "HEAD^{tree}"), output)
    digest = installer.sha256((output / "candidate-manifest.json").read_bytes())
    return output, digest


class Api:
    def __init__(self):
        self.calls = []
        self.parent = "1" * 40
        self.files = {"README.md": b"preserve this unrelated code\n",
                      ".gitattributes": b"/unrelated text eol=lf\n",
                      ".github/workflows/old.yml": b"name: old\n'on':\n  workflow_dispatch:\njobs:\n  old:\n    if: false\n"}
        self.blobs = {installer.object_id("blob", raw): raw for raw in self.files.values()}
        self.entries = {p: {"sha": installer.object_id("blob", raw), "mode": "100644"} for p, raw in self.files.items()}
        self.tree = installer.tree_id(self.entries)
        self.variables = dict.fromkeys(installer.VARIABLES)
        self.tag = None
        self.secret_names = sorted(installer.SECRETS)
        self.workflows = [{"id": 100, "path": ".github/workflows/old.yml", "state": "active"}]
        self.after_write = None

    def call(self, method, suffix, body=None, missing=False):
        self.calls.append((method, suffix, copy.deepcopy(body)))
        if method == "GET":
            if suffix == "":
                return {"full_name": installer.REPO, "private": True, "owner": {"login": "justintanghx"}, "default_branch": "main", "id": 999}
            if suffix == "/git/ref/heads/main":
                return {"object": {"sha": self.parent}}
            if suffix == "/git/ref/tags/" + installer.TAG:
                return None if self.tag is None else {"object": self.tag}
            if suffix.startswith("/git/commits/"):
                return {"tree": {"sha": self.tree}}
            if suffix.startswith("/git/trees/"):
                return {"truncated": False, "tree": [{"path": p, "type": "blob", **row} for p, row in self.entries.items()]}
            if suffix == "/actions/workflows?per_page=100":
                return {"total_count": len(self.workflows), "workflows": self.workflows}
            if suffix.startswith("/actions/variables/"):
                value = self.variables[suffix.rsplit("/", 1)[1]]
                return None if value is None else {"value": value}
            if suffix == "/actions/secrets?per_page=100":
                return {"total_count": len(self.secret_names), "secrets": [{"name": name} for name in self.secret_names]}
            if suffix.startswith("/git/blobs/"):
                oid = suffix.rsplit("/", 1)[1]
                data = self.blobs[oid]
                return {"sha": oid, "size": len(data), "encoding": "base64", "content": base64.b64encode(data).decode()}
        if method == "POST" and suffix == "/git/blobs":
            data = base64.b64decode(body["content"])
            oid = installer.object_id("blob", data)
            self.blobs[oid] = data
            return {"sha": oid}
        if method == "POST" and suffix == "/git/trees":
            self.target_entries = copy.deepcopy(self.entries)
            self.target_entries.update({r["path"]: {k: r[k] for k in ("mode", "sha")} for r in body["tree"]})
            self.target_tree = installer.tree_id(self.target_entries)
            return {"sha": self.target_tree}
        if method == "POST" and suffix == "/git/commits":
            self.target_commit, _ = installer.commit_identity(body["tree"], body["parents"][0], body["author"]["date"])
            return {"sha": self.target_commit, "tree": {"sha": self.target_tree}}
        if method == "POST" and suffix == "/actions/variables":
            self.variables[body["name"]] = body["value"]
        elif method == "POST" and suffix == "/git/refs":
            self.tag = {"type": "commit", "sha": body["sha"]}
        elif method == "PATCH" and suffix == "/git/refs/heads/main":
            assert body["force"] is False
            self.parent, self.tree, self.entries = self.target_commit, self.target_tree, self.target_entries
            self.workflows.append({"id": 200, "path": installer.WORKFLOW, "state": "active"})
        else:
            raise AssertionError((method, suffix))
        if self.after_write:
            self.after_write(method, suffix, body)
        return {}


def checked(package, tmp_path, api=None):
    api = api or Api()
    folder, digest = package
    output = tmp_path / "check"
    plan = installer.check(api, folder, digest, output, "11285802911", "6" * 64, 70, "2026-10-04T09:00:00Z")
    return api, output, plan


def test_offline_candidate_exact_37_and_only_enabled_boundary(package):
    folder, digest = package
    _, files = installer.read_package(folder, digest)
    assert len(files) == 37
    policy = json.loads(files["scripts/cloud_fixed_signing_policy.json"])
    assert policy["execution_enabled"] and all(policy["authorizations"].values())
    assert json.loads((ROOT / "scripts/cloud_fixed_signing_policy.json").read_bytes())["execution_enabled"] is False
    assert "false && github.repository" in (ROOT / installer.WORKFLOW).read_text()
    core = json.loads(files["scripts/cloud_fixed_signing_core_readiness.json"])
    assert core["status"] == "native-pending"
    for name, data in files.items():
        if name not in {installer.WORKFLOW, "scripts/cloud_fixed_signing_policy.json"}:
            assert data == (ROOT / name).read_bytes()


def test_package_inside_source_stops_before_output_write(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    with pytest.raises(installer.Error, match="INSIDE_SOURCE"):
        installer.package(source, "1" * 40, "2" * 40, source / "output")
    assert not (source / "output").exists()


def test_package_source_subdirectory_stops_before_sibling_output(package, tmp_path):
    source = tmp_path / "source"
    output = source / "wrong-output"
    with pytest.raises(installer.Error, match="REPOSITORY_ROOT"):
        installer.package(source / "scripts", git(source, "rev-parse", "HEAD"), git(source, "rev-parse", "HEAD^{tree}"), output)
    assert not output.exists()


def test_check_is_readonly_exact_identity_and_authority(package, tmp_path):
    api, output, plan = checked(package, tmp_path)
    assert all(method == "GET" for method, _, _ in api.calls)
    assert plan["candidate"]["commit"] != api.parent
    manifest = json.loads((output / "installation-manifest.json").read_bytes())
    assert len(manifest["files"]) == 37
    assert len(plan["attribute_overlays"]) == 1
    raw = base64.b64decode(plan["attribute_overlays"][".gitattributes"])
    assert raw.startswith(api.files[".gitattributes"])
    request = {"build_run_id": "37156911118", "artifact_id": "11285802911", "source_commit": "550d14fbfb4d90867b66c639fff75237c456020d",
               "artifact_sha256": "a" * 64, "manifest_sha256": "b" * 64, "inventory_sha256": "c" * 64}
    controller.validate_authority(request, json.loads((output / "policy.json").read_bytes()),
                                  json.loads((output / "authority.json").read_bytes()),
                                  installer.sha256((output / "policy.json").read_bytes()))
    assert json.loads((output / "zero-spend-allocation.json").read_bytes())["provider_billing_readback"] is False


def test_install_order_preserves_unrelated_and_exact_readback(package, tmp_path):
    api, output, plan = checked(package, tmp_path)
    original = api.entries["README.md"]
    receipt = installer.install(api, package[0], package[1], output / "installation-plan.json",
                                installer.sha256((output / "installation-plan.json").read_bytes()), tmp_path / "installed")
    assert receipt["candidate"] == plan["candidate"]
    assert receipt["native_qualified"] is receipt["dispatch_requested"] is False
    assert api.entries["README.md"] == original
    writes = [(method, path) for method, path, _ in api.calls if method != "GET"]
    assert writes[-6:] == [("POST", "/actions/variables")] * 4 + [("POST", "/git/refs"), ("PATCH", "/git/refs/heads/main")]
    assert not any("dispatch" in path or "/actions/secrets" == path or "enable" in path for _, path in writes)


def test_baseline_drift_blocks_before_any_write(package, tmp_path):
    api, output, _ = checked(package, tmp_path)
    api.parent = "2" * 40
    with pytest.raises(installer.Error, match="DRIFT"):
        installer.install(api, package[0], package[1], output / "installation-plan.json",
                          installer.sha256((output / "installation-plan.json").read_bytes()), tmp_path / "installed")
    assert all(method == "GET" for method, _, _ in api.calls)


def test_mid_install_drift_blocks_next_variable_no_tag_or_ref(package, tmp_path):
    api, output, _ = checked(package, tmp_path)
    def drift(_method, path, _body):
        if path == "/actions/variables":
            api.parent = "2" * 40
    api.after_write = drift
    with pytest.raises(installer.Error, match="DRIFT"):
        installer.install(api, package[0], package[1], output / "installation-plan.json",
                          installer.sha256((output / "installation-plan.json").read_bytes()), tmp_path / "installed")
    assert api.tag is None
    assert sum(method == "POST" and path == "/actions/variables" for method, path, _ in api.calls) == 1


@pytest.mark.parametrize("change", ["tag", "variable", "workflow", "secret", "capacity", "push"])
def test_existing_registration_or_capacity_blocks(package, tmp_path, change):
    api = Api()
    if change == "tag":
        api.tag = {"type": "commit", "sha": "2" * 40}
    elif change == "variable":
        api.variables[installer.VARIABLES[0]] = "2" * 40
    elif change == "workflow":
        api.workflows.append({"id": 200, "path": installer.WORKFLOW, "state": "active"})
    elif change == "secret":
        api.secret_names.pop()
    elif change == "push":
        raw = b"name: old\n'on':\n  push:\njobs:\n  x:\n    if: false\n"
        oid = installer.object_id("blob", raw)
        api.blobs[oid] = raw
        api.entries[".github/workflows/old.yml"]["sha"] = oid
        api.tree = installer.tree_id(api.entries)
    with pytest.raises(installer.Error):
        installer.check(api, package[0], package[1], tmp_path / "check", "11285802911", "6" * 64,
                        69 if change == "capacity" else 70, "2026-10-04T09:00:00Z")
    assert all(method == "GET" for method, _, _ in api.calls)


def test_git_objects_match_real_git(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / "z.txt").write_text("Z\n")
    (tmp_path / "a").mkdir()
    (tmp_path / "a/b").write_text("B\n")
    git(tmp_path, "add", "--all")
    actual_tree = git(tmp_path, "write-tree")
    entries = {"z.txt": {"mode": "100644", "sha": installer.object_id("blob", b"Z\n")},
               "a/b": {"mode": "100644", "sha": installer.object_id("blob", b"B\n")}}
    assert installer.tree_id(entries) == actual_tree
    git(tmp_path, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid", "commit", "-qm", "base")
    parent = git(tmp_path, "rev-parse", "HEAD")
    expected, body = installer.commit_identity(actual_tree, parent, "2026-10-04T09:00:00Z")
    env = dict(os.environ, GIT_AUTHOR_NAME=body["author"]["name"], GIT_COMMITTER_NAME=body["committer"]["name"],
               GIT_AUTHOR_EMAIL=body["author"]["email"], GIT_COMMITTER_EMAIL=body["committer"]["email"],
               GIT_AUTHOR_DATE=body["author"]["date"], GIT_COMMITTER_DATE=body["committer"]["date"])
    assert git(tmp_path, "commit-tree", actual_tree, "-p", parent, input=body["message"].encode(), env=env) == expected


def test_template_has_precise_proof_stage_and_early_rejection():
    text = (ROOT / "scripts/fixed_signing_installation/cloud-signing-fixed.enabled.yml").read_text()
    workflow = yaml.safe_load(text)
    job = workflow["jobs"]["sign"]
    assert job["timeout-minutes"] == 30 and "false &&" not in job["if"]
    steps = job["steps"]
    intake = next(step for step in steps if step.get("name") == controller.HISTORY_STEP)
    assert "FIXED_ARTIFACT_ALREADY_CONSUMED" in intake["run"]
    assert "FIXED_ARTIFACT_REPLAY" in intake["run"] and "CreateNew" in intake["run"]
    assert "COSTFLOW_SIGNING_LEAF_PFX_B64" not in intake.get("env", {})
    upload = next(step for step in steps if step.get("name") == controller.UPLOAD_STEP)
    assert upload["with"]["path"] == "${{ runner.temp }}/costflow-fixed-result.zip"
    assert upload["with"]["compression-level"] == 0
    assert upload["with"]["retention-days"] == 1
    stage = next(step for step in steps if step.get("name") == "Stage hash-bound public receipts and signed payload")
    assert "pack-result --runner-temp" in stage["run"]
    assert "Copy-Item" not in stage["run"]
    assert "costflow-fixed-request-rejection.json" in steps[-1]["with"]["path"]


def test_attribute_conflict_visible():
    with pytest.raises(installer.Error, match="CONFLICT"):
        installer.merge_attributes(b"/a -text\n", b"/a text eol=lf\n")
    assert installer.merge_attributes(b"/a text eol=lf\n", b"/a text eol=lf\n") == b"/a text eol=lf\n"


@pytest.mark.parametrize("message,expected", [("INSTALL_OWNER_SECRET_NAMES_MISSING", "INSTALL_OWNER_SECRET_NAMES_MISSING"),
                                              ("unsafe raw credential or URL", "INSTALLATION_CHECK_OR_WRITE_STOP")])
def test_cli_public_failure_is_visible_without_raw_error(tmp_path, monkeypatch, capsys, message, expected):
    import sys
    monkeypatch.setattr(sys, "argv", ["installer", "--mode", "Package", "--repo", str(tmp_path),
                                      "--commit", "1" * 40, "--tree", "2" * 40, "--output", str(tmp_path / "output")])
    def blocked(*_args):
        raise installer.Error(message)
    monkeypatch.setattr(installer, "package", blocked)
    assert installer.main() == 2
    result = json.loads(capsys.readouterr().out)
    assert result["reason_code"] == expected and result["native_qualified"] is False


@pytest.mark.parametrize("on", ["  workflow_dispatch:\n  'push':\n", "  workflow_dispatch:\n  <<: *events\n",
                               "  workflow_dispatch:\non:\n  push:\n", "  workflow_dispatch:\n\"\\u006fn\":\n  push:\n",
                               "  workflow_dispatch:\n  \"push\":\n", "  workflow_dispatch: &manual\n  push:\n"])
def test_trigger_alias_quote_duplicate_rejected(on):
    api = Api()
    raw = ("name: old\n'on':\n" + on + "jobs:\n  x:\n    if: false\n").encode()
    oid = installer.object_id("blob", raw)
    api.blobs[oid] = raw
    api.entries[".github/workflows/old.yml"]["sha"] = oid
    with pytest.raises(installer.Error):
        installer.guard_existing_triggers(api, {"workflows": api.workflows, "entries": api.entries})


@pytest.mark.parametrize("path", ["scripts/__init__.py", "scripts/fixed_signing_runtime/__init__.py",
                                "scripts.py", "scripts/fixed_signing_runtime.py", "scripts/json.py",
                                "scripts/hashlib.cp313-win_amd64.pyd", "scripts/subprocess/__init__.py",
                                "scripts/__pycache__/json.cpython-313.pyc", "scripts/sitecustomize.py",
                                "scripts/fixed_signing_runtime/json.py", "scripts/cloud_fixed_signing.pyc",
                                "costflow/__init__.cp313-win_amd64.pyd",
                                "costflow/services/__pycache__/package_content.cpython-313.pyc",
                                "SCRIPTS/JSON.PY", "SCRIPTS.PY", "scripts/CLOUD_FIXED_SIGNING_RUNTIME.cp313-win_amd64.pyd",
                                "costflow/services/package_content/__init__.py", "scripts/random.py"])
def test_existing_import_shadow_stops_before_any_write(package, tmp_path, path):
    api = Api()
    api.entries[path] = {"mode": "100644", "sha": "9" * 40}
    api.tree = installer.tree_id(api.entries)
    with pytest.raises(installer.Error, match="IMPORT_CLOSURE|NAMESPACE|LOADER_ALIAS"):
        checked(package, tmp_path, api)
    assert all(method == "GET" for method, _, _ in api.calls)
    assert not (tmp_path / "check").exists()


def test_import_guard_preserves_unrelated_code_and_data(package):
    _, files = installer.read_package(*package)
    entries = {p: {"mode": "100644", "sha": "9" * 40} for p in
               ("scripts/old_unrelated.py", "scripts/json/README.md", "docs/subprocess.py", "legacy/data.json", "CostFlow.py")}
    installer.guard_import_closure({"entries": entries}, files)


@pytest.mark.parametrize("path", ["_compression.py", "scripts/_compression.py",
                                "scripts/fixed_signing_runtime/_compression.py",
                                "scripts/_compression/__init__.py",
                                "scripts/_compression.cp313-win_amd64.pyd",
                                "scripts/__pycache__/_compression.cpython-313.pyc",
                                "SCRIPTS/_COMPRESSION.PY"])
def test_owner_314_catalog_still_protects_installed_313_transitive_import(package, monkeypatch, path):
    _, files = installer.read_package(*package)
    monkeypatch.setattr(installer.sys, "stdlib_module_names", installer.sys.stdlib_module_names - {"_compression"})
    with pytest.raises(installer.Error, match="IMPORT_CLOSURE"):
        installer.guard_import_closure({"entries": {path: {"mode": "100644", "sha": "9" * 40}}}, files)


def test_windows_case_alias_of_overlay_stops(package):
    _, files = installer.read_package(*package)
    with pytest.raises(installer.Error, match="WINDOWS_CASE"):
        installer.guard_import_closure({"entries": {"Scripts/cloud_fixed_signing.py": {"mode": "100644", "sha": "9" * 40}}}, files)


@pytest.mark.parametrize("path", ["scripts/json", "costflow/services/package_content", "scripts/__pycache__",
                                "costflow/services/__pycache__", "SCRIPTS/JSON", "scripts/fixed_signing_runtime/__pycache__"])
def test_known_package_cache_symlink_stops(package, tmp_path, path):
    api = Api()
    api.entries[path] = {"mode": "120000", "sha": "9" * 40}
    api.tree = installer.tree_id(api.entries)
    with pytest.raises(installer.Error, match="SYMLINK"):
        checked(package, tmp_path, api)
    assert all(method == "GET" for method, _, _ in api.calls)
    assert not (tmp_path / "check").exists()


def test_ordinary_legacy_symlink_preserved(package):
    _, files = installer.read_package(*package)
    installer.guard_import_closure({"entries": {"docs/legacy-link": {"mode": "120000", "sha": "9" * 40}}}, files)


def test_full_check_real_gh_recovers_once_then_accepts_missing_variable(package, tmp_path, monkeypatch):
    package_path, digest = package
    api = Api()
    calls = []
    waits = []
    faulted = False
    def transport(args, **kwargs):
        nonlocal faulted
        suffix = args[11][len(installer.PREFIX):]
        calls.append((args[5], suffix))
        assert args[5] == "GET" and kwargs["input"] is None
        if suffix == "/actions/variables/COSTFLOW_FIXED_AUTHORITY_JSON" and not faulted:
            faulted = True
            return subprocess.CompletedProcess(args, 1, b"", b'Get "https://api.github.com/repos/justintanghx/CostFlow-Signing": net/http: TLS handshake timeout')
        value = api.call("GET", suffix)
        status = 404 if value is None else 200
        raw = f"HTTP/2.0 {status} Response\nContent-Type: application/json\r\n\r\n".encode() + json.dumps(value).encode()
        return subprocess.CompletedProcess(args, int(value is None), raw, b"")
    monkeypatch.setattr(installer.subprocess, "run", transport)
    monkeypatch.setattr(installer.time, "sleep", waits.append)
    output = tmp_path / "current-check"
    result = installer.check(installer.Gh(), package_path, digest, output, "1", "0" * 64, 70, "2026-10-04T12:00:00Z")
    assert result["manifest_sha256"] == digest and (output / "installation-plan.json").is_file()
    assert len(calls) == 14 and waits == [1]
    assert [method for method, _suffix in calls] == ["GET"] * 14
    assert sum(suffix.endswith("/COSTFLOW_FIXED_AUTHORITY_JSON") for _method, suffix in calls) == 2
    assert result["baseline"]["variables"] == dict.fromkeys(installer.VARIABLES)
    assert result["native_qualified"] is False and result["dispatch_requested"] is False


def test_full_install_real_gh_does_not_repeat_first_inert_write(package, tmp_path, monkeypatch):
    package_path, digest = package
    api = Api()
    checked = tmp_path / "checked"
    installer.check(api, package_path, digest, checked, "1", "0" * 64, 70, "2026-10-04T12:00:00Z")
    plan_path = checked / "installation-plan.json"
    calls = []
    def transport(args, **_kwargs):
        suffix = args[11][len(installer.PREFIX):]
        calls.append((args[5], suffix))
        if args[5] != "GET":
            return subprocess.CompletedProcess(args, 1, b"", b'Post "https://api.github.com/repos/justintanghx/CostFlow-Signing/git/blobs": unexpected EOF')
        value = api.call("GET", suffix)
        status = 404 if value is None else 200
        raw = f"HTTP/2.0 {status} Response\nContent-Type: application/json\r\n\r\n".encode() + json.dumps(value).encode()
        return subprocess.CompletedProcess(args, int(value is None), raw, b"")
    monkeypatch.setattr(installer.subprocess, "run", transport)
    monkeypatch.setattr(installer.time, "sleep", lambda _delay: pytest.fail("a failed write must never retry"))
    with pytest.raises(installer.GhError) as caught:
        installer.install(installer.Gh("Install"), package_path, digest, plan_path,
                          installer.sha256(plan_path.read_bytes()), tmp_path / "inert-stopped")
    assert [row for row in calls if row[0] != "GET"] == [("POST", "/git/blobs")]
    assert caught.value.diagnostic["stage"] == "Install.create-blob"
    assert api.variables == dict.fromkeys(installer.VARIABLES) and api.tag is None and api.parent == "1" * 40


def test_full_install_read_retry_still_blocks_registration_drift(package, tmp_path, monkeypatch):
    package_path, digest = package
    api = Api()
    checked = tmp_path / "checked"
    installer.check(api, package_path, digest, checked, "1", "0" * 64, 70, "2026-10-04T12:00:00Z")
    plan_path = checked / "installation-plan.json"
    calls = []
    waits = []
    faulted = False
    def transport(args, **_kwargs):
        nonlocal faulted
        suffix = args[11][len(installer.PREFIX):]
        calls.append((args[5], suffix))
        assert args[5] == "GET"
        if suffix == "/git/ref/heads/main" and not faulted:
            faulted = True
            api.parent = "2" * 40
            return subprocess.CompletedProcess(args, 1, b"", b'Get "https://api.github.com/repos/justintanghx/CostFlow-Signing/git/ref/heads/main": unexpected EOF')
        value = api.call("GET", suffix)
        status = 404 if value is None else 200
        raw = f"HTTP/2.0 {status} Response\nContent-Type: application/json\r\n\r\n".encode() + json.dumps(value).encode()
        return subprocess.CompletedProcess(args, int(value is None), raw, b"")
    monkeypatch.setattr(installer.subprocess, "run", transport)
    monkeypatch.setattr(installer.time, "sleep", waits.append)
    output = tmp_path / "drift-must-not-create-output"
    with pytest.raises(installer.Error, match="INSTALL_REGISTRATION_DRIFT_STOP"):
        installer.install(installer.Gh("Install"), package_path, digest, plan_path,
                          installer.sha256(plan_path.read_bytes()), output)
    assert waits == [1] and all(method == "GET" for method, _suffix in calls)
    assert not output.exists() and api.tag is None and api.variables == dict.fromkeys(installer.VARIABLES)
