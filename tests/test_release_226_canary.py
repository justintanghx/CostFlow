from __future__ import annotations

import base64
import hashlib
import json
import shutil
import subprocess
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import release_226_canary as canary
from scripts import release_226_tail as real_tail

VERSION = "2.4.6"
PREVIOUS_VERSION = "2.4.5"
SIGNER = "A" * 40
SIGNED_EXE_BYTES = b"exact signed CostFlow executable"
BASELINE_EXE_BYTES = b"exact previous signed CostFlow executable"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _descriptor(path: Path) -> dict[str, Any]:
    return {
        "path": str(path.resolve()),
        "bytes": path.stat().st_size,
        "sha256": _sha256(path),
    }


def _fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    signed = tmp_path / "signed-build.json"
    signed.write_text("{}\n", encoding="utf-8")
    prepared_path = tmp_path / "prepared.json"
    prepared_path.write_text("{}\n", encoding="utf-8")
    feed_readback = tmp_path / "feed-readback.json"
    feed_readback.write_text("{}\n", encoding="utf-8")
    updater = tmp_path / "Update.exe"
    updater.write_bytes(b"trusted updater")
    baseline_setup = tmp_path / canary.BASELINE_SETUP_NAME
    baseline_setup.write_bytes(b"immutable previous signed Setup")
    monkeypatch.setattr(canary, "BASELINE_SETUP_BYTES", baseline_setup.stat().st_size)
    monkeypatch.setattr(canary, "BASELINE_SETUP_SHA256", _sha256(baseline_setup))
    baseline = tmp_path / "CostFlow-2.4.5-full.nupkg"
    with zipfile.ZipFile(baseline, "w") as package:
        package.writestr("lib/app/CostFlow.exe", BASELINE_EXE_BYTES)
    full = tmp_path / "CostFlow-2.4.6-aaaaaaaaaaaa-full.nupkg"
    with zipfile.ZipFile(full, "w") as package:
        package.writestr("lib/app/CostFlow.exe", SIGNED_EXE_BYTES)
    delta = tmp_path / "CostFlow-2.4.6-bbbbbbbbbbbb-delta.nupkg"
    delta.write_bytes(b"delta package")
    feed = tmp_path / "releases.win.json"
    feed.write_bytes(b'{"Assets":[]}\n')
    source_archive = tmp_path / "source.zip"
    source_archive.write_bytes(b"exact source")
    binding = {
        "commit": "b" * 40,
        "tree": "c" * 40,
        "source_archive_path": str(source_archive.resolve()),
        "source_archive_sha256": _sha256(source_archive),
    }
    assets = [
        {"label": "full_nupkg", "name": full.name, **_descriptor(full)},
        {"label": "delta_nupkg", "name": delta.name, **_descriptor(delta)},
        {"label": "feed", "name": feed.name, **_descriptor(feed)},
    ]
    prepared = {
        "schema": "costflow.product_recovery_promotion.v1",
        "release_version": VERSION,
        "binding": binding,
        "asset_set_sha256": "e" * 64,
        "signer_thumbprint": SIGNER,
        "signed_build": {"schema": "signed", **_descriptor(signed)},
        "baseline": {
            "label": "baseline_full_nupkg",
            "name": baseline.name,
            **_descriptor(baseline),
        },
        "assets": assets,
        "feed": assets[-1],
        "destination": {
            "provider": "tencent-cos",
            "environment": "production",
            "bucket": "costflow-1443255891",
            "region": "ap-shanghai",
            "prefix": "costflow/velopack",
        },
    }
    monkeypatch.setattr(
        canary,
        "release_226_tail",
        SimpleNamespace(
            RELEASE_VERSION=VERSION,
            PREVIOUS_VERSION=PREVIOUS_VERSION,
            CANARY_SCHEMA="costflow.product_recovery_canary.v1",
            load_prepared_manifest=lambda path: prepared,
            _validate_feed_readback=lambda path, **kwargs: {"path": str(path)},
        ),
    )
    return {
        "signed": signed,
        "prepared_path": prepared_path,
        "feed_readback": feed_readback,
        "updater": updater,
        "baseline_setup": baseline_setup,
        "prepared": prepared,
        "test_root": tmp_path / "isolated-canary-root",
        "output": tmp_path / "canary.json",
    }


