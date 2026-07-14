from __future__ import annotations

import hashlib
import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PREPARED_EVIDENCE_TYPES = (
    "full_gate",
    "staging",
    "signed_gui",
    "deployed_source",
    "production_smoke",
)


def _load_promotion_module():
    path = ROOT / "scripts" / "release_promotion_manifest.py"
    spec = importlib.util.spec_from_file_location("release_promotion_manifest", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_release_assets(release_dir: Path) -> None:
    release_dir.mkdir()
    for name, payload in {
        "CostFlow-2.2.2-full.nupkg": b"package",
        "CostFlow-win-Setup.exe": b"setup",
        "CostFlow-win-Portable.zip": b"portable",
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
    assert "--full-gate-evidence" in text
    assert "--production-smoke-evidence" in text
    assert "release_promotion_manifest.py terminal" in text
    assert "--post-promote-evidence" in text
    assert 'throw "releases.win.json' in text


def test_tracked_attestation_uses_external_terminal_identity_binding() -> None:
    attestation_path = ROOT / "docs" / "plans" / "COSTFLOW_2_2_2_PLAN_ATTESTATION.md"
    plan_path = ROOT / "docs" / "plans" / "COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md"
    text = attestation_path.read_text(encoding="utf-8")
    match = re.search(r"^- Plan SHA-256: `([0-9A-F]{64})`$", text, re.MULTILINE)

    assert match is not None
    assert match.group(1) == hashlib.sha256(plan_path.read_bytes()).hexdigest().upper()
    assert "Final commit: `unbound`" not in text
    assert "annotated `v2.2.2` tag" in text
    assert "immutable promotion manifest" in text
    assert "does not attempt to contain the SHA-1" in text
    assert "all resolve to the same final commit" in text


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

    evidence["full_gate"] = _write_bound_evidence(
        tmp_path, "full_gate", source_commit="c" * 40
    )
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
        tag="v2.2.2",
        main_ref="main",
        git_run=git_run,
    )

    assert prepared_path.read_bytes() == prepared_before
    assert terminal["ready"] is True
    assert terminal["manifest_type"] == "terminal"
    assert terminal["feed_published_last"] is True
    assert terminal["prepared_manifest"]["sha256"] == hashlib.sha256(
        prepared_before
    ).hexdigest()
    assert terminal["source"] == prepared_payload["source"]
    assert terminal["annotated_tag"]["target_commit"] == "f" * 40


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

    def lightweight(args: list[str]) -> str:
        if args[:2] == ["cat-file", "-t"]:
            return "commit"
        raise AssertionError(args)

    with pytest.raises(ValueError, match="annotated tag"):
        module.build_terminal_manifest(
            prepared_path,
            post_promote_evidence_path=post_smoke,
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
            git_run=unbound,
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
