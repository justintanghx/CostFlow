from __future__ import annotations

import base64
import hashlib
import json
import os
import shlex
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from production_capacity_fixture import with_capacity

from costflow import __version__ as CLIENT_RELEASE_VERSION

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_business_api_deploy as deploy  # noqa: E402
import production_deploy_gate as deploy_gate  # noqa: E402
from phase9_business_api_deploy import (  # noqa: E402
    _compose_patched,
    _deploy_env_updates,
    _kong_patched,
    _mask_sensitive_diff,
    _upsert_env_lines,
)


def _real_bash_command(*arguments: str) -> list[str]:
    # Hosted Windows has Git Bash but no initialized WSL distribution.
    # Keep the operated WSL path locally unless an actual shell is specified.
    configured = os.environ.get("COSTFLOW_TEST_BASH", "")
    if configured:
        assert Path(configured).is_file(), "Configured real Bash executable is missing"
        return [configured, *arguments]
    prefix = ["wsl.exe", "-e", "bash"] if sys.platform == "win32" else ["bash"]
    return [*prefix, *arguments]


# This file exercises the already deployed server migration/release chain. Its
# 2.4.6/2.4.5 pair is independent of the current desktop hotfix version and is
# pinned independently of the controller under test so stale code fails closed.
# The fixed 059 helper retains its historical previous-process cases.
RELEASE_VERSION = "2.4.6"
PREVIOUS_VERSION = "2.4.5"


@pytest.fixture(scope="module", autouse=True)
def _release_controller_matches_fixture_contract():
    # Desktop releases advance independently of this frozen server controller.
    # Bind the desktop identity to its reviewed release manifest, not an old hotfix.
    manifest = json.loads(
        (ROOT / "docs" / "releases" / f"{CLIENT_RELEASE_VERSION}.json").read_text(encoding="utf-8")
    )
    assert manifest["version"] == CLIENT_RELEASE_VERSION
    assert deploy.release_226_tail.RELEASE_VERSION == RELEASE_VERSION, (
        "server release controller must match the deployed server contract"
    )
    assert deploy.release_226_tail.PREVIOUS_VERSION == PREVIOUS_VERSION, (
        "server release controller must match its own previous version"
    )

CURRENT_IMAGE = "sha256:" + "a" * 64
ROLLBACK_IMAGE = "sha256:" + "b" * 64
CANDIDATE_IMAGE = "sha256:" + "c" * 64
TEST_COMPOSE_CHAIN = [
    "/srv/supabase/docker/docker-compose.yml",
    "/srv/costflow-224-efd4a659/server-e4c0fc00.override.yml",
    "/srv/costflow-224-9c638341/server-9c638341.override.yml",
    "/srv/costflow-224-52787d37/server-52787d37.override.yml",
    # The released 2.3.4 image-only override is a genuine JSON Compose file.
    "/srv/costflow-234-c2f889cb/business-image-only.override.json",
]
TEST_DEPLOYED_CHAIN = [*TEST_COMPOSE_CHAIN, "/srv/supabase/docker/.costflow-rollback/current/candidate.override.yml"]
BACKUP_TARGET = "9" * 64
SUCCESSOR_ASSET_SET_SHA256 = "8" * 64
SUCCESSOR_DESTINATION = {
    "provider": "tencent-cos",
    "environment": "production",
    "bucket": "costflow-1443255891",
    "region": "ap-shanghai",
    "prefix": "costflow/velopack",
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("privileged_ok", [True, False])
def test_protected_compose_read_keeps_validation_on_privilege_fallback(privileged_ok):
    path = "/srv/old release/compose.json"
    calls = []

    def run_ssh(values, command, **kwargs):
        calls.append(command)
        if len(calls) == 1 or not privileged_ok:
            return subprocess.CompletedProcess([], 1, "", "Permission denied")
        return subprocess.CompletedProcess([], 0, f"42\n{'a' * 64}  {path}\n", "")

    if privileged_ok:
        assert deploy._read_compose_descriptor({}, path, run_ssh=run_ssh) == {
            "path": path, "bytes": 42, "sha256": "a" * 64,
        }
    else:
        with pytest.raises(RuntimeError, match="readback is incomplete"):
            deploy._read_compose_descriptor({}, path, run_ssh=run_ssh)
    # Privilege changes only who reads; the regular-file/non-symlink/hash checks
    # are the exact original command, including quoted paths containing spaces.
    assert shlex.split(calls[1]) == ["sudo", "-n", "sh", "-c", calls[0]]


@pytest.mark.parametrize("privileged_ok", [True, False])
def test_protected_backup_copy_fails_closed_if_elevated_read_fails(monkeypatch, privileged_ok):
    calls = []

    def run_ssh(values, command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(
            [], 0 if len(calls) == 2 and privileged_ok else 1, "", "Permission denied",
        )

    monkeypatch.setattr(deploy, "_ssh", run_ssh)
    if privileged_ok:
        deploy._copy_remote_file({}, "/srv/root-only/config", "/srv/operator/backup")
    else:
        with pytest.raises(RuntimeError, match="Permission denied"):
            deploy._copy_remote_file({}, "/srv/root-only/config", "/srv/operator/backup")
    assert len(calls) == 2


def test_rollback_archive_refuses_existing_first_backup_in_real_shell(tmp_path, monkeypatch):
    (tmp_path / "business_api").mkdir()
    (tmp_path / "business_api" / "source.py").write_text("retained source")
    stamp = datetime(2026, 9, 27, 15, 0, tzinfo=UTC)
    backup = tmp_path / ".costflow-rollback" / "business-api-20260927T150000Z"
    backup.mkdir(parents=True)
    archive = backup / "business_api.before.tar.gz"
    archive.write_bytes(b"existing recovery point must survive")
    root = tmp_path.as_posix()
    if sys.platform == "win32" and not os.environ.get("COSTFLOW_TEST_BASH"):
        root = "/mnt/" + root[0].lower() + root[2:]

    def run_ssh(values, command, **kwargs):
        return subprocess.run(
            _real_bash_command("-c", command), capture_output=True,
            text=True, encoding="utf-8", errors="replace",
        )

    monkeypatch.setattr(deploy, "_ssh", run_ssh)
    with pytest.raises(RuntimeError):
        deploy._preserve_remote_rollback_bundle({}, {"server_dir": root}, generated_at=stamp)
    assert archive.read_bytes() == b"existing recovery point must survive"


@pytest.mark.parametrize("identity_drift", [False, True])
def test_database_client_action_ignores_only_blank_fallback_lines(tmp_path, identity_drift):
    state = tmp_path / "running.txt"
    state.write_text("true\n")
    state_path = state.as_posix()
    if sys.platform == "win32" and not os.environ.get("COSTFLOW_TEST_BASH"):
        state_path = "/mnt/" + state_path[0].lower() + state_path[2:]
    client = {"id": "a" * 64, "name": "/probe", "image": "sha256:" + "b" * 64}
    observed = "|".join(client[key] for key in ("id", "name", "image"))
    if identity_drift:
        observed += "-drift"
    script = f"""
state_file={shlex.quote(state_path)}
docker() {{ printf '\\n'; return 1; }}
sudo() {{
 shift; shift
 if [ "$1" = inspect ]; then
   if [ "$3" = '{{{{.State.Running}}}}' ]; then cat "$state_file"
   else printf '%s\\n' {shlex.quote(observed)}; fi
 elif [ "$1" = stop ]; then printf 'false\\n' > "$state_file"
 else return 91; fi
}}
{deploy._database_clients_action_command([client], 'stop')}
"""
    result = subprocess.run(
        _real_bash_command("-s"), input=script.encode("utf-8"), capture_output=True,
    )
    assert (result.returncode == 0) is not identity_drift
    assert state.read_text().strip() == ("true" if identity_drift else "false")


def test_long_ssh_command_reaches_real_shell_through_binary_stdin(monkeypatch):
    # Replace only the remote transport with the real local Bash process. This
    # still crosses Windows CreateProcess with a command larger than its limit.
    shell = _real_bash_command()
    monkeypatch.setattr(
        deploy, "_ssh_base", lambda values: [*shell, "-c", 'exec "$BASH" -s', "local-ssh"],
    )
    payload = "x" * 70000
    command = f"value='{payload}'\ntest ${{#value}} -eq 70000\nprintf 'long-command-ready\\n'"
    result = deploy._ssh({}, command)
    assert result.returncode == 0
    assert result.stdout == "long-command-ready\n"


def _successor_binding(tmp_path: Path) -> dict[str, str]:
    archive = tmp_path / f"CostFlow-{RELEASE_VERSION}-source.zip"
    if not archive.exists():
        archive.write_bytes(f"exact {RELEASE_VERSION} source".encode())
    return {
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_path": str(archive.resolve()),
        "source_archive_sha256": _sha256(archive),
    }


def _successor_floor_chain(tmp_path: Path) -> dict[str, object]:
    binding = _successor_binding(tmp_path)
    canary = tmp_path / "post-promotion-canary.json"
    if not canary.exists():
        canary.write_text("{}\n", encoding="utf-8")
    return {
        "signed_build": {
            "path": str((tmp_path / "signed-build.json").resolve()),
            "schema": "costflow.product_recovery_signed_build.v1",
        },
        "binding": binding,
        "asset_set_sha256": SUCCESSOR_ASSET_SET_SHA256,
        "prepared": {
            "binding": binding,
            "asset_set_sha256": SUCCESSOR_ASSET_SET_SHA256,
            "feed": {"sha256": "b" * 64},
        },
        "feed_receipt": {"feed_readback": {"release_version": RELEASE_VERSION}},
        "feed_descriptor": {
            "path": str((tmp_path / "feed-readback.json").resolve()),
            "bytes": 1,
            "sha256": "c" * 64,
        },
        "canary_descriptor": {
            "path": str(canary.resolve()),
            "bytes": canary.stat().st_size,
            "sha256": _sha256(canary),
        },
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


def _strict_product_recovery_floor_files(tmp_path: Path) -> dict[str, object]:
    from test_release_226_tail import _package_bytes, _shipping_canary_payload

    binding = _successor_binding(tmp_path)
    gate = tmp_path / "full-gate.json"
    gate.write_text('{"terminal_status":"passed"}\n', encoding="utf-8")
    baseline_bytes = _package_bytes(f"baseline-full-{PREVIOUS_VERSION}".encode())
    full_bytes = _package_bytes(f"full-package-{RELEASE_VERSION}".encode())
    delta_bytes = f"delta-package-{RELEASE_VERSION}".encode()
    baseline_remote_name = (
        f"CostFlow-{PREVIOUS_VERSION}-{hashlib.sha256(baseline_bytes).hexdigest()[:12]}-full.nupkg"
    )
    full_name = (
        f"CostFlow-{RELEASE_VERSION}-{hashlib.sha256(full_bytes).hexdigest()[:12]}-full.nupkg"
    )
    delta_name = (
        f"CostFlow-{RELEASE_VERSION}-{hashlib.sha256(delta_bytes).hexdigest()[:12]}-delta.nupkg"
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
            version=RELEASE_VERSION,
            package_type="Full",
            name=full_name,
            content=full_bytes,
        ),
        _release_feed_row(
            version=RELEASE_VERSION,
            package_type="Delta",
            name=delta_name,
            content=delta_bytes,
        ),
        *previous_rows,
    ]
    feed_bytes = (json.dumps({"Assets": feed_rows}, separators=(",", ":")) + "\n").encode()
    asset_specs = [
        ("setup", f"CostFlow-win-Setup-{RELEASE_VERSION}.exe", f"setup-{RELEASE_VERSION}".encode()),
        ("portable", f"CostFlow-win-Portable-{RELEASE_VERSION}.zip", f"portable-{RELEASE_VERSION}".encode()),
        ("full_setup", f"CostFlow-Full-Setup-{RELEASE_VERSION}.exe", f"full-setup-{RELEASE_VERSION}".encode()),
        ("baseline_full_nupkg", f"CostFlow-{PREVIOUS_VERSION}-full.nupkg", baseline_bytes),
        ("full_nupkg", full_name, full_bytes),
        ("delta_nupkg", delta_name, delta_bytes),
        ("feed", "releases.win.json", feed_bytes),
    ]
    assets: list[dict[str, object]] = []
    for label, name, content in asset_specs:
        path = tmp_path / name
        path.write_bytes(content)
        assets.append(
            {
                "label": label,
                "path": str(path.resolve()),
                "bytes": path.stat().st_size,
                "sha256": _sha256(path),
            }
        )
    signed_path = tmp_path / f"signed-build-{RELEASE_VERSION}.json"
    signed_path.write_text(
        json.dumps(
            {
                "schema": "costflow.product_recovery_signed_build.v1",
                "ready": True,
                "release_version": RELEASE_VERSION,
                "binding": binding,
                "signer_thumbprint": "c" * 40,
                "full_gate": {
                    "status": "passed",
                    "path": str(gate.resolve()),
                    "sha256": _sha256(gate),
                },
                "previous_feed": {
                    "path": str(previous_feed.resolve()),
                    "bytes": previous_feed.stat().st_size,
                    "sha256": _sha256(previous_feed),
                },
                "assets": assets,
                "remote_writes": False,
                "pfx_used": False,
            }
        ),
        encoding="utf-8",
    )
    _signed, normalized_binding, _normalized_assets, asset_set_sha256 = (
        deploy.release_226_tail._validate_signed_build(signed_path)
    )
    deploy_path = tmp_path / f"deploy-{RELEASE_VERSION}.json"
    smoke_path = tmp_path / f"smoke-{RELEASE_VERSION}.json"
    for phase, path in (("deploy", deploy_path), ("smoke", smoke_path)):
        path.write_text(
            json.dumps(
                {
                    "schema": f"costflow.product_recovery_{phase}.v1",
                    "ready": True,
                    "terminal_status": "passed",
                    "release_version": RELEASE_VERSION,
                    "binding": normalized_binding,
                    "asset_set_sha256": asset_set_sha256,
                }
            ),
            encoding="utf-8",
        )
    baseline_path = tmp_path / f"feed-baseline-{RELEASE_VERSION}.json"
    baseline_path.write_text(
        json.dumps(
            {
                "schema": "costflow.product_recovery_feed_baseline.v1",
                "ready": True,
                "terminal_status": "passed",
                "release_version": RELEASE_VERSION,
                "previous_release_version": PREVIOUS_VERSION,
                "binding": normalized_binding,
                "asset_set_sha256": asset_set_sha256,
                "destination": SUCCESSOR_DESTINATION,
                "remote_key": "costflow/velopack/releases.win.json",
                "feed_bytes": previous_feed.stat().st_size,
                "feed_sha256": _sha256(previous_feed),
                "cache_bypassed": True,
                "verified_at": "2026-09-03T00:00:00+00:00",
                "baseline_full_nupkg": {
                    "name": baseline_remote_name,
                    "remote_key": f"costflow/velopack/{baseline_remote_name}",
                    "bytes": len(baseline_bytes),
                    "sha256": hashlib.sha256(baseline_bytes).hexdigest(),
                    "cache_bypassed": True,
                    "verified_at": "2026-09-03T00:00:01+00:00",
                },
                "remote_writes": False,
            }
        ),
        encoding="utf-8",
    )
    prepared_path = tmp_path / f"prepared-{RELEASE_VERSION}.json"
    prepared = deploy.release_226_tail.prepare_promotion(
        signed_build_path=signed_path,
        deploy_path=deploy_path,
        smoke_path=smoke_path,
        feed_baseline_path=baseline_path,
        output_path=prepared_path,
    )
    public_origin = "https://costflow-1443255891.cos.ap-shanghai.myqcloud.com"
    readbacks = []
    for asset in prepared["assets"]:
        is_feed = asset["name"] == "releases.win.json"
        readbacks.append(
            {
                "name": asset["name"],
                "remote_key": f"costflow/velopack/{asset['name']}",
                "bytes": asset["bytes"],
                "sha256": asset["sha256"],
                "cache_bypassed": True,
                "public_url_origin": public_origin,
                "cache_control": (
                    "no-cache, no-store, max-age=0"
                    if is_feed
                    else "public, max-age=31536000, immutable"
                ),
                "verified_at": "2026-09-03T00:02:00+00:00",
            }
        )
    feed_readback = readbacks[-1]
    feed_receipt_path = tmp_path / f"feed-readback-{RELEASE_VERSION}.json"
    feed_receipt_path.write_text(
        json.dumps(
            {
                "schema": "costflow.product_recovery_feed_readback.v1",
                "ready": True,
                "promotion_lock": {
                    "remote_key": "costflow/velopack/release-promotion.lock.json",
                    "release_state": "released",
                    "owner": {
                        "schema": "costflow.release_promotion_lock.v1",
                        "nonce": "1" * 32,
                        "binding": normalized_binding,
                        "destination": SUCCESSOR_DESTINATION,
                        "prepared_manifest_sha256": deploy.release_226_tail._file_descriptor(prepared_path)["sha256"],
                        "previous_feed_sha256": prepared["expected_previous_feed_sha256"],
                        "target_feed_sha256": feed_readback["sha256"],
                    },
                },
                "release_version": RELEASE_VERSION,
                "binding": normalized_binding,
                "asset_set_sha256": asset_set_sha256,
                "prepared_manifest": deploy.release_226_tail._file_descriptor(
                    prepared_path
                ),
                "destination": SUCCESSOR_DESTINATION,
                "feed_published_last": True,
                "upload_order": prepared["upload_order"],
                "asset_readbacks": readbacks,
                "feed_readback": {
                    "release_version": RELEASE_VERSION,
                    **{
                        key: feed_readback[key]
                        for key in (
                            "remote_key",
                            "bytes",
                            "sha256",
                            "cache_bypassed",
                            "public_url_origin",
                            "cache_control",
                            "verified_at",
                        )
                    },
                    "download_ready": True,
                },
            }
        ),
        encoding="utf-8",
    )
    canary_path = tmp_path / f"post-promotion-canary-{RELEASE_VERSION}.json"
    canary_path.write_text(
        json.dumps(_shipping_canary_payload(tmp_path, prepared)),
        encoding="utf-8",
    )
    return {
        "signed": signed_path,
        "prepared": prepared_path,
        "prepared_payload": prepared,
        "feed": feed_receipt_path,
        "canary": canary_path,
        "binding": normalized_binding,
        "asset_set_sha256": asset_set_sha256,
    }


def test_successor_signed_build_validation_binds_clean_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = tmp_path / "signed-build.json"
    manifest.write_text("{}\n", encoding="utf-8")
    binding = _successor_binding(tmp_path)
    signed = {"path": str(manifest.resolve()), "schema": "signed"}
    monkeypatch.setattr(
        deploy.release_226_tail,
        "_validate_signed_build",
        lambda _path: (signed, binding, [], SUCCESSOR_ASSET_SET_SHA256),
    )

    def clean_git(args: list[str]) -> str:
        return {
            ("rev-parse", "HEAD"): binding["commit"],
            ("rev-parse", "HEAD^{tree}"): binding["tree"],
            ("status", "--porcelain"): "",
        }[tuple(args)]

    loaded = deploy._load_product_recovery_signed_build(
        manifest,
        git_output=clean_git,
    )
    assert loaded == {
        "signed_build": signed,
        "binding": binding,
        "asset_set_sha256": SUCCESSOR_ASSET_SET_SHA256,
    }

    with pytest.raises(ValueError, match="clean exact-H checkout"):
        deploy._load_product_recovery_signed_build(
            manifest,
            git_output=lambda args: (
                " M tracked.py" if args == ["status", "--porcelain"] else clean_git(args)
            ),
        )


def test_product_recovery_deploy_receipt_is_tail_compatible(tmp_path: Path) -> None:
    binding = _successor_binding(tmp_path)
    backup = tmp_path / "backup.json"
    rollback = tmp_path / "rollback.json"
    backup.write_text("{}\n", encoding="utf-8")
    rollback.write_text("{}\n", encoding="utf-8")
    payload = deploy._product_recovery_deploy_report(
        generated_at="2026-09-03T02:00:00+00:00",
        binding=binding,
        asset_set_sha256=SUCCESSOR_ASSET_SET_SHA256,
        signed_build={"path": "signed-build.json"},
        target="prod",
        steps=[deploy._step("deploy", "pass", "ok")],
        plan={"schema": deploy.DEPLOY_PLAN_SCHEMA},
        deployment_readback={
            "services": {"business_api": {"running": True}},
            "production_prewrite_backup": {
                "path": str(backup.resolve()),
                "size": backup.stat().st_size,
                "sha256": _sha256(backup),
            },
        },
        rollback_report={
            "schema": deploy.ROLLBACK_SCHEMA,
            "ready": True,
            "path": str(rollback.resolve()),
            "sha256": _sha256(rollback),
        },
    )
    receipt = tmp_path / "deploy-receipt.json"
    receipt.write_text(json.dumps(payload), encoding="utf-8")

    descriptor = deploy.release_226_tail._validate_phase(
        receipt,
        phase="deploy",
        binding=binding,
        asset_set_sha256=SUCCESSOR_ASSET_SET_SHA256,
    )
    assert descriptor["schema"] == "costflow.product_recovery_deploy.v1"
    assert payload["deployment_readback"]["services"]["business_api"]["running"] is True


@pytest.mark.parametrize("candidate_profile", [None, deploy.CANDIDATE_059_PROFILE])
def test_successor_apply_cli_uses_signed_manifest_and_passes_release_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, candidate_profile,
) -> None:
    binding = _successor_binding(tmp_path)
    signed = tmp_path / "signed-build.json"
    reopen = tmp_path / "reopen.json"
    rollback = tmp_path / "rollback.json"
    report_path = tmp_path / "deploy.json"
    signed.write_text("{}\n", encoding="utf-8")
    reopen.write_text("{}\n", encoding="utf-8")
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        deploy,
        "_parse_env",
        lambda _path: {
            "PHASE9_PROD_DB_DSN": "postgresql://prod",
            "PHASE9_OPERATOR_IDENTITY": "preserved-operator",
            "PHASE9_PUBLIC_8443_REOPEN_EVIDENCE": "C:/old-cutover/reopen.json",
        },
    )
    def validate_rollback_inputs(**kwargs):
        captured["rollback_inputs"] = kwargs
        return "run-226", "operator", reopen, rollback, {}

    monkeypatch.setattr(deploy, "_validate_apply_rollback_inputs", validate_rollback_inputs)
    monkeypatch.setattr(
        deploy,
        "_load_product_recovery_signed_build",
        lambda _path: {
            "signed_build": {"path": str(signed.resolve())},
            "binding": binding,
            "asset_set_sha256": SUCCESSOR_ASSET_SET_SHA256,
        },
    )
    plan = {
        "schema": deploy.DEPLOY_PLAN_SCHEMA,
        "env_changed": False,
        "compose_changed": False,
        "kong_changed": False,
    }
    monkeypatch.setattr(deploy, "build_plan", lambda *_args, **_kwargs: plan)

    def fake_apply(*_args, **kwargs):
        captured["values"] = dict(_args[0])
        captured.update(kwargs)
        rollback.write_text("{}\n", encoding="utf-8")
        backup = tmp_path / "backup.json"
        backup.write_text("{}\n", encoding="utf-8")
        return (
            [deploy._step("deploy", "pass", "ok")],
            {"schema": deploy.ROLLBACK_SCHEMA, "ready": True},
            {
                "services": {"business_api": {"running": True}},
                "production_prewrite_backup": {
                    "path": str(backup.resolve()),
                    "size": backup.stat().st_size,
                    "sha256": _sha256(backup),
                },
            },
        )

    monkeypatch.setattr(deploy, "apply_plan", fake_apply)

    assert (
        deploy.main(
            [
                *(["--candidate-migration-profile", candidate_profile,
                   "--expected-previous-release-version", "2.3.4"] if candidate_profile else []),
                "--path",
                str(tmp_path / "phase9.env"),
                "--release-version",
                RELEASE_VERSION,
                "--target",
                "prod",
                "--apply",
                "--business-image",
                CANDIDATE_IMAGE,
                "--provider-firewall-snapshot",
                str(reopen),
                "--expected-provider-firewall-snapshot-sha256",
                _sha256(reopen),
                "--signed-build-manifest",
                str(signed),
                "--json-out",
                str(report_path),
                "--rollback-evidence-out",
                str(rollback),
                "--expected-current-image-id",
                CURRENT_IMAGE,
                "--expected-rollback-image-id",
                ROLLBACK_IMAGE,
                "--expected-business-image-id",
                CANDIDATE_IMAGE,
                "--expected-business-current-image-id",
                CURRENT_IMAGE,
                "--expected-business-rollback-image-id",
                ROLLBACK_IMAGE,
                "--expected-production-deploy-gate-sha256",
                "1" * 64,
                "--expected-backup-target-sha256",
                "2" * 64,
            ]
        )
        == 0
    )

    payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert captured["release_version"] == RELEASE_VERSION
    assert captured["expected_business_current_image_id"] == CURRENT_IMAGE
    assert captured["expected_business_image_id"] == CANDIDATE_IMAGE
    assert captured["expected_business_rollback_image_id"] == ROLLBACK_IMAGE
    assert captured["provider_firewall_snapshot"] == reopen
    assert captured["public_8443_reopen_evidence"] is None
    assert captured["rollback_inputs"]["public_8443_reopen_evidence"] is None
    assert captured["values"] == {
        "PHASE9_PROD_DB_DSN": "postgresql://prod",
        "PHASE9_OPERATOR_IDENTITY": "preserved-operator",
        "PHASE9_PUBLIC_8443_REOPEN_EVIDENCE": "C:/old-cutover/reopen.json",
        "PHASE9_COSTFLOW_BUSINESS_IMAGE": CANDIDATE_IMAGE,
    }
    assert captured["release_source_binding"] == binding
    if candidate_profile:
        assert captured["candidate_migration_profile"] == deploy.CANDIDATE_059_PROFILE
        assert captured["expected_previous_release_version"] == "2.3.4"
        assert captured["signed_build_manifest_path"] == signed
    else:
        assert "candidate_migration_profile" not in captured
    assert payload["schema"] == "costflow.product_recovery_deploy.v1"
    assert payload["asset_set_sha256"] == SUCCESSOR_ASSET_SET_SHA256


