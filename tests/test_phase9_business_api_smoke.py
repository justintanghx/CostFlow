from __future__ import annotations

import copy
import hashlib
import json
import subprocess
import sys
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_business_api_smoke as mod  # noqa: E402

from costflow import __version__  # noqa: E402
from tests.test_prepared_signing import (  # noqa: E402, F401
    assembled_release,
    bundle,
    package_handoff,
    publication,
)

SUCCESSOR_ASSET_SET_SHA256 = "8" * 64
RECOVERY_RELEASE_VERSION = mod.release_226_tail.RELEASE_VERSION
PREVIOUS_VERSION = mod.release_226_tail.PREVIOUS_VERSION


def _recovery_release_binding(tmp_path: Path) -> dict[str, str]:
    """Synthetic source identity for the frozen recovery release, not this checkout."""
    archive = tmp_path / f"CostFlow-{RECOVERY_RELEASE_VERSION}-source.zip"
    if not archive.exists():
        archive.write_bytes(f"exact {RECOVERY_RELEASE_VERSION} source".encode())
    return {
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_path": str(archive.resolve()),
        "source_archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
    }


def _release_feed_row(
    *, version: str, package_type: str, name: str, content: bytes
) -> dict[str, object]:
    return {
        "PackageId": "CostFlow",
        "Version": version,
        "Type": package_type,
        "FileName": name,
        "SHA1": hashlib.sha1(content).hexdigest().upper(),  # noqa: S324
        "SHA256": hashlib.sha256(content).hexdigest().upper(),
        "Size": len(content),
    }