def _runner_evidence(context: dict[str, Any]) -> dict[str, Any]:
    package = context["packages"]["delta_nupkg"]
    full = context["packages"]["full_nupkg"]
    reconstructed_name = "CostFlow-2.4.6-full.nupkg"
    evidence_dir = Path(context["test_root"]) / "evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    update_log = evidence_dir / "client-update.log"
    messages = [
        f"vp_download START url={context['feed_url'].rsplit('/', 1)[0]} out=C:\\Users\\WDAGUtilityAccount\\AppData\\Local\\Temp\\costflow_velopack_fixture prefer_delta=True",
        f"vp_download delta got {package['name']}; patch base=2.4.5 → reconstruct full",
        f"vp_download DONE (delta→recon full) {reconstructed_name} size={full['bytes']} base=2.4.5",
        "on_finished installing_shown (manual)",
        "on_finished sync_done (manual)",
        f"vp_spawn_apply Popen waitPid=123 silent=False norestart=False elevated=False pkg={reconstructed_name}",
        "on_finished apply_spawned (manual)",
        "on_finished os_exit (manual)",
    ]
    update_log.write_text("".join(f"2026-09-03T08:00:{index:02d} pid=123 {message}\n" for index, message in enumerate(messages)), encoding="utf-8")
    native_log = evidence_dir / "client-velopack.log"
    native_log.write_text("native updater patch/apply log\n", encoding="utf-8")
    return {
        "schema": "costflow.product_recovery_canary_runner.v1",
        "terminal_status": "passed",
        "execution_boundary": "windows-sandbox",
        "context_sha256": context["context_sha256"],
        "test_root": context["test_root"],
        "isolated_root": True,
        "baseline_installed_version": PREVIOUS_VERSION,
        "feed_sha256": context["feed"]["sha256"],
        "cache_bypassed": True,
        "downloaded_package": {
            "name": package["name"],
            "bytes": package["bytes"],
            "sha256": package["sha256"],
        },
        "update_applied": True,
        "installed_release_version": VERSION,
        "installed_image": {
            "path": r"C:\CostFlowCanary\install\current\CostFlow.exe",
            "process_id": 124,
            "bytes": len(SIGNED_EXE_BYTES),
            "sha256": hashlib.sha256(SIGNED_EXE_BYTES).hexdigest(),
            "authenticode_status": "Valid",
            "signer_thumbprint": SIGNER,
        },
        "updater": {
            "source_sha256": context["updater"]["sha256"],
            "source_sha256_after": context["updater"]["sha256"],
            "authenticode_status": "Valid",
        },
        "self_test_ok": True,
        "gui_started": True,
        "second_launch_ok": True,
        "processes_terminated": True,
        "verified_at": "2026-09-03T08:00:00Z",
        "baseline_setup": {
            **{key: context["baseline_setup"][key] for key in ("name", "bytes", "sha256")},
            "source_sha256_after": context["baseline_setup"]["sha256"],
            "authenticode_status": "Valid", "signer_thumbprint": SIGNER,
        },
        "shipping_update": {
            "entry": "signed_installed_client_gui",
            "logs_absent_before_baseline_install": True,
            "baseline_process_exited": True,
            "candidate_auto_restarted": True,
            "baseline_pid": 123,
            "apply_pid": 125,
            "candidate_parent_pid": 125,
            "candidate_pid": 124,
            "baseline_image": {
                "bytes": len(BASELINE_EXE_BYTES),
                "sha256": hashlib.sha256(BASELINE_EXE_BYTES).hexdigest(),
                "authenticode_status": "Valid",
                "signer_thumbprint": SIGNER,
            },
            "applied_package": {"name": reconstructed_name, "bytes": full["bytes"], "sha256": full["sha256"]},
            "update_log": _descriptor(update_log),
            "velopack_log": _descriptor(native_log),
        },
    }


def _run_kwargs(inputs: dict[str, Any]) -> dict[str, Any]:
    return {
        "signed_build_path": inputs["signed"],
        "prepared_manifest_path": inputs["prepared_path"],
        "feed_readback_path": inputs["feed_readback"],
        "test_root": inputs["test_root"],
        "updater_path": inputs["updater"],
        "baseline_setup_path": inputs["baseline_setup"],
    }


def test_default_mode_is_no_write_plan_and_does_not_invoke_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)

    def forbidden_runner(_context: dict[str, Any]) -> dict[str, Any]:
        raise AssertionError("dry-run must not invoke runner")

    result = canary.run_canary(**_run_kwargs(inputs), runner=forbidden_runner)

    assert result["schema"] == "costflow.product_recovery_canary_plan.v1"
    assert result["mode"] == "dry-run"
    assert result["ready"] is True
    assert result["remote_writes"] is False
    assert not inputs["test_root"].exists()


def test_baseline_setup_must_be_the_exact_immutable_old_asset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)
    setup = inputs["baseline_setup"]
    setup.write_bytes(b"x" * setup.stat().st_size)

    with pytest.raises(canary.CanaryError, match="baseline Setup differs from the immutable"):
        canary.run_canary(**_run_kwargs(inputs))
    assert not inputs["test_root"].exists()


@pytest.mark.parametrize("field,value", [
    ("sha256", "0" * 64), ("source_sha256_after", "0" * 64),
    ("authenticode_status", "NotSigned"), ("signer_thumbprint", ""),
])
def test_shipping_client_requires_the_signed_setup_install_witness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str, value: str,
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)

    def invalid_setup(context: dict[str, Any]) -> dict[str, Any]:
        evidence = _runner_evidence(context)
        evidence["baseline_setup"][field] = value
        return evidence

    with pytest.raises(canary.CanaryError, match="baseline Setup"):
        canary.run_canary(**_run_kwargs(inputs), apply=True,
                          confirmation=canary.APPLY_CONFIRMATION, runner=invalid_setup)


def test_apply_requires_exact_confirmation_before_creating_test_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)

    with pytest.raises(ValueError, match="exact confirmation"):
        canary.run_canary(
            **_run_kwargs(inputs),
            apply=True,
            confirmation="yes",
            runner=lambda context: _runner_evidence(context),
        )

    assert not inputs["test_root"].exists()


@pytest.mark.parametrize("witness", ["setup", "image", "both"])
@pytest.mark.parametrize("boundary", ["runner", "stored_receipt"])
def test_upgrade_rejects_other_valid_baseline_signers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, witness: str, boundary: str,
) -> None:
    """Synthetic contracts: correct hashes and Valid alone cannot rotate signer."""
    inputs = _fixture(tmp_path, monkeypatch)

    def change_signer(evidence: dict[str, Any]) -> dict[str, Any]:
        if witness in {"setup", "both"}:
            evidence["baseline_setup"]["signer_thumbprint"] = "B" * 40
        if witness in {"image", "both"}:
            evidence["shipping_update"]["baseline_image"]["signer_thumbprint"] = "B" * 40
        return evidence

    if boundary == "runner":
        with pytest.raises(canary.CanaryError, match="signer continuity mismatch"):
            canary.run_canary(
                **_run_kwargs(inputs), output_path=inputs["output"], apply=True,
                confirmation=canary.APPLY_CONFIRMATION,
                runner=lambda context: change_signer(_runner_evidence(context)),
            )
        assert not inputs["output"].exists()
    else:
        receipt = canary.run_canary(
            **_run_kwargs(inputs), apply=True, confirmation=canary.APPLY_CONFIRMATION,
            runner=_runner_evidence,
        )
        change_signer(receipt["runner_evidence"])
        with pytest.raises(ValueError, match="signer continuity mismatch"):
            canary.validate_shipping_canary_receipt(receipt, prepared=inputs["prepared"])