@pytest.mark.parametrize("image", ["costflow/business:2.4.0", "latest", ""])
def test_business_image_cli_rejects_mutable_reference_before_any_remote_operation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, image: str
) -> None:
    env_path = tmp_path / "phase9.env"
    env_path.write_text("PHASE9_OPERATOR_IDENTITY=operator\n", encoding="utf-8")
    initial = env_path.read_bytes()

    def forbidden(*_args, **_kwargs):
        raise AssertionError("invalid image must fail before remote inspection or writes")

    monkeypatch.setattr(deploy, "_ssh", forbidden)
    monkeypatch.setattr(deploy, "_upload_text", forbidden)
    monkeypatch.setattr(deploy, "build_plan", forbidden)

    with pytest.raises(RuntimeError, match="immutable sha256 image reference"):
        deploy.main(["--path", str(env_path), "--apply", "--business-image", image])

    assert env_path.read_bytes() == initial


def _migration_ledger_stdout(
    contracts: tuple[dict[str, str], ...] | None = None,
) -> str:
    selected = contracts or deploy._migration_contracts()
    return "".join(
        f"{contract['version']}|{contract['filename']}|{contract['ledger_sha256']}\n"
        for contract in selected
    )


def _migration_schema_stdout(contracts=None) -> str:
    selected = contracts or deploy._migration_contracts()
    tokens = sorted(set().union(*(deploy._MIGRATION_SCHEMA_TOKENS[item["version"]] for item in selected)))
    if selected[0]["version"] in {"045", "059"}:
        return "\n".join(tokens) + "\n"
    return (
        "\n".join(tokens)
        + "\n"
        + "generated_definitions|"
        + json.dumps(deploy._MIGRATION_043_GENERATED_EXPRESSIONS, sort_keys=True)
        + "\nindex_definitions|"
        + json.dumps(deploy._MIGRATION_043_INDEX_DEFINITIONS, sort_keys=True)
        + "\n"
    )


def _vendor_upgrade_stdout(*, legacy_null_count: int = 0) -> str:
    return json.dumps(
        {
            "schema": "costflow.vendor_match_key_upgrade.v1",
            "algorithm": "python.str.casefold.v1",
            "batch_size": 1000,
            "legacy_null_count": legacy_null_count,
            "updated_count": legacy_null_count,
            "verified_row_count": 3,
            "remaining_null_count": 0,
            "mismatch_count": 0,
            "verification_sha256": "a" * 64,
            "resolution_coverage": {
                "active_identity_count": 3,
                "current_resolution_count": 3,
                "missing_resolution_count": 0,
                "duplicate_resolution_count": 0,
                "stale_batch_count": 0,
                "stale_revision_count": 0,
                "missing_match_key_count": 0,
                "authority": "active_leaf_source_identity",
                "verified": True,
            },
            "verified": True,
        }
    )


def _write_business_scenario(
    tmp_path: Path,
    *,
    archive: Path,
    commit: str,
    tree: str,
) -> tuple[Path, dict[str, str]]:
    binding = {
        "release_version": "2.2.2",
        "commit": commit,
        "tree": tree,
        "source_archive_path": str(archive.resolve()),
        "source_archive_sha256": _sha256(archive),
        "migration_ledger_hash": "c" * 64,
        "canonical_snapshot_sha256": "d" * 64,
        "fixture_manifest_sha256": "e" * 64,
        "runtime_manifest_sha256": "f" * 64,
        "oracle_profile_hash": "1" * 64,
        "database_fingerprint": "2" * 64,
    }
    path = tmp_path / "business-scenario.json"
    path.write_text(json.dumps({"release_identity": binding}), encoding="utf-8")
    return path, binding


def _write_production_backup_evidence(
    tmp_path: Path,
    *,
    binding: dict[str, str],
    release_version: str = "2.2.2",
    firewall_snapshot: Path | None = None,
) -> Path:
    path = tmp_path / "production-prewrite-backup.json"
    backups = {
        name: {
            "reference": f"immutable://costflow/{name}",
            "bytes": index + 1,
            "sha256": f"{index + 3:x}" * 64,
            "readback_verified": True,
        }
        for index, name in enumerate(sorted(deploy._PRODUCTION_BACKUP_COMPONENTS))
    }
    if firewall_snapshot is not None:
        backups["provider_firewall"] = {
            "reference": str(firewall_snapshot.resolve()),
            "bytes": firewall_snapshot.stat().st_size,
            "sha256": _sha256(firewall_snapshot),
            "readback_verified": True,
        }
    path.write_text(
        json.dumps(
            {
                "schema": deploy.PRODUCTION_PREWRITE_BACKUP_SCHEMA,
                "release_version": release_version,
                "binding": binding,
                "backups": backups,
                "production_identity_sha256": "a" * 64,
                "captured_at": "2026-07-14T01:30:00+00:00",
                "ready": True,
            }
        ),
        encoding="utf-8",
    )
    return path


def _write_provider_firewall_snapshot(tmp_path: Path, *, case: str = "valid") -> Path:
    path = tmp_path / "provider-firewall.json"
    payload = {
        "schema": "costflow.provider_firewall_snapshot.v1",
        "provider": "tencent-cloud",
        "mode": "console_read_only",
        "instance_id": "lhins-test-instance",
        "region": "ap-shanghai",
        "public_ip": "124.223.205.189",
        "captured_at": "2026-07-14T01:55:00+00:00",
        "source_url": "https://console.cloud.tencent.com/lighthouse/instance/detail?rid=4&id=lhins-test-instance",
        "rule_count": 3,
        "rules": [
            {"protocol": "TCP", "port": "443", "cidr": "0.0.0.0/0", "action": "ACCEPT", "description": "HTTPS"},
            {"protocol": "TCP", "port": "8443", "cidr": "0.0.0.0/0", "action": "DROP", "description": "Legacy ingress denied"},
            {"protocol": "ICMPv6", "port": "ALL", "cidr": "::/0", "action": "ACCEPT", "description": "IPv6 diagnostics"},
        ],
    }
    if case == "stale":
        payload["captured_at"] = "2026-07-14T01:40:00+00:00"
    elif case == "target":
        payload["public_ip"] = "203.0.113.99"
    elif case == "count":
        payload["rule_count"] = 13
    elif case.startswith("open-"):
        rule = payload["rules"][0]
        rule["port"] = {
            "open-exact": "8443", "open-range": "8000-9000", "open-multi": "443,8443,9443",
            "open-all": "ALL", "open-protocol-all": "8443",
        }[case]
        if case == "open-protocol-all":
            rule["protocol"] = "ALL"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_product_recovery_backup_and_rollback_bind_the_successor_version(
    tmp_path: Path,
) -> None:
    source_archive = tmp_path / f"CostFlow-{RELEASE_VERSION}-source.zip"
    source_archive.write_bytes(b"exact successor source")
    binding = {
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_path": str(source_archive.resolve()),
        "source_archive_sha256": _sha256(source_archive),
    }
    backup = _write_production_backup_evidence(
        tmp_path,
        binding=binding,
        release_version=RELEASE_VERSION,
    )

    loaded = deploy._load_production_prewrite_backup(
        backup,
        expected_binding=binding,
        expected_release_version=RELEASE_VERSION,
    )
    assert loaded["binding"] == binding
    rollback = deploy._rollback_payload(
        plan={
            "server_dir": "/srv/supabase/docker",
            "env_path": "/srv/supabase/docker/.env",
            "compose_path": "/srv/supabase/docker/docker-compose.yml",
            "kong_path": "/srv/supabase/docker/volumes/api/kong.yml",
        },
        cutover_run_id=f"cutover-{RELEASE_VERSION}-001",
        operator_identity="release-operator",
        reopen={"path": str(_write_provider_firewall_snapshot(tmp_path)), "sha256": "e" * 64},
        preserved={
            "root": "/srv/supabase/docker/.costflow-rollback/business-api-226",
            "source_archive": "/srv/supabase/docker/.costflow-rollback/source.tar.gz",
            "source_sha256": "c" * 64,
            "env_backup": "/srv/supabase/docker/.costflow-rollback/env.before",
            "compose_backup": "/srv/supabase/docker/.costflow-rollback/compose.before",
            "kong_backup": "/srv/supabase/docker/.costflow-rollback/kong.before",
            "timestamp": "20260903T000000Z",
            "compose_chain": [{"path": TEST_COMPOSE_CHAIN[0], "bytes": 42,
                               "sha256": "d" * 64, "backup_path": "/srv/supabase/docker/.costflow-rollback/compose.before"}],
        },
        rollback_business_image_id="sha256:" + "d" * 64,
        release_version=RELEASE_VERSION,
        generated_at=datetime(2026, 9, 3, tzinfo=UTC),
    )
    assert rollback["release_version"] == RELEASE_VERSION
    assert rollback["ready"] is False
    assert rollback["database_migrations"]["ordered_versions"] == [f"{n:03d}" for n in range(45, 87)]
    assert "restart kong" not in rollback["commands"]["restart_remote_shell"]
    assert "--no-build --pull never business_api" in rollback["commands"]["restart_remote_shell"]
    assert rollback["database_migrations"]["recovery_state"] == "not_prepared"
    assert rollback["database_recovery"] == {}


def _write_deploy_gate(tmp_path: Path, *, candidate: str | None = None) -> tuple[Path, str]:
    path = tmp_path / "production-deploy-gate.json"
    payload = {
        "schema": deploy_gate.SCHEMA,
        "captured_at": "2026-07-14T01:55:00+00:00",
        "root_total_bytes": 40 * 1024**3,
        "root_free_bytes": 23 * 1024**3,
        "root_usage_percent": 43,
        "projected_deploy_bytes": 2 * 1024**3,
        "projected_post_deploy_free_bytes": 21 * 1024**3,
        "backup_dir_bytes": 200 * 1024**2,
        "backups": {
            "hourly": {
                "kind": "export",
                "target_sha256": BACKUP_TARGET,
                "completed_at": "2026-07-14T01:00:00+00:00",
                "reference": "/opt/costflow/backups/hourly/current.dump",
                "bytes": 123,
                "sha256": "4" * 64,
                "readback_verified": True,
                "complete": True,
            },
            "daily_secondary": {
                "kind": "export",
                "target_sha256": BACKUP_TARGET,
                "completed_at": "2026-07-13T01:30:00+00:00",
                "reference": "onedrive:CostFlow/daily/current.dump",
                "bytes": 456,
                "sha256": "5" * 64,
                "readback_verified": True,
                "complete": True,
            },
        },
        "images": {
            "current": [CURRENT_IMAGE],
            "rollback": [ROLLBACK_IMAGE],
            "installed": [CURRENT_IMAGE, ROLLBACK_IMAGE],
        },
        "service_images": dict.fromkeys(deploy._MANAGED_PRODUCTION_SERVICES, CURRENT_IMAGE),
        "rollback_service_images": dict.fromkeys(
            deploy._MANAGED_PRODUCTION_SERVICES, ROLLBACK_IMAGE
        ),
        "ready": True,
    }
    if candidate is not None:
        payload["images"]["candidate"] = [candidate]
        payload["images"]["installed"].append(candidate)
    with_capacity(payload)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path, _sha256(path)


def _deploy_gate_kwargs(tmp_path: Path) -> dict[str, object]:
    path, digest = _write_deploy_gate(tmp_path)
    return {
        "production_deploy_gate": path,
        "expected_production_deploy_gate_sha256": digest,
        "expected_backup_target_sha256": BACKUP_TARGET,
        "expected_current_image_ids": {CURRENT_IMAGE},
        "expected_rollback_image_ids": {ROLLBACK_IMAGE},
        "expected_business_image_id": CURRENT_IMAGE,
        "expected_business_rollback_image_id": ROLLBACK_IMAGE,
    }


def _loaded_gate_summary() -> dict[str, object]:
    return {
        "images": {"current": [CURRENT_IMAGE], "rollback": [ROLLBACK_IMAGE]},
        "sha256": "8" * 64,
        "captured_at": "2026-07-14T01:55:00+00:00",
    }


