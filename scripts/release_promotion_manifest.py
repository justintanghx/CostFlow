#!/usr/bin/env python3
"""Create and execute an immutable release promotion manifest.

The safe default is manifest generation only.  Remote mutation requires both
``promote`` and the explicit acknowledgement flag.  Versioned assets are
uploaded and verified first; ``releases.win.json`` is always the final upload.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

FEED_NAME = "releases.win.json"
RELEASE_EVIDENCE_SCHEMA = "costflow.release_evidence.v1"
PREPARED_EVIDENCE_TYPES = (
    "plan_compliance",
    "full_gate",
    "staging",
    "signed_gui",
    "deployed_source",
    "production_smoke",
    "public_ingress_cutover",
)
POST_PROMOTE_EVIDENCE_TYPE = "post_promote_smoke"
GITHUB_RELEASE_EVIDENCE_TYPE = "github_release"
PLAN_COMPLIANCE_SCHEMA = "costflow.plan_compliance.v1"
PRE_FREEZE_COMPLETION_SCHEMA = "costflow.pre_freeze_completion_matrix.v1"
SIGNED_BUILD_SCHEMA = "costflow.signed_build.v1"
PRODUCTION_FEED_URL = (
    "https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/"
    "costflow/velopack/releases.win.json"
)
GITHUB_REPOSITORY = "justintanghx/CostFlow"
GITHUB_RELEASE_URL = (
    "https://github.com/justintanghx/CostFlow/releases/tag/v2.2.2"
)
CHANGELOG_SECTIONS = (
    "Features",
    "Fixes",
    "Business semantics",
    "Schema / migration",
    "Known issues",
    "Compatibility / rollback",
)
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
ROOT = Path(__file__).resolve().parents[1]
TRACKED_PLAN_PATH = ROOT / "docs" / "plans" / "COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md"
TRACKED_ATTESTATION_PATH = (
    ROOT / "docs" / "plans" / "COSTFLOW_2_2_2_PLAN_ATTESTATION.md"
)
DOMAIN_HEALTH_URLS = {
    "supabase_auth": "https://api.costflowx.com/auth/v1/health",
    "business_api": "https://api.costflowx.com/business-api/health",
    "admin_api": "https://api.costflowx.com/admin-api/health",
    "ai_gateway": "https://api.costflowx.com/ai/health",
}
PUBLIC_INGRESS_ARTIFACT_LABELS = {
    "production_smoke",
    "before_snapshot",
    "after_snapshot",
    "post_close_probe",
    "rollback_plan",
    "rollback_validation",
}
PLAN_COMPLIANCE_ARTIFACT_LABELS = {
    "completion_matrix",
    "application_restore",
    "focused_static",
    "tracked_plan",
    "tracked_attestation",
    "source_archive",
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_text_sha256(path: Path) -> str:
    """Hash UTF-8 tracked text after BOM removal and newline normalization only."""

    text = Path(path).read_text(encoding="utf-8-sig")
    canonical = text.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _artifact_descriptor(path: Path) -> dict[str, Any]:
    resolved = Path(path).resolve()
    return {
        "path": str(resolved),
        "size": resolved.stat().st_size,
        "sha256": _sha256(resolved),
    }


def _require_hex(value: str, length: int, *, field: str) -> str:
    clean = str(value or "").strip().lower()
    if len(clean) != length or any(char not in "0123456789abcdef" for char in clean):
        raise ValueError(f"{field} must be {length} hexadecimal characters")
    return clean


def _asset_role(path: Path, *, version: str) -> str:
    name = path.name
    lower = name.lower()
    if name == FEED_NAME:
        return "feed"
    if name == "assets.win.json":
        return "assets_metadata"
    if name == "RELEASES":
        return "legacy_feed"
    if lower.endswith("-full.nupkg") and version in name:
        return "package_full"
    if lower.endswith("-delta.nupkg") and version in name:
        return "package_delta"
    if lower == f"costflow-full-setup-{version}.exe".lower():
        return "full_setup"
    if lower.endswith("-setup.exe"):
        return "setup"
    if lower.endswith("-portable.zip"):
        return "portable"
    return ""


def _database_migration_identity() -> dict[str, str]:
    migrations = sorted((ROOT / "business_api" / "sql").glob("[0-9][0-9][0-9]_*.sql"))
    if not migrations:
        raise ValueError("no numbered Business API database migration exists")
    latest = migrations[-1]
    version, separator, _ = latest.name.partition("_")
    if not separator or not re.fullmatch(r"[0-9]{3}", version):
        raise ValueError(f"invalid Business API migration filename: {latest.name}")
    return {"version": version, "filename": latest.name}


def repository_version_identity(version: str) -> dict[str, Any]:
    """Verify the tracked sources all derive the formal release version."""

    clean_version = str(version or "").strip()
    init_text = (ROOT / "costflow" / "__init__.py").read_text(encoding="utf-8-sig")
    match = re.search(r'^__version__\s*=\s*"([^"]+)"\s*$', init_text, re.MULTILINE)
    code_version = match.group(1) if match else ""
    if code_version != clean_version:
        raise ValueError(
            f"tracked code version does not match release: {code_version!r} != {clean_version!r}"
        )

    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8-sig")
    heading = f"## {clean_version}"
    if len(re.findall(rf"^{re.escape(heading)}\s*$", changelog, re.MULTILINE)) != 1:
        raise ValueError("CHANGELOG must contain exactly one formal 2.2.2 entry")
    release_entry = changelog.split(heading, 1)[1].split("\n## ", 1)[0]
    missing_sections = [
        section for section in CHANGELOG_SECTIONS if f"### {section}" not in release_entry
    ]
    if missing_sections:
        raise ValueError(f"CHANGELOG release entry is incomplete: {missing_sections}")

    main_window = (ROOT / "costflow" / "app" / "main_window.py").read_text(
        encoding="utf-8-sig"
    )
    about_uses_code_version = (
        "from costflow import __version__ as _semver" in main_window
        and 'version_label = f"V{int(SCHEMA_VERSION)} · {_semver}"' in main_window
    )
    if not about_uses_code_version:
        raise ValueError("About does not derive its software version from costflow.__version__")

    release_script = (ROOT / "scripts" / "release.ps1").read_text(encoding="utf-8-sig")
    release_script_immutable = (
        "WriteAllText" not in release_script
        and "__version__ =" not in release_script
        and "$bakedVersion -ne $Version" in release_script
    )
    if not release_script_immutable:
        raise ValueError("release.ps1 may mutate or ignore the committed version")
    return {
        "version": clean_version,
        "code_version": code_version,
        "about_uses_code_version": True,
        "release_script_immutable_version": True,
        "changelog_sections": list(CHANGELOG_SECTIONS),
    }


def _portable_exe_sha256(path: Path) -> str:
    try:
        with zipfile.ZipFile(path) as archive:
            payload = archive.read("current/CostFlow.exe")
    except (OSError, KeyError, zipfile.BadZipFile) as exc:
        raise ValueError(f"portable executable is unreadable: {exc}") from exc
    return hashlib.sha256(payload).hexdigest()


def _expected_github_release(*, version: str, source_commit: str) -> dict[str, Any]:
    return {
        "repository": GITHUB_REPOSITORY,
        "release_version": version,
        "tag_name": f"v{version}",
        "target_commit": source_commit,
        "draft": False,
        "prerelease": False,
        "expected_url": GITHUB_RELEASE_URL,
    }


def _build_version_identity(
    *,
    version: str,
    source_commit: str,
    signer_thumbprint: str,
    assets: list[dict[str, Any]],
) -> dict[str, Any]:
    by_role = {str(item["role"]): item for item in assets}
    required = ("portable", "setup", "package_full", "feed")
    missing = [role for role in required if role not in by_role]
    if missing:
        raise ValueError(f"version identity assets are missing: {missing}")
    portable = Path(str(by_role["portable"]["path"]))
    return {
        "version": version,
        "repository": repository_version_identity(version),
        "database_migration": _database_migration_identity(),
        "artifact_sha256": {
            "portable_exe": _portable_exe_sha256(portable),
            "setup": str(by_role["setup"]["sha256"]),
            "full_nupkg": str(by_role["package_full"]["sha256"]),
            "feed": str(by_role["feed"]["sha256"]),
        },
        "signer_thumbprint": signer_thumbprint,
        "github_release": _expected_github_release(
            version=version,
            source_commit=source_commit,
        ),
    }


def build_signed_build_manifest(
    release_dir: Path,
    *,
    version: str,
    source_commit: str,
    source_tree: str,
    source_archive_sha256: str,
    signer_thumbprint: str,
) -> dict[str, Any]:
    """Bind the exact signed 2.2.2 bytes consumed by Sandbox acceptance."""

    root = release_dir.resolve()
    if not root.is_dir():
        raise ValueError(f"release directory does not exist: {root}")
    clean_version = str(version or "").strip()
    if clean_version != "2.2.2":
        raise ValueError("signed build version must equal 2.2.2")
    source = {
        "commit": _require_hex(source_commit, 40, field="source_commit"),
        "tree": _require_hex(source_tree, 40, field="source_tree"),
        "source_archive_sha256": _require_hex(
            source_archive_sha256,
            64,
            field="source_archive_sha256",
        ),
    }
    signer = _require_hex(signer_thumbprint, 40, field="signer_thumbprint").upper()
    setup = root / "CostFlow-win-Setup.exe"
    portable = root / "CostFlow-win-Portable.zip"
    package = root / f"CostFlow-{clean_version}-full.nupkg"
    feed = root / FEED_NAME
    for label, path in {
        "setup": setup,
        "portable_zip": portable,
        "full_nupkg": package,
        "feed": feed,
    }.items():
        if not path.is_file():
            raise ValueError(f"signed build {label} artifact is missing: {path}")

    try:
        with zipfile.ZipFile(portable) as archive:
            portable_exe = archive.read("current/CostFlow.exe")
    except (OSError, KeyError, zipfile.BadZipFile) as exc:
        raise ValueError(f"signed build portable executable is unreadable: {exc}") from exc
    try:
        feed_payload = json.loads(feed.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"signed build feed is unreadable: {exc}") from exc
    feed_assets = feed_payload.get("Assets") if isinstance(feed_payload, dict) else None
    if not isinstance(feed_assets, list) or not feed_assets or any(
        not isinstance(item, dict) or str(item.get("Version") or "") != clean_version
        for item in feed_assets
    ):
        raise ValueError("signed build feed assets must all equal version 2.2.2")

    return {
        "schema": SIGNED_BUILD_SCHEMA,
        "release_version": clean_version,
        "binding": source,
        "signer_thumbprint": signer,
        "production_feed_url": PRODUCTION_FEED_URL,
        "artifacts": [
            {"label": "setup", "path": setup.name, "sha256": _sha256(setup)},
            {
                "label": "portable_zip",
                "path": portable.name,
                "sha256": _sha256(portable),
            },
            {
                "label": "portable_exe",
                "path": f"{portable.name}::current/CostFlow.exe",
                "sha256": hashlib.sha256(portable_exe).hexdigest(),
            },
            {
                "label": "full_nupkg",
                "path": package.name,
                "sha256": _sha256(package),
            },
            {"label": "feed", "path": feed.name, "sha256": _sha256(feed)},
        ],
    }


def _metadata_issues(root: Path, *, version: str, asset_names: set[str]) -> list[str]:
    issues: list[str] = []
    referenced: set[str] = set()
    try:
        assets_payload = json.loads((root / "assets.win.json").read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        issues.append(f"invalid assets.win.json: {exc}")
    else:
        if not isinstance(assets_payload, list):
            issues.append("invalid assets.win.json: root must be an array")
        else:
            for item in assets_payload:
                if not isinstance(item, dict) or not str(item.get("RelativeFileName") or ""):
                    issues.append("invalid assets.win.json: asset entry missing RelativeFileName")
                    continue
                referenced.add(str(item["RelativeFileName"]))

    try:
        feed_payload = json.loads((root / FEED_NAME).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        issues.append(f"invalid {FEED_NAME}: {exc}")
    else:
        feed_assets = feed_payload.get("Assets") if isinstance(feed_payload, dict) else None
        if not isinstance(feed_assets, list) or not feed_assets:
            issues.append(f"invalid {FEED_NAME}: Assets must be a non-empty array")
        else:
            for item in feed_assets:
                if not isinstance(item, dict) or not str(item.get("FileName") or ""):
                    issues.append(f"invalid {FEED_NAME}: asset entry missing FileName")
                    continue
                if str(item.get("Version") or "") != version:
                    issues.append(
                        f"feed asset version mismatch: {item.get('Version')!r} != {version!r}"
                    )
                referenced.add(str(item["FileName"]))

    for name in sorted(referenced - asset_names):
        issues.append(f"metadata references missing release asset: {name}")
    return issues


def _load_json_object(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"evidence is not readable JSON: {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"evidence root must be an object: {path}")
    return payload


def _validate_full_entry_smoke(payload: dict[str, Any]) -> None:
    raw = payload.get("full_entry_smoke")
    smoke = raw if isinstance(raw, dict) else {}
    if smoke.get("urls") != DOMAIN_HEALTH_URLS:
        raise ValueError("production_smoke does not cover every api.costflowx.com entry")
    if smoke.get("system_public_ca") is not True:
        raise ValueError("production_smoke did not use the system public CA store")
    if smoke.get("hostname_verified") is not True:
        raise ValueError("production_smoke did not verify the api.costflowx.com hostname")
    observed_at = str(smoke.get("observed_at") or "").strip()
    if observed_at.endswith("Z"):
        observed_at = f"{observed_at[:-1]}+00:00"
    try:
        observed = datetime.fromisoformat(observed_at)
    except ValueError as exc:
        raise ValueError("production_smoke full-entry observed_at is invalid") from exc
    if observed.tzinfo is None:
        raise ValueError("production_smoke full-entry observed_at has no timezone")
    results = smoke.get("results")
    results = results if isinstance(results, dict) else {}
    if set(results) != set(DOMAIN_HEALTH_URLS):
        raise ValueError("production_smoke results do not exactly cover every public entry")
    for name, url in DOMAIN_HEALTH_URLS.items():
        result = results.get(name)
        result = result if isinstance(result, dict) else {}
        if (
            result.get("url") != url
            or result.get("status_code") != 200
            or result.get("passed") is not True
        ):
            raise ValueError(f"production_smoke public entry is not healthy: {name}")


def _validated_plan_compliance_gate(
    payload: dict[str, Any], *, artifact_labels: set[str]
) -> dict[str, Any]:
    raw = payload.get("plan_compliance")
    gate = raw if isinstance(raw, dict) else {}
    if gate.get("schema") != PLAN_COMPLIANCE_SCHEMA:
        raise ValueError("plan_compliance gate schema is invalid")
    if artifact_labels != PLAN_COMPLIANCE_ARTIFACT_LABELS:
        raise ValueError("plan_compliance artifact labels do not bind the exact pre-freeze proof")
    if gate.get("phase") != "pre_freeze" or gate.get("checks_run") != 1:
        raise ValueError("plan_compliance must be the one pre-freeze check")
    for field in (
        "source_binding_verified",
        "completion_definition_verified",
        "hard_gate_matrix_verified",
    ):
        if gate.get(field) is not True:
            raise ValueError(f"plan_compliance {field} is not true")
    if gate.get("completion_definition_checks") != list(COMPLETION_DEFINITION_CHECKS):
        raise ValueError("plan_compliance completion-definition checks are not exact")
    if gate.get("future_gate_schedule") != list(FUTURE_GATE_SCHEDULE):
        raise ValueError("plan_compliance future-gate schedule is not exact")
    if gate.get("nonduplication_verified") is not True:
        raise ValueError("plan_compliance nonduplication contract is not verified")
    return {
        "schema": PLAN_COMPLIANCE_SCHEMA,
        "phase": "pre_freeze",
        "checks_run": 1,
        "source_binding_verified": True,
        "completion_definition_verified": True,
        "hard_gate_matrix_verified": True,
        "completion_definition_checks": list(COMPLETION_DEFINITION_CHECKS),
        "future_gate_schedule": list(FUTURE_GATE_SCHEDULE),
        "nonduplication_verified": True,
    }


def _validated_public_ingress_gate(
    payload: dict[str, Any], *, artifact_labels: set[str]
) -> dict[str, Any]:
    raw = payload.get("public_ingress_cutover")
    gate = raw if isinstance(raw, dict) else {}
    if gate.get("schema") != "costflow.public_ingress_cutover.v1":
        raise ValueError("public_ingress_cutover gate schema is invalid")
    if artifact_labels != PUBLIC_INGRESS_ARTIFACT_LABELS:
        raise ValueError(
            "public_ingress_cutover artifact labels do not exactly bind the machine proof"
        )
    if payload.get("blocking_failures") != []:
        raise ValueError("public_ingress_cutover contains blocking failures")
    linked_smoke = _require_hex(
        gate.get("production_smoke_sha256"),
        64,
        field="public_ingress_cutover.production_smoke_sha256",
    )
    required_true = (
        "public_8443_open_before",
        "other_public_ingress_unchanged",
        "internal_container_network_unchanged",
        "new_domain_full_entry_healthy",
        "external_probe_distinct_machine",
        "reopen_plan_preserved",
    )
    for field in required_true:
        if gate.get(field) is not True:
            raise ValueError(f"public_ingress_cutover {field} is not true")
    if gate.get("public_8443_open_after") is not False:
        raise ValueError("public_ingress_cutover still exposes public 8443")
    if gate.get("legacy_public_endpoint_reachable") is not False:
        raise ValueError("public_ingress_cutover legacy public endpoint remains reachable")
    if gate.get("failure_reopen_required") is not False:
        raise ValueError("public_ingress_cutover cannot be prepared from a failed close attempt")
    if gate.get("failure_reopen_proven") is not False:
        raise ValueError("public_ingress_cutover success unexpectedly reports a failure reopen")
    if gate.get("legacy_2_2_1_transition_retained") is not False:
        raise ValueError("public_ingress_cutover retained a 2.2.1 public transition")
    public_rule_identities = gate.get("public_rule_identities")
    if (
        not isinstance(public_rule_identities, list)
        or not public_rule_identities
        or any(not isinstance(item, str) or not item.strip() for item in public_rule_identities)
        or public_rule_identities != sorted(set(public_rule_identities))
    ):
        raise ValueError("public_ingress_cutover public rule identities are invalid")
    original_public_rules_sha256 = _require_hex(
        gate.get("original_public_rules_sha256"),
        64,
        field="public_ingress_cutover.original_public_rules_sha256",
    )
    legacy_endpoint = gate.get("legacy_public_endpoint")
    legacy_endpoint = legacy_endpoint if isinstance(legacy_endpoint, dict) else {}
    if not str(legacy_endpoint.get("host") or "").strip() or legacy_endpoint.get("port") != 8443:
        raise ValueError("public_ingress_cutover legacy public endpoint is invalid")
    return {
        "schema": "costflow.public_ingress_cutover.v1",
        "production_smoke_sha256": linked_smoke,
        "public_rule_identities": public_rule_identities,
        "original_public_rules_sha256": original_public_rules_sha256,
        "legacy_public_endpoint": {
            "host": str(legacy_endpoint["host"]).strip(),
            "port": 8443,
        },
        **{field: True for field in required_true},
        "public_8443_open_after": False,
        "legacy_public_endpoint_reachable": False,
        "failure_reopen_required": False,
        "failure_reopen_proven": False,
        "legacy_2_2_1_transition_retained": False,
    }


def _validate_public_ingress_link(evidence: dict[str, Any]) -> None:
    smoke = evidence.get("production_smoke")
    smoke = smoke if isinstance(smoke, dict) else {}
    ingress = evidence.get("public_ingress_cutover")
    ingress = ingress if isinstance(ingress, dict) else {}
    gate = ingress.get("public_ingress_cutover")
    gate = gate if isinstance(gate, dict) else {}
    if gate.get("production_smoke_sha256") != smoke.get("sha256"):
        raise ValueError(
            "public_ingress_cutover production_smoke SHA-256 does not match prepared evidence"
        )


def _validated_signed_version_identity(payload: dict[str, Any]) -> dict[str, str]:
    raw = payload.get("version_identity")
    identity = raw if isinstance(raw, dict) else {}
    expected = {
        "about_version": "2.2.2",
        "installer_version": "2.2.2",
        "feed_version": "2.2.2",
    }
    if identity != expected:
        raise ValueError("signed_gui version identity does not match release 2.2.2")
    return expected


def _validated_github_release(
    payload: dict[str, Any], *, source_commit: str, artifact_labels: set[str]
) -> dict[str, Any]:
    if artifact_labels != {"github_release_api_result"}:
        raise ValueError("GitHub Release evidence must bind one API result artifact")
    raw = payload.get("github_release")
    release = raw if isinstance(raw, dict) else {}
    expected = {
        "repository": GITHUB_REPOSITORY,
        "release_version": "2.2.2",
        "tag_name": "v2.2.2",
        "target_commit": source_commit,
        "draft": False,
        "prerelease": False,
        "published": True,
        "url": GITHUB_RELEASE_URL,
    }
    field_messages = {
        "repository": "GitHub Release repository",
        "release_version": "GitHub Release version",
        "tag_name": "GitHub Release tag",
        "target_commit": "GitHub Release target commit",
        "draft": "GitHub Release draft state",
        "prerelease": "GitHub Release prerelease state",
        "published": "GitHub Release published state",
        "url": "GitHub Release URL",
    }
    for field, value in expected.items():
        if release.get(field) != value:
            raise ValueError(f"{field_messages[field]} does not match release identity")
    return expected


def _load_bound_evidence(
    path: Path,
    *,
    evidence_type: str,
    source: dict[str, str],
    signer_thumbprint: str = "",
) -> dict[str, Any]:
    resolved = Path(path).resolve()
    if not resolved.is_file():
        raise ValueError(f"{evidence_type} evidence file is missing: {resolved}")
    payload = _load_json_object(resolved)
    if payload.get("schema") != RELEASE_EVIDENCE_SCHEMA:
        raise ValueError(
            f"{evidence_type} evidence schema must equal {RELEASE_EVIDENCE_SCHEMA}"
        )
    if payload.get("evidence_type") != evidence_type:
        raise ValueError(f"{evidence_type} evidence type does not match")
    if payload.get("release_version") != "2.2.2":
        raise ValueError(f"{evidence_type} evidence release_version must equal 2.2.2")
    if payload.get("terminal_status") != "passed" or payload.get("ready") is not True:
        raise ValueError(f"{evidence_type} evidence is not terminal passed")
    binding = payload.get("binding")
    binding = binding if isinstance(binding, dict) else {}
    source_fields = {
        "commit": "commit",
        "tree": "tree",
        "source_archive_sha256": "archive_sha256",
    }
    for field, source_field in source_fields.items():
        actual = str(binding.get(field) or "").strip().lower()
        if actual != source[source_field]:
            raise ValueError(f"{evidence_type} evidence {field} does not match source")
    if signer_thumbprint:
        actual_signer = str(payload.get("signer_thumbprint") or "").strip().upper()
        if actual_signer != signer_thumbprint:
            raise ValueError(f"{evidence_type} evidence signer does not match signed build")
    raw_artifacts = payload.get("artifacts")
    if not isinstance(raw_artifacts, list) or not raw_artifacts:
        raise ValueError(f"{evidence_type} evidence has no bound artifacts")
    artifacts: list[dict[str, Any]] = []
    for index, raw_artifact in enumerate(raw_artifacts):
        if not isinstance(raw_artifact, dict):
            raise ValueError(f"{evidence_type} artifact[{index}] is not an object")
        label = str(raw_artifact.get("label") or "").strip()
        raw_path = Path(str(raw_artifact.get("path") or ""))
        artifact_path = raw_path if raw_path.is_absolute() else resolved.parent / raw_path
        artifact_path = artifact_path.resolve()
        expected_sha256 = _require_hex(
            raw_artifact.get("sha256"),
            64,
            field=f"{evidence_type}.artifacts[{index}].sha256",
        )
        if not label:
            raise ValueError(f"{evidence_type} artifact[{index}] label is missing")
        if not artifact_path.is_file():
            raise ValueError(
                f"{evidence_type} artifact[{index}] file is missing: {artifact_path}"
            )
        actual_sha256 = _sha256(artifact_path)
        if actual_sha256 != expected_sha256:
            raise ValueError(f"{evidence_type} artifact[{index}] SHA-256 mismatch")
        artifacts.append(
            {
                "label": label,
                "path": str(artifact_path),
                "size": artifact_path.stat().st_size,
                "sha256": actual_sha256,
            }
        )
    extras: dict[str, Any] = {}
    if evidence_type == "plan_compliance":
        extras["plan_compliance"] = _validated_plan_compliance_gate(
            payload,
            artifact_labels={str(item["label"]) for item in artifacts},
        )
    elif evidence_type == "production_smoke":
        _validate_full_entry_smoke(payload)
        extras["full_entry_smoke_verified"] = True
    elif evidence_type == "public_ingress_cutover":
        extras["public_ingress_cutover"] = _validated_public_ingress_gate(
            payload,
            artifact_labels={str(item["label"]) for item in artifacts},
        )
    elif evidence_type == "signed_gui":
        extras["version_identity"] = _validated_signed_version_identity(payload)
    elif evidence_type == "deployed_source":
        if payload.get("production_version") != "2.2.2":
            raise ValueError("production deployment version does not match release 2.2.2")
        extras["production_version"] = "2.2.2"
    elif evidence_type == GITHUB_RELEASE_EVIDENCE_TYPE:
        extras["github_release"] = _validated_github_release(
            payload,
            source_commit=source["commit"],
            artifact_labels={str(item["label"]) for item in artifacts},
        )
    return {
        "path": str(resolved),
        "size": resolved.stat().st_size,
        "sha256": _sha256(resolved),
        "schema": RELEASE_EVIDENCE_SCHEMA,
        "evidence_type": evidence_type,
        "terminal_status": "passed",
        "source": dict(source),
        "artifacts": artifacts,
        **extras,
        **({"signer_thumbprint": signer_thumbprint} if signer_thumbprint else {}),
    }


def build_promotion_manifest(
    release_dir: Path,
    *,
    version: str,
    source_commit: str,
    source_tree: str,
    source_archive_sha256: str,
    signer_thumbprint: str,
    evidence_paths: dict[str, Path],
) -> dict[str, Any]:
    root = release_dir.resolve()
    if not root.is_dir():
        raise ValueError(f"release directory does not exist: {root}")
    clean_version = str(version or "").strip()
    if clean_version != "2.2.2":
        raise ValueError("prepared promotion version must equal 2.2.2")
    source = {
        "commit": _require_hex(source_commit, 40, field="source_commit"),
        "tree": _require_hex(source_tree, 40, field="source_tree"),
        "archive_sha256": _require_hex(source_archive_sha256, 64, field="source_archive_sha256"),
    }
    signer = _require_hex(signer_thumbprint, 40, field="signer_thumbprint").upper()
    if set(evidence_paths) != set(PREPARED_EVIDENCE_TYPES):
        missing_evidence = sorted(set(PREPARED_EVIDENCE_TYPES) - set(evidence_paths))
        extra_evidence = sorted(set(evidence_paths) - set(PREPARED_EVIDENCE_TYPES))
        raise ValueError(
            "prepared evidence matrix mismatch: "
            f"missing={missing_evidence}, extra={extra_evidence}"
        )
    evidence = {
        evidence_type: _load_bound_evidence(
            evidence_paths[evidence_type],
            evidence_type=evidence_type,
            source=source,
            signer_thumbprint=signer if evidence_type == "signed_gui" else "",
        )
        for evidence_type in PREPARED_EVIDENCE_TYPES
    }
    _validate_public_ingress_link(evidence)

    assets: list[dict[str, Any]] = []
    seen_roles: set[str] = set()
    for path in sorted(root.iterdir(), key=lambda item: item.name.lower()):
        if not path.is_file():
            continue
        role = _asset_role(path, version=clean_version)
        if not role:
            continue
        if role in seen_roles:
            raise ValueError(f"release directory contains duplicate {role} assets")
        seen_roles.add(role)
        assets.append(
            {
                "name": path.name,
                "path": str(path),
                "role": role,
                "size": path.stat().st_size,
                "sha256": _sha256(path),
            }
        )

    required_roles = {
        "assets_metadata",
        "feed",
        "legacy_feed",
        "package_full",
        "portable",
        "setup",
    }
    missing = sorted(required_roles - seen_roles)
    issues = [f"missing release asset role: {role}" for role in missing]
    empty = [item["name"] for item in assets if int(item["size"]) <= 0]
    issues.extend(f"release asset is empty: {name}" for name in empty)
    if not missing:
        issues.extend(
            _metadata_issues(
                root,
                version=clean_version,
                asset_names={str(item["name"]) for item in assets},
            )
        )
    version_identity: dict[str, Any] = {}
    if not missing:
        try:
            version_identity = _build_version_identity(
                version=clean_version,
                source_commit=source["commit"],
                signer_thumbprint=signer,
                assets=assets,
            )
        except ValueError as exc:
            issues.append(str(exc))
    upload_order = [item["name"] for item in assets if item["role"] != "feed"] + (
        [FEED_NAME] if "feed" in seen_roles else []
    )
    ready = not issues and bool(upload_order) and upload_order[-1] == FEED_NAME
    return {
        "schema_version": 2,
        "manifest_type": "prepared",
        "generated_at": datetime.now(UTC).isoformat(),
        "ready": ready,
        "version": clean_version,
        "release_dir": str(root),
        "source": source,
        "signer_thumbprint": signer,
        "version_identity": version_identity,
        "evidence": evidence,
        "issues": issues,
        "assets": assets,
        "upload_order": upload_order,
        "feed_upload_planned_last": ready,
    }


def load_promotion_manifest(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != 2
        or payload.get("manifest_type") != "prepared"
    ):
        raise ValueError("unsupported promotion manifest schema")
    order = payload.get("upload_order")
    if not isinstance(order, list) or not order or order[-1] != FEED_NAME:
        raise ValueError("feed must be the final upload")
    if len(order) != len(set(str(item) for item in order)):
        raise ValueError("promotion upload_order contains duplicates")
    if payload.get("ready") is not True:
        raise ValueError("promotion manifest is not ready")
    if payload.get("version") != "2.2.2":
        raise ValueError("prepared promotion version must equal 2.2.2")
    if payload.get("feed_upload_planned_last") is not True:
        raise ValueError("prepared manifest does not bind a feed-last upload plan")
    source_raw = payload.get("source")
    source_raw = source_raw if isinstance(source_raw, dict) else {}
    source = {
        "commit": _require_hex(source_raw.get("commit"), 40, field="source.commit"),
        "tree": _require_hex(source_raw.get("tree"), 40, field="source.tree"),
        "archive_sha256": _require_hex(
            source_raw.get("archive_sha256"), 64, field="source.archive_sha256"
        ),
    }
    evidence_raw = payload.get("evidence")
    evidence_raw = evidence_raw if isinstance(evidence_raw, dict) else {}
    if set(evidence_raw) != set(PREPARED_EVIDENCE_TYPES):
        raise ValueError("prepared evidence matrix is incomplete")
    signer = _require_hex(
        payload.get("signer_thumbprint"), 40, field="signer_thumbprint"
    ).upper()
    for evidence_type in PREPARED_EVIDENCE_TYPES:
        declared = evidence_raw.get(evidence_type)
        if not isinstance(declared, dict):
            raise ValueError(f"{evidence_type} evidence descriptor is missing")
        actual = _load_bound_evidence(
            Path(str(declared.get("path") or "")),
            evidence_type=evidence_type,
            source=source,
            signer_thumbprint=signer if evidence_type == "signed_gui" else "",
        )
        if actual != declared:
            raise ValueError(f"{evidence_type} evidence changed after manifest creation")
    _validate_public_ingress_link(evidence_raw)
    by_name = {
        str(item.get("name")): item
        for item in payload.get("assets") or []
        if isinstance(item, dict)
    }
    if set(order) != set(by_name):
        raise ValueError("promotion upload_order does not match manifest assets")
    for name in order:
        item = by_name[name]
        asset_path = Path(str(item.get("path") or ""))
        if not asset_path.is_file():
            raise ValueError(f"promotion asset is missing: {asset_path}")
        if asset_path.stat().st_size != int(item.get("size") or -1):
            raise ValueError(f"promotion asset size changed: {name}")
        if _sha256(asset_path) != str(item.get("sha256") or "").lower():
            raise ValueError(f"promotion asset hash changed: {name}")
    expected_identity = _build_version_identity(
        version="2.2.2",
        source_commit=source["commit"],
        signer_thumbprint=signer,
        assets=list(by_name.values()),
    )
    if payload.get("version_identity") != expected_identity:
        raise ValueError("prepared version identity changed or is incomplete")
    return payload


def _git_output(args: list[str]) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if completed.returncode != 0:
        raise ValueError(f"git {' '.join(args)} failed with rc={completed.returncode}")
    return completed.stdout.strip()


def build_pre_freeze_plan_compliance(
    completion_matrix_path: Path,
    *,
    source_archive_path: Path,
    source_commit: str,
    source_tree: str,
    plan_path: Path = TRACKED_PLAN_PATH,
    attestation_path: Path = TRACKED_ATTESTATION_PATH,
    git_run: Callable[[list[str]], str] = _git_output,
) -> dict[str, Any]:
    """Run the single automated plan-compliance check before final-H freeze."""

    commit = _require_hex(source_commit, 40, field="source_commit")
    tree = _require_hex(source_tree, 40, field="source_tree")
    archive = Path(source_archive_path).resolve()
    matrix_path = Path(completion_matrix_path).resolve()
    tracked_plan = Path(plan_path).resolve()
    tracked_attestation = Path(attestation_path).resolve()
    for label, path in (
        ("source archive", archive),
        ("pre-freeze completion matrix", matrix_path),
        ("tracked plan", tracked_plan),
        ("tracked attestation", tracked_attestation),
    ):
        if not path.is_file():
            raise ValueError(f"{label} is missing: {path}")
    archive_sha256 = _sha256(archive)

    if git_run(["rev-parse", "HEAD"]).strip().lower() != commit:
        raise ValueError("pre-freeze source commit does not match repository HEAD")
    if git_run(["rev-parse", "HEAD^{tree}"]).strip().lower() != tree:
        raise ValueError("pre-freeze source tree does not match repository HEAD tree")
    if git_run(["status", "--porcelain"]).strip():
        raise ValueError("pre-freeze worktree must be clean")

    plan_sha256 = canonical_text_sha256(tracked_plan).upper()
    attestation_text = tracked_attestation.read_text(encoding="utf-8")
    attested = re.search(
        r"^- Plan SHA-256: `([0-9A-F]{64})`$", attestation_text, re.MULTILINE
    )
    if attested is None or attested.group(1) != plan_sha256:
        raise ValueError("tracked attestation does not bind the exact tracked plan SHA-256")

    matrix = _load_json_object(matrix_path)
    if matrix.get("schema") != PRE_FREEZE_COMPLETION_SCHEMA:
        raise ValueError("pre-freeze completion matrix schema is invalid")
    if matrix.get("release_version") != "2.2.2":
        raise ValueError("pre-freeze completion matrix release_version must equal 2.2.2")
    binding = matrix.get("binding")
    binding = binding if isinstance(binding, dict) else {}
    if binding.get("commit") != commit or binding.get("tree") != tree:
        raise ValueError("pre-freeze completion matrix source binding does not match")
    if binding.get("source_archive_sha256") != archive_sha256:
        raise ValueError("pre-freeze completion matrix source archive does not match")
    completion = matrix.get("completion_definition")
    completion = completion if isinstance(completion, dict) else {}
    if set(completion) != set(COMPLETION_DEFINITION_CHECKS) or any(
        completion.get(name) is not True for name in COMPLETION_DEFINITION_CHECKS
    ):
        raise ValueError("pre-freeze completion-definition matrix is incomplete or red")
    schedule = matrix.get("future_gate_schedule")
    expected_schedule = [
        {
            "name": name,
            "state": "passed" if name == "staging" else "scheduled",
            "max_runs": 1,
        }
        for name in FUTURE_GATE_SCHEDULE
    ]
    if schedule != expected_schedule:
        raise ValueError("pre-freeze future hard-gate schedule is missing or incorrect")
    if matrix.get("nonduplication") != {
        "intermediate_full_gates": 0,
        "intermediate_package_builds": 0,
        "intermediate_full_gui_acceptances": 0,
        "pre_freeze_plan_checks": 1,
        "terminal_plan_checks": 0,
    }:
        raise ValueError("pre-freeze nonduplication contract is missing or incorrect")

    source = {
        "commit": commit,
        "tree": tree,
        "archive_sha256": archive_sha256,
    }
    bound_evidence: dict[str, dict[str, Any]] = {}
    for evidence_type, descriptor_field in (
        ("application_restore", "application_restore_evidence"),
        ("focused_static", "focused_static_evidence"),
    ):
        descriptor = matrix.get(descriptor_field)
        descriptor = descriptor if isinstance(descriptor, dict) else {}
        raw_path = Path(str(descriptor.get("path") or ""))
        evidence_path = raw_path if raw_path.is_absolute() else matrix_path.parent / raw_path
        evidence_path = evidence_path.resolve()
        if descriptor.get("sha256") != (_sha256(evidence_path) if evidence_path.is_file() else ""):
            raise ValueError(f"pre-freeze {evidence_type} evidence SHA-256 mismatch")
        bound_evidence[evidence_type] = _load_bound_evidence(
            evidence_path,
            evidence_type=evidence_type,
            source=source,
        )
    return {
        "schema": RELEASE_EVIDENCE_SCHEMA,
        "evidence_type": "plan_compliance",
        "release_version": "2.2.2",
        "binding": {
            "commit": commit,
            "tree": tree,
            "source_archive_sha256": archive_sha256,
        },
        "terminal_status": "passed",
        "ready": True,
        "generated_at": datetime.now(UTC).isoformat(),
        "plan_compliance": {
            "schema": PLAN_COMPLIANCE_SCHEMA,
            "phase": "pre_freeze",
            "checks_run": 1,
            "source_binding_verified": True,
            "completion_definition_verified": True,
            "hard_gate_matrix_verified": True,
            "completion_definition_checks": list(COMPLETION_DEFINITION_CHECKS),
            "future_gate_schedule": list(FUTURE_GATE_SCHEDULE),
            "nonduplication_verified": True,
        },
        "artifacts": [
            {**_artifact_descriptor(matrix_path), "label": "completion_matrix"},
            {
                **_artifact_descriptor(Path(bound_evidence["application_restore"]["path"])),
                "label": "application_restore",
            },
            {
                **_artifact_descriptor(Path(bound_evidence["focused_static"]["path"])),
                "label": "focused_static",
            },
            {**_artifact_descriptor(tracked_plan), "label": "tracked_plan"},
            {**_artifact_descriptor(tracked_attestation), "label": "tracked_attestation"},
            {**_artifact_descriptor(archive), "label": "source_archive"},
        ],
    }


def build_terminal_manifest(
    prepared_manifest_path: Path,
    *,
    post_promote_evidence_path: Path,
    github_release_evidence_path: Path,
    tag: str = "v2.2.2",
    main_ref: str = "main",
    git_run: Callable[[list[str]], str] = _git_output,
) -> dict[str, Any]:
    prepared_path = Path(prepared_manifest_path).resolve()
    prepared = load_promotion_manifest(prepared_path)
    source = dict(prepared["source"])
    post_promote = _load_bound_evidence(
        post_promote_evidence_path,
        evidence_type=POST_PROMOTE_EVIDENCE_TYPE,
        source=source,
    )
    github_release = _load_bound_evidence(
        github_release_evidence_path,
        evidence_type=GITHUB_RELEASE_EVIDENCE_TYPE,
        source=source,
    )
    tag_name = str(tag or "").strip()
    if tag_name != f"v{prepared['version']}":
        raise ValueError("terminal tag must exactly match the prepared version")
    tag_ref = f"refs/tags/{tag_name}"
    if git_run(["cat-file", "-t", tag_ref]).strip() != "tag":
        raise ValueError(f"{tag_name} must be an annotated tag")
    tag_target = git_run(["rev-list", "-n", "1", tag_name]).strip().lower()
    if tag_target != source["commit"]:
        raise ValueError("annotated tag target does not match prepared source commit")
    main_target = git_run(["rev-parse", main_ref]).strip().lower()
    if main_target != source["commit"]:
        raise ValueError("main ref does not match prepared source commit")
    tag_message = git_run(
        ["for-each-ref", "--format=%(contents)", tag_ref]
    )
    prepared_sha256 = _sha256(prepared_path)
    required_tag_bindings = {
        source["commit"],
        source["tree"],
        source["archive_sha256"],
        prepared_sha256,
        post_promote["sha256"],
        *(str(item["sha256"]) for item in prepared["assets"]),
        *(str(item["sha256"]) for item in prepared["evidence"].values()),
        *(
            str(artifact["sha256"])
            for item in prepared["evidence"].values()
            for artifact in item["artifacts"]
        ),
        *(str(artifact["sha256"]) for artifact in post_promote["artifacts"]),
    }
    message_lower = tag_message.lower()
    missing_bindings = sorted(
        binding for binding in required_tag_bindings if binding.lower() not in message_lower
    )
    if missing_bindings:
        raise ValueError(
            "tag message does not bind every terminal identity hash: "
            f"{missing_bindings}"
        )
    return {
        "schema_version": 2,
        "manifest_type": "terminal",
        "generated_at": datetime.now(UTC).isoformat(),
        "ready": True,
        "version": prepared["version"],
        "source": source,
        "signer_thumbprint": prepared["signer_thumbprint"],
        "version_identity": prepared["version_identity"],
        "prepared_manifest": {
            "path": str(prepared_path),
            "size": prepared_path.stat().st_size,
            "sha256": prepared_sha256,
        },
        "prepared_evidence": prepared["evidence"],
        "promoted_assets": prepared["assets"],
        "upload_order": prepared["upload_order"],
        "feed_published_last": prepared["upload_order"][-1] == FEED_NAME,
        "post_promote_evidence": post_promote,
        "github_release_evidence": github_release,
        "github_release": github_release["github_release"],
        "main_ref": {"name": main_ref, "commit": main_target},
        "annotated_tag": {
            "name": tag_name,
            "target_commit": tag_target,
            "object_type": "tag",
            "message_sha256": hashlib.sha256(tag_message.encode("utf-8")).hexdigest(),
        },
    }


def promote(
    manifest: dict[str, Any],
    *,
    upload: Callable[[Path, str], None],
    verify: Callable[[str, int, str], None],
    prefix: str,
) -> None:
    if (
        manifest.get("schema_version") != 2
        or manifest.get("manifest_type") != "prepared"
        or manifest.get("ready") is not True
        or manifest.get("feed_upload_planned_last") is not True
    ):
        raise ValueError("only a ready prepared manifest may be promoted")
    order = [str(item) for item in manifest["upload_order"]]
    if order[-1] != FEED_NAME:
        raise ValueError("feed must be the final upload")
    by_name = {str(item["name"]): item for item in manifest["assets"]}
    clean_prefix = str(prefix or "").strip("/")
    for name in order:
        item = by_name[name]
        remote_key = f"{clean_prefix}/{name}" if clean_prefix else name
        upload(Path(str(item["path"])), remote_key)
        verify(remote_key, int(item["size"]), str(item["sha256"]))


def _coscmd_path() -> str:
    found = shutil.which("coscmd")
    if not found:
        raise RuntimeError("coscmd is not installed or not on PATH")
    return found


def _http_verify(base_url: str, key: str, expected_size: int, expected_hash: str) -> None:
    url = f"{base_url.rstrip('/')}/{key.lstrip('/')}"
    digest = hashlib.sha256()
    size = 0
    request = urllib.request.Request(url, headers={"Cache-Control": "no-cache"})
    with urllib.request.urlopen(request, timeout=60) as response:
        while chunk := response.read(1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
    if size != expected_size:
        raise RuntimeError(f"remote size mismatch for {key}: {size} != {expected_size}")
    if digest.hexdigest() != expected_hash:
        raise RuntimeError(f"remote hash mismatch for {key}")


def _write_manifest(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    pre_freeze = subparsers.add_parser("pre-freeze")
    pre_freeze.add_argument("--completion-matrix", type=Path, required=True)
    pre_freeze.add_argument("--source-archive", type=Path, required=True)
    pre_freeze.add_argument("--source-commit", required=True)
    pre_freeze.add_argument("--source-tree", required=True)
    pre_freeze.add_argument("--json-out", type=Path, required=True)

    signed_build = subparsers.add_parser("signed-build")
    signed_build.add_argument("--release-dir", type=Path, required=True)
    signed_build.add_argument("--version", required=True)
    signed_build.add_argument("--source-commit", required=True)
    signed_build.add_argument("--source-tree", required=True)
    signed_build.add_argument("--source-archive-sha256", required=True)
    signed_build.add_argument("--signer-thumbprint", required=True)
    signed_build.add_argument("--json-out", type=Path, required=True)

    build = subparsers.add_parser("prepared", aliases=["build"])
    build.add_argument("--release-dir", type=Path, required=True)
    build.add_argument("--version", required=True)
    build.add_argument("--source-commit", required=True)
    build.add_argument("--source-tree", required=True)
    build.add_argument("--source-archive-sha256", required=True)
    build.add_argument("--signer-thumbprint", required=True)
    for evidence_type in PREPARED_EVIDENCE_TYPES:
        build.add_argument(
            f"--{evidence_type.replace('_', '-')}-evidence",
            type=Path,
            required=True,
        )
    build.add_argument("--json-out", type=Path, required=True)

    apply = subparsers.add_parser("promote")
    apply.add_argument("--manifest", type=Path, required=True)
    apply.add_argument("--prefix", required=True)
    apply.add_argument("--base-url", required=True)
    apply.add_argument("--i-understand-feed-promotion", action="store_true")

    terminal = subparsers.add_parser("terminal")
    terminal.add_argument("--prepared-manifest", type=Path, required=True)
    terminal.add_argument("--post-promote-evidence", type=Path, required=True)
    terminal.add_argument("--github-release-evidence", type=Path, required=True)
    terminal.add_argument("--tag", default="v2.2.2")
    terminal.add_argument("--main-ref", default="main")
    terminal.add_argument("--json-out", type=Path, required=True)
    args = parser.parse_args(argv)

    if args.command == "pre-freeze":
        payload = build_pre_freeze_plan_compliance(
            args.completion_matrix,
            source_archive_path=args.source_archive,
            source_commit=args.source_commit,
            source_tree=args.source_tree,
        )
        _write_manifest(args.json_out, payload)
        print(args.json_out)
        return 0

    if args.command == "signed-build":
        payload = build_signed_build_manifest(
            args.release_dir,
            version=args.version,
            source_commit=args.source_commit,
            source_tree=args.source_tree,
            source_archive_sha256=args.source_archive_sha256,
            signer_thumbprint=args.signer_thumbprint,
        )
        _write_manifest(args.json_out, payload)
        print(args.json_out)
        return 0

    if args.command in {"prepared", "build"}:
        payload = build_promotion_manifest(
            args.release_dir,
            version=args.version,
            source_commit=args.source_commit,
            source_tree=args.source_tree,
            source_archive_sha256=args.source_archive_sha256,
            signer_thumbprint=args.signer_thumbprint,
            evidence_paths={
                evidence_type: getattr(args, f"{evidence_type}_evidence")
                for evidence_type in PREPARED_EVIDENCE_TYPES
            },
        )
        _write_manifest(args.json_out, payload)
        print(args.json_out)
        return 0 if payload["ready"] else 2

    if args.command == "terminal":
        payload = build_terminal_manifest(
            args.prepared_manifest,
            post_promote_evidence_path=args.post_promote_evidence,
            github_release_evidence_path=args.github_release_evidence,
            tag=args.tag,
            main_ref=args.main_ref,
        )
        _write_manifest(args.json_out, payload)
        print(args.json_out)
        return 0

    if not args.i_understand_feed_promotion:
        raise SystemExit("promotion requires --i-understand-feed-promotion")
    payload = load_promotion_manifest(args.manifest)
    coscmd = _coscmd_path()

    def upload(path: Path, key: str) -> None:
        completed = subprocess.run([coscmd, "upload", str(path), key], check=False, timeout=600)
        if completed.returncode != 0:
            raise RuntimeError(f"coscmd upload failed for {key}: {completed.returncode}")

    promote(
        payload,
        upload=upload,
        verify=lambda key, size, digest: _http_verify(args.base_url, key, size, digest),
        prefix=args.prefix,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