def test_upgrade_signer_continuity_normalizes_thumbprint_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)

    def lowercase_baseline(context: dict[str, Any]) -> dict[str, Any]:
        evidence = _runner_evidence(context)
        evidence["baseline_setup"]["signer_thumbprint"] = SIGNER.lower()
        evidence["shipping_update"]["baseline_image"]["signer_thumbprint"] = SIGNER.lower()
        return evidence

    receipt = canary.run_canary(
        **_run_kwargs(inputs), apply=True, confirmation=canary.APPLY_CONFIRMATION,
        runner=lowercase_baseline,
    )
    canary.validate_shipping_canary_receipt(receipt, prepared=inputs["prepared"])


def test_windows_signer_guards_precede_build_install_and_baseline_launch() -> None:
    """Static ordering only; PowerShell/Authenticode remain Windows-unverified."""
    release = (canary.ROOT / "scripts" / "release.ps1").read_text(encoding="utf-8-sig")
    current_build = release.split("function Invoke-ProductRecoveryBuild {", 1)[1].split(
        "if ($productRecoveryRelease) {", 1
    )[0]
    assert current_build.index("release baseline preflight failed") < current_build.index(
        "$baselineSignature = Get-AuthenticodeSignature -LiteralPath $baselineExeTemp"
    ) < current_build.index("baseline executable signer continuity mismatch") < current_build.index(
        "python -m PyInstaller"
    )
    assert '$baselineSignature.Status -ne "Valid" -or' in current_build
    assert "$baselineSignature.SignerCertificate.Thumbprint -ne $thumbprint" in current_build
    assert "$baselineEntries.Count -ne 1 -or $baselineEntries[0].Length -le 0" in current_build
    powershell = canary._SANDBOX_POWERSHELL
    assert powershell.index("baseline Setup signer continuity mismatch") < powershell.index(
        "$setupProcess = Start-Process"
    )
    assert powershell.index("baseline executable signer continuity mismatch") < powershell.index(
        "$baselineProcess = Start-Process"
    )
    assert "$setupSignature.SignerCertificate.Thumbprint -ne [string]$canaryInput.signer_thumbprint" in powershell
    assert "$baselineSignature.SignerCertificate.Thumbprint -ne $setupSignature.SignerCertificate.Thumbprint" in powershell


def test_successful_runner_emits_tail_compatible_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)

    receipt = canary.run_canary(
        **_run_kwargs(inputs),
        output_path=inputs["output"],
        apply=True,
        confirmation=canary.APPLY_CONFIRMATION,
        runner=lambda context: _runner_evidence(context),
    )

    assert receipt["schema"] == "costflow.product_recovery_canary.v1"
    assert receipt["ready"] is True
    assert receipt["terminal_status"] == "passed"
    assert receipt["previous_release_version"] == PREVIOUS_VERSION
    assert receipt["installed_release_version"] == VERSION
    assert receipt["downloaded_package_sha256"] == inputs["prepared"]["assets"][1]["sha256"]
    assert receipt["runner_evidence"]["shipping_update"]["route"] == "delta"
    assert receipt["update_applied"] is True
    assert receipt["self_test_ok"] is True
    assert receipt["second_launch_ok"] is True
    assert receipt["cache_bypassed"] is True
    assert receipt["binding"] == inputs["prepared"]["binding"]
    assert receipt["asset_set_sha256"] == inputs["prepared"]["asset_set_sha256"]
    assert json.loads(inputs["output"].read_text(encoding="utf-8")) == receipt
    validated = real_tail._validate_canary(inputs["output"], prepared=inputs["prepared"])
    assert validated["downloaded_package_sha256"] == receipt["downloaded_package_sha256"]


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (("execution_boundary",), "host", "windows-sandbox"),
        (("baseline_installed_version",), VERSION, "baseline"),
        (("feed_sha256",), "0" * 64, "feed"),
        (("downloaded_package", "sha256"), "0" * 64, "package"),
        (("update_applied",), False, "update"),
        (("installed_release_version",), PREVIOUS_VERSION, "installed"),
        (("installed_image", "authenticode_status"), "UnknownError", "Authenticode"),
        (("installed_image", "signer_thumbprint"), "0" * 40, "signer"),
        (("installed_image", "bytes"), len(SIGNED_EXE_BYTES) + 1, "signed full package"),
        (("updater", "source_sha256_after"), "0" * 64, "updater"),
        (("self_test_ok",), False, "self-test"),
        (("gui_started",), False, "GUI"),
        (("second_launch_ok",), False, "second launch"),
        (("processes_terminated",), False, "process"),
    ],
)
def test_runner_evidence_fails_closed_on_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    path: tuple[str, ...],
    value: Any,
    message: str,
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)

    def drifted_runner(context: dict[str, Any]) -> dict[str, Any]:
        evidence = _runner_evidence(context)
        target: dict[str, Any] = evidence
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value
        return evidence

    with pytest.raises(canary.CanaryError, match=message):
        canary.run_canary(
            **_run_kwargs(inputs),
            apply=True,
            confirmation=canary.APPLY_CONFIRMATION,
            runner=drifted_runner,
        )