def _write_public_reopen_evidence(tmp_path: Path) -> Path:
    validation = tmp_path / "public-8443-reopen-validation.json"
    operations = {
        "close": [
            {
                "rule_identity": "lighthouse-rule-8443",
                "protocol": "tcp",
                "port": 8443,
                "argv": [
                    "tccli",
                    "lighthouse",
                    "DeleteFirewallRules",
                    "--InstanceId",
                    "lhins-test",
                    "--FirewallRules.0.Protocol",
                    "TCP",
                    "--FirewallRules.0.Port",
                    "8443",
                    "--region",
                    "ap-shanghai",
                ],
            }
        ],
        "reopen": [
            {
                "rule_identity": "lighthouse-rule-8443",
                "protocol": "tcp",
                "port": 8443,
                "argv": [
                    "tccli",
                    "lighthouse",
                    "CreateFirewallRules",
                    "--InstanceId",
                    "lhins-test",
                    "--FirewallRules.0.Protocol",
                    "TCP",
                    "--FirewallRules.0.Port",
                    "8443",
                    "--region",
                    "ap-shanghai",
                ],
            }
        ],
        "verify_reopened": [
            {
                "rule_identity": "lighthouse-rule-8443",
                "protocol": "tcp",
                "port": 8443,
                "argv": [
                    "tccli",
                    "lighthouse",
                    "DescribeFirewallRules",
                    "--InstanceId",
                    "lhins-test",
                    "--region",
                    "ap-shanghai",
                ],
            }
        ],
    }
    validation.write_text(
        json.dumps(
            {
                "schema": "costflow.public_8443_reopen_validation.v1",
                "mode": "provider_read_only",
                "exit_code": 0,
                "public_rule_identities": ["lighthouse-rule-8443"],
                "protocol": "tcp",
                "port": 8443,
                "command_set_sha256": deploy._canonical_sha256(operations),
                "original_public_rules_sha256": "e" * 64,
                "validated_at": "2026-07-14T01:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    evidence = tmp_path / "public-8443-reopen-plan.json"
    evidence.write_text(
        json.dumps(
            {
                "schema": "costflow.public_8443_reopen_plan.v1",
                "scope": "public_8443_only",
                "public_rule_identities": ["lighthouse-rule-8443"],
                "operations": operations,
                "internal_container_changes": [],
                "validation_artifact": {
                    "path": validation.name,
                    "sha256": _sha256(validation),
                },
            }
        ),
        encoding="utf-8",
    )
    return evidence


def test_compose_patch_inserts_business_api_between_admin_and_studio():
    original = """
name: supabase

services:
  admin_service:
    build: ./admin_service
    expose:
      - "8080"

  studio:
    image: supabase/studio:latest
""".lstrip()
    patched = _compose_patched(original)
    assert "  business_api:\n" in patched
    assert patched.index("  admin_service:") < patched.index("  business_api:")
    assert patched.index("  business_api:") < patched.index("  studio:")
    assert patched.count("  business_api:\n") == 1
    assert (
        'BUSINESS_API_TRUSTED_PROXY_IPS: "${BUSINESS_API_TRUSTED_PROXY_IPS:-172.18.0.3}"' in patched
    )


def test_compose_patch_updates_existing_business_api_retention_env():
    original = """
services:
  business_api:
    environment:
      BUSINESS_API_LOGIN_LOCKOUT_ESCALATION_SECONDS: "${BUSINESS_API_LOGIN_LOCKOUT_ESCALATION_SECONDS:-3600}"
""".lstrip()

    patched = _compose_patched(original)

    assert "  business_api:\n" in patched
    assert 'DIAGNOSTICS_RETENTION_DAYS: "${DIAGNOSTICS_RETENTION_DAYS:-180}"' in patched
    assert 'AUDIT_RETENTION_DAYS: "${AUDIT_RETENTION_DAYS:-3650}"' in patched
    assert (
        'BUSINESS_API_TRUSTED_PROXY_IPS: "${BUSINESS_API_TRUSTED_PROXY_IPS:-172.18.0.3}"' in patched
    )
    assert patched.count("  business_api:\n") == 1
    assert _compose_patched(patched) == patched


def test_compose_patch_normalizes_existing_wrong_business_api_proxy_value():
    original = """
services:
  business_api:
    environment:
      BUSINESS_API_TRUSTED_PROXY_IPS: "172.18.0.30"
""".lstrip()

    patched = _compose_patched(original)

    assert 'BUSINESS_API_TRUSTED_PROXY_IPS: "172.18.0.30"' not in patched
    assert (
        'BUSINESS_API_TRUSTED_PROXY_IPS: "${BUSINESS_API_TRUSTED_PROXY_IPS:-172.18.0.3}"' in patched
    )
    assert _compose_patched(patched) == patched


def test_kong_patch_inserts_business_api_before_open_auth_routes():
    original = """
_format_version: '2.1'
services:
  - name: costflow-admin
    url: http://admin_service:8080/
    routes:
      - name: costflow-admin-route
        strip_path: true
        paths:
          - /admin-api
  ## Open Auth routes
  - name: auth-v1-open
    url: http://auth:9999/verify
""".lstrip()
    patched = _kong_patched(original)
    assert "  - name: costflow-business-api\n" in patched
    assert patched.index("  - name: costflow-admin") < patched.index(
        "  - name: costflow-business-api"
    )
    assert patched.index("  - name: costflow-business-api") < patched.index("  ## Open Auth routes")
    assert patched.count("  - name: costflow-business-api\n") == 1
    assert "    connect_timeout: 60000\n" in patched
    assert "    read_timeout: 900000\n" in patched
    assert "    write_timeout: 900000\n" in patched
    assert "        request_buffering: false\n" in patched
    assert "        response_buffering: false\n" in patched


def test_kong_patch_repairs_existing_business_api_route_in_place():
    original = """
services:
  - name: costflow-business-api
    url: http://business_api:8080/
    connect_timeout: 1000
    routes:
      - name: costflow-business-api-route
        strip_path: true
        paths:
          - /business-api
  - name: auth-v1-open
    url: http://auth:9999/verify
""".lstrip()
    patched = _kong_patched(original)
    assert patched.count("  - name: costflow-business-api\n") == 1
    assert "    connect_timeout: 60000\n" in patched
    assert "    read_timeout: 900000\n" in patched
    assert "    write_timeout: 900000\n" in patched
    assert "        request_buffering: false\n" in patched
    assert "        response_buffering: false\n" in patched
    assert "  - name: auth-v1-open\n" in patched
    assert _kong_patched(patched) == patched


def test_env_patch_appends_business_api_settings_when_missing():
    original = "POSTGRES_PASSWORD=secret\nANON_KEY=anon\n"

    patched = _upsert_env_lines(
        original,
        {
            "BUSINESS_DB_DSN": "postgresql://costflow_business:pw@db:5432/postgres",
            "MIN_CLIENT_VERSION": "2.2.0",
        },
    )

    assert "POSTGRES_PASSWORD=secret\n" in patched
    assert "ANON_KEY=anon\n" in patched
    assert "BUSINESS_DB_DSN=postgresql://costflow_business:pw@db:5432/postgres\n" in patched
    assert "MIN_CLIENT_VERSION=2.2.0\n" in patched


def test_env_patch_replaces_existing_business_api_values():
    original = """
BUSINESS_DB_DSN=old
MIN_CLIENT_VERSION=1.0.0
""".lstrip()

    patched = _upsert_env_lines(
        original,
        {
            "BUSINESS_DB_DSN": "new",
            "MIN_CLIENT_VERSION": "2.2.0",
        },
    )

    assert "BUSINESS_DB_DSN=new\n" in patched
    assert "MIN_CLIENT_VERSION=2.2.0\n" in patched
    assert "BUSINESS_DB_DSN=old" not in patched


def test_deploy_env_updates_pick_prod_dsn_and_defaults():
    updates = _deploy_env_updates(
        {
            "PHASE9_PROD_DB_DSN": "postgresql://prod",
            "PHASE9_STAGING_DB_DSN": "postgresql://staging",
        },
        target="prod",
    )

    assert updates["BUSINESS_DB_DSN"] == "postgresql://prod"
    assert "MIN_CLIENT_VERSION" not in deploy.BUSINESS_API_ENV_DEFAULTS
    assert "MIN_CLIENT_VERSION" not in updates
    assert updates["BUSINESS_API_ENABLE_DOCS"] == "0"
    assert updates["BUSINESS_API_TRUSTED_PROXY_IPS"] == "172.18.0.3"
    assert updates["DIAGNOSTICS_RETENTION_DAYS"] == "180"
    assert updates["AUDIT_RETENTION_DAYS"] == "3650"
    assert updates["BUSINESS_PROJECT_PUBLICATION_MODE"] == "eager"


@pytest.mark.parametrize("mode", ["eager", "deferred_v1"])
def test_publication_mode_updates_both_existing_services_without_duplicate_keys(mode):
    original = """services:
  business_api:
    environment:
      BUSINESS_PROJECT_PUBLICATION_MODE: "old-mode"
  projection_job_executor:
    image: old-image
  diagnostics_retention:
    image: old-image
"""
    patched = _compose_patched(original)
    expected = '      BUSINESS_PROJECT_PUBLICATION_MODE: "${BUSINESS_PROJECT_PUBLICATION_MODE:-eager}"'
    assert patched.count(expected) == 2 and "old-mode" not in patched
    for service in ("business_api", "projection_job_executor"):
        start, end = deploy._compose_service_span(patched, service)
        assert expected in patched[start:end]
    assert _compose_patched(patched) == patched
    assert _deploy_env_updates({"BUSINESS_PROJECT_PUBLICATION_MODE": mode}, target="prod")[
        "BUSINESS_PROJECT_PUBLICATION_MODE"] == mode
    duplicate = original.replace('      BUSINESS_PROJECT_PUBLICATION_MODE: "old-mode"', expected + "\n" + expected)
    with pytest.raises(RuntimeError, match="duplicate environment key"):
        _compose_patched(duplicate)


@pytest.mark.parametrize("mode", ["", "deferred", "DEFERRED_V1", " deferred_v1", "eager "])
def test_publication_mode_rejects_invalid_configuration(mode):
    with pytest.raises(ValueError, match="BUSINESS_PROJECT_PUBLICATION_MODE"):
        _deploy_env_updates({"BUSINESS_PROJECT_PUBLICATION_MODE": mode}, target="prod")


@pytest.mark.parametrize("release_version", ["2.2.2"])
def test_deferred_apply_refuses_unqualified_migration_before_any_external_action(monkeypatch, tmp_path, release_version):
    def forbidden(*_args, **_kwargs):
        pytest.fail("An unqualified deferred deployment must fail before any external action")

    monkeypatch.setattr(deploy, "_ssh", forbidden)
    monkeypatch.setattr(deploy, "_validate_apply_rollback_inputs", forbidden)
    mode = {"BUSINESS_PROJECT_PUBLICATION_MODE": "deferred_v1"}
    with pytest.raises(RuntimeError, match="requires qualified migration 059"):
        deploy.apply_plan(mode, {}, cutover_run_id="", operator_identity="",
            production_backup_evidence=tmp_path / "not-read", production_deploy_gate=tmp_path / "not-read",
            expected_production_deploy_gate_sha256="", expected_backup_target_sha256="",
            expected_current_image_ids=set(), expected_rollback_image_ids=set(), expected_business_image_id="",
            expected_business_rollback_image_id="", rollback_evidence_out=tmp_path / "not-created",
            release_source_binding={}, release_version=release_version)
    with pytest.raises(RuntimeError, match="requires qualified migration 059"):
        deploy._deploy_restart_readback(mode, {}, release_source_binding={},
            expected_business_image_id="", release_version=release_version)
    assert not list(tmp_path.iterdir())


def _candidate_contracts():
    return deploy._migration_contracts(RELEASE_VERSION, candidate_migration_profile=deploy.CANDIDATE_059_PROFILE)


@pytest.mark.parametrize("release_version", ["", "2.3.5", "9.9.9"])
def test_migration_contracts_reject_unknown_release_before_legacy_fallback(release_version):
    with pytest.raises(ValueError, match="unsupported release migration version"):
        deploy._migration_contracts(release_version)


def test_client_only_release_does_not_create_server_migrations():
    assert CLIENT_RELEASE_VERSION != RELEASE_VERSION
    with pytest.raises(ValueError, match="unsupported release migration version"):
        deploy._migration_contracts(CLIENT_RELEASE_VERSION)


def test_current_shipping_requires_086_and_legacy_059_profile_stays_fixed(monkeypatch, tmp_path):
    assert [item["version"] for item in deploy._migration_contracts(RELEASE_VERSION)] == [f"{n:03d}" for n in range(45, 87)]
    contracts = _candidate_contracts()
    assert [item["version"] for item in contracts] == ["059"]
    assert contracts[0]["ledger_sha256"] == deploy.CANDIDATE_059_SHA256
    deploy._validate_publication_mode_migrations({"BUSINESS_PROJECT_PUBLICATION_MODE": "deferred_v1"}, RELEASE_VERSION)
    with pytest.raises(RuntimeError, match="requires migration 086"):
        deploy._validate_publication_mode_migrations({"BUSINESS_PROJECT_PUBLICATION_MODE": "deferred_v1"},
            RELEASE_VERSION, candidate_migration_profile=deploy.CANDIDATE_059_PROFILE)
    for profile, release in (("arbitrary-060", RELEASE_VERSION), (deploy.CANDIDATE_059_PROFILE, "2.2.2")):
        with pytest.raises(ValueError, match=f"signed {RELEASE_VERSION}"):
            deploy._migration_contracts(release, candidate_migration_profile=profile)
    directory = tmp_path / "business_api" / "sql"
    directory.mkdir(parents=True)
    member = directory / deploy.CANDIDATE_059_FILENAME
    member.write_text(contracts[0]["sql"] + "\n-- changed\n", encoding="utf-8")
    monkeypatch.setattr(deploy, "ROOT", tmp_path)
    with pytest.raises(ValueError, match="canonical identity"):
        _candidate_contracts()
    member.write_bytes(contracts[0]["sql"].replace("\n", "\r").encode())
    with pytest.raises(ValueError, match="lone carriage"):
        _candidate_contracts()
    member.write_bytes(contracts[0]["sql"].replace("\n", "\r\n").encode())
    assert _candidate_contracts()[0]["ledger_sha256"] == deploy.CANDIDATE_059_SHA256


@pytest.mark.parametrize("case", ["unsigned", "wrong-previous", "binding-drift", "unqualified-override"])
def test_candidate_apply_cannot_bypass_signed_source_or_previous_version(monkeypatch, tmp_path, case):
    def forbidden(*_args, **_kwargs):
        pytest.fail("candidate qualification failed after an external or maintenance operation")

    monkeypatch.setattr(deploy, "_ssh", forbidden)
    monkeypatch.setattr(deploy, "_validate_apply_rollback_inputs", forbidden)
    validated = []
    def signed(path):
        validated.append(path)
        return {"binding": {"commit": "signed-exact-source"}}

    monkeypatch.setattr(deploy, "_load_product_recovery_signed_build", signed)
    with pytest.raises(ValueError):
        deploy.apply_plan({}, {}, cutover_run_id="", operator_identity="",
            production_backup_evidence=tmp_path / "not-read", production_deploy_gate=tmp_path / "not-read",
            expected_production_deploy_gate_sha256="", expected_backup_target_sha256="",
            expected_current_image_ids=set(), expected_rollback_image_ids=set(), expected_business_image_id="",
            expected_business_rollback_image_id="", rollback_evidence_out=tmp_path / "not-written",
            release_source_binding={}, release_version=RELEASE_VERSION,
            candidate_migration_profile=None if case == "unqualified-override" else deploy.CANDIDATE_059_PROFILE,
            expected_previous_release_version="2.3.1" if case == "wrong-previous" else "2.3.4",
            signed_build_manifest_path=None if case == "unsigned" else tmp_path / "signed.json")
    assert len(validated) == (1 if case == "binding-drift" else 0)
    assert not list(tmp_path.iterdir())


def test_candidate_059_command_fences_and_checks_baseline_before_fixed_ddl():
    from phase9_shadow_gate import MIGRATION_LOCK_KEY

    contracts = _candidate_contracts()
    transaction = deploy._candidate_059_migration_sql(contracts)
    assert f"pg_advisory_xact_lock({MIGRATION_LOCK_KEY})" in transaction
    assert transaction.index("in share row exclusive mode") < transaction.index("candidate baseline")
    assert transaction.index("candidate baseline") < transaction.index("execute $costflow_059_body$")
    assert "expected.version<='058' and observed.migration_version is null" in transaction
    assert "observed.migration_version>='013' and expected.version is null" in transaction
    assert "if not exists(select 1 from public.phase9_shadow_migrations where migration_version='059')" in transaction
    assert transaction.index("candidate seal structure or security mismatch") < transaction.rindex("commit;")
    assert contracts[0]["sql"] in transaction
    for changed in ({**contracts[0], "ledger_sha256": "0" * 64}, {**contracts[0], "sql": "select 1;"}):
        with pytest.raises(ValueError, match="exact canonical"):
            deploy._candidate_059_migration_sql((changed,))
    with pytest.raises(ValueError, match="exact canonical"):
        deploy._candidate_059_migration_sql((*contracts, *contracts))
    command = deploy._migration_apply_command(contracts)
    encoded = command.split("printf %s ", 1)[1].split(" | base64", 1)[0]
    assert base64.b64decode(shlex.split(encoded)[0]).decode() == transaction
    assert "-v ON_ERROR_STOP=1 -U supabase_admin" in command
    assert deploy._parse_migration_readback(ledger_stdout=_migration_ledger_stdout(contracts),
        schema_stdout=_migration_schema_stdout(contracts), contracts=contracts)["ordered_versions"] == ["059"]
    for token in deploy._MIGRATION_SCHEMA_TOKENS["059"]:
        with pytest.raises(RuntimeError, match="schema or security"):
            deploy._parse_migration_readback(ledger_stdout=_migration_ledger_stdout(contracts),
                schema_stdout=_migration_schema_stdout(contracts).replace(token + "\n", ""), contracts=contracts)


@pytest.mark.parametrize("drift", [None, "member-hash", "member-exit", "source-label"])
def test_candidate_image_checks_the_fixed_embedded_sql_in_the_exact_image(monkeypatch, drift):
    binding = {"commit": "1" * 40, "tree": "2" * 40, "source_archive_sha256": "3" * 64}
    commands = []
    def ssh(_values, command, *, timeout):
        commands.append(command)
        if "image inspect" in command:
            labels = {"com.costflow.source.commit": binding["commit"], "com.costflow.source.tree": binding["tree"],
                      "com.costflow.source.archive-sha256": binding["source_archive_sha256"]}
            if drift == "source-label":
                labels["com.costflow.source.commit"] = "9" * 40
            return subprocess.CompletedProcess([], 0, json.dumps({"Id": CANDIDATE_IMAGE, "Config": {"Labels": labels}}), "")
        assert timeout == 30
        assert "--network none --read-only --cap-drop ALL" in command
        assert "--entrypoint python " + CANDIDATE_IMAGE in command
        assert "--pull never" in command and "--rm" in command
        assert "/app/business_api/sql/059_project_financial_input_seals.sql" in command
        assert "psycopg" not in command and "DSN" not in command
        payload = {"canonical_sha256": "0" * 64 if drift == "member-hash" else deploy.CANDIDATE_059_SHA256,
                   "raw_sha256": "7" * 64, "bytes": 600}
        return subprocess.CompletedProcess([], 1 if drift == "member-exit" else 0, json.dumps(payload), "")

    monkeypatch.setattr(deploy, "_ssh", ssh)
    arguments = dict(image_reference=CANDIDATE_IMAGE, expected_image_id=CANDIDATE_IMAGE,
                     release_source_binding=binding, candidate_migration_profile=deploy.CANDIDATE_059_PROFILE)
    if drift:
        with pytest.raises(RuntimeError, match="source labels|embedded migration"):
            deploy._verify_prebuilt_business_image({}, **arguments)
    else:
        result = deploy._verify_prebuilt_business_image({}, **arguments)
        assert result["candidate_migration"]["canonical_sha256"] == deploy.CANDIDATE_059_SHA256
    assert len(commands) == (1 if drift == "source-label" else 2)


@pytest.mark.parametrize("drift", [None, "package", "replaced", "unverified", "rollback-image"])
@pytest.mark.parametrize("previous_version", ["2.3.3", "2.3.4"])
def test_candidate_rollback_binds_actual_previous_process_not_the_shipping_constant(monkeypatch, drift, previous_version):
    services = {name: {"container_id_sha256": "d" * 64, "image_id": CURRENT_IMAGE}
                for name in deploy._MANAGED_PRODUCTION_SERVICES}
    plan = {"server_dir": "/srv/supabase/docker", "compose_path": "/srv/supabase/docker/docker-compose.yml",
            "env_path": "/srv/supabase/docker/.env", "kong_path": "/srv/supabase/docker/volumes/api/kong.yml",
            "compose_chain": [{"path": "/srv/supabase/docker/docker-compose.yml", "bytes": 42, "sha256": "c" * 64}]}
    commands = []
    def ssh(_values, command, *, timeout):
        commands.append(command)
        assert f"costflow.__version__=='{previous_version}'" in shlex.split(command)[-1]
        return subprocess.CompletedProcess([], 1 if drift == "package" else 0, "business-ready", "")

    monkeypatch.setattr(deploy, "_ssh", ssh)
    observed = {name: dict(row) for name, row in services.items()}
    if drift == "replaced":
        observed["business_api"]["container_id_sha256"] = "e" * 64
    monkeypatch.setattr(deploy, "_verify_running_business_services", lambda *_args, **_kwargs: observed)
    if drift in {"package", "replaced"}:
        with pytest.raises(RuntimeError, match="verification failed|identity changed"):
            deploy._verify_candidate_previous_release({}, plan, expected_version=previous_version,
                expected_image_id=CURRENT_IMAGE, services=services)
        return
    identity = deploy._verify_candidate_previous_release({}, plan, expected_version=previous_version,
        expected_image_id=CURRENT_IMAGE, services=services)
    if drift == "unverified":
        identity["package_and_readiness_verified"] = False
    if drift == "rollback-image":
        identity["image_id"] = ROLLBACK_IMAGE
    plan["previous_release_identity"] = identity
    arguments = dict(plan=plan, cutover_run_id="candidate-059", operator_identity="operator", reopen={},
        preserved={"source_archive": "/srv/old.tar.gz", "source_sha256": "b" * 64, "timestamp": "20260909",
                   "root": "/srv/rollback", "env_backup": "/srv/rollback/env", "compose_backup": "/srv/rollback/compose",
                   "kong_backup": "/srv/rollback/kong"},
        rollback_business_image_id=CURRENT_IMAGE, release_version=RELEASE_VERSION, generated_at=datetime(2026, 9, 9, tzinfo=UTC),
        candidate_migration_profile=deploy.CANDIDATE_059_PROFILE)
    if drift:
        with pytest.raises(RuntimeError, match="verified previous process"):
            deploy._rollback_payload(**arguments)
    else:
        rollback = deploy._rollback_payload(**arguments)
        assert rollback["previous_release_identity"] == identity
        assert rollback["database_migrations"]["ordered_versions"] == ["059"]
        old_program = shlex.split(rollback["commands"]["old_database_ready"])[-1]
        assert f"costflow.__version__=='{previous_version}'" in old_program and "'2.3.1'" not in old_program
        assert rollback["ready"] is False  # A version readback never substitutes for the clone checkpoint.
        recovery = rollback["database_migrations"]["post_public_recovery"]
        assert recovery["automatic"] is False and recovery["preserve_current_database"] is True
        steps = recovery["prerequisite"]
        assert steps.index("candidate API and executor in eager mode") < steps.index("verified previous image")
        assert "no claimable internal materialization or deferred financial jobs" in steps
        assert "all active projects" in steps and "keep migration 059" in steps
        assert "coverage_restore_sql" not in recovery
        assert "unsettled deferred jobs" in recovery["forbidden"]
        shipping = deploy._rollback_payload(**{**arguments, "candidate_migration_profile": None})
        old_recovery = shipping["database_migrations"]["post_public_recovery"]
        assert old_recovery["strategy"] == "forward_repair"
        assert old_recovery["preserve_current_database"] is True
        assert "coverage_restore_sql" not in old_recovery
        assert "migrations through 086, leaf overrides, ledger decisions, original payment values, accepted edits" in old_recovery["prerequisite"]
        assert "never start the previous 2.3.4 image" in old_recovery["forbidden"]


@pytest.mark.parametrize("drift", ["missing", "different", "duplicate"])
@pytest.mark.parametrize("service", ["business_api", "projection_job_executor"])
def test_publication_mode_readback_checks_both_actual_services_and_preserves_old_rollback(service, drift):
    rows = [{"Id": "container-" + name, "Image": CURRENT_IMAGE, "State": {"Running": True},
        "Config": {"Labels": {"com.docker.compose.service": name}, "Env": [
            "BUSINESS_API_TRUSTED_PROXY_IPS=172.18.0.3", "BUSINESS_PROJECT_PUBLICATION_MODE=eager"]},
        "HostConfig": {"LogConfig": {"Type": "json-file", "Config": {"max-size": "10m", "max-file": "3"}}}}
        for name in deploy._MANAGED_PRODUCTION_SERVICES]
    def payload():
        return "\n".join(json.dumps(row) for row in rows)
    verified = deploy._parse_deployed_services(payload(), expected_image_id=CURRENT_IMAGE, expected_publication_mode="eager")
    assert all(verified[name]["publication_mode"] == "eager" for name in ("business_api", "projection_job_executor"))
    row = next(row for row in rows if row["Config"]["Labels"]["com.docker.compose.service"] == service)
    row["Config"]["Env"] = ["BUSINESS_API_TRUSTED_PROXY_IPS=172.18.0.3"] + {
        "missing": [], "different": ["BUSINESS_PROJECT_PUBLICATION_MODE=deferred_v1"],
        "duplicate": ["BUSINESS_PROJECT_PUBLICATION_MODE=eager"] * 2}[drift]
    with pytest.raises(RuntimeError, match="publication mode environment readback is not exact"):
        deploy._parse_deployed_services(payload(), expected_image_id=CURRENT_IMAGE, expected_publication_mode="eager")
    # Existing current/rollback inspection has no new env requirement. It still
    # validates immutable images, running state, rotation and trusted proxy.
    assert set(deploy._parse_deployed_services(payload(), expected_image_id=CURRENT_IMAGE)) == set(deploy._MANAGED_PRODUCTION_SERVICES)


def test_trusted_proxy_boundary_is_a_fail_closed_ingress_and_kong_subshell():
    command = deploy._trusted_proxy_topology_command("compose -f docker-compose.yml")
    snippet = deploy.NGINX_FORWARDING_SNIPPET.read_text(encoding="utf-8")

    assert command.startswith("(set -eu; ")
    assert command.endswith(")")
    assert deploy.PRODUCTION_NGINX_SITE_PATH in command
    assert "nginx -t" in command
    assert 'test "$all_xff_count" -gt 0' in command
    assert 'test "$exact_xff_count" -eq "$all_xff_count"' in command
    assert "proxy_add_x_forwarded_for" in command
    assert "remote_addr" in command
    assert "config --format json" in command
    assert "services.get" in command
    assert "business_api" in command
    assert "python3 -c" in command
    assert "trusted-proxy-ready" in command
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in snippet
    assert "proxy_add_x_forwarded_for" not in snippet


# Real WSL startup shares host resources; keep Bash probes in the serial process lane.
@pytest.mark.gate_b
def test_trusted_proxy_boundary_executes_with_real_bash_command_substitution(tmp_path, monkeypatch):
    token = hashlib.sha256(str(tmp_path).encode("utf-8")).hexdigest()[:12]
    nginx_path = f"/tmp/costflow-proxy-boundary-{token}.conf"
    monkeypatch.setattr(deploy, "PRODUCTION_NGINX_SITE_PATH", nginx_path)
    command = deploy._trusted_proxy_topology_command("compose -f docker-compose.yml")
    script = f"""
set -eu
trap 'rm -f {nginx_path}' EXIT
printf '%s\n' 'proxy_set_header X-Forwarded-For $remote_addr;' > {nginx_path}
nginx() {{ return 0; }}
sudo() {{ test "$1" = "-n"; shift; "$@"; }}
docker() {{
    if [ "$1" = "compose" ] && [ "$4" = "config" ]; then
        test "$5" = "--format"
        test "$6" = "json"
        if [ "$PROXY_MODE" = "ready" ]; then
            printf '%s\n' '{{"services":{{"business_api":{{"environment":{{"BUSINESS_API_TRUSTED_PROXY_IPS":"172.18.0.3"}}}}}}}}'
        else
            printf '%s\n' '{{"services":{{"business_api":{{"environment":{{"BUSINESS_API_TRUSTED_PROXY_IPS":"172.18.0.30"}}}},"other":{{"environment":{{"BUSINESS_API_TRUSTED_PROXY_IPS":"172.18.0.3"}}}}}}}}'
        fi
        return 0
    fi
    if [ "$1" = "compose" ] && [ "$4" = "ps" ]; then
        test "$5" = "-q"
        test "$6" = "kong"
        printf '%s\n' 'kong-container'
        return 0
    fi
    if [ "$1" = "inspect" ]; then
        test "$4" = "kong-container"
        printf '%s\n' '172.18.0.3'
        return 0
    fi
    return 97
}}
PROXY_MODE=ready
{command}
PROXY_MODE=wrong
export PROXY_MODE
export -f nginx sudo docker
if bash -c {shlex.quote(command)}; then
    exit 88
fi
"""
    shell_command = _real_bash_command("-c", script)
    try:
        completed = subprocess.run(
            shell_command,
            check=False,
            capture_output=True,
            timeout=30,
        )
    except FileNotFoundError:
        pytest.skip("bash is unavailable for the real shell boundary check")

    stderr = completed.stderr.decode("utf-8", errors="replace")
    stdout = completed.stdout.decode("utf-8", errors="replace")
    assert completed.returncode == 0, stderr
    assert stdout.strip() == "trusted-proxy-ready"


def test_deploy_env_updates_skip_blank_business_db_dsn():
    updates = _deploy_env_updates(
        {
            "PHASE9_PROD_DB_DSN": "",
        },
        target="prod",
    )

    assert "BUSINESS_DB_DSN" not in updates
    assert "MIN_CLIENT_VERSION" not in updates


@pytest.mark.parametrize(
    ("remote_env", "expected_floor_line"),
    [
        ("MIN_CLIENT_VERSION=2.3.4\nEXISTING=value\n", "MIN_CLIENT_VERSION=2.3.4\n"),
        ("EXISTING=value\n", ""),
    ],
)
def test_build_plan_never_changes_or_invents_the_min_client_floor(
    remote_env: str,
    expected_floor_line: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    remote_files = {
        "/srv/supabase/docker/.env": remote_env,
        "/srv/supabase/docker/docker-compose.yml": "services: {}\n",
        "/srv/supabase/docker/volumes/api/kong.yml": "_format_version: '2.1'\nservices: []\n",
    }
    monkeypatch.setattr(
        deploy,
        "_read_remote_text",
        lambda _values, path: remote_files[path],
    )

    plan = deploy.build_plan(
        {
            "PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker",
            "PHASE9_SERVER_COMPOSE_FILE": "docker-compose.yml",
            "PHASE9_KONG_YML_PATH": "volumes/api/kong.yml",
            "PHASE9_PROD_DB_DSN": "postgresql://prod",
        },
        target="prod",
    )

    assert plan["env_new"].count("MIN_CLIENT_VERSION=") == bool(expected_floor_line)
    assert expected_floor_line in plan["env_new"]


def test_mask_sensitive_diff_hides_dsn_values():
    diff = (
        "-BUSINESS_DB_DSN=postgresql://costflow_business:old-secret@db:5432/postgres\n"
        "+BUSINESS_DB_DSN=postgresql://costflow_business:secret@db:5432/postgres\n"
        "+MIN_CLIENT_VERSION=2.2.0\n"
    )

    masked = _mask_sensitive_diff(
        diff,
        {
            "BUSINESS_DB_DSN": "postgresql://costflow_business:secret@db:5432/postgres",
            "MIN_CLIENT_VERSION": "2.2.0",
        },
    )

    assert "secret" not in masked
    assert "-BUSINESS_DB_DSN=***" in masked
    assert "+BUSINESS_DB_DSN=***" in masked
    assert "MIN_CLIENT_VERSION=2.2.0" in masked


def test_default_dry_run_is_offline_and_never_inspects_remote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = tmp_path / "phase9.env"
    env_path.write_text(
        "\n".join(
            [
                "PHASE9_SERVER_SUPABASE_DIR=/srv/supabase/docker",
                "PHASE9_SERVER_COMPOSE_FILE=docker-compose.yml",
                "PHASE9_KONG_YML_PATH=volumes/api/kong.yml",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    report_path = tmp_path / "deploy-plan.json"

    def forbidden(*_args, **_kwargs):
        raise AssertionError("dry-run must not inspect or mutate a remote host")

    monkeypatch.setattr(deploy, "_ssh", forbidden)
    monkeypatch.setattr(deploy, "_read_remote_text", forbidden)
    monkeypatch.setattr(deploy, "build_plan", forbidden)

    assert (
        deploy.main(
            [
                "--path",
                str(env_path),
                "--json-out",
                str(report_path),
            ]
        )
        == 0
    )

    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["mode"] == "dry-run"
    assert report["target"] == "prod"
    assert report["plan"]["schema"] == "costflow.business_api_deploy_plan.v2"
    assert report["plan"]["remote_inspection_performed"] is False
    assert report["plan"]["remote_mutation_performed"] is False


def test_min_client_floor_dry_run_is_local_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = tmp_path / "phase9.env"
    env_path.write_text("", encoding="utf-8")
    prepared_path = tmp_path / "prepared.json"
    feed_path = tmp_path / "feed-readback.json"
    prepared_path.write_text("{}", encoding="utf-8")
    feed_path.write_text("{}", encoding="utf-8")
    output = tmp_path / "floor-plan.json"
    binding = {"commit": "a" * 40}

    monkeypatch.setattr(
        deploy,
        "_load_feed_promotion_binding",
        lambda **_kwargs: (
            {"binding": binding},
            {
                "feed_readback": {
                    "release_version": "2.2.2",
                    "sha256": "b" * 64,
                    "cache_bypassed": True,
                    "download_ready": True,
                }
            },
        ),
    )

    def forbidden(*_args, **_kwargs):
        raise AssertionError("MIN_CLIENT_VERSION dry-run must not inspect production")

    monkeypatch.setattr(deploy, "_ssh", forbidden)
    monkeypatch.setattr(deploy, "_read_remote_text", forbidden)

    assert (
        deploy.main(
            [
                "--path",
                str(env_path),
                "--promote-min-client-floor",
                "--prepared-manifest",
                str(prepared_path),
                "--feed-promotion-readback",
                str(feed_path),
                "--json-out",
                str(output),
            ]
        )
        == 0
    )

    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["schema"] == "costflow.min_client_floor_plan.v1"
    assert report["production_untouched"] is True
    assert report["requested"] == {
        "before": "2.2.1",
        "after": "2.2.2",
        "restart_service": "business_api",
    }


def test_successor_floor_requires_post_promotion_canary_before_remote_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = tmp_path / "phase9.env"
    env_path.write_text("", encoding="utf-8")
    signed = tmp_path / "signed-build.json"
    prepared = tmp_path / "prepared.json"
    feed = tmp_path / "feed-readback.json"
    for path in (signed, prepared, feed):
        path.write_text("{}\n", encoding="utf-8")

    def forbidden(*_args, **_kwargs):
        raise AssertionError("successor floor must fail before remote access")

    monkeypatch.setattr(deploy, "_ssh", forbidden)
    monkeypatch.setattr(deploy, "_read_remote_text", forbidden)

    with pytest.raises(SystemExit, match="--post-promotion-canary"):
        deploy.main(
            [
                "--path",
                str(env_path),
                "--release-version",
                RELEASE_VERSION,
                "--promote-min-client-floor",
                "--signed-build-manifest",
                str(signed),
                "--prepared-manifest",
                str(prepared),
                "--feed-promotion-readback",
                str(feed),
                "--json-out",
                str(tmp_path / "floor.json"),
            ]
        )


def test_successor_floor_chain_uses_tail_validators(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    signed_path = tmp_path / "signed.json"
    prepared_path = tmp_path / "prepared.json"
    feed_path = tmp_path / "feed.json"
    canary_path = tmp_path / "canary.json"
    for path in (signed_path, prepared_path, feed_path, canary_path):
        path.write_text("{}\n", encoding="utf-8")
    signed = {
        "signed_build": {"path": str(signed_path.resolve())},
        "binding": _successor_binding(tmp_path),
        "asset_set_sha256": SUCCESSOR_ASSET_SET_SHA256,
    }
    prepared = {
        "signed_build": signed["signed_build"],
        "binding": signed["binding"],
        "asset_set_sha256": SUCCESSOR_ASSET_SET_SHA256,
        "feed": {"sha256": "b" * 64},
    }
    events: list[str] = []
    observed_prepared_paths: list[Path] = []
    monkeypatch.setattr(
        deploy,
        "_load_product_recovery_signed_build",
        lambda _path: events.append("signed") or signed,
    )
    monkeypatch.setattr(
        deploy.release_226_tail,
        "load_prepared_manifest",
        lambda _path: events.append("prepared") or prepared,
    )

    def validate_feed(
        _path: Path,
        *,
        prepared_path: Path,
        prepared: object,
    ) -> dict[str, object]:
        assert prepared is not None
        observed_prepared_paths.append(prepared_path)
        events.append("feed")
        return {
            "path": str(feed_path.resolve()),
            "bytes": feed_path.stat().st_size,
            "sha256": _sha256(feed_path),
        }

    monkeypatch.setattr(
        deploy.release_226_tail,
        "_validate_feed_readback",
        validate_feed,
    )
    monkeypatch.setattr(
        deploy.release_226_tail,
        "_validate_canary",
        lambda _path, *, prepared: events.append("canary")
        or {
            "path": str(canary_path.resolve()),
            "bytes": canary_path.stat().st_size,
            "sha256": _sha256(canary_path),
        },
    )

    chain = deploy._load_product_recovery_floor_chain(
        signed_build_manifest_path=signed_path,
        prepared_manifest_path=prepared_path,
        feed_promotion_readback_path=feed_path,
        post_promotion_canary_path=canary_path,
    )

    assert events == ["signed", "prepared", "feed", "canary"]
    assert observed_prepared_paths == [prepared_path.resolve()]
    assert chain["binding"] == signed["binding"]
    assert chain["asset_set_sha256"] == SUCCESSOR_ASSET_SET_SHA256
    assert chain["canary_descriptor"]["sha256"] == _sha256(canary_path)


def test_successor_floor_chain_accepts_strict_real_tail_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _strict_product_recovery_floor_files(tmp_path)

    def load_signed(path: Path) -> dict[str, object]:
        signed, binding, _assets, asset_set_sha256 = (
            deploy.release_226_tail._validate_signed_build(path)
        )
        return {
            "signed_build": signed,
            "binding": binding,
            "asset_set_sha256": asset_set_sha256,
        }

    monkeypatch.setattr(deploy, "_load_product_recovery_signed_build", load_signed)
    chain = deploy._load_product_recovery_floor_chain(
        signed_build_manifest_path=files["signed"],
        prepared_manifest_path=files["prepared"],
        feed_promotion_readback_path=files["feed"],
        post_promotion_canary_path=files["canary"],
    )

    assert chain["binding"] == files["binding"]
    assert chain["asset_set_sha256"] == files["asset_set_sha256"]
    assert chain["feed_receipt"]["destination"] == SUCCESSOR_DESTINATION
    assert chain["feed_receipt"]["feed_readback"]["cache_control"] == (
        "no-cache, no-store, max-age=0"
    )
    assert chain["canary_descriptor"] == deploy.release_226_tail._file_descriptor(
        files["canary"]
    )


def test_successor_floor_rejects_feed_drift_before_any_network_or_environment_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _strict_product_recovery_floor_files(tmp_path)
    feed = json.loads(Path(files["feed"]).read_text(encoding="utf-8"))
    feed["feed_readback"]["cache_control"] = "public, max-age=60"
    Path(files["feed"]).write_text(json.dumps(feed), encoding="utf-8")

    def load_signed(path: Path) -> dict[str, object]:
        signed, binding, _assets, asset_set_sha256 = (
            deploy.release_226_tail._validate_signed_build(path)
        )
        return {
            "signed_build": signed,
            "binding": binding,
            "asset_set_sha256": asset_set_sha256,
        }

    monkeypatch.setattr(deploy, "_load_product_recovery_signed_build", load_signed)
    events: list[str] = []

    with pytest.raises(ValueError, match="feed readback|cache policy|identity mismatch"):
        deploy.promote_min_client_floor(
            {
                "PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker",
                "PHASE9_SERVER_COMPOSE_FILE": "docker-compose.yml",
                "PHASE9_COSTFLOW_BUSINESS_IMAGE": CURRENT_IMAGE,
            },
            prepared_manifest_path=files["prepared"],
            feed_promotion_readback_path=files["feed"],
            operator_identity="release-operator",
            business_api_base_url="https://api.costflowx.com/business-api",
            production_deploy_gate=_loaded_gate_summary(),
            expected_business_image_id=CURRENT_IMAGE,
            target_version=RELEASE_VERSION,
            expected_current_version="2.3.4",
            signed_build_manifest_path=files["signed"],
            post_promotion_canary_path=files["canary"],
            read_remote=lambda *_args: events.append("read-env") or "",
            copy_remote=lambda *_args: events.append("copy-env"),
            upload_remote=lambda *_args: events.append("upload-env"),
            run_ssh=lambda *_args, **_kwargs: events.append("network")
            or subprocess.CompletedProcess([], 0, stdout="", stderr=""),
        )

    assert events == []


def test_successor_floor_rejects_canary_drift_before_any_network_or_environment_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _strict_product_recovery_floor_files(tmp_path)
    canary = json.loads(Path(files["canary"]).read_text(encoding="utf-8"))
    canary["second_launch_ok"] = False
    Path(files["canary"]).write_text(json.dumps(canary), encoding="utf-8")

    def load_signed(path: Path) -> dict[str, object]:
        signed, binding, _assets, asset_set_sha256 = (
            deploy.release_226_tail._validate_signed_build(path)
        )
        return {
            "signed_build": signed,
            "binding": binding,
            "asset_set_sha256": asset_set_sha256,
        }

    monkeypatch.setattr(deploy, "_load_product_recovery_signed_build", load_signed)
    events: list[str] = []

    with pytest.raises(ValueError, match="canary"):
        deploy.promote_min_client_floor(
            {
                "PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker",
                "PHASE9_SERVER_COMPOSE_FILE": "docker-compose.yml",
                "PHASE9_COSTFLOW_BUSINESS_IMAGE": CURRENT_IMAGE,
            },
            prepared_manifest_path=files["prepared"],
            feed_promotion_readback_path=files["feed"],
            operator_identity="release-operator",
            business_api_base_url="https://api.costflowx.com/business-api",
            production_deploy_gate=_loaded_gate_summary(),
            expected_business_image_id=CURRENT_IMAGE,
            target_version=RELEASE_VERSION,
            expected_current_version="2.3.4",
            signed_build_manifest_path=files["signed"],
            post_promotion_canary_path=files["canary"],
            read_remote=lambda *_args: events.append("read-env") or "",
            copy_remote=lambda *_args: events.append("copy-env"),
            upload_remote=lambda *_args: events.append("upload-env"),
            run_ssh=lambda *_args, **_kwargs: events.append("network")
            or subprocess.CompletedProcess([], 0, stdout="", stderr=""),
        )

    assert events == []


def test_min_client_floor_apply_changes_only_after_feed_and_reads_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared_path = tmp_path / "prepared.json"
    feed_path = tmp_path / "feed-readback.json"
    prepared_path.write_text("{}", encoding="utf-8")
    feed_path.write_text('{"feed":"ready"}', encoding="utf-8")
    binding = {"release_version": "2.2.2", "commit": "a" * 40}
    feed = {
        "feed_readback": {
            "release_version": "2.2.2",
            "sha256": "b" * 64,
            "cache_bypassed": True,
            "download_ready": True,
            "verified_at": "2026-07-19T01:00:00+00:00",
        }
    }
    monkeypatch.setattr(
        deploy,
        "_load_feed_promotion_binding",
        lambda **_kwargs: ({"binding": binding}, feed),
    )
    remote_state = {
        "env": (
            f"ANON_KEY=secret\nCOSTFLOW_BUSINESS_IMAGE={CURRENT_IMAGE}\n"
            "MIN_CLIENT_VERSION=2.2.1\n"
        ),
        "container_floor": "2.2.1",
    }
    events: list[str] = []
    ssh_commands: list[str] = []

    def read_remote(_values, _path):
        events.append("read-env")
        return remote_state["env"]

    def copy_remote(_values, _source, _destination):
        events.append("backup-env")

    def upload_remote(_values, text, _path):
        events.append("upload-env")
        remote_state["env"] = text

    def run_ssh(_values, command, *, timeout):
        ssh_commands.append(command)
        if "image inspect --format" in command:
            stdout = CURRENT_IMAGE + "\n"
        elif "inspect --format '{{json .}}'" in command:
            stdout = json.dumps(
                {
                    "Image": CURRENT_IMAGE,
                    "State": {"Running": True},
                    "HostConfig": {
                        "LogConfig": {
                            "Type": "json-file",
                            "Config": {"max-size": "10m", "max-file": "3"},
                        }
                    },
                }
            )
        elif "trusted-proxy-ready" in command:
            events.append("proxy-preflight")
            stdout = "trusted-proxy-ready\n"
        elif "force-recreate" in command:
            events.append("restart")
            remote_state["container_floor"] = deploy._single_env_value(
                remote_state["env"], "MIN_CLIENT_VERSION"
            )
            stdout = ""
        elif "printenv MIN_CLIENT_VERSION" in command:
            events.append("container-readback")
            stdout = remote_state["container_floor"] + "\n"
        elif "printenv BUSINESS_API_TRUSTED_PROXY_IPS" in command:
            events.append("proxy-readback")
            stdout = "172.18.0.3\n"
        else:
            stdout = ""
        return subprocess.CompletedProcess([], 0, stdout=stdout, stderr="")

    def public_readback(_url):
        events.append("public-readback")
        return remote_state["container_floor"]

    report = deploy.promote_min_client_floor(
        {
            "PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker",
            "PHASE9_SERVER_COMPOSE_FILE": "docker-compose.yml",
            "PHASE9_COSTFLOW_BUSINESS_IMAGE": CURRENT_IMAGE,
        },
        prepared_manifest_path=prepared_path,
        feed_promotion_readback_path=feed_path,
        operator_identity="release-operator",
        business_api_base_url="https://api.costflowx.com/business-api",
        production_deploy_gate=_loaded_gate_summary(),
        expected_business_image_id=CURRENT_IMAGE,
        read_remote=read_remote,
        copy_remote=copy_remote,
        upload_remote=upload_remote,
        run_ssh=run_ssh,
        public_readback=public_readback,
    )

    assert events[:6] == [
        "read-env",
        "proxy-preflight",
        "container-readback",
        "public-readback",
        "backup-env",
        "upload-env",
    ]
    assert any("--no-build --pull never --force-recreate" in item for item in ssh_commands)
    assert not any(" up -d --build " in item for item in ssh_commands)
    assert report["schema"] == "costflow.min_client_floor_promotion.v1"
    assert report["ready"] is True
    assert report["binding"] == binding
    assert report["min_client_floor"] == {
        "before": "2.2.1",
        "requested": "2.2.2",
        "remote_env_readback": "2.2.2",
        "business_api_readback": "2.2.2",
        "trusted_proxy_verified": True,
        "changed_after_feed_readback": True,
        "service_restart_readback": True,
    }
    assert "secret" not in json.dumps(report)


def _successor_floor_compose_readback(command: str) -> str | None:
    if "for service in" in command:
        return "\n".join(
            json.dumps({
                "Id": f"container-{service}", "Image": CURRENT_IMAGE,
                "State": {"Running": True},
                "Config": {
                    "Labels": {
                        "com.docker.compose.service": service,
                        "com.docker.compose.project.working_dir": "/srv/supabase/docker",
                        "com.docker.compose.project.config_files": ",".join(TEST_DEPLOYED_CHAIN),
                    },
                    "Env": ["BUSINESS_API_TRUSTED_PROXY_IPS=172.18.0.3"],
                },
                "HostConfig": {"LogConfig": {"Type": "json-file", "Config": {"max-size": "10m", "max-file": "3"}}},
            })
            for service in deploy._MANAGED_PRODUCTION_SERVICES
        )
    if "stat -c" in command:
        return "42\n" + "d" * 64 + "  config.yml\n"
    return None


def test_min_client_floor_accepts_verified_successor_binding_and_checks_three_points_before_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prepared_path = tmp_path / "prepared.json"
    feed_path = tmp_path / "feed-readback.json"
    prepared_path.write_text("{}", encoding="utf-8")
    feed_path.write_text('{"feed":"ready"}', encoding="utf-8")
    chain = _successor_floor_chain(tmp_path)
    binding = chain["binding"]
    monkeypatch.setattr(
        deploy,
        "_load_product_recovery_floor_chain",
        lambda **_kwargs: chain,
    )
    remote_state = {
        "env": (
            f"COSTFLOW_BUSINESS_IMAGE={CURRENT_IMAGE}\n"
            f"MIN_CLIENT_VERSION={PREVIOUS_VERSION}\n"
        ),
        "container_floor": PREVIOUS_VERSION,
    }
    events: list[str] = []
    ssh_commands: list[str] = []

    def read_remote(_values, _path):
        events.append("read-env")
        return remote_state["env"]

    def upload_remote(_values, text, _path):
        events.append("upload-env")
        remote_state["env"] = text

    def run_ssh(_values, command, *, timeout):
        ssh_commands.append(command)
        compose_stdout = _successor_floor_compose_readback(command)
        if compose_stdout is not None:
            stdout = compose_stdout
        elif "image inspect --format" in command:
            stdout = CURRENT_IMAGE + "\n"
        elif "inspect --format '{{json .}}'" in command:
            stdout = json.dumps(
                {
                    "Image": CURRENT_IMAGE,
                    "State": {"Running": True},
                    "HostConfig": {
                        "LogConfig": {
                            "Type": "json-file",
                            "Config": {"max-size": "10m", "max-file": "3"},
                        }
                    },
                }
            )
        elif "trusted-proxy-ready" in command:
            stdout = "trusted-proxy-ready\n"
        elif "force-recreate" in command:
            remote_state["container_floor"] = deploy._single_env_value(
                remote_state["env"], "MIN_CLIENT_VERSION"
            )
            stdout = ""
        elif "printenv MIN_CLIENT_VERSION" in command:
            events.append("read-container-floor")
            stdout = remote_state["container_floor"] + "\n"
        elif "printenv BUSINESS_API_TRUSTED_PROXY_IPS" in command:
            stdout = "172.18.0.3\n"
        else:
            stdout = ""
        return subprocess.CompletedProcess([], 0, stdout=stdout, stderr="")

    def public_readback(_url):
        events.append("read-public-floor")
        return remote_state["container_floor"]

    report = deploy.promote_min_client_floor(
        {
            "PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker",
            "PHASE9_SERVER_COMPOSE_FILE": "docker-compose.yml",
            "PHASE9_COSTFLOW_BUSINESS_IMAGE": CURRENT_IMAGE,
        },
        prepared_manifest_path=prepared_path,
        feed_promotion_readback_path=feed_path,
        operator_identity="release-operator",
        business_api_base_url="https://api.costflowx.com/business-api",
        production_deploy_gate=_loaded_gate_summary(),
        expected_business_image_id=CURRENT_IMAGE,
        target_version=RELEASE_VERSION,
        expected_current_version=PREVIOUS_VERSION,
        signed_build_manifest_path=tmp_path / "signed-build.json",
        post_promotion_canary_path=tmp_path / "post-promotion-canary.json",
        read_remote=read_remote,
        copy_remote=lambda _values, _source, _destination: events.append("backup-env"),
        upload_remote=upload_remote,
        run_ssh=run_ssh,
        public_readback=public_readback,
    )

    first_write = events.index("upload-env")
    assert events.index("read-env") < first_write
    assert events.index("read-container-floor") < first_write
    assert events.index("read-public-floor") < first_write
    assert report["release_version"] == RELEASE_VERSION
    assert report["schema"] == "costflow.product_recovery_floor.v1"
    assert report["binding"] == binding
    assert report["asset_set_sha256"] == SUCCESSOR_ASSET_SET_SHA256
    assert report["min_client_floor"]["before"] == PREVIOUS_VERSION
    assert report["min_client_floor"]["requested"] == RELEASE_VERSION
    assert report["container_env_readback"] == RELEASE_VERSION
    compose_commands = [command for command in ssh_commands if "docker compose" in command]
    assert compose_commands
    for command in compose_commands:
        for path in TEST_DEPLOYED_CHAIN:
            assert f"-f {path}" in command
    floor_receipt = tmp_path / "floor-receipt.json"
    floor_receipt.write_text(json.dumps(report), encoding="utf-8")
    descriptor = deploy.release_226_tail._validate_floor(
        floor_receipt,
        prepared=chain["prepared"],
        canary_path=tmp_path / "post-promotion-canary.json",
    )
    assert descriptor["schema"] == "costflow.product_recovery_floor.v1"


@pytest.mark.parametrize(
    ("remote_floor", "container_floor", "public_floor"),
    [
        ("2.2.4", "2.3.4", "2.3.4"),
        ("2.3.4", "2.2.4", "2.3.4"),
        ("2.3.4", "2.3.4", "2.2.4"),
    ],
)
def test_min_client_floor_refuses_any_prechange_readback_mismatch_before_write(
    tmp_path: Path,
    remote_floor: str,
    container_floor: str,
    public_floor: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prepared_path = tmp_path / "prepared.json"
    feed_path = tmp_path / "feed-readback.json"
    prepared_path.write_text("{}", encoding="utf-8")
    feed_path.write_text("{}", encoding="utf-8")
    chain = _successor_floor_chain(tmp_path)
    monkeypatch.setattr(
        deploy,
        "_load_product_recovery_floor_chain",
        lambda **_kwargs: chain,
    )
    mutations: list[str] = []

    def run_ssh(_values, command, *, timeout):
        compose_stdout = _successor_floor_compose_readback(command)
        if compose_stdout is not None:
            stdout = compose_stdout
        elif "image inspect --format" in command:
            stdout = CURRENT_IMAGE + "\n"
        elif "trusted-proxy-ready" in command:
            stdout = "trusted-proxy-ready\n"
        elif "printenv MIN_CLIENT_VERSION" in command:
            stdout = container_floor + "\n"
        else:
            raise AssertionError(f"unexpected command before write: {command}")
        return subprocess.CompletedProcess([], 0, stdout=stdout, stderr="")

    with pytest.raises(RuntimeError, match="pre-change readback mismatch"):
        deploy.promote_min_client_floor(
            {
                "PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker",
                "PHASE9_SERVER_COMPOSE_FILE": "docker-compose.yml",
                "PHASE9_COSTFLOW_BUSINESS_IMAGE": CURRENT_IMAGE,
            },
            prepared_manifest_path=prepared_path,
            feed_promotion_readback_path=feed_path,
            operator_identity="release-operator",
            business_api_base_url="https://api.costflowx.com/business-api",
            production_deploy_gate=_loaded_gate_summary(),
            expected_business_image_id=CURRENT_IMAGE,
            target_version=RELEASE_VERSION,
            expected_current_version="2.3.4",
            signed_build_manifest_path=tmp_path / "signed-build.json",
            post_promotion_canary_path=tmp_path / "post-promotion-canary.json",
            read_remote=lambda _values, _path: (
                f"COSTFLOW_BUSINESS_IMAGE={CURRENT_IMAGE}\n"
                f"MIN_CLIENT_VERSION={remote_floor}\n"
            ),
            copy_remote=lambda *_args: mutations.append("copy"),
            upload_remote=lambda *_args: mutations.append("upload"),
            run_ssh=run_ssh,
            public_readback=lambda _url: public_floor,
        )

    assert mutations == []


def test_min_client_floor_failure_restores_prior_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared_path = tmp_path / "prepared.json"
    feed_path = tmp_path / "feed-readback.json"
    prepared_path.write_text("{}", encoding="utf-8")
    feed_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        deploy,
        "_load_feed_promotion_binding",
        lambda **_kwargs: (
            {"binding": {"release_version": "2.2.2"}},
            {
                "feed_readback": {
                    "release_version": "2.2.2",
                    "verified_at": "2026-07-19T01:00:00+00:00",
                }
            },
        ),
    )
    original = (
        f"COSTFLOW_BUSINESS_IMAGE={CURRENT_IMAGE}\n"
        "MIN_CLIENT_VERSION=2.2.1\nPRIVATE_VALUE=must-not-leak\n"
    )
    remote_state = {"env": original, "container_floor": "2.2.1"}
    uploads: list[str] = []
    restarts = 0

    def upload_remote(_values, text, _path):
        uploads.append(text)
        remote_state["env"] = text

    def run_ssh(_values, command, *, timeout):
        nonlocal restarts
        if "image inspect --format" in command:
            return subprocess.CompletedProcess([], 0, stdout=CURRENT_IMAGE + "\n", stderr="")
        if "inspect --format '{{json .}}'" in command:
            return subprocess.CompletedProcess(
                [],
                0,
                stdout=json.dumps(
                    {
                        "Image": CURRENT_IMAGE,
                        "State": {"Running": True},
                        "HostConfig": {
                            "LogConfig": {
                                "Type": "json-file",
                                "Config": {"max-size": "10m", "max-file": "3"},
                            }
                        },
                    }
                ),
                stderr="",
            )
        if "trusted-proxy-ready" in command:
            return subprocess.CompletedProcess([], 0, stdout="trusted-proxy-ready\n", stderr="")
        if "force-recreate" in command:
            restarts += 1
            remote_state["container_floor"] = deploy._single_env_value(
                remote_state["env"], "MIN_CLIENT_VERSION"
            )
        if "printenv MIN_CLIENT_VERSION" in command:
            stdout = remote_state["container_floor"] + "\n"
        elif "printenv BUSINESS_API_TRUSTED_PROXY_IPS" in command:
            stdout = "172.18.0.3\n"
        else:
            stdout = ""
        return subprocess.CompletedProcess([], 0, stdout=stdout, stderr="")

    with pytest.raises(RuntimeError, match="readback mismatch"):
        deploy.promote_min_client_floor(
            {
                "PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker",
                "PHASE9_SERVER_COMPOSE_FILE": "docker-compose.yml",
                "PHASE9_COSTFLOW_BUSINESS_IMAGE": CURRENT_IMAGE,
            },
            prepared_manifest_path=prepared_path,
            feed_promotion_readback_path=feed_path,
            operator_identity="release-operator",
            business_api_base_url="https://api.costflowx.com/business-api",
            production_deploy_gate=_loaded_gate_summary(),
            expected_business_image_id=CURRENT_IMAGE,
            read_remote=lambda _values, _path: remote_state["env"],
            copy_remote=lambda _values, _source, _destination: None,
            upload_remote=upload_remote,
            run_ssh=run_ssh,
            public_readback=lambda _url: "2.2.1",
        )

    assert uploads[-1] == original
    assert remote_state["env"] == original
    assert restarts == 2


@pytest.mark.parametrize(
    ("failed_restore_point", "expected_error"),
    [
        ("remote_env", "remote_env_floor_restore_failed"),
        ("container", "container_floor_restore_failed"),
        ("business_api", "business_api_floor_restore_failed"),
    ],
)
def test_min_client_floor_fails_closed_when_any_rollback_readback_is_not_restored(
    tmp_path: Path,
    failed_restore_point: str,
    expected_error: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prepared_path = tmp_path / "prepared.json"
    feed_path = tmp_path / "feed-readback.json"
    prepared_path.write_text("{}", encoding="utf-8")
    feed_path.write_text("{}", encoding="utf-8")
    chain = _successor_floor_chain(tmp_path)
    monkeypatch.setattr(
        deploy,
        "_load_product_recovery_floor_chain",
        lambda **_kwargs: chain,
    )
    original = (
        f"COSTFLOW_BUSINESS_IMAGE={CURRENT_IMAGE}\n"
        "MIN_CLIENT_VERSION=2.3.4\nPRIVATE_VALUE=must-not-leak\n"
    )
    remote_state = {
        "env": original,
        "container_floor": "2.3.4",
        "restarts": 0,
        "public_reads": 0,
    }

    def read_remote(_values, _path):
        if failed_restore_point == "remote_env" and remote_state["restarts"] == 2:
            return remote_state["env"].replace(
                "MIN_CLIENT_VERSION=2.3.4", f"MIN_CLIENT_VERSION={RELEASE_VERSION}"
            )
        return remote_state["env"]

    def upload_remote(_values, text, _path):
        remote_state["env"] = text

    def run_ssh(_values, command, *, timeout):
        compose_stdout = _successor_floor_compose_readback(command)
        if compose_stdout is not None:
            stdout = compose_stdout
        elif "image inspect --format" in command:
            stdout = CURRENT_IMAGE + "\n"
        elif "inspect --format '{{json .}}'" in command:
            stdout = json.dumps(
                {
                    "Image": CURRENT_IMAGE,
                    "State": {"Running": True},
                    "HostConfig": {
                        "LogConfig": {
                            "Type": "json-file",
                            "Config": {"max-size": "10m", "max-file": "3"},
                        }
                    },
                }
            )
        elif "trusted-proxy-ready" in command:
            stdout = "trusted-proxy-ready\n"
        elif "force-recreate" in command:
            remote_state["restarts"] += 1
            remote_state["container_floor"] = deploy._single_env_value(
                remote_state["env"], "MIN_CLIENT_VERSION"
            )
            stdout = ""
        elif "printenv MIN_CLIENT_VERSION" in command:
            if failed_restore_point == "container" and remote_state["restarts"] == 2:
                stdout = f"{RELEASE_VERSION}\n"
            else:
                stdout = remote_state["container_floor"] + "\n"
        elif "printenv BUSINESS_API_TRUSTED_PROXY_IPS" in command:
            stdout = "172.18.0.3\n"
        else:
            stdout = ""
        return subprocess.CompletedProcess([], 0, stdout=stdout, stderr="")

    def public_readback(_url):
        remote_state["public_reads"] += 1
        if remote_state["public_reads"] == 2:
            return "readback-failure"
        if failed_restore_point == "business_api" and remote_state["public_reads"] == 3:
            return RELEASE_VERSION
        return "2.3.4"

    with pytest.raises(RuntimeError, match=expected_error):
        deploy.promote_min_client_floor(
            {
                "PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker",
                "PHASE9_SERVER_COMPOSE_FILE": "docker-compose.yml",
                "PHASE9_COSTFLOW_BUSINESS_IMAGE": CURRENT_IMAGE,
            },
            prepared_manifest_path=prepared_path,
            feed_promotion_readback_path=feed_path,
            operator_identity="release-operator",
            business_api_base_url="https://api.costflowx.com/business-api",
            production_deploy_gate=_loaded_gate_summary(),
            expected_business_image_id=CURRENT_IMAGE,
            target_version=RELEASE_VERSION,
            expected_current_version="2.3.4",
            signed_build_manifest_path=tmp_path / "signed-build.json",
            post_promotion_canary_path=tmp_path / "post-promotion-canary.json",
            read_remote=read_remote,
            copy_remote=lambda *_args: None,
            upload_remote=upload_remote,
            run_ssh=run_ssh,
            public_readback=public_readback,
        )

    assert remote_state["env"] == original
    assert remote_state["restarts"] == 2


def test_apply_rejects_non_production_target_before_remote_inspection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = tmp_path / "phase9.env"
    env_path.write_text("PHASE9_STAGING_DB_DSN=postgresql://staging\n", encoding="utf-8")

    def forbidden(*_args, **_kwargs):
        raise AssertionError("non-production apply must fail before remote inspection")

    monkeypatch.setattr(deploy, "build_plan", forbidden)

    with pytest.raises(SystemExit, match="only supports --target prod"):
        deploy.main(
            [
                "--path",
                str(env_path),
                "--target",
                "staging",
                "--apply",
            ]
        )


def test_release_source_binding_requires_clean_exact_checkout_and_archive(
    tmp_path: Path,
) -> None:
    archive = tmp_path / "source.zip"
    archive.write_bytes(b"release source")
    commit = "a" * 40
    tree = "b" * 40
    business_scenario, expected_binding = _write_business_scenario(
        tmp_path,
        archive=archive,
        commit=commit,
        tree=tree,
    )

    def clean_git_output(args: list[str]) -> str:
        return {
            ("rev-parse", "HEAD"): commit,
            ("rev-parse", "HEAD^{tree}"): tree,
            ("status", "--porcelain"): "",
        }[tuple(args)]

    binding = deploy._validate_release_source_binding(
        expected_commit=commit,
        expected_tree=tree,
        source_archive=archive,
        expected_source_archive_sha256=_sha256(archive),
        business_scenario=business_scenario,
        git_output=clean_git_output,
    )

    assert binding == expected_binding

    def dirty_git_output(args: list[str]) -> str:
        if args == ["status", "--porcelain"]:
            return " M tracked.py"
        return clean_git_output(args)

    with pytest.raises(ValueError, match="clean exact-H checkout"):
        deploy._validate_release_source_binding(
            expected_commit=commit,
            expected_tree=tree,
            source_archive=archive,
            expected_source_archive_sha256=_sha256(archive),
            business_scenario=business_scenario,
            git_output=dirty_git_output,
        )


@pytest.mark.parametrize(
    ("with_chain", "post_log_rotated", "sudo_only_stage"),
    [
        (False, True, None), (True, True, None), (True, False, None),
        (True, True, "apply"), (True, True, "ledger"), (True, True, "schema"),
        (True, True, "apply-denied"),
        (True, True, "reopen-denied"),
    ],
)
@pytest.mark.parametrize("release_version", ["2.2.2", RELEASE_VERSION])
@pytest.mark.gate_b
def test_deploy_prebuilt_restart_and_readback_are_all_required(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_chain: bool, post_log_rotated: bool,
    sudo_only_stage: str | None, release_version: str, candidate_profile: str | None = None,
) -> None:
    binding = {
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_path": str(tmp_path / "source.zip"),
        "source_archive_sha256": "c" * 64,
        "source_archive_bytes": 123,
    }
    plan = {
        "server_dir": "/srv/supabase/docker",
        "compose_path": "/srv/supabase/docker/docker-compose.yml",
        "recovery_run_id": f"cutover-{RELEASE_VERSION}-001",
    }
    if with_chain:
        plan["compose_chain"] = [{"path": path, "bytes": 42, "sha256": "d" * 64} for path in TEST_DEPLOYED_CHAIN]
    commands: list[str] = []
    sudo_verified: list[str] = []
    migration_roles: list[str] = []
    contracts = deploy._migration_contracts(release_version, candidate_migration_profile=candidate_profile)

    def fake_ssh(_values, command: str, *, timeout: int = 60):
        commands.append(command)
        if '"id":"{{.Id}}"' in command:
            stdout = _database_clients_stdout()
        elif "-d template1" in command:
            sql = _database_statement(command)
            if "create database" in sql.lower():
                stdout = json.dumps(_rollback_clone(plan))
            elif "$reopen$" in sql:
                stdout = ""
            else:
                stdout = json.dumps(_database_identity())
        elif "supplier-retirement-ready" in command:
            stdout = "supplier-retirement-ready"
        elif "http://127.0.0.1:8080/ready" in command:
            stdout = "business-ready"
        elif "config --services" in command:
            stdout = "business_api\nprojection_job_executor\ndiagnostics_retention\nkong\n"
        elif "trusted-proxy-ready" in command:
            stdout = "trusted-proxy-ready\n"
        elif "config --format json" in command:
            stdout = json.dumps({"services": {
                name: {"image": CURRENT_IMAGE, "pull_policy": "never"}
                for name in deploy._MANAGED_PRODUCTION_SERVICES
            }})
        elif "business-quiesced" in command:
            stdout = "business-quiesced\n"
        elif "select migration_version" in command:
            stdout = _migration_ledger_stdout(contracts)
        elif "information_schema.columns" in command or "seal.validated_pair" in command:
            stdout = _migration_schema_stdout(contracts)
        elif "business_api.vendor_match_key_upgrade" in command:
            stdout = _vendor_upgrade_stdout(legacy_null_count=2)
        elif (
            f"cat /srv/supabase/docker/business_api/{deploy._RELEASE_BINDING_REMOTE_NAME}"
            in command
        ):
            stdout = json.dumps(binding)
        elif "inspect --format '{{json .}}'" in command:
            stdout = "\n".join(
                [
                    json.dumps(
                        {
                            "Id": "container-business",
                            "Image": CURRENT_IMAGE,
                            "Config": {
                                "Labels": {
                                    "com.docker.compose.service": "business_api",
                                },
                                "Env": ["BUSINESS_API_TRUSTED_PROXY_IPS=172.18.0.3", "BUSINESS_PROJECT_PUBLICATION_MODE=eager", "BUSINESS_SCALAR_EDIT_MODE=", "BUSINESS_SOURCE_FLOW_DELTAS=0"],
                            },
                            "State": {"Running": True},
                            "HostConfig": {
                                "LogConfig": {
                                    "Type": "json-file",
                                    "Config": {"max-size": "10m", "max-file": "3"},
                                }
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "Id": "container-projection",
                            "Image": CURRENT_IMAGE,
                            "Config": {
                                "Labels": {
                                    "com.docker.compose.service": "projection_job_executor",
                                },
                                "Env": ["BUSINESS_PROJECT_PUBLICATION_MODE=eager", "BUSINESS_SCALAR_EDIT_MODE=", "BUSINESS_SOURCE_FLOW_DELTAS=0"],
                            },
                            "State": {"Running": True},
                            "HostConfig": {
                                "LogConfig": {
                                    "Type": "json-file",
                                    "Config": {"max-size": "10m", "max-file": "3"},
                                }
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "Id": "container-retention",
                            "Image": CURRENT_IMAGE,
                            "Config": {
                                "Labels": {
                                    "com.docker.compose.service": "diagnostics_retention",
                                }
                            },
                            "State": {"Running": True},
                            "HostConfig": {
                                "LogConfig": {
                                    "Type": "json-file",
                                    "Config": {"max-size": "10m", "max-file": "3"},
                                }
                            },
                        }
                    ),
                ]
            )
        else:
            stdout = ""
        return subprocess.CompletedProcess(["ssh"], 0, stdout=stdout, stderr="")

    def checked_ssh(values, command: str, *, timeout: int = 60):
        result = fake_ssh(values, command, timeout=timeout)
        if (sudo_only_stage == "reopen-denied" and " start " in command
                and _database_clients()[0]["id"] in command):
            return subprocess.CompletedProcess([], 7, stdout="", stderr="connection lost after start")
        stage_markers = {
            "apply": "base64 -d",
            "apply-denied": "base64 -d",
            "ledger": "select migration_version",
            "schema": "information_schema.columns",
        }
        selected_database_command = (
            command == deploy._migration_apply_command(contracts)
            if sudo_only_stage in {"apply", "apply-denied"}
            else sudo_only_stage in stage_markers and stage_markers[sudo_only_stage] in command
        )
        if selected_database_command:
            script = ("DENY_MIGRATION=yes\n" if sudo_only_stage == "apply-denied" else "") + """
set -eu
docker() {
    if [ "${DOCKER_AUTH:-no}" != yes ]; then
        printf '%s\n' 'permission denied while trying to connect to the Docker daemon socket' >&2
        return 1
    fi
    test "$1" = exec
    if [ "$2" = -i ]; then
        transaction=$(cat)
        test "${transaction#begin;}" != "$transaction"
        test "${transaction%commit;}" != "$transaction"
        while [ "$#" -gt 0 ] && [ "$1" != -U ]; do shift; done
        test "$#" -ge 2
        printf 'migration-role:%s\\n' "$2"
        if [ "$2" != supabase_admin ] || [ "${DENY_MIGRATION:-no}" = yes ]; then
            printf '%s\\n' 'ERROR: must be owner of table business_flow_projection_leaf_rows' >&2
            return 3
        fi
    fi
    printf '%s\n' 'sudo-database-command-ready'
}
sudo() {
    test "$1" = -n
    shift
    DOCKER_AUTH=yes "$@"
}
""" + command
            shell_command = _real_bash_command("-s")
            completed = subprocess.run(
                shell_command, input=script.encode("utf-8"), check=False,
                capture_output=True, timeout=30,
            )
            stdout = completed.stdout.decode("utf-8", errors="replace")
            migration_roles.extend(
                line.removeprefix("migration-role:")
                for line in stdout.splitlines() if line.startswith("migration-role:")
            )
            if completed.returncode:
                return subprocess.CompletedProcess(
                    ["ssh"], completed.returncode, stdout=stdout,
                    stderr=completed.stderr.decode("utf-8", errors="replace"),
                )
            assert stdout.splitlines()[-1] == "sudo-database-command-ready"
            sudo_verified.append(sudo_only_stage)
        if "inspect --format '{{json .}}'" in command and not post_log_rotated:
            rows = [json.loads(line) for line in result.stdout.splitlines()]
            for row in rows:
                row["HostConfig"]["LogConfig"]["Config"] = {}
            result.stdout = "\n".join(json.dumps(row) for row in rows)
        return result

    monkeypatch.setattr(deploy, "_ssh", checked_ssh)
    def checkpoint():
        assert plan["database_recovery"]["stage"] == "clone_verified"
        assert plan["database_recovery"]["public_entry_reopened"] is False
        commands.append("checkpoint:durable")

    maintenance = {"on_database_prepared": checkpoint} if release_version == RELEASE_VERSION else {}
    if candidate_profile:
        maintenance["candidate_migration_profile"] = candidate_profile
    if sudo_only_stage == "reopen-denied":
        if release_version == "2.2.2":
            # The legacy path restarts Kong through compose and has no database
            # cutback window; its ordinary terminal remains covered below.
            sudo_only_stage = None
        else:
            with pytest.raises(RuntimeError, match="database:reopen-public-entry failed with rc=7"):
                deploy._deploy_restart_readback({}, plan, release_source_binding=binding,
                    expected_business_image_id=CURRENT_IMAGE, release_version=release_version, **maintenance)
            assert plan["database_recovery"]["public_entry_reopened"] is True
            assert plan["database_recovery"]["stage"] == "opening_public_entry"
            before = len(commands)
            with pytest.raises(RuntimeError, match="after public entry may have reopened"):
                deploy._restore_upgrade_maintenance({}, plan, {})
            assert len(commands) == before
            return
    migration_stage = "migration:apply-045-086" if release_version == RELEASE_VERSION else "migration:apply-042-044"
    if candidate_profile:
        migration_stage = "migration:apply-candidate-059"
    if sudo_only_stage == "apply-denied":
        with pytest.raises(RuntimeError, match=migration_stage + " failed with rc=3"):
            deploy._deploy_restart_readback(
                {}, plan, release_source_binding=binding, expected_business_image_id=CURRENT_IMAGE,
                release_version=release_version,
                **maintenance,
            )
        assert migration_roles == ["supabase_admin"]
        assert not any(" up -d " in command or " restart " in command for command in commands)
        assert any(" stop " in command for command in commands) == (release_version == RELEASE_VERSION)
        return
    if not post_log_rotated:
        with pytest.raises(RuntimeError, match="log rotation"):
            deploy._deploy_restart_readback(
                {}, plan, release_source_binding=binding, expected_business_image_id=CURRENT_IMAGE,
                release_version=release_version,
                **maintenance,
            )
        return

    steps, readback = deploy._deploy_restart_readback(
        {},
        plan,
        release_source_binding=binding,
        expected_business_image_id=CURRENT_IMAGE,
        release_version=release_version,
        **maintenance,
    )

    assert [step.name for step in steps] == [
        "verify:compose",
        "verify:trusted-proxy-topology",
        migration_stage,
        "migration:readback",
        "deploy:quiesce-business-writers" if release_version == RELEASE_VERSION else "deploy:quiesce-business-api",
        "upgrade:vendor-match-keys",
        "deploy:restart",
        "readback:trusted-proxy-topology",
        "readback:vendor-match-keys",
        "evidence:local-release-source",
        "readback:containers",
    ]
    assert not any(" build " in item or "--build" in item for item in commands)
    if release_version == RELEASE_VERSION:
        upgrades = [item for item in commands if " run " in item]
        assert len(upgrades) == 2
        token = plan["database_recovery"]["run_token"]
        for upgrade in upgrades:
            assert " run --rm --no-deps -T --name costflow-230-" in upgrade
            assert f"--label com.costflow.recovery-token={token} business_api " in upgrade
            assert "--no-build" not in upgrade and "--pull" not in upgrade
    vendor_readback = next(item for item in commands if
                           " exec -T business_api python -m business_api.vendor_match_key_upgrade" in item)
    stages = [item["stage"] for item in readback["command_receipts"]]
    assert stages.index("deploy:restart") < stages.index("readback:containers") < stages.index("readback:vendor-match-keys")
    assert " run " not in vendor_readback
    if with_chain:
        for command in commands:
            if "docker compose" in command:
                for path in TEST_DEPLOYED_CHAIN:
                    assert f"-f {path}" in command
    assert any(
        " up -d --no-deps --no-build --pull never business_api "
        "projection_job_executor diagnostics_retention" in item
        for item in commands
    )
    assert any(" restart kong" in item for item in commands) == (release_version == "2.2.2")
    assert readback["release_source"] == binding
    assert readback["migration"]["verified"] is True
    assert readback["migration"]["ordered_versions"] == [item["version"] for item in contracts]
    assert readback["migration"]["schema_identity_count"] == len(set().union(
        *(deploy._MIGRATION_SCHEMA_TOKENS[item["version"]] for item in contracts)))
    if release_version == RELEASE_VERSION:
        stop = next(index for index, command in enumerate(commands) if " stop " in command)
        migration = commands.index(deploy._migration_apply_command(contracts))
        checkpoint_index = commands.index("checkpoint:durable")
        assert stop < checkpoint_index < migration
        clients = _database_clients()
        assert len(clients) == 9
        assert all(client["id"] in commands[stop] for client in clients)
        stages = [item["stage"] for item in readback["command_receipts"]]
        assert stages.index("database:create-rollback-clone") < stages.index(migration_stage)
        assert stages.index(migration_stage) < stages.index("upgrade:supplier-retirement") < stages.index("deploy:restart")
        assert (stages.index("readback:database-ready") < stages.index("database:restart-internal-clients")
                < stages.index("database:reopen-public-entry") < stages.index("readback:trusted-proxy-topology"))
        assert plan["database_recovery"]["stage"] == "public_entry_open"
    assert readback["vendor_match_key_upgrade"]["before_restart"]["updated_count"] == 2
    assert set(readback["services"]) == set(deploy._MANAGED_PRODUCTION_SERVICES)
    assert all(item["running"] is True for item in readback["services"].values())
    assert readback["trusted_proxy_verified"] is True
    assert readback["services"]["business_api"]["trusted_proxy_verified"] is True
    assert readback["services"]["diagnostics_retention"]["trusted_proxy_verified"] is False
    assert sudo_verified == ([sudo_only_stage] if sudo_only_stage else [])
    assert migration_roles == (["supabase_admin"] if sudo_only_stage == "apply" else [])


def test_current_release_refuses_059_only_before_external_actions(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("obsolete migration profile reached an external operation")

    monkeypatch.setattr(deploy, "_ssh", forbidden)
    with pytest.raises(RuntimeError, match="requires migration 086"):
        deploy._deploy_restart_readback({}, {}, release_source_binding={},
            expected_business_image_id="", release_version=RELEASE_VERSION,
            candidate_migration_profile=deploy.CANDIDATE_059_PROFILE)


@pytest.mark.parametrize("service_name", deploy._MANAGED_PRODUCTION_SERVICES)
@pytest.mark.parametrize("drift", ["image", "build", "pull", "missing"])
def test_successor_compose_policy_rejects_drift_before_quiesce(
    monkeypatch: pytest.MonkeyPatch, service_name: str, drift: str,
) -> None:
    services = {
        name: {"image": CURRENT_IMAGE, "pull_policy": "never"}
        for name in deploy._MANAGED_PRODUCTION_SERVICES
    }
    if drift == "missing":
        del services[service_name]
    elif drift == "build":
        services[service_name]["build"] = {"context": "/inherited/source"}
    elif drift == "image":
        services[service_name]["image"] = ROLLBACK_IMAGE
    else:
        services[service_name]["pull_policy"] = "always"
    commands = []

    def fake_ssh(_values, command, *, timeout):
        commands.append(command)
        return subprocess.CompletedProcess(
            ["ssh"], 0, stdout=json.dumps({"services": services}), stderr=""
        )

    monkeypatch.setattr(deploy, "_ssh", fake_ssh)
    with pytest.raises(RuntimeError, match="prebuilt compose image/build/pull policy"):
        deploy._deploy_restart_readback(
            {}, {"server_dir": "/srv/supabase", "compose_path": "/srv/supabase/compose.yml"},
            release_source_binding={}, expected_business_image_id=CURRENT_IMAGE,
            release_version=RELEASE_VERSION,
        )
    assert len(commands) == 1
    assert "config --format json" in commands[0]
    assert " stop " not in commands[0] and " run " not in commands[0]


@pytest.mark.parametrize("payload", ["not-json", "[]", "{}", '{"services": []}'])
def test_prebuilt_compose_policy_rejects_invalid_readback(payload: str) -> None:
    with pytest.raises(RuntimeError, match="prebuilt compose config"):
        deploy._parse_prebuilt_compose_services(payload, expected_image_id=CURRENT_IMAGE)


def test_migration_readback_rejects_missing_044_ledger() -> None:
    contracts = deploy._migration_contracts()

    with pytest.raises(RuntimeError, match="ordered migration ledger"):
        deploy._parse_migration_readback(
            ledger_stdout=_migration_ledger_stdout(contracts[:2]),
            schema_stdout=_migration_schema_stdout(),
            contracts=contracts,
        )


def test_migration_readback_rejects_wrong_043_generated_expression() -> None:
    altered = dict(deploy._MIGRATION_043_GENERATED_EXPRESSIONS)
    altered["contract_match_code"] = "lower(recognized_cost_code)"
    schema_stdout = _migration_schema_stdout().replace(
        json.dumps(deploy._MIGRATION_043_GENERATED_EXPRESSIONS, sort_keys=True),
        json.dumps(altered, sort_keys=True),
    )

    with pytest.raises(RuntimeError, match="generated expression identity"):
        deploy._parse_migration_readback(
            ledger_stdout=_migration_ledger_stdout(),
            schema_stdout=schema_stdout,
            contracts=deploy._migration_contracts(),
        )


def test_deploy_rejects_incomplete_vendor_resolution_coverage_before_readiness() -> None:
    payload = json.loads(_vendor_upgrade_stdout())
    payload["resolution_coverage"].update(
        {
            "current_resolution_count": 2,
            "missing_resolution_count": 1,
            "verified": False,
        }
    )

    with pytest.raises(RuntimeError, match="not verified"):
        deploy._parse_vendor_match_key_upgrade(json.dumps(payload))


def test_deploy_failure_reports_stage_and_hashes_without_remote_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_ssh(_values, command: str, *, timeout: int = 60):
        if "config --services" in command:
            return subprocess.CompletedProcess(
                ["ssh"],
                0,
                stdout="business_api\nprojection_job_executor\ndiagnostics_retention\n",
                stderr="",
            )
        if "trusted-proxy-ready" in command:
            return subprocess.CompletedProcess(
                ["ssh"], 0, stdout="trusted-proxy-ready\n", stderr=""
            )
        if "select migration_version" in command:
            return subprocess.CompletedProcess(
                ["ssh"],
                0,
                stdout=_migration_ledger_stdout(),
                stderr="",
            )
        if "information_schema.columns" in command:
            return subprocess.CompletedProcess(
                ["ssh"],
                0,
                stdout=_migration_schema_stdout(),
                stderr="",
            )
        if "base64 -d" in command:
            return subprocess.CompletedProcess(["ssh"], 0, stdout="", stderr="")
        return subprocess.CompletedProcess(
            ["ssh"],
            23,
            stdout="remote output with sensitive detail",
            stderr="remote stderr with sensitive detail",
        )

    monkeypatch.setattr(deploy, "_ssh", fake_ssh)

    with pytest.raises(RuntimeError) as captured:
        deploy._deploy_restart_readback(
            {},
            {
                "server_dir": "/srv/supabase/docker",
                "compose_path": "/srv/supabase/docker/docker-compose.yml",
            },
            release_source_binding={
                "commit": "a" * 40,
                "tree": "b" * 40,
                "source_archive_sha256": "c" * 64,
            },
            expected_business_image_id=CURRENT_IMAGE,
        )

    message = str(captured.value)
    assert "deploy:quiesce-business-api" in message
    assert "rc=23" in message
    assert "stdout_sha256=" in message
    assert "stderr_sha256=" in message
    assert "sensitive detail" not in message


def test_apply_requires_complete_rollback_binding_before_remote_inspection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = tmp_path / "phase9.env"
    env_path.write_text("PHASE9_PROD_DB_DSN=postgresql://prod\n", encoding="utf-8")
    inspected = False

    def forbidden_build_plan(*_args, **_kwargs):
        nonlocal inspected
        inspected = True
        raise AssertionError("remote inspection must not start")

    monkeypatch.setattr(deploy, "build_plan", forbidden_build_plan)

    with pytest.raises(SystemExit, match="cutover-run-id"):
        deploy.main(
            [
                "--path",
                str(env_path),
                "--target",
                "prod",
                "--apply",
                "--json-out",
                str(tmp_path / "deploy.json"),
            ]
        )

    assert inspected is False


def test_apply_rejects_report_path_that_aliases_rollback_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = tmp_path / "phase9.env"
    env_path.write_text("PHASE9_PROD_DB_DSN=postgresql://prod\n", encoding="utf-8")
    reopen = _write_public_reopen_evidence(tmp_path)
    shared_out = tmp_path / "shared.json"
    inspected = False

    def forbidden_build_plan(*_args, **_kwargs):
        nonlocal inspected
        inspected = True
        raise AssertionError("remote inspection must not start")

    monkeypatch.setattr(deploy, "build_plan", forbidden_build_plan)

    with pytest.raises(ValueError, match="must be different"):
        deploy.main(
            [
                "--path",
                str(env_path),
                "--target",
                "prod",
                "--apply",
                "--cutover-run-id",
                "cutover-2.2.2-001",
                "--operator-identity",
                "release-operator",
                "--public-8443-reopen-evidence",
                str(reopen),
                "--rollback-evidence-out",
                str(shared_out),
                "--json-out",
                str(shared_out),
            ]
        )

    assert inspected is False


def test_apply_preserves_hash_bound_source_and_exact_rollback_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reopen = _write_public_reopen_evidence(tmp_path)
    rollback_out = tmp_path / "business-api-rollback.json"
    events: list[str] = []
    source_archive_sha256 = "a" * 64
    source_archive = tmp_path / "source.zip"
    source_archive.write_bytes(b"source")

    def fake_ssh(_values, command: str, *, timeout: int = 60):
        events.append(f"ssh:{command}")
        if "image inspect --format" in command:
            stdout = CURRENT_IMAGE + "\n"
        elif "sha256sum" in command:
            stdout = source_archive_sha256 + "\n"
        else:
            stdout = ""
        return subprocess.CompletedProcess(["ssh"], 0, stdout=stdout, stderr="")

    monkeypatch.setattr(deploy, "_ssh", fake_ssh)
    monkeypatch.setattr(
        deploy,
        "_copy_remote_file",
        lambda _values, source, dest: events.append(f"copy:{source}->{dest}"),
    )
    monkeypatch.setattr(
        deploy,
        "_sync_business_api_dir",
        lambda _values: events.append("sync:business_api"),
    )
    monkeypatch.setattr(
        deploy,
        "_upload_text",
        lambda _values, _text, path: events.append(f"upload:{path}"),
    )
    monkeypatch.setattr(
        deploy,
        "_deploy_restart_readback",
        lambda _values, _plan, *, release_source_binding, expected_business_image_id, release_version: (
            [deploy._step("deploy:mock", "pass", "mocked")],
            {
                "release_source": release_source_binding,
                "services": {
                    "business_api": {"running": True},
                    "diagnostics_retention": {"running": True},
                },
            },
        ),
    )
    values = {
        "PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker",
        "PHASE9_SSH_HOST": "server.example",
        "PHASE9_SSH_USER": "operator",
        "PHASE9_SSH_KEY_PATH": str(tmp_path / "id_ed25519"),
        "PHASE9_COSTFLOW_BUSINESS_IMAGE": CURRENT_IMAGE,
    }
    plan = {
        "server_dir": "/srv/supabase/docker",
        "env_path": "/srv/supabase/docker/.env",
        "compose_path": "/srv/supabase/docker/docker-compose.yml",
        "kong_path": "/srv/supabase/docker/volumes/api/kong.yml",
        "env_changed": True,
        "compose_changed": True,
        "kong_changed": True,
        "env_new": "MIN_CLIENT_VERSION=2.2.2\n",
        "compose_new": "services: {}\n",
        "kong_new": "_format_version: '2.1'\n",
    }

    release_binding: dict[str, str] = {
        "release_version": "2.2.2",
        "commit": "b" * 40,
        "tree": "c" * 40,
        "source_archive_path": str(source_archive.resolve()),
        "source_archive_sha256": _sha256(source_archive),
        "migration_ledger_hash": "d" * 64,
        "canonical_snapshot_sha256": "e" * 64,
        "fixture_manifest_sha256": "f" * 64,
        "runtime_manifest_sha256": "1" * 64,
        "oracle_profile_hash": "2" * 64,
        "database_fingerprint": "3" * 64,
    }
    production_backup = _write_production_backup_evidence(
        tmp_path,
        binding=release_binding,
    )
    steps, rollback, deployment_readback = deploy.apply_plan(
        values,
        plan,
        cutover_run_id="cutover-2.2.2-001",
        operator_identity="release-operator",
        public_8443_reopen_evidence=reopen,
        production_backup_evidence=production_backup,
        rollback_evidence_out=rollback_out,
        release_source_binding=release_binding,
        generated_at=datetime(2026, 7, 14, 2, 0, tzinfo=UTC),
        **_deploy_gate_kwargs(tmp_path),
    )

    assert steps
    assert rollback_out.is_file()
    assert rollback["schema"] == "costflow.business_api_deploy_rollback.v1"
    assert rollback["ready"] is True
    assert rollback["cutover_run_id"] == "cutover-2.2.2-001"
    assert rollback["prior_business_api"]["sha256"] == source_archive_sha256
    assert rollback["public_8443_reopen_evidence"]["sha256"] == _sha256(reopen)
    assert "phase9_full_cloud_cutover_rollback.py" in " ".join(
        rollback["commands"]["database_cutover_rollback"]
    )
    assert "business_api" in rollback["commands"]["restore_remote_shell"]
    assert "docker compose" in rollback["commands"]["restart_remote_shell"]
    assert rollback["trusted_proxy_security_overlay"]["expected_kong_ip"] == "172.18.0.3"
    assert len(rollback["trusted_proxy_security_overlay"]["sha256"]) == 64
    assert "trusted-proxy-security.override.yml" in rollback["commands"]["restore_remote_shell"]
    assert rollback["commands"]["restart_remote_shell"].count(" -f ") >= 2
    assert "trusted-proxy-ready" in rollback["commands"]["restart_remote_shell"]
    assert "printenv BUSINESS_API_TRUSTED_PROXY_IPS" in rollback["commands"]["restart_remote_shell"]
    restart_command = rollback["commands"]["restart_remote_shell"]
    first_preflight = restart_command.index("test -f /etc/nginx/sites-enabled")
    service_start = restart_command.index(" up -d --no-deps --no-build --pull never business_api")
    kong_restart = restart_command.index(" restart kong")
    second_postcheck = restart_command.index(
        "test -f /etc/nginx/sites-enabled",
        first_preflight + 1,
    )
    live_env_readback = restart_command.index("printenv BUSINESS_API_TRUSTED_PROXY_IPS")
    assert restart_command.startswith("set -eu && ")
    assert first_preflight < service_start < kong_restart < second_postcheck
    assert second_postcheck < live_env_readback
    assert "phase9_business_api_smoke.py" in " ".join(rollback["commands"]["smoke_local"])
    assert deployment_readback["release_source"] == release_binding
    assert "sync:business_api" not in events
    assert not any(deploy._RELEASE_BINDING_REMOTE_NAME in item for item in events)
    image_preflight = next(
        index for index, item in enumerate(events) if "image inspect --format" in item
    )
    first_remote_write = min(
        index
        for index, item in enumerate(events)
        if item.startswith(("copy:", "upload:"))
    )
    assert image_preflight < first_remote_write


@pytest.mark.parametrize(
    ("drift_service", "snapshot_case"),
    [(None, "valid"), *((service, "valid") for service in deploy._MANAGED_PRODUCTION_SERVICES)]
    + [(None, case) for case in ("missing", "stale", "hash", "target", "count", "open-exact", "open-range", "open-multi", "open-all", "open-protocol-all", "backup-mismatch", "chain-change", "chain-mismatch", "label-commit", "label-tree", "label-archive", "label-missing", "ddl-failure", "startup-failure", "entry-uncertain")],
)
def test_successor_apply_uses_candidate_and_rolls_back_to_verified_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drift_service: str | None, snapshot_case: str
) -> None:
    binding = _successor_binding(tmp_path)
    gate_path, gate_digest = _write_deploy_gate(tmp_path, candidate=CANDIDATE_IMAGE)
    snapshot = _write_provider_firewall_snapshot(tmp_path, case=snapshot_case)
    backup = _write_production_backup_evidence(
        tmp_path, binding=binding, release_version=RELEASE_VERSION, firewall_snapshot=snapshot
    )
    if snapshot_case == "backup-mismatch":
        backup_payload = json.loads(backup.read_text(encoding="utf-8"))
        backup_payload["backups"]["provider_firewall"]["sha256"] = "e" * 64
        backup.write_text(json.dumps(backup_payload), encoding="utf-8")
    rollback_out = tmp_path / "successor-rollback.json"
    events: list[str] = []
    hash_reads: dict[str, int] = {}
    uploads: dict[str, str] = {}
    image_labels = {
        "com.costflow.source.commit": binding["commit"],
        "com.costflow.source.tree": binding["tree"],
        "com.costflow.source.archive-sha256": binding["source_archive_sha256"],
    }

    def fake_ssh(_values, command: str, *, timeout: int = 60):
        del timeout
        events.append(command)
        if '"id":"{{.Id}}"' in command:
            clients = _database_clients()
            for client in clients:
                if client["name"].removeprefix("/") in deploy._UPGRADE_BUSINESS_CONTAINERS:
                    client["image"] = CANDIDATE_IMAGE
            stdout = _database_clients_stdout(clients)
        elif "-d template1" in command:
            sql = _database_statement(command)
            stdout = json.dumps(_database_identity(oid=1234) if "alter database postgres rename" in sql
                                else _database_identity(metadata_sha256="b" * 64))
        elif "http://127.0.0.1:8080/ready" in command:
            stdout = "business-ready"
        elif "image inspect --format" in command:
            labels = dict(image_labels)
            for case, name in (
                ("label-commit", "com.costflow.source.commit"),
                ("label-tree", "com.costflow.source.tree"),
                ("label-archive", "com.costflow.source.archive-sha256"),
            ):
                if snapshot_case == case:
                    labels[name] = "f" * len(labels[name])
            if snapshot_case == "label-missing":
                del labels["com.costflow.source.commit"]
            stdout = (
                json.dumps({"Id": CANDIDATE_IMAGE, "Config": {"Labels": labels}})
                if "{{json .}}" in command
                else CANDIDATE_IMAGE + "\n"
            )
        elif "inspect --format" in command:
            stdout = "\n".join(
                json.dumps(
                    {
                        "Id": f"container-{service}",
                        "Image": CANDIDATE_IMAGE if service == drift_service else CURRENT_IMAGE,
                        "State": {"Running": True},
                        "Config": {
                            "Labels": {
                                "com.docker.compose.service": service,
                                "com.docker.compose.project.working_dir": "/srv/supabase/docker",
                                "com.docker.compose.project.config_files": ",".join(
                                    TEST_COMPOSE_CHAIN[:-1]
                                    if snapshot_case == "chain-mismatch" and service == "business_api"
                                    else TEST_COMPOSE_CHAIN
                                ),
                            },
                            "Env": ["BUSINESS_API_TRUSTED_PROXY_IPS=172.18.0.3"],
                        },
                        "HostConfig": {
                            "LogConfig": {
                                "Type": "json-file",
                                "Config": {},
                            }
                        },
                    }
                )
                for service in deploy._MANAGED_PRODUCTION_SERVICES
            )
        elif "stat -c" in command:
            path = next((path for path in TEST_COMPOSE_CHAIN if path in command), "backup")
            uploaded_path = next((path for path in uploads if path in command), None)
            if uploaded_path is not None:
                content = uploads[uploaded_path].encode()
                stdout = f"{len(content)}\n{hashlib.sha256(content).hexdigest()}  {uploaded_path}\n"
                return subprocess.CompletedProcess(["ssh"], 0, stdout=stdout, stderr="")
            hash_reads[path] = hash_reads.get(path, 0) + 1
            digest = "d" * 64
            if snapshot_case == "chain-change" and hash_reads[path] > 1:
                digest = "e" * 64
            stdout = f"42\n{digest}  {path}\n"
        elif "sha256sum" in command:
            stdout = "d" * 64 + "\n"
        else:
            stdout = ""
        return subprocess.CompletedProcess(["ssh"], 0, stdout=stdout, stderr="")

    monkeypatch.setattr(deploy, "_ssh", fake_ssh)
    def fake_upload(_values, text, path):
        uploads[path] = text
        events.append(f"upload:{path}")

    monkeypatch.setattr(deploy, "_upload_text", fake_upload)

    def fake_restart(
        _values, _plan, *, release_source_binding, expected_business_image_id, release_version,
        on_database_prepared,
    ):
        assert not rollback_out.exists()
        _plan["database_recovery"] = _prepared_recovery(_plan)
        events.append("database:clone-verified")
        on_database_prepared()
        assert json.loads(rollback_out.read_text(encoding="utf-8"))["ready"] is True
        events.append("deploy:restart")
        assert release_version == RELEASE_VERSION
        assert expected_business_image_id == CANDIDATE_IMAGE
        assert [item["path"] for item in _plan["compose_chain"][:5]] == TEST_COMPOSE_CHAIN
        assert len(_plan["compose_chain"]) == 6
        overlay = uploads[_plan["compose_chain"][-1]["path"]]
        assert overlay.count(CANDIDATE_IMAGE) == 3
        assert overlay.count("build: !reset null") == 3
        assert overlay.count("pull_policy: never") == 3
        for key, value in {
            "COSTFLOW_IMAGE_SOURCE_COMMIT": binding["commit"],
            "COSTFLOW_IMAGE_SOURCE_TREE": binding["tree"],
            "COSTFLOW_IMAGE_SOURCE_ARCHIVE_SHA256": binding["source_archive_sha256"],
        }.items():
            assert overlay.count(f'{key}: "{value}"') == 3
        if snapshot_case in {"ddl-failure", "startup-failure", "entry-uncertain"}:
            _plan["database_recovery"]["stage"] = "opening_public_entry" if snapshot_case == "entry-uncertain" else "upgrading"
            _plan["database_recovery"]["public_entry_reopened"] = snapshot_case == "entry-uncertain"
            raise RuntimeError("simulated " + snapshot_case)
        return [], {"release_source": release_source_binding}

    monkeypatch.setattr(deploy, "_deploy_restart_readback", fake_restart)
    values = {
        "PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker",
        "PHASE9_COSTFLOW_BUSINESS_IMAGE": CANDIDATE_IMAGE,
        "PHASE9_SSH_HOST": "124.223.205.189",
    }
    plan = {
        "server_dir": "/srv/supabase/docker",
        "env_path": "/srv/supabase/docker/.env",
        "compose_path": "/srv/supabase/docker/docker-compose.yml",
        "kong_path": "/srv/supabase/docker/volumes/api/kong.yml",
        "env_changed": True,
        "compose_changed": True,
        "kong_changed": False,
        "env_new": "MIN_CLIENT_VERSION=2.3.4\n",
        "compose_new": "services: {}\n",
        "kong_new": "",
    }
    kwargs = {
        "cutover_run_id": f"cutover-{RELEASE_VERSION}-001",
        "operator_identity": "release-operator",
        "public_8443_reopen_evidence": None,
        "provider_firewall_snapshot": None if snapshot_case == "missing" else snapshot,
        "expected_provider_firewall_snapshot_sha256": "f" * 64 if snapshot_case == "hash" else _sha256(snapshot),
        "production_backup_evidence": backup,
        "production_deploy_gate": gate_path,
        "expected_production_deploy_gate_sha256": gate_digest,
        "expected_backup_target_sha256": BACKUP_TARGET,
        "expected_current_image_ids": {CURRENT_IMAGE},
        "expected_rollback_image_ids": {ROLLBACK_IMAGE},
        "expected_business_current_image_id": CURRENT_IMAGE,
        "expected_business_image_id": CANDIDATE_IMAGE,
        "expected_business_rollback_image_id": ROLLBACK_IMAGE,
        "rollback_evidence_out": rollback_out,
        "release_source_binding": binding,
        "release_version": RELEASE_VERSION,
        "generated_at": datetime(2026, 7, 14, 2, 0, tzinfo=UTC),
    }
    if snapshot_case.startswith("label-"):
        with pytest.raises(RuntimeError, match="source label"):
            deploy.apply_plan(values, plan, **kwargs)
        assert not rollback_out.exists()
        assert not any("mkdir" in event or "upload:" in event or "cp " in event for event in events)
        assert "deploy:restart" not in events
        return
    if snapshot_case not in {"valid", "chain-change", "chain-mismatch", "ddl-failure", "startup-failure", "entry-uncertain"}:
        with pytest.raises((ValueError, SystemExit), match="firewall"):
            deploy.apply_plan(values, plan, **kwargs)
        assert events == []
        assert not rollback_out.exists()
        return
    if snapshot_case.startswith("chain-"):
        with pytest.raises(RuntimeError, match="compose"):
            deploy.apply_plan(values, plan, **kwargs)
        assert not rollback_out.exists()
        assert not any("mkdir" in event or "upload:" in event or "cp " in event for event in events)
        return
    if drift_service:
        with pytest.raises(RuntimeError, match="service readback"):
            deploy.apply_plan(values, plan, **kwargs)
        assert not rollback_out.exists()
        assert not any("mkdir" in event or "cp " in event or "upload:" in event for event in events)
        assert "deploy:restart" not in events
        return

    if snapshot_case in {"ddl-failure", "startup-failure", "entry-uncertain"}:
        uncertain = snapshot_case == "entry-uncertain"
        message = "automatic restore was not completed" if uncertain else "previous services were restored"
        with pytest.raises(RuntimeError, match=message):
            deploy.apply_plan(values, plan, **kwargs)
        result = json.loads(rollback_out.with_name(rollback_out.stem + ".result.json").read_text(encoding="utf-8"))
        assert result["ready"] is not uncertain
        after_failure = events[events.index("deploy:restart") + 1:]
        if uncertain:
            assert after_failure == []
            assert result["recovery"]["stage"] == "opening_public_entry"
        else:
            cutback = next(index for index, command in enumerate(after_failure)
                           if "-d template1" in command and "alter database postgres rename" in _database_statement(command))
            old_start = next(index for index, command in enumerate(after_failure) if " up -d " in command)
            old_ready = next(index for index, command in enumerate(after_failure) if "http://127.0.0.1:8080/ready" in command)
            ingress = next(index for index, command in enumerate(after_failure)
                           if " start " in command and _database_clients()[0]["id"] in command)
            assert cutback < old_start < old_ready < ingress
            assert result["recovery"]["stage"] == "previous_release_restored"
        return

    steps, rollback, readback = deploy.apply_plan(values, plan, **kwargs)
    assert rollback_out.is_file()
    assert rollback["ready"] is True
    assert rollback["database_recovery"]["clone_identity"] == _rollback_clone(plan)
    assert readback["business_image"]["image_id"] == CANDIDATE_IMAGE
    assert readback["prior_services"]["business_api"]["image_id"] == CURRENT_IMAGE
    assert "database_cutover_rollback" not in rollback["commands"]
    assert "business_api.failed" not in rollback["commands"]["restore_remote_shell"]
    restart = rollback["commands"]["restart_remote_shell"]
    assert "restart kong" not in restart and "--no-build --pull never" in restart
    assert plan["compose_chain"][-1]["path"] not in restart
    assert events.index("database:clone-verified") < events.index("deploy:restart")
    assert any(step.name == "append:candidate-compose" for step in steps)
    assert set(uploads) == {plan["env_path"], plan["compose_chain"][-1]["path"]}
    assert any("image inspect" in event for event in events)


def test_apply_rejects_existing_rollback_evidence_before_remote_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reopen = _write_public_reopen_evidence(tmp_path)
    rollback_out = tmp_path / "business-api-rollback.json"
    rollback_out.write_text("immutable", encoding="utf-8")
    source_archive = tmp_path / "source.zip"
    source_archive.write_bytes(b"source")
    release_binding: dict[str, str] = {
        "release_version": "2.2.2",
        "commit": "b" * 40,
        "tree": "c" * 40,
        "source_archive_path": str(source_archive.resolve()),
        "source_archive_sha256": _sha256(source_archive),
        "migration_ledger_hash": "d" * 64,
        "canonical_snapshot_sha256": "e" * 64,
        "fixture_manifest_sha256": "f" * 64,
        "runtime_manifest_sha256": "1" * 64,
        "oracle_profile_hash": "2" * 64,
        "database_fingerprint": "3" * 64,
    }
    production_backup = _write_production_backup_evidence(
        tmp_path,
        binding=release_binding,
    )
    mutated = False

    def forbidden(*_args, **_kwargs):
        nonlocal mutated
        mutated = True
        raise AssertionError("remote mutation must not start")

    monkeypatch.setattr(deploy, "_ssh", forbidden)

    with pytest.raises(ValueError, match="refusing to overwrite immutable rollback evidence"):
        deploy.apply_plan(
            {"PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker"},
            {
                "server_dir": "/srv/supabase/docker",
                "env_path": "/srv/supabase/docker/.env",
                "compose_path": "/srv/supabase/docker/docker-compose.yml",
                "kong_path": "/srv/supabase/docker/kong.yml",
                "env_changed": False,
                "compose_changed": False,
                "kong_changed": False,
                "env_new": "",
                "compose_new": "",
                "kong_new": "",
            },
            cutover_run_id="cutover-2.2.2-001",
            operator_identity="release-operator",
            public_8443_reopen_evidence=reopen,
            production_backup_evidence=production_backup,
            rollback_evidence_out=rollback_out,
            release_source_binding=release_binding,
            **_deploy_gate_kwargs(tmp_path),
        )

    assert mutated is False


def test_apply_rejects_incomplete_production_backup_before_remote_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reopen = _write_public_reopen_evidence(tmp_path)
    rollback_out = tmp_path / "business-api-rollback.json"
    source_archive = tmp_path / "source.zip"
    source_archive.write_bytes(b"source")
    release_binding: dict[str, str] = {
        "release_version": "2.2.2",
        "commit": "b" * 40,
        "tree": "c" * 40,
        "source_archive_path": str(source_archive.resolve()),
        "source_archive_sha256": _sha256(source_archive),
        "migration_ledger_hash": "d" * 64,
        "canonical_snapshot_sha256": "e" * 64,
        "fixture_manifest_sha256": "f" * 64,
        "runtime_manifest_sha256": "1" * 64,
        "oracle_profile_hash": "2" * 64,
        "database_fingerprint": "3" * 64,
    }
    production_backup = _write_production_backup_evidence(
        tmp_path,
        binding=release_binding,
    )
    payload = json.loads(production_backup.read_text(encoding="utf-8"))
    payload["backups"].pop("database")
    production_backup.write_text(json.dumps(payload), encoding="utf-8")
    mutated = False

    def forbidden(*_args, **_kwargs):
        nonlocal mutated
        mutated = True
        raise AssertionError("remote mutation must not start")

    monkeypatch.setattr(deploy, "_ssh", forbidden)

    with pytest.raises(ValueError, match="must exactly cover"):
        deploy.apply_plan(
            {"PHASE9_SERVER_SUPABASE_DIR": "/srv/supabase/docker"},
            {
                "server_dir": "/srv/supabase/docker",
                "env_path": "/srv/supabase/docker/.env",
                "compose_path": "/srv/supabase/docker/docker-compose.yml",
                "kong_path": "/srv/supabase/docker/kong.yml",
                "env_changed": False,
                "compose_changed": False,
                "kong_changed": False,
                "env_new": "",
                "compose_new": "",
                "kong_new": "",
            },
            cutover_run_id="cutover-2.2.2-001",
            operator_identity="release-operator",
            public_8443_reopen_evidence=reopen,
            production_backup_evidence=production_backup,
            rollback_evidence_out=rollback_out,
            release_source_binding=release_binding,
            **_deploy_gate_kwargs(tmp_path),
        )

    assert mutated is False


def test_cloud_cutover_runbook_documents_hash_bound_application_rollback() -> None:
    runbook = (ROOT / "docs" / "CLOUD_CUTOVER_RUNBOOK.md").read_text(encoding="utf-8")

    assert "costflow.business_api_deploy_rollback.v1" in runbook
    assert "cutover_run_id" in runbook
    assert "prior business_api source archive SHA-256" in runbook
    assert "validated public-8443 reopen evidence" in runbook
    assert "database rollback" in runbook
    assert "restore/restart/smoke" in runbook


@pytest.mark.parametrize("missing", [
    "security.retired_worker_read_only", "security.retirement_records_append_only",
    "schema.worker_master_absent", "table.business_financial_ledgers",
])
def test_upgrade_readback_rejects_missing_authority_or_retirement_guard(missing: str) -> None:
    contracts = deploy._migration_contracts(RELEASE_VERSION)
    schema = _migration_schema_stdout(contracts)
    assert missing + "\n" in schema, "fault injection must remove a present guard"
    with pytest.raises(RuntimeError, match="schema or security"):
        deploy._parse_migration_readback(
            ledger_stdout=_migration_ledger_stdout(contracts),
            schema_stdout=schema.replace(missing + "\n", ""),
            contracts=contracts,
        )


def test_upgrade_readback_rejects_unapplied_rename_and_changed_checksum() -> None:
    contracts = deploy._migration_contracts(RELEASE_VERSION)
    for ledger in (_migration_ledger_stdout(contracts[:-1]),
                   _migration_ledger_stdout(contracts).replace(contracts[-1]["ledger_sha256"], "f" * 64)):
        with pytest.raises(RuntimeError, match="ordered migration ledger"):
            deploy._parse_migration_readback(
                ledger_stdout=ledger, schema_stdout=_migration_schema_stdout(contracts), contracts=contracts,
            )


def test_upgrade_quiesce_failure_never_applies_ddl_or_restarts(monkeypatch: pytest.MonkeyPatch) -> None:
    commands = []

    def remote(_values, command, *, timeout):
        commands.append(command)
        if "trusted-proxy-ready" in command:
            output = "trusted-proxy-ready"
        elif "config --format json" in command:
            output = json.dumps({"services": {name: {"image": CURRENT_IMAGE, "pull_policy": "never"}
                                               for name in deploy._MANAGED_PRODUCTION_SERVICES}})
        elif '"id":"{{.Id}}"' in command:
            output = _database_clients_stdout()
        elif " stop " in command:
            return subprocess.CompletedProcess([], 7, stdout="", stderr="client is still running")
        else:
            output = "trusted-proxy-ready"
        return subprocess.CompletedProcess([], 0, stdout=output, stderr="")

    monkeypatch.setattr(deploy, "_ssh", remote)
    with pytest.raises(RuntimeError, match="database:stop-clients failed with rc=7"):
        deploy._deploy_restart_readback({}, {
            "server_dir": "/srv/supabase/docker", "compose_path": "/srv/supabase/docker/docker-compose.yml",
            "recovery_run_id": f"cutover-{RELEASE_VERSION}-001",
        }, release_source_binding={}, expected_business_image_id=CURRENT_IMAGE, release_version=RELEASE_VERSION,
            on_database_prepared=lambda: pytest.fail("checkpoint must follow successful quiescence"))
    assert any(" stop " in command for command in commands)
    assert not any("base64 -d" in command or " up -d " in command or " restart " in command for command in commands)


def _database_clients() -> list[dict[str, object]]:
    return [{"id": f"{index + 1:064x}", "name": "/" + name,
             "image": CURRENT_IMAGE, "running": True}
            for index, name in enumerate(deploy._UPGRADE_DATABASE_CLIENTS)]


def _database_clients_stdout(clients=None) -> str:
    return "\n".join(json.dumps(item) for item in (clients if clients is not None else _database_clients()))


def _database_statement(command: str) -> str:
    assert command.startswith("printf %s ") and "base64 -d" in command
    return base64.b64decode(shlex.split(command)[2]).decode()


def _rollback_clone(plan) -> dict[str, object]:
    token = hashlib.sha256(plan["recovery_run_id"].encode()).hexdigest()[:20]
    name, _ = deploy._database_recovery_names(token)
    return _database_identity(database=name, oid=1234, datallowconn=False)


def _prepared_recovery(plan) -> dict[str, object]:
    return {"run_token": hashlib.sha256(plan["recovery_run_id"].encode()).hexdigest()[:20],
            "source_identity": _database_identity(), "clone_identity": _rollback_clone(plan),
            "clients": _database_clients(), "stage": "clone_verified", "public_entry_reopened": False}


def _database_identity(**updates: object) -> dict[str, object]:
    return {
        "database": "postgres", "oid": 5, "owner_oid": 10, "datallowconn": True,
        "metadata_sha256": "a" * 64, "control_database": "template1",
        "server_version_num": 150008, "control_superuser": True,
        "slots": 0, "subscriptions": 0, "prepared": 0, "unknown_backends": 0,
        "workers": [], **updates,
    }


def test_database_clone_bounds_wal_without_reopening_source_or_recovery() -> None:
    sql = deploy._database_clone_sql(
        run_token="20260927storage01", source_identity=_database_identity()
    )
    assert "with template postgres strategy file_copy owner %I" in sql
    assert "connection limit %s allow_connections false is_template false" in sql
    assert sql.index("alter database postgres allow_connections false") < sql.index("create database %I")
    assert "allow_connections true" not in sql
    assert "database recovery clone metadata mismatch" in sql


@pytest.mark.parametrize("token", ["postgres", "template1", "../20260907aaaa", "20260907;select1", "A" * 12, "a" * 25])
def test_database_recovery_rejects_non_task_names(token: str) -> None:
    with pytest.raises(ValueError, match="token"):
        deploy._database_clone_sql(run_token=token, source_identity=_database_identity())


@pytest.mark.parametrize("updates", [
    {"oid": True}, {"owner_oid": 0}, {"database": "template1"},
    {"control_database": "postgres"}, {"control_superuser": False},
    {"server_version_num": 150009}, {"slots": 1}, {"subscriptions": 1},
    {"prepared": 1}, {"unknown_backends": 1}, {"datallowconn": "true"},
    {"metadata_sha256": "incorrect"},
])
def test_database_recovery_rejects_unbound_identity_before_sql(updates: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        deploy._database_clone_sql(run_token="20260907audit01", source_identity=_database_identity(**updates))


def test_database_recovery_only_accepts_exact_worker_identity() -> None:
    worker = {
        "pid": 123, "usesysid": 10, "backend_start": "2026-09-07T01:02:03.123456",
        "backend_type": "pg_cron launcher", "application_name": "pg_cron scheduler",
    }
    valid = _database_identity(workers=[worker])
    assert deploy._parse_database_recovery_identity(json.dumps(valid))["workers"] == [worker]
    for workers in ([worker, worker], [{**worker, "application_name": "other"}],
                    [{**worker, "pid": 0}], [{**worker, "backend_start": "yesterday"}],
                    [{**worker, "query": "private text"}]):
        with pytest.raises(ValueError, match="worker"):
            deploy._database_clone_sql(run_token="20260907audit01", source_identity=_database_identity(workers=workers))


def test_database_recovery_identity_discards_unexpected_sensitive_fields() -> None:
    parsed = deploy._parse_database_recovery_identity(json.dumps(_database_identity(config="fake-private-value")))
    assert "config" not in parsed
    assert "fake-private-value" not in deploy._database_clone_sql(run_token="20260907audit01", source_identity=parsed)


def test_database_cutback_refuses_post_reopen_and_wrong_clone_binding() -> None:
    token = "20260907audit01"
    rollback, _ = deploy._database_recovery_names(token)
    clone = _database_identity(database=rollback, oid=1234, datallowconn=False)
    for reopen in (True, "false", None):
        with pytest.raises(ValueError, match="after public entry"):
            deploy._database_cutback_sql(run_token=token, source_identity=_database_identity(),
                                        clone_identity=clone, public_entry_reopened=reopen)
    for updates in ({"oid": 5}, {"database": "costflow_230_rollback_20260907other1"},
                    {"datallowconn": True}, {"metadata_sha256": "b" * 64}):
        with pytest.raises(ValueError):
            deploy._database_cutback_sql(run_token=token, source_identity=_database_identity(),
                                        clone_identity={**clone, **updates})


def test_database_cutback_binds_fresh_worker_identity_without_losing_original_metadata() -> None:
    token = "20260907audit01"
    rollback, _ = deploy._database_recovery_names(token)
    clone = _database_identity(database=rollback, oid=1234, datallowconn=False)
    current = _database_identity(metadata_sha256="b" * 64)
    sql = deploy._database_cutback_sql(run_token=token, source_identity=_database_identity(),
                                     clone_identity=clone, current_source_identity=current)
    assert "b" * 64 in sql and "a" * 64 in sql
    with pytest.raises(ValueError, match="current source identity"):
        deploy._database_cutback_sql(run_token=token, source_identity=_database_identity(),
                                    clone_identity=clone, current_source_identity={**current, "oid": 2000})


@pytest.mark.parametrize("drift", ["missing", "duplicate-id", "duplicate-name", "unknown-name", "stopped", "mutable-image"])
def test_upgrade_requires_exact_nine_running_clients_before_any_stop(drift: str) -> None:
    clients = _database_clients()
    if drift == "missing":
        clients.pop()
    elif drift == "duplicate-id":
        clients[-1]["id"] = clients[0]["id"]
    elif drift == "duplicate-name":
        clients[-1]["name"] = clients[0]["name"]
    elif drift == "unknown-name":
        clients[-1]["name"] = "/unexpected-database-client"
    elif drift == "stopped":
        clients[-1]["running"] = False
    else:
        clients[-1]["image"] = "costflow:latest"
    calls = []

    def remote(stage, command, *, timeout):
        calls.append(stage)
        return _database_clients_stdout(clients)

    with pytest.raises((ValueError, SystemExit)):
        deploy._prepare_upgrade_database({"recovery_run_id": "inventory-audit"}, remote)
    assert calls == ["database:capture-clients"]


def test_upgrade_client_actions_guard_every_exact_identity_before_mutation() -> None:
    clients = _database_clients()
    assert len(clients) == 9
    assert {client["name"] for client in clients} == {
        "/supabase-kong", "/costflow-business-api", "/costflow-projection-job-executor",
        "/costflow-diagnostics-retention", "/costflow-admin", "/ai-gateway",
        "/supabase-auth", "/supabase-rest", "/supabase-pooler",
    }
    for action in ("stop", "start"):
        command = deploy._database_clients_action_command(clients, action)
        action_index = command.index("docker " + action + " ")
        for client in clients:
            expected = "|".join(str(client[key]) for key in ("id", "name", "image"))
            assert command.index(shlex.quote(expected)) < action_index
        assert "| sort -u" in command
        assert command.endswith(')" = ' + ("false" if action == "stop" else "true"))


@pytest.mark.parametrize("failed_stage", ["clone-metadata", "ddl", "startup", "missing-business", "old-not-ready"])
def test_maintenance_restores_database_then_old_ready_before_ingress(
    monkeypatch: pytest.MonkeyPatch, failed_stage: str,
) -> None:
    plan = {"recovery_run_id": "maintenance-audit", "recovery_current_image": CURRENT_IMAGE,
            "recovery_candidate_image": CANDIDATE_IMAGE}
    if failed_stage == "clone-metadata":
        def preparation(stage, command, *, timeout):
            if stage == "database:capture-clients":
                return _database_clients_stdout()
            if stage == "database:stop-clients":
                return ""
            identity = _database_identity() if stage == "database:capture-source" else {
                **_rollback_clone(plan), "metadata_sha256": "f" * 64}
            return json.dumps(identity)

        with pytest.raises(RuntimeError, match="clone did not preserve"):
            deploy._prepare_upgrade_database(plan, preparation)
        assert "clone_identity" not in plan["database_recovery"]
    else:
        plan["database_recovery"] = _prepared_recovery(plan)
        plan["database_recovery"]["stage"] = "upgrading"
    clients = _database_clients()
    for index, client in enumerate(clients):
        client["running"] = False
        if client["name"].removeprefix("/") in deploy._UPGRADE_BUSINESS_CONTAINERS:
            client.update(id=f"{index + 100:064x}", image=CANDIDATE_IMAGE)
    if failed_stage == "missing-business":
        clients = [item for item in clients if item["name"] != "/costflow-business-api"]
    commands, events = [], []
    rollback = {"commands": {"restore_remote_shell": "restore-config", "restart_remote_shell": "restart-old",
                             "old_database_ready": "old-ready"}}

    def remote(_values, command, *, timeout):
        commands.append(command)
        if 'stop --time 60 "$container_id"' in command:
            event, stdout = "stop-upgrade-processes", ""
        elif '"id":"{{.Id}}"' in command:
            stdout = _database_clients_stdout(clients)
            event = "capture-clients"
        elif "-d template1" in command:
            sql = _database_statement(command)
            if "alter database postgres rename" in sql:
                event = "cutback"
                stdout = json.dumps(_database_identity(oid=1234))
            elif "$reopen$" in sql:
                event, stdout = "reopen-original", ""
                assert "oid=5" in sql and "a" * 64 in sql and "rename" not in sql
            else:
                event = "capture-source"
                stdout = json.dumps(_database_identity(metadata_sha256="b" * 64))
        elif command in {"restore-config", "restart-old", "old-ready"}:
            event = command
            stdout = "not-ready" if failed_stage == "old-not-ready" else "business-ready"
        elif " start " in command:
            event = "ingress" if clients[0]["id"] in command else "internal-clients"
            stdout = ""
        else:
            assert " stop " in command
            event, stdout = "stop-clients", ""
        events.append(event)
        return subprocess.CompletedProcess([], 0, stdout=stdout, stderr="")

    monkeypatch.setattr(deploy, "_ssh", remote)
    if failed_stage == "old-not-ready":
        with pytest.raises(RuntimeError, match="old service did not reach"):
            deploy._restore_upgrade_maintenance({}, plan, rollback)
        assert "internal-clients" not in events and "ingress" not in events
        assert plan["database_recovery"]["public_entry_reopened"] is False
        return
    result = deploy._restore_upgrade_maintenance({}, plan, rollback)
    expected_database = "reopen-original" if failed_stage == "clone-metadata" else "cutback"
    assert events[:2] == ["stop-upgrade-processes", "capture-clients"]
    assert events.index("stop-clients") < events.index(expected_database) < events.index("restore-config")
    assert (events.index("restore-config") < events.index("restart-old") < events.index("old-ready")
            < events.index("internal-clients") < events.index("ingress"))
    assert result["stage"] == "previous_release_restored" and result["public_entry_reopened"] is True
    assert ("cutback" in events) == (failed_stage != "clone-metadata")
    assert not any("drop database" in _database_statement(command).lower()
                   for command in commands if "-d template1" in command)


@pytest.mark.parametrize("public_entry", [True, None, "false"])
def test_maintenance_never_restores_after_entry_is_open_or_uncertain(monkeypatch, public_entry) -> None:
    plan = {"recovery_run_id": "entry-audit"}
    plan["database_recovery"] = {**_prepared_recovery(plan), "public_entry_reopened": public_entry}
    monkeypatch.setattr(deploy, "_ssh", lambda *args, **kwargs: pytest.fail("must not touch a potentially live database"))
    with pytest.raises(RuntimeError, match="after public entry may have reopened"):
        deploy._restore_upgrade_maintenance({}, plan, {})


@pytest.mark.parametrize("drift", ["business-image", "peripheral-id", "peripheral-image", "missing-peripheral"])
def test_maintenance_rejects_unknown_images_or_changed_peripheral_identity(monkeypatch, drift) -> None:
    plan = {"recovery_run_id": "identity-audit", "recovery_current_image": CURRENT_IMAGE,
            "recovery_candidate_image": CANDIDATE_IMAGE}
    plan["database_recovery"] = _prepared_recovery(plan)
    clients = _database_clients()
    if drift == "business-image":
        clients[1]["image"] = "sha256:" + "f" * 64
    elif drift == "peripheral-id":
        clients[-1]["id"] = "f" * 64
    elif drift == "peripheral-image":
        clients[-1]["image"] = "sha256:" + "f" * 64
    else:
        clients.pop()
    commands = []

    def remote(_values, command, *, timeout):
        commands.append(command)
        return subprocess.CompletedProcess([], 0, stdout=_database_clients_stdout(clients), stderr="")

    monkeypatch.setattr(deploy, "_ssh", remote)
    with pytest.raises((ValueError, RuntimeError), match="image|identity|incomplete|missing"):
        deploy._restore_upgrade_maintenance({}, plan, {})
    assert len(commands) == 2
    token = plan["database_recovery"]["run_token"]
    cleanup = commands[0]
    for purpose in ("retire", "vendor"):
        assert f"/costflow-230-{purpose}-{token}|{CANDIDATE_IMAGE}|{token}" in cleanup
    assert 'stop --time 60 "$container_id"' in cleanup
    assert not any(client["id"] in cleanup for client in _database_clients())
    assert " stop " not in commands[1] and "base64 -d" not in commands[1]


def test_upgrade_pending_external_work_blocks_clone_creation() -> None:
    stages = []

    def remote(stage, command, *, timeout):
        stages.append(stage)
        if stage == "database:capture-clients":
            return _database_clients_stdout()
        if stage == "database:stop-clients":
            return ""
        if stage == "database:capture-source":
            return json.dumps(_database_identity())
        assert stage == "database:external-work-idle"
        sql = _database_statement(command)
        assert "net.http_request_queue" in sql and "cron.job where active" in sql
        raise RuntimeError("pending external work")

    plan = {"recovery_run_id": "pending-work-audit"}
    with pytest.raises(RuntimeError, match="pending external work"):
        deploy._prepare_upgrade_database(plan, remote)
    assert "database:create-rollback-clone" not in stages
    assert "clone_identity" not in plan["database_recovery"]


@pytest.mark.gate_b
@pytest.mark.parametrize(("race", "remaining", "accepted"), [
    ("none", "absent", True), ("none", "running", True),
    ("full-id", "gone", True), ("identity", "gone", True), ("stop", "gone", True),
    ("full-id", "name", False), ("identity", "id", False),
    ("stop", "name", False), ("stop", "id", False),
    ("stop", "name-query-error", False), ("stop", "id-query-error", False),
    ("identity-changed", "running", False), ("none", "initial-query-error", False),
])
def test_upgrade_oneoff_cleanup_executes_exit_races_with_real_bash(race, remaining, accepted):
    token = "20260907raceaudit"
    container_id = "e" * 64
    name = f"costflow-230-retire-{token}"
    command = deploy._stop_upgrade_oneoffs_command(token, CANDIDATE_IMAGE)
    # Descriptor 3 reports which real shell branches executed without mixing
    # those traces into Docker command-substitution results. No real Docker or
    # filesystem operations run, including during the sudo fallback.
    script = f"""
set -eu
exec 3>&1
race={shlex.quote(race)}
remaining={shlex.quote(remaining)}
full_id={container_id}
sudo() {{ test "$1" = -n || return 97; shift; "$@"; }}
docker() {{
 case "$1" in
 ps)
  test "$2" = -a && test "$3" = --filter && test "$5" = --format || return 97
  case "$4" in
   'name=^/costflow-230-vendor-{token}$') printf '%s\\n' vendor-absent >&3; return 0 ;;
   'name=^/{name}$')
    if test -z "${{container_id+x}}"; then
     printf '%s\\n' initial-name >&3
     test "$remaining" != initial-query-error || return 1
     test "$remaining" != absent || return 0
     printf '%s\\n' {container_id[:12]}; return 0
    fi
    printf '%s\\n' recheck-name >&3
    test "$remaining" != name-query-error || return 1
    if test "$remaining" = name; then printf '%s\\n' ffffffffffff; fi
    return 0 ;;
   "id=$container_id")
    printf '%s\\n' recheck-id >&3
    test "$remaining" != id-query-error || return 1
    if test "$remaining" = id; then printf '%s\\n' "$container_id"; fi
    return 0 ;;
  esac ;;
 inspect)
  test "$2" = --format || return 97
  if test "$3" = '{{{{.Id}}}}'; then
   test "$4" = {name} || return 97
   printf '%s\\n' inspect-full-id >&3
   test "$race" != full-id || return 1
   printf '%s\\n' "$full_id"; return 0
  fi
  test "$4" = "$full_id" || return 97
  printf '%s\\n' inspect-identity >&3
  test "$race" != identity || return 1
  if test "$race" = identity-changed; then
   printf '%s\\n' '/{name}|{ROLLBACK_IMAGE}|{token}'
  else
   printf '%s\\n' '/{name}|{CANDIDATE_IMAGE}|{token}'
  fi
  return 0 ;;
 stop)
  test "$2" = --time && test "$3" = 60 && test "$4" = "$full_id" || return 97
  printf '%s\\n' stop-exact-id >&3
  test "$race" != stop; return $? ;;
 esac
 return 97
}}
{command}
printf '%s\\n' cleanup-ready
"""
    shell = _real_bash_command("-s")
    completed = subprocess.run(shell, input=script.encode(), capture_output=True, check=False, timeout=30)
    output = completed.stdout.decode("utf-8", errors="replace").splitlines()
    stderr = completed.stderr.decode("utf-8", errors="replace")
    assert "initial-name" in output, (output, stderr)
    assert (completed.returncode == 0) is accepted, (output, stderr)
    assert ("cleanup-ready" in output) is accepted
    if remaining not in {"absent", "initial-query-error"}:
        assert "inspect-full-id" in output
    if race in {"identity", "identity-changed", "stop"}:
        assert "inspect-identity" in output
    if race == "stop":
        assert "stop-exact-id" in output
    if remaining == "gone":
        assert output.index("recheck-name") < output.index("recheck-id") < output.index("cleanup-ready")
    if race in {"full-id", "identity", "identity-changed"} or remaining in {"absent", "initial-query-error"}:
        assert "stop-exact-id" not in output
    if race == "identity-changed":
        assert "recheck-name" not in output and "recheck-id" not in output


def test_v2_upgrade_rejects_partial_reordered_or_altered_catalog_before_execution():
    contracts = deploy._migration_contracts(RELEASE_VERSION)
    assert [item["version"] for item in contracts] == [f"{n:03d}" for n in range(45, 87)]
    statement = deploy._upgrade_migration_sql(contracts)
    assert "expected.version<='060' and observed.migration_version is null" in statement
    assert statement.index("installed migration ledger identity mismatch") < statement.index("execute $costflow_migration_body$")
    for invalid in (contracts[:-1], contracts[::-1],
                    ({**contracts[0], "sql": "select 1;"}, *contracts[1:]),
                    ({**contracts[0], "ledger_sha256": "0" * 64}, *contracts[1:])):
        with pytest.raises(ValueError, match="exact canonical release migration catalog"):
            deploy._migration_apply_command(invalid)
        with pytest.raises(ValueError, match="exact canonical release migration catalog"):
            deploy._migration_schema_readback_sql(invalid)


@pytest.mark.parametrize("publication,scalar", [
    ("eager", ""), ("deferred_v1", ""), ("deferred_v1", "atomic_v1"),
])
def test_candidate_override_passes_requested_modes_through_legacy_compose(publication, scalar):
    binding = {"commit": "a" * 40, "tree": "b" * 40,
               "source_archive_sha256": "c" * 64}
    values = {"BUSINESS_PROJECT_PUBLICATION_MODE": publication,
              "BUSINESS_SCALAR_EDIT_MODE": scalar, "BUSINESS_SOURCE_FLOW_DELTAS": "1"}
    rendered = deploy._candidate_compose_override(CURRENT_IMAGE, binding, values=values)
    for service in ("business_api", "projection_job_executor"):
        section = rendered.split(f"  {service}:\n", 1)[1]
        lines = []
        for line in section.splitlines():
            if line.startswith("  ") and not line.startswith("    "):
                break
            lines.append(line)
        section = "\n".join(lines)
        assert f'BUSINESS_PROJECT_PUBLICATION_MODE: "{publication}"' in section
        assert f'BUSINESS_SCALAR_EDIT_MODE: "{scalar}"' in section
        assert 'BUSINESS_SOURCE_FLOW_DELTAS: "1"' in section
    with pytest.raises(ValueError):
        deploy._candidate_compose_override(CURRENT_IMAGE, binding,
            values={"BUSINESS_SCALAR_EDIT_MODE": "atomic_v1"})


def test_source_flow_delta_release_requires_preparation_table():
    key = "BUSINESS_SOURCE_FLOW_DELTAS"
    assert _deploy_env_updates({}, target="prod")[key] == "0"
    assert _deploy_env_updates({key: "yes"}, target="prod")[key] == "1"
    with pytest.raises(ValueError, match=key):
        _deploy_env_updates({key: "unknown"}, target="prod")
    with pytest.raises(RuntimeError, match="migration 084"):
        deploy._validate_publication_mode_migrations({key: "1"}, "2.3.4")


def test_scalar_release_configuration_preserves_opt_in_and_requires_v2_dependencies():
    key = "BUSINESS_SCALAR_EDIT_MODE"
    assert _deploy_env_updates({}, target="prod")[key] == ""
    selected = {key: "atomic_v1", "BUSINESS_PROJECT_PUBLICATION_MODE": "deferred_v1"}
    assert _deploy_env_updates(selected, target="prod")[key] == "atomic_v1"
    deploy._validate_publication_mode_migrations(selected, RELEASE_VERSION)
    with pytest.raises(RuntimeError, match="atomic_v1 requires qualified migrations through 086"):
        deploy._validate_publication_mode_migrations(selected, "2.3.4")
    for invalid in ({key: "unknown"}, {key: "atomic_v1"}):
        with pytest.raises(ValueError):
            _deploy_env_updates(invalid, target="prod")
    source = '  business_api:\n    image: old\n    environment:\n      BUSINESS_SCALAR_EDIT_MODE: "old"\n'
    patched = _compose_patched(source)
    expected = '      BUSINESS_SCALAR_EDIT_MODE: "${BUSINESS_SCALAR_EDIT_MODE:-}"'
    assert patched.count(expected) == 2
    assert _compose_patched(patched) == patched
    with pytest.raises(RuntimeError, match="duplicate environment key: BUSINESS_SCALAR_EDIT_MODE"):
        _compose_patched(patched.replace(expected, expected + "\n" + expected, 1))


@pytest.mark.parametrize("drift", [None, "missing", "different", "duplicate"])
@pytest.mark.parametrize("service", ["business_api", "projection_job_executor"])
def test_scalar_mode_readback_binds_both_actual_services(service, drift):
    rows = [{"Id": "container-" + name, "Image": CURRENT_IMAGE, "State": {"Running": True},
        "Config": {"Labels": {"com.docker.compose.service": name}, "Env": [
            "BUSINESS_API_TRUSTED_PROXY_IPS=172.18.0.3", "BUSINESS_PROJECT_PUBLICATION_MODE=deferred_v1",
            "BUSINESS_SCALAR_EDIT_MODE=atomic_v1"]},
        "HostConfig": {"LogConfig": {"Type": "json-file", "Config": {"max-size": "10m", "max-file": "3"}}}}
        for name in deploy._MANAGED_PRODUCTION_SERVICES]
    row = next(item for item in rows if item["Config"]["Labels"]["com.docker.compose.service"] == service)
    if drift:
        row["Config"]["Env"] = row["Config"]["Env"][:-1] + {
            "missing": [], "different": ["BUSINESS_SCALAR_EDIT_MODE="],
            "duplicate": ["BUSINESS_SCALAR_EDIT_MODE=atomic_v1"] * 2}[drift]
    payload = "\n".join(json.dumps(item) for item in rows)
    arguments = {"expected_image_id": CURRENT_IMAGE, "expected_publication_mode": "deferred_v1",
                 "expected_scalar_edit_mode": "atomic_v1"}
    if drift:
        with pytest.raises(RuntimeError, match="scalar edit mode environment readback is not exact"):
            deploy._parse_deployed_services(payload, **arguments)
    else:
        observed = deploy._parse_deployed_services(payload, **arguments)
        assert all(observed[name]["scalar_edit_mode"] == "atomic_v1" for name in ("business_api", "projection_job_executor"))
