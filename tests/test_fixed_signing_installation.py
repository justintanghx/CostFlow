"""Offline package safety and isolated runtime closure; no credential/API calls."""

import copy
import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from scripts import build_fixed_signing_installation as package

ROOT = Path(__file__).resolve().parents[1]


def git(repo, *args):
    return (
        subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "-C", str(repo), *args],
            check=True,
            capture_output=True,
            timeout=30,
        )
        .stdout.decode()
        .strip()
    )


def commit(repo):
    git(repo, "add", "--all")
    git(
        repo,
        "-c",
        "user.name=Offline fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "--no-verify",
        "-m",
        "Disabled installation test fixture",
    )
    return git(repo, "rev-parse", "HEAD"), git(repo, "rev-parse", "HEAD^{tree}")


@pytest.fixture
def snapshot(tmp_path):
    repo = tmp_path / "source checkout"
    repo.mkdir()
    git(repo, "init", "--quiet")
    for name in (*package.FILES, *package.DOCUMENTS.values()):
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / name).read_bytes())
    repo.joinpath(".gitignore").write_text("owner-private.pem\n")
    head, tree = commit(repo)
    return repo, head, tree


def test_package_exact_bytes_deterministic_and_minimal(snapshot, tmp_path):
    repo, head, tree = snapshot
    first = package.build_package(repo, head, tree, tmp_path / "package one")
    second = package.build_package(repo, head, tree, tmp_path / "package two")
    assert first == second
    output = tmp_path / "package one"
    archive = output / first["package"]["path"]
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == first["package"]["sha256"]
    receipt = json.loads((output / "package-receipt.json").read_bytes())
    assert receipt["source"] == {"commit": head, "tree": tree}
    assert receipt["execution_enabled"] is receipt["native_qualified"] is False
    with zipfile.ZipFile(archive) as z:
        assert z.namelist() == sorted(package.FILES)
        assert z.testzip() is None
        assert all(i.date_time == (1980, 1, 1, 0, 0, 0) for i in z.infolist())
        for row in receipt["files"]:
            data = z.read(row["path"])
            assert data == (ROOT / row["path"]).read_bytes()
            assert len(data) == row["bytes"]
            assert hashlib.sha256(data).hexdigest() == row["sha256"]
            assert row["mode"] == "100644"
    draft = json.loads((output / "owner-setup-draft.json").read_bytes())
    assert draft["execution_enabled"] is False
    assert draft["authority_draft"]["enabled"] is False
    assert draft["authority_draft"]["authorization_batch"] == ""
    assert draft["acceptance_plan"]["total_standard_windows_minutes"] == 35
    assert draft["acceptance_plan"]["aggregate_deadline_enforced_by_this_offline_tool"] is False
    assert draft["authority_draft"]["implementation"] == {"commit": "", "tree": ""}
    assert len(draft["manual_owner_secret_settings"]) == 4
    assert draft["approval_status"] == "approved-owner-manual-setup-pending"
    tokens = draft["manual_owner_secret_settings"][:2]
    assert all(t["expiration"] == "none" and t["revocable_by_owner"] is True for t in tokens)
    assert all("expires_days" not in t for t in tokens)
    assert tokens[0]["name"] == "COSTFLOW_FIXED_SIGNING_ACTIONS_TOKEN"
    assert tokens[0]["repository"] == "justintanghx/CostFlow-Signing"
    assert tokens[0]["permissions"] == {"actions": "write", "metadata": "read"}
    assert tokens[0]["allowed_host"] == "api.github.com"
    assert tokens[1]["repository"] == "justintanghx/CostFlow"
    assert tokens[1]["permissions"] == {"contents": "read", "actions": "read", "metadata": "read"}


def test_packaged_closure_imports_outside_source_checkout(snapshot, tmp_path):
    repo, head, tree = snapshot
    output = tmp_path / "package"
    result = package.build_package(repo, head, tree, output)
    extracted = tmp_path / "isolated runtime"
    with zipfile.ZipFile(output / result["package"]["path"]) as z:
        z.extractall(extracted)
    modules = (
        "scripts.cloud_fixed_signing",
        "scripts.cloud_fixed_signing_runtime",
        "scripts.release_signing_preflight",
        "scripts.cloud_signing_trust",
        "scripts.cloud_windows_signature",
        "scripts.fixed_signing_runtime.cloud_internal_signing",
        "scripts.fixed_signing_runtime.cloud_signing_diagnostics",
        "scripts.fixed_signing_runtime.intake_contract",
        "scripts.fixed_signing_runtime.source_contract",
        "scripts.fixed_signing_runtime.release_signing_preflight",
        "costflow.services.package_content",
    )
    code = (
        "import importlib,pathlib,sys;root=pathlib.Path(sys.argv[1]).resolve();"
        "sys.path.insert(0,str(root));mods=[importlib.import_module(n) for n in sys.argv[2:]];"
        "assert all(pathlib.Path(m.__file__).resolve().is_relative_to(root) for m in mods)"
    )
    subprocess.run(
        [sys.executable, "-I", "-B", "-c", code, str(extracted), *modules],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        timeout=30,
    )
    for name in ("cloud_fixed_signing.py", "cloud_fixed_signing_runtime.py"):
        subprocess.run(
            [sys.executable, "-I", "-B", str(extracted / "scripts" / name), "--help"],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            timeout=30,
        )