def test_canary_rejects_different_installed_exe_with_the_same_valid_signer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)

    def wrong_image_runner(context: dict[str, Any]) -> dict[str, Any]:
        evidence = _runner_evidence(context)
        evidence["installed_image"]["sha256"] = hashlib.sha256(
            b"different signed CostFlow executable"
        ).hexdigest()
        return evidence

    with pytest.raises(canary.CanaryError, match="installed image.*signed.*package"):
        canary.run_canary(
            **_run_kwargs(inputs),
            output_path=inputs["output"],
            apply=True,
            confirmation=canary.APPLY_CONFIRMATION,
            runner=wrong_image_runner,
        )

    assert not inputs["output"].exists()


@pytest.mark.parametrize("mode", ["same_content", "changed", "extra", "missing"])
def test_shipping_reconstructed_archive_requires_all_signed_content(tmp_path, monkeypatch, mode):
    inputs = _fixture(tmp_path, monkeypatch)

    def runner(context):
        evidence = _runner_evidence(context)
        witness = evidence["shipping_update"]
        path = Path(context["test_root"]) / "evidence" / "CostFlow-2.4.6-full.nupkg"
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            if mode != "missing":
                archive.writestr("lib/app/CostFlow.exe", b"changed" if mode == "changed" else SIGNED_EXE_BYTES)
            if mode == "extra":
                archive.writestr("lib/app/extra.dll", b"unapproved")
        previous_size = witness["applied_package"]["bytes"]
        witness["applied_package"] = {"name": "CostFlow-2.4.6-full.nupkg", **_descriptor(path)}
        log = Path(witness["update_log"]["path"])
        log.write_text(log.read_text(encoding="utf-8").replace(f"size={previous_size}", f"size={path.stat().st_size}"), encoding="utf-8")
        witness["update_log"] = _descriptor(log)
        return evidence

    if mode == "same_content":
        assert canary.run_canary(**_run_kwargs(inputs), apply=True, confirmation=canary.APPLY_CONFIRMATION, runner=runner)["ready"]
    else:
        with pytest.raises(canary.CanaryError, match="signed full package"):
            canary.run_canary(**_run_kwargs(inputs), apply=True, confirmation=canary.APPLY_CONFIRMATION, runner=runner)


@pytest.mark.parametrize("mode", ["valid", "wrong_pid", "missing_completion", "hook_only"])
def test_login_update_requires_pid_bound_native_completion_and_restart(tmp_path, monkeypatch, mode):
    inputs = _fixture(tmp_path, monkeypatch)

    def runner(context):
        evidence = _runner_evidence(context)
        witness = evidence["shipping_update"]
        log = Path(witness["update_log"]["path"])
        lines = [line.replace("DONE (delta→recon full)", "DONE (verified delta→full)")
                 for line in log.read_text(encoding="utf-8").splitlines() if " on_finished " not in line]
        log.write_text("\n".join(lines) + "\n", encoding="utf-8")
        witness["update_log"] = _descriptor(log)
        native = Path(witness["velopack_log"]["path"])
        pid = witness["apply_pid"] + (1 if mode == "wrong_pid" else 0)
        messages = ["Package version 2.4.6 applied successfully.",
                    "Setting environment variable: VELOPACK_RESTART=true", "About to launch: CostFlow.exe"]
        if mode == "missing_completion":
            messages.pop(0)
        if mode == "hook_only":
            messages[-1] += " --veloapp-updated"
        native.write_text("\n".join(f"[update:{pid}] [12:00:00] [INFO] {message}" for message in messages), encoding="utf-8")
        witness["velopack_log"] = _descriptor(native)
        return evidence

    if mode == "valid":
        result = canary.run_canary(**_run_kwargs(inputs), apply=True, confirmation=canary.APPLY_CONFIRMATION, runner=runner)
        assert result["runner_evidence"]["shipping_update"]["gui_install_mode"] == "login"
    else:
        with pytest.raises(canary.CanaryError, match="login update"):
            canary.run_canary(**_run_kwargs(inputs), apply=True, confirmation=canary.APPLY_CONFIRMATION, runner=runner)


def test_raw_package_apply_cannot_qualify_without_shipping_client_update_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)

    def raw_apply_runner(context: dict[str, Any]) -> dict[str, Any]:
        evidence = _runner_evidence(context)
        evidence.pop("shipping_update")
        return evidence

    with pytest.raises(canary.CanaryError, match="shipping client update"):
        canary.run_canary(
            **_run_kwargs(inputs),
            apply=True,
            confirmation=canary.APPLY_CONFIRMATION,
            runner=raw_apply_runner,
        )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("prefer_delta=True", "prefer_delta=False"),
        ("pid=123", "pid=999"),
        ("patch base=2.4.5", "patch base=2.2.4"),
        ("CostFlow-2.4.6-bbbbbbbbbbbb-delta.nupkg", "CostFlow-2.4.6-wrong-delta.nupkg"),
        ("on_finished apply_spawned (manual)", "missing apply spawn callback"),
        ("on_finished os_exit (manual)", "missing old process exit"),
        ("waitPid=123", "waitPid=999"),
        ("silent=False", "silent=True"),
        ("norestart=False", "norestart=True"),
        ("elevated=False", "elevated=True"),
        ("on_finished sync_done (manual)", "vp_download delta patch FAILED rc=1 → full fallback"),
    ],
)
def test_shipping_client_chain_rejects_missing_or_drifted_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, old: str, new: str
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)

    def drifted_runner(context: dict[str, Any]) -> dict[str, Any]:
        evidence = _runner_evidence(context)
        path = Path(evidence["shipping_update"]["update_log"]["path"])
        path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
        evidence["shipping_update"]["update_log"] = _descriptor(path)
        return evidence

    with pytest.raises(canary.CanaryError, match="shipping client"):
        canary.run_canary(
            **_run_kwargs(inputs), apply=True,
            confirmation=canary.APPLY_CONFIRMATION, runner=drifted_runner,
        )


