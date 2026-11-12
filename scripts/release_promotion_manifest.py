#!/usr/bin/env python3
"""Create and execute an immutable release promotion manifest.

Historical manifest generation and verification remain available. The legacy
``promote`` CLI is retired; production writes use ``release_226_cos.py`` and
its exclusive release lock. The callback seam remains available for isolated
non-production feed-last verification.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import re
import shlex
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from business_api.performance_evidence_binding import (  # noqa: E402
    RELEASE_IDENTITY_FIELDS,
    BusinessPerformanceBindingError,
    load_business_performance_binding,
)
from scripts.phase9_acceptance_evidence import (  # noqa: E402
    revalidate_current_source_performance_receipts,
)

FEED_NAME = "releases.win.json"
RELEASE_EVIDENCE_SCHEMA = "costflow.release_evidence.v1"
PREPARED_EVIDENCE_TYPES = (
    "plan_compliance",
    "business_terminal",
    "candidate_behavior",
    "full_cloud_authority",
    "application_restore",
    "current_source_performance",
    "full_gate",
    "signed_build_manifest",
    "actual_launched_image",
    "signed_gui_acceptance",
    "deployed_source",
    "production_smoke",
    "public_ingress_cutover",
)
GENERIC_PREPARED_EVIDENCE_TYPES = tuple(
    item
    for item in PREPARED_EVIDENCE_TYPES
    if item not in {"signed_build_manifest", "actual_launched_image", "signed_gui_acceptance"}
)
RELEASE_BINDING_FIELDS = RELEASE_IDENTITY_FIELDS
POST_PROMOTE_EVIDENCE_TYPE = "post_promote_smoke"
GITHUB_RELEASE_EVIDENCE_TYPE = "github_release"
PLAN_COMPLIANCE_SCHEMA = "costflow.plan_compliance.v1"
PRE_FREEZE_COMPLETION_SCHEMA = "costflow.pre_freeze_completion_matrix.v1"
SIGNED_BUILD_SCHEMA = "costflow.signed_build.v1"
SIGNED_BUILD_PREFLIGHT_SCHEMA = "costflow.signed_build_preflight.v1"
PRE_SIGN_EVIDENCE_TYPES = (
    "business_terminal",
    "candidate_behavior",
    "full_cloud_authority",
    "application_restore",
    "current_source_performance",
    "full_gate",
)
PHASE8_FINAL_EVIDENCE_TYPES = (
    *PRE_SIGN_EVIDENCE_TYPES,
    "signed_build_manifest",
    "actual_launched_image",
    "signed_gui_acceptance",
)
PHASE8_FINAL_EVALUATOR_SCHEMA = "costflow.phase8_final_evaluator.v1"
PRE_FREEZE_SAME_H_EVIDENCE_TYPES = (
    "business_terminal",
    "candidate_behavior",
    "full_cloud_authority",
    "application_restore",
)
SIGNED_GUI_REQUIRED_MATRIX = (
    "install_start_single_instance",
    "full_setup_fresh_install_start_login",
    "minimize_restore_taskbar",
    "login",
    "views_14",
    "menus_toolbars_context",
    "search_filter_sort",
    "edit_delete_restore",
    "link_copy",
    "imports_11_export",
    "ramp_forms_2_preview",
    "languages_zh_en",
    "revision_hash_sse",
    "error_dialogs_diagnostics",
    "lightweight_performance",
)
SIGNED_GUI_INNER_MATRIX = tuple(
    item
    for item in SIGNED_GUI_REQUIRED_MATRIX
    if item
    not in {
        "install_start_single_instance",
        "full_setup_fresh_install_start_login",
        "minimize_restore_taskbar",
        "lightweight_performance",
    }
)
SIGNED_GUI_PROCESS_RECEIPT_SCHEMA = "costflow.signed_gui_process_receipt.v1"
PRODUCTION_FEED_URL = (
    "https://costflow-1443255891.cos.ap-shanghai.myqcloud.com/costflow/velopack/releases.win.json"
)
GITHUB_REPOSITORY = "justintanghx/CostFlow"
GITHUB_RELEASE_URL = "https://github.com/justintanghx/CostFlow/releases/tag/v2.2.2"
PRODUCTION_PREWRITE_BACKUP_SCHEMA = "costflow.production_prewrite_backup.v1"
PRODUCTION_PREWRITE_BACKUP_COMPONENTS = frozenset(
    {
        "database",
        "source_image",
        "environment",
        "compose",
        "kong",
        "feed",
        "provider_firewall",
    }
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
    "formal_performance",
    "release_final_full_gate",
    "clean_signed_build",
    "signed_gui_acceptance",
    "production_deploy_smoke",
    "promotion_post_smoke",
)
TRACKED_PLAN_PATH = ROOT / "docs" / "plans" / "COSTFLOW_2_2_2_FINAL_CLOUD_PLAN.md"
TRACKED_ATTESTATION_PATH = ROOT / "docs" / "plans" / "COSTFLOW_2_2_2_PLAN_ATTESTATION.md"
DOMAIN_HEALTH_URLS = {
    "supabase_auth": "https://api.costflowx.com/auth/v1/health",
    "business_api": "https://api.costflowx.com/business-api/health",
    "admin_api": "https://api.costflowx.com/admin-api/health",
    "ai_gateway": "https://api.costflowx.com/ai/health",
}
PRODUCTION_SMOKE_REQUIRED_STATIC_CHECKS = frozenset(
    {
        *(f"entry:{name}" for name in DOMAIN_HEALTH_URLS),
        "public:health",
        "tls:system_public_ca",
        "tls:hostname_verified",
        "public:version",
        "security:docs_disabled",
        "security:openapi_disabled",
        "security:old_client_rejected",
        "security:missing_version_rejected",
        "security:missing_bearer_rejected",
        "security:invalid_login_lockout",
        "auth:admin_me",
        "read:impact_manifest",
        "write:mutation_validate",
        "auth:editor_me",
        "read:permissions_self",
        "read:projects",
        "read:vendors",
        "read:project_info",
        "read:cost_summary",
        "read:off_process_costs",
        "write:diagnostics",
    }
)
_INVALID_LOGIN_ATTEMPT_PREFIX = "security:invalid_login_attempt_"
PUBLIC_INGRESS_ARTIFACT_LABELS = {
    "production_smoke",
    "provider_sequence",
    "before_snapshot",
    "initial_closed_snapshot",
    "initial_closed_probe",
    "reopened_snapshot",
    "reopened_probe",
    "final_closed_snapshot",
    "final_closed_probe",
    "rollback_plan",
    "rollback_validation",
}
PLAN_COMPLIANCE_ARTIFACT_LABELS = {
    "completion_matrix",
    "application_restore",
    "local_dump_restore",
    "candidate_dump",
    "focused_static",
    "business_terminal",
    "candidate_behavior",
    "full_cloud_authority",
    "tracked_plan",
    "tracked_attestation",
    "source_archive",
    "business_scenario",
    "business_gate",
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_sha256(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _load_hashed_json_descriptor(
    raw: Any,
    *,
    label: str,
    base_dir: Path | None = None,
) -> tuple[dict[str, Any], dict]:
    descriptor = raw if isinstance(raw, dict) else {}
    declared_path = Path(str(descriptor.get("path") or ""))
    path = (
        (base_dir / declared_path).resolve()
        if base_dir is not None and not declared_path.is_absolute()
        else declared_path.resolve()
    )
    size = descriptor.get("size")
    expected_sha = str(descriptor.get("sha256") or "").strip().lower()
    if (
        not path.is_file()
        or not isinstance(size, int)
        or isinstance(size, bool)
        or size < 1
        or not re.fullmatch(r"[0-9a-f]{64}", expected_sha)
    ):
        raise ValueError(f"{label} descriptor is invalid")
    if path.stat().st_size != size:
        raise ValueError(f"{label} size mismatch")
    if _sha256(path) != expected_sha:
        raise ValueError(f"{label} SHA-256 mismatch")
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} is unreadable") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{label} must contain an object")
    return {
        "path": str(path),
        "size": size,
        "sha256": expected_sha,
    }, payload


def _normalized_release_binding(
    raw: Any,
    *,
    label: str,
    require_archive_file: bool = False,
) -> dict[str, str]:
    payload = raw if isinstance(raw, dict) else {}
    binding = {field: str(payload.get(field) or "").strip() for field in RELEASE_BINDING_FIELDS}
    binding["release_version"] = binding["release_version"].strip()
    binding["commit"] = binding["commit"].lower()
    binding["tree"] = binding["tree"].lower()
    for field in RELEASE_BINDING_FIELDS[4:]:
        binding[field] = binding[field].lower()
    if binding["release_version"] != "2.2.2":
        raise ValueError(f"{label} release_version must equal 2.2.2")
    _require_hex(binding["commit"], 40, field=f"{label}.commit")
    _require_hex(binding["tree"], 40, field=f"{label}.tree")
    if not binding["source_archive_path"]:
        raise ValueError(f"{label} source_archive_path is missing")
    for field in RELEASE_BINDING_FIELDS[4:]:
        _require_hex(binding[field], 64, field=f"{label}.{field}")
    if require_archive_file:
        archive = Path(binding["source_archive_path"]).resolve()
        if not archive.is_file():
            raise ValueError(f"{label} frozen source archive is missing: {archive}")
        try:
            archive.relative_to(ROOT.resolve())
        except ValueError:
            pass
        else:
            raise ValueError(f"{label} frozen source archive must be outside the repository")
        if _sha256(archive) != binding["source_archive_sha256"]:
            raise ValueError(f"{label} frozen source archive SHA-256 mismatch")
        binding["source_archive_path"] = str(archive)
    return binding


def _business_release_binding(
    scenario_path: Path,
    gate_path: Path,
    *,
    expected_commit: str,
    expected_tree: str,
) -> tuple[dict[str, str], dict[str, Any], dict[str, Any]]:
    try:
        formal = load_business_performance_binding(
            Path(scenario_path),
            Path(gate_path),
        )
    except BusinessPerformanceBindingError as exc:
        raise ValueError(f"formal BUSINESS evidence is invalid: {exc}") from None
    binding = _normalized_release_binding(
        formal.get("binding"),
        label="BUSINESS scenario release_identity",
        require_archive_file=True,
    )
    if binding["commit"] != _require_hex(expected_commit, 40, field="source_commit"):
        raise ValueError("BUSINESS scenario commit does not match signed build source")
    if binding["tree"] != _require_hex(expected_tree, 40, field="source_tree"):
        raise ValueError("BUSINESS scenario tree does not match signed build source")
    business_evidence = formal.get("business_evidence")
    host_validation = formal.get("host_validation")
    if not isinstance(business_evidence, dict) or not isinstance(host_validation, dict):
        raise ValueError("formal BUSINESS evidence validation result is incomplete")
    return binding, business_evidence, host_validation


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
    # This ordinary-contract candidate has one fixed schema identity. A future
    # file (including 093) cannot silently change the advertised migration.
    from business_api.source_contract_schema import migration_contracts

    final = migration_contracts(ROOT)[-1]
    return {"version": final["version"], "filename": final["filename"]}


def _tracked_deploy_migration_expectations() -> dict[str, Any]:
    scripts_path = str(ROOT / "scripts")
    inserted = scripts_path not in sys.path
    if inserted:
        sys.path.insert(0, scripts_path)
    try:
        deploy = importlib.import_module("phase9_business_api_deploy")
    finally:
        if inserted:
            sys.path.remove(scripts_path)

    contracts = deploy._migration_contracts()
    schema_tokens = set().union(
        *(deploy._MIGRATION_SCHEMA_TOKENS[contract["version"]] for contract in contracts)
    )
    ledger_stdout = "".join(
        f"{contract['version']}|{contract['filename']}|{contract['ledger_sha256']}\n"
        for contract in contracts
    )
    ledger_command = (
        "docker exec supabase-db psql -X -At -v ON_ERROR_STOP=1 "
        "-U postgres -d postgres -c " + shlex.quote(deploy._migration_ledger_readback_sql())
    )
    schema_command = (
        "docker exec supabase-db psql -X -At -v ON_ERROR_STOP=1 "
        "-U postgres -d postgres -c " + shlex.quote(deploy._migration_schema_readback_sql())
    )
    return {
        "ordered_versions": [contract["version"] for contract in contracts],
        "migrations": [
            {
                "version": contract["version"],
                "filename": contract["filename"],
                "migration_raw_sha256": contract["raw_sha256"],
                "migration_ledger_sha256": contract["ledger_sha256"],
                "schema_identity_sha256": deploy._canonical_sha256(
                    sorted(deploy._MIGRATION_SCHEMA_TOKENS[contract["version"]])
                ),
                "schema_identity_count": len(deploy._MIGRATION_SCHEMA_TOKENS[contract["version"]]),
            }
            for contract in contracts
        ],
        "ledger_readback_sha256": deploy._text_sha256(ledger_stdout),
        "schema_identity_sha256": deploy._canonical_sha256(sorted(schema_tokens)),
        "schema_identity_count": len(schema_tokens),
        "generated_expression_sha256": deploy._canonical_sha256(
            deploy._MIGRATION_043_GENERATED_EXPRESSIONS
        ),
        "index_definition_sha256": deploy._canonical_sha256(
            deploy._MIGRATION_043_INDEX_DEFINITIONS
        ),
        "command_sha256": {
            "migration:apply-042-043": deploy._text_sha256(
                deploy._migration_apply_command(contracts)
            ),
            "migration:ledger-readback": deploy._text_sha256(ledger_command),
            "migration:schema-readback": deploy._text_sha256(schema_command),
        },
    }


def _contract_server_migration_expectations() -> dict[str, Any]:
    """New fixed contract profile, separate from historical 2.2.2 evidence.

    These are source expectations, not an acceptance receipt or authority to
    execute migrations. Desktop version identity remains a different field.
    """
    from scripts.phase9_shadow_gate import discover_migrations

    from business_api import source_contract_schema as schema

    baseline = discover_migrations(ROOT)
    contracts = schema.migration_contracts(ROOT)
    rows = [dict(version=m.version, filename=m.filename, sha256=m.sha256,
                 existing_compatible_sha256=list(m.compatible_sha256)) for m in baseline]
    rows.extend(dict(version=m['version'], filename=m['filename'], sha256=m['ledger_sha256'])
                for m in contracts)
    return {
        'profile': schema.PROFILE,
        'ordered_ledger': rows,
        'runtime_role': 'costflow_business',
        'runtime_schema_sql_sha256': hashlib.sha256(schema.schema_readback_sql().encode()).hexdigest(),
        'migration_ceiling': '092',
        'scheduler_093_included': False,
        'recovery_strategy': 'retain_additive_schema_and_verify_recovery_image',
        'production_qualified': False,
    }


def repository_version_identity(version: str, *, repository_root: Path | None = None) -> dict[str, Any]:
    """Verify the tracked sources all derive the formal release version."""

    clean_version = str(version or "").strip()
    repository_root = ROOT if repository_root is None else repository_root
    init_text = (repository_root / "costflow" / "__init__.py").read_text(encoding="utf-8-sig")
    match = re.search(r'^__version__\s*=\s*"([^"]+)"\s*$', init_text, re.MULTILINE)
    code_version = match.group(1) if match else ""
    if code_version != clean_version:
        raise ValueError(
            f"tracked code version does not match release: {code_version!r} != {clean_version!r}"
        )

    changelog = (repository_root / "CHANGELOG.md").read_text(encoding="utf-8-sig")
    heading = f"## {clean_version}"
    if len(re.findall(rf"^{re.escape(heading)}\s*$", changelog, re.MULTILINE)) != 1:
        raise ValueError("CHANGELOG must contain exactly one formal 2.2.2 entry")
    release_entry = changelog.split(heading, 1)[1].split("\n## ", 1)[0]
    missing_sections = [
        section for section in CHANGELOG_SECTIONS if f"### {section}" not in release_entry
    ]
    if missing_sections:
        raise ValueError(f"CHANGELOG release entry is incomplete: {missing_sections}")

    main_window = (repository_root / "costflow" / "app" / "main_window.py").read_text(encoding="utf-8-sig")
    about_uses_code_version = (
        "from costflow import __version__ as _semver" in main_window
        and 'version_label = f"V{int(SCHEMA_VERSION)} · {_semver}"' in main_window
    )
    if not about_uses_code_version:
        raise ValueError("About does not derive its software version from costflow.__version__")

    release_script = (repository_root / "scripts" / "release.ps1").read_text(encoding="utf-8-sig")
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
        "server_schema_expectations": _contract_server_migration_expectations(),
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


def build_signed_build_preflight(
    *,
    source_commit: str,
    source_tree: str,
    build_invocation_id: str,
    business_scenario_path: Path,
    business_gate_path: Path,
    evidence_paths: dict[str, Path],
) -> dict[str, Any]:
    """Re-hash every release-final gate before any build bytes are created."""

    if set(evidence_paths) != set(PRE_SIGN_EVIDENCE_TYPES):
        raise ValueError("signed build preflight evidence matrix is incomplete")
    invocation_id = str(build_invocation_id or "").strip().lower()
    if re.fullmatch(r"[0-9a-f]{32}", invocation_id) is None:
        raise ValueError("signed build invocation id must be 32 lowercase hex characters")
    source, business_evidence, business_host_validation = _business_release_binding(
        business_scenario_path,
        business_gate_path,
        expected_commit=source_commit,
        expected_tree=source_tree,
    )
    context = {
        "business_evidence": business_evidence,
        "business_host_validation": business_host_validation,
    }
    evidence = {
        evidence_type: _load_prepared_gate_evidence(
            evidence_paths[evidence_type],
            evidence_type=evidence_type,
            release_binding=source,
            signed_build=context,
        )
        for evidence_type in PRE_SIGN_EVIDENCE_TYPES
    }
    return {
        "schema": SIGNED_BUILD_PREFLIGHT_SCHEMA,
        "release_version": "2.2.2",
        "build_invocation_id": invocation_id,
        "binding": source,
        "business_evidence": business_evidence,
        "business_host_validation": business_host_validation,
        "required_evidence": evidence,
        "ready": True,
    }


def build_signed_build_manifest(
    release_dir: Path,
    *,
    version: str,
    source_commit: str,
    source_tree: str,
    build_invocation_id: str,
    business_scenario_path: Path,
    business_gate_path: Path,
    evidence_paths: dict[str, Path],
    signer_thumbprint: str,
) -> dict[str, Any]:
    """Bind the release-final gates and exact signed bytes consumed by Sandbox."""

    root = release_dir.resolve()
    if not root.is_dir():
        raise ValueError(f"release directory does not exist: {root}")
    clean_version = str(version or "").strip()
    if clean_version != "2.2.2":
        raise ValueError("signed build version must equal 2.2.2")
    preflight = build_signed_build_preflight(
        source_commit=source_commit,
        source_tree=source_tree,
        build_invocation_id=build_invocation_id,
        business_scenario_path=business_scenario_path,
        business_gate_path=business_gate_path,
        evidence_paths=evidence_paths,
    )
    source = dict(preflight["binding"])
    business_evidence = dict(preflight["business_evidence"])
    business_host_validation = dict(preflight["business_host_validation"])
    signer = _require_hex(signer_thumbprint, 40, field="signer_thumbprint").upper()
    setup = root / "CostFlow-win-Setup.exe"
    portable = root / "CostFlow-win-Portable.zip"
    package = root / f"CostFlow-{clean_version}-full.nupkg"
    full_setup = root / f"CostFlow-Full-Setup-{clean_version}.exe"
    feed = root / FEED_NAME
    for label, path in {
        "setup": setup,
        "portable_zip": portable,
        "full_nupkg": package,
        "full_setup": full_setup,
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
    if (
        not isinstance(feed_assets, list)
        or not feed_assets
        or any(
            not isinstance(item, dict) or str(item.get("Version") or "") != clean_version
            for item in feed_assets
        )
    ):
        raise ValueError("signed build feed assets must all equal version 2.2.2")

    artifacts = [
        {
            "label": "setup",
            "path": setup.name,
            "size": setup.stat().st_size,
            "sha256": _sha256(setup),
        },
        {
            "label": "portable_zip",
            "path": portable.name,
            "size": portable.stat().st_size,
            "sha256": _sha256(portable),
        },
        {
            "label": "portable_exe",
            "path": f"{portable.name}::current/CostFlow.exe",
            "size": len(portable_exe),
            "sha256": hashlib.sha256(portable_exe).hexdigest(),
        },
        {
            "label": "full_nupkg",
            "path": package.name,
            "size": package.stat().st_size,
            "sha256": _sha256(package),
        },
        {
            "label": "full_setup",
            "path": full_setup.name,
            "size": full_setup.stat().st_size,
            "sha256": _sha256(full_setup),
        },
        {
            "label": "feed",
            "path": feed.name,
            "size": feed.stat().st_size,
            "sha256": _sha256(feed),
        },
    ]
    asset_set_contract = {
        "build_invocation_id": preflight["build_invocation_id"],
        "artifacts": artifacts,
    }
    return {
        "schema": SIGNED_BUILD_SCHEMA,
        "release_version": clean_version,
        "build_invocation_id": preflight["build_invocation_id"],
        "asset_set_sha256": _canonical_sha256(asset_set_contract),
        "binding": source,
        "business_evidence": business_evidence,
        "business_host_validation": business_host_validation,
        "required_pre_sign_evidence": preflight["required_evidence"],
        "signer_thumbprint": signer,
        "artifacts": artifacts,
    }


def _load_controlled_full_gate(path: Path, *, current_binding: dict[str, str]) -> dict[str, Any]:
    resolved = Path(path).resolve()
    payload = _load_json_object(resolved)
    sections = payload.get("sections")
    sections = sections if isinstance(sections, list) else []
    gating = [row for row in sections if isinstance(row, dict) and row.get("gating")]
    if (
        payload.get("schema") != "costflow.full_quality_gate.v1"
        or payload.get("formal") is not False
        or payload.get("ready") is not False
        or payload.get("terminal_status") != "passed_non_formal"
        or payload.get("aggregate_exit_code") != 0
        or payload.get("worktree_clean") is not True
        or len(gating) != 4
        or any(row.get("passed") is not True for row in gating)
    ):
        raise ValueError("controlled release full Gate is not terminal GREEN non-formal")
    identities: list[dict[str, Any]] = []
    phase7s = payload.get("phase7s_identity")
    phase7s = phase7s if isinstance(phase7s, dict) else {}
    for kind in ("P", "T"):
        raw = phase7s.get(kind)
        raw = raw if isinstance(raw, dict) else {}
        manifest = raw.get("manifest")
        manifest = dict(manifest) if isinstance(manifest, dict) else {}
        if "size" not in manifest and "bytes" in manifest:
            manifest["size"] = manifest["bytes"]
        if "size" in manifest and "bytes" in manifest and manifest["size"] != manifest["bytes"]:
            raise ValueError(f"controlled Gate {kind} identity size/bytes mismatch")
        _descriptor, identity = _load_hashed_json_descriptor(
            manifest, label=f"controlled Gate {kind} identity"
        )
        identities.append(identity)
    expected = (current_binding["commit"], current_binding["tree"], 0)
    if any(
        (
            str(identity.get("head") or "").lower(),
            str(identity.get("tree") or "").lower(),
            identity.get("tracked_dirty_count"),
        )
        != expected
        for identity in identities
    ):
        raise ValueError("controlled release full Gate P/T is not same-H and clean")
    return {
        **_direct_evidence_descriptor(
            resolved,
            evidence_type="full_gate",
            schema="costflow.full_quality_gate.v1",
            release_binding=current_binding,
        ),
        "provenance": "current_h_non_formal_gate",
    }


def _load_controlled_action_inventory(
    path: Path, *, current_binding: dict[str, str]
) -> dict[str, Any]:
    resolved = Path(path).resolve()
    payload = _load_json_object(resolved)
    actions = payload.get("actions")
    actions = actions if isinstance(actions, list) else []
    unsigned = {"schema": payload.get("schema"), "actions": actions}
    if (
        payload.get("schema") != "costflow.signed_gui_action_manifest.v1"
        or payload.get("content_sha256") != _canonical_sha256(unsigned)
        or len(actions) != 41
    ):
        raise ValueError(
            "controlled release candidate action inventory is not the exact 41-action manifest"
        )
    receipt_ids = [str(row.get("receipt_id") or "") for row in actions if isinstance(row, dict)]
    operation_ids = [str(row.get("operation_id") or "") for row in actions if isinstance(row, dict)]
    control_ids = [
        str(row.get("semantic_control_id") or "") for row in actions if isinstance(row, dict)
    ]
    if (
        len(receipt_ids) != 41
        or len(operation_ids) != 41
        or any(not value for value in receipt_ids + operation_ids + control_ids)
        or len(set(receipt_ids)) != 41
    ):
        raise ValueError("controlled release action operation/control mapping is incomplete")
    return {
        **_artifact_descriptor(resolved),
        "schema": str(payload["schema"]),
        "binding": current_binding,
        "action_count": 41,
        "content_sha256": str(payload["content_sha256"]),
    }


def _controlled_projection_waiver() -> dict[str, Any]:
    return {
        "decision": "accepted_projection_performance_debt",
        "authority": "phase8_controlled_product_release_user_instruction",
        "production_seconds": 31.6,
        "synthetic_2x_seconds": 61.2,
        "scope": "projection_performance_only",
    }


def _load_controlled_frozen_evidence(
    path: Path,
    *,
    evidence_type: str,
    business_evidence: dict[str, Any],
    invariant_binding: dict[str, str],
) -> dict[str, Any]:
    """Validate an immutable historical GREEN without rebinding it to current H."""

    resolved = Path(path).resolve()
    payload = _load_json_object(resolved)
    raw_binding: Any
    if evidence_type == "business_terminal":
        raw_binding = payload.get("release_identity")
        expected_gate = business_evidence.get("gate")
        expected_gate = expected_gate if isinstance(expected_gate, dict) else {}
        if (
            payload.get("gate") != "BUSINESS_SEMANTIC_PARITY_GATE"
            or payload.get("ready") is not True
            or resolved != Path(str(expected_gate.get("path") or "")).resolve()
            or _sha256(resolved) != str(expected_gate.get("sha256") or "").lower()
        ):
            raise ValueError("controlled BUSINESS terminal evidence is not immutable GREEN")
    elif evidence_type == "candidate_behavior":
        raw_binding = payload.get("release_binding")
        if (
            payload.get("schema") != "costflow.product_candidate_behavior.report.v1"
            or payload.get("release_version") != "2.2.2"
            or payload.get("status") != "GREEN"
            or payload.get("candidate_behavior_ready") is not True
            or payload.get("ready") is not True
        ):
            raise ValueError("controlled candidate_behavior evidence is not GREEN")
    elif evidence_type == "full_cloud_authority":
        raw_binding = payload.get("binding")
        if (
            payload.get("schema") != "costflow.full_cloud_authority_terminal.v1"
            or payload.get("ready") is not True
            or payload.get("terminal_status") != "passed"
            or payload.get("blocking_failures") not in ([], None)
        ):
            raise ValueError("controlled FULL-CLOUD evidence is not terminal GREEN")
    elif evidence_type == "application_restore":
        raw_binding = payload.get("binding")
        checks = payload.get("checks")
        checks = checks if isinstance(checks, dict) else {}
        if (
            payload.get("schema_version") != 1
            or payload.get("evidence_type") != "costflow.application_restore_gate.v1"
            or payload.get("status") != "passed"
            or payload.get("ready") is not True
            or not checks
            or any(value is not True for value in checks.values())
        ):
            raise ValueError("controlled application_restore evidence is not GREEN")
    elif evidence_type == "current_source_performance":
        raw_binding = payload.get("binding")
        if payload.get("schema") == "costflow.current_source_performance.v1":
            green = (
                payload.get("evidence_type") == "current_source_performance"
                and payload.get("ready") is True
                and payload.get("blocking_failures") in ([], None)
                and not revalidate_current_source_performance_receipts(payload)
            )
        else:
            performance = payload.get("performance")
            performance = performance if isinstance(performance, dict) else {}
            gates = performance.get("gates")
            gates = gates if isinstance(gates, dict) else {}
            green = (
                payload.get("schema") == "costflow.staging_machine_evidence.v1"
                and payload.get("evidence_type") == "performance"
                and payload.get("terminal_status") == "passed"
                and payload.get("ready") is True
                and payload.get("blocking_failures") in ([], None)
                and performance.get("passed") is True
                and gates.get("status") == "green"
                and gates.get("passed") is True
                and gates.get("release_allowed") is True
            )
        if not green:
            raise ValueError("controlled projection performance evidence is not GREEN")
    else:
        raise ValueError(f"unsupported controlled frozen evidence: {evidence_type}")

    original_binding = _normalized_release_binding(
        raw_binding,
        label=f"controlled release {evidence_type} original binding",
    )
    for field in (
        "migration_ledger_hash",
        "canonical_snapshot_sha256",
        "fixture_manifest_sha256",
        "runtime_manifest_sha256",
        "oracle_profile_hash",
    ):
        if original_binding[field] != invariant_binding[field]:
            raise ValueError(f"controlled release {evidence_type} invariant {field} changed")
    return {
        **_direct_evidence_descriptor(
            resolved,
            evidence_type=evidence_type,
            schema=str(payload.get("schema") or payload.get("evidence_type") or ""),
            release_binding=original_binding,
        ),
        "original_binding": original_binding,
        "provenance": "immutable_phase2_7_green",
        "waiver": (
            _controlled_projection_waiver()
            if evidence_type == "current_source_performance"
            else {"decision": "reuse_frozen_green", "scope": "phase2_7"}
        ),
    }


def build_controlled_signed_build_manifest(
    release_dir: Path,
    *,
    version: str,
    source_commit: str,
    source_tree: str,
    source_archive_path: Path,
    database_fingerprint: str,
    build_invocation_id: str,
    business_scenario_path: Path,
    business_gate_path: Path,
    evidence_paths: dict[str, Path],
    candidate_action_inventory_path: Path,
    signer_thumbprint: str,
) -> dict[str, Any]:
    """Build the Phase 8 controlled-release manifest without rewriting frozen evidence H."""

    if str(version or "").strip() != "2.2.2" or set(evidence_paths) != set(PRE_SIGN_EVIDENCE_TYPES):
        raise ValueError("controlled release pre-sign evidence matrix is incomplete")
    invocation = str(build_invocation_id or "").strip().lower()
    if re.fullmatch(r"[0-9a-f]{32}", invocation) is None:
        raise ValueError("signed build invocation id is invalid")
    archive = Path(source_archive_path).resolve()
    current = {
        "release_version": "2.2.2",
        "commit": _require_hex(source_commit, 40, field="source_commit"),
        "tree": _require_hex(source_tree, 40, field="source_tree"),
        "source_archive_path": str(archive),
        "source_archive_sha256": _sha256(archive),
    }
    formal = load_business_performance_binding(business_scenario_path, business_gate_path)
    historical = _normalized_release_binding(
        formal.get("binding"),
        label="controlled release frozen BUSINESS binding",
        require_archive_file=True,
    )
    for field in RELEASE_BINDING_FIELDS[5:-1]:
        current[field] = historical[field]
    current["database_fingerprint"] = _require_hex(
        database_fingerprint, 64, field="database_fingerprint"
    )
    current = _normalized_release_binding(
        current, label="controlled release current binding", require_archive_file=True
    )
    frozen: dict[str, Any] = {}
    for evidence_type in PRE_SIGN_EVIDENCE_TYPES[:-1]:
        frozen[evidence_type] = _load_controlled_frozen_evidence(
            evidence_paths[evidence_type],
            evidence_type=evidence_type,
            business_evidence=formal["business_evidence"],
            invariant_binding=historical,
        )
    frozen["full_gate"] = _load_controlled_full_gate(
        evidence_paths["full_gate"], current_binding=current
    )
    action_inventory = _load_controlled_action_inventory(
        candidate_action_inventory_path, current_binding=current
    )
    root = Path(release_dir).resolve()
    portable = root / "CostFlow-win-Portable.zip"
    with zipfile.ZipFile(portable) as portable_archive:
        portable_exe = portable_archive.read("current/CostFlow.exe")
    artifact_paths = (
        ("setup", "CostFlow-win-Setup.exe"),
        ("portable_zip", portable.name),
        ("delta_baseline_full_nupkg", "CostFlow-2.2.1-full.nupkg"),
        ("full_nupkg", "CostFlow-2.2.2-full.nupkg"),
        ("delta_nupkg", "CostFlow-2.2.2-delta.nupkg"),
        ("full_setup", "CostFlow-Full-Setup-2.2.2.exe"),
        ("feed", FEED_NAME),
    )
    artifacts = [
        {
            "label": label,
            "path": name,
            "size": (root / name).stat().st_size,
            "sha256": _sha256(root / name),
        }
        for label, name in artifact_paths
    ]
    artifacts.insert(
        2,
        {
            "label": "portable_exe",
            "path": f"{portable.name}::current/CostFlow.exe",
            "size": len(portable_exe),
            "sha256": hashlib.sha256(portable_exe).hexdigest(),
        },
    )
    feed = _load_json_object(root / FEED_NAME)
    delta_entries = [
        row
        for row in (feed.get("Assets") if isinstance(feed.get("Assets"), list) else [])
        if isinstance(row, dict)
        and row.get("Version") == "2.2.2"
        and row.get("Type") == "Delta"
        and row.get("FileName") == "CostFlow-2.2.2-delta.nupkg"
    ]
    if len(delta_entries) != 1:
        raise ValueError("controlled release delta feed relation is invalid")
    by_label = {row["label"]: row for row in artifacts}
    controlled = {
        "gate_head": current["commit"],
        "gate_tree": current["tree"],
        "successor_paths": [],
        "projection_performance_waiver": _controlled_projection_waiver(),
        "candidate_action_inventory": action_inventory,
        "action_count": 41,
        "delta": {
            "baseline_version": "2.2.1",
            "baseline_path": by_label["delta_baseline_full_nupkg"]["path"],
            "baseline_bytes": by_label["delta_baseline_full_nupkg"]["size"],
            "baseline_sha256": by_label["delta_baseline_full_nupkg"]["sha256"],
            "full_path": by_label["full_nupkg"]["path"],
            "full_bytes": by_label["full_nupkg"]["size"],
            "full_sha256": by_label["full_nupkg"]["sha256"],
            "package_path": by_label["delta_nupkg"]["path"],
            "package_bytes": by_label["delta_nupkg"]["size"],
            "package_sha256": by_label["delta_nupkg"]["sha256"],
            "feed_path": by_label["feed"]["path"],
            "feed_bytes": by_label["feed"]["size"],
            "feed_sha256": by_label["feed"]["sha256"],
            "feed_entry_verified": True,
        },
    }
    return {
        "schema": SIGNED_BUILD_SCHEMA,
        "release_version": "2.2.2",
        "build_invocation_id": invocation,
        "asset_set_sha256": _canonical_sha256(
            {"build_invocation_id": invocation, "artifacts": artifacts}
        ),
        "binding": current,
        "business_evidence": formal["business_evidence"],
        "business_host_validation": formal["host_validation"],
        "required_pre_sign_evidence": frozen,
        "controlled_release": controlled,
        "signer_thumbprint": _require_hex(signer_thumbprint, 40, field="signer_thumbprint").upper(),
        "artifacts": artifacts,
    }


def build_controlled_signed_build_preflight(
    *,
    version: str,
    source_commit: str,
    source_tree: str,
    source_archive_path: Path,
    database_fingerprint: str,
    build_invocation_id: str,
    business_scenario_path: Path,
    business_gate_path: Path,
    evidence_paths: dict[str, Path],
    candidate_action_inventory_path: Path,
) -> dict[str, Any]:
    """Prove the controlled evidence graph is consumable before signing starts."""

    if str(version or "").strip() != "2.2.2" or set(evidence_paths) != set(PRE_SIGN_EVIDENCE_TYPES):
        raise ValueError("controlled release pre-sign evidence matrix is incomplete")
    invocation = str(build_invocation_id or "").strip().lower()
    if re.fullmatch(r"[0-9a-f]{32}", invocation) is None:
        raise ValueError("signed build invocation id is invalid")
    archive = Path(source_archive_path).resolve()
    formal = load_business_performance_binding(business_scenario_path, business_gate_path)
    historical = _normalized_release_binding(
        formal.get("binding"),
        label="controlled release frozen BUSINESS binding",
        require_archive_file=True,
    )
    current = {
        **historical,
        "commit": _require_hex(source_commit, 40, field="source_commit"),
        "tree": _require_hex(source_tree, 40, field="source_tree"),
        "source_archive_path": str(archive),
        "source_archive_sha256": _sha256(archive),
        "database_fingerprint": _require_hex(
            database_fingerprint, 64, field="database_fingerprint"
        ),
    }
    current = _normalized_release_binding(
        current, label="controlled release current binding", require_archive_file=True
    )
    evidence: dict[str, Any] = {}
    for evidence_type in PRE_SIGN_EVIDENCE_TYPES[:-1]:
        evidence[evidence_type] = _load_controlled_frozen_evidence(
            evidence_paths[evidence_type],
            evidence_type=evidence_type,
            business_evidence=formal["business_evidence"],
            invariant_binding=historical,
        )
    evidence["full_gate"] = _load_controlled_full_gate(
        evidence_paths["full_gate"], current_binding=current
    )
    inventory = _load_controlled_action_inventory(
        candidate_action_inventory_path, current_binding=current
    )
    return {
        "schema": SIGNED_BUILD_PREFLIGHT_SCHEMA,
        "release_version": "2.2.2",
        "build_invocation_id": invocation,
        "binding": current,
        "business_evidence": formal["business_evidence"],
        "business_host_validation": formal["host_validation"],
        "required_evidence": evidence,
        "controlled_release": {
            "gate_head": current["commit"],
            "gate_tree": current["tree"],
            "successor_paths": [],
            "candidate_action_inventory": inventory,
            "action_count": 41,
            "projection_performance_waiver": _controlled_projection_waiver(),
        },
        "ready": True,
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


def _validated_production_smoke(
    payload: dict[str, Any], *, artifacts: list[dict[str, Any]]
) -> dict[str, Any]:
    _validate_full_entry_smoke(payload)
    if payload.get("blocking_failures") != []:
        raise ValueError("production_smoke contains blocking failures")
    if {str(item.get("label") or "") for item in artifacts} != {"production_smoke_machine_result"}:
        raise ValueError("production_smoke must bind exactly one machine result")
    machine_path = Path(artifacts[0]["path"])
    machine = _load_json_object(machine_path)
    if (
        machine.get("target") != "prod"
        or machine.get("base_url") != "https://api.costflowx.com/business-api"
        or machine.get("ready") is not True
        or machine.get("blocking_failures") != []
        or machine.get("generated_at") != payload.get("generated_at")
        or machine.get("full_entry_smoke") != payload.get("full_entry_smoke")
    ):
        raise ValueError("production_smoke machine result is not a ready prod run")
    admin_username = str(machine.get("admin_username") or "").strip()
    editor_username = str(machine.get("editor_username") or "").strip()
    if not admin_username or not editor_username:
        raise ValueError("production_smoke machine result lacks credentialed identities")
    formal = machine.get("formal_validation")
    formal = formal if isinstance(formal, dict) else {}
    if (
        formal.get("schema") != "costflow.production_smoke_machine.v1"
        or formal.get("required_static_checks") != sorted(PRODUCTION_SMOKE_REQUIRED_STATIC_CHECKS)
        or formal.get("passed") is not True
        or formal.get("failures") != []
    ):
        raise ValueError("production_smoke formal machine validation is incomplete")
    raw_checks = machine.get("checks")
    if not isinstance(raw_checks, list) or not raw_checks:
        raise ValueError("production_smoke machine check matrix is missing")
    checks: dict[str, dict[str, Any]] = {}
    invalid_attempt_names: list[str] = []
    lockout_observed = False
    required = {
        *PRODUCTION_SMOKE_REQUIRED_STATIC_CHECKS,
        f"login:{admin_username}",
        f"login:{editor_username}",
    }
    for index, raw in enumerate(raw_checks):
        if not isinstance(raw, dict):
            raise ValueError(f"production_smoke machine check[{index}] is invalid")
        name = str(raw.get("name") or "").strip()
        if not name or name in checks:
            raise ValueError("production_smoke machine check names are missing or duplicated")
        if raw.get("status") != "pass":
            raise ValueError(f"production_smoke machine check is not pass: {name}")
        checks[name] = raw
        if name.startswith(_INVALID_LOGIN_ATTEMPT_PREFIX):
            suffix = name.removeprefix(_INVALID_LOGIN_ATTEMPT_PREFIX)
            if not suffix.isdigit() or int(suffix) < 1:
                raise ValueError("production_smoke invalid-login attempt identity is invalid")
            invalid_attempt_names.append(name)
            if raw.get("status_code") == 429:
                lockout_observed = True
        elif name not in required:
            raise ValueError(f"production_smoke machine has unexpected check: {name}")
    if set(checks) - set(invalid_attempt_names) != required:
        raise ValueError("production_smoke machine required check matrix is not exact")
    if not invalid_attempt_names or not lockout_observed:
        raise ValueError("production_smoke machine did not prove invalid-login lockout")
    if checks["security:invalid_login_lockout"].get("status_code") != 429:
        raise ValueError("production_smoke stable lockout check is not a 429 observation")
    return {
        "schema": "costflow.production_smoke_machine.v1",
        "admin_username": admin_username,
        "editor_username": editor_username,
        "required_static_checks": sorted(PRODUCTION_SMOKE_REQUIRED_STATIC_CHECKS),
        "dynamic_invalid_login_attempts": sorted(invalid_attempt_names),
        "machine_result_sha256": artifacts[0]["sha256"],
    }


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


def _validated_public_ingress_machine_proofs(
    artifacts: list[dict[str, Any]],
) -> None:
    by_label = {str(item["label"]): Path(item["path"]) for item in artifacts}
    provider = _load_json_object(by_label["provider_sequence"])
    expected_sequence = [
        {"stage": stage, "operation": operation}
        for stage, operation in (
            ("snapshot_before", "verify_reopened"),
            ("close_initial", "close"),
            ("readback_closed", "verify_reopened"),
            ("reopen", "reopen"),
            ("readback_reopened", "verify_reopened"),
            ("close_final", "close"),
            ("readback_final_closed", "verify_reopened"),
        )
    ]
    if (
        provider.get("schema") != "costflow.public_8443_provider_sequence.v1"
        or provider.get("sequence") != expected_sequence
        or provider.get("sequence_completed") is not True
        or provider.get("blocking_failures") != []
        or provider.get("provider_state_interpreted") is not False
        or provider.get("requires_snapshot_probe_verifier") is not True
    ):
        raise ValueError("public_ingress_cutover provider sequence proof is incomplete")

    snapshot_expectations = {
        "before_snapshot": ("before", True),
        "initial_closed_snapshot": ("initial_closed", False),
        "reopened_snapshot": ("reopened", True),
        "final_closed_snapshot": ("final_closed", False),
    }
    snapshot_rule_states: dict[str, list[dict[str, Any]]] = {}
    for label, (phase, expected_open) in snapshot_expectations.items():
        snapshot = _load_json_object(by_label[label])
        rules = snapshot.get("public_ingress_rules")
        rules = rules if isinstance(rules, list) else []
        public_8443 = [
            item
            for item in rules
            if isinstance(item, dict)
            and item.get("port") == 8443
            and str(item.get("protocol") or "").lower() == "tcp"
            and item.get("enabled") is True
        ]
        if (
            snapshot.get("schema") != "costflow.public_8443_ingress_snapshot.v1"
            or snapshot.get("phase") != phase
            or bool(public_8443) is not expected_open
        ):
            raise ValueError(f"public_ingress_cutover {label} does not prove expected 8443 state")
        snapshot_rule_states[label] = rules
    before_rules = snapshot_rule_states["before_snapshot"]
    reopened_rules = snapshot_rule_states["reopened_snapshot"]
    initial_rules = snapshot_rule_states["initial_closed_snapshot"]
    final_rules = snapshot_rule_states["final_closed_snapshot"]
    if before_rules != reopened_rules or initial_rules != final_rules:
        raise ValueError("public_ingress_cutover snapshot state restoration is not exact")

    for label, expected_reachable in (
        ("initial_closed_probe", False),
        ("reopened_probe", True),
        ("final_closed_probe", False),
    ):
        probe = _load_json_object(by_label[label])
        legacy = probe.get("legacy_tcp")
        legacy = legacy if isinstance(legacy, dict) else {}
        if (
            probe.get("schema") != "costflow.public_ingress_probe.v1"
            or probe.get("terminal_status") != "passed"
            or probe.get("ready") is not True
            or probe.get("network_origin") != "external"
            or legacy.get("port") != 8443
            or legacy.get("reachable") is not expected_reachable
        ):
            raise ValueError(f"public_ingress_cutover {label} does not prove expected reachability")
        _validate_full_entry_smoke({"full_entry_smoke": probe.get("domain_https")})


def _validated_public_ingress_gate(
    payload: dict[str, Any], *, artifacts: list[dict[str, Any]]
) -> dict[str, Any]:
    raw = payload.get("public_ingress_cutover")
    gate = raw if isinstance(raw, dict) else {}
    if gate.get("schema") != "costflow.public_ingress_cutover.v1":
        raise ValueError("public_ingress_cutover gate schema is invalid")
    artifact_labels = {str(item["label"]) for item in artifacts}
    if artifact_labels != PUBLIC_INGRESS_ARTIFACT_LABELS:
        raise ValueError(
            "public_ingress_cutover artifact labels do not exactly bind the machine proof"
        )
    _validated_public_ingress_machine_proofs(artifacts)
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
        "provider_sequence_completed",
        "initial_close_unreachable",
        "reopen_reachable",
        "final_close_unreachable",
        "reopened_snapshot_matches_before",
        "final_closed_snapshot_matches_initial",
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


def _load_signed_build_evidence(
    path: Path,
    *,
    release_dir: Path,
    expected_source: dict[str, str],
    signer_thumbprint: str,
) -> tuple[dict[str, Any], dict[str, str]]:
    resolved = Path(path).resolve()
    root = Path(release_dir).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError("signed build manifest must be inside the release directory") from exc
    payload = _load_json_object(resolved)
    if payload.get("schema") != SIGNED_BUILD_SCHEMA:
        raise ValueError(f"signed build manifest schema must equal {SIGNED_BUILD_SCHEMA}")
    if payload.get("release_version") != "2.2.2":
        raise ValueError("signed build manifest release_version must equal 2.2.2")
    build_invocation_id = str(payload.get("build_invocation_id") or "").strip().lower()
    if re.fullmatch(r"[0-9a-f]{32}", build_invocation_id) is None:
        raise ValueError("signed build invocation id is invalid")
    binding = _normalized_release_binding(
        payload.get("binding"),
        label="signed build manifest binding",
        require_archive_file=True,
    )
    if binding["commit"] != expected_source["commit"]:
        raise ValueError("signed build manifest commit does not match prepared source")
    if binding["tree"] != expected_source["tree"]:
        raise ValueError("signed build manifest tree does not match prepared source")
    if binding["source_archive_sha256"] != expected_source["archive_sha256"]:
        raise ValueError("signed build manifest source archive does not match prepared source")
    signer = str(payload.get("signer_thumbprint") or "").strip().upper()
    if signer != signer_thumbprint:
        raise ValueError("signed build manifest signer does not match prepared signer")
    controlled = payload.get("controlled_release")
    controlled = controlled if isinstance(controlled, dict) else None
    if controlled is not None and (
        str(controlled.get("gate_head") or "").lower() != binding["commit"]
        or str(controlled.get("gate_tree") or "").lower() != binding["tree"]
        or controlled.get("successor_paths") != []
    ):
        raise ValueError("controlled release Gate is not same-H with an empty diff")
    business_evidence = payload.get("business_evidence")
    business_evidence = business_evidence if isinstance(business_evidence, dict) else {}
    scenario_descriptor = business_evidence.get("scenario")
    gate_descriptor = business_evidence.get("gate")
    if not isinstance(scenario_descriptor, dict) or not isinstance(gate_descriptor, dict):
        raise ValueError("signed build manifest BUSINESS evidence descriptors are missing")
    business_expected = binding
    if controlled is not None:
        declared_matrix = payload.get("required_pre_sign_evidence")
        declared_matrix = declared_matrix if isinstance(declared_matrix, dict) else {}
        business_terminal = declared_matrix.get("business_terminal")
        business_terminal = business_terminal if isinstance(business_terminal, dict) else {}
        business_expected = _normalized_release_binding(
            business_terminal.get("original_binding"),
            label="controlled release frozen BUSINESS binding",
        )
    verified_binding, verified_descriptors, verified_host_validation = _business_release_binding(
        Path(str(scenario_descriptor.get("path") or "")),
        Path(str(gate_descriptor.get("path") or "")),
        expected_commit=business_expected["commit"],
        expected_tree=business_expected["tree"],
    )
    if (
        verified_binding != business_expected
        or verified_descriptors != business_evidence
        or verified_host_validation != payload.get("business_host_validation")
    ):
        raise ValueError("signed build manifest BUSINESS evidence changed after signing")
    declared_pre_sign = payload.get("required_pre_sign_evidence")
    declared_pre_sign = declared_pre_sign if isinstance(declared_pre_sign, dict) else {}
    if set(declared_pre_sign) != set(PRE_SIGN_EVIDENCE_TYPES):
        raise ValueError("signed build manifest pre-sign evidence matrix is incomplete")
    verified_pre_sign: dict[str, Any] = {}
    for evidence_type in PRE_SIGN_EVIDENCE_TYPES:
        declared = declared_pre_sign.get(evidence_type)
        if not isinstance(declared, dict):
            raise ValueError(f"signed build manifest {evidence_type} descriptor is missing")
        if controlled is not None and evidence_type == "full_gate":
            actual = _load_controlled_full_gate(
                Path(str(declared.get("path") or "")), current_binding=binding
            )
        else:
            if controlled is not None:
                actual = _load_controlled_frozen_evidence(
                    Path(str(declared.get("path") or "")),
                    evidence_type=evidence_type,
                    business_evidence=business_evidence,
                    invariant_binding=business_expected,
                )
            else:
                actual = _load_prepared_gate_evidence(
                    Path(str(declared.get("path") or "")),
                    evidence_type=evidence_type,
                    release_binding=binding,
                    signed_build=payload,
                )
        if actual != declared:
            raise ValueError(f"signed build manifest {evidence_type} changed after signing")
        verified_pre_sign[evidence_type] = actual

    raw_artifacts = payload.get("artifacts")
    if not isinstance(raw_artifacts, list):
        raise ValueError("signed build manifest artifacts must be an array")
    if payload.get("asset_set_sha256") != _canonical_sha256(
        {
            "build_invocation_id": build_invocation_id,
            "artifacts": raw_artifacts,
        }
    ):
        raise ValueError("signed build immutable asset-set hash is invalid")
    artifacts: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_artifacts):
        if not isinstance(raw, dict):
            raise ValueError(f"signed build artifact[{index}] is not an object")
        label = str(raw.get("label") or "").strip()
        if not label or label in seen:
            raise ValueError("signed build artifact labels must be unique and non-empty")
        seen.add(label)
        expected_sha = _require_hex(
            raw.get("sha256"),
            64,
            field=f"signed_build.artifacts[{index}].sha256",
        )
        expected_size = raw.get("size")
        if (
            not isinstance(expected_size, int)
            or isinstance(expected_size, bool)
            or expected_size < 1
        ):
            raise ValueError(f"signed build {label} size is invalid")
        artifact_ref = str(raw.get("path") or "").strip()
        if label == "portable_exe":
            archive_ref, separator, member = artifact_ref.partition("::")
            if separator != "::" or member.replace("\\", "/") != "current/CostFlow.exe":
                raise ValueError("signed build portable_exe reference is invalid")
            archive_path = (root / archive_ref).resolve()
            try:
                archive_path.relative_to(root)
            except ValueError as exc:
                raise ValueError(
                    "signed build portable_exe archive escapes release directory"
                ) from exc
            try:
                with zipfile.ZipFile(archive_path) as archive:
                    portable_bytes = archive.read("current/CostFlow.exe")
                    actual_sha = hashlib.sha256(portable_bytes).hexdigest()
            except (OSError, KeyError, zipfile.BadZipFile) as exc:
                raise ValueError(f"signed build portable_exe is unreadable: {exc}") from exc
            artifact_path = f"{archive_path}::current/CostFlow.exe"
            artifact_size = len(portable_bytes)
        else:
            path_value = Path(artifact_ref)
            if path_value.is_absolute():
                raise ValueError(f"signed build {label} path must be relative")
            resolved_artifact = (root / path_value).resolve()
            try:
                resolved_artifact.relative_to(root)
            except ValueError as exc:
                raise ValueError(f"signed build {label} path escapes release directory") from exc
            if not resolved_artifact.is_file():
                raise ValueError(f"signed build {label} artifact is missing")
            actual_sha = _sha256(resolved_artifact)
            artifact_path = str(resolved_artifact)
            artifact_size = resolved_artifact.stat().st_size
        if actual_sha != expected_sha:
            raise ValueError(f"signed build {label} SHA-256 mismatch")
        if artifact_size != expected_size:
            raise ValueError(f"signed build {label} size mismatch")
        artifacts.append(
            {
                "label": label,
                "path": artifact_path,
                "size": artifact_size,
                "sha256": actual_sha,
            }
        )
    required = {
        "setup",
        "portable_zip",
        "portable_exe",
        "full_nupkg",
        "full_setup",
        "feed",
    }
    if controlled is not None:
        required |= {"delta_baseline_full_nupkg", "delta_nupkg"}
    if set(seen) != required:
        raise ValueError(
            f"signed build artifact matrix mismatch: missing={sorted(required - seen)}, "
            f"extra={sorted(seen - required)}"
        )
    controlled_descriptor = None
    if controlled is not None:
        inventory = controlled.get("candidate_action_inventory")
        inventory = inventory if isinstance(inventory, dict) else {}
        verified_inventory = _load_controlled_action_inventory(
            Path(str(inventory.get("path") or "")), current_binding=binding
        )
        if verified_inventory != inventory or controlled.get("action_count") != 41:
            raise ValueError("controlled release candidate action inventory changed")
        delta = controlled.get("delta")
        delta = delta if isinstance(delta, dict) else {}
        artifact_by_label = {row["label"]: row for row in artifacts}
        expected_delta = {
            "baseline_version": "2.2.1",
            "baseline_path": artifact_by_label["delta_baseline_full_nupkg"]["path"],
            "baseline_bytes": artifact_by_label["delta_baseline_full_nupkg"]["size"],
            "baseline_sha256": artifact_by_label["delta_baseline_full_nupkg"]["sha256"],
            "full_path": artifact_by_label["full_nupkg"]["path"],
            "full_bytes": artifact_by_label["full_nupkg"]["size"],
            "full_sha256": artifact_by_label["full_nupkg"]["sha256"],
            "package_path": artifact_by_label["delta_nupkg"]["path"],
            "package_bytes": artifact_by_label["delta_nupkg"]["size"],
            "package_sha256": artifact_by_label["delta_nupkg"]["sha256"],
            "feed_path": artifact_by_label["feed"]["path"],
            "feed_bytes": artifact_by_label["feed"]["size"],
            "feed_sha256": artifact_by_label["feed"]["sha256"],
            "feed_entry_verified": True,
        }
        for field in ("baseline_path", "full_path", "package_path", "feed_path"):
            expected_delta[field] = Path(str(expected_delta[field])).name
        if delta != expected_delta:
            raise ValueError("controlled release delta bytes/SHA/feed relation changed")
        controlled_descriptor = {**controlled, "candidate_action_inventory": verified_inventory}
    return (
        {
            "path": str(resolved),
            "size": resolved.stat().st_size,
            "sha256": _sha256(resolved),
            "schema": SIGNED_BUILD_SCHEMA,
            "evidence_type": "signed_build_manifest",
            "terminal_status": "passed",
            "source": binding,
            "signer_thumbprint": signer,
            "build_invocation_id": build_invocation_id,
            "asset_set_sha256": str(payload["asset_set_sha256"]),
            "business_evidence": verified_descriptors,
            "business_host_validation": verified_host_validation,
            "required_pre_sign_evidence": verified_pre_sign,
            "artifacts": artifacts,
            **({"controlled_release": controlled_descriptor} if controlled_descriptor else {}),
        },
        binding,
    )


def _load_signed_gui_acceptance(
    path: Path,
    *,
    release_binding: dict[str, str],
    signer_thumbprint: str,
    signed_build: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    resolved = Path(path).resolve()
    payload = _load_json_object(resolved)
    if payload.get("schema") != "costflow.signed_gui_acceptance.v1":
        raise ValueError("signed GUI acceptance schema is invalid")
    if payload.get("evidence_type") != "signed_gui_acceptance":
        raise ValueError("signed GUI acceptance evidence_type is invalid")
    if payload.get("release_version") != "2.2.2":
        raise ValueError("signed GUI acceptance release_version must equal 2.2.2")
    if payload.get("terminal_status") != "passed" or payload.get("ready") is not True:
        raise ValueError("signed GUI acceptance is not terminal passed")
    version_identity = _validated_signed_version_identity(payload)
    binding = _normalized_release_binding(
        payload.get("binding"),
        label="signed GUI acceptance binding",
    )
    if binding != release_binding:
        raise ValueError("signed GUI acceptance release binding mismatch")
    signer = str(payload.get("signer_thumbprint") or "").strip().upper()
    if signer != signer_thumbprint:
        raise ValueError("signed GUI acceptance signer mismatch")
    input_manifest = payload.get("input_manifest")
    input_manifest = input_manifest if isinstance(input_manifest, dict) else {}
    input_manifest_path = str(input_manifest.get("path") or "").strip()
    if (
        not input_manifest_path
        or input_manifest_path.replace("\\", "/").rsplit("/", 1)[-1]
        != Path(signed_build["path"]).name
    ):
        raise ValueError("signed GUI acceptance input manifest path mismatch")
    if str(input_manifest.get("sha256") or "").strip().lower() != signed_build["sha256"]:
        raise ValueError("signed GUI acceptance input manifest SHA-256 mismatch")
    launched = payload.get("launched_image")
    launched = launched if isinstance(launched, dict) else {}
    portable = next(
        (item for item in signed_build["artifacts"] if item.get("label") == "portable_exe"),
        {},
    )
    expected_image_sha = str(portable.get("sha256") or "")
    checks = {
        "pid": isinstance(launched.get("pid"), int) and int(launched["pid"]) > 0,
        "path": bool(str(launched.get("path") or "").strip()),
        "sha256": str(launched.get("sha256") or "").strip().lower() == expected_image_sha,
        "expected_sha256": str(launched.get("expected_sha256") or "").strip().lower()
        == expected_image_sha,
        "path_matches_installed": launched.get("path_matches_installed") is True,
        "hash_matches_signed_manifest": launched.get("hash_matches_signed_manifest") is True,
        "authenticode_status": launched.get("authenticode_status") == "Valid",
        "signer_thumbprint": str(launched.get("signer_thumbprint") or "").strip().upper()
        == signer_thumbprint,
        "signature_valid": launched.get("signature_valid") is True,
        "error": launched.get("error") in (None, ""),
    }
    failed = sorted(field for field, passed in checks.items() if not passed)
    if failed:
        raise ValueError(f"actual launched image receipt is invalid: {failed}")

    process_descriptor, process_receipt = _load_hashed_json_descriptor(
        payload.get("process_receipt"),
        label="signed GUI process receipt",
        base_dir=resolved.parent,
    )
    if (
        process_receipt.get("schema") != SIGNED_GUI_PROCESS_RECEIPT_SCHEMA
        or process_receipt.get("release_version") != "2.2.2"
        or process_receipt.get("ready") is not True
    ):
        raise ValueError("signed GUI process receipt identity is invalid")
    process_binding = _normalized_release_binding(
        process_receipt.get("binding"),
        label="signed GUI process receipt binding",
    )
    if process_binding != release_binding:
        raise ValueError("signed GUI process receipt release binding mismatch")
    challenge = str(process_receipt.get("challenge") or "").strip().lower()
    if (
        not re.fullmatch(r"[0-9a-f]{64}", challenge)
        or str(process_receipt.get("challenge_sha256") or "").strip().lower()
        != hashlib.sha256(challenge.encode("ascii")).hexdigest()
    ):
        raise ValueError("signed GUI process challenge is invalid")

    process = (
        process_receipt.get("process") if isinstance(process_receipt.get("process"), dict) else {}
    )
    if (
        process.get("frozen") is not True
        or process.get("pid") != launched.get("pid")
        or str(process.get("image_path") or "").strip().casefold()
        != str(launched.get("path") or "").strip().casefold()
        or str(process.get("image_sha256") or "").strip().lower() != expected_image_sha
    ):
        raise ValueError("signed GUI process image does not match the outer witness")

    controlled = signed_build.get("controlled_release")
    controlled = controlled if isinstance(controlled, dict) else None
    controlled_action_mappings: set[tuple[str, str, str]] | None = None
    execution_boundary = "uncontrolled"
    internal_product_driver = False
    if controlled is not None:
        controller = process_receipt.get("controller")
        controller = controller if isinstance(controller, dict) else {}
        execution_boundary = str(payload.get("execution_boundary") or "").strip()
        internal_product_driver = payload.get("internal_product_driver") is True
        if execution_boundary == "repository_external":
            if (
                payload.get("internal_product_driver") is not False
                or controller.get("schema") != "costflow.external_windows_ui_controller.v1"
                or controller.get("execution_boundary") != "repository_external"
                or controller.get("internal_product_driver") is not False
                or controller.get("pid") != process.get("pid")
                or str(controller.get("image_path") or "").strip().casefold()
                != str(process.get("image_path") or "").strip().casefold()
                or str(controller.get("image_sha256") or "").strip().lower()
                != expected_image_sha
            ):
                raise ValueError("controlled signed GUI external controller boundary is invalid")
        elif execution_boundary == "frozen_signed_release_acceptance":
            if payload.get("internal_product_driver") is not True or controller:
                raise ValueError("controlled signed GUI frozen internal boundary is invalid")
        else:
            raise ValueError("controlled signed GUI execution boundary is invalid")
        inventory = controlled.get("candidate_action_inventory")
        inventory = inventory if isinstance(inventory, dict) else {}
        inventory_payload = _load_json_object(Path(str(inventory.get("path") or "")))
        inventory_actions = inventory_payload.get("actions")
        inventory_actions = inventory_actions if isinstance(inventory_actions, list) else []
        controlled_action_mappings = {
            (
                str(row.get("receipt_id") or "").strip(),
                str(row.get("operation_id") or "").strip(),
                str(row.get("semantic_control_id") or "").strip(),
            )
            for row in inventory_actions
            if isinstance(row, dict)
        }
        if len(controlled_action_mappings) != 41:
            raise ValueError("controlled signed GUI action inventory is incomplete")

    plan = process_receipt.get("plan")
    plan = plan if isinstance(plan, dict) else {}
    plan_sha = str(plan.get("sha256") or "").strip().lower()
    if (
        not str(plan.get("path") or "").strip()
        or not isinstance(plan.get("size"), int)
        or isinstance(plan.get("size"), bool)
        or int(plan.get("size") or 0) < 1
        or not re.fullmatch(r"[0-9a-f]{64}", plan_sha)
    ):
        raise ValueError("signed GUI process plan descriptor is invalid")

    actions = process_receipt.get("actions")
    if not isinstance(actions, list) or not actions:
        raise ValueError("signed GUI process action receipts are missing")
    receipt_ids: set[str] = set()
    observed_action_mappings: set[tuple[str, str, str]] = set()
    categories: dict[str, set[str]] = {category: set() for category in SIGNED_GUI_INNER_MATRIX}
    for index, raw in enumerate(actions):
        row = raw if isinstance(raw, dict) else {}
        receipt_id = str(row.get("receipt_id") or "").strip()
        category = str(row.get("category") or "").strip()
        operation_id = str(row.get("operation_id") or "").strip()
        semantic_control_id = str(row.get("semantic_control_id") or "").strip()
        if (
            not receipt_id
            or receipt_id in receipt_ids
            or category not in categories
            or row.get("result") != "PASS"
            or not operation_id
            or not semantic_control_id
            or (
                (controlled is None or execution_boundary == "frozen_signed_release_acceptance")
                and int(row.get("signal_count") or 0) < 1
            )
        ):
            raise ValueError(f"signed GUI process action receipt is invalid: {index}")
        if controlled is not None and execution_boundary == "repository_external":
            observation_descriptor, observation = _load_hashed_json_descriptor(
                row.get("diagnostics_observation"),
                label=f"controlled signed GUI diagnostics observation {index}",
                base_dir=resolved.parent,
            )
            observation_state_sha = str(observation.get("observed_state_sha256") or "").lower()
            if (
                observation.get("schema") != "costflow.signed_gui_action_diagnostic.v1"
                or observation.get("terminal_status") != "passed"
                or observation.get("pid") != process.get("pid")
                or str(observation.get("image_sha256") or "").lower() != expected_image_sha
                or observation.get("operation_id") != operation_id
                or observation.get("semantic_control_id") != semantic_control_id
                or not re.fullmatch(r"[0-9a-f]{64}", observation_state_sha)
            ):
                raise ValueError(
                    f"controlled signed GUI diagnostics observation is invalid: {index}"
                )
            if row.get("diagnostics_observation") != observation_descriptor:
                raise ValueError(f"controlled signed GUI diagnostics descriptor changed: {index}")
        if controlled is not None:
            observed_action_mappings.add((receipt_id, operation_id, semantic_control_id))
        receipt_ids.add(receipt_id)
        categories[category].add(receipt_id)
    if (
        controlled_action_mappings is not None
        and observed_action_mappings != controlled_action_mappings
    ):
        raise ValueError("controlled signed GUI actions do not match the 41-action inventory")
    actions_sha = str(process_receipt.get("actions_sha256") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", actions_sha) or actions_sha != _canonical_sha256(actions):
        raise ValueError("signed GUI process action receipt hash mismatch")

    process_matrix = (
        process_receipt.get("matrix") if isinstance(process_receipt.get("matrix"), dict) else {}
    )
    if set(process_matrix) != set(SIGNED_GUI_INNER_MATRIX):
        raise ValueError("signed GUI process matrix is incomplete")
    for category in SIGNED_GUI_INNER_MATRIX:
        row = process_matrix.get(category)
        row = row if isinstance(row, dict) else {}
        required = row.get("required")
        passed = row.get("passed")
        if (
            row.get("ready") is not True
            or not isinstance(required, list)
            or not isinstance(passed, list)
            or len(required) != len(set(map(str, required)))
            or sorted(map(str, required)) != sorted(map(str, passed))
            or set(map(str, required)) != categories[category]
        ):
            raise ValueError(f"signed GUI process category is incomplete: {category}")

    response_payload = process_receipt.get("challenge_response_payload")
    expected_response_payload = {
        "challenge": challenge,
        "plan_sha256": plan_sha,
        "pid": process["pid"],
        "image_sha256": expected_image_sha,
        "actions_sha256": actions_sha,
    }
    if response_payload != expected_response_payload:
        raise ValueError("signed GUI challenge response payload mismatch")
    if str(process_receipt.get("challenge_response") or "").strip().lower() != (
        _canonical_sha256(expected_response_payload)
    ):
        raise ValueError("signed GUI challenge response mismatch")

    endpoint = (
        process_receipt.get("candidate_endpoint")
        if isinstance(process_receipt.get("candidate_endpoint"), dict)
        else {}
    )
    if endpoint.get("production") is not False or endpoint.get("environment") not in {
        "disposable",
        "isolated_staging",
    }:
        raise ValueError("signed GUI candidate endpoint is not disposable")
    for field in ("business_api_url", "supabase_url", "admin_api_url"):
        parsed = urlsplit(str(endpoint.get(field) or ""))
        if (
            parsed.scheme not in {"http", "https"}
            or str(parsed.hostname or "").casefold() not in {"127.0.0.1", "localhost", "::1"}
            or not parsed.port
        ):
            raise ValueError(f"signed GUI candidate endpoint is not loopback: {field}")
    if (
        str(endpoint.get("database_fingerprint") or "").strip().lower()
        != release_binding["database_fingerprint"]
    ):
        raise ValueError("signed GUI candidate database fingerprint mismatch")

    acceptance_checks = payload.get("checks")
    acceptance_checks = acceptance_checks if isinstance(acceptance_checks, dict) else {}
    high_risk_matrix = acceptance_checks.get("high_risk_matrix")
    high_risk_matrix = high_risk_matrix if isinstance(high_risk_matrix, dict) else {}
    if set(high_risk_matrix) != set(SIGNED_GUI_REQUIRED_MATRIX):
        raise ValueError("signed GUI high-risk matrix is incomplete")
    failed_high_risk = sorted(
        field for field in SIGNED_GUI_REQUIRED_MATRIX if high_risk_matrix.get(field) is not True
    )
    if failed_high_risk:
        raise ValueError(f"signed GUI high-risk matrix is not GREEN: {failed_high_risk}")
    for category in SIGNED_GUI_INNER_MATRIX:
        if high_risk_matrix.get(category) is not bool(process_matrix[category].get("ready")):
            raise ValueError(
                f"signed GUI high-risk matrix is not derived from process receipt: {category}"
            )
    startup_elapsed_ms = acceptance_checks.get("startup_elapsed_ms")
    if (
        not isinstance(startup_elapsed_ms, (int, float))
        or isinstance(startup_elapsed_ms, bool)
        or startup_elapsed_ms < 0
        or startup_elapsed_ms > 5_000
    ):
        raise ValueError("signed GUI lightweight performance receipt is invalid")
    descriptor = {
        "path": str(resolved),
        "size": resolved.stat().st_size,
        "sha256": _sha256(resolved),
        "schema": "costflow.signed_gui_acceptance.v1",
        "evidence_type": "signed_gui_acceptance",
        "terminal_status": "passed",
        "source": release_binding,
        "signer_thumbprint": signer,
        "version_identity": version_identity,
        "execution_boundary": execution_boundary,
        "internal_product_driver": internal_product_driver,
        "high_risk_matrix": dict(high_risk_matrix),
        "process_receipt": process_descriptor,
        "artifacts": [
            {
                "label": "signed_gui_acceptance",
                "path": str(resolved),
                "size": resolved.stat().st_size,
                "sha256": _sha256(resolved),
            },
            {
                "label": "signed_gui_process_receipt",
                **process_descriptor,
            },
        ],
    }
    launched_descriptor = {
        "path": str(resolved),
        "size": resolved.stat().st_size,
        "sha256": _sha256(resolved),
        "schema": "costflow.actual_launched_image.v1",
        "evidence_type": "actual_launched_image",
        "terminal_status": "passed",
        "source": release_binding,
        "launched_image": dict(launched),
        "artifacts": descriptor["artifacts"],
    }
    return descriptor, launched_descriptor


def build_phase8_final_evaluator(
    release_dir: Path,
    *,
    version: str,
    source_commit: str,
    source_tree: str,
    source_archive_sha256: str,
    signer_thumbprint: str,
    evidence_paths: dict[str, Path],
) -> dict[str, Any]:
    """Evaluate only the original Phase 8 terminal evidence matrix."""

    if str(version or "").strip() != "2.2.2":
        raise ValueError("Phase 8 evaluator version must equal 2.2.2")
    if set(evidence_paths) != set(PHASE8_FINAL_EVIDENCE_TYPES):
        missing = sorted(set(PHASE8_FINAL_EVIDENCE_TYPES) - set(evidence_paths))
        extra = sorted(set(evidence_paths) - set(PHASE8_FINAL_EVIDENCE_TYPES))
        raise ValueError(
            f"Phase 8 evaluator evidence matrix mismatch: missing={missing}, extra={extra}"
        )
    source = {
        "commit": _require_hex(source_commit, 40, field="source_commit"),
        "tree": _require_hex(source_tree, 40, field="source_tree"),
        "archive_sha256": _require_hex(
            source_archive_sha256,
            64,
            field="source_archive_sha256",
        ),
    }
    signer = _require_hex(signer_thumbprint, 40, field="signer_thumbprint").upper()
    signed_build, release_binding = _load_signed_build_evidence(
        evidence_paths["signed_build_manifest"],
        release_dir=release_dir,
        expected_source=source,
        signer_thumbprint=signer,
    )
    declared_pre_sign = signed_build["required_pre_sign_evidence"]
    if signed_build.get("controlled_release"):
        for evidence_type in PRE_SIGN_EVIDENCE_TYPES:
            if (
                Path(str(declared_pre_sign[evidence_type].get("path") or "")).resolve()
                != Path(evidence_paths[evidence_type]).resolve()
            ):
                raise ValueError(
                    f"Phase 8 controlled {evidence_type} path differs from the signed manifest"
                )
        verified_pre_sign = declared_pre_sign
    else:
        verified_pre_sign = {
            evidence_type: _load_prepared_gate_evidence(
                evidence_paths[evidence_type],
                evidence_type=evidence_type,
                release_binding=release_binding,
                signed_build=signed_build,
            )
            for evidence_type in PRE_SIGN_EVIDENCE_TYPES
        }
    if verified_pre_sign != declared_pre_sign:
        raise ValueError("Phase 8 evaluator pre-sign evidence differs from the signed manifest")
    signed_gui, actual_launched = _load_signed_gui_acceptance(
        evidence_paths["signed_gui_acceptance"],
        release_binding=release_binding,
        signer_thumbprint=signer,
        signed_build=signed_build,
    )
    if (
        Path(evidence_paths["actual_launched_image"]).resolve()
        != Path(evidence_paths["signed_gui_acceptance"]).resolve()
    ):
        raise ValueError(
            "Phase 8 actual image must be the launched-image receipt in signed GUI acceptance"
        )
    return {
        "schema": PHASE8_FINAL_EVALUATOR_SCHEMA,
        "release_version": "2.2.2",
        "terminal_status": "passed",
        "ready": True,
        "binding": release_binding,
        "signer_thumbprint": signer,
        "asset_set_sha256": signed_build["asset_set_sha256"],
        "evidence": {
            "business": {
                **signed_build["business_evidence"],
                "terminal": verified_pre_sign["business_terminal"],
            },
            "candidate_behavior": verified_pre_sign["candidate_behavior"],
            "full_cloud_authority": verified_pre_sign["full_cloud_authority"],
            "application_restore": verified_pre_sign["application_restore"],
            "current_source_performance": verified_pre_sign["current_source_performance"],
            "quality": verified_pre_sign["full_gate"],
            "signed_build": signed_build,
            "actual_image": actual_launched,
            "signed_gui_acceptance": signed_gui,
        },
    }


def _validated_post_promote(
    payload: dict[str, Any],
    *,
    artifact_labels: set[str],
) -> dict[str, Any]:
    required_artifacts = {
        "feed_readback",
        "min_client_floor_readback",
        "post_promote_host_update",
        "post_promote_sandbox_update",
    }
    if not required_artifacts <= artifact_labels:
        raise ValueError("post-promote evidence artifact matrix is incomplete")
    feed = payload.get("feed_readback")
    feed = feed if isinstance(feed, dict) else {}
    if (
        feed.get("release_version") != "2.2.2"
        or feed.get("cache_bypassed") is not True
        or feed.get("download_ready") is not True
        or not re.fullmatch(
            r"[0-9a-f]{64}",
            str(feed.get("sha256") or "").strip().lower(),
        )
    ):
        raise ValueError("post-promote feed readback is not ready for 2.2.2")
    floor = payload.get("min_client_floor")
    floor = floor if isinstance(floor, dict) else {}
    if floor != {
        "before": "2.2.1",
        "requested": "2.2.2",
        "remote_env_readback": "2.2.2",
        "business_api_readback": "2.2.2",
        "changed_after_feed_readback": True,
        "service_restart_readback": True,
    }:
        raise ValueError("post-promote MIN_CLIENT_VERSION floor was not raised/read back")
    matrix = payload.get("client_update_matrix")
    matrix = matrix if isinstance(matrix, dict) else {}
    if set(matrix) != {"host", "windows_sandbox"}:
        raise ValueError("post-promote client update matrix is incomplete")
    for context, raw in matrix.items():
        row = raw if isinstance(raw, dict) else {}
        if (
            row.get("ready") is not True
            or row.get("source") != "actual_production_feed"
            or row.get("installed_version") != "2.2.2"
            or row.get("signature_valid") is not True
            or row.get("launch_ready") is not True
            or row.get("login_ready") is not True
            or row.get("views_14_ready") is not True
            or not re.fullmatch(
                r"[0-9a-f]{64}",
                str(row.get("image_sha256") or "").strip().lower(),
            )
        ):
            raise ValueError(f"post-promote client update is not GREEN: {context}")
    if payload.get("production_smoke_ready") is not True:
        raise ValueError("post-promote production smoke is not GREEN")
    return {
        "feed_readback": dict(feed),
        "min_client_floor": dict(floor),
        "client_update_matrix": {
            context: dict(matrix[context]) for context in ("host", "windows_sandbox")
        },
        "production_smoke_ready": True,
    }


def _validated_deployed_source(
    payload: dict[str, Any],
    *,
    source: dict[str, str],
    artifacts: list[dict[str, Any]],
) -> dict[str, Any]:
    if payload.get("production_version") != "2.2.2":
        raise ValueError("production deployment version does not match release 2.2.2")
    backup = payload.get("production_prewrite_backup")
    backup = backup if isinstance(backup, dict) else {}
    backup_binding = _normalized_release_binding(
        backup.get("binding"),
        label="production pre-write backup binding",
    )
    if backup_binding != source:
        raise ValueError("production pre-write backup binding does not match release")
    raw_backups = backup.get("backups")
    raw_backups = raw_backups if isinstance(raw_backups, dict) else {}
    if set(raw_backups) != PRODUCTION_PREWRITE_BACKUP_COMPONENTS:
        raise ValueError("production pre-write backup component set is incomplete")
    for name, raw in raw_backups.items():
        item = raw if isinstance(raw, dict) else {}
        if (
            set(item) != {"reference", "bytes", "sha256", "readback_verified"}
            or not str(item.get("reference") or "").strip()
            or type(item.get("bytes")) is not int
            or item["bytes"] <= 0
            or not re.fullmatch(
                r"[0-9a-f]{64}",
                str(item.get("sha256") or "").strip().lower(),
            )
            or item.get("readback_verified") is not True
        ):
            raise ValueError(f"production pre-write backup component is invalid: {name}")
    backup_sha256 = _require_hex(
        backup.get("sha256"),
        64,
        field="production_prewrite_backup.sha256",
    )
    backup_artifacts = [
        item for item in artifacts if item.get("label") == "production_prewrite_backup"
    ]
    if (
        len(backup_artifacts) != 1
        or backup_artifacts[0]["sha256"] != backup_sha256
        or Path(str(backup.get("path") or "")).resolve()
        != Path(backup_artifacts[0]["path"]).resolve()
    ):
        raise ValueError("production pre-write backup artifact binding mismatch")
    backup_receipt = _load_json_object(Path(backup_artifacts[0]["path"]))
    if (
        backup_receipt.get("schema") != PRODUCTION_PREWRITE_BACKUP_SCHEMA
        or backup_receipt.get("release_version") != "2.2.2"
        or backup_receipt.get("ready") is not True
        or backup_receipt.get("backups") != raw_backups
        or _normalized_release_binding(
            backup_receipt.get("binding"),
            label="production pre-write backup artifact binding",
        )
        != source
        or not re.fullmatch(
            r"[0-9a-f]{64}",
            str(backup_receipt.get("production_identity_sha256") or "").strip().lower(),
        )
    ):
        raise ValueError("production pre-write backup artifact is not ready or bound")
    deployment = payload.get("deployment_readback")
    deployment = deployment if isinstance(deployment, dict) else {}
    migration = deployment.get("migration")
    migration = migration if isinstance(migration, dict) else {}
    expected_migration = _tracked_deploy_migration_expectations()
    expected_migrations = expected_migration["migrations"]
    observed_migrations = migration.get("migrations")
    observed_migrations = observed_migrations if isinstance(observed_migrations, list) else []
    if (
        migration.get("ordered_versions") != expected_migration["ordered_versions"]
        or len(observed_migrations) != len(expected_migrations)
        or any(
            not isinstance(observed, dict)
            or any(observed.get(key) != expected[key] for key in expected)
            for observed, expected in zip(
                observed_migrations,
                expected_migrations,
                strict=True,
            )
        )
        or migration.get("ledger_readback_sha256") != expected_migration["ledger_readback_sha256"]
        or migration.get("schema_identity_count") != expected_migration["schema_identity_count"]
        or migration.get("schema_identity_sha256") != expected_migration["schema_identity_sha256"]
        or migration.get("generated_expression_sha256")
        != expected_migration["generated_expression_sha256"]
        or migration.get("index_definition_sha256") != expected_migration["index_definition_sha256"]
        or migration.get("verified") is not True
    ):
        raise ValueError("production migration 042+043 ledger/schema readback is not GREEN")
    vendor_upgrade = deployment.get("vendor_match_key_upgrade")
    vendor_upgrade = vendor_upgrade if isinstance(vendor_upgrade, dict) else {}
    for stage in ("before_restart", "after_restart"):
        upgrade = vendor_upgrade.get(stage)
        upgrade = upgrade if isinstance(upgrade, dict) else {}
        coverage = upgrade.get("resolution_coverage")
        coverage = coverage if isinstance(coverage, dict) else {}
        if (
            upgrade.get("schema") != "costflow.vendor_match_key_upgrade.v1"
            or upgrade.get("algorithm") != "python.str.casefold.v1"
            or upgrade.get("verified") is not True
            or upgrade.get("remaining_null_count") != 0
            or upgrade.get("mismatch_count") != 0
            or coverage.get("authority") != "active_leaf_source_identity"
            or coverage.get("verified") is not True
            or coverage.get("active_identity_count") != coverage.get("current_resolution_count")
            or any(
                coverage.get(key) != 0
                for key in (
                    "missing_resolution_count",
                    "duplicate_resolution_count",
                    "stale_batch_count",
                    "stale_revision_count",
                    "missing_match_key_count",
                )
            )
        ):
            raise ValueError(f"production vendor resolution upgrade is not GREEN: {stage}")
    receipts = deployment.get("command_receipts")
    receipts = receipts if isinstance(receipts, list) else []
    required_receipt_stages = (
        "verify:compose",
        "migration:apply-042-043",
        "migration:ledger-readback",
        "migration:schema-readback",
        "deploy:build",
        "deploy:quiesce-business-api",
        "upgrade:vendor-match-keys",
        "deploy:restart",
        "readback:vendor-match-keys",
        "readback:release-binding",
        "readback:containers",
    )
    observed_receipt_stages = [
        str(item.get("stage") or "") if isinstance(item, dict) else "" for item in receipts
    ]
    if observed_receipt_stages != list(required_receipt_stages):
        raise ValueError("production deploy command receipt sequence is not exact")
    expected_command_hashes = expected_migration["command_sha256"]
    for stage, receipt in zip(required_receipt_stages, receipts, strict=True):
        if (
            not isinstance(receipt, dict)
            or receipt.get("exit_code") != 0
            or not re.fullmatch(
                r"[0-9a-f]{64}",
                str(receipt.get("command_sha256") or "").strip().lower(),
            )
            or (
                stage in expected_command_hashes
                and receipt.get("command_sha256") != expected_command_hashes[stage]
            )
        ):
            raise ValueError(f"production migration command receipt is not GREEN: {stage}")
    return {
        "production_version": "2.2.2",
        "production_prewrite_backup_sha256": backup_sha256,
        "production_migration": dict(migration),
    }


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
        raise ValueError(f"{evidence_type} evidence schema must equal {RELEASE_EVIDENCE_SCHEMA}")
    if payload.get("evidence_type") != evidence_type:
        raise ValueError(f"{evidence_type} evidence type does not match")
    if payload.get("release_version") != "2.2.2":
        raise ValueError(f"{evidence_type} evidence release_version must equal 2.2.2")
    if payload.get("terminal_status") != "passed" or payload.get("ready") is not True:
        raise ValueError(f"{evidence_type} evidence is not terminal passed")
    binding = payload.get("binding")
    binding = binding if isinstance(binding, dict) else {}
    if "release_version" in source:
        normalized_binding = _normalized_release_binding(
            binding,
            label=f"{evidence_type} evidence binding",
        )
        if normalized_binding != source:
            raise ValueError(f"{evidence_type} evidence binding does not match release")
    else:
        expected_source = {
            "commit": source["commit"],
            "tree": source["tree"],
            "source_archive_sha256": source["archive_sha256"],
        }
        actual_source = {
            field: str(binding.get(field) or "").strip().lower() for field in expected_source
        }
        if actual_source != expected_source:
            raise ValueError(f"{evidence_type} evidence binding does not match source")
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
            raise ValueError(f"{evidence_type} artifact[{index}] file is missing: {artifact_path}")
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
    elif evidence_type == "focused_static":
        receipts = payload.get("command_receipts")
        required_stages = {
            "focused_pytest",
            "ruff_check",
            "ruff_format_check",
            "compileall",
            "gen_docs_check",
            "git_diff_check",
        }
        if (
            not isinstance(receipts, list)
            or len(receipts) != len(required_stages)
            or {
                str(receipt.get("stage") or "")
                for receipt in receipts
                if isinstance(receipt, Mapping)
            }
            != required_stages
        ):
            raise ValueError("focused_static command receipt matrix is incomplete")
        for receipt in receipts:
            if not isinstance(receipt, Mapping):
                raise ValueError("focused_static command receipt is not an object")
            argv = receipt.get("argv")
            if not isinstance(argv, list) or not all(
                isinstance(value, str) and value for value in argv
            ):
                raise ValueError("focused_static command receipt is invalid or RED")
            python_command = Path(argv[0]).resolve() == Path(sys.executable).resolve()
            if python_command and argv[1:4] == ["-m", "pytest", "-q"]:
                expected_stage = "focused_pytest"
                targets = argv[4:]
                valid_targets = bool(targets) and all(
                    (ROOT / target.split("::", 1)[0]).resolve().is_file()
                    and ROOT in (ROOT / target.split("::", 1)[0]).resolve().parents
                    for target in targets
                )
            elif python_command and argv[1:4] == ["-m", "ruff", "check"]:
                expected_stage = "ruff_check"
                targets = argv[4:]
                valid_targets = bool(targets) and all(
                    not target.startswith("-")
                    and (ROOT / target).resolve().exists()
                    and (
                        (ROOT / target).resolve() == ROOT
                        or ROOT in (ROOT / target).resolve().parents
                    )
                    for target in targets
                )
            elif python_command and argv[1:5] == ["-m", "ruff", "format", "--check"]:
                expected_stage = "ruff_format_check"
                targets = argv[5:]
                valid_targets = bool(targets) and all(
                    not target.startswith("-")
                    and (ROOT / target).resolve().exists()
                    and (
                        (ROOT / target).resolve() == ROOT
                        or ROOT in (ROOT / target).resolve().parents
                    )
                    for target in targets
                )
            elif python_command and argv[1:5] == ["-m", "compileall", "-q", "-f"]:
                expected_stage = "compileall"
                targets = argv[5:]
                valid_targets = bool(targets) and all(
                    not target.startswith("-")
                    and (ROOT / target).resolve().exists()
                    and (
                        (ROOT / target).resolve() == ROOT
                        or ROOT in (ROOT / target).resolve().parents
                    )
                    for target in targets
                )
            elif python_command and argv[1:] == ["scripts/gen_docs.py", "--check"]:
                expected_stage = "gen_docs_check"
                valid_targets = True
            elif argv == ["git", "diff", "--check"]:
                expected_stage = "git_diff_check"
                valid_targets = True
            else:
                expected_stage = ""
                valid_targets = False
            if (
                not valid_targets
                or receipt.get("stage") != expected_stage
                or receipt.get("tool") != Path(argv[0]).name
                or not isinstance(receipt.get("exit_code"), int)
                or isinstance(receipt.get("exit_code"), bool)
                or receipt.get("exit_code") != 0
                or receipt.get("argv_sha256")
                != hashlib.sha256(
                    json.dumps(
                        argv,
                        ensure_ascii=False,
                        sort_keys=False,
                        separators=(",", ":"),
                    ).encode("utf-8")
                ).hexdigest()
                or not isinstance(receipt.get("stdout_bytes"), int)
                or isinstance(receipt.get("stdout_bytes"), bool)
                or not isinstance(receipt.get("stderr_bytes"), int)
                or isinstance(receipt.get("stderr_bytes"), bool)
                or int(receipt["stdout_bytes"]) < 0
                or int(receipt["stderr_bytes"]) < 0
                or re.fullmatch(r"[0-9a-f]{64}", str(receipt.get("stdout_sha256") or "")) is None
                or re.fullmatch(r"[0-9a-f]{64}", str(receipt.get("stderr_sha256") or "")) is None
            ):
                raise ValueError("focused_static command receipt is invalid or RED")
        extras["command_receipts"] = [dict(receipt) for receipt in receipts]
    elif evidence_type == "production_smoke":
        extras["production_smoke"] = _validated_production_smoke(
            payload,
            artifacts=artifacts,
        )
    elif evidence_type == "public_ingress_cutover":
        extras["public_ingress_cutover"] = _validated_public_ingress_gate(
            payload,
            artifacts=artifacts,
        )
    elif evidence_type == "deployed_source":
        extras["deployed_source"] = _validated_deployed_source(
            payload,
            source=source,
            artifacts=artifacts,
        )
    elif evidence_type == POST_PROMOTE_EVIDENCE_TYPE:
        extras["post_promote"] = _validated_post_promote(
            payload,
            artifact_labels={str(item["label"]) for item in artifacts},
        )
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


def _direct_evidence_descriptor(
    path: Path,
    *,
    evidence_type: str,
    schema: str,
    release_binding: dict[str, str],
) -> dict[str, Any]:
    resolved = Path(path).resolve()
    artifact = {
        "label": evidence_type,
        "path": str(resolved),
        "size": resolved.stat().st_size,
        "sha256": _sha256(resolved),
    }
    return {
        "path": str(resolved),
        "size": resolved.stat().st_size,
        "sha256": artifact["sha256"],
        "schema": schema,
        "evidence_type": evidence_type,
        "terminal_status": "passed",
        "source": dict(release_binding),
        "artifacts": [artifact],
    }


def _load_application_restore_gate(
    path: Path,
    *,
    release_binding: dict[str, str],
    business_evidence: dict[str, Any],
    business_host_validation: dict[str, Any],
) -> dict[str, Any]:
    resolved = Path(path).resolve()
    payload = _load_json_object(resolved)
    if payload.get("schema") == RELEASE_EVIDENCE_SCHEMA:
        raise ValueError("application restore must be the original complete-binding gate artifact")
    if (
        payload.get("schema_version") != 1
        or payload.get("evidence_type") != "costflow.application_restore_gate.v1"
        or payload.get("status") != "passed"
        or payload.get("ready") is not True
    ):
        raise ValueError("application restore evidence is not passed")
    if (
        _normalized_release_binding(
            payload.get("binding"),
            label="application restore binding",
            require_archive_file=True,
        )
        != release_binding
    ):
        raise ValueError("application restore release binding mismatch")
    if payload.get("business_evidence") != business_evidence:
        raise ValueError("application restore BUSINESS evidence binding mismatch")
    if payload.get("business_host_validation") != business_host_validation:
        raise ValueError("application restore BUSINESS host validation mismatch")
    checks = payload.get("checks")
    expected_checks = {
        "business_verify_passed",
        "migration_rollback_succeeded",
        "migration_reapply_succeeded",
        "migration_contract_pairs_equal",
        "same_instance",
    }
    if (
        not isinstance(checks, dict)
        or set(checks) != expected_checks
        or any(checks.get(key) is not True for key in expected_checks)
    ):
        raise ValueError("application restore checks are incomplete")
    raw_artifacts = payload.get("artifacts")
    expected_artifacts = {"business_verify", "migration_rollback_reapply"}
    if not isinstance(raw_artifacts, dict) or set(raw_artifacts) != expected_artifacts:
        raise ValueError("application restore child artifact matrix is incomplete")
    child_artifacts: list[dict[str, Any]] = []
    seen_paths: set[Path] = {resolved}
    for label in sorted(expected_artifacts):
        raw = raw_artifacts.get(label)
        if not isinstance(raw, dict):
            raise ValueError(f"application restore {label} artifact is invalid")
        path_text = str(raw.get("path") or "").strip()
        path_ref = Path(path_text)
        if not path_text or path_ref.is_absolute() or path_ref.name != path_text:
            raise ValueError(f"application restore {label} artifact path is invalid")
        artifact_path = (resolved.parent / path_ref).resolve()
        if artifact_path in seen_paths or not artifact_path.is_file():
            raise ValueError(f"application restore {label} artifact is missing or aliased")
        seen_paths.add(artifact_path)
        expected_sha = _require_hex(
            raw.get("sha256"),
            64,
            field=f"application_restore.{label}.sha256",
        )
        if raw.get("bytes") != artifact_path.stat().st_size:
            raise ValueError(f"application restore {label} artifact size mismatch")
        actual_sha = _sha256(artifact_path)
        if actual_sha != expected_sha:
            raise ValueError(f"application restore {label} artifact SHA-256 mismatch")
        child_artifacts.append(
            {
                "label": label,
                "path": str(artifact_path),
                "size": artifact_path.stat().st_size,
                "sha256": actual_sha,
            }
        )
    descriptor = _direct_evidence_descriptor(
        resolved,
        evidence_type="application_restore",
        schema="costflow.application_restore_gate.v1",
        release_binding=release_binding,
    )
    descriptor["artifacts"].extend(child_artifacts)
    return descriptor


def _load_local_dump_restore_receipt(
    path: Path,
    *,
    release_binding: dict[str, str],
    application_restore: dict[str, Any],
) -> dict[str, Any]:
    resolved = Path(path).resolve()
    payload = _load_json_object(resolved)
    if (
        payload.get("schema_version") != 1
        or payload.get("mode") != "apply"
        or payload.get("status") != "passed"
        or payload.get("production_touched") is not False
        or "error_code" in payload
    ):
        raise ValueError("local dump restore receipt is not a passed disposable restore")
    raw_binding = payload.get("binding")
    raw_binding = raw_binding if isinstance(raw_binding, dict) else {}
    expected_binding = {
        "release_version": "2.2.2",
        "commit": release_binding["commit"],
        "tree": release_binding["tree"],
        "source_archive_sha256": release_binding["source_archive_sha256"],
        "canonical_snapshot_sha256": release_binding["canonical_snapshot_sha256"],
        "active_source_count": 30_685,
    }
    if raw_binding != expected_binding:
        raise ValueError("local dump restore release/snapshot binding mismatch")

    dump = payload.get("dump")
    dump = dump if isinstance(dump, dict) else {}
    dump_path = Path(str(dump.get("path") or "")).resolve()
    expected_dump_sha = _require_hex(
        dump.get("expected_sha256"),
        64,
        field="local_dump_restore.dump.expected_sha256",
    )
    if (
        not dump_path.is_file()
        or dump.get("bytes") != dump_path.stat().st_size
        or dump.get("actual_sha256") != expected_dump_sha
        or _sha256(dump_path) != expected_dump_sha
    ):
        raise ValueError("local dump restore candidate dump descriptor mismatch")

    image = payload.get("image")
    image = image if isinstance(image, dict) else {}
    image_ref = str(image.get("reference") or "")
    image_digest = _require_hex(
        image.get("expected_digest"),
        64,
        field="local_dump_restore.image.expected_digest",
    )
    repo_digests = image.get("repo_digests")
    if (
        image.get("provenance_verified") is not True
        or not image_ref.endswith(f"@sha256:{image_digest}")
        or not isinstance(repo_digests, list)
        or image_ref not in repo_digests
        or re.fullmatch(
            r"sha256:[0-9a-f]{64}",
            str(image.get("local_image_id") or ""),
        )
        is None
    ):
        raise ValueError("local dump restore immutable image proof is incomplete")

    container = payload.get("container")
    container = container if isinstance(container, dict) else {}
    if (
        container.get("ownership_verified") is not True
        or container.get("host") != "127.0.0.1"
        or container.get("loopback_binding") != "127.0.0.1::5432"
        or not isinstance(container.get("port"), int)
        or isinstance(container.get("port"), bool)
        or container.get("port", 0) < 1
        or re.fullmatch(r"[0-9a-f]{64}", str(container.get("id") or "")) is None
        or not str(container.get("run_id") or "")
        or not str(container.get("name") or "").startswith("costflow-restore-")
    ):
        raise ValueError("local dump restore disposable container proof is incomplete")

    restore = payload.get("restore")
    restore = restore if isinstance(restore, dict) else {}
    if (
        restore.get("returncode") != 0
        or restore.get("executor_role") != "supabase_admin"
        or restore.get("platform_event_triggers_disabled") != 0
    ):
        raise ValueError("local dump restore execution proof is incomplete")
    verification = payload.get("verification")
    verification = verification if isinstance(verification, dict) else {}
    if (
        verification.get("requested") is not True
        or verification.get("status") != "passed"
        or verification.get("returncode") != 0
        or verification.get("artifact_bytes") != application_restore.get("size")
        or verification.get("artifact_sha256") != application_restore.get("sha256")
    ):
        raise ValueError("local dump restore application verification link mismatch")
    cleanup = payload.get("cleanup")
    cleanup = cleanup if isinstance(cleanup, dict) else {}
    if cleanup.get("status") != "passed" or cleanup.get("returncode") != 0:
        raise ValueError("local dump restore cleanup proof is incomplete")
    return {
        **_direct_evidence_descriptor(
            resolved,
            evidence_type="local_dump_restore",
            schema="costflow.local_dump_restore.v1",
            release_binding=release_binding,
        ),
        "dump": _artifact_descriptor(dump_path),
        "image": {
            "reference": image_ref,
            "expected_digest": image_digest,
            "local_image_id": image["local_image_id"],
        },
        "container": {
            "run_id": container["run_id"],
            "name": container["name"],
            "id": container["id"],
            "host": "127.0.0.1",
            "port": container["port"],
            "ownership_verified": True,
        },
        "cleanup": {"status": "passed", "returncode": 0},
        "application_restore_sha256": application_restore["sha256"],
    }


def _load_prepared_gate_evidence(
    path: Path,
    *,
    evidence_type: str,
    release_binding: dict[str, str],
    signed_build: dict[str, Any],
) -> dict[str, Any]:
    resolved = Path(path).resolve()
    payload = _load_json_object(resolved)
    if evidence_type == "application_restore":
        return _load_application_restore_gate(
            resolved,
            release_binding=release_binding,
            business_evidence=dict(signed_build.get("business_evidence") or {}),
            business_host_validation=dict(signed_build.get("business_host_validation") or {}),
        )
    if payload.get("schema") == RELEASE_EVIDENCE_SCHEMA:
        if evidence_type in PRE_SIGN_EVIDENCE_TYPES:
            raise ValueError(
                f"{evidence_type} must be the original same-H gate artifact before signing"
            )
        return _load_bound_evidence(
            resolved,
            evidence_type=evidence_type,
            source=release_binding,
        )
    if evidence_type == "business_terminal":
        if (
            payload.get("gate") != "BUSINESS_SEMANTIC_PARITY_GATE"
            or payload.get("ready") is not True
        ):
            raise ValueError("BUSINESS terminal evidence is not GREEN")
        if (
            _normalized_release_binding(
                payload.get("release_identity"),
                label="BUSINESS terminal evidence release_identity",
            )
            != release_binding
        ):
            raise ValueError("BUSINESS terminal evidence release binding mismatch")
        expected_gate = signed_build.get("business_evidence", {}).get("gate", {})
        if Path(str(expected_gate.get("path") or "")).resolve() != resolved or str(
            expected_gate.get("sha256") or ""
        ) != _sha256(resolved):
            raise ValueError("BUSINESS terminal evidence is not the signed-build Gate")
        schema = "costflow.business_terminal.v1"
    elif evidence_type == "candidate_behavior":
        if (
            payload.get("schema") != "costflow.product_candidate_behavior.report.v1"
            or payload.get("gate_name") != "PRODUCT_CANDIDATE_BEHAVIOR_GATE"
            or payload.get("evidence_type") != "candidate_behavior"
            or payload.get("evidence_phase") != "candidate_behavior"
            or payload.get("release_version") != "2.2.2"
            or payload.get("status") != "GREEN"
            or payload.get("candidate_behavior_ready") is not True
            or payload.get("ready") is not True
        ):
            raise ValueError("candidate_behavior evidence is not GREEN")
        if (
            _normalized_release_binding(
                payload.get("release_binding"),
                label="candidate_behavior release_binding",
            )
            != release_binding
        ):
            raise ValueError("candidate_behavior release binding mismatch")
        candidate_business = payload.get("business_evidence")
        candidate_business = candidate_business if isinstance(candidate_business, dict) else {}
        signed_business = signed_build.get("business_evidence")
        signed_business = signed_business if isinstance(signed_business, dict) else {}
        for label in ("scenario", "gate"):
            candidate_descriptor = candidate_business.get(label)
            signed_descriptor = signed_business.get(label)
            if not isinstance(candidate_descriptor, dict) or not isinstance(
                signed_descriptor, dict
            ):
                raise ValueError(f"candidate_behavior BUSINESS {label} descriptor is missing")
            if (
                Path(str(candidate_descriptor.get("path") or "")).resolve()
                != Path(str(signed_descriptor.get("path") or "")).resolve()
                or str(candidate_descriptor.get("sha256") or "").strip().lower()
                != str(signed_descriptor.get("sha256") or "").strip().lower()
            ):
                raise ValueError(f"candidate_behavior BUSINESS {label} binding mismatch")
        schema = str(payload["schema"])
    elif evidence_type == "full_cloud_authority":
        if (
            payload.get("schema") != "costflow.full_cloud_authority_terminal.v1"
            or payload.get("ready") is not True
            or payload.get("terminal_status") != "passed"
        ):
            raise ValueError("FULL-CLOUD authority evidence is not terminal passed")
        raw_binding = payload.get("binding")
        raw_binding = raw_binding if isinstance(raw_binding, dict) else {}
        if (
            _normalized_release_binding(
                raw_binding,
                label="FULL-CLOUD authority binding",
            )
            != release_binding
        ):
            raise ValueError("FULL-CLOUD authority release binding mismatch")
        if int(raw_binding.get("canonical_snapshot_row_count") or 0) != 30_685:
            raise ValueError("FULL-CLOUD authority snapshot row count must equal 30685")
        sections = payload.get("sections")
        sections = sections if isinstance(sections, dict) else {}
        runtime_counters = sections.get("runtime_authority_counters")
        runtime_counters = runtime_counters if isinstance(runtime_counters, dict) else {}
        shipping = sections.get("shipping_reachability")
        shipping = shipping if isinstance(shipping, dict) else {}
        expected_excludes = [
            "costflow.recovery",
            "costflow.services.cost_code_override_service",
            "costflow.services.local_rescue_service",
            "costflow.services.reconcile",
            "costflow.services.sync_driver",
            "costflow.services.sync_engine",
            "costflow.views.conflict_inbox_dialog",
            "costflow.views.dead_queue_dialog",
            "costflow.views.local_rescue_dialog",
            "costflow.views.reconcile_dialog",
        ]
        spec_path = (ROOT / "CostFlow.spec").resolve()
        spec = shipping.get("spec")
        spec = spec if isinstance(spec, dict) else {}
        if (
            runtime_counters.get("passed") is not True
            or runtime_counters.get("sync_engine_calls") != 0
            or runtime_counters.get("local_compute_calls") != 0
            or runtime_counters.get("sync_queue_rows") != 0
            or re.fullmatch(
                r"[0-9a-f]{64}",
                str(runtime_counters.get("trace_sha256") or "").strip().lower(),
            )
            is None
        ):
            raise ValueError("FULL-CLOUD runtime authority counters are not zero/GREEN")
        if (
            shipping.get("passed") is not True
            or shipping.get("excluded_modules") != expected_excludes
            or shipping.get("collect_submodules_filter_bound") is not True
            or shipping.get("analysis_excludes_bound") is not True
            or shipping.get("sync_engine_shipping_reachable") is not False
            or shipping.get("local_authority_shipping_reachable") is not False
            or Path(str(spec.get("path") or "")).resolve() != spec_path
            or spec.get("bytes") != spec_path.stat().st_size
            or str(spec.get("sha256") or "").strip().lower() != _sha256(spec_path)
        ):
            raise ValueError("FULL-CLOUD shipping reachability is not GREEN")
        machine_artifacts = payload.get("artifacts")
        machine_artifacts = machine_artifacts if isinstance(machine_artifacts, dict) else {}
        for section_name, expected_section in (
            ("runtime_authority_counters", runtime_counters),
            ("shipping_reachability", shipping),
        ):
            descriptor = machine_artifacts.get(section_name)
            descriptor = descriptor if isinstance(descriptor, dict) else {}
            machine_path = Path(str(descriptor.get("path") or "")).resolve()
            if (
                descriptor.get("label") != section_name
                or not machine_path.is_file()
                or str(descriptor.get("sha256") or "").strip().lower() != _sha256(machine_path)
            ):
                raise ValueError(f"FULL-CLOUD {section_name} machine artifact is invalid")
            machine = _load_json_object(machine_path)
            if (
                machine.get("schema") != "costflow.staging_machine_evidence.v1"
                or machine.get("evidence_type") != section_name
                or machine.get("release_version") != "2.2.2"
                or machine.get("terminal_status") != "passed"
                or machine.get("ready") is not True
                or machine.get("binding") != raw_binding
                or machine.get("section") != expected_section
            ):
                raise ValueError(f"FULL-CLOUD {section_name} machine artifact drifted")
        schema = str(payload["schema"])
    elif evidence_type == "current_source_performance":
        if (
            payload.get("schema") != "costflow.current_source_performance.v1"
            or payload.get("evidence_type") != "current_source_performance"
            or payload.get("release_version") != "2.2.2"
            or payload.get("ready") is not True
            or payload.get("blocking_failures") not in ([], None)
        ):
            raise ValueError("current_source_performance evidence is not GREEN")
        raw_receipt_failures = revalidate_current_source_performance_receipts(payload)
        if raw_receipt_failures:
            raise ValueError(
                "current_source_performance raw receipts are missing, "
                "tampered, or RED: " + "; ".join(raw_receipt_failures)
            )
        if (
            _normalized_release_binding(
                payload.get("binding"),
                label="current_source_performance binding",
            )
            != release_binding
        ):
            raise ValueError("current_source_performance release binding mismatch")
        performance_business = payload.get("business_evidence")
        performance_business = (
            performance_business if isinstance(performance_business, dict) else {}
        )
        signed_business = signed_build.get("business_evidence")
        signed_business = signed_business if isinstance(signed_business, dict) else {}
        for label in ("scenario", "gate"):
            actual = performance_business.get(label)
            expected = signed_business.get(label)
            if not isinstance(actual, dict) or not isinstance(expected, dict):
                raise ValueError(
                    f"current_source_performance BUSINESS {label} descriptor is missing"
                )
            if (
                Path(str(actual.get("path") or "")).resolve()
                != Path(str(expected.get("path") or "")).resolve()
                or str(actual.get("sha256") or "").strip().lower()
                != str(expected.get("sha256") or "").strip().lower()
            ):
                raise ValueError(f"current_source_performance BUSINESS {label} binding mismatch")
        schema = str(payload["schema"])
    elif evidence_type == "full_gate":
        command_receipts = payload.get("commands")
        command_receipts = command_receipts if isinstance(command_receipts, list) else []
        commands_valid = bool(command_receipts) and all(
            isinstance(receipt, dict)
            and set(receipt)
            == {
                "command",
                "arguments",
                "exit_code",
                "advisory",
            }
            and bool(str(receipt.get("command") or ""))
            and isinstance(receipt.get("arguments"), list)
            and type(receipt.get("exit_code")) is int
            and type(receipt.get("advisory")) is bool
            and (receipt.get("advisory") is True or receipt.get("exit_code") == 0)
            for receipt in command_receipts
        )
        pytest_receipts = [
            receipt
            for receipt in command_receipts
            if isinstance(receipt, dict)
            and receipt.get("command") == "python"
            and isinstance(receipt.get("arguments"), list)
            and receipt["arguments"][:2] == ["-m", "pytest"]
        ]
        if (
            payload.get("schema") != "costflow.full_quality_gate.v1"
            or payload.get("ready") is not True
            or payload.get("terminal_status") != "passed"
            or payload.get("worktree_clean") is not True
            or not commands_valid
            or len(pytest_receipts) != 1
            or pytest_receipts[0].get("exit_code") != 0
            or pytest_receipts[0].get("advisory") is not False
        ):
            raise ValueError("full quality gate evidence is not terminal passed")
        if (
            _normalized_release_binding(
                payload.get("binding"),
                label="full quality gate binding",
            )
            != release_binding
        ):
            raise ValueError("full quality gate release binding mismatch")
        schema = str(payload["schema"])
    else:
        raise ValueError(f"{evidence_type} evidence schema must equal {RELEASE_EVIDENCE_SCHEMA}")
    descriptor = _direct_evidence_descriptor(
        resolved,
        evidence_type=evidence_type,
        schema=schema,
        release_binding=release_binding,
    )
    if evidence_type == "current_source_performance":
        receipts = payload.get("receipts")
        receipts = receipts if isinstance(receipts, dict) else {}
        qt_client = receipts.get("qt_client")
        qt_client = qt_client if isinstance(qt_client, dict) else {}
        descriptor["event_loop_contract"] = qt_client.get("event_loop_contract")
    return descriptor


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
            f"prepared evidence matrix mismatch: missing={missing_evidence}, extra={extra_evidence}"
        )
    signed_build, release_binding = _load_signed_build_evidence(
        evidence_paths["signed_build_manifest"],
        release_dir=root,
        expected_source=source,
        signer_thumbprint=signer,
    )
    evidence = {
        evidence_type: _load_prepared_gate_evidence(
            evidence_paths[evidence_type],
            evidence_type=evidence_type,
            release_binding=release_binding,
            signed_build=signed_build,
        )
        for evidence_type in GENERIC_PREPARED_EVIDENCE_TYPES
    }
    signed_pre_sign = signed_build.get("required_pre_sign_evidence")
    signed_pre_sign = signed_pre_sign if isinstance(signed_pre_sign, dict) else {}
    for evidence_type in PRE_SIGN_EVIDENCE_TYPES:
        if evidence.get(evidence_type) != signed_pre_sign.get(evidence_type):
            raise ValueError(
                f"{evidence_type} prepared evidence is not the gate bound before signing"
            )
    signed_gui, actual_launched = _load_signed_gui_acceptance(
        evidence_paths["signed_gui_acceptance"],
        release_binding=release_binding,
        signer_thumbprint=signer,
        signed_build=signed_build,
    )
    if (
        Path(evidence_paths["actual_launched_image"]).resolve()
        != Path(evidence_paths["signed_gui_acceptance"]).resolve()
    ):
        raise ValueError(
            "actual_launched_image must be the launched-image receipt in signed_gui_acceptance"
        )
    evidence["signed_build_manifest"] = signed_build
    evidence["actual_launched_image"] = actual_launched
    evidence["signed_gui_acceptance"] = signed_gui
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
        "binding": release_binding,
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
    release_binding = _normalized_release_binding(
        payload.get("binding"),
        label="prepared manifest binding",
        require_archive_file=True,
    )
    if (
        release_binding["commit"] != source["commit"]
        or release_binding["tree"] != source["tree"]
        or release_binding["source_archive_sha256"] != source["archive_sha256"]
    ):
        raise ValueError("prepared manifest release binding does not match source")
    evidence_raw = payload.get("evidence")
    evidence_raw = evidence_raw if isinstance(evidence_raw, dict) else {}
    if set(evidence_raw) != set(PREPARED_EVIDENCE_TYPES):
        raise ValueError("prepared evidence matrix is incomplete")
    signer = _require_hex(payload.get("signer_thumbprint"), 40, field="signer_thumbprint").upper()
    signed_declared = evidence_raw.get("signed_build_manifest")
    if not isinstance(signed_declared, dict):
        raise ValueError("signed_build_manifest evidence descriptor is missing")
    actual_signed, actual_binding = _load_signed_build_evidence(
        Path(str(signed_declared.get("path") or "")),
        release_dir=Path(str(payload.get("release_dir") or "")),
        expected_source=source,
        signer_thumbprint=signer,
    )
    if actual_signed != signed_declared or actual_binding != release_binding:
        raise ValueError("signed build manifest changed after prepared manifest creation")
    for evidence_type in GENERIC_PREPARED_EVIDENCE_TYPES:
        declared = evidence_raw.get(evidence_type)
        if not isinstance(declared, dict):
            raise ValueError(f"{evidence_type} evidence descriptor is missing")
        actual = _load_prepared_gate_evidence(
            Path(str(declared.get("path") or "")),
            evidence_type=evidence_type,
            release_binding=release_binding,
            signed_build=actual_signed,
        )
        if actual != declared:
            raise ValueError(f"{evidence_type} evidence changed after manifest creation")
    gui_declared = evidence_raw.get("signed_gui_acceptance")
    launched_declared = evidence_raw.get("actual_launched_image")
    if not isinstance(gui_declared, dict) or not isinstance(launched_declared, dict):
        raise ValueError("signed GUI or actual launched image evidence descriptor is missing")
    actual_gui, actual_launched = _load_signed_gui_acceptance(
        Path(str(gui_declared.get("path") or "")),
        release_binding=release_binding,
        signer_thumbprint=signer,
        signed_build=actual_signed,
    )
    if actual_gui != gui_declared or actual_launched != launched_declared:
        raise ValueError("signed GUI acceptance changed after manifest creation")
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


def _git_process(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


def _gh_process(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["gh", *args],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=900,
    )


def prepare_pre_freeze_completion_inputs(
    *,
    source_archive_path: Path,
    source_commit: str,
    source_tree: str,
    business_scenario_path: Path,
    business_gate_path: Path,
    business_terminal_path: Path,
    candidate_behavior_path: Path,
    full_cloud_authority_path: Path,
    application_restore_path: Path,
    local_dump_restore_path: Path,
    focused_commands: list[list[str]],
    focused_static_out: Path,
    completion_matrix_out: Path,
    git_run: Callable[[list[str]], str] = _git_output,
) -> dict[str, Any]:
    """Materialize the existing pre-freeze inputs from same-H verified files."""

    commit = _require_hex(source_commit, 40, field="source_commit")
    tree = _require_hex(source_tree, 40, field="source_tree")
    archive = Path(source_archive_path).resolve()
    focused_out = Path(focused_static_out).resolve()
    matrix_out = Path(completion_matrix_out).resolve()
    if not archive.is_file():
        raise ValueError(f"source archive is missing: {archive}")
    if focused_out == matrix_out or focused_out.exists() or matrix_out.exists():
        raise ValueError("pre-freeze prepared outputs must be two distinct new files")
    if git_run(["rev-parse", "HEAD"]).strip().lower() != commit:
        raise ValueError("pre-freeze prepared source commit does not match repository HEAD")
    if git_run(["rev-parse", "HEAD^{tree}"]).strip().lower() != tree:
        raise ValueError("pre-freeze prepared source tree does not match repository HEAD tree")
    if git_run(["status", "--porcelain"]).strip():
        raise ValueError("pre-freeze prepared worktree must be clean")

    archive_sha256 = _sha256(archive)
    release_binding, business_evidence, business_host_validation = _business_release_binding(
        business_scenario_path,
        business_gate_path,
        expected_commit=commit,
        expected_tree=tree,
    )
    if (
        Path(release_binding["source_archive_path"]).resolve() != archive
        or release_binding["source_archive_sha256"] != archive_sha256
    ):
        raise ValueError("pre-freeze prepared BUSINESS evidence does not bind the source archive")
    context = {
        "business_evidence": business_evidence,
        "business_host_validation": business_host_validation,
    }
    prepared_paths = {
        "business_terminal": Path(business_terminal_path),
        "candidate_behavior": Path(candidate_behavior_path),
        "full_cloud_authority": Path(full_cloud_authority_path),
        "application_restore": Path(application_restore_path),
    }
    prepared_evidence = {
        evidence_type: _load_prepared_gate_evidence(
            prepared_paths[evidence_type],
            evidence_type=evidence_type,
            release_binding=release_binding,
            signed_build=context,
        )
        for evidence_type in PRE_FREEZE_SAME_H_EVIDENCE_TYPES
    }
    application_restore = prepared_evidence["application_restore"]
    local_dump_restore = _load_local_dump_restore_receipt(
        local_dump_restore_path,
        release_binding=release_binding,
        application_restore=application_restore,
    )
    command_receipts: list[dict[str, Any]] = []
    observed_stages: set[str] = set()
    for raw_command in focused_commands:
        if not isinstance(raw_command, list) or not all(
            isinstance(value, str) for value in raw_command
        ):
            raise ValueError("pre-freeze focused/static command must be a string argv list")
        command = [str(value) for value in raw_command]
        if not command or any(not value for value in command):
            raise ValueError("pre-freeze focused/static command is empty")
        python_command = Path(command[0]).resolve() == Path(sys.executable).resolve()
        if python_command and command[1:4] == ["-m", "pytest", "-q"]:
            stage = "focused_pytest"
            targets = command[4:]
            if not targets or any(
                not (ROOT / target.split("::", 1)[0]).resolve().is_file()
                or ROOT not in (ROOT / target.split("::", 1)[0]).resolve().parents
                for target in targets
            ):
                raise ValueError("pre-freeze focused pytest targets are invalid")
        elif python_command and command[1:4] == ["-m", "ruff", "check"]:
            stage = "ruff_check"
            targets = command[4:]
            if not targets or any(
                target.startswith("-")
                or not (ROOT / target).resolve().exists()
                or (
                    (ROOT / target).resolve() != ROOT
                    and ROOT not in (ROOT / target).resolve().parents
                )
                for target in targets
            ):
                raise ValueError("pre-freeze ruff check targets are invalid")
        elif python_command and command[1:5] == ["-m", "ruff", "format", "--check"]:
            stage = "ruff_format_check"
            targets = command[5:]
            if not targets or any(
                target.startswith("-")
                or not (ROOT / target).resolve().exists()
                or (
                    (ROOT / target).resolve() != ROOT
                    and ROOT not in (ROOT / target).resolve().parents
                )
                for target in targets
            ):
                raise ValueError("pre-freeze ruff format targets are invalid")
        elif python_command and command[1:5] == ["-m", "compileall", "-q", "-f"]:
            stage = "compileall"
            targets = command[5:]
            if not targets or any(
                target.startswith("-")
                or not (ROOT / target).resolve().exists()
                or (
                    (ROOT / target).resolve() != ROOT
                    and ROOT not in (ROOT / target).resolve().parents
                )
                for target in targets
            ):
                raise ValueError("pre-freeze compileall targets are invalid")
        elif python_command and command[1:] == ["scripts/gen_docs.py", "--check"]:
            stage = "gen_docs_check"
        elif command == ["git", "diff", "--check"]:
            stage = "git_diff_check"
        else:
            raise ValueError("pre-freeze focused/static command is outside the narrow allowlist")
        if stage in observed_stages:
            raise ValueError(f"pre-freeze focused/static stage is duplicated: {stage}")
        observed_stages.add(stage)
        completed = subprocess.run(
            command,
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=900,
        )
        command_receipts.append(
            _command_receipt(
                tool=Path(command[0]).name,
                stage=stage,
                args=command,
                completed=completed,
            )
        )
        if completed.returncode != 0:
            raise ValueError(
                f"pre-freeze focused/static stage {stage} failed with rc={completed.returncode}"
            )
    required_stages = {
        "focused_pytest",
        "ruff_check",
        "ruff_format_check",
        "compileall",
        "gen_docs_check",
        "git_diff_check",
    }
    if observed_stages != required_stages:
        raise ValueError("pre-freeze focused/static command matrix is incomplete")
    if (
        git_run(["rev-parse", "HEAD"]).strip().lower() != commit
        or git_run(["rev-parse", "HEAD^{tree}"]).strip().lower() != tree
        or git_run(["status", "--porcelain"]).strip()
    ):
        raise ValueError("pre-freeze focused/static commands changed the exact clean checkout")

    focused_payload = {
        "schema": RELEASE_EVIDENCE_SCHEMA,
        "evidence_type": "focused_static",
        "release_version": "2.2.2",
        "binding": release_binding,
        "terminal_status": "passed",
        "ready": True,
        "generated_at": datetime.now(UTC).isoformat(),
        "artifacts": [
            {
                **_artifact_descriptor(archive),
                "label": "focused_static_source_archive",
            }
        ],
        "command_receipts": command_receipts,
    }
    matrix_payload = {
        "schema": PRE_FREEZE_COMPLETION_SCHEMA,
        "release_version": "2.2.2",
        "binding": {
            "commit": commit,
            "tree": tree,
            "source_archive_sha256": archive_sha256,
        },
        "completion_definition": {name: True for name in COMPLETION_DEFINITION_CHECKS},
        "future_gate_schedule": [
            {"name": name, "state": "scheduled", "max_runs": 1} for name in FUTURE_GATE_SCHEDULE
        ],
        "nonduplication": {
            "intermediate_full_gates": 0,
            "intermediate_package_builds": 0,
            "intermediate_full_gui_acceptances": 0,
            "pre_freeze_plan_checks": 1,
            "terminal_plan_checks": 0,
        },
        "application_restore_evidence": {
            "path": application_restore["path"],
            "sha256": application_restore["sha256"],
        },
        "local_dump_restore_evidence": {
            "path": local_dump_restore["path"],
            "sha256": local_dump_restore["sha256"],
        },
    }
    for evidence_type in PRE_FREEZE_SAME_H_EVIDENCE_TYPES:
        matrix_payload[f"{evidence_type}_evidence"] = {
            "path": prepared_evidence[evidence_type]["path"],
            "sha256": prepared_evidence[evidence_type]["sha256"],
        }
    created_outputs: list[Path] = []
    try:
        _write_manifest(focused_out, focused_payload)
        created_outputs.append(focused_out)
        _load_bound_evidence(
            focused_out,
            evidence_type="focused_static",
            source=release_binding,
        )
        matrix_payload["focused_static_evidence"] = {
            "path": str(focused_out),
            "sha256": _sha256(focused_out),
        }
        _write_manifest(matrix_out, matrix_payload)
        created_outputs.append(matrix_out)
    except Exception:
        for output in reversed(created_outputs):
            output.unlink(missing_ok=True)
        raise
    return {
        "focused_static": _artifact_descriptor(focused_out),
        "completion_matrix": _artifact_descriptor(matrix_out),
    }


def build_pre_freeze_plan_compliance(
    completion_matrix_path: Path,
    *,
    source_archive_path: Path,
    source_commit: str,
    source_tree: str,
    business_scenario_path: Path,
    business_gate_path: Path,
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
    release_binding, business_evidence, business_host_validation = _business_release_binding(
        business_scenario_path,
        business_gate_path,
        expected_commit=commit,
        expected_tree=tree,
    )
    if (
        Path(release_binding["source_archive_path"]).resolve() != archive
        or release_binding["source_archive_sha256"] != archive_sha256
    ):
        raise ValueError("pre-freeze BUSINESS evidence does not bind the source archive")

    if git_run(["rev-parse", "HEAD"]).strip().lower() != commit:
        raise ValueError("pre-freeze source commit does not match repository HEAD")
    if git_run(["rev-parse", "HEAD^{tree}"]).strip().lower() != tree:
        raise ValueError("pre-freeze source tree does not match repository HEAD tree")
    if git_run(["status", "--porcelain"]).strip():
        raise ValueError("pre-freeze worktree must be clean")

    plan_sha256 = canonical_text_sha256(tracked_plan).upper()
    attestation_text = tracked_attestation.read_text(encoding="utf-8")
    attested = re.search(r"^- Plan SHA-256: `([0-9A-F]{64})`$", attestation_text, re.MULTILINE)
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
            "state": "scheduled",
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

    bound_evidence: dict[str, dict[str, Any]] = {}
    for evidence_type, descriptor_field in (
        ("business_terminal", "business_terminal_evidence"),
        ("candidate_behavior", "candidate_behavior_evidence"),
        ("full_cloud_authority", "full_cloud_authority_evidence"),
        ("application_restore", "application_restore_evidence"),
        ("local_dump_restore", "local_dump_restore_evidence"),
        ("focused_static", "focused_static_evidence"),
    ):
        descriptor = matrix.get(descriptor_field)
        descriptor = descriptor if isinstance(descriptor, dict) else {}
        raw_path = Path(str(descriptor.get("path") or ""))
        evidence_path = raw_path if raw_path.is_absolute() else matrix_path.parent / raw_path
        evidence_path = evidence_path.resolve()
        if descriptor.get("sha256") != (_sha256(evidence_path) if evidence_path.is_file() else ""):
            raise ValueError(f"pre-freeze {evidence_type} evidence SHA-256 mismatch")
        if evidence_type in PRE_FREEZE_SAME_H_EVIDENCE_TYPES:
            bound_evidence[evidence_type] = _load_prepared_gate_evidence(
                evidence_path,
                evidence_type=evidence_type,
                release_binding=release_binding,
                signed_build={
                    "business_evidence": business_evidence,
                    "business_host_validation": business_host_validation,
                },
            )
        elif evidence_type == "local_dump_restore":
            bound_evidence[evidence_type] = _load_local_dump_restore_receipt(
                evidence_path,
                release_binding=release_binding,
                application_restore=bound_evidence["application_restore"],
            )
        else:
            bound_evidence[evidence_type] = _load_bound_evidence(
                evidence_path,
                evidence_type=evidence_type,
                source=release_binding,
            )
    return {
        "schema": RELEASE_EVIDENCE_SCHEMA,
        "evidence_type": "plan_compliance",
        "release_version": "2.2.2",
        "binding": release_binding,
        "business_host_validation": business_host_validation,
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
                **_artifact_descriptor(Path(bound_evidence["local_dump_restore"]["path"])),
                "label": "local_dump_restore",
            },
            {
                **bound_evidence["local_dump_restore"]["dump"],
                "label": "candidate_dump",
            },
            {
                **_artifact_descriptor(Path(bound_evidence["focused_static"]["path"])),
                "label": "focused_static",
            },
            {
                **_artifact_descriptor(Path(bound_evidence["business_terminal"]["path"])),
                "label": "business_terminal",
            },
            {
                **_artifact_descriptor(Path(bound_evidence["candidate_behavior"]["path"])),
                "label": "candidate_behavior",
            },
            {
                **_artifact_descriptor(Path(bound_evidence["full_cloud_authority"]["path"])),
                "label": "full_cloud_authority",
            },
            {**_artifact_descriptor(tracked_plan), "label": "tracked_plan"},
            {**_artifact_descriptor(tracked_attestation), "label": "tracked_attestation"},
            {**_artifact_descriptor(archive), "label": "source_archive"},
            {
                **_artifact_descriptor(Path(business_evidence["scenario"]["path"])),
                "label": "business_scenario",
            },
            {
                **_artifact_descriptor(Path(business_evidence["gate"]["path"])),
                "label": "business_gate",
            },
        ],
    }


def _required_terminal_tag_bindings(
    *,
    prepared: dict[str, Any],
    prepared_path: Path,
    post_promote: dict[str, Any],
) -> set[str]:
    source = prepared["source"]
    return {
        source["commit"],
        source["tree"],
        source["archive_sha256"],
        _sha256(prepared_path),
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


def _command_receipt(
    *,
    tool: str,
    stage: str,
    args: list[str],
    completed: subprocess.CompletedProcess[str],
) -> dict[str, Any]:
    stdout = completed.stdout or ""
    stderr = completed.stderr or ""
    return {
        "tool": tool,
        "stage": stage,
        "argv": list(args),
        "argv_sha256": hashlib.sha256(
            json.dumps(
                args,
                ensure_ascii=False,
                sort_keys=False,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest(),
        "exit_code": completed.returncode,
        "stdout_bytes": len(stdout.encode("utf-8")),
        "stdout_sha256": hashlib.sha256(stdout.encode("utf-8")).hexdigest(),
        "stderr_bytes": len(stderr.encode("utf-8")),
        "stderr_sha256": hashlib.sha256(stderr.encode("utf-8")).hexdigest(),
    }


def _parse_remote_ref(stdout: str, *, expected_ref: str) -> str:
    matches: list[str] = []
    for line in stdout.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == expected_ref:
            matches.append(_require_hex(parts[0], 40, field=f"remote {expected_ref}"))
    if len(matches) != 1:
        raise ValueError(f"remote readback did not return exactly one {expected_ref}")
    return matches[0]


def finalize_release_identity(
    *,
    prepared_manifest_path: Path,
    post_promote_evidence_path: Path,
    operator_identity: str,
    artifact_dir: Path,
    git_run: Callable[[list[str]], subprocess.CompletedProcess[str]] = _git_process,
    gh_run: Callable[[list[str]], subprocess.CompletedProcess[str]] = _gh_process,
) -> dict[str, Any]:
    """Fast-forward main, create the annotated tag and publish/read back GitHub Release."""

    operator = str(operator_identity or "").strip()
    if not operator:
        raise ValueError("release finalization requires an operator identity")
    prepared_path = Path(prepared_manifest_path).resolve()
    prepared = load_promotion_manifest(prepared_path)
    source = dict(prepared["source"])
    release_binding = dict(prepared["binding"])
    post_promote = _load_bound_evidence(
        post_promote_evidence_path,
        evidence_type=POST_PROMOTE_EVIDENCE_TYPE,
        source=release_binding,
    )
    output_dir = Path(artifact_dir).resolve()
    if output_dir.exists() and not output_dir.is_dir():
        raise ValueError(f"release finalization artifact path is not a directory: {output_dir}")
    receipts: list[dict[str, Any]] = []

    def run_git(
        stage: str,
        args: list[str],
        *,
        allowed: set[int] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        completed = git_run(args)
        receipts.append(
            _command_receipt(
                tool="git",
                stage=stage,
                args=args,
                completed=completed,
            )
        )
        accepted = allowed or {0}
        if completed.returncode not in accepted:
            raise ValueError(
                f"release finalization git stage {stage} failed with rc={completed.returncode}"
            )
        return completed

    def run_gh(
        stage: str,
        args: list[str],
        *,
        allowed: set[int] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        completed = gh_run(args)
        receipts.append(
            _command_receipt(
                tool="gh",
                stage=stage,
                args=args,
                completed=completed,
            )
        )
        accepted = allowed or {0}
        if completed.returncode not in accepted:
            raise ValueError(
                f"release finalization GitHub stage {stage} failed with rc={completed.returncode}"
            )
        return completed

    if run_git("preflight_clean", ["status", "--porcelain"]).stdout.strip():
        raise ValueError("release finalization requires a clean worktree")
    actual_head = _require_hex(
        run_git("preflight_head", ["rev-parse", "HEAD"]).stdout.strip(),
        40,
        field="checkout HEAD",
    )
    actual_tree = _require_hex(
        run_git(
            "preflight_tree",
            ["rev-parse", "HEAD^{tree}"],
        ).stdout.strip(),
        40,
        field="checkout tree",
    )
    if actual_head != source["commit"] or actual_tree != source["tree"]:
        raise ValueError("release finalization checkout does not match prepared exact H/tree")

    local_main = _require_hex(
        run_git(
            "preflight_local_main",
            ["rev-parse", "refs/heads/main"],
        ).stdout.strip(),
        40,
        field="local main",
    )
    remote_main = _parse_remote_ref(
        run_git(
            "preflight_remote_main",
            ["ls-remote", "--heads", "origin", "refs/heads/main"],
        ).stdout,
        expected_ref="refs/heads/main",
    )
    run_git(
        "preflight_fetch_remote_main",
        ["fetch", "--no-tags", "origin", "refs/heads/main"],
    )
    fetched_remote_main = _require_hex(
        run_git(
            "preflight_fetch_remote_main_readback",
            ["rev-parse", "FETCH_HEAD"],
        ).stdout.strip(),
        40,
        field="fetched origin/main",
    )
    if fetched_remote_main != remote_main:
        raise ValueError("fetched origin/main does not match remote readback")
    local_ancestor = run_git(
        "preflight_local_ff",
        ["merge-base", "--is-ancestor", local_main, source["commit"]],
        allowed={0, 1},
    )
    if local_ancestor.returncode != 0:
        raise ValueError("local main is not an ancestor of release-final H")
    remote_ancestor = run_git(
        "preflight_remote_ff",
        ["merge-base", "--is-ancestor", remote_main, source["commit"]],
        allowed={0, 1},
    )
    if remote_ancestor.returncode != 0:
        raise ValueError("origin/main is not an ancestor of release-final H")

    local_tag = run_git(
        "preflight_local_tag",
        ["show-ref", "--verify", "--quiet", "refs/tags/v2.2.2"],
        allowed={0, 1},
    )
    local_tag_exists = local_tag.returncode == 0
    remote_tag_query = [
        "ls-remote",
        "--tags",
        "origin",
        "refs/tags/v2.2.2",
        "refs/tags/v2.2.2^{}",
    ]
    remote_tag_preflight = run_git("preflight_remote_tag", remote_tag_query).stdout
    remote_tag_exists = bool(remote_tag_preflight.strip())
    if remote_tag_exists:
        remote_tag_preflight_target = _parse_remote_ref(
            remote_tag_preflight,
            expected_ref="refs/tags/v2.2.2^{}",
        )
        if remote_tag_preflight_target != source["commit"]:
            raise ValueError("existing remote annotated tag identity mismatch")

    output_dir.mkdir(parents=True, exist_ok=True)
    allowed_artifact_names = {
        "v2.2.2-tag-message.txt",
        "v2.2.2-github-release-notes.md",
        "github-release-api-result.json",
    }
    unexpected_artifacts = sorted(
        item.name for item in output_dir.iterdir() if item.name not in allowed_artifact_names
    )
    if unexpected_artifacts:
        raise ValueError("release finalization artifact directory contains unrelated files")
    required_bindings = _required_terminal_tag_bindings(
        prepared=prepared,
        prepared_path=prepared_path,
        post_promote=post_promote,
    )

    def write_or_verify(path: Path, content: str) -> None:
        if path.exists():
            if not path.is_file() or path.read_text(encoding="utf-8") != content:
                raise ValueError(f"existing release finalization artifact mismatch: {path.name}")
            return
        with path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(content)

    tag_message_path = output_dir / "v2.2.2-tag-message.txt"
    tag_message = (
        "CostFlow 2.2.2 release-final\n"
        f"operator: {operator}\n"
        "terminal identity bindings:\n" + "\n".join(sorted(required_bindings)) + "\n"
    )
    write_or_verify(tag_message_path, tag_message)
    release_notes_path = output_dir / "v2.2.2-github-release-notes.md"
    release_notes = (
        "# CostFlow 2.2.2\n\n"
        "Final full-cloud release. The annotated tag and signed assets are bound "
        "to the prepared and post-promote evidence.\n\n"
        f"Release-final commit: `{source['commit']}`\n"
    )
    write_or_verify(release_notes_path, release_notes)

    if not local_tag_exists and remote_tag_exists:
        run_git(
            "resume_fetch_annotated_tag",
            [
                "fetch",
                "origin",
                "refs/tags/v2.2.2:refs/tags/v2.2.2",
            ],
        )
        local_tag_exists = True
    object_type = ""
    tag_target = ""
    if local_tag_exists:
        object_type = run_git(
            "preflight_local_tag_type",
            ["cat-file", "-t", "refs/tags/v2.2.2"],
        ).stdout.strip()
        tag_target = _require_hex(
            run_git(
                "preflight_local_tag_target",
                ["rev-list", "-n", "1", "v2.2.2"],
            ).stdout.strip(),
            40,
            field="annotated tag target",
        )
        local_tag_message = run_git(
            "preflight_local_tag_message",
            ["for-each-ref", "--format=%(contents)", "refs/tags/v2.2.2"],
        ).stdout
        if (
            object_type != "tag"
            or tag_target != source["commit"]
            or local_tag_message != tag_message
        ):
            raise ValueError("existing local annotated tag identity mismatch")

    expected_assets = {str(item["name"]): item for item in prepared["assets"]}
    asset_paths = [str(Path(str(item["path"])).resolve()) for item in prepared["assets"]]
    github_view_args = [
        "release",
        "view",
        "v2.2.2",
        "--repo",
        GITHUB_REPOSITORY,
        "--json",
        "tagName,targetCommitish,isDraft,isPrerelease,url,publishedAt,assets",
    ]

    def validate_github_view(completed: subprocess.CompletedProcess[str]) -> dict[str, Any]:
        try:
            result = json.loads(completed.stdout)
        except json.JSONDecodeError as exc:
            raise ValueError("GitHub Release readback is not JSON") from exc
        expected_release_fields = {
            "tagName": "v2.2.2",
            "isDraft": False,
            "isPrerelease": False,
            "url": GITHUB_RELEASE_URL,
        }
        if any(result.get(key) != value for key, value in expected_release_fields.items()):
            raise ValueError("GitHub Release readback identity does not match release-final H")
        target_commitish = str(result.get("targetCommitish") or "").strip()
        if target_commitish not in {source["commit"], "main"}:
            raise ValueError("GitHub Release targetCommitish is not release-final H/main")
        if not str(result.get("publishedAt") or "").strip():
            raise ValueError("GitHub Release readback has no publication timestamp")
        raw_assets = result.get("assets")
        if not isinstance(raw_assets, list):
            raise ValueError("GitHub Release readback assets are missing")
        actual_assets = {
            str(item.get("name") or ""): item for item in raw_assets if isinstance(item, dict)
        }
        if len(actual_assets) != len(raw_assets):
            raise ValueError("GitHub Release readback contains duplicate or invalid assets")
        if set(actual_assets) != set(expected_assets):
            raise ValueError("GitHub Release asset set does not match prepared assets")
        for name, expected in expected_assets.items():
            actual = actual_assets[name]
            if (
                actual.get("size") != expected["size"]
                or str(actual.get("digest") or "").lower() != f"sha256:{expected['sha256']}"
            ):
                raise ValueError(f"GitHub Release asset readback mismatch: {name}")
        return result

    github_view = run_gh(
        "preflight_github_release",
        github_view_args,
        allowed={0, 1},
    )
    github_release_resumed = github_view.returncode == 0
    if github_release_resumed:
        if not remote_tag_exists:
            raise ValueError("existing GitHub Release has no exact remote annotated tag")
        github_api_result: dict[str, Any] | None = validate_github_view(github_view)
    else:
        not_found = (github_view.stderr or "").casefold()
        if "not found" not in not_found and "404" not in not_found:
            raise ValueError("GitHub Release preflight failed without a verified not-found result")
        github_api_result = None

    main_push_resumed = remote_main == source["commit"]
    if not main_push_resumed:
        run_git(
            "push_main_ff_only",
            ["push", "origin", f"{source['commit']}:refs/heads/main"],
        )
    remote_main_readback = _parse_remote_ref(
        run_git(
            "readback_remote_main",
            ["ls-remote", "--heads", "origin", "refs/heads/main"],
        ).stdout,
        expected_ref="refs/heads/main",
    )
    if remote_main_readback != source["commit"]:
        raise ValueError("origin/main readback does not match release-final H")
    local_main_resumed = local_main == source["commit"]
    if not local_main_resumed:
        run_git(
            "update_local_main_ff_only",
            ["update-ref", "refs/heads/main", source["commit"], local_main],
        )

    tag_created_now = not local_tag_exists
    if tag_created_now:
        run_git(
            "create_annotated_tag",
            [
                "tag",
                "-a",
                "v2.2.2",
                source["commit"],
                "-F",
                str(tag_message_path),
            ],
        )
    if tag_created_now:
        object_type = run_git(
            "readback_local_tag_type",
            ["cat-file", "-t", "refs/tags/v2.2.2"],
        ).stdout.strip()
        tag_target = _require_hex(
            run_git(
                "readback_local_tag_target",
                ["rev-list", "-n", "1", "v2.2.2"],
            ).stdout.strip(),
            40,
            field="annotated tag target",
        )
        local_tag_message = run_git(
            "readback_local_tag_message",
            ["for-each-ref", "--format=%(contents)", "refs/tags/v2.2.2"],
        ).stdout
        if (
            object_type != "tag"
            or tag_target != source["commit"]
            or local_tag_message != tag_message
        ):
            raise ValueError("local annotated tag readback does not match release-final H")
    tag_push_resumed = remote_tag_exists
    if not remote_tag_exists:
        run_git(
            "push_annotated_tag",
            ["push", "origin", "refs/tags/v2.2.2"],
        )
    remote_tag_stdout = run_git(
        "readback_remote_tag",
        remote_tag_query,
    ).stdout
    remote_tag_target = _parse_remote_ref(
        remote_tag_stdout,
        expected_ref="refs/tags/v2.2.2^{}",
    )
    if remote_tag_target != source["commit"]:
        raise ValueError("remote annotated tag target does not match release-final H")

    if github_api_result is None:
        run_gh(
            "create_github_release",
            [
                "release",
                "create",
                "v2.2.2",
                "--repo",
                GITHUB_REPOSITORY,
                "--verify-tag",
                "--target",
                source["commit"],
                "--title",
                "CostFlow 2.2.2",
                "--notes-file",
                str(release_notes_path),
                *asset_paths,
            ],
        )
        github_view = run_gh(
            "readback_github_release",
            github_view_args,
        )
        github_api_result = validate_github_view(github_view)

    api_result_path = output_dir / "github-release-api-result.json"
    api_result_text = json.dumps(github_api_result, ensure_ascii=False, indent=2) + "\n"
    if api_result_path.exists():
        if not api_result_path.is_file():
            raise ValueError("existing GitHub Release API artifact is not a file")
        existing_api_result = _load_json_object(api_result_path)
        validate_github_view(
            subprocess.CompletedProcess(
                ["existing-github-release-api-result"],
                0,
                stdout=json.dumps(existing_api_result),
                stderr="",
            )
        )
    else:
        with api_result_path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(api_result_text)
    return {
        "schema": RELEASE_EVIDENCE_SCHEMA,
        "evidence_type": GITHUB_RELEASE_EVIDENCE_TYPE,
        "release_version": "2.2.2",
        "generated_at": datetime.now(UTC).isoformat(),
        "terminal_status": "passed",
        "ready": True,
        "operator_identity": operator,
        "binding": release_binding,
        "resume_state": {
            "remote_main_already_exact": main_push_resumed,
            "local_main_already_exact": local_main_resumed,
            "local_tag_created_now": tag_created_now,
            "remote_tag_already_exact": tag_push_resumed,
            "github_release_already_exact": github_release_resumed,
        },
        "main_ref": {
            "name": "main",
            "previous_local_commit": local_main,
            "previous_remote_commit": remote_main,
            "commit": remote_main_readback,
            "fast_forward_only": True,
        },
        "annotated_tag": {
            "name": "v2.2.2",
            "target_commit": tag_target,
            "object_type": object_type,
            "message_sha256": hashlib.sha256(tag_message.encode("utf-8")).hexdigest(),
            "remote_target_commit": remote_tag_target,
        },
        "github_release": {
            "repository": GITHUB_REPOSITORY,
            "release_version": "2.2.2",
            "tag_name": "v2.2.2",
            "target_commit": source["commit"],
            "draft": False,
            "prerelease": False,
            "published": True,
            "url": GITHUB_RELEASE_URL,
        },
        "github_asset_readback": {
            "verified": True,
            "asset_count": len(expected_assets),
            "assets": {
                name: {
                    "size": expected["size"],
                    "sha256": expected["sha256"],
                }
                for name, expected in expected_assets.items()
            },
        },
        "command_receipts": receipts,
        "artifacts": [
            {
                **_artifact_descriptor(api_result_path),
                "label": "github_release_api_result",
            }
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
    release_binding = dict(prepared["binding"])
    post_promote = _load_bound_evidence(
        post_promote_evidence_path,
        evidence_type=POST_PROMOTE_EVIDENCE_TYPE,
        source=release_binding,
    )
    github_release = _load_bound_evidence(
        github_release_evidence_path,
        evidence_type=GITHUB_RELEASE_EVIDENCE_TYPE,
        source=release_binding,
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
    tag_message = git_run(["for-each-ref", "--format=%(contents)", tag_ref])
    prepared_sha256 = _sha256(prepared_path)
    required_tag_bindings = _required_terminal_tag_bindings(
        prepared=prepared,
        prepared_path=prepared_path,
        post_promote=post_promote,
    )
    message_lower = tag_message.lower()
    missing_bindings = sorted(
        binding for binding in required_tag_bindings if binding.lower() not in message_lower
    )
    if missing_bindings:
        raise ValueError(
            f"tag message does not bind every terminal identity hash: {missing_bindings}"
        )
    return {
        "schema_version": 2,
        "manifest_type": "terminal",
        "generated_at": datetime.now(UTC).isoformat(),
        "ready": True,
        "version": prepared["version"],
        "source": source,
        "binding": release_binding,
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
    verify: Callable[[str, int, str], Mapping[str, Any] | None],
    prefix: str,
) -> dict[str, Any]:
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
    if clean_prefix.strip().replace("\\", "/").strip("/") == "costflow/velopack":
        raise ValueError(
            "legacy production promotion is retired; use scripts/release_226_cos.py "
            "with the exclusive release lock"
        )
    readbacks: list[dict[str, Any]] = []
    for name in order:
        item = by_name[name]
        remote_key = f"{clean_prefix}/{name}" if clean_prefix else name
        upload(Path(str(item["path"])), remote_key)
        observed = verify(remote_key, int(item["size"]), str(item["sha256"]))
        observed = dict(observed) if isinstance(observed, Mapping) else {}
        readbacks.append(
            {
                "name": name,
                "remote_key": remote_key,
                "size": int(item["size"]),
                "sha256": str(item["sha256"]).lower(),
                "cache_bypassed": observed.get("cache_bypassed") is True,
                "verified_at": str(observed.get("verified_at") or ""),
            }
        )
    feed = readbacks[-1]
    ready = (
        feed["name"] == FEED_NAME and feed["cache_bypassed"] is True and bool(feed["verified_at"])
    )
    return {
        "schema": "costflow.feed_promotion_readback.v1",
        "release_version": "2.2.2",
        "ready": ready,
        "binding": dict(manifest["binding"]),
        "feed_published_last": feed["name"] == FEED_NAME,
        "feed_readback": {
            "release_version": "2.2.2",
            "remote_key": feed["remote_key"],
            "size": feed["size"],
            "sha256": feed["sha256"],
            "cache_bypassed": feed["cache_bypassed"],
            "download_ready": ready,
            "verified_at": feed["verified_at"],
        },
        "asset_readbacks": readbacks,
    }


def _coscmd_path() -> str:
    found = shutil.which("coscmd")
    if not found:
        raise RuntimeError("coscmd is not installed or not on PATH")
    return found


def _http_verify(
    base_url: str,
    key: str,
    expected_size: int,
    expected_hash: str,
) -> dict[str, Any]:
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
    return {
        "cache_bypassed": True,
        "verified_at": datetime.now(UTC).isoformat(),
    }


def _write_manifest(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    pre_freeze_prepare = subparsers.add_parser("pre-freeze-prepare")
    pre_freeze_prepare.add_argument("--source-archive", type=Path, required=True)
    pre_freeze_prepare.add_argument("--source-commit", required=True)
    pre_freeze_prepare.add_argument("--source-tree", required=True)
    pre_freeze_prepare.add_argument("--business-scenario", type=Path, required=True)
    pre_freeze_prepare.add_argument("--business-gate", type=Path, required=True)
    pre_freeze_prepare.add_argument("--business-terminal-evidence", type=Path, required=True)
    pre_freeze_prepare.add_argument("--candidate-behavior-evidence", type=Path, required=True)
    pre_freeze_prepare.add_argument("--full-cloud-authority-evidence", type=Path, required=True)
    pre_freeze_prepare.add_argument(
        "--application-restore-evidence",
        type=Path,
        required=True,
    )
    pre_freeze_prepare.add_argument(
        "--local-dump-restore-evidence",
        type=Path,
        required=True,
    )
    pre_freeze_prepare.add_argument(
        "--focused-static-command-json",
        action="append",
        required=True,
    )
    pre_freeze_prepare.add_argument("--focused-static-out", type=Path, required=True)
    pre_freeze_prepare.add_argument("--completion-matrix-out", type=Path, required=True)
    pre_freeze = subparsers.add_parser("pre-freeze")
    pre_freeze.add_argument("--completion-matrix", type=Path, required=True)
    pre_freeze.add_argument("--source-archive", type=Path, required=True)
    pre_freeze.add_argument("--source-commit", required=True)
    pre_freeze.add_argument("--source-tree", required=True)
    pre_freeze.add_argument("--business-scenario", type=Path, required=True)
    pre_freeze.add_argument("--business-gate", type=Path, required=True)
    pre_freeze.add_argument("--json-out", type=Path, required=True)

    signed_build = subparsers.add_parser("signed-build")
    signed_build.add_argument("--release-dir", type=Path, required=True)
    signed_build.add_argument("--version", required=True)
    signed_build.add_argument("--source-commit", required=True)
    signed_build.add_argument("--source-tree", required=True)
    signed_build.add_argument("--build-invocation-id", required=True)
    signed_build.add_argument("--business-scenario", type=Path, required=True)
    signed_build.add_argument("--business-gate", type=Path, required=True)
    for evidence_type in PRE_SIGN_EVIDENCE_TYPES:
        signed_build.add_argument(
            f"--{evidence_type.replace('_', '-')}-evidence",
            type=Path,
            required=True,
        )
    signed_build.add_argument("--signer-thumbprint", default="")
    signed_build.add_argument("--preflight-only", action="store_true")
    signed_build.add_argument("--json-out", type=Path, required=True)

    controlled_signed_build = subparsers.add_parser("controlled-signed-build")
    controlled_signed_build.add_argument("--release-dir", type=Path, required=True)
    controlled_signed_build.add_argument("--version", required=True)
    controlled_signed_build.add_argument("--source-commit", required=True)
    controlled_signed_build.add_argument("--source-tree", required=True)
    controlled_signed_build.add_argument("--source-archive", type=Path, required=True)
    controlled_signed_build.add_argument("--database-fingerprint", required=True)
    controlled_signed_build.add_argument("--build-invocation-id", required=True)
    controlled_signed_build.add_argument("--business-scenario", type=Path, required=True)
    controlled_signed_build.add_argument("--business-gate", type=Path, required=True)
    for evidence_type in PRE_SIGN_EVIDENCE_TYPES:
        controlled_signed_build.add_argument(
            f"--{evidence_type.replace('_', '-')}-evidence",
            type=Path,
            required=True,
        )
    controlled_signed_build.add_argument("--candidate-action-inventory", type=Path, required=True)
    controlled_signed_build.add_argument("--signer-thumbprint", default="")
    controlled_signed_build.add_argument("--preflight-only", action="store_true")
    controlled_signed_build.add_argument("--json-out", type=Path, required=True)

    phase8_evaluate = subparsers.add_parser("phase8-evaluate")
    phase8_evaluate.add_argument("--release-dir", type=Path, required=True)
    phase8_evaluate.add_argument("--version", required=True)
    phase8_evaluate.add_argument("--source-commit", required=True)
    phase8_evaluate.add_argument("--source-tree", required=True)
    phase8_evaluate.add_argument("--source-archive-sha256", required=True)
    phase8_evaluate.add_argument("--signer-thumbprint", required=True)
    for evidence_type in PHASE8_FINAL_EVIDENCE_TYPES:
        phase8_evaluate.add_argument(
            f"--{evidence_type.replace('_', '-')}-evidence",
            type=Path,
            required=True,
        )
    phase8_evaluate.add_argument("--json-out", type=Path, required=True)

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
    apply.add_argument("--json-out", type=Path, required=True)
    apply.add_argument("--i-understand-feed-promotion", action="store_true")

    finalize = subparsers.add_parser("finalize")
    finalize.add_argument("--prepared-manifest", type=Path, required=True)
    finalize.add_argument("--post-promote-evidence", type=Path, required=True)
    finalize.add_argument("--operator-identity", required=True)
    finalize.add_argument("--artifact-dir", type=Path, required=True)
    finalize.add_argument("--json-out", type=Path, required=True)
    finalize.add_argument("--apply", action="store_true")
    finalize.add_argument("--i-understand-github-release", action="store_true")

    terminal = subparsers.add_parser("terminal")
    terminal.add_argument("--prepared-manifest", type=Path, required=True)
    terminal.add_argument("--post-promote-evidence", type=Path, required=True)
    terminal.add_argument("--github-release-evidence", type=Path, required=True)
    terminal.add_argument("--tag", default="v2.2.2")
    terminal.add_argument("--main-ref", default="main")
    terminal.add_argument("--json-out", type=Path, required=True)
    args = parser.parse_args(argv)

    if args.command == "pre-freeze-prepare":
        payload = prepare_pre_freeze_completion_inputs(
            source_archive_path=args.source_archive,
            source_commit=args.source_commit,
            source_tree=args.source_tree,
            business_scenario_path=args.business_scenario,
            business_gate_path=args.business_gate,
            business_terminal_path=args.business_terminal_evidence,
            candidate_behavior_path=args.candidate_behavior_evidence,
            full_cloud_authority_path=args.full_cloud_authority_evidence,
            application_restore_path=args.application_restore_evidence,
            local_dump_restore_path=args.local_dump_restore_evidence,
            focused_commands=[json.loads(value) for value in args.focused_static_command_json],
            focused_static_out=args.focused_static_out,
            completion_matrix_out=args.completion_matrix_out,
        )
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 0

    if args.command == "pre-freeze":
        payload = build_pre_freeze_plan_compliance(
            args.completion_matrix,
            source_archive_path=args.source_archive,
            source_commit=args.source_commit,
            source_tree=args.source_tree,
            business_scenario_path=args.business_scenario,
            business_gate_path=args.business_gate,
        )
        _write_manifest(args.json_out, payload)
        print(args.json_out)
        return 0

    if args.command == "signed-build":
        evidence_paths = {
            evidence_type: getattr(args, f"{evidence_type}_evidence")
            for evidence_type in PRE_SIGN_EVIDENCE_TYPES
        }
        common = {
            "source_commit": args.source_commit,
            "source_tree": args.source_tree,
            "build_invocation_id": args.build_invocation_id,
            "business_scenario_path": args.business_scenario,
            "business_gate_path": args.business_gate,
            "evidence_paths": evidence_paths,
        }
        if args.preflight_only:
            if args.version != "2.2.2":
                raise ValueError("signed build version must equal 2.2.2")
            payload = build_signed_build_preflight(**common)
        else:
            payload = build_signed_build_manifest(
                args.release_dir,
                version=args.version,
                signer_thumbprint=args.signer_thumbprint,
                **common,
            )
        _write_manifest(args.json_out, payload)
        print(args.json_out)
        return 0

    if args.command == "controlled-signed-build":
        evidence_paths = {
            evidence_type: getattr(args, f"{evidence_type}_evidence")
            for evidence_type in PRE_SIGN_EVIDENCE_TYPES
        }
        common = {
            "version": args.version,
            "source_commit": args.source_commit,
            "source_tree": args.source_tree,
            "source_archive_path": args.source_archive,
            "database_fingerprint": args.database_fingerprint,
            "build_invocation_id": args.build_invocation_id,
            "business_scenario_path": args.business_scenario,
            "business_gate_path": args.business_gate,
            "evidence_paths": evidence_paths,
            "candidate_action_inventory_path": args.candidate_action_inventory,
        }
        if args.preflight_only:
            payload = build_controlled_signed_build_preflight(**common)
        else:
            payload = build_controlled_signed_build_manifest(
                args.release_dir,
                signer_thumbprint=args.signer_thumbprint,
                **common,
            )
        _write_manifest(args.json_out, payload)
        print(args.json_out)
        return 0

    if args.command == "phase8-evaluate":
        payload = build_phase8_final_evaluator(
            args.release_dir,
            version=args.version,
            source_commit=args.source_commit,
            source_tree=args.source_tree,
            source_archive_sha256=args.source_archive_sha256,
            signer_thumbprint=args.signer_thumbprint,
            evidence_paths={
                evidence_type: getattr(args, f"{evidence_type}_evidence")
                for evidence_type in PHASE8_FINAL_EVIDENCE_TYPES
            },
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

    if args.command == "finalize":
        if not args.apply or not args.i_understand_github_release:
            raise SystemExit(
                "release finalization requires --apply and --i-understand-github-release"
            )
        if args.json_out.resolve().exists():
            raise ValueError(f"refusing to overwrite immutable manifest: {args.json_out.resolve()}")
        payload = finalize_release_identity(
            prepared_manifest_path=args.prepared_manifest,
            post_promote_evidence_path=args.post_promote_evidence,
            operator_identity=args.operator_identity,
            artifact_dir=args.artifact_dir,
        )
        _write_manifest(args.json_out, payload)
        print(args.json_out)
        return 0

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
    raise SystemExit(
        "legacy promote CLI is retired; use scripts/release_226_cos.py "
        "with the exclusive release lock"
    )


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