def test_ignored_private_file_never_enters_archive(snapshot, tmp_path, monkeypatch):
    repo, head, tree = snapshot
    private = repo / "owner-private.pem"
    private.write_bytes(b"SYNTHETIC_SECRET_SENTINEL_DO_NOT_PACKAGE")
    original = Path.read_bytes

    def no_private_read(path):
        assert path != private
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", no_private_read)
    output = tmp_path / "package"
    result = package.build_package(repo, head, tree, output)
    assert b"SYNTHETIC_SECRET_SENTINEL" not in (output / result["package"]["path"]).read_bytes()


@pytest.mark.parametrize("state", ["dirty", "untracked", "stale_head", "wrong_tree", "short_sha"])
def test_invalid_source_creates_no_output(snapshot, tmp_path, state):
    repo, head, tree = snapshot
    if state == "dirty":
        (repo / package.FILES[0]).write_text("changed")
    elif state == "untracked":
        (repo / "untracked-public.txt").write_text("untracked")
    elif state == "stale_head":
        head = "0" * 40
    elif state == "wrong_tree":
        tree = "0" * 40
    else:
        head = "HEAD"
    output = tmp_path / "package"
    with pytest.raises(package.PackageError):
        package.build_package(repo, head, tree, output)
    assert not output.exists()


@pytest.mark.parametrize(
    "field",
    [
        "policy",
        "authorization",
        "authority",
        "policy_binding",
        "batch",
        "custody",
        "qualification",
        "readiness",
        "workflow",
        "missing_file",
    ],
)
def test_enabled_or_incomplete_snapshot_creates_no_output(snapshot, tmp_path, field):
    repo, _, _ = snapshot
    if field == "workflow":
        path = repo / package.WORKFLOW
        path.write_bytes(path.read_bytes().replace(b"false &&", b"true &&", 1))
    elif field == "missing_file":
        (repo / "scripts/fixed_signing_runtime/source_contract.py").unlink()
    else:
        name = "scripts/cloud_fixed_signing_authority.json"
        if field in ("policy", "authorization"):
            name = "scripts/cloud_fixed_signing_policy.json"
        elif field == "readiness":
            name = "scripts/cloud_fixed_signing_core_readiness.json"
        path = repo / name
        value = copy.deepcopy(json.loads(path.read_bytes()))
        if field == "policy":
            value["execution_enabled"] = True
        elif field == "authorization":
            value["authorizations"]["workflow_installation"] = True
        elif field == "authority":
            value["enabled"] = True
        elif field == "policy_binding":
            value["policy_sha256"] = "a" * 64
        elif field == "batch":
            value["authorization_batch"] = "a" * 64
        elif field == "custody":
            value["approval_template"]["custody"]["approved"] = True
        elif field == "qualification":
            value["approval_template"]["qualification"]["signing_qualified"] = True
        else:
            value["private_validation_native_passed"] = True
        path.write_bytes(package.encoded(value))
    head, tree = commit(repo)
    output = tmp_path / "package"
    with pytest.raises(package.PackageError):
        package.build_package(repo, head, tree, output)
    assert not output.exists()


@pytest.mark.parametrize("state", ["existing", "inside_checkout", "symlink", "missing_parent"])
def test_output_is_fresh_literal_external_child(snapshot, tmp_path, state):
    repo, head, tree = snapshot
    output = tmp_path / "package"
    if state == "existing":
        output.mkdir()
        (output / "preserved.txt").write_text("preserve")
    elif state == "inside_checkout":
        output = repo / "package"
    elif state == "symlink":
        output.symlink_to(tmp_path / "elsewhere")
    else:
        output = tmp_path / "absent parent" / "package"
    with pytest.raises(package.PackageError):
        package.build_package(repo, head, tree, output)
    if state == "existing":
        assert (output / "preserved.txt").read_text() == "preserve"


def test_git_symlink_file_is_not_packaged(snapshot, tmp_path):
    repo, _, _ = snapshot
    path = repo / "scripts/fixed_signing_runtime/source_contract.py"
    path.unlink()
    path.symlink_to("../cloud_fixed_signing.py")
    head, tree = commit(repo)
    with pytest.raises(package.PackageError, match="FILE_MODE_OR_MISSING"):
        package.build_package(repo, head, tree, tmp_path / "package")


def test_windows_junction_path_is_rejected_before_any_read(snapshot, tmp_path, monkeypatch):
    repo, head, tree = snapshot
    monkeypatch.setattr(Path, "is_junction", lambda self: self == repo)
    with pytest.raises(package.PackageError, match="JUNCTION"):
        package.build_package(repo, head, tree, tmp_path / "package")


def test_real_default_recommendations_stay_disabled_and_observed():
    value = json.loads((ROOT / "scripts/cloud_fixed_signing_policy.json").read_bytes())
    assert value["execution_enabled"] is False
    assert all(v is False for v in value["authorizations"].values())
    assert value["producer_policy"]["workflow_sha256"] == (
        "afbd27d27164aa5ad8db72907009301f6cc533f0c17b480eab8787fb944426a7"
    )
    assert value["producer_policy"]["branches"] == ["cloud/unsigned-product-activation-v5"]
    ci = value["required_ci"][0]
    assert (
        ci["workflow_sha256"] == "de16ed9d516ff863c1be60b0d30f860addd24c728428c0c917ab9763d503e2c2"
    )
    assert ci["required_job_names"] == ["windows-checks", "postgres-linux", "postgres-coverage"]
    assert ci["events"] == ["push", "pull_request"]