@pytest.mark.parametrize("reason", ["test network interruption", "HTTP error\nFor more information check the upstream response"])
def test_shipping_client_explicit_full_fallback_retains_exact_package_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)

    def fallback_runner(context: dict[str, Any]) -> dict[str, Any]:
        evidence = _runner_evidence(context)
        full = context["packages"]["full_nupkg"]
        witness = evidence["shipping_update"]
        path = Path(witness["update_log"]["path"])
        lines = path.read_text(encoding="utf-8").splitlines()
        lines[1:3] = [
            f"2026-09-03T08:00:01 pid=123 vp_download delta attempt failed → full fallback: {reason}",
            f"2026-09-03T08:00:02 pid=123 vp_download direct full asset {full['name']}",
        ]
        path.write_text("\n".join(lines).replace("pkg=CostFlow-2.4.6-full.nupkg", f"pkg={full['name']}") + "\n", encoding="utf-8")
        witness["update_log"] = _descriptor(path)
        witness["applied_package"]["name"] = full["name"]
        evidence["downloaded_package"] = {field: full[field] for field in ("name", "bytes", "sha256")}
        return evidence

    receipt = canary.run_canary(
        **_run_kwargs(inputs), apply=True,
        confirmation=canary.APPLY_CONFIRMATION, runner=fallback_runner,
    )

    assert receipt["runner_evidence"]["shipping_update"]["route"] == "full_fallback"
    assert receipt["downloaded_package_sha256"] == inputs["prepared"]["assets"][0]["sha256"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("logs_absent_before_baseline_install", False),
        ("baseline_process_exited", False),
        ("candidate_auto_restarted", False),
        ("candidate_pid", 123),
        ("baseline_pid", 999),
        ("candidate_parent_pid", 999),
    ],
)
def test_shipping_client_chain_requires_fresh_process_transition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str, value: object
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)

    def stale_runner(context: dict[str, Any]) -> dict[str, Any]:
        evidence = _runner_evidence(context)
        evidence["shipping_update"][field] = value
        return evidence

    with pytest.raises(canary.CanaryError, match="shipping client"):
        canary.run_canary(
            **_run_kwargs(inputs), apply=True,
            confirmation=canary.APPLY_CONFIRMATION, runner=stale_runner,
        )


def test_test_root_must_be_new_and_outside_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)
    inputs["test_root"] = canary.ROOT / "forbidden-canary-root"

    with pytest.raises(ValueError, match="outside the repository"):
        canary.run_canary(**_run_kwargs(inputs))

    inputs["test_root"] = tmp_path / "nonempty"
    inputs["test_root"].mkdir()
    (inputs["test_root"] / "user.txt").write_text("preserve", encoding="utf-8")
    with pytest.raises(ValueError, match="must not already exist"):
        canary.run_canary(**_run_kwargs(inputs))
    assert (inputs["test_root"] / "user.txt").read_text(encoding="utf-8") == "preserve"