def _strict_signed_build_and_deploy(tmp_path: Path) -> dict[str, object]:
    """Exercise the retained 2.4.5 -> 2.4.6 signing/deploy contract."""
    binding = _recovery_release_binding(tmp_path)
    gate = tmp_path / "full-gate.json"
    gate.write_text('{"terminal_status":"passed"}\n', encoding="utf-8")
    baseline_bytes = f"baseline-full-{PREVIOUS_VERSION}".encode()
    full_bytes = f"full-package-{RECOVERY_RELEASE_VERSION}".encode()
    delta_bytes = f"delta-package-{RECOVERY_RELEASE_VERSION}".encode()
    baseline_remote_name = (
        f"CostFlow-{PREVIOUS_VERSION}-{hashlib.sha256(baseline_bytes).hexdigest()[:12]}-full.nupkg"
    )
    full_name = (
        f"CostFlow-{RECOVERY_RELEASE_VERSION}-{hashlib.sha256(full_bytes).hexdigest()[:12]}-full.nupkg"
    )
    delta_name = (
        f"CostFlow-{RECOVERY_RELEASE_VERSION}-{hashlib.sha256(delta_bytes).hexdigest()[:12]}-delta.nupkg"
    )
    previous_rows = [
        _release_feed_row(
            version=PREVIOUS_VERSION,
            package_type="Full",
            name=baseline_remote_name,
            content=baseline_bytes,
        )
    ]
    previous_feed = tmp_path / "releases.win.previous.json"
    previous_feed.write_text(
        json.dumps({"Assets": previous_rows}, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    feed_rows = [
        _release_feed_row(
            version=RECOVERY_RELEASE_VERSION,
            package_type="Full",
            name=full_name,
            content=full_bytes,
        ),
        _release_feed_row(
            version=RECOVERY_RELEASE_VERSION,
            package_type="Delta",
            name=delta_name,
            content=delta_bytes,
        ),
        *previous_rows,
    ]
    feed_bytes = (json.dumps({"Assets": feed_rows}, separators=(",", ":")) + "\n").encode()
    asset_specs = [
        ("setup", f"CostFlow-win-Setup-{RECOVERY_RELEASE_VERSION}.exe", f"setup-{RECOVERY_RELEASE_VERSION}".encode()),
        ("portable", f"CostFlow-win-Portable-{RECOVERY_RELEASE_VERSION}.zip", f"portable-{RECOVERY_RELEASE_VERSION}".encode()),
        ("full_setup", f"CostFlow-Full-Setup-{RECOVERY_RELEASE_VERSION}.exe", f"full-setup-{RECOVERY_RELEASE_VERSION}".encode()),
        ("baseline_full_nupkg", f"CostFlow-{PREVIOUS_VERSION}-full.nupkg", baseline_bytes),
        ("full_nupkg", full_name, full_bytes),
        ("delta_nupkg", delta_name, delta_bytes),
        ("feed", "releases.win.json", feed_bytes),
    ]
    assets = []
    for label, name, content in asset_specs:
        path = tmp_path / name
        path.write_bytes(content)
        assets.append(
            {
                "label": label,
                "path": str(path.resolve()),
                "bytes": path.stat().st_size,
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        )
    signed_path = tmp_path / f"signed-build-{RECOVERY_RELEASE_VERSION}.json"
    signed_path.write_text(
        json.dumps(
            {
                "schema": "costflow.product_recovery_signed_build.v1",
                "ready": True,
                "release_version": RECOVERY_RELEASE_VERSION,
                "binding": binding,
                "signer_thumbprint": "c" * 40,
                "full_gate": {
                    "status": "passed",
                    "path": str(gate.resolve()),
                    "sha256": hashlib.sha256(gate.read_bytes()).hexdigest(),
                },
                "previous_feed": {
                    "path": str(previous_feed.resolve()),
                    "bytes": previous_feed.stat().st_size,
                    "sha256": hashlib.sha256(previous_feed.read_bytes()).hexdigest(),
                },
                "assets": assets,
                "remote_writes": False,
                "pfx_used": False,
            }
        ),
        encoding="utf-8",
    )
    _signed, normalized_binding, _assets, asset_set_sha256 = (
        mod.release_226_tail._validate_signed_build(signed_path)
    )
    deploy_path = tmp_path / f"deploy-{RECOVERY_RELEASE_VERSION}.json"
    deploy_path.write_text(
        json.dumps(
            {
                "schema": "costflow.product_recovery_deploy.v1",
                "ready": True,
                "terminal_status": "passed",
                "release_version": RECOVERY_RELEASE_VERSION,
                "binding": normalized_binding,
                "asset_set_sha256": asset_set_sha256,
            }
        ),
        encoding="utf-8",
    )
    return {
        "signed": signed_path,
        "deploy": deploy_path,
        "binding": normalized_binding,
        "asset_set_sha256": asset_set_sha256,
    }


def _formal_report(*, ready: bool = True) -> mod.SmokeReport:
    checks = [
        mod.SmokeCheck(name=name, status="pass", detail="ok")
        for name in sorted(mod.FORMAL_SMOKE_REQUIRED_STATIC_CHECKS)
    ]
    checks.extend(
        [
            mod.SmokeCheck(name="login:admin", status="pass", detail="ok"),
            mod.SmokeCheck(name="login:editor", status="pass", detail="ok"),
            mod.SmokeCheck(
                name="security:invalid_login_attempt_1",
                status="pass",
                detail="lockout observed",
                status_code=429,
            ),
        ]
    )
    return mod.SmokeReport(
        generated_at="2026-07-07T00:00:00+00:00",
        target="prod",
        base_url="https://api.costflowx.com/business-api",
        checks=tuple(checks),
        blocking_failures=() if ready else ("write:diagnostics",),
        ready=ready,
        admin_username="admin",
        editor_username="editor",
        full_entry_smoke={
            "urls": mod.DOMAIN_HEALTH_URLS,
            "results": {
                name: {"url": url, "status_code": 200, "passed": True}
                for name, url in mod.DOMAIN_HEALTH_URLS.items()
            },
            "observed_at": "2026-07-07T00:00:00+00:00",
            "system_public_ca": True,
            "hostname_verified": True,
        },
    )


def test_default_smoke_client_version_matches_application_runtime() -> None:
    assert mod.DEFAULT_CLIENT_VERSION == __version__


def test_recovery_release_contract_keeps_its_historical_versions() -> None:
    assert RECOVERY_RELEASE_VERSION == "2.4.6"
    assert PREVIOUS_VERSION == "2.4.5"


@pytest.fixture
def selected_release(tmp_path, monkeypatch, request):
    """Reuse synthetic packaging receipts with real local Git objects; no live qualification."""
    fixture = request.getfixturevalue("assembled_release")
    version, target = getattr(request, "param", ("2.4.7-rc.1", "staging"))
    handoff = fixture["handoff"]
    context = json.loads(handoff.read_text())
    records = {name: json.loads(Path(context[name]["path"]).read_text())
               for name in ("policy", "unsigned", "readback", "result")}
    source = Path(context["source_archive"]["path"])
    repository = tmp_path / "selected-source"
    repository.mkdir()
    with zipfile.ZipFile(source) as archive:
        for name in archive.namelist():
            path = repository / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(archive.read(name))
    (repository / "costflow/__init__.py").write_text(f'__version__ = "{version}"\n')

    def git(*args):
        return subprocess.check_output([
            "git", "-c", "core.autocrlf=false", "-c", "user.name=Synthetic fixture",
            "-c", "user.email=fixture@example.invalid", "-C", str(repository), *args,
        ])

    git("init", "--quiet")
    git("add", ".")
    git("commit", "--quiet", "-m", "Synthetic selected source; not a release")
    commit, tree = git("rev-parse", "HEAD").decode().strip(), git("rev-parse", "HEAD^{tree}").decode().strip()
    source.write_bytes(git("archive", "--format=zip", "HEAD"))
    monkeypatch.setattr(mod, "ROOT", repository)
    records["policy"]["source"].update(commit=commit, tree=tree, release_version=version)
    for name in ("unsigned", "readback", "result"):
        records[name]["source"] = copy.deepcopy(records["policy"]["source"])
    (fixture["payload"] / "_internal/_baked_version.txt").write_text(version)
    rows = mod.signing.inventory_rows(fixture["payload"])
    records["unsigned"]["files"] = copy.deepcopy(rows)
    records["readback"]["files"] = copy.deepcopy(rows)
    records["unsigned"]["source_archive"] = {
        "bytes": source.stat().st_size, "sha256": mod.signing._sha256(source)}
    context["source_archive"]["sha256"] = mod.signing._sha256(source)
    for name in ("policy", "unsigned", "readback", "result"):
        if name == "readback":
            records[name]["unsigned_manifest_sha256"] = context["unsigned"]["sha256"]
        elif name == "result":
            records[name].update(unsigned_manifest_sha256=context["unsigned"]["sha256"],
                                 readback_sha256=context["readback"]["sha256"])
        path = Path(context[name]["path"])
        path.write_text(json.dumps(records[name]))
        context[name]["sha256"] = mod.signing._sha256(path)
    handoff.write_text(json.dumps(context))
    build = fixture["build"]
    paths = {}
    for label, old in fixture["assets"].items():
        if label in {"feed", "baseline_full_nupkg"}:
            paths[label] = old
            continue
        path = tmp_path / ("selected-" + label)
        if label in {"full_nupkg", "portable"}:
            with zipfile.ZipFile(old) as archive, zipfile.ZipFile(path, "w") as output:
                for info in archive.infolist():
                    raw = archive.read(info)
                    if info.filename.endswith("_baked_version.txt") or info.filename.endswith(".nuspec"):
                        raw = raw.replace(b"2.4.7", version.encode())
                    output.writestr(info, raw)
        else:
            path.write_bytes(old.read_bytes())
        digest = mod.signing._sha256(path)
        names = {"setup": f"CostFlow-win-Setup-{version}.exe",
                 "full_setup": f"CostFlow-Full-Setup-{version}.exe",
                 "portable": f"CostFlow-win-Portable-{version}.zip",
                 "full_nupkg": f"CostFlow-{version}-{digest[:12]}-full.nupkg",
                 "delta_nupkg": f"CostFlow-{version}-{digest[:12]}-delta.nupkg"}
        destination = tmp_path / names[label]
        if destination == old:
            destination = tmp_path / "selected-assets" / names[label]
            destination.parent.mkdir(exist_ok=True)
        path.rename(destination)
        paths[label] = destination
    previous_rows = json.loads(Path(build["previous_feed"]["path"]).read_text())["Assets"]
    feed_rows = [_release_feed_row(version=version, package_type=kind,
                                  name=paths[label].name, content=paths[label].read_bytes())
                 for label, kind in (("full_nupkg", "Full"), ("delta_nupkg", "Delta"))]
    paths["feed"].write_text(json.dumps({"Assets": [*feed_rows, *previous_rows]}))
    build.update(release_version=version,
                 binding={"commit": commit, "tree": tree, "source_archive_path": str(source),
                          "source_archive_sha256": mod.signing._sha256(source)},
                 assets=[{"label": label, "path": str(path), "bytes": path.stat().st_size,
                          "sha256": mod.signing._sha256(path)} for label, path in paths.items()])
    gate = Path(build["full_gate"]["path"])
    gate.write_text(json.dumps({"schema": "costflow.quality_gate.v2", "terminal_status": "passed",
                               "source_commit": commit, "source_tree": tree, "synthetic": True}))
    build["full_gate"]["sha256"] = mod.signing._sha256(gate)
    fixture["manifest"].write_text(json.dumps(build))
    _, binding, _, asset_set = mod.release_226_tail._validate_signed_build(
        fixture["manifest"], release_version=version, previous_version="2.4.6",
        candidate_prerelease=target == "staging")
    deploy = tmp_path / "selected-deploy.json"
    deploy.write_text(json.dumps({"schema": "costflow.product_recovery_deploy.v1",
                                 "ready": True, "terminal_status": "passed", "target": target,
                                 "release_version": version, "binding": binding,
                                 "asset_set_sha256": asset_set, "synthetic": True}))
    return {"version": version, "target": target, "paths": paths, "repository": repository,
            "load": {"signed_build_manifest_path": fixture["manifest"], "deploy_receipt_path": deploy,
                     "selected_handoff_path": handoff,
                     "selected_handoff_sha256": mod.signing._sha256(handoff),
                     "selected_artifact_root": fixture["payload"]}}


def _selected_formal_report(fixture):
    base_url = ("https://api.costflowx.com/business-api" if fixture["target"] == "prod"
                else "https://staging.costflow.invalid/business-api")
    report = _formal_report()
    entry = copy.deepcopy(report.full_entry_smoke)
    entry["urls"] = mod._public_health_urls(base_url)
    for name, row in entry["results"].items():
        row["url"] = entry["urls"][name]
    return replace(report, target=fixture["target"], base_url=base_url, full_entry_smoke=entry)


@pytest.mark.parametrize("selected_release", [
    ("2.4.7-rc.1", "staging"), ("2.4.7", "staging"), ("2.4.7", "prod"),
    ("3.0.0", "prod"), ("3.0.0-rc.2", "staging"),
], indirect=True)
def test_selected_smoke_derives_version_and_preserves_history(selected_release, tmp_path):
    fixture = selected_release
    before = {str(path): path.read_bytes() for path in fixture["paths"].values()}
    inputs = mod._load_product_recovery_inputs(**fixture["load"], target=fixture["target"])
    assert inputs["release_version"] == fixture["version"] and inputs["previous_version"] == "2.4.6"
    output = mod.write_product_recovery_report(
        _selected_formal_report(fixture), output_path=tmp_path / "selected-smoke.json",
        expected_inputs=inputs, **fixture["load"])
    payload = json.loads(output.read_text())
    assert payload["release_version"] == fixture["version"]
    assert payload["target"] == fixture["target"] and payload["ready"] is True
    assert payload["receipt_authenticated"] is payload["native_signing_qualified"] is False
    descriptor = mod.release_226_tail._validate_phase(
        output, phase="smoke", binding=inputs["binding"], asset_set_sha256=inputs["asset_set_sha256"],
        release_version=fixture["version"], target=fixture["target"])
    assert descriptor["release_version"] == fixture["version"]
    if fixture["target"] == "staging":
        with pytest.raises(ValueError):
            mod.release_226_tail._validate_phase(
                output, phase="smoke", binding=inputs["binding"], asset_set_sha256=inputs["asset_set_sha256"],
                release_version=fixture["version"], target="prod")
    for path, raw in before.items():
        assert Path(path).read_bytes() == raw


def test_selected_rc_cannot_be_used_for_production(selected_release):
    with pytest.raises(ValueError, match="stable production"):
        mod._load_product_recovery_inputs(**selected_release["load"], target="prod")


@pytest.mark.parametrize("selected_release", [("02.4.7", "staging")], indirect=True)
def test_selected_version_rejects_noncanonical_numeric_identity(selected_release):
    with pytest.raises(ValueError, match="stable production version or staging stable/rc version"):
        mod._load_product_recovery_inputs(**selected_release["load"], target="staging")


@pytest.mark.parametrize("oversize", ["bytes", "members"])
def test_selected_git_archive_is_bounded_before_generation(selected_release, monkeypatch, oversize):
    original = mod.cloud_dev.git_preflight

    def git(repository, *args, phase, **kwargs):
        if phase == "smoke.source.inventory":
            row = "100644 blob " + "a" * 40 + " "
            return (row + str(mod.signing.MAX_BYTES + 1) + "\toversize\n" if oversize == "bytes"
                    else (row + "1\tmember\n") * (mod.signing.MAX_FILES + 1))
        if phase == "smoke.source.archive":
            pytest.fail("Oversized source generated an archive")
        return original(repository, *args, phase=phase, **kwargs)

    monkeypatch.setattr(mod.cloud_dev, "git_preflight", git)
    with pytest.raises(ValueError, match="exceeds the archive bound"):
        mod._load_product_recovery_inputs(**selected_release["load"], target="staging")


def test_selected_phase_reader_does_not_enable_other_release_phases(tmp_path):
    with pytest.raises(ValueError, match="limited to deploy and smoke"):
        mod.release_226_tail._validate_phase(
            tmp_path / "must-not-read.json", phase="canary", binding={}, asset_set_sha256="0" * 64,
            release_version="2.4.7", target="prod")


@pytest.mark.parametrize("change,error", [
    ("archive-member", "archive differs from the retained Git commit"),
    ("tree", "tree differs from the retained Git commit"),
    ("missing-commit", "Local Git preflight failed: smoke.source.commit"),
    ("tree-as-commit", "Local Git preflight failed: smoke.source.commit"),
    ("tag-as-commit", "requires an exact retained Git commit"),
])
def test_selected_self_consistent_handoff_still_requires_retained_git(selected_release, change, error):
    args = dict(selected_release["load"])
    handoff = args["selected_handoff_path"]
    context = json.loads(handoff.read_text())
    records = {name: json.loads(Path(context[name]["path"]).read_text())
               for name in ("policy", "unsigned", "readback", "result")}
    source = Path(context["source_archive"]["path"])
    if change == "archive-member":
        with zipfile.ZipFile(source, "a") as archive:
            archive.writestr("costflow/unreviewed.py", "# Synthetic foreign source, never executed\n")
    elif change == "tree":
        records["policy"]["source"]["tree"] = "0" * 40
    else:
        records["policy"]["source"]["commit"] = (
            records["policy"]["source"]["tree"] if change == "tree-as-commit" else "0" * 40)
        if change == "tag-as-commit":
            repository = selected_release["repository"]
            subprocess.check_call([
                "git", "-c", "user.name=Synthetic fixture", "-c", "user.email=fixture@example.invalid",
                "-C", str(repository), "tag", "-a", "synthetic-only", "-m", "Synthetic tag"])
            records["policy"]["source"]["commit"] = subprocess.check_output(
                ["git", "-C", str(repository), "rev-parse", "synthetic-only"]).decode().strip()
        with zipfile.ZipFile(source, "a") as archive:
            archive.comment = records["policy"]["source"]["commit"].encode()
    context["source_archive"]["sha256"] = mod.signing._sha256(source)
    records["unsigned"]["source_archive"] = {
        "bytes": source.stat().st_size, "sha256": context["source_archive"]["sha256"]}
    for name in ("policy", "unsigned", "readback", "result"):
        if name != "policy":
            records[name]["source"] = copy.deepcopy(records["policy"]["source"])
        if name == "readback":
            records[name]["unsigned_manifest_sha256"] = context["unsigned"]["sha256"]
        elif name == "result":
            records[name].update(unsigned_manifest_sha256=context["unsigned"]["sha256"],
                                 readback_sha256=context["readback"]["sha256"])
        path = Path(context[name]["path"])
        path.write_text(json.dumps(records[name]))
        context[name]["sha256"] = mod.signing._sha256(path)
    handoff.write_text(json.dumps(context))
    args["selected_handoff_sha256"] = mod.signing._sha256(handoff)
    # Prove this reaches the independent Git guard after public receipt consistency passes.
    mod.signing.verify_prepared_handoff(handoff, args["selected_handoff_sha256"], args["selected_artifact_root"])
    with pytest.raises((ValueError, RuntimeError), match=error):
        mod._load_product_recovery_inputs(**args, target=selected_release["target"])


def test_selected_source_ignores_local_git_replace_objects(selected_release):
    repository = selected_release["repository"]
    initial = subprocess.check_output(["git", "-C", str(repository), "rev-parse", "HEAD"]).decode().strip()
    (repository / "costflow/__init__.py").write_text('__version__ = "9.9.9"\n')
    subprocess.check_call(["git", "-C", str(repository), "add", "costflow/__init__.py"])
    subprocess.check_call([
        "git", "-c", "user.name=Synthetic fixture", "-c", "user.email=fixture@example.invalid",
        "-C", str(repository), "commit", "--quiet", "-m", "Synthetic replacement, never executed"])
    replacement = subprocess.check_output(["git", "-C", str(repository), "rev-parse", "HEAD"]).decode().strip()
    subprocess.check_call(["git", "-C", str(repository), "replace", initial, replacement])
    loaded = mod._load_product_recovery_inputs(**selected_release["load"], target="staging")
    assert loaded["binding"]["commit"] == initial and loaded["release_version"] == "2.4.7-rc.1"


@pytest.mark.parametrize("change", ["hash", "tree", "source", "signer", "deploy-target", "deploy-source",
                                   "baked-version", "package-row", "gate-waiver", "gate-source"])
def test_selected_smoke_rejects_cross_source_artifact_or_scope(selected_release, change):
    fixture = selected_release
    args = dict(fixture["load"])
    if change == "hash":
        args["selected_handoff_sha256"] = "0" * 64
    else:
        path = args["deploy_receipt_path"] if change.startswith("deploy-") else args["signed_build_manifest_path"]
        payload = json.loads(path.read_text())
        if change == "tree":
            payload["binding"]["tree"] = "0" * 40
        elif change == "source":
            payload["binding"]["commit"] = "0" * 40
        elif change == "signer":
            payload["signer_thumbprint"] = "0" * 40
        elif change == "deploy-target":
            payload["target"] = "prod"
        elif change == "deploy-source":
            payload["binding"]["commit"] = "0" * 40
        elif change == "gate-waiver":
            payload["full_gate"] = {"status": "waived", "authority": "explicit_product_owner_instruction",
                                    "reason": "Synthetic waiver must not admit selected smoke"}
        elif change == "gate-source":
            gate = Path(payload["full_gate"]["path"])
            receipt = json.loads(gate.read_text())
            receipt["source_commit"] = "0" * 40
            gate.write_text(json.dumps(receipt))
            payload["full_gate"]["sha256"] = mod.signing._sha256(gate)
        else:
            package = fixture["paths"]["full_nupkg"]
            with zipfile.ZipFile(package) as archive:
                members = {row.filename: archive.read(row) for row in archive.infolist()}
            name = "lib/app/_internal/_baked_version.txt" if change == "baked-version" else "lib/app/CostFlow.exe"
            members[name] = b"2.4.8" if change == "baked-version" else b"wrong source executable; never executed"
            with zipfile.ZipFile(package, "w") as archive:
                for name, raw in members.items():
                    archive.writestr(name, raw)
            # Even a self-consistent substituted manifest/feed must not bypass the handoff tree.
            row = next(row for row in payload["assets"] if row["label"] == "full_nupkg")
            digest = mod.signing._sha256(package)
            renamed = package.with_name(f'CostFlow-{fixture["version"]}-{digest[:12]}-full.nupkg')
            package.rename(renamed)
            row.update(path=str(renamed), bytes=renamed.stat().st_size, sha256=digest)
            feed = fixture["paths"]["feed"]
            data = json.loads(feed.read_text())
            data["Assets"][0] = _release_feed_row(version=fixture["version"], package_type="Full",
                                                  name=renamed.name, content=renamed.read_bytes())
            feed.write_text(json.dumps(data))
            row = next(row for row in payload["assets"] if row["label"] == "feed")
            row.update(bytes=feed.stat().st_size, sha256=mod.signing._sha256(feed))
        path.write_text(json.dumps(payload))
        if change in {"baked-version", "package-row"}:
            _, _, _, asset_set = mod.release_226_tail._validate_signed_build(
                path, release_version=fixture["version"], previous_version="2.4.6", candidate_prerelease=True)
            deploy = args["deploy_receipt_path"]
            deployment = json.loads(deploy.read_text())
            deployment["asset_set_sha256"] = asset_set
            deploy.write_text(json.dumps(deployment))
    with pytest.raises((ValueError, RuntimeError)):
        mod._load_product_recovery_inputs(**args, target=fixture["target"])


@pytest.mark.parametrize("selected_release", [
    ("2.4.7-rc.1", "staging"), ("3.0.0", "prod"),
], indirect=True)
def test_selected_cli_binds_request_header_to_selected_source(selected_release, tmp_path, monkeypatch):
    fixture = selected_release
    captured = []
    monkeypatch.setattr(mod, "_parse_env", lambda _path: {
        "PHASE9_ADMIN_USERNAME": "admin", "PHASE9_ADMIN_RESET_PASSWORD": "synthetic-admin",
        "PHASE9_TEST_EDITOR_USERNAME": "editor", "PHASE9_TEST_EDITOR_PASSWORD": "synthetic-editor"})

    class Context:
        check_hostname = True

    monkeypatch.setattr(mod, "_cloud_ssl_context", Context)
    report = _selected_formal_report(fixture)
    monkeypatch.setattr(mod, "build_smoke_report", lambda **kwargs: captured.append(kwargs) or report)
    args = fixture["load"]
    output = tmp_path / "cli-selected-smoke.json"
    assert mod.main([
        "--target", fixture["target"], "--base-url", report.base_url,
        "--selected-handoff", str(args["selected_handoff_path"]),
        "--selected-handoff-sha256", args["selected_handoff_sha256"],
        "--selected-artifact-root", str(args["selected_artifact_root"]),
        "--signed-build-manifest", str(args["signed_build_manifest_path"]),
        "--deploy-receipt", str(args["deploy_receipt_path"]), "--json-out", str(output),
    ]) == 0
    assert [call["client_version"] for call in captured] == [fixture["version"]]
    assert json.loads(output.read_text())["release_version"] == fixture["version"]


def test_selected_writer_rejects_drift_after_network_before_any_output(selected_release, tmp_path):
    fixture = selected_release
    expected = mod._load_product_recovery_inputs(**fixture["load"], target=fixture["target"])
    deploy = fixture["load"]["deploy_receipt_path"]
    payload = json.loads(deploy.read_text())
    payload["synthetic_drift_after_network"] = True
    deploy.write_text(json.dumps(payload))
    output = tmp_path / "drift-smoke.json"
    with pytest.raises(ValueError, match="changed after network"):
        mod.write_product_recovery_report(_selected_formal_report(fixture), output_path=output,
                                         expected_inputs=expected, **fixture["load"])
    assert not output.exists() and not output.with_suffix(".machine.json").exists()


def test_selected_readback_rejects_transport_drift_even_with_identical_members(selected_release, monkeypatch):
    original = mod.signing.verify_packaged_tree

    def readback(receipt, package, layout, *args, **kwargs):
        if layout == "full_nupkg":
            with zipfile.ZipFile(package, "a") as archive:
                archive.comment = b"Synthetic transport drift after manifest validation"
        return original(receipt, package, layout, *args, **kwargs)

    monkeypatch.setattr(mod.signing, "verify_packaged_tree", readback)
    with pytest.raises(ValueError, match="package bytes changed after manifest validation"):
        mod._load_product_recovery_inputs(**selected_release["load"], target="staging")


def test_selected_writer_cannot_add_outputs_to_signed_tree(selected_release):
    fixture = selected_release
    output = fixture["load"]["selected_artifact_root"] / "smoke.json"
    with pytest.raises(ValueError, match="outside the signed artifact root"):
        mod.write_product_recovery_report(_selected_formal_report(fixture), output_path=output, **fixture["load"])
    assert not output.exists() and not output.with_suffix(".machine.json").exists()


def test_selected_staging_required_skip_stays_red(selected_release, tmp_path):
    fixture = selected_release
    report = _selected_formal_report(fixture)
    checks = tuple(replace(check, status="skip") if check.name == "write:diagnostics" else check
                   for check in report.checks)
    output = mod.write_product_recovery_report(
        replace(report, checks=checks), output_path=tmp_path / "red.json", **fixture["load"])
    payload = json.loads(output.read_text())
    assert payload["ready"] is False and payload["terminal_status"] == "failed"
    with pytest.raises(ValueError, match="not terminal passed"):
        mod.release_226_tail._validate_phase(
            output, phase="smoke", binding=payload["binding"], asset_set_sha256=payload["asset_set_sha256"],
            release_version=fixture["version"], target="staging")


@pytest.mark.parametrize("override", [["--client-version", "2.4.6"], ["--client-version=2.4.6"]])
def test_selected_cli_cannot_override_source_version_before_network(selected_release, tmp_path, monkeypatch, override):
    args = selected_release["load"]
    monkeypatch.setattr(mod, "_parse_env", lambda _path: {})
    monkeypatch.setattr(mod, "_cloud_ssl_context", lambda: pytest.fail("Version override set up TLS"))
    monkeypatch.setattr(mod, "build_smoke_report", lambda **_kwargs: pytest.fail("Version override reached network"))
    output = tmp_path / "override.json"
    with pytest.raises(SystemExit) as raised:
        mod.main([
            "--target", "staging", "--base-url", "https://staging.costflow.invalid/business-api",
            "--selected-handoff", str(args["selected_handoff_path"]),
            "--selected-handoff-sha256", args["selected_handoff_sha256"],
            "--selected-artifact-root", str(args["selected_artifact_root"]),
            "--signed-build-manifest", str(args["signed_build_manifest_path"]),
            "--deploy-receipt", str(args["deploy_receipt_path"]), "--json-out", str(output), *override,
        ])
    assert raised.value.code == 2 and not output.exists()


def test_selected_result_cannot_claim_a_different_route(selected_release):
    report = _selected_formal_report(selected_release)
    report.full_entry_smoke["results"]["business_api"]["url"] = mod.DOMAIN_HEALTH_URLS["business_api"]
    with pytest.raises(ValueError, match="result route differs"):
        mod._validate_selected_smoke_route(report)


@pytest.mark.parametrize("target,url", [
    ("staging", "https://api.costflowx.com/business-api"),
    ("staging", "https://api.costflowx.com./business-api"),
    ("prod", "https://staging.costflow.invalid/business-api"),
    ("staging", "http://staging.costflow.invalid/business-api"),
    ("staging", "https://@staging.costflow.invalid/business-api"),
])
def test_selected_route_cannot_relabel_production_or_disable_https(target, url):
    report = replace(_formal_report(), target=target, base_url=url,
                     full_entry_smoke={"urls": mod._public_health_urls(url),
                                       "system_public_ca": True, "hostname_verified": True})
    with pytest.raises(ValueError):
        mod._validate_selected_smoke_route(report)


def test_selected_cli_partial_selector_fails_before_environment_or_tls(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "_parse_env", lambda _path: pytest.fail("Partial selector read environment"))
    monkeypatch.setattr(mod, "_cloud_ssl_context", lambda: pytest.fail("Partial selector set up TLS"))
    with pytest.raises(SystemExit) as raised:
        mod.main(["--selected-handoff", str(tmp_path / "handoff.json")])
    assert raised.value.code == 2


@pytest.mark.parametrize("start,status,body", [
    (True, 401, '{"code":"invalid_token"}'),
    (True, 200, '{"ok":true,"active":false}'),
    (True, 200, '[]'),
    (True, 200, 'not-json'),
    (False, 503, '{}'),
    (False, 200, '{"ok":false}'),
])
def test_smoke_session_lifecycle_rejects_unconfirmed_authority(monkeypatch, start, status, body):
    monkeypatch.setattr(mod, "_request", lambda *args, **kwargs: mod.HttpResult(status, body, {}))
    result = mod._session_check(
        "https://srv/admin-api", role="editor", token="secret-token",
        session_id="owned-session", version=__version__, start=start, ssl_context=None,
    )
    assert result.status == "fail"
    assert "secret-token" not in json.dumps(result.to_dict())


def test_base_url_defaults_to_supabase_business_api_suffix() -> None:
    assert (
        mod._base_url({"PHASE9_SUPABASE_URL": "https://127.0.0.1:8443"}, "")
        == "https://127.0.0.1:8443/business-api"
    )


def test_build_smoke_report_covers_public_security_and_credentialed_checks(monkeypatch) -> None:
    responses: dict[tuple[str, str], list[mod.HttpResult]] = {
        ("GET", "https://srv/auth/v1/health"): [
            mod.HttpResult(200, '{"ok":true}', {}),
        ],
        ("GET", "https://srv/business-api/health"): [
            mod.HttpResult(200, '{"ok":true}', {}),
        ],
        ("GET", "https://srv/admin-api/health"): [
            mod.HttpResult(200, '{"ok":true}', {}),
        ],
        ("GET", "https://srv/ai/health"): [
            mod.HttpResult(200, '{"ok":true}', {}),
        ],
        ("GET", "https://srv/business-api/meta/version"): [
            mod.HttpResult(200, '{"min_client_version":"2.2.0"}', {}),
        ],
        ("GET", "https://srv/business-api/docs"): [
            mod.HttpResult(404, "", {}),
        ],
        ("GET", "https://srv/business-api/openapi.json"): [
            mod.HttpResult(404, "", {}),
        ],
        ("GET", "https://srv/business-api/impact/manifest"): [
            mod.HttpResult(426, '{"code":"client_version_unsupported"}', {}),
            mod.HttpResult(426, '{"code":"client_version_required"}', {}),
            mod.HttpResult(200, '{"rules":[]}', {}),
        ],
        ("GET", "https://srv/business-api/auth/me"): [
            mod.HttpResult(401, '{"code":"missing_bearer_token"}', {}),
            mod.HttpResult(200, '{"user_id":"admin-1"}', {}),
            mod.HttpResult(200, '{"user_id":"editor-1"}', {}),
        ],
        ("POST", "https://srv/business-api/auth/login"): [
            mod.HttpResult(200, '{"access_token":"admin-token"}', {}),
            mod.HttpResult(200, '{"access_token":"editor-token"}', {}),
            mod.HttpResult(401, '{"code":"login_rejected"}', {}),
            mod.HttpResult(401, '{"code":"login_rejected"}', {}),
            mod.HttpResult(429, '{"code":"login_temporarily_locked"}', {}),
        ],
        ("POST", "https://srv/business-api/mutations/validate"): [
            mod.HttpResult(200, '{"accepted":false}', {}),
        ],
        ("GET", "https://srv/business-api/read-models/permissions/self"): [
            mod.HttpResult(200, '{"read_model":"permission_self","payload":{}}', {}),
        ],
        ("GET", "https://srv/business-api/read-models/projects"): [
            mod.HttpResult(200, '{"read_model":"project_master","payload":[]}', {}),
        ],
        ("GET", "https://srv/business-api/read-models/vendors"): [
            mod.HttpResult(200, '{"read_model":"vendor_master","payload":[]}', {}),
        ],
        ("GET", "https://srv/business-api/read-models/project-info"): [
            mod.HttpResult(200, '{"read_model":"project_info","payload":{"rows":[]}}', {}),
        ],
        ("GET", "https://srv/business-api/read-models/cost-summary"): [
            mod.HttpResult(200, '{"read_model":"cost_summary","payload":{"rows":[]}}', {}),
        ],
        ("GET", "https://srv/business-api/read-models/off-process-costs"): [
            mod.HttpResult(200, '{"read_model":"off_process_costs","payload":{"rows":[]}}', {}),
        ],
        ("POST", "https://srv/business-api/diagnostics/client-errors"): [
            mod.HttpResult(200, '{"diagnostics_id":"diag-1"}', {}),
        ],
    }

    login_order: list[str] = []
    sessions: dict[str, str] = {}
    ended: set[str] = set()

    def fake_request(method: str, url: str, **kwargs):
        headers = kwargs.get("headers") or {}
        bearer = headers.get("Authorization", "")
        if url.endswith("/sessions/heartbeat"):
            assert url == "https://srv/admin-api/sessions/heartbeat"
            session_id = kwargs["json_body"]["session_id"]
            assert session_id and session_id not in sessions.values()
            sessions[bearer] = session_id
            return mod.HttpResult(200, '{"ok":true,"active":true}', {})
        if url.endswith("/sessions/end"):
            assert kwargs["json_body"]["session_id"] == sessions[bearer]
            ended.add(bearer)
            return mod.HttpResult(200, '{"ok":true}', {})
        if bearer:
            assert bearer in sessions, "protected call before session registration"
            assert headers.get("X-CostFlow-Actor-Session-Id") == sessions[bearer]
            assert bearer not in ended
        if url.endswith("/auth/v1/health"):
            assert kwargs["headers"] == {"apikey": "public-anon-fixture"}
        else:
            assert "apikey" not in (kwargs.get("headers") or {})
        if method == "POST" and url.endswith("/auth/login"):
            login_order.append(str(kwargs["json_body"]["username"]))
        queue = responses[(method, url)]
        return queue.pop(0)

    monkeypatch.setattr(mod, "_request", fake_request)

    report = mod.build_smoke_report(
        base_url="https://srv/business-api",
        target="staging",
        auth_anon_key="public-anon-fixture",
        admin_username="admin",
        admin_password="admin-pass",
        editor_username="editor",
        editor_password="editor-pass",
        client_version="2.2.0",
        invalid_login_limit=3,
        ssl_context=None,
    )

    assert report.ready is True
    assert ended == {"Bearer admin-token", "Bearer editor-token"}
    assert "public-anon-fixture" not in json.dumps(report.to_dict())
    assert report.blocking_failures == ()
    names = {check.name: check for check in report.checks}
    assert names["public:health"].status == "pass"
    assert names["entry:supabase_auth"].status == "pass"
    assert names["entry:business_api"].status == "pass"
    assert names["entry:admin_api"].status == "pass"
    assert names["entry:ai_gateway"].status == "pass"
    assert names["security:invalid_login_attempt_3"].status_code == 429
    assert names["security:invalid_login_lockout"].status == "pass"
    assert names["login:admin"].status == "pass"
    assert names["read:projects"].status == "pass"
    assert names["read:vendors"].status == "pass"
    assert names["read:project_info"].status == "pass"
    assert names["read:cost_summary"].status == "pass"
    assert names["read:off_process_costs"].status == "pass"
    assert names["write:diagnostics"].status == "pass"
    assert names["write:mutation_validate"].status == "pass"
    assert login_order[:2] == ["admin", "editor"]
    assert all(name.startswith("phase9-smoke-invalid-") for name in login_order[2:])
    assert set(report.full_entry_smoke["results"]) == {
        "supabase_auth",
        "business_api",
        "admin_api",
        "ai_gateway",
    }


def test_build_smoke_report_skips_credentialed_checks_when_credentials_missing(monkeypatch) -> None:
    def fake_request(method: str, url: str, **kwargs):
        if url.endswith("/health") or url.endswith("/meta/version"):
            return mod.HttpResult(200, "{}", {})
        if url.endswith("/docs") or url.endswith("/openapi.json"):
            return mod.HttpResult(404, "", {})
        if url.endswith("/impact/manifest"):
            return mod.HttpResult(426, "", {})
        if url.endswith("/auth/me"):
            return mod.HttpResult(401, "", {})
        if url.endswith("/auth/login"):
            return mod.HttpResult(
                429
                if str(kwargs["json_body"]["username"]).startswith("phase9-smoke-invalid")
                else 401,
                "",
                {},
            )
        raise AssertionError(url)

    monkeypatch.setattr(mod, "_request", fake_request)

    report = mod.build_smoke_report(
        base_url="https://srv/business-api",
        target="prod",
        admin_username="",
        admin_password="",
        editor_username="",
        editor_password="",
        client_version="2.2.0",
        invalid_login_limit=1,
        ssl_context=None,
    )

    names = {check.name: check for check in report.checks}
    assert names["login:admin"].status == "skip"
    assert names["login:editor"].status == "skip"
    assert names["write:diagnostics"].status == "skip"


def test_build_smoke_report_can_skip_credentialed_checks_even_when_credentials_exist(
    monkeypatch,
) -> None:
    login_bodies: list[dict[str, object]] = []

    def fake_request(method: str, url: str, **kwargs):
        if url.endswith("/health") or url.endswith("/meta/version"):
            return mod.HttpResult(200, "{}", {})
        if url.endswith("/docs") or url.endswith("/openapi.json"):
            return mod.HttpResult(404, "", {})
        if url.endswith("/impact/manifest"):
            return mod.HttpResult(426, "", {})
        if url.endswith("/auth/me"):
            return mod.HttpResult(401, "", {})
        if url.endswith("/auth/login"):
            login_bodies.append(dict(kwargs["json_body"]))
            return mod.HttpResult(429, "", {})
        raise AssertionError(url)

    monkeypatch.setattr(mod, "_request", fake_request)

    report = mod.build_smoke_report(
        base_url="https://srv/business-api",
        target="prod",
        admin_username="admin",
        admin_password="admin-pass",
        editor_username="editor",
        editor_password="editor-pass",
        client_version="2.2.0",
        invalid_login_limit=1,
        ssl_context=None,
        skip_credentialed=True,
    )

    names = {check.name: check for check in report.checks}
    assert len(login_bodies) == 1
    assert str(login_bodies[0]["username"]).startswith("phase9-smoke-invalid")
    assert login_bodies[0]["password"] == "bad-password"
    assert names["login:admin"].status == "skip"
    assert names["login:editor"].status == "skip"


def test_build_smoke_report_can_skip_lockout_check(monkeypatch) -> None:
    login_bodies: list[dict[str, object]] = []

    def fake_request(method: str, url: str, **kwargs):
        if url.endswith("/health") or url.endswith("/meta/version"):
            return mod.HttpResult(200, "{}", {})
        if url.endswith("/docs") or url.endswith("/openapi.json"):
            return mod.HttpResult(404, "", {})
        if url.endswith("/impact/manifest"):
            return mod.HttpResult(426, "", {})
        if url.endswith("/auth/me"):
            return mod.HttpResult(401, "", {})
        if url.endswith("/auth/login"):
            login_bodies.append(dict(kwargs["json_body"]))
            return mod.HttpResult(200, '{"access_token":"token"}', {})
        raise AssertionError(url)

    monkeypatch.setattr(mod, "_request", fake_request)

    report = mod.build_smoke_report(
        base_url="https://srv/business-api",
        target="prod",
        admin_username="",
        admin_password="",
        editor_username="",
        editor_password="",
        client_version="2.2.0",
        invalid_login_limit=1,
        ssl_context=None,
        skip_lockout_check=True,
    )

    names = {check.name: check for check in report.checks}
    assert login_bodies == []
    assert names["security:invalid_login_lockout"].status == "skip"


def test_write_report_outputs_json(tmp_path: Path) -> None:
    report = mod.SmokeReport(
        generated_at="2026-07-07T00:00:00+00:00",
        target="staging",
        base_url="https://srv/business-api",
        checks=(mod.SmokeCheck(name="public:health", status="pass", detail="ok"),),
        blocking_failures=(),
        ready=True,
        admin_username="admin",
        editor_username="editor",
        full_entry_smoke={
            "urls": {},
            "results": {},
            "observed_at": "2026-07-07T00:00:00+00:00",
            "system_public_ca": True,
            "hostname_verified": True,
        },
    )

    output = mod.write_report(report, output_path=tmp_path / "smoke.json")

    assert output.is_file()
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["target"] == "staging"
    assert payload["checks"][0]["name"] == "public:health"


def test_write_release_report_binds_complete_business_identity(tmp_path: Path) -> None:
    archive = tmp_path / "source.tar"
    archive.write_bytes(b"source")
    binding = {
        "release_version": "2.2.2",
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_path": str(archive.resolve()),
        "source_archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "migration_ledger_hash": "c" * 64,
        "canonical_snapshot_sha256": "d" * 64,
        "fixture_manifest_sha256": "e" * 64,
        "runtime_manifest_sha256": "f" * 64,
        "oracle_profile_hash": "1" * 64,
        "database_fingerprint": "2" * 64,
    }
    scenario = tmp_path / "scenario.json"
    scenario.write_text(json.dumps({"release_identity": binding}), encoding="utf-8")
    report = _formal_report()

    output = mod.write_release_report(
        report,
        output_path=tmp_path / "production-smoke.json",
        business_scenario_path=scenario,
    )

    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["binding"] == binding
    assert payload["evidence_type"] == "production_smoke"
    assert payload["ready"] is True
    assert payload["artifacts"][0]["label"] == "production_smoke_machine_result"
    machine = json.loads(Path(payload["artifacts"][0]["path"]).read_text(encoding="utf-8"))
    assert machine["formal_validation"]["passed"] is True


def test_successor_smoke_inputs_are_validated_by_release_tail(
    tmp_path: Path,
) -> None:
    files = _strict_signed_build_and_deploy(tmp_path)

    loaded = mod._load_product_recovery_inputs(
        signed_build_manifest_path=files["signed"],
        deploy_receipt_path=files["deploy"],
    )

    assert loaded["binding"] == files["binding"]
    assert loaded["asset_set_sha256"] == files["asset_set_sha256"]
    assert loaded["signed_build"]["release_version"] == RECOVERY_RELEASE_VERSION
    assert loaded["signed_build"]["previous_feed"]["bytes"] > 0
    assert loaded["deploy"]["schema"] == "costflow.product_recovery_deploy.v1"
    archive = Path(loaded["binding"]["source_archive_path"])
    assert archive.name == f"CostFlow-{RECOVERY_RELEASE_VERSION}-source.zip"
    assert archive.read_bytes() == f"exact {RECOVERY_RELEASE_VERSION} source".encode()


@pytest.mark.parametrize("role", ["signed", "deploy"])
@pytest.mark.parametrize("version", ["2.4.7-rc.1", "2.4.5", "99.0.0"],
                         ids=["current-candidate", "rollback", "unselected-release"])
def test_recovery_inputs_reject_a_version_outside_the_selected_release(tmp_path, role, version):
    files = _strict_signed_build_and_deploy(tmp_path)
    path = files[role]
    payload = json.loads(path.read_text())
    payload["release_version"] = version
    path.write_text(json.dumps(payload), encoding="utf-8")
    label = "signed build" if role == "signed" else "deploy evidence"
    with pytest.raises(ValueError, match=rf"^{label} release_version must equal 2\.4\.6$"):
        mod._load_product_recovery_inputs(
            signed_build_manifest_path=files["signed"],
            deploy_receipt_path=files["deploy"],
        )


@pytest.mark.parametrize("version", ["2.4.7-rc.1", "2.4.5", "99.0.0"],
                         ids=["current-candidate", "rollback", "unselected-release"])
def test_recovery_cli_rejects_unselected_versions_before_inputs_or_network(
        tmp_path, monkeypatch, capsys, version):
    monkeypatch.setattr(mod, "_parse_env", lambda _path: pytest.fail("Unselected release read env"))
    monkeypatch.setattr(mod, "_load_product_recovery_inputs",
                        lambda **_kwargs: pytest.fail("Unselected release loaded signing inputs"))
    monkeypatch.setattr(mod, "_cloud_ssl_context", lambda: pytest.fail("Unselected release set up TLS"))
    output = tmp_path / "smoke.json"
    with pytest.raises(SystemExit) as raised:
        mod.main(["--release-version", version, "--json-out", str(output)])
    assert raised.value.code == 2
    assert "invalid choice" in capsys.readouterr().err
    assert not output.exists()


def test_product_recovery_smoke_report_is_tail_compatible(
    tmp_path: Path,
) -> None:
    files = _strict_signed_build_and_deploy(tmp_path)
    output = mod.write_product_recovery_report(
        _formal_report(),
        output_path=tmp_path / f"production-smoke-{RECOVERY_RELEASE_VERSION}.json",
        signed_build_manifest_path=files["signed"],
        deploy_receipt_path=files["deploy"],
    )

    payload = json.loads(output.read_text(encoding="utf-8"))
    descriptor = mod.release_226_tail._validate_phase(
        output,
        phase="smoke",
        binding=files["binding"],
        asset_set_sha256=files["asset_set_sha256"],
    )
    assert descriptor["schema"] == "costflow.product_recovery_smoke.v1"
    assert payload["release_version"] == descriptor["release_version"] == RECOVERY_RELEASE_VERSION
    assert payload["machine_artifact"]["bytes"] > 0
    assert payload["full_entry_smoke"]["hostname_verified"] is True


def test_successor_main_requires_signed_build_and_deploy_before_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setattr(mod, "_parse_env", lambda _path: {})
    monkeypatch.setattr(
        mod,
        "_cloud_ssl_context",
        lambda: (_ for _ in ()).throw(AssertionError("network setup must not run")),
    )

    with pytest.raises(SystemExit) as raised:
        mod.main(
            [
                "--release-version",
                RECOVERY_RELEASE_VERSION,
                "--target",
                "prod",
                "--base-url",
                "https://api.costflowx.com/business-api",
                "--json-out",
                str(tmp_path / "smoke.json"),
            ]
        )

    assert raised.value.code == 2
    assert (
        f"release {RECOVERY_RELEASE_VERSION} requires --signed-build-manifest and --deploy-receipt"
        in capsys.readouterr().err
    )
    assert not (tmp_path / "smoke.json").exists()


def test_successor_main_validates_release_chain_before_smoke_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    signed = tmp_path / "signed.json"
    deploy_receipt = tmp_path / "deploy.json"
    signed.write_text("{}\n", encoding="utf-8")
    deploy_receipt.write_text("{}\n", encoding="utf-8")
    inputs = {
        "signed_build": {"path": str(signed.resolve())},
        "deploy": {"path": str(deploy_receipt.resolve())},
        "binding": _recovery_release_binding(tmp_path),
        "asset_set_sha256": SUCCESSOR_ASSET_SET_SHA256,
    }
    events: list[str] = []
    client_versions: list[str] = []
    monkeypatch.setattr(
        mod,
        "_parse_env",
        lambda _path: {
            "PHASE9_ADMIN_USERNAME": "admin",
            "PHASE9_ADMIN_RESET_PASSWORD": "admin-password",
            "PHASE9_TEST_EDITOR_USERNAME": "editor",
            "PHASE9_TEST_EDITOR_PASSWORD": "editor-password",
        },
    )
    monkeypatch.setattr(
        mod,
        "_load_product_recovery_inputs",
        lambda **_kwargs: events.append("validate") or inputs,
    )

    class Context:
        check_hostname = True

    monkeypatch.setattr(
        mod,
        "_cloud_ssl_context",
        lambda: events.append("ssl") or Context(),
    )
    def smoke(**kwargs):
        events.append("smoke")
        client_versions.append(kwargs["client_version"])
        return _formal_report()

    monkeypatch.setattr(mod, "build_smoke_report", smoke)
    output = tmp_path / "smoke-226.json"

    assert (
        mod.main(
            [
                "--release-version",
                RECOVERY_RELEASE_VERSION,
                "--target",
                "prod",
                "--base-url",
                "https://api.costflowx.com/business-api",
                "--signed-build-manifest",
                str(signed),
                "--deploy-receipt",
                str(deploy_receipt),
                "--json-out",
                str(output),
            ]
        )
        == 0
    )
    assert events[:3] == ["validate", "ssl", "smoke"]
    assert events[-1] == "validate"
    assert client_versions == [__version__]
    assert json.loads(output.read_text(encoding="utf-8"))["release_version"] == RECOVERY_RELEASE_VERSION


def test_write_release_report_marks_skipped_formal_check_red(tmp_path: Path) -> None:
    archive = tmp_path / "source.tar"
    archive.write_bytes(b"source")
    binding = {
        "release_version": "2.2.2",
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_path": str(archive.resolve()),
        "source_archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "migration_ledger_hash": "c" * 64,
        "canonical_snapshot_sha256": "d" * 64,
        "fixture_manifest_sha256": "e" * 64,
        "runtime_manifest_sha256": "f" * 64,
        "oracle_profile_hash": "1" * 64,
        "database_fingerprint": "2" * 64,
    }
    scenario = tmp_path / "scenario.json"
    scenario.write_text(json.dumps({"release_identity": binding}), encoding="utf-8")
    report = _formal_report()
    checks = list(report.checks)
    index = next(index for index, check in enumerate(checks) if check.name == "write:diagnostics")
    checks[index] = mod.SmokeCheck(
        name="write:diagnostics",
        status="skip",
        detail="skipped",
    )
    report = replace(report, checks=tuple(checks))

    output = mod.write_release_report(
        report,
        output_path=tmp_path / "production-smoke.json",
        business_scenario_path=scenario,
    )

    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["ready"] is False
    assert payload["terminal_status"] == "failed"
    assert any("write:diagnostics" in item for item in payload["blocking_failures"])


def test_formal_main_rejects_missing_credentials_before_network(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(mod, "_parse_env", lambda _path: {})
    monkeypatch.setattr(
        mod,
        "_cloud_ssl_context",
        lambda: (_ for _ in ()).throw(AssertionError("network setup must not run")),
    )

    with pytest.raises(SystemExit) as raised:
        mod.main(
            [
                "--target",
                "prod",
                "--base-url",
                "https://api.costflowx.com/business-api",
                "--business-scenario",
                str(tmp_path / "scenario.json"),
                "--json-out",
                str(tmp_path / "smoke.json"),
            ]
        )

    assert raised.value.code == 2
    assert not (tmp_path / "smoke.json").exists()


def test_main_returns_nonzero_when_any_blocking_smoke_check_fails(
    tmp_path: Path, monkeypatch
) -> None:
    report = mod.SmokeReport(
        generated_at="2026-07-07T00:00:00+00:00",
        target="prod",
        base_url="https://api.costflowx.com/business-api",
        checks=(
            mod.SmokeCheck(
                name="entry:ai_gateway",
                status="fail",
                detail="observed 503",
                status_code=503,
                expected="200",
            ),
        ),
        blocking_failures=("entry:ai_gateway",),
        ready=False,
        admin_username="",
        editor_username="",
        full_entry_smoke={
            "urls": mod.DOMAIN_HEALTH_URLS,
            "results": {
                name: {
                    "url": url,
                    "status_code": 503 if name == "ai_gateway" else 200,
                    "passed": name != "ai_gateway",
                }
                for name, url in mod.DOMAIN_HEALTH_URLS.items()
            },
            "observed_at": "2026-07-07T00:00:00+00:00",
            "system_public_ca": True,
            "hostname_verified": True,
        },
    )
    monkeypatch.setattr(mod, "_parse_env", lambda _path: {})
    monkeypatch.setattr(mod, "_cloud_ssl_context", lambda: None)
    monkeypatch.setattr(mod, "build_smoke_report", lambda **_kwargs: report)

    result = mod.main(
        [
            "--base-url",
            "https://api.costflowx.com/business-api",
            "--json-out",
            str(tmp_path / "smoke.json"),
        ]
    )

    assert result == 1
