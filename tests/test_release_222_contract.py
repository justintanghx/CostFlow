from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PREPARED_EVIDENCE_TYPES = (
    "plan_compliance",
    "full_gate",
    "staging",
    "signed_gui",
    "deployed_source",
    "production_smoke",
    "public_ingress_cutover",
)
DOMAIN_HEALTH_URLS = {
    "supabase_auth": "https://api.costflowx.com/auth/v1/health",
    "business_api": "https://api.costflowx.com/business-api/health",
    "admin_api": "https://api.costflowx.com/admin-api/health",
    "ai_gateway": "https://api.costflowx.com/ai/health",
}
COMPLETION_DEFINITION_CHECKS = (
    "postgres_single_authority",
    "zero_runtime_local_shared_business",
    "validated_cache_only",
    "offline_fail_closed",
    "revision_hash_consistency",
    "server_authoritative_compute",
    "views_14",
    "imports_11",
    "retained_edits_cloud",
    "local_authority_rebuild",
    "public_tls_only",
    "application_restore_recovery",
    "performance_gates_implemented",
)
FUTURE_GATE_SCHEDULE = (
    "staging",
    "final_full_gate",
    "clean_signed_build",
    "independent_gui_acceptance",
    "production_deploy_smoke",
    "promotion_post_smoke",
)