def test_staging_writes_sandbox_only_workflow_with_explicit_root_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)
    context = canary.build_canary_context(**_run_kwargs(inputs))

    staged = canary.stage_windows_sandbox(context)

    script = staged["script_path"].read_text(encoding="utf-8")
    config = staged["config_path"].read_text(encoding="utf-8")
    input_payload = json.loads(staged["input_path"].read_text(encoding="utf-8"))
    assert "--installto" in script
    assert "baseline Setup" in script
    assert "Save-PublicFeed $feedUri $feedDownload" in script
    assert "Get-AuthenticodeSignature" in script
    assert "SELFTEST_OK" in script
    assert "FindMainWindow" in script
    assert "second_launch_ok" in script
    assert "<Networking>Enable</Networking>" in config
    assert "<ReadOnly>true</ReadOnly>" in config
    assert input_payload["feed_url"].startswith("https://")
    assert input_payload["previous_release_version"] == PREVIOUS_VERSION
    assert input_payload["release_version"] == VERSION
    assert input_payload["expected_installed_image"] == {
        "bytes": len(SIGNED_EXE_BYTES),
        "sha256": hashlib.sha256(SIGNED_EXE_BYTES).hexdigest(),
    }


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell transport is Windows-only")
@pytest.mark.parametrize("guest,enabled,proxy,changed,passed", [
    ("WDAGUtilityAccount", 1, "127.0.0.1:7890", True, True),
    ("WDAGUtilityAccount", 1, "localhost:7890", True, True),
    ("WDAGUtilityAccount", 0, "127.0.0.1:7890", False, True),
    ("WDAGUtilityAccount", 1, "proxy.example:8080", False, True),
    ("HostUser", 1, "127.0.0.1:7890", False, False),
])
def test_guest_proxy_setup_is_scoped_and_preserves_remote_proxy(tmp_path, guest, enabled, proxy, changed, passed):
    script = tmp_path / "network.ps1"
    function = canary._SANDBOX_POWERSHELL.split("function Initialize-SandboxNetwork {", 1)[1].split("\n}\n", 1)[0]
    script.write_text(
        "$ErrorActionPreference='Stop';$canaryObservations=[ordered]@{};"
        f"$env:USERNAME='{guest}';$settings=[pscustomobject]@{{ProxyEnable={enabled};ProxyServer='{proxy}'}};"
        "$writes=0;function Get-ItemProperty {param($LiteralPath) $settings};"
        "function Set-ItemProperty {param($LiteralPath,$Name,$Value) "
        "if($LiteralPath -ne 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Internet Settings' -or $Name -ne 'ProxyEnable' -or $Value -ne 0){throw 'unexpected mutation'};"
        "$script:settings.ProxyEnable=$Value;$script:writes++};"
        "function Initialize-SandboxNetwork {" + function + "\n}\n"
        "try {Initialize-SandboxNetwork;$ok=$true}catch{$ok=$false};"
        "@{ok=$ok;writes=$writes;changed=$canaryObservations.guest_loopback_proxy_disabled}|ConvertTo-Json -Compress",
        encoding="utf-8",
    )
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script.read_text(encoding="utf-8")],
                            capture_output=True, text=True, timeout=20, check=True)
    observed = json.loads(result.stdout)
    assert observed["ok"] is passed
    assert observed["writes"] == int(changed)
    assert bool(observed["changed"]) is changed


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell transport is Windows-only")
@pytest.mark.parametrize("route,passed", [("/ok", True), ("/tampered", False), ("/redirect", False), ("/denied", False)])
def test_feed_preflight_real_http_rejects_redirect_error_and_changed_bytes(tmp_path, monkeypatch, route, passed):
    inputs = _fixture(tmp_path, monkeypatch)
    staged = canary.stage_windows_sandbox(canary.build_canary_context(**_run_kwargs(inputs)))
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append((self.path, self.headers.get("Cache-Control")))
            self.send_response(302 if self.path == "/redirect" else 401 if self.path == "/denied" else 200)
            if self.path == "/redirect":
                self.send_header("Location", "/ok")
            self.end_headers()
            self.wfile.write(b"changed" if self.path == "/tampered" else b"bound feed")

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    def quote(value):
        return "'" + str(value).replace("'", "''") + "'"
    output = tmp_path / "download.json"
    command = (
        "$ErrorActionPreference='Stop';$tokens=$null;$errors=$null;$canaryObservations=[ordered]@{};$failedStep='feed_check';"
        "Import-Module (Join-Path $PSHOME 'Modules\\Microsoft.PowerShell.Utility\\Microsoft.PowerShell.Utility.psd1');"
        f"$ast=[System.Management.Automation.Language.Parser]::ParseFile({quote(staged['script_path'])},[ref]$tokens,[ref]$errors);"
        "foreach($name in @('Save-PublicFeed','Assert-Hash')){$function=$ast.Find({param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name},$true);Invoke-Expression $function.Extent.Text};"
        f"Save-PublicFeed 'http://127.0.0.1:{server.server_port}{route}' {quote(output)};"
        f"Assert-Hash {quote(output)} '{hashlib.sha256(b'bound feed').hexdigest()}' 'feed'"
    )
    try:
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, check=False)
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=3)
    assert (result.returncode == 0) is passed, result.stderr
    assert calls == [(route, "no-cache, no-store")]
    if passed:
        assert output.read_bytes() == b"bound feed"
    else:
        assert {"/tampered": "hash mismatch", "/redirect": "feed HTTP status invalid", "/denied": "401"}[route] in result.stderr


def test_output_is_create_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)
    inputs["output"].write_text("owner evidence\n", encoding="utf-8")

    with pytest.raises(canary.CanaryError, match="already exists"):
        canary.run_canary(
            **_run_kwargs(inputs),
            output_path=inputs["output"],
            apply=True,
            confirmation=canary.APPLY_CONFIRMATION,
            runner=lambda context: _runner_evidence(context),
        )

    assert inputs["output"].read_text(encoding="utf-8") == "owner evidence\n"


def test_failed_sandbox_preserves_the_actual_failed_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)
    context = canary.build_canary_context(**_run_kwargs(inputs))
    context["ca_certificate"] = {"sha256": "1" * 64}
    failed_receipt = tmp_path / "failed-runner.json"
    failed_receipt.write_text(json.dumps({
        "schema": canary.RUNNER_SCHEMA,
        "terminal_status": "failed",
        "failed_step": "baseline_apply",
    }), encoding="utf-8")
    monkeypatch.setattr(canary.sys, "platform", "win32")
    monkeypatch.setattr(canary, "DEFAULT_SANDBOX_EXE", inputs["updater"])
    monkeypatch.setattr(canary, "stage_windows_sandbox", lambda _context: {
        "config_path": tmp_path / "fake.wsb", "evidence_path": failed_receipt,
    })
    monkeypatch.setattr(canary.subprocess, "Popen", lambda *_args, **_kwargs: SimpleNamespace(poll=lambda: 0, wait=lambda **_kw: 0))

    with pytest.raises(canary.CanaryError, match="Windows Sandbox canary failed at baseline_apply"):
        evidence = canary.WindowsSandboxRunner(process_inventory=lambda: [])(context)
        canary._validate_runner_evidence(evidence, context=context)


def test_sandbox_appx_launcher_exit_keeps_waiting_for_its_exact_remote_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)
    context = canary.build_canary_context(**_run_kwargs(inputs))
    context["ca_certificate"] = None
    ca = tmp_path / "ca.cer"
    ca.write_bytes(b"public CA")
    context["ca_certificate"] = _descriptor(ca)
    config = inputs["test_root"] / "CostFlow-2.4.6-canary.wsb"
    remote_exe = r"C:\Program Files\WindowsApps\MicrosoftWindows.WindowsSandbox_test\WindowsSandboxRemoteSession.exe"
    own = {"pid": 1234, "created_at": "2026-09-04T01:00:00Z", "executable": remote_exe,
           "command_line": subprocess.list2cmdline([remote_exe, str(config)])}
    other = {**own, "pid": 5678, "command_line": subprocess.list2cmdline([remote_exe, str(tmp_path / "other.wsb")])}
    sessions = [own, other]
    stopped = []
    monkeypatch.setattr(canary, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(canary, "DEFAULT_SANDBOX_EXE", inputs["updater"])
    monkeypatch.setattr(canary.subprocess, "Popen", lambda *_a, **_kw: SimpleNamespace(
        poll=lambda: 0, wait=lambda **_kw: 0,
        terminate=lambda: pytest.fail("exited APPX launcher must not be terminated"),
    ))

    def publish_receipt(_seconds: float) -> None:
        evidence = _runner_evidence(context)
        (inputs["test_root"] / "evidence" / "runner-evidence.json").write_text(json.dumps(evidence), encoding="utf-8")

    def stop_session(identity: dict[str, Any]) -> None:
        stopped.append(identity["pid"])
        sessions.remove(identity)

    monkeypatch.setattr(canary.time, "sleep", publish_receipt)
    runner = canary.WindowsSandboxRunner(process_inventory=lambda: list(sessions), stop_session=stop_session)
    result = runner(context)

    assert result["terminal_status"] == "passed"
    assert stopped == [1234]
    assert sessions == [other]


def test_sandbox_timeout_closes_only_the_matching_config_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)
    context = canary.build_canary_context(**_run_kwargs(inputs))
    ca = tmp_path / "ca.cer"
    ca.write_bytes(b"public CA")
    context["ca_certificate"] = _descriptor(ca)
    config = inputs["test_root"] / "CostFlow-2.4.6-canary.wsb"
    remote_exe = r"C:\Program Files\WindowsApps\MicrosoftWindows.WindowsSandbox_test\WindowsSandboxRemoteSession.exe"
    own = {"pid": 321, "created_at": "2026-09-04T01:00:00Z", "executable": remote_exe,
           "command_line": subprocess.list2cmdline([remote_exe, str(config)])}
    other = {**own, "pid": 654, "command_line": subprocess.list2cmdline([remote_exe, str(config) + ".other"])}
    sessions = [own, other]
    stopped = []
    ticks = [0.0]
    monkeypatch.setattr(canary, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(canary, "DEFAULT_SANDBOX_EXE", inputs["updater"])
    monkeypatch.setattr(canary.subprocess, "Popen", lambda *_a, **_kw: SimpleNamespace(poll=lambda: 0, wait=lambda **_kw: 0))
    monkeypatch.setattr(canary.time, "monotonic", lambda: ticks[0])
    monkeypatch.setattr(canary.time, "sleep", lambda _seconds: ticks.__setitem__(0, ticks[0] + 61))

    def stop_session(identity: dict[str, Any]) -> None:
        stopped.append(identity["pid"])
        sessions.remove(identity)

    runner = canary.WindowsSandboxRunner(timeout_seconds=60, process_inventory=lambda: list(sessions), stop_session=stop_session)
    with pytest.raises(canary.CanaryError, match="canary timed out"):
        runner(context)
    assert stopped == [321]
    assert sessions == [other]


@pytest.mark.skipif(sys.platform != "win32", reason="Native identity cleanup is Windows-only")
def test_native_session_cleanup_rechecks_creation_identity_before_stopping(
    tmp_path: Path,
) -> None:
    # A task-owned cmd process blocks on redirected stdin; this is not a Sandbox.
    fake_session = tmp_path / "WindowsSandboxRemoteSession.exe"
    shutil.copyfile(r"C:\Windows\System32\cmd.exe", fake_session)
    process = subprocess.Popen([str(fake_session), "/d", "/c", "set /p value="],
                               stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        identity = next(item for item in canary._sandbox_process_inventory() if item["pid"] == process.pid)
        canary._stop_sandbox_session({**identity, "created_at": "2000-01-01T00:00:00.0000000Z"})
        assert process.poll() is None, "a reused/stale PID identity must never be stopped"
        canary._stop_sandbox_session(identity)
        process.wait(timeout=10)
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)
        if process.stdin is not None:
            process.stdin.close()


def test_sandbox_never_downloads_or_applies_candidate_outside_the_shipping_gui(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)
    staged = canary.stage_windows_sandbox(canary.build_canary_context(**_run_kwargs(inputs)))
    script = staged["script_path"].read_text(encoding="utf-8")

    assert "Invoke-Apply" not in script
    assert "--installto" in script
    assert "$baselineSetup" in script
    assert "Copy-Item -LiteralPath $updater" not in script
    assert "Copy-Item -LiteralPath $baseline" not in script
    assert "$packageResponse = Invoke-WebRequest" not in script
    assert "candidate_apply" not in script


def test_baseline_only_rehearsal_needs_no_candidate_and_disables_networking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)
    baseline = inputs["prepared"]["baseline"]
    ca = tmp_path / "canary-ca.cer"
    ca.write_bytes(b"public CA")
    monkeypatch.setattr(canary, "BASELINE_FULL_SHA256", baseline["sha256"], raising=False)
    monkeypatch.setattr(canary, "BASELINE_FULL_BYTES", baseline["bytes"], raising=False)

    staged = canary.stage_baseline_install_rehearsal(
        test_root=inputs["test_root"], baseline_setup_path=inputs["baseline_setup"],
        baseline_path=Path(baseline["path"]), updater_path=inputs["updater"], ca_certificate_path=ca,
    )

    input_payload = json.loads(staged["input_path"].read_text(encoding="utf-8"))
    assert input_payload["baseline_only"] is True
    assert "feed_url" not in input_payload
    assert "packages" not in input_payload
    assert "<Networking>Disable</Networking>" in staged["config_path"].read_text(encoding="utf-8")
    script = staged["script_path"].read_text(encoding="utf-8")
    assert "if ($canaryInput.baseline_only)" in script
    assert "costflow.baseline_install_rehearsal.v1" in script
    assert "candidate_downloaded=$false" in script