def _load_promotion_module():
    path = ROOT / "scripts" / "release_promotion_manifest.py"
    spec = importlib.util.spec_from_file_location("release_promotion_manifest", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_sandbox_module():
    path = ROOT / "scripts" / "phase9_windows_sandbox_config.py"
    spec = importlib.util.spec_from_file_location("phase9_windows_sandbox_config", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write_signed_build_assets(release_dir: Path) -> bytes:
    release_dir.mkdir()
    portable_exe = b"signed portable executable"
    (release_dir / "CostFlow-win-Setup.exe").write_bytes(b"signed setup")
    (release_dir / "CostFlow-2.2.2-full.nupkg").write_bytes(b"full package")
    (release_dir / "releases.win.json").write_text(
        json.dumps(
            {
                "Assets": [
                    {
                        "PackageId": "CostFlow",
                        "Version": "2.2.2",
                        "Type": "Full",
                        "FileName": "CostFlow-2.2.2-full.nupkg",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with zipfile.ZipFile(release_dir / "CostFlow-win-Portable.zip", "w") as archive:
        archive.writestr(".portable", b"")
        archive.writestr("current/CostFlow.exe", portable_exe)
    return portable_exe


def _write_release_assets(release_dir: Path) -> None:
    release_dir.mkdir()
    with zipfile.ZipFile(release_dir / "CostFlow-win-Portable.zip", "w") as archive:
        archive.writestr(".portable", b"")
        archive.writestr("current/CostFlow.exe", b"portable executable")
    for name, payload in {
        "CostFlow-2.2.2-full.nupkg": b"package",
        "CostFlow-win-Setup.exe": b"setup",
        "RELEASES": b"legacy-feed",
        "assets.win.json": json.dumps(
            [
                {"RelativeFileName": "CostFlow-win-Setup.exe", "Type": "Installer"},
                {"RelativeFileName": "CostFlow-2.2.2-full.nupkg", "Type": "Full"},
                {"RelativeFileName": "CostFlow-win-Portable.zip", "Type": "Portable"},
            ]
        ).encode(),
        "releases.win.json": json.dumps(
            {
                "Assets": [
                    {
                        "PackageId": "CostFlow",
                        "Version": "2.2.2",
                        "Type": "Full",
                        "FileName": "CostFlow-2.2.2-full.nupkg",
                    }
                ]
            }
        ).encode(),
    }.items():
        (release_dir / name).write_bytes(payload)


def _write_bound_evidence(
    tmp_path: Path,
    evidence_type: str,
    *,
    source_commit: str = "f" * 40,
    source_tree: str = "e" * 40,
    source_archive_sha256: str = "a" * 64,
    signer_thumbprint: str = "B" * 40,
) -> Path:
    path = tmp_path / f"{evidence_type}.json"
    artifact = tmp_path / f"{evidence_type}.machine-artifact"
    artifact.write_bytes(f"{evidence_type} machine result".encode())
    payload = {
        "schema": "costflow.release_evidence.v1",
        "evidence_type": evidence_type,
        "release_version": "2.2.2",
        "binding": {
            "commit": source_commit,
            "tree": source_tree,
            "source_archive_sha256": source_archive_sha256,
        },
        "terminal_status": "passed",
        "ready": True,
        "artifacts": [
            {
                "label": f"{evidence_type}_machine_result",
                "path": str(artifact),
                "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
            }
        ],
    }
    if evidence_type == "signed_gui":
        payload["signer_thumbprint"] = signer_thumbprint
        payload["version_identity"] = {
            "about_version": "2.2.2",
            "installer_version": "2.2.2",
            "feed_version": "2.2.2",
        }
    if evidence_type == "deployed_source":
        payload["production_version"] = "2.2.2"
    if evidence_type == "github_release":
        payload["artifacts"][0]["label"] = "github_release_api_result"
        payload["github_release"] = {
            "repository": "justintanghx/CostFlow",
            "release_version": "2.2.2",
            "tag_name": "v2.2.2",
            "target_commit": source_commit,
            "draft": False,
            "prerelease": False,
            "published": True,
            "url": ("https://github.com/justintanghx/CostFlow/releases/tag/v2.2.2"),
        }
    if evidence_type == "plan_compliance":
        labels = (
            "completion_matrix",
            "application_restore",
            "focused_static",
            "tracked_plan",
            "tracked_attestation",
            "source_archive",
        )
        artifacts = []
        for label in labels:
            bound = tmp_path / f"plan-compliance-{label}.machine-artifact"
            bound.write_text(label, encoding="utf-8")
            artifacts.append(
                {
                    "label": label,
                    "path": str(bound),
                    "sha256": hashlib.sha256(bound.read_bytes()).hexdigest(),
                }
            )
        payload["artifacts"] = artifacts
        payload["plan_compliance"] = {
            "schema": "costflow.plan_compliance.v1",
            "phase": "pre_freeze",
            "checks_run": 1,
            "source_binding_verified": True,
            "completion_definition_verified": True,
            "hard_gate_matrix_verified": True,
            "completion_definition_checks": list(COMPLETION_DEFINITION_CHECKS),
            "future_gate_schedule": list(FUTURE_GATE_SCHEDULE),
            "nonduplication_verified": True,
        }
    if evidence_type == "production_smoke":
        payload["full_entry_smoke"] = {
            "observed_at": "2026-07-14T01:00:00Z",
            "urls": DOMAIN_HEALTH_URLS,
            "system_public_ca": True,
            "hostname_verified": True,
            "results": {
                name: {"url": url, "status_code": 200, "passed": True}
                for name, url in DOMAIN_HEALTH_URLS.items()
            },
        }
    if evidence_type == "public_ingress_cutover":
        production_smoke = tmp_path / "production_smoke.json"
        assert production_smoke.is_file()
        gate_artifacts = [
            {
                "label": "production_smoke",
                "path": str(production_smoke),
                "sha256": hashlib.sha256(production_smoke.read_bytes()).hexdigest(),
            }
        ]
        for label in (
            "before_snapshot",
            "after_snapshot",
            "post_close_probe",
            "rollback_plan",
            "rollback_validation",
        ):
            gate_artifact = tmp_path / f"public-ingress-{label}.machine-artifact"
            gate_artifact.write_text(label, encoding="utf-8")
            gate_artifacts.append(
                {
                    "label": label,
                    "path": str(gate_artifact),
                    "sha256": hashlib.sha256(gate_artifact.read_bytes()).hexdigest(),
                }
            )
        payload["artifacts"] = gate_artifacts
        payload["blocking_failures"] = []
        payload["public_ingress_cutover"] = {
            "schema": "costflow.public_ingress_cutover.v1",
            "production_smoke_sha256": hashlib.sha256(production_smoke.read_bytes()).hexdigest(),
            "public_rule_identities": ["legacy-public-https"],
            "original_public_rules_sha256": "c" * 64,
            "legacy_public_endpoint": {"host": "124.223.205.189", "port": 8443},
            "public_8443_open_before": True,
            "public_8443_open_after": False,
            "other_public_ingress_unchanged": True,
            "internal_container_network_unchanged": True,
            "legacy_public_endpoint_reachable": False,
            "new_domain_full_entry_healthy": True,
            "failure_reopen_required": False,
            "failure_reopen_proven": False,
            "external_probe_distinct_machine": True,
            "reopen_plan_preserved": True,
            "legacy_2_2_1_transition_retained": False,
        }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _prepared_evidence(tmp_path: Path) -> dict[str, Path]:
    return {key: _write_bound_evidence(tmp_path, key) for key in PREPARED_EVIDENCE_TYPES}


def test_check_ps1_runs_one_no_maxfail_eight_worker_suite() -> None:
    text = (ROOT / "scripts" / "check.ps1").read_text(encoding="utf-8-sig")

    pytest_lines = [line.strip() for line in text.splitlines() if "python -m pytest" in line]

    assert pytest_lines == ["python -m pytest -n 8 --dist loadfile -q --junit-xml=$pytestReport"]
    assert "maxfail" not in text.lower()


def test_promotion_manifest_requires_feed_last_and_hashes_every_asset(tmp_path: Path) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)

    manifest = module.build_promotion_manifest(
        release_dir,
        version="2.2.2",
        source_commit="f" * 40,
        source_tree="e" * 40,
        source_archive_sha256="a" * 64,
        signer_thumbprint="B" * 40,
        evidence_paths=_prepared_evidence(tmp_path),
    )

    assert manifest["ready"] is True
    assert manifest["manifest_type"] == "prepared"
    assert manifest["upload_order"][-1] == "releases.win.json"
    assert manifest["feed_upload_planned_last"] is True
    assert "feed_published_last" not in manifest
    assert len(manifest["assets"]) == 6
    assert all(item["size"] > 0 and len(item["sha256"]) == 64 for item in manifest["assets"])
    assert manifest["source"]["commit"] == "f" * 40
    assert set(manifest["evidence"]) == set(PREPARED_EVIDENCE_TYPES)
    assert all(item["artifacts"] for item in manifest["evidence"].values())
    identity = manifest["version_identity"]
    assert identity["version"] == "2.2.2"
    assert identity["signer_thumbprint"] == "B" * 40
    assert identity["database_migration"]["version"] == max(
        path.name.split("_", 1)[0]
        for path in (ROOT / "business_api" / "sql").glob("[0-9][0-9][0-9]_*.sql")
    )
    assert identity["github_release"] == {
        "repository": "justintanghx/CostFlow",
        "release_version": "2.2.2",
        "tag_name": "v2.2.2",
        "target_commit": "f" * 40,
        "draft": False,
        "prerelease": False,
        "expected_url": ("https://github.com/justintanghx/CostFlow/releases/tag/v2.2.2"),
    }
    hashes = identity["artifact_sha256"]
    assert hashes["portable_exe"] == hashlib.sha256(b"portable executable").hexdigest()
    assert hashes["setup"] == hashlib.sha256(b"setup").hexdigest()
    assert hashes["full_nupkg"] == hashlib.sha256(b"package").hexdigest()
    assert (
        hashes["feed"]
        == hashlib.sha256((release_dir / "releases.win.json").read_bytes()).hexdigest()
    )


def test_promotion_manifest_rejects_metadata_that_references_missing_asset(tmp_path: Path) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    release_dir.mkdir()
    for name, payload in {
        "CostFlow-2.2.2-full.nupkg": b"package",
        "CostFlow-win-Setup.exe": b"setup",
        "CostFlow-win-Portable.zip": b"portable",
        "RELEASES": b"legacy-feed",
        "assets.win.json": b'[{"RelativeFileName":"missing.exe","Type":"Installer"}]',
        "releases.win.json": b'{"Assets":[]}',
    }.items():
        (release_dir / name).write_bytes(payload)

    manifest = module.build_promotion_manifest(
        release_dir,
        version="2.2.2",
        source_commit="f" * 40,
        source_tree="e" * 40,
        source_archive_sha256="a" * 64,
        signer_thumbprint="B" * 40,
        evidence_paths=_prepared_evidence(tmp_path),
    )

    assert manifest["ready"] is False
    assert "metadata references missing release asset: missing.exe" in manifest["issues"]


def test_promotion_rejects_manifest_if_feed_is_not_last(tmp_path: Path) -> None:
    module = _load_promotion_module()
    payload = {
        "schema_version": 2,
        "manifest_type": "prepared",
        "ready": True,
        "release_dir": str(tmp_path),
        "upload_order": ["releases.win.json", "asset.nupkg"],
        "assets": [],
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="feed must be the final upload"):
        module.load_promotion_manifest(path)


def test_optional_full_setup_has_a_distinct_promotion_role() -> None:
    module = _load_promotion_module()

    assert module._asset_role(Path("CostFlow-win-Setup.exe"), version="2.2.2") == "setup"
    assert (
        module._asset_role(Path("CostFlow-Full-Setup-2.2.2.exe"), version="2.2.2") == "full_setup"
    )


def test_signed_build_cli_emits_deterministic_sandbox_compatible_manifest(
    tmp_path: Path,
) -> None:
    promotion = _load_promotion_module()
    sandbox = _load_sandbox_module()
    release_dir = tmp_path / "release"
    portable_exe = _write_signed_build_assets(release_dir)
    common = [
        "signed-build",
        "--release-dir",
        str(release_dir),
        "--version",
        "2.2.2",
        "--source-commit",
        "f" * 40,
        "--source-tree",
        "e" * 40,
        "--source-archive-sha256",
        "a" * 64,
        "--signer-thumbprint",
        "B" * 40,
    ]
    first = release_dir / "signed-build-2.2.2.json"
    second = release_dir / "signed-build-2.2.2-copy.json"

    assert promotion.main([*common, "--json-out", str(first)]) == 0
    assert promotion.main([*common, "--json-out", str(second)]) == 0
    assert first.read_bytes() == second.read_bytes()

    payload = json.loads(first.read_text(encoding="utf-8"))
    assert payload == {
        "schema": "costflow.signed_build.v1",
        "release_version": "2.2.2",
        "binding": {
            "commit": "f" * 40,
            "tree": "e" * 40,
            "source_archive_sha256": "a" * 64,
        },
        "signer_thumbprint": "B" * 40,
        "production_feed_url": (
            "https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/"
            "costflow/velopack/releases.win.json"
        ),
        "artifacts": [
            {
                "label": "setup",
                "path": "CostFlow-win-Setup.exe",
                "sha256": hashlib.sha256(b"signed setup").hexdigest(),
            },
            {
                "label": "portable_zip",
                "path": "CostFlow-win-Portable.zip",
                "sha256": hashlib.sha256(
                    (release_dir / "CostFlow-win-Portable.zip").read_bytes()
                ).hexdigest(),
            },
            {
                "label": "portable_exe",
                "path": "CostFlow-win-Portable.zip::current/CostFlow.exe",
                "sha256": hashlib.sha256(portable_exe).hexdigest(),
            },
            {
                "label": "full_nupkg",
                "path": "CostFlow-2.2.2-full.nupkg",
                "sha256": hashlib.sha256(b"full package").hexdigest(),
            },
            {
                "label": "feed",
                "path": "releases.win.json",
                "sha256": hashlib.sha256(
                    (release_dir / "releases.win.json").read_bytes()
                ).hexdigest(),
            },
        ],
    }

    output = sandbox.write_wsb_config(
        output_path=tmp_path / "CostFlow-2.2.2.wsb",
        repo_root=ROOT,
        release_dir=release_dir,
        evidence_dir=tmp_path / "evidence",
        signed_build_manifest=first,
    )
    assert output.is_file()


def test_release_script_never_mutates_committed_version() -> None:
    text = (ROOT / "scripts" / "release.ps1").read_text(encoding="utf-8-sig")

    assert "WriteAllText" not in text
    assert "__version__ =" not in text
    assert "release_promotion_manifest.py" in text
    assert "git status --porcelain" in text
    assert "--untracked-files=no" not in text
    assert "git rev-parse 'HEAD^{tree}'" in text
    assert 'Join-Path $portableStage ".portable"' in text
    assert "Compress-Archive -LiteralPath $portableInputs" in text
    assert "$fullSetupSignature" in text
    assert '[ValidateSet("PreFreeze", "Build", "PrepareAndPromote", "Terminal")]' in text
    assert "--completion-matrix" in text
    assert "--plan-compliance-evidence" in text
    assert "--full-gate-evidence" in text
    assert "--production-smoke-evidence" in text
    assert "--public-ingress-cutover-evidence" in text
    assert "release_promotion_manifest.py terminal" in text
    assert "release_promotion_manifest.py signed-build" in text
    assert '"signed-build-$Version.json"' in text
    assert "--post-promote-evidence" in text
    assert 'throw "releases.win.json' in text


def test_repository_release_version_contract_is_single_source_and_complete() -> None:
    module = _load_promotion_module()

    identity = module.repository_version_identity("2.2.2")

    assert identity == {
        "version": "2.2.2",
        "code_version": "2.2.2",
        "about_uses_code_version": True,
        "release_script_immutable_version": True,
        "changelog_sections": [
            "Features",
            "Fixes",
            "Business semantics",
            "Schema / migration",
            "Known issues",
            "Compatibility / rollback",
        ],
    }


@pytest.mark.parametrize(
    ("evidence_type", "field", "expected_message"),
    [
        ("deployed_source", "production_version", "production deployment version"),
        ("signed_gui", "version_identity", "signed_gui version identity"),
    ],
)
def test_prepared_manifest_rejects_runtime_version_identity_drift(
    tmp_path: Path,
    evidence_type: str,
    field: str,
    expected_message: str,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    path = evidence[evidence_type]
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload[field] = "2.2.1" if field == "production_version" else {}
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match=expected_message):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit="f" * 40,
            source_tree="e" * 40,
            source_archive_sha256="a" * 64,
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )


def test_prepared_manifest_rejects_database_migration_identity_tampering(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    manifest = module.build_promotion_manifest(
        release_dir,
        version="2.2.2",
        source_commit="f" * 40,
        source_tree="e" * 40,
        source_archive_sha256="a" * 64,
        signer_thumbprint="B" * 40,
        evidence_paths=_prepared_evidence(tmp_path),
    )
    manifest["version_identity"]["database_migration"]["version"] = "000"
    path = tmp_path / "prepared.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(ValueError, match="version identity changed"):
        module.load_promotion_manifest(path)


def _write_pre_freeze_matrix(
    tmp_path: Path,
    *,
    future_gate_schedule: list[dict[str, object]] | None = None,
) -> tuple[Path, Path, Path, Path]:
    archive = tmp_path / "source.tar"
    archive.write_bytes(b"source")
    archive_sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    plan = tmp_path / "plan.md"
    plan.write_text("# locked completion definition\n", encoding="utf-8")
    plan_sha = _load_promotion_module().canonical_text_sha256(plan).upper()
    attestation = tmp_path / "attestation.md"
    attestation.write_text(f"- Plan SHA-256: `{plan_sha}`\n", encoding="utf-8")
    application_restore = _write_bound_evidence(
        tmp_path,
        "application_restore",
        source_archive_sha256=archive_sha,
    )
    focused_static = _write_bound_evidence(
        tmp_path,
        "focused_static",
        source_archive_sha256=archive_sha,
    )
    matrix = tmp_path / "pre-freeze-completion-matrix.json"
    matrix.write_text(
        json.dumps(
            {
                "schema": "costflow.pre_freeze_completion_matrix.v1",
                "release_version": "2.2.2",
                "binding": {
                    "commit": "f" * 40,
                    "tree": "e" * 40,
                    "source_archive_sha256": archive_sha,
                },
                "completion_definition": {name: True for name in COMPLETION_DEFINITION_CHECKS},
                "future_gate_schedule": future_gate_schedule
                or [
                    {
                        "name": name,
                        "state": "passed" if name == "staging" else "scheduled",
                        "max_runs": 1,
                    }
                    for name in FUTURE_GATE_SCHEDULE
                ],
                "nonduplication": {
                    "intermediate_full_gates": 0,
                    "intermediate_package_builds": 0,
                    "intermediate_full_gui_acceptances": 0,
                    "pre_freeze_plan_checks": 1,
                    "terminal_plan_checks": 0,
                },
                "application_restore_evidence": {
                    "path": application_restore.name,
                    "sha256": hashlib.sha256(application_restore.read_bytes()).hexdigest(),
                },
                "focused_static_evidence": {
                    "path": focused_static.name,
                    "sha256": hashlib.sha256(focused_static.read_bytes()).hexdigest(),
                },
            }
        ),
        encoding="utf-8",
    )
    return matrix, archive, plan, attestation


def test_pre_freeze_plan_compliance_checks_matrix_and_exact_source_once(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    matrix, archive, plan, attestation = _write_pre_freeze_matrix(tmp_path)

    def git_run(args: list[str]) -> str:
        return {
            ("rev-parse", "HEAD"): "f" * 40,
            ("rev-parse", "HEAD^{tree}"): "e" * 40,
            ("status", "--porcelain"): "",
        }[tuple(args)]

    payload = module.build_pre_freeze_plan_compliance(
        matrix,
        source_archive_path=archive,
        source_commit="f" * 40,
        source_tree="e" * 40,
        plan_path=plan,
        attestation_path=attestation,
        git_run=git_run,
    )

    assert payload["ready"] is True
    assert payload["plan_compliance"]["checks_run"] == 1
    assert payload["plan_compliance"]["completion_definition_verified"] is True
    assert payload["plan_compliance"]["hard_gate_matrix_verified"] is True
    assert json.loads(matrix.read_text(encoding="utf-8"))["future_gate_schedule"][0] == {
        "name": "staging",
        "state": "passed",
        "max_runs": 1,
    }
    assert {item["label"] for item in payload["artifacts"]} == {
        "completion_matrix",
        "application_restore",
        "focused_static",
        "tracked_plan",
        "tracked_attestation",
        "source_archive",
    }


def test_pre_freeze_plan_compliance_rejects_incomplete_hard_gate_matrix(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    future = [
        {
            "name": name,
            "state": "passed" if name == "staging" else "scheduled",
            "max_runs": 1,
        }
        for name in FUTURE_GATE_SCHEDULE
        if name != "final_full_gate"
    ]
    matrix, archive, plan, attestation = _write_pre_freeze_matrix(
        tmp_path,
        future_gate_schedule=future,
    )

    with pytest.raises(ValueError, match="future hard-gate schedule"):
        module.build_pre_freeze_plan_compliance(
            matrix,
            source_archive_path=archive,
            source_commit="f" * 40,
            source_tree="e" * 40,
            plan_path=plan,
            attestation_path=attestation,
            git_run=lambda args: {
                ("rev-parse", "HEAD"): "f" * 40,
                ("rev-parse", "HEAD^{tree}"): "e" * 40,
                ("status", "--porcelain"): "",
            }[tuple(args)],
        )


def test_pre_freeze_plan_compliance_rejects_intermediate_full_gui_acceptance(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    matrix, archive, plan, attestation = _write_pre_freeze_matrix(tmp_path)
    payload = json.loads(matrix.read_text(encoding="utf-8"))
    payload["nonduplication"]["intermediate_full_gui_acceptances"] = 1
    matrix.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="nonduplication contract"):
        module.build_pre_freeze_plan_compliance(
            matrix,
            source_archive_path=archive,
            source_commit="f" * 40,
            source_tree="e" * 40,
            plan_path=plan,
            attestation_path=attestation,
            git_run=lambda args: {
                ("rev-parse", "HEAD"): "f" * 40,
                ("rev-parse", "HEAD^{tree}"): "e" * 40,
                ("status", "--porcelain"): "",
            }[tuple(args)],
        )


def test_tracked_attestation_uses_external_terminal_identity_binding() -> None:
    module = _load_promotion_module()
    attestation_path = ROOT / "docs" / "plans" / "COSTFLOW_2_2_2_PLAN_ATTESTATION.md"
    plan_path = ROOT / "docs" / "plans" / "COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md"
    text = attestation_path.read_text(encoding="utf-8")
    match = re.search(r"^- Plan SHA-256: `([0-9A-F]{64})`$", text, re.MULTILINE)

    assert match is not None
    assert match.group(1) == module.canonical_text_sha256(plan_path).upper()
    assert "Final commit: `unbound`" not in text
    assert "annotated `v2.2.2` tag" in text
    assert "immutable promotion manifest" in text
    assert "does not attempt to contain the SHA-1" in text
    assert "all resolve to the same final commit" in text


def test_tracked_plan_logical_hash_normalizes_only_line_endings(tmp_path: Path) -> None:
    module = _load_promotion_module()
    lf = tmp_path / "plan-lf.md"
    crlf = tmp_path / "plan-crlf.md"
    changed = tmp_path / "plan-changed.md"
    lf.write_bytes(b"# Plan\n\nBinding outcome.\n")
    crlf.write_bytes(b"# Plan\r\n\r\nBinding outcome.\r\n")
    changed.write_bytes(b"# Plan\n\nBinding outcome changed.\n")

    assert module.canonical_text_sha256(lf) == module.canonical_text_sha256(crlf)
    assert module.canonical_text_sha256(changed) != module.canonical_text_sha256(lf)


def test_prepared_manifest_rejects_placeholder_or_cross_commit_evidence(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    evidence["full_gate"].write_text(
        json.dumps(
            {
                "schema": "costflow.release_evidence.v1",
                "evidence_type": "full_gate",
                "release_version": "2.2.2",
                "binding": {
                    "commit": "f" * 40,
                    "tree": "e" * 40,
                    "source_archive_sha256": "a" * 64,
                },
                "terminal_status": "passed",
                "ready": True,
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="full_gate evidence has no bound artifacts"):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit="f" * 40,
            source_tree="e" * 40,
            source_archive_sha256="a" * 64,
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )

    evidence["full_gate"] = _write_bound_evidence(tmp_path, "full_gate", source_commit="c" * 40)
    with pytest.raises(ValueError, match="full_gate evidence commit"):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit="f" * 40,
            source_tree="e" * 40,
            source_archive_sha256="a" * 64,
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )


def test_prepared_manifest_rejects_unlinked_or_incomplete_public_8443_cutover(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    payload = json.loads(evidence["public_ingress_cutover"].read_text(encoding="utf-8"))
    payload["public_ingress_cutover"]["production_smoke_sha256"] = "0" * 64
    evidence["public_ingress_cutover"].write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="production_smoke SHA-256"):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit="f" * 40,
            source_tree="e" * 40,
            source_archive_sha256="a" * 64,
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )

    evidence["public_ingress_cutover"] = _write_bound_evidence(tmp_path, "public_ingress_cutover")
    payload = json.loads(evidence["public_ingress_cutover"].read_text(encoding="utf-8"))
    payload["artifacts"] = [
        item for item in payload["artifacts"] if item["label"] != "rollback_plan"
    ]
    evidence["public_ingress_cutover"].write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="artifact labels"):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit="f" * 40,
            source_tree="e" * 40,
            source_archive_sha256="a" * 64,
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )


def test_prepared_manifest_does_not_reintroduce_retired_access_audit_gate(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    manifest = module.build_promotion_manifest(
        release_dir,
        version="2.2.2",
        source_commit="f" * 40,
        source_tree="e" * 40,
        source_archive_sha256="a" * 64,
        signer_thumbprint="B" * 40,
        evidence_paths=evidence,
    )

    gate = manifest["evidence"]["public_ingress_cutover"]["public_ingress_cutover"]
    assert not any("audit" in field for field in gate)
    labels = {item["label"] for item in manifest["evidence"]["public_ingress_cutover"]["artifacts"]}
    assert "access_audit" not in labels
    assert "access_records" not in labels


def test_prepared_manifest_rejects_production_smoke_without_full_domain_entries(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    payload = json.loads(evidence["production_smoke"].read_text(encoding="utf-8"))
    payload.pop("full_entry_smoke")
    evidence["production_smoke"].write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="api.costflowx.com entry"):
        module.build_promotion_manifest(
            release_dir,
            version="2.2.2",
            source_commit="f" * 40,
            source_tree="e" * 40,
            source_archive_sha256="a" * 64,
            signer_thumbprint="B" * 40,
            evidence_paths=evidence,
        )


def test_prepared_promotion_uploads_and_verifies_feed_last(tmp_path: Path) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    prepared = module.build_promotion_manifest(
        release_dir,
        version="2.2.2",
        source_commit="f" * 40,
        source_tree="e" * 40,
        source_archive_sha256="a" * 64,
        signer_thumbprint="B" * 40,
        evidence_paths=_prepared_evidence(tmp_path),
    )
    events: list[tuple[str, str]] = []

    module.promote(
        prepared,
        upload=lambda _path, key: events.append(("upload", key)),
        verify=lambda key, _size, _sha: events.append(("verify", key)),
        prefix="costflow/velopack",
    )

    assert events[-2:] == [
        ("upload", "costflow/velopack/releases.win.json"),
        ("verify", "costflow/velopack/releases.win.json"),
    ]
    assert all(
        events[index][0] == "upload" and events[index + 1][0] == "verify"
        for index in range(0, len(events), 2)
    )


def test_terminal_manifest_is_new_file_bound_to_prepared_tag_main_and_post_smoke(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    prepared_payload = module.build_promotion_manifest(
        release_dir,
        version="2.2.2",
        source_commit="f" * 40,
        source_tree="e" * 40,
        source_archive_sha256="a" * 64,
        signer_thumbprint="B" * 40,
        evidence_paths=_prepared_evidence(tmp_path),
    )
    prepared_path = tmp_path / "promotion-prepared-2.2.2.json"
    prepared_path.write_text(json.dumps(prepared_payload), encoding="utf-8")
    prepared_before = prepared_path.read_bytes()
    post_smoke = _write_bound_evidence(tmp_path, "post_promote_smoke")
    github_release = _write_bound_evidence(tmp_path, "github_release")
    required_hashes = [
        prepared_payload["source"]["commit"],
        prepared_payload["source"]["tree"],
        prepared_payload["source"]["archive_sha256"],
        hashlib.sha256(prepared_before).hexdigest(),
        hashlib.sha256(post_smoke.read_bytes()).hexdigest(),
        *(item["sha256"] for item in prepared_payload["assets"]),
        *(item["sha256"] for item in prepared_payload["evidence"].values()),
        *(
            artifact["sha256"]
            for item in prepared_payload["evidence"].values()
            for artifact in item["artifacts"]
        ),
        *(artifact["sha256"] for artifact in json.loads(post_smoke.read_text())["artifacts"]),
    ]
    tag_message = "CostFlow 2.2.2\n" + "\n".join(required_hashes)

    def git_run(args: list[str]) -> str:
        responses = {
            ("cat-file", "-t", "refs/tags/v2.2.2"): "tag",
            ("rev-list", "-n", "1", "v2.2.2"): "f" * 40,
            ("for-each-ref", "--format=%(contents)", "refs/tags/v2.2.2"): tag_message,
            ("rev-parse", "main"): "f" * 40,
        }
        return responses[tuple(args)]

    terminal = module.build_terminal_manifest(
        prepared_path,
        post_promote_evidence_path=post_smoke,
        github_release_evidence_path=github_release,
        tag="v2.2.2",
        main_ref="main",
        git_run=git_run,
    )

    assert prepared_path.read_bytes() == prepared_before
    assert terminal["ready"] is True
    assert terminal["manifest_type"] == "terminal"
    assert terminal["feed_published_last"] is True
    assert terminal["prepared_manifest"]["sha256"] == hashlib.sha256(prepared_before).hexdigest()
    assert terminal["source"] == prepared_payload["source"]
    assert terminal["annotated_tag"]["target_commit"] == "f" * 40
    assert terminal["version_identity"] == prepared_payload["version_identity"]
    assert (
        terminal["github_release_evidence"]["sha256"]
        == hashlib.sha256(github_release.read_bytes()).hexdigest()
    )
    assert terminal["github_release"] == {
        "repository": "justintanghx/CostFlow",
        "release_version": "2.2.2",
        "tag_name": "v2.2.2",
        "target_commit": "f" * 40,
        "draft": False,
        "prerelease": False,
        "published": True,
        "url": "https://github.com/justintanghx/CostFlow/releases/tag/v2.2.2",
    }


def test_terminal_manifest_rejects_lightweight_tag_or_unbound_tag_message(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    prepared_payload = module.build_promotion_manifest(
        release_dir,
        version="2.2.2",
        source_commit="f" * 40,
        source_tree="e" * 40,
        source_archive_sha256="a" * 64,
        signer_thumbprint="B" * 40,
        evidence_paths=_prepared_evidence(tmp_path),
    )
    prepared_path = tmp_path / "prepared.json"
    prepared_path.write_text(json.dumps(prepared_payload), encoding="utf-8")
    post_smoke = _write_bound_evidence(tmp_path, "post_promote_smoke")
    github_release = _write_bound_evidence(tmp_path, "github_release")

    def lightweight(args: list[str]) -> str:
        if args[:2] == ["cat-file", "-t"]:
            return "commit"
        raise AssertionError(args)

    with pytest.raises(ValueError, match="annotated tag"):
        module.build_terminal_manifest(
            prepared_path,
            post_promote_evidence_path=post_smoke,
            github_release_evidence_path=github_release,
            git_run=lightweight,
        )

    def unbound(args: list[str]) -> str:
        responses = {
            ("cat-file", "-t", "refs/tags/v2.2.2"): "tag",
            ("rev-list", "-n", "1", "v2.2.2"): "f" * 40,
            ("for-each-ref", "--format=%(contents)", "refs/tags/v2.2.2"): "no hashes",
            ("rev-parse", "main"): "f" * 40,
        }
        return responses[tuple(args)]

    with pytest.raises(ValueError, match="tag message does not bind"):
        module.build_terminal_manifest(
            prepared_path,
            post_promote_evidence_path=post_smoke,
            github_release_evidence_path=github_release,
            git_run=unbound,
        )


def test_terminal_manifest_rejects_github_release_version_or_commit_drift(
    tmp_path: Path,
) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    prepared_payload = module.build_promotion_manifest(
        release_dir,
        version="2.2.2",
        source_commit="f" * 40,
        source_tree="e" * 40,
        source_archive_sha256="a" * 64,
        signer_thumbprint="B" * 40,
        evidence_paths=_prepared_evidence(tmp_path),
    )
    prepared_path = tmp_path / "prepared.json"
    prepared_path.write_text(json.dumps(prepared_payload), encoding="utf-8")
    post_smoke = _write_bound_evidence(tmp_path, "post_promote_smoke")
    github_release = _write_bound_evidence(tmp_path, "github_release")
    payload = json.loads(github_release.read_text(encoding="utf-8"))
    payload["github_release"]["release_version"] = "2.2.1"
    github_release.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="GitHub Release version"):
        module.build_terminal_manifest(
            prepared_path,
            post_promote_evidence_path=post_smoke,
            github_release_evidence_path=github_release,
            git_run=lambda args: pytest.fail(f"git must not run: {args}"),
        )


def test_prepared_cli_refuses_to_overwrite_immutable_manifest(tmp_path: Path) -> None:
    module = _load_promotion_module()
    release_dir = tmp_path / "release"
    _write_release_assets(release_dir)
    evidence = _prepared_evidence(tmp_path)
    out = tmp_path / "prepared.json"
    argv = [
        "prepared",
        "--release-dir",
        str(release_dir),
        "--version",
        "2.2.2",
        "--source-commit",
        "f" * 40,
        "--source-tree",
        "e" * 40,
        "--source-archive-sha256",
        "a" * 64,
        "--signer-thumbprint",
        "B" * 40,
    ]
    for evidence_type, path in evidence.items():
        argv.extend([f"--{evidence_type.replace('_', '-')}-evidence", str(path)])
    argv.extend(["--json-out", str(out)])

    assert module.main(argv) == 0
    original = out.read_bytes()
    with pytest.raises(FileExistsError):
        module.main(argv)
    assert out.read_bytes() == original