def test_staged_runner_exposes_precise_sanitized_baseline_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)
    staged = canary.stage_windows_sandbox(canary.build_canary_context(**_run_kwargs(inputs)))
    script = staged["script_path"].read_text(encoding="utf-8")
    for step in ("baseline_setup_wait", "baseline_setup_exit", "baseline_version",
                 "baseline_updater_hash", "baseline_package_hash", "baseline_exe_hash",
                 "baseline_exe_signature"):
        assert f"$failedStep = '{step}'" in script
    assert "$result.observations = $canaryObservations" in script
    assert "$result.script_line" in script
    assert "$_.Exception.Message" not in script
    assert "$null -eq $setupExitCode" in script
    for name in ("self", "second"):
        assert f"${name}Handle = ${name}.Handle" in script
    assert "$null -eq $selfExitCode" in script
    assert "$null -eq $secondExitCode" in script


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell parser is Windows-only")
def test_generated_version_reader_parses_unchanged_shipped_utf8_manifest_in_ps5(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)
    staged = canary.stage_windows_sandbox(canary.build_canary_context(**_run_kwargs(inputs)))
    installed = tmp_path / "installed"
    (installed / "current").mkdir(parents=True)
    # Exact 489-byte, no-BOM sq.version from the immutable v2.2.5 full package.
    manifest = base64.b64decode(
        "PD94bWwgdmVyc2lvbj0iMS4wIiBlbmNvZGluZz0idXRmLTgiPz4KPHBhY2thZ2UgeG1sbnM9Imh0dHA6Ly9zY2hlbWFzLm1pY3Jvc29mdC5jb20vcGFja2FnaW5nLzIwMTAvMDcvbnVzcGVjLnhzZCI+CjxtZXRhZGF0YT4KPGlkPkNvc3RGbG93PC9pZD4KPHRpdGxlPkNvc3RGbG93PC90aXRsZT4KPGRlc2NyaXB0aW9uPkNvc3RGbG93PC9kZXNjcmlwdGlvbj4KPGF1dGhvcnM+5rGk5oCA6ZGrwrdDb3N05bel5L2c5a6kPC9hdXRob3JzPgo8dmVyc2lvbj4yLjIuNTwvdmVyc2lvbj4KPGNoYW5uZWw+d2luPC9jaGFubmVsPgo8bWFpbkV4ZT5Db3N0Rmxvdy5leGU8L21haW5FeGU+Cjxvcz53aW48L29zPgo8cmlkPndpbjwvcmlkPgo8c2hvcnRjdXRMb2NhdGlvbnM+RGVza3RvcCxTdGFydE1lbnVSb290PC9zaG9ydGN1dExvY2F0aW9ucz4NCjxzaG9ydGN1dEF1bWlkPnZlbG9wYWNrLkNvc3RGbG93PC9zaG9ydGN1dEF1bWlkPgo8L21ldGFkYXRhPgo8L3BhY2thZ2U+"
    )
    assert len(manifest) == 489
    (installed / "current" / "sq.version").write_bytes(manifest)
    def quote(value: Path) -> str:
        return "'" + str(value).replace("'", "''") + "'"
    command = (
        "$ErrorActionPreference='Stop';$tokens=$null;$errors=$null;$canaryObservations=[ordered]@{};"
        f"$ast=[System.Management.Automation.Language.Parser]::ParseFile({quote(staged['script_path'])},[ref]$tokens,[ref]$errors);"
        "$function=$ast.Find({param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Get-Version'},$true);"
        "Invoke-Expression $function.Extent.Text;"
        f"Get-Version {quote(installed)}"
    )
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "2.2.5"


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell parser is Windows-only")
def test_generated_log_capture_preserves_host_root_in_powershell_function_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)
    staged = canary.stage_windows_sandbox(canary.build_canary_context(**_run_kwargs(inputs)))
    source = tmp_path / "source-update.log"
    source.write_text("shipping client log\n", encoding="utf-8")
    evidence = tmp_path / "capture"
    evidence.mkdir()
    def quote(path: Path) -> str:
        return "'" + str(path).replace("'", "''") + "'"
    command = (
        "$ErrorActionPreference='Stop';"
        "Import-Module (Join-Path $PSHOME 'Modules\\Microsoft.PowerShell.Utility\\Microsoft.PowerShell.Utility.psd1');"
        "$tokens=$null;$errors=$null;"
        f"$ast=[System.Management.Automation.Language.Parser]::ParseFile({quote(staged['script_path'])},[ref]$tokens,[ref]$errors);"
        "$function=$ast.Find({param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Save-ClientLog'},$true);"
        "Invoke-Expression $function.Extent.Text;"
        f"$input=[PSCustomObject]@{{host_test_root={quote(inputs['test_root'])}}};"
        "$canaryInput=$input;"
        f"$evidenceRoot={quote(evidence)};"
        f"Save-ClientLog {quote(source)} 'client-update.log' | ConvertTo-Json -Compress"
    )
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                            capture_output=True, text=True, timeout=30, check=False)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["path"] == str(inputs["test_root"] / "evidence" / "client-update.log")


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell parser is Windows-only")
def test_generated_sandbox_powershell_is_syntactically_valid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs = _fixture(tmp_path, monkeypatch)
    context = canary.build_canary_context(**_run_kwargs(inputs))
    staged = canary.stage_windows_sandbox(context)
    quoted_path = str(staged["script_path"]).replace("'", "''")
    command = (
        f"$path='{quoted_path}';$tokens=$null;$errors=$null;"
        "[System.Management.Automation.Language.Parser]::ParseFile($path,[ref]$tokens,[ref]$errors)|Out-Null;"
        "if($errors.Count){$errors|ForEach-Object{$_.Message};exit 1}"
    )

    result = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            command,
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )

    assert result.returncode == 0, result.stdout + result.stderr
