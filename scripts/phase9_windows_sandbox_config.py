"""Generate a Windows Sandbox config for Phase 9 clean-machine acceptance."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import shutil
import sys
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PLAN_DIR = ROOT / ".planning" / "2026-07-07-cloud-deploy-cutover"
DEFAULT_ARTIFACT_DIR = DEFAULT_PLAN_DIR / "artifacts"
DEFAULT_SANDBOX_RELEASE_DIR = r"C:\Users\WDAGUtilityAccount\Desktop\CostFlowPhase9Release"
DEFAULT_SANDBOX_EVIDENCE_DIR = r"C:\Users\WDAGUtilityAccount\Desktop\CostFlowPhase9Evidence"
DEFAULT_SANDBOX_INPUT_DIR = r"C:\Users\WDAGUtilityAccount\Desktop\CostFlowPhase9SignedGuiInputs"
DEFAULT_BUSINESS_API_HEALTH_URL = "http://127.0.0.1:18080/business-api/health"
DEFAULT_SUPABASE_URL = "http://127.0.0.1:18080"
DEFAULT_ADMIN_API_URL = "http://127.0.0.1:18080/admin-api"
SIGNED_BUILD_SCHEMA = "costflow.signed_build.v1"
SIGNED_GUI_PLAN_SCHEMA = "costflow.signed_gui_acceptance.plan.v1"
SIGNED_GUI_PROCESS_RECEIPT_SCHEMA = "costflow.signed_gui_process_receipt.v1"
SIGNED_GUI_CANDIDATE_SCHEMA = "costflow.product_candidate_behavior.report.v1"
SIGNED_GUI_OPERATION_SCHEMA = "costflow.product_behavior_entry_inventory.v1"
SIGNED_GUI_RUNTIME_SCHEMA = "costflow.product_behavior_runtime_required.v1"
RELEASE_VERSION = "2.2.2"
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
_HEX40 = re.compile(r"^[0-9a-fA-F]{40}$")
_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")
RELEASE_BINDING_FIELDS = (
    "release_version",
    "commit",
    "tree",
    "source_archive_path",
    "source_archive_sha256",
    "migration_ledger_hash",
    "canonical_snapshot_sha256",
    "fixture_manifest_sha256",
    "runtime_manifest_sha256",
    "oracle_profile_hash",
    "database_fingerprint",
)

# Offline inventory of the existing manual matrix, never a release PASS input.
WINDOWS_CHECKPOINT_SCHEMA = "costflow.windows_acceptance_checkpoint.v1"
WINDOWS_OBSERVATION_SCHEMA = "costflow.windows_acceptance_observation.v1"
WINDOWS_CASE_ENTRIES = {
    "fresh_install": "full-setup-wizard",
    "launch": "authenticated-shipping-gui",
    "uac_accept": "full-setup-uac-accept",
    "uac_deny": "full-setup-uac-deny",
    "upgrade": "shipping-update-now",
    "automatic_update": "shipping-startup-background-update",
    "cancel_install": "full-setup-wizard-cancel",
    "cancel_update": "shipping-update-ui-cancel",
    "cancel_uninstall": "registered-uninstaller-cancel",
    "uninstall": "registered-uninstaller",
    "rollback": "approved-client-and-fixture-recovery",
}
WINDOWS_EVIDENCE_PARTS = (
    "target", "entry_terminal", "before_state", "after_state", "signatures", "data", "dpapi",
)
WINDOWS_ARTIFACT_ROLES = {
    "candidate_setup", "candidate_full_setup", "candidate_full", "candidate_exe",
    "candidate_updater", "candidate_feed", "baseline_setup", "baseline_full",
    "baseline_exe", "baseline_updater",
}


def audit_windows_checkpoint(
    path: Path, expected_sha256: str, expected_source: dict[str, str], *, now: datetime,
) -> dict:
    """Check selected local evidence bytes/claims; authenticity remains unverified.

    Reuse the signing preparation's strict JSON/file checks and acceptance's
    immutable descriptors. No native calls, network, credentials or writes.
    The seven observations per manual case remain separate source-labelled
    records; a synthetically perfect packet still cannot qualify Windows.
    """
    try:
        from scripts import cloud_windows_acceptance as native_inputs
        from scripts import release_signing_preflight as signing
    except ImportError:
        import cloud_windows_acceptance as native_inputs
        import release_signing_preflight as signing

    class CheckpointError(ValueError):
        """Only fixed contract codes may reach the public report."""

    def require(condition: bool, code: str) -> None:
        if not condition:
            raise CheckpointError(code)

    def keys(value: object, fields: set[str], code: str) -> None:
        require(type(value) is dict and set(value) == fields, code)

    def source(value: object) -> None:
        keys(value, {"commit", "tree", "release_version"}, "source.fields")
        require(all(signing._hex(value[key], 40) for key in ("commit", "tree"))
                and isinstance(value["release_version"], str)
                and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-rc\.[0-9]+)?", value["release_version"]) is not None,
                "source.identity")

    def file(row: dict) -> Path:
        # Refuse links/private material before bound_file opens anything.
        require(type(row) is dict and isinstance(row.get("name"), str)
                and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}", row["name"]) is not None
                and ".." not in row["name"] and type(row.get("bytes")) is int
                and 0 < row["bytes"] <= signing.MAX_BYTES, "file.descriptor")
        selected = path.absolute().parent / row["name"]
        signing._ordinary(selected)
        return native_inputs.bound_file(path.absolute().parent, row)

    def stamp(value: object) -> datetime:
        require(isinstance(value, str) and re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value) is not None, "time.format")
        return datetime.fromisoformat(value.replace("Z", "+00:00"))

    result = {
        "schema": WINDOWS_CHECKPOINT_SCHEMA, "source": None,
        "checkpoint_sha256": None, "contract_consistent": False,
        "ready": False, "terminal_status": "blocked", "receipt_authenticated": False,
        "native_acceptance_qualified": False, "release_qualified": False,
        "execution_supported": False, "missing_or_conflicting": [],
        "cases": {case: {"terminal_status": "blocked", "issues": ["prerequisites.blocked"], "origins": {}}
                  for case in WINDOWS_CASE_ENTRIES},
        "required_artifacts": sorted(WINDOWS_ARTIFACT_ROLES),
        "required_evidence_parts": list(WINDOWS_EVIDENCE_PARTS),
        "manual_endpoint": "Release owner must independently review original observations and real Windows terminals.",
    }
    issues = result["missing_or_conflicting"]
    try:
        source(expected_source)
        require(signing._hex(expected_sha256), "checkpoint.sha256_format")
        # Publish only validated canonical pins, never the caller's raw values
        # or mutable source object, including on a later rejection.
        expected_source = {key: expected_source[key] for key in ("commit", "tree", "release_version")}
        result["source"] = expected_source
        result["checkpoint_sha256"] = expected_sha256
        require(now.tzinfo is not None, "time.utc_required")
        checkpoint = signing._json(path, expected_sha256)
        keys(checkpoint, {"schema", "source", "baseline_source", "artifacts", "cases"}, "checkpoint.fields")
        require(checkpoint["schema"] == WINDOWS_CHECKPOINT_SCHEMA, "checkpoint.schema")
        source(checkpoint["source"])
        source(checkpoint["baseline_source"])
        require(checkpoint["source"] == expected_source, "checkpoint.current_source")
        from packaging.version import Version

        require(Version(checkpoint["baseline_source"]["release_version"]) < Version(expected_source["release_version"]),
                "checkpoint.baseline_version")
        require(all(checkpoint["baseline_source"][key] != expected_source[key] for key in ("commit", "tree")),
                "checkpoint.baseline_source")
        artifacts = checkpoint["artifacts"]
        require(type(artifacts) is dict, "artifacts.fields")
        require(WINDOWS_ARTIFACT_ROLES <= set(artifacts),
                "artifacts.missing:" + ",".join(sorted(WINDOWS_ARTIFACT_ROLES - set(artifacts))))
        require(not set(artifacts) - WINDOWS_ARTIFACT_ROLES - {"candidate_delta"}, "artifacts.fields")
        for role, asset in artifacts.items():
            keys(asset, {"source", "file", "available_until_utc"}, f"artifact.{role}.fields")
            require(asset["source"] == checkpoint["baseline_source" if role.startswith("baseline_") else "source"],
                    f"artifact.{role}.source")
            require(now < stamp(asset["available_until_utc"]), f"artifact.{role}.expired")
            try:
                file(asset["file"])
            except (ValueError, RuntimeError, OSError, TypeError, KeyError):
                raise CheckpointError(f"artifact.{role}.bytes_missing_or_changed") from None
        require(len({asset["file"]["name"].casefold() for asset in artifacts.values()}) == len(artifacts),
                "artifacts.duplicate")
        artifact_set = hashlib.sha256(json.dumps(artifacts, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        cases = checkpoint["cases"]
        require(type(cases) is dict and not set(cases) - set(WINDOWS_CASE_ENTRIES), "cases.fields")
    except (ValueError, RuntimeError, OSError, TypeError, KeyError, OverflowError) as exc:
        # Do not echo arbitrary input text or paths in a shareable report.
        issues.append(str(exc) if isinstance(exc, CheckpointError) else
                      "checkpoint.inputs_missing_conflicting_or_expired")
        return result

    seen_checkpoints, seen_files = set(), set()
    for case, entry in WINDOWS_CASE_ENTRIES.items():
        failures, origins, facts, times = [], {}, {}, {}
        result["cases"][case] = {"terminal_status": "blocked", "issues": failures, "origins": origins}
        try:
            row = cases.get(case)
            keys(row, {"checkpoint_id", "target_id", "session_id", "evidence"}, "case.fields")
            require(all(signing._hex(row[key]) for key in ("checkpoint_id", "target_id", "session_id")), "case.identity")
            require(row["checkpoint_id"] not in seen_checkpoints, "case.independent_checkpoint")
            seen_checkpoints.add(row["checkpoint_id"])
            require(type(row["evidence"]) is dict and not set(row["evidence"]) - set(WINDOWS_EVIDENCE_PARTS),
                    "case.evidence_fields")
        except (ValueError, TypeError, KeyError):
            failures.append("case.missing_or_invalid")
            continue
        binding = {"source": checkpoint["source"], "baseline_source": checkpoint["baseline_source"],
                   "artifact_set_sha256": artifact_set, "case": case,
                   **{key: row[key] for key in ("checkpoint_id", "target_id", "session_id")}}
        for part in WINDOWS_EVIDENCE_PARTS:
            try:
                descriptor = row["evidence"].get(part)
                record_path = file(descriptor)
                require(record_path.name.casefold() not in seen_files, "evidence.reused")
                seen_files.add(record_path.name.casefold())
                record = signing._json(record_path, descriptor["sha256"])
                keys(record, {"schema", "binding", "part", "origin", "producer_sha256", "observed_utc", "capture", "facts"},
                     "evidence.fields")
                require(record["schema"] == WINDOWS_OBSERVATION_SCHEMA and record["binding"] == binding
                        and record["part"] == part, "evidence.binding")
                origin = "manual_declaration" if part == "entry_terminal" else "tool_measurement"
                require(record["origin"] == origin and signing._hex(record["producer_sha256"]), "evidence.origin")
                times[part] = stamp(record["observed_utc"])
                require(timedelta(0) <= now - times[part] <= timedelta(days=7), "evidence.stale_or_future")
                capture = file(record["capture"])
                require(capture.name.casefold() not in seen_files, "evidence.capture_reused")
                seen_files.add(capture.name.casefold())
                require(type(record["facts"]) is dict, "evidence.facts")
                facts[part], origins[part] = record["facts"], origin
            except (ValueError, RuntimeError, OSError, TypeError, KeyError, OverflowError) as exc:
                code = str(exc) if isinstance(exc, CheckpointError) else "missing_invalid_stale_or_conflicting"
                failures.append(f"{part}.{code}")
        if failures:
            continue
        try:
            target = facts["target"]
            keys(target, {"os", "build", "product_type", "architecture", "account", "elevated", "uac", "interactive"}, "target.fields")
            require(target["os"] in {"Windows 10", "Windows 11"} and type(target["product_type"]) is int
                    and target["product_type"] == 1 and target["architecture"] == "AMD64"
                    and isinstance(target["build"], str) and re.fullmatch(r"[0-9]{5,6}(?:\.[0-9]+)?", target["build"]) is not None
                    and target["account"] == "standard" and target["elevated"] is False
                    and target["uac"] is True and target["interactive"] is True, "target.consumer_user_uac")
            terminal = facts["entry_terminal"]
            keys(terminal, {"entry", "terminal", "exit_code", "timed_out", "launched_image_sha256", "pid", "coverage",
                            "package_role", "download_sha256", "feed_sha256", "restart_image_sha256", "check_interval_seconds"}, "entry.fields")
            expected_terminal = "cancelled" if case.startswith("cancel_") or case == "uac_deny" else (
                "removed" if case == "uninstall" else "recovered" if case == "rollback" else "completed")
            launched_role = "candidate_full_setup" if case in {"fresh_install", "uac_accept", "uac_deny", "cancel_install"} else (
                "baseline_exe" if case in {"upgrade", "automatic_update", "cancel_update"} else (
                    "candidate_updater" if case in {"uninstall", "cancel_uninstall"} else (
                        "baseline_setup" if case == "rollback" else "candidate_exe")))
            require(terminal["entry"] == entry and terminal["terminal"] == expected_terminal
                    and terminal["timed_out"] is False and type(terminal["exit_code"]) is int
                    and type(terminal["pid"]) is int and 0 < terminal["pid"] < 2**32
                    and terminal["launched_image_sha256"] == artifacts[launched_role]["file"]["sha256"]
                    and terminal["coverage"] == "all-supported-boundaries", "entry.terminal")
            if case in {"upgrade", "automatic_update"}:
                package = terminal["package_role"]
                require(package in {"candidate_full", "candidate_delta"} and package in artifacts
                        and terminal["download_sha256"] == artifacts[package]["file"]["sha256"]
                        and terminal["feed_sha256"] == artifacts["candidate_feed"]["file"]["sha256"]
                        and terminal["restart_image_sha256"] == artifacts["candidate_exe"]["file"]["sha256"]
                        and type(terminal["check_interval_seconds"]) is int and terminal["check_interval_seconds"] > 0,
                        "update.feed_package_restart")
            else:
                require(all(terminal[key] is None for key in ("package_role", "download_sha256", "feed_sha256", "restart_image_sha256", "check_interval_seconds")),
                        "entry.update_fields")
            before, after = facts["before_state"], facts["after_state"]
            before_image = "absent" if case in {"fresh_install", "uac_accept", "uac_deny", "cancel_install"} else (
                "candidate_exe" if case in {"uninstall", "cancel_uninstall", "rollback", "launch"} else "baseline_exe")
            after_image = "absent" if case in {"uac_deny", "cancel_install", "uninstall"} else (
                "baseline_exe" if case in {"cancel_update", "rollback"} else "candidate_exe")
            for state, image in ((before, before_image), (after, after_image)):
                keys(state, {"image", "image_sha256", "inventory_sha256", "registration", "shortcuts", "running_processes",
                             "trust_store_sha256", "acl_sha256", "profile_sha256", "unowned_files_sha256"}, "state.fields")
                require(state["image"] == image and type(state["running_processes"]) is int
                        and 0 <= state["running_processes"] <= 2 and signing._hex(state["inventory_sha256"])
                        and all(signing._hex(state[key]) for key in
                                ("trust_store_sha256", "acl_sha256", "profile_sha256", "unowned_files_sha256"))
                        and state["image_sha256"] == (None if image == "absent" else artifacts[image]["file"]["sha256"])
                        and state["registration"] == ("absent" if image == "absent" else "present")
                        and state["shortcuts"] == state["registration"], "state.image_registration")
                require(image != "absent" or state["running_processes"] == 0, "state.orphan_process")
            if case.startswith("cancel_") or case == "uac_deny":
                require(before == after, "cancellation.state_drift")
            require(before["unowned_files_sha256"] == after["unowned_files_sha256"], "state.unowned_files_drift")
            if case == "uninstall":
                require(before["profile_sha256"] == after["profile_sha256"], "state.uninstall_profile_drift")
            require(times["before_state"] <= times["entry_terminal"] <= times["after_state"], "state.time_order")
            require(times["target"] <= times["entry_terminal"] and times["signatures"] <= times["entry_terminal"]
                    and times["data"] >= times["entry_terminal"] and times["dpapi"] >= times["entry_terminal"],
                    "state.prerequisite_readback_time_order")
            signatures = facts["signatures"]
            pe_roles = {role for role in artifacts if role.endswith(("exe", "setup", "updater"))}
            keys(signatures, pe_roles, "signatures.coverage")
            for role, signature in signatures.items():
                keys(signature, {"sha256", "signer", "authenticode", "chain", "timestamp_utc"}, "signature.fields")
                require(signature["sha256"] == artifacts[role]["file"]["sha256"] and signature["signer"] == signing.SIGNER
                        and signature["authenticode"] == "Valid" and signature["chain"] == "native-observed"
                        and stamp(signature["timestamp_utc"]) <= times["signatures"], "signature.identity_trust_timestamp")
            data = facts["data"]
            keys(data, {"before", "after", "rollback_checkpoint_sha256", "compatibility"}, "data.fields")
            for state in (data["before"], data["after"]):
                keys(state, {"scope", "business", "manual_cells", "ledger", "config"}, "data.state_fields")
                require(all(signing._hex(value) for value in state.values()), "data.hashes")
            require(data["before"]["scope"] == data["after"]["scope"], "data.scope")
            if case not in {"fresh_install", "uac_accept"}:
                require(data["before"] == data["after"], "data.preservation")
            require(data["compatibility"] == "observed" and (signing._hex(data["rollback_checkpoint_sha256"])
                    if case == "rollback" else data["rollback_checkpoint_sha256"] is None), "data.rollback_compatibility")
            dpapi = facts["dpapi"]
            keys(dpapi, {"before_sha256", "after_sha256", "same_account_readback", "other_account_rejection"}, "dpapi.fields")
            empty_store = case in {"uac_deny", "cancel_install"}
            dpapi_observation = "absent-store-observed" if empty_store else "observed"
            require(all(signing._hex(dpapi[key]) for key in ("before_sha256", "after_sha256"))
                    and dpapi["same_account_readback"] == dpapi_observation
                    and dpapi["other_account_rejection"] == dpapi_observation,
                    "dpapi.readback_isolation")
            if empty_store:
                require(dpapi["after_sha256"] == hashlib.sha256(b"").hexdigest(), "dpapi.empty_store")
            if case not in {"fresh_install", "uac_accept"}:
                require(dpapi["before_sha256"] == dpapi["after_sha256"], "dpapi.preservation")
            result["cases"][case]["terminal_status"] = "unverified"
        except (ValueError, TypeError, KeyError, OverflowError) as exc:
            failures.append(str(exc) if isinstance(exc, CheckpointError) else "case.facts_invalid")
    issues.extend(f"{case}:{issue}" for case, row in result["cases"].items() for issue in row["issues"])
    result["contract_consistent"] = not issues
    result["terminal_status"] = "blocked" if issues else "unverified"
    return result


def _audit_checkpoint_cli(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Read-only current-source Windows evidence audit; never native PASS.")
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--checkpoint-sha256", required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--source-tree", required=True)
    parser.add_argument("--release-version", required=True)
    args = parser.parse_args(argv)
    try:
        from scripts import cloud_dev
    except ImportError:
        import cloud_dev
    try:
        cloud_dev.check_source(commit=args.source_commit, tree=args.source_tree)
        # Direct script execution has scripts/, not the repository, on sys.path.
        # Read the verified source bytes without importing application code.
        version = re.search(r'^__version__\s*=\s*"([^"]+)"',
                            (ROOT / "costflow/__init__.py").read_text(encoding="utf-8"), re.MULTILINE)
        if version is None or args.release_version != version[1]:
            raise ValueError("current version mismatch")
        report = audit_windows_checkpoint(args.checkpoint, args.checkpoint_sha256,
            {"commit": args.source_commit, "tree": args.source_tree, "release_version": args.release_version}, now=datetime.now(UTC))
        cloud_dev.check_source(commit=args.source_commit, tree=args.source_tree)
    except (RuntimeError, ValueError, OSError):
        report = {"ready": False, "terminal_status": "blocked", "native_acceptance_qualified": False,
                  "release_qualified": False, "missing_or_conflicting": ["current_checkout_or_version_mismatch"]}
    print(json.dumps(report, sort_keys=True))
    # Every result still needs the independently reviewed manual terminal.
    return 3


@dataclass(frozen=True)
class SandboxMappedFolder:
    host_folder: Path
    sandbox_folder: str
    read_only: bool = True


@dataclass(frozen=True)
class SignedBuildBinding:
    manifest_path: Path
    manifest_sha256: str
    binding: dict[str, str]
    commit: str
    tree: str
    source_archive_sha256: str
    signer_thumbprint: str
    artifacts: dict[str, dict[str, str]]
    schema: str = SIGNED_BUILD_SCHEMA
    current_candidate_inputs: dict | None = None
    business_evidence: dict | None = None


@dataclass(frozen=True)
class SignedGuiInputBundle:
    host_dir: Path
    sandbox_dir: str
    descriptors: dict[str, dict[str, object]]
    import_fixtures: list[dict[str, object]]
    credential_refs: dict[str, dict[str, str]]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_json_object(path: Path, *, label: str) -> dict:
    resolved = path.resolve()
    try:
        payload = json.loads(resolved.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} is unreadable") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{label} must contain an object")
    return payload


def _loopback_endpoint(value: str, *, label: str) -> str:
    text = str(value or "").strip().rstrip("/")
    parsed = urlsplit(text)
    if (
        parsed.scheme not in {"http", "https"}
        or str(parsed.hostname or "").casefold()
        not in {"127.0.0.1", "localhost", "::1"}
        or not parsed.port
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError(f"{label} must be an explicit loopback URL with a port")
    return text


def _credential_refs(raw: dict[str, dict[str, str]] | None) -> dict[str, dict[str, str]]:
    refs = raw or {
        "username": {
            "kind": "env",
            "name": "COSTFLOW_SIGNED_GUI_USERNAME",
        },
        "password": {
            "kind": "env",
            "name": "COSTFLOW_SIGNED_GUI_PASSWORD",
        },
        "anon_key": {
            "kind": "env",
            "name": "COSTFLOW_SIGNED_GUI_ANON_KEY",
        },
    }
    if set(refs) != {"username", "password", "anon_key"}:
        raise ValueError("signed GUI credential references are incomplete")
    clean: dict[str, dict[str, str]] = {}
    for label, raw_ref in refs.items():
        ref = raw_ref if isinstance(raw_ref, dict) else {}
        kind = str(ref.get("kind") or "").strip().casefold()
        if kind == "env":
            name = str(ref.get("name") or "").strip()
            if (
                set(ref) != {"kind", "name"}
                or not re.fullmatch(r"COSTFLOW_SIGNED_GUI_[A-Z0-9_]+", name)
            ):
                raise ValueError(f"signed GUI {label} environment reference is invalid")
            clean[label] = {"kind": "env", "name": name}
        elif kind == "dpapi_ref":
            service = str(ref.get("service") or "").strip()
            account = str(ref.get("account") or "").strip()
            if (
                set(ref) != {"kind", "service", "account"}
                or not service
                or not account
            ):
                raise ValueError(f"signed GUI {label} DPAPI reference is invalid")
            clean[label] = {
                "kind": "dpapi_ref",
                "service": service,
                "account": account,
            }
        else:
            raise ValueError(f"signed GUI {label} credential reference kind is invalid")
    return clean


def _stage_signed_gui_inputs(
    *,
    input_dir: Path,
    signed_build: SignedBuildBinding,
    candidate_behavior: Path,
    fixture_manifest: Path,
    runtime_manifest: Path,
    operation_manifest: Path,
    credential_refs: dict[str, dict[str, str]] | None,
    execution_input_dir: str = DEFAULT_SANDBOX_INPUT_DIR,
) -> SignedGuiInputBundle:
    target = input_dir.resolve()
    if target.exists():
        raise ValueError("signed GUI input directory must not already exist")
    sources = {
        "candidate_behavior": candidate_behavior.resolve(),
        "fixture_manifest": fixture_manifest.resolve(),
        "runtime_manifest": runtime_manifest.resolve(),
        "operation_manifest": operation_manifest.resolve(),
    }
    if any(not path.is_file() for path in sources.values()):
        raise ValueError("signed GUI input file is missing")
    candidate = _load_json_object(sources["candidate_behavior"], label="candidate behavior")
    if (
        candidate.get("schema") != SIGNED_GUI_CANDIDATE_SCHEMA
        or candidate.get("evidence_type") != "candidate_behavior"
        or candidate.get("status") != "GREEN"
        or candidate.get("candidate_behavior_ready") is not True
        or candidate.get("execution_performed") is False
        or str(candidate.get("acceptance_status") or "").casefold() == "unverified"
        or str(candidate.get("terminal_status") or "").casefold() == "unverified"
        or candidate.get("signed_gui_action_manifest") is None
        or not isinstance(candidate.get("signed_gui_input_binding"), dict)
        or candidate.get("release_binding") != signed_build.binding
    ):
        raise ValueError("candidate behavior is not signed-GUI ready")
    if signed_build.current_candidate_inputs is not None and (
        candidate.get("ready") is not True
        or candidate.get("release_version") != "2.4.6"
        or candidate.get("business_evidence") != signed_build.business_evidence
    ):
        raise ValueError("current candidate behavior must bind executed BUSINESS evidence")
    candidate_inputs = candidate["signed_gui_input_binding"]
    expected_candidate_inputs = {
        "candidate_fixture": "fixture_manifest",
        "runtime_required_manifest": "runtime_manifest",
        "operation_manifest": "operation_manifest",
    }
    if set(candidate_inputs) != set(expected_candidate_inputs):
        raise ValueError("candidate signed GUI input binding is incomplete")
    for candidate_label, source_label in expected_candidate_inputs.items():
        descriptor = candidate_inputs.get(candidate_label)
        source = sources[source_label]
        if (
            not isinstance(descriptor, dict)
            or Path(str(descriptor.get("path") or "")).resolve() != source
            or descriptor.get("size") != source.stat().st_size
            or str(descriptor.get("sha256") or "").strip().lower()
            != _sha256_file(source)
        ):
            raise ValueError(f"candidate signed GUI input changed: {candidate_label}")
    runtime = _load_json_object(sources["runtime_manifest"], label="runtime manifest")
    if runtime.get("schema") != SIGNED_GUI_RUNTIME_SCHEMA or runtime.get("ready") is not True:
        raise ValueError("signed GUI runtime manifest is not ready")
    operation = _load_json_object(sources["operation_manifest"], label="operation manifest")
    if (
        operation.get("schema") != SIGNED_GUI_OPERATION_SCHEMA
        or operation.get("ready") is not True
        or operation.get("scan_errors") != []
        or operation.get("binding")
        != {"commit": signed_build.commit, "tree": signed_build.tree}
    ):
        raise ValueError("signed GUI operation manifest is not ready or not exact-H bound")
    runtime_operation = (
        runtime.get("inputs", {}).get("current_entry_inventory")
        if isinstance(runtime.get("inputs"), dict)
        else {}
    )
    if (
        not isinstance(runtime_operation, dict)
        or runtime_operation.get("size") != sources["operation_manifest"].stat().st_size
        or str(runtime_operation.get("sha256") or "").strip().lower()
        != _sha256_file(sources["operation_manifest"])
    ):
        raise ValueError("runtime manifest does not bind the signed GUI operation manifest")

    fixture_payload = _load_json_object(
        sources["fixture_manifest"],
        label="fixture manifest",
    )
    fixture_rows = fixture_payload.get("signed_gui_import_fixtures")
    if not isinstance(fixture_rows, list):
        raise ValueError("fixture manifest has no signed GUI import fixtures")
    required_imports = {
        "source_speed_lark",
        "source_payment_lark",
        "source_ramp",
        "contract_ledger",
        "cost_code_dict",
        "off_process_cost",
        "project_area",
        "project_budget",
        "project_master",
        "vendor_master",
    }
    ramp_forms = {"other_ramp", "construction_ramp"}
    import_sources: dict[tuple[str, str], tuple[Path, dict[str, object]]] = {}
    for index, raw in enumerate(fixture_rows):
        if not isinstance(raw, dict):
            raise ValueError(f"signed GUI import fixture[{index}] is invalid")
        import_type = str(raw.get("import_type") or "").strip()
        form_key = str(raw.get("form_key") or "").strip().casefold()
        if import_type not in required_imports:
            raise ValueError(f"signed GUI import fixture type is invalid: {import_type}")
        if import_type == "source_ramp":
            if form_key not in ramp_forms:
                raise ValueError("signed GUI Ramp fixture form is invalid")
            allowed = {"import_type", "form_key", "file", "size", "sha256"}
        else:
            if form_key:
                raise ValueError(f"signed GUI import fixture form is forbidden: {import_type}")
            allowed = {"import_type", "file", "size", "sha256"}
        identity = (import_type, form_key)
        if set(raw) != allowed or identity in import_sources:
            raise ValueError(f"signed GUI import fixture identity is invalid: {identity}")
        raw_path = Path(str(raw.get("file") or ""))
        fixture_path = (
            raw_path
            if raw_path.is_absolute()
            else sources["fixture_manifest"].parent / raw_path
        ).resolve()
        size = raw.get("size")
        sha256 = str(raw.get("sha256") or "").strip().lower()
        if (
            not fixture_path.is_file()
            or not isinstance(size, int)
            or isinstance(size, bool)
            or size < 1
            or not _HEX64.fullmatch(sha256)
            or fixture_path.stat().st_size != size
            or _sha256_file(fixture_path) != sha256
        ):
            raise ValueError(f"signed GUI import fixture changed: {identity}")
        import_sources[identity] = (
            fixture_path,
            {
                "import_type": import_type,
                **({"form_key": form_key} if form_key else {}),
                "size": size,
                "sha256": sha256,
            },
        )
    expected_imports = {
        *((import_type, "") for import_type in required_imports - {"source_ramp"}),
        *(("source_ramp", form_key) for form_key in ramp_forms),
    }
    if set(import_sources) != expected_imports:
        raise ValueError("signed GUI import fixture matrix is incomplete")

    target.mkdir(parents=True)
    sandbox_dir = str(execution_input_dir)
    descriptors: dict[str, dict[str, object]] = {}
    for label, source in sources.items():
        destination = target / f"{label}.json"
        shutil.copyfile(source, destination)
        descriptors[label] = {
            "path": sandbox_dir + "\\" + destination.name,
            "size": destination.stat().st_size,
            "sha256": _sha256_file(destination),
        }
    staged_import_fixtures: list[dict[str, object]] = []
    for index, identity in enumerate(sorted(import_sources)):
        source, declared = import_sources[identity]
        suffix = source.suffix.lower() or ".bin"
        destination = target / f"import-{index:02d}-{identity[0]}{suffix}"
        shutil.copyfile(source, destination)
        staged_import_fixtures.append(
            {
                **declared,
                "path": sandbox_dir + "\\" + destination.name,
                "size": destination.stat().st_size,
                "sha256": _sha256_file(destination),
            }
        )
    return SignedGuiInputBundle(
        host_dir=target,
        sandbox_dir=sandbox_dir,
        descriptors=descriptors,
        import_fixtures=staged_import_fixtures,
        credential_refs=_credential_refs(credential_refs),
    )


def _resolved_child(root: Path, value: str, *, label: str) -> Path:
    raw = Path(str(value or ""))
    if raw.is_absolute():
        raise ValueError(f"{label} path must be relative to the release directory")
    resolved = (root / raw).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"{label} path escapes the release directory") from exc
    return resolved


def _load_signed_build_manifest(
    path: Path, *, release_dir: Path, release_version: str = RELEASE_VERSION,
    expected_source: dict[str, str] | None = None,
    business_scenario: Path | None = None, business_gate: Path | None = None,
) -> SignedBuildBinding:
    manifest_path = path.resolve()
    root = release_dir.resolve()
    try:
        manifest_path.relative_to(root)
    except ValueError as exc:
        raise ValueError("signed build manifest must be inside the release directory") from exc
    if release_version == "2.4.6":
        if expected_source is None or business_scenario is None or business_gate is None:
            raise ValueError("current signed GUI requires source pins and executed BUSINESS scenario/Gate")
        from costflow.app.signed_gui_acceptance import load_current_signed_gui_binding

        current = load_current_signed_gui_binding(
            signed_build_path=manifest_path, business_scenario_path=business_scenario,
            business_gate_path=business_gate, expected_source=expected_source,
        )
        artifacts = {}
        for asset in current["assets"]:
            asset_path = Path(asset["path"]).resolve()
            try:
                relative = asset_path.relative_to(root)
            except ValueError as exc:
                raise ValueError("current signed build asset escapes release directory") from exc
            label = "portable_zip" if asset["label"] == "portable" else asset["label"]
            artifacts[label] = {"path": relative.as_posix(), "sha256": asset["sha256"]}
        # Match the exact executable bytes in both immutable shipping archives.
        images = []
        for label, member in (("portable_zip", "current/CostFlow.exe"), ("full_nupkg", "lib/app/CostFlow.exe")):
            try:
                with zipfile.ZipFile(root / artifacts[label]["path"]) as archive:
                    entries = [entry for entry in archive.infolist() if entry.filename == member and not entry.is_dir()]
                    if len(entries) != 1 or entries[0].file_size < 1:
                        raise ValueError("current signed archive executable is missing or duplicated")
                    digest = hashlib.sha256()
                    with archive.open(entries[0]) as stream:
                        while chunk := stream.read(1024 * 1024):
                            digest.update(chunk)
                    images.append(digest.hexdigest())
            except (OSError, zipfile.BadZipFile) as exc:
                raise ValueError("current signed archive is unreadable") from exc
        if images[0] != images[1]:
            raise ValueError("current portable and full package executable mismatch")
        artifacts["portable_exe"] = {"path": artifacts["portable_zip"]["path"] + "::current/CostFlow.exe", "sha256": images[0]}
        binding = current["binding"]
        return SignedBuildBinding(
            manifest_path=manifest_path, manifest_sha256=_sha256_file(manifest_path),
            binding=binding, commit=binding["commit"], tree=binding["tree"],
            source_archive_sha256=binding["source_archive_sha256"],
            signer_thumbprint=current["signed_build"]["signer_thumbprint"], artifacts=artifacts,
            schema="costflow.product_recovery_signed_build.v1",
            current_candidate_inputs=current["inputs"], business_evidence=current["business_evidence"],
        )
    if release_version != RELEASE_VERSION:
        raise ValueError("signed GUI release version is unsupported")
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"signed build manifest is unreadable: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("schema") != SIGNED_BUILD_SCHEMA:
        raise ValueError(f"signed build manifest schema must equal {SIGNED_BUILD_SCHEMA}")
    if payload.get("release_version") != RELEASE_VERSION:
        raise ValueError(f"signed build release_version must equal {RELEASE_VERSION}")
    if "production_feed_url" in payload:
        raise ValueError("Phase 8 signed build manifest must not bind a production feed URL")

    binding = payload.get("binding")
    binding = binding if isinstance(binding, dict) else {}
    normalized_binding = {
        field: str(binding.get(field) or "").strip() for field in RELEASE_BINDING_FIELDS
    }
    normalized_binding["commit"] = normalized_binding["commit"].lower()
    normalized_binding["tree"] = normalized_binding["tree"].lower()
    for field in RELEASE_BINDING_FIELDS[4:]:
        normalized_binding[field] = normalized_binding[field].lower()
    commit = normalized_binding["commit"]
    tree = normalized_binding["tree"]
    archive = normalized_binding["source_archive_sha256"]
    signer = str(payload.get("signer_thumbprint") or "").strip().upper()
    if normalized_binding["release_version"] != RELEASE_VERSION:
        raise ValueError("signed build binding release_version must equal 2.2.2")
    if not _HEX40.fullmatch(commit):
        raise ValueError("signed build commit must be 40 hexadecimal characters")
    if not _HEX40.fullmatch(tree):
        raise ValueError("signed build tree must be 40 hexadecimal characters")
    if not _HEX64.fullmatch(archive):
        raise ValueError("signed build source archive SHA-256 is invalid")
    if not normalized_binding["source_archive_path"]:
        raise ValueError("signed build source archive path is missing")
    for field in RELEASE_BINDING_FIELDS[5:]:
        if not _HEX64.fullmatch(normalized_binding[field]):
            raise ValueError(f"signed build {field} is invalid")
    if not _HEX40.fullmatch(signer):
        raise ValueError("signed build signer thumbprint is invalid")

    raw_artifacts = payload.get("artifacts")
    if not isinstance(raw_artifacts, list):
        raise ValueError("signed build manifest artifacts must be an array")
    artifacts: dict[str, dict[str, str]] = {}
    for raw in raw_artifacts:
        if not isinstance(raw, dict):
            raise ValueError("signed build artifact must be an object")
        label = str(raw.get("label") or "").strip()
        if not label or label in artifacts:
            raise ValueError("signed build artifact labels must be unique and non-empty")
        expected = str(raw.get("sha256") or "").strip().lower()
        if not _HEX64.fullmatch(expected):
            raise ValueError(f"{label} SHA-256 is invalid")
        artifact_ref = str(raw.get("path") or "").strip()
        if label == "portable_exe":
            archive_ref, separator, member = artifact_ref.partition("::")
            if separator != "::" or member.replace("\\", "/") != "current/CostFlow.exe":
                raise ValueError(
                    "portable_exe must bind current/CostFlow.exe inside the portable ZIP"
                )
            archive_path = _resolved_child(root, archive_ref, label=label)
            if not archive_path.is_file():
                raise ValueError(f"{label} archive is missing: {archive_path}")
            try:
                with zipfile.ZipFile(archive_path) as portable_zip:
                    actual = hashlib.sha256(
                        portable_zip.read(member.replace("\\", "/"))
                    ).hexdigest()
            except (OSError, KeyError, zipfile.BadZipFile) as exc:
                raise ValueError(f"portable_exe is unreadable: {exc}") from exc
        else:
            artifact_path = _resolved_child(root, artifact_ref, label=label)
            if not artifact_path.is_file():
                raise ValueError(f"{label} artifact is missing: {artifact_path}")
            actual = _sha256_file(artifact_path)
        if actual != expected:
            raise ValueError(f"{label} SHA-256 mismatch")
        artifacts[label] = {"path": artifact_ref, "sha256": expected}

    required = {
        "setup",
        "portable_zip",
        "portable_exe",
        "full_nupkg",
        "full_setup",
        "feed",
    }
    missing = sorted(required - set(artifacts))
    if missing:
        raise ValueError(f"signed build manifest is missing artifacts: {missing}")
    if artifacts["setup"]["path"] != "CostFlow-win-Setup.exe":
        raise ValueError("setup artifact must be CostFlow-win-Setup.exe")
    if artifacts["portable_zip"]["path"] != "CostFlow-win-Portable.zip":
        raise ValueError("portable artifact must be CostFlow-win-Portable.zip")
    if artifacts["full_setup"]["path"] != "CostFlow-Full-Setup-2.2.2.exe":
        raise ValueError(
            "full_setup artifact must be CostFlow-Full-Setup-2.2.2.exe"
        )
    if artifacts["feed"]["path"] != "releases.win.json":
        raise ValueError("feed artifact must be releases.win.json")

    feed_payload = json.loads((root / "releases.win.json").read_text(encoding="utf-8-sig"))
    feed_assets = feed_payload.get("Assets") if isinstance(feed_payload, dict) else None
    if (
        not isinstance(feed_assets, list)
        or not feed_assets
        or any(
            str(item.get("Version") or "") != RELEASE_VERSION
            for item in feed_assets
            if isinstance(item, dict)
        )
    ):
        raise ValueError("local signed feed metadata is not bound to 2.2.2")
    return SignedBuildBinding(
        manifest_path=manifest_path,
        manifest_sha256=_sha256_file(manifest_path),
        binding=normalized_binding,
        commit=commit,
        tree=tree,
        source_archive_sha256=archive,
        signer_thumbprint=signer,
        artifacts=artifacts,
    )


def render_wsb_config(
    *,
    mapped_folders: list[Path | SandboxMappedFolder],
    logon_command: str,
) -> str:
    folder_xml: list[str] = []
    for folder in mapped_folders:
        if isinstance(folder, SandboxMappedFolder):
            host_folder = folder.host_folder
            sandbox_folder = folder.sandbox_folder
            read_only = folder.read_only
        else:
            host_folder = folder
            sandbox_folder = str(folder)
            read_only = True
        folder_xml.extend(
            [
                "    <MappedFolder>",
                f"      <HostFolder>{html.escape(str(host_folder))}</HostFolder>",
                f"      <SandboxFolder>{html.escape(sandbox_folder)}</SandboxFolder>",
                f"      <ReadOnly>{str(read_only).lower()}</ReadOnly>",
                "    </MappedFolder>",
            ]
        )
    return "\n".join(
        [
            "<Configuration>",
            "  <VGpu>Enable</VGpu>",
            "  <Networking>Enable</Networking>",
            "  <MappedFolders>",
            *folder_xml,
            "  </MappedFolders>",
            "  <LogonCommand>",
            f"    <Command>{html.escape(logon_command)}</Command>",
            "  </LogonCommand>",
            "</Configuration>",
            "",
        ]
    )


def write_wsb_config(
    *,
    output_path: Path,
    repo_root: Path = ROOT,
    release_dir: Path | None = None,
    evidence_dir: Path | None = None,
    signed_build_manifest: Path,
    candidate_behavior: Path,
    fixture_manifest: Path,
    runtime_manifest: Path,
    operation_manifest: Path,
    business_api_health_url: str = DEFAULT_BUSINESS_API_HEALTH_URL,
    supabase_url: str = DEFAULT_SUPABASE_URL,
    admin_api_url: str = DEFAULT_ADMIN_API_URL,
    credential_refs: dict[str, dict[str, str]] | None = None,
    release_version: str = RELEASE_VERSION,
) -> Path:
    if release_version != RELEASE_VERSION:
        raise ValueError("current 2.4.6 full evidence paths require an isolated Windows host; Sandbox mapping is unavailable")
    release_dir = release_dir or (repo_root / "release_out")
    evidence_dir = evidence_dir or (DEFAULT_ARTIFACT_DIR / "sandbox_evidence")
    release_dir.mkdir(parents=True, exist_ok=True)
    evidence_dir.mkdir(parents=True, exist_ok=True)
    release_dir = release_dir.resolve()
    evidence_dir = evidence_dir.resolve()
    signed_build = _load_signed_build_manifest(
        signed_build_manifest,
        release_dir=release_dir,
    )
    input_bundle = _stage_signed_gui_inputs(
        input_dir=output_path.with_suffix(".signed-gui-inputs"),
        signed_build=signed_build,
        candidate_behavior=candidate_behavior,
        fixture_manifest=fixture_manifest,
        runtime_manifest=runtime_manifest,
        operation_manifest=operation_manifest,
        credential_refs=credential_refs,
    )
    write_sandbox_acceptance_script(
        release_dir=release_dir,
        signed_build=signed_build,
        input_bundle=input_bundle,
        business_api_health_url=business_api_health_url,
        supabase_url=supabase_url,
        admin_api_url=admin_api_url,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    script_path = DEFAULT_SANDBOX_RELEASE_DIR + r"\Phase9-Sandbox-Acceptance.ps1"
    command = rf"powershell -NoProfile -ExecutionPolicy Bypass -File {script_path}"
    text = render_wsb_config(
        mapped_folders=[
            SandboxMappedFolder(
                host_folder=release_dir,
                sandbox_folder=DEFAULT_SANDBOX_RELEASE_DIR,
                read_only=True,
            ),
            SandboxMappedFolder(
                host_folder=evidence_dir,
                sandbox_folder=DEFAULT_SANDBOX_EVIDENCE_DIR,
                read_only=False,
            ),
            SandboxMappedFolder(
                host_folder=input_bundle.host_dir,
                sandbox_folder=input_bundle.sandbox_dir,
                read_only=True,
            ),
        ],
        logon_command=command,
    )
    output_path.write_text(text, encoding="utf-8")
    return output_path


def write_sandbox_acceptance_script(
    *,
    release_dir: Path,
    signed_build: SignedBuildBinding,
    input_bundle: SignedGuiInputBundle,
    business_api_health_url: str = DEFAULT_BUSINESS_API_HEALTH_URL,
    supabase_url: str = DEFAULT_SUPABASE_URL,
    admin_api_url: str = DEFAULT_ADMIN_API_URL,
    execution_release_root: str = DEFAULT_SANDBOX_RELEASE_DIR,
    execution_evidence_root: str = DEFAULT_SANDBOX_EVIDENCE_DIR,
    install_root: str = "",
    script_path: Path | None = None,
    installer_mode: str = "silent",
) -> Path:
    business_api_health_url = _loopback_endpoint(
        business_api_health_url,
        label="business API health URL",
    )
    business_api_url = business_api_health_url.removesuffix("/health")
    supabase_url = _loopback_endpoint(supabase_url, label="Supabase URL")
    admin_api_url = _loopback_endpoint(admin_api_url, label="Admin API URL")
    quoted_health_url = business_api_health_url.replace("'", "''")
    manifest_name = signed_build.manifest_path.name.replace("'", "''")
    manifest_sha256 = signed_build.manifest_sha256.upper()
    signer = signed_build.signer_thumbprint.upper()
    release_version = signed_build.binding["release_version"]
    current = signed_build.current_candidate_inputs is not None
    if installer_mode not in {"silent", "interactive"}:
        raise ValueError("installer mode must be silent or interactive")
    if installer_mode == "interactive" and (not current or not install_root):
        raise ValueError("interactive Full Setup requires the current isolated host entry")
    plan_schema = "costflow.signed_gui_acceptance.plan.v2" if current else SIGNED_GUI_PLAN_SCHEMA
    receipt_schema = "costflow.signed_gui_process_receipt.v2" if current else SIGNED_GUI_PROCESS_RECEIPT_SCHEMA
    acceptance_schema = "costflow.signed_gui_acceptance.v2" if current else "costflow.signed_gui_acceptance.v1"
    current_inputs_json = json.dumps(signed_build.current_candidate_inputs or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":")).replace("'", "''")
    current_inputs_init = f"$currentCandidateInputs = '{current_inputs_json}' | ConvertFrom-Json" if current else ""
    current_plan_input = "current_candidate_inputs = $currentCandidateInputs" if current else ""
    current_preflight = ""
    if current:
        for descriptor in [*signed_build.current_candidate_inputs.values(), *signed_build.business_evidence["producer_inputs"].values()]:
            path_text = str(descriptor["path"]).replace("'", "''")
            current_preflight += f"Assert-FileHash '{path_text}' '{descriptor['sha256']}' 'current BUSINESS/signed input'\n"
        artifacts_json = json.dumps([{"label": label, **value} for label, value in signed_build.artifacts.items()], sort_keys=True, separators=(",", ":")).replace("'", "''")
        artifact_source = f"('{artifacts_json}' | ConvertFrom-Json)"
    else:
        artifact_source = "$signedBuild.artifacts"
    commit = signed_build.commit
    tree = signed_build.tree
    archive_sha256 = signed_build.source_archive_sha256
    binding_json = json.dumps(
        signed_build.binding,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).replace("'", "''")
    input_descriptors_json = json.dumps(
        input_bundle.descriptors,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).replace("'", "''")
    import_fixtures_json = json.dumps(
        input_bundle.import_fixtures,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).replace("'", "''")
    credential_refs_json = json.dumps(
        input_bundle.credential_refs,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).replace("'", "''")
    quoted_business_api_url = business_api_url.replace("'", "''")
    quoted_supabase_url = supabase_url.replace("'", "''")
    quoted_admin_api_url = admin_api_url.replace("'", "''")
    quoted_release_root = str(execution_release_root).replace("'", "''")
    quoted_evidence_root = str(execution_evidence_root).replace("'", "''")
    quoted_install_root = str(install_root).replace("'", "''")
    setup_arguments = (
        "'/NORESTART'" if installer_mode == "interactive"
        else "'/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART'"
    )
    if quoted_install_root:
        if current:
            if any(character in str(install_root) for character in ('"', '\r', '\n')):
                raise ValueError("host install path cannot contain quotes or newlines")
            setup_arguments += ",'/DIR=\"" + quoted_install_root + "\"'"
        else:
            setup_arguments += ",'" + "/DIR=" + quoted_install_root + "'"
    if current:
        setup_arguments += ",('/LOG=\"' + $installLog + '\"')"
    binding_fields = ",".join(f"'{field}'" for field in RELEASE_BINDING_FIELDS)
    signed_binding_fields = ",".join(f"'{field}'" for field in (RELEASE_BINDING_FIELDS[1:5] if current else RELEASE_BINDING_FIELDS))
    # A successful scoped signed-GUI run cannot complete installer/update/UAC qualification.
    current_pending = ""
    if current:
        current_pending = "$result.gui_scope_passed = $ready\n$result.required_windows_gates = [ordered]@{ fresh_install_interactive='unverified'; upgrade='unverified'; automatic_update='unverified'; cancellation='unverified'; launch_interactive='unverified'; uninstall='unverified'; rollback='unverified' }\n$result.ready = $false\n$result.terminal_status = 'unverified'\n$ready = $false"
    approval_parameter = "param([string]$AcceptanceConfirmation)\n" if current else ""
    approval_guard = ""
    if current:
        confirmation = f"RUN COSTFLOW {release_version} SIGNED GUI {commit} {signed_build.binding['database_fingerprint']}"
        if installer_mode == "interactive":
            confirmation += " INTERACTIVE FULL SETUP ON DISPOSABLE SNAPSHOT-READY HOST"
        approval_guard = f"if ($AcceptanceConfirmation -cne '{confirmation}') {{ throw 'exact signed GUI execution approval is required' }}\nif ($env:OS -ne 'Windows_NT') {{ throw 'signed GUI requires Windows' }}\nif (Test-Path -LiteralPath $installRoot) {{ throw 'current signed GUI install root must be absent' }}\nif (Test-Path -LiteralPath $resultPath) {{ throw 'current signed GUI evidence already exists' }}\nif (@(Get-Process -Name CostFlow -ErrorAction SilentlyContinue).Count -gt 0) {{ throw 'current signed GUI host has pre-existing CostFlow processes' }}"
        if installer_mode == "interactive":
            approval_guard += "\nif (-not [Environment]::UserInteractive) { throw 'interactive Full Setup requires an interactive Windows session' }"
    setup_execution = r"""$setupProcess = Start-Process -FilePath $fullSetup -ArgumentList $setupArguments -PassThru
if ($setupProcess.WaitForExit(600000)) { $setupExitCode = $setupProcess.ExitCode } else { $setupTimedOut = $true; Stop-Process -Id $setupProcess.Id -Force -ErrorAction SilentlyContinue }"""
    installer_failure = ""
    if current:
        setup_execution = r"""$setupLaunchError = $null; $setupErrorHResult = $null
try {
  $setupProcess = Start-Process -FilePath $fullSetup -ArgumentList $setupArguments -PassThru
  $setupHandle = $setupProcess.Handle
  if ($setupProcess.WaitForExit(600000)) { $setupExitCode = $setupProcess.ExitCode } else { $setupTimedOut = $true; Stop-Process -Id $setupProcess.Id -Force -ErrorAction SilentlyContinue }
} catch {
  $setupLaunchError = $_.Exception.GetType().FullName
  $setupErrorHResult = $_.Exception.HResult
}"""
        # Preserve native cancel/failure/timeout observations without running the
        # application or converting a scoped installer result into GUI acceptance.
        installer_failure = rf"""
$installedCurrentPresent = Test-Path -LiteralPath (Join-Path $installRoot 'current\CostFlow.exe') -PathType Leaf
if ($null -ne $setupLaunchError -or $setupTimedOut -or $null -eq $setupExitCode -or $setupExitCode -ne 0 -or -not $installedCurrentPresent) {{
  $ready = $false
  $result = [ordered]@{{
    schema = '{acceptance_schema}'; evidence_type = 'signed_gui_acceptance'; release_version = '{release_version}'
    terminal_status = 'failed'; ready = $false; gui_scope_passed = $false
    binding = $expectedReleaseBinding; signer_thumbprint = $expectedSignerThumbprint
    input_manifest = [ordered]@{{ path=$inputManifestPath; sha256=$expectedManifestSha256 }}
    current_candidate_inputs = $currentCandidateInputs; fixture_runtime_inputs = $signedGuiInputs
    checks = [ordered]@{{
      installer_mode = '{installer_mode}'; setup_exit_code = $setupExitCode; setup_timed_out = $setupTimedOut
      setup_launch_error = $setupLaunchError; setup_error_hresult = $setupErrorHResult
      install_root_present = (Test-Path -LiteralPath $installRoot)
      installed_current_present = $installedCurrentPresent
      application_launched_by_acceptance = $false
      setup_log_path = $installLog
    }}
  }}
  {current_pending}
  # A native nonzero exit may be cancellation or failure; retain its actual code.
  $result.terminal_status = 'failed'
  Write-Utf8NoBom $resultPath ($result | ConvertTo-Json -Depth 30)
  exit 1
}}
"""
    portable_prepare = (
        f"$portableRoot = Join-Path $env:TEMP ('CostFlow-{release_version}-Portable-' + [guid]::NewGuid().ToString('N'))"
        if current else
        f"$portableRoot = Join-Path $env:TEMP 'CostFlow-{release_version}-Portable'\nRemove-Item -LiteralPath $portableRoot -Recurse -Force -ErrorAction SilentlyContinue"
    )
    script_path = script_path or (release_dir / "Phase9-Sandbox-Acceptance.ps1")
    text = rf"""{approval_parameter}$ErrorActionPreference = 'Stop'
$releaseRoot = '{quoted_release_root}'
$evidenceRoot = '{quoted_evidence_root}'
$installRoot = if ('{quoted_install_root}') {{ '{quoted_install_root}' }} else {{ Join-Path $env:LOCALAPPDATA 'CostFlow' }}
$resultPath = Join-Path $evidenceRoot 'phase9_sandbox_manifest.json'
{approval_guard}
$inputManifestPath = Join-Path $releaseRoot '{manifest_name}'
$expectedManifestSha256 = '{manifest_sha256}'
$expectedSignerThumbprint = '{signer}'
$expectedCommit = '{commit}'
$expectedTree = '{tree}'
$expectedSourceArchiveSha256 = '{archive_sha256}'
$expectedReleaseBinding = '{binding_json}' | ConvertFrom-Json
{current_inputs_init}
$signedGuiInputs = '{input_descriptors_json}' | ConvertFrom-Json
$signedGuiImportFixtures = '{import_fixtures_json}' | ConvertFrom-Json
$signedGuiCredentialRefs = '{credential_refs_json}' | ConvertFrom-Json
$candidateBusinessApiUrl = '{quoted_business_api_url}'
$candidateSupabaseUrl = '{quoted_supabase_url}'
$candidateAdminApiUrl = '{quoted_admin_api_url}'
$expectedAumid = 'Appid: velopack.CostFlow'
$installLog = Join-Path $evidenceRoot 'phase9_setup_install.log'
$launchLog = Join-Path $evidenceRoot 'phase9_launch.log'
$screenshot = Join-Path $evidenceRoot 'phase9_desktop_after_launch.png'
New-Item -ItemType Directory -Force -Path $evidenceRoot | Out-Null
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
function Write-Utf8NoBom($Path, $Value) {{
  [System.IO.File]::WriteAllText($Path, [string]$Value, $utf8NoBom)
}}
Write-Utf8NoBom (Join-Path $evidenceRoot 'phase9_sandbox_script_started.txt') (Get-Date).ToString('o')

function Assert-FileHash($Path, $Expected, $Label) {{
  if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {{ throw "$Label is missing: $Path" }}
  $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash
  if ($actual -ne $Expected) {{ throw "$Label SHA-256 mismatch" }}
}}

Assert-FileHash $inputManifestPath $expectedManifestSha256 'signed build manifest'
$signedBuild = Get-Content -LiteralPath $inputManifestPath -Raw | ConvertFrom-Json
if ($signedBuild.schema -ne '{signed_build.schema}' -or $signedBuild.release_version -ne '{release_version}') {{ throw 'signed build identity mismatch' }}
foreach ($field in @({signed_binding_fields})) {{
  if ($signedBuild.binding.$field -ne $expectedReleaseBinding.$field) {{ throw "signed build release binding mismatch: $field" }}
}}
if ($signedBuild.signer_thumbprint -ne $expectedSignerThumbprint) {{ throw 'signed build signer mismatch' }}

$byLabel = @{{}}
{current_preflight}
foreach ($artifact in {artifact_source}) {{ $byLabel[$artifact.label] = $artifact }}
foreach ($label in @('setup','portable_zip','full_nupkg','full_setup','feed')) {{
  $artifact = $byLabel[$label]
  if ($null -eq $artifact) {{ throw "signed build artifact is missing: $label" }}
  Assert-FileHash (Join-Path $releaseRoot $artifact.path) $artifact.sha256.ToUpper() $label
}}
$setup = Join-Path $releaseRoot $byLabel['setup'].path
$fullSetup = Join-Path $releaseRoot $byLabel['full_setup'].path
$portableZip = Join-Path $releaseRoot $byLabel['portable_zip'].path
{portable_prepare}
Expand-Archive -LiteralPath $portableZip -DestinationPath $portableRoot -Force
$portableExe = Join-Path $portableRoot 'current\CostFlow.exe'
Assert-FileHash $portableExe $byLabel['portable_exe'].sha256.ToUpper() 'portable_exe'
foreach ($signedExe in @($setup, $fullSetup, $portableExe)) {{
  $signature = Get-AuthenticodeSignature -LiteralPath $signedExe
  if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Thumbprint -ne $expectedSignerThumbprint) {{ throw "Authenticode mismatch: $signedExe" }}
}}

Add-Type @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class CostFlowWindowProbe {{
  public delegate bool EnumWindowsProc(IntPtr window, IntPtr parameter);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc callback, IntPtr parameter);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr window);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr window);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr window, int command);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr window);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern IntPtr GetWindow(IntPtr window, uint command);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr window, out uint processId);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr window, StringBuilder text, int count);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetClassName(IntPtr window, StringBuilder text, int count);
  [DllImport("user32.dll", EntryPoint="GetWindowLongPtrW")] static extern IntPtr GetWindowLongPtr64(IntPtr window, int index);
  [DllImport("user32.dll", EntryPoint="GetWindowLongW")] static extern IntPtr GetWindowLongPtr32(IntPtr window, int index);
  static long ExStyle(IntPtr window) {{ return (IntPtr.Size == 8 ? GetWindowLongPtr64(window, -20) : GetWindowLongPtr32(window, -20)).ToInt64(); }}
  public static long FindMainWindow(int[] processIds) {{
    var wanted = new HashSet<int>(processIds); IntPtr found = IntPtr.Zero;
    EnumWindows((window, parameter) => {{ uint pid; GetWindowThreadProcessId(window, out pid); var title = new StringBuilder(512); GetWindowText(window, title, title.Capacity); if (wanted.Contains((int)pid) && IsWindowVisible(window) && title.ToString().Trim() == "CostFlow_X" && GetWindow(window, 4) == IntPtr.Zero) {{ found = window; return false; }} return true; }}, IntPtr.Zero);
    return found.ToInt64();
  }}
  public static int ProcessId(long value) {{
    var window = new IntPtr(value); uint processId;
    if (window == IntPtr.Zero) return 0;
    GetWindowThreadProcessId(window, out processId);
    return (int)processId;
  }}
  public static bool HasWindowClass(int[] processIds, string wantedClass) {{
    var wanted = new HashSet<int>(processIds); bool found = false;
    EnumWindows((window, parameter) => {{ uint pid; GetWindowThreadProcessId(window, out pid); var name = new StringBuilder(256); GetClassName(window, name, name.Capacity); if (wanted.Contains((int)pid) && IsWindowVisible(window) && name.ToString() == wantedClass) {{ found = true; return false; }} return true; }}, IntPtr.Zero); return found;
  }}
  public static bool IsTaskbarEligible(long value) {{ var window = new IntPtr(value); return window != IntPtr.Zero && IsWindowVisible(window) && GetWindow(window, 4) == IntPtr.Zero && (ExStyle(window) & 0x80) == 0; }}
  public static bool MinimizeRestore(long value) {{ var window = new IntPtr(value); ShowWindow(window, 6); bool minimized = IsIconic(window); ShowWindow(window, 9); SetForegroundWindow(window); return minimized && !IsIconic(window) && GetForegroundWindow() == window; }}
  public static bool Foreground(long value) {{ var window = new IntPtr(value); ShowWindow(window, 9); SetForegroundWindow(window); return GetForegroundWindow() == window; }}
  public static string[] VisibleTextAll() {{ var results = new List<string>(); EnumWindows((window, parameter) => {{ if (IsWindowVisible(window)) {{ var text = new StringBuilder(1024); GetWindowText(window, text, text.Capacity); if (text.Length > 0) results.Add(text.ToString().Trim()); }} return true; }}, IntPtr.Zero); return results.ToArray(); }}
}}
'@

function Invoke-ProbeUrl($Name, $Url) {{
  try {{ $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 20 -MaximumRedirection 5; return [ordered]@{{ name=$Name; url=$Url; ok=($response.StatusCode -eq 200); status_code=[int]$response.StatusCode; error=$null }} }}
  catch {{ return [ordered]@{{ name=$Name; url=$Url; ok=$false; status_code=$null; error=$_.Exception.Message }} }}
}}

$setupExitCode = $null; $setupTimedOut = $false
Write-Utf8NoBom (Join-Path $evidenceRoot 'phase9_sandbox_setup_started.txt') (Get-Date).ToString('o')
$setupArguments = @({setup_arguments})
{setup_execution}
{installer_failure}
Start-Sleep -Seconds 3
Get-Process -Name CostFlow -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
$appExe = Join-Path $installRoot 'current\CostFlow.exe'
if (-not (Test-Path -LiteralPath $appExe -PathType Leaf)) {{ throw 'installed current CostFlow.exe is missing' }}

$selfOut = Join-Path $evidenceRoot 'self-test.stdout.txt'; $selfErr = Join-Path $evidenceRoot 'self-test.stderr.txt'
$self = Start-Process -FilePath $portableExe -ArgumentList '--self-test' -PassThru -RedirectStandardOutput $selfOut -RedirectStandardError $selfErr
$selfTimedOut = -not $self.WaitForExit(120000)
if ($selfTimedOut) {{ Stop-Process -Id $self.Id -Force -ErrorAction SilentlyContinue }}
$selfText = ((Get-Content $selfOut -Raw -ErrorAction SilentlyContinue) + "`n" + (Get-Content $selfErr -Raw -ErrorAction SilentlyContinue))
$selfTestOk = (-not $selfTimedOut) -and ($self.ExitCode -eq 0) -and ($selfText -match 'SELFTEST_OK') -and ($selfText -match '(?i)numpy') -and ($selfText -match '(?i)pandas')

$notepad = Start-Process notepad.exe -PassThru
$null = $notepad.WaitForInputIdle(10000); Start-Sleep -Milliseconds 500
[CostFlowWindowProbe]::ShowWindow($notepad.MainWindowHandle, 3) | Out-Null
[CostFlowWindowProbe]::SetForegroundWindow($notepad.MainWindowHandle) | Out-Null
$launchStartedAt = [DateTime]::UtcNow
$first = Start-Process -FilePath $appExe -PassThru
$deadline = [DateTime]::UtcNow.AddSeconds(60); $splashObserved = $false; $mainHwnd = 0
while ([DateTime]::UtcNow -lt $deadline -and $mainHwnd -eq 0) {{
  $ids = @(Get-Process -Name CostFlow -ErrorAction SilentlyContinue | ForEach-Object {{ $_.Id }})
  if ($ids.Count -gt 0) {{ $splashObserved = $splashObserved -or [CostFlowWindowProbe]::HasWindowClass([int[]]$ids, 'TkTopLevel'); $mainHwnd = [CostFlowWindowProbe]::FindMainWindow([int[]]$ids) }}
  Start-Sleep -Milliseconds 200
}}
$startupElapsedMs = [math]::Round(([DateTime]::UtcNow - $launchStartedAt).TotalMilliseconds, 3)
$loginOrMain = $mainHwnd -ne 0
$actualPid = if ($loginOrMain) {{ [CostFlowWindowProbe]::ProcessId($mainHwnd) }} else {{ 0 }}
$actualImagePath = $null
$actualImageSha256 = $null
$actualAuthenticodeStatus = $null
$actualSignerThumbprint = $null
$actualImagePathMatchesInstall = $false
$actualImageHashMatchesManifest = $false
$actualImageSignatureValid = $false
$actualImageError = $null
if ($actualPid -gt 0) {{
  try {{
    $actualProcess = Get-Process -Id $actualPid -ErrorAction Stop
    $actualImagePath = [System.IO.Path]::GetFullPath($actualProcess.Path)
    $expectedInstalledPath = [System.IO.Path]::GetFullPath($appExe)
    $actualImagePathMatchesInstall = $actualImagePath.Equals(
      $expectedInstalledPath,
      [System.StringComparison]::OrdinalIgnoreCase
    )
    $actualImageSha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $actualImagePath).Hash
    $actualImageHashMatchesManifest = (
      $actualImageSha256 -eq $byLabel['portable_exe'].sha256.ToUpper()
    )
    $actualSignature = Get-AuthenticodeSignature -LiteralPath $actualImagePath
    $actualAuthenticodeStatus = [string]$actualSignature.Status
    $actualSignerThumbprint = [string]$actualSignature.SignerCertificate.Thumbprint
    $actualImageSignatureValid = (
      $actualSignature.Status -eq 'Valid' -and
      $actualSignerThumbprint -eq $expectedSignerThumbprint
    )
  }}
  catch {{
    $actualImageError = $_.Exception.Message
  }}
}}
$taskbarEligible = $loginOrMain -and [CostFlowWindowProbe]::IsTaskbarEligible($mainHwnd)
Add-Type -AssemblyName UIAutomationClient
$aumidCondition = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::AutomationIdProperty, $expectedAumid)
$taskbarButton = [System.Windows.Automation.AutomationElement]::RootElement.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $aumidCondition)
$taskbarAumid = ($null -ne $taskbarButton) -and (-not $taskbarButton.Current.IsOffscreen)
$minimizeRestore = $loginOrMain -and [CostFlowWindowProbe]::MinimizeRestore($mainHwnd)

$second = Start-Process -FilePath $appExe -PassThru
$secondExited = $second.WaitForExit(15000)
$secondExitCode = if ($secondExited) {{ $second.ExitCode }} else {{ $null }}
$secondForeground = $secondExited -and ($secondExitCode -eq 0) -and [CostFlowWindowProbe]::Foreground($mainHwnd)
$visibleTexts = @([CostFlowWindowProbe]::VisibleTextAll())
$errorDialogs = @($visibleTexts | Where-Object {{ $_ -match '(?i)Unsupported 16-Bit|Unhandled exception|Setup error|Unable to import|required dependency numpy|_multiarray_umath|Traceback' }})
$probes = @(
  (Invoke-ProbeUrl -Name 'business_api_health' -Url '{quoted_health_url}')
)
$first | Stop-Process -Force -ErrorAction SilentlyContinue
Get-Process -Name CostFlow -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue

function Get-StringSha256($Value) {{
  $bytes = [System.Text.Encoding]::UTF8.GetBytes([string]$Value)
  $hash = [System.Security.Cryptography.SHA256]::Create().ComputeHash($bytes)
  return ([System.BitConverter]::ToString($hash)).Replace('-', '').ToLowerInvariant()
}}
function ConvertTo-CanonicalNode($Value) {{
  if ($null -eq $Value) {{ return $null }}
  if ($Value -is [string] -or $Value -is [ValueType]) {{ return $Value }}
  if ($Value -is [System.Collections.IDictionary]) {{
    $result = [ordered]@{{}}
    foreach ($key in @($Value.Keys | ForEach-Object {{ [string]$_ }} | Sort-Object)) {{
      $result[$key] = ConvertTo-CanonicalNode $Value[$key]
    }}
    return $result
  }}
  if ($Value -is [System.Collections.IEnumerable]) {{
    return @($Value | ForEach-Object {{ ConvertTo-CanonicalNode $_ }})
  }}
  $object = [ordered]@{{}}
  foreach ($property in @($Value.PSObject.Properties.Name | Sort-Object)) {{
    $object[$property] = ConvertTo-CanonicalNode $Value.$property
  }}
  return $object
}}
function Get-CanonicalSha256($Value) {{
  $canonical = ConvertTo-CanonicalNode $Value
  $json = $canonical | ConvertTo-Json -Compress -Depth 100
  return Get-StringSha256 $json
}}

$randomBytes = New-Object byte[] 32
[System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($randomBytes)
$challenge = ([System.BitConverter]::ToString($randomBytes)).Replace('-', '').ToLowerInvariant()
$planPath = Join-Path $evidenceRoot ('signed_gui_plan_' + $challenge + '.json')
$processReceiptPath = Join-Path $evidenceRoot ('signed_gui_process_receipt_' + $challenge + '.json')
if ((Test-Path -LiteralPath $planPath) -or (Test-Path -LiteralPath $processReceiptPath)) {{
  throw 'signed GUI one-use challenge path already exists'
}}
$plan = [ordered]@{{
  schema = '{plan_schema}'
  release_version = '{release_version}'
  {current_plan_input}
  challenge_sha256 = (Get-StringSha256 $challenge)
  binding = $expectedReleaseBinding
  candidate_endpoint = [ordered]@{{
    business_api_url = $candidateBusinessApiUrl
    supabase_url = $candidateSupabaseUrl
    admin_api_url = $candidateAdminApiUrl
    database_fingerprint = $expectedReleaseBinding.database_fingerprint
    environment = 'disposable'
    production = $false
  }}
  inputs = $signedGuiInputs
  import_fixtures = $signedGuiImportFixtures
  credential_refs = $signedGuiCredentialRefs
}}
Write-Utf8NoBom $planPath ($plan | ConvertTo-Json -Depth 30)
$planSha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $planPath).Hash.ToLowerInvariant()
$innerArgs = @(
  '--signed-gui-acceptance',
  '--signed-gui-plan', ('"' + $planPath + '"'),
  '--signed-gui-plan-sha256', $planSha256,
  '--signed-gui-challenge', $challenge,
  '--signed-gui-receipt', ('"' + $processReceiptPath + '"')
)
$inner = Start-Process -FilePath $appExe -ArgumentList $innerArgs -PassThru
$innerPid = $inner.Id
$innerProcess = Get-Process -Id $innerPid -ErrorAction Stop
$innerImagePath = [System.IO.Path]::GetFullPath($innerProcess.Path)
$innerImageSha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $innerImagePath).Hash
$innerSignature = Get-AuthenticodeSignature -LiteralPath $innerImagePath
$innerExited = $inner.WaitForExit(900000)
if (-not $innerExited) {{
  Stop-Process -Id $innerPid -Force -ErrorAction SilentlyContinue
  throw 'signed GUI process timed out'
}}
if ($inner.ExitCode -ne 0) {{ throw "signed GUI process failed: $($inner.ExitCode)" }}
if (-not (Test-Path -LiteralPath $processReceiptPath -PathType Leaf)) {{
  throw 'signed GUI process receipt is missing'
}}
$processReceipt = Get-Content -LiteralPath $processReceiptPath -Raw | ConvertFrom-Json
if (
  $processReceipt.schema -ne '{receipt_schema}' -or
  $processReceipt.release_version -ne '{release_version}' -or
  $processReceipt.ready -ne $true -or
  $processReceipt.challenge -ne $challenge -or
  $processReceipt.challenge_sha256 -ne (Get-StringSha256 $challenge)
) {{ throw 'signed GUI process receipt identity mismatch' }}
foreach ($field in @({binding_fields})) {{
  if ($processReceipt.binding.$field -ne $expectedReleaseBinding.$field) {{
    throw "signed GUI process release binding mismatch: $field"
  }}
}}
if (
  $processReceipt.process.frozen -ne $true -or
  $processReceipt.process.pid -ne $innerPid -or
  -not $processReceipt.process.image_path.Equals(
    $innerImagePath,
    [System.StringComparison]::OrdinalIgnoreCase
  ) -or
  $processReceipt.process.image_sha256.ToUpperInvariant() -ne $innerImageSha256
) {{ throw 'signed GUI inner/outer process witness mismatch' }}
if (
  $innerImageSha256 -ne $byLabel['portable_exe'].sha256.ToUpper() -or
  $innerSignature.Status -ne 'Valid' -or
  $innerSignature.SignerCertificate.Thumbprint -ne $expectedSignerThumbprint
) {{ throw 'signed GUI actual process image is not the signed asset' }}

$innerCategories = @(
  'login','views_14','menus_toolbars_context','search_filter_sort',
  'edit_delete_restore','link_copy','imports_11_export','ramp_forms_2_preview',
  'languages_zh_en','revision_hash_sse','error_dialogs_diagnostics'
)
$seenReceiptIds = @{{}}
foreach ($action in @($processReceipt.actions)) {{
  $receiptId = [string]$action.receipt_id
  if (
    [string]::IsNullOrWhiteSpace($receiptId) -or
    $seenReceiptIds.ContainsKey($receiptId) -or
    $action.result -ne 'PASS' -or
    [string]::IsNullOrWhiteSpace([string]$action.operation_id) -or
    [string]::IsNullOrWhiteSpace([string]$action.semantic_control_id) -or
    [int]$action.signal_count -lt 1
  ) {{ throw 'signed GUI action receipt is invalid or duplicated' }}
  $seenReceiptIds[$receiptId] = $true
}}
if ($processReceipt.actions_sha256 -ne (Get-CanonicalSha256 @($processReceipt.actions))) {{
  throw 'signed GUI action receipt hash mismatch'
}}
foreach ($category in $innerCategories) {{
  $row = $processReceipt.matrix.$category
  if ($null -eq $row -or $row.ready -ne $true) {{
    throw "signed GUI process category is not GREEN: $category"
  }}
  $required = @($row.required | Sort-Object)
  $passed = @($row.passed | Sort-Object)
  if ($required.Count -eq 0 -or @($required | Select-Object -Unique).Count -ne $required.Count) {{
    throw "signed GUI process category identities are invalid: $category"
  }}
  if (@(Compare-Object $required $passed).Count -ne 0) {{
    throw "signed GUI process category is incomplete: $category"
  }}
}}
$responsePayload = [ordered]@{{
  challenge = $challenge
  plan_sha256 = $planSha256
  pid = $innerPid
  image_sha256 = $innerImageSha256.ToLowerInvariant()
  actions_sha256 = $processReceipt.actions_sha256
}}
if (
  $processReceipt.challenge_response_payload.challenge -ne $responsePayload.challenge -or
  $processReceipt.challenge_response_payload.plan_sha256 -ne $responsePayload.plan_sha256 -or
  $processReceipt.challenge_response_payload.pid -ne $responsePayload.pid -or
  $processReceipt.challenge_response_payload.image_sha256 -ne $responsePayload.image_sha256 -or
  $processReceipt.challenge_response_payload.actions_sha256 -ne $responsePayload.actions_sha256 -or
  $processReceipt.challenge_response -ne (Get-CanonicalSha256 $responsePayload)
) {{ throw 'signed GUI random challenge response mismatch' }}

$actualPid = $innerPid
$actualImagePath = $innerImagePath
$actualImageSha256 = $innerImageSha256
$actualAuthenticodeStatus = [string]$innerSignature.Status
$actualSignerThumbprint = [string]$innerSignature.SignerCertificate.Thumbprint
$actualImagePathMatchesInstall = $innerImagePath.Equals(
  [System.IO.Path]::GetFullPath($appExe),
  [System.StringComparison]::OrdinalIgnoreCase
)
$actualImageHashMatchesManifest = (
  $innerImageSha256 -eq $byLabel['portable_exe'].sha256.ToUpper()
)
$actualImageSignatureValid = (
  $innerSignature.Status -eq 'Valid' -and
  $actualSignerThumbprint -eq $expectedSignerThumbprint
)
$actualImageError = $null
$processReceiptDescriptor = [ordered]@{{
  path = [System.IO.Path]::GetFileName($processReceiptPath)
  size = (Get-Item -LiteralPath $processReceiptPath).Length
  sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $processReceiptPath).Hash.ToLowerInvariant()
}}
$highRiskMatrix = [ordered]@{{
  install_start_single_instance = (($setupExitCode -eq 0) -and (-not $setupTimedOut) -and $selfTestOk -and $splashObserved -and $loginOrMain -and ($actualPid -gt 0) -and $secondForeground)
  full_setup_fresh_install_start_login = (($setupExitCode -eq 0) -and (-not $setupTimedOut) -and $loginOrMain -and ($actualPid -gt 0))
  minimize_restore_taskbar = ($taskbarEligible -and $taskbarAumid -and $minimizeRestore)
  login = [bool]$processReceipt.matrix.login.ready
  views_14 = [bool]$processReceipt.matrix.views_14.ready
  menus_toolbars_context = [bool]$processReceipt.matrix.menus_toolbars_context.ready
  search_filter_sort = [bool]$processReceipt.matrix.search_filter_sort.ready
  edit_delete_restore = [bool]$processReceipt.matrix.edit_delete_restore.ready
  link_copy = [bool]$processReceipt.matrix.link_copy.ready
  imports_11_export = [bool]$processReceipt.matrix.imports_11_export.ready
  ramp_forms_2_preview = [bool]$processReceipt.matrix.ramp_forms_2_preview.ready
  languages_zh_en = [bool]$processReceipt.matrix.languages_zh_en.ready
  revision_hash_sse = [bool]$processReceipt.matrix.revision_hash_sse.ready
  error_dialogs_diagnostics = (
    [bool]$processReceipt.matrix.error_dialogs_diagnostics.ready -and
    ($errorDialogs.Count -eq 0) -and
    (($probes | Where-Object {{ -not $_.ok }}).Count -eq 0)
  )
  lightweight_performance = ($startupElapsedMs -le 5000)
}}
$ready = ($actualImagePathMatchesInstall -and $actualImageHashMatchesManifest -and $actualImageSignatureValid -and (($highRiskMatrix.Values | Where-Object {{ -not $_ }}).Count -eq 0))
$result = [ordered]@{{
  schema = '{acceptance_schema}'; evidence_type = 'signed_gui_acceptance'; release_version = '{release_version}'
  terminal_status = if ($ready) {{ 'passed' }} else {{ 'failed' }}; ready = $ready
  binding = $expectedReleaseBinding
  signer_thumbprint = $expectedSignerThumbprint
  version_identity = [ordered]@{{ about_version='{release_version}'; installer_version='{release_version}' }}
  input_manifest = [ordered]@{{ path=$inputManifestPath; sha256=$expectedManifestSha256 }}
  process_receipt = $processReceiptDescriptor
  launched_image = [ordered]@{{
    pid=$actualPid
    path=$actualImagePath
    sha256=$actualImageSha256
    expected_sha256=$byLabel['portable_exe'].sha256.ToUpper()
    path_matches_installed=$actualImagePathMatchesInstall
    hash_matches_signed_manifest=$actualImageHashMatchesManifest
    authenticode_status=$actualAuthenticodeStatus
    signer_thumbprint=$actualSignerThumbprint
    signature_valid=$actualImageSignatureValid
    error=$actualImageError
  }}
  checks = [ordered]@{{
    installer_mode='{installer_mode}'
    setup_exit_code=$setupExitCode; setup_timed_out=$setupTimedOut; self_test=$selfTestOk
    splash=$splashObserved; login_or_main=$loginOrMain; taskbar=$taskbarEligible; aumid=$taskbarAumid
    minimize_restore=$minimizeRestore
    second_launch=[ordered]@{{ exited=$secondExited; exit_code=$secondExitCode; foregrounded_first=$secondForeground }}
    zero_error_dialogs=($errorDialogs.Count -eq 0); error_dialogs=@($errorDialogs); probes=@($probes)
    startup_elapsed_ms=$startupElapsedMs
    high_risk_matrix=$highRiskMatrix
  }}
}}
{current_pending}
$resultJson = $result | ConvertTo-Json -Depth 10
Write-Utf8NoBom $resultPath $resultJson
Write-Utf8NoBom $launchLog $resultJson
if (-not $ready) {{ exit 1 }}
"""
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(text, encoding="utf-8")
    return script_path


def write_host_acceptance_script(
    *,
    output_path: Path,
    release_dir: Path,
    evidence_dir: Path,
    install_dir: Path,
    signed_build_manifest: Path,
    candidate_behavior: Path,
    fixture_manifest: Path,
    runtime_manifest: Path,
    operation_manifest: Path,
    business_api_health_url: str = DEFAULT_BUSINESS_API_HEALTH_URL,
    supabase_url: str = DEFAULT_SUPABASE_URL,
    admin_api_url: str = DEFAULT_ADMIN_API_URL,
    credential_refs: dict[str, dict[str, str]] | None = None,
    release_version: str = RELEASE_VERSION,
    expected_source: dict[str, str] | None = None,
    business_scenario: Path | None = None,
    business_gate: Path | None = None,
    installer_mode: str = "silent",
) -> Path:
    """Write the canonical signed-GUI witness for a task-owned Windows host install.

    Interactive mode enables the native Full Setup wizard and cancellation on
    an authorized disposable, snapshot-ready Windows host. It never qualifies
    UAC, cancellation, upgrade, uninstall or rollback from installer exit alone.
    """

    if installer_mode not in {"silent", "interactive"}:
        raise ValueError("installer mode must be silent or interactive")
    if installer_mode == "interactive" and release_version != "2.4.6":
        raise ValueError("interactive Full Setup requires the current isolated host entry")

    release_root = release_dir.resolve()
    evidence_root = evidence_dir.resolve()
    install_root = install_dir.resolve()
    output = output_path.resolve()
    if release_version == "2.4.6" and any(
        character in str(install_root) for character in ('"', '\r', '\n')
    ):
        raise ValueError("host install path cannot contain quotes or newlines")
    if install_root.exists():
        raise ValueError("host signed GUI install directory must not already exist")
    if output.exists():
        raise ValueError("host signed GUI acceptance script must not already exist")
    evidence_root.mkdir(parents=True, exist_ok=True)
    signed_build = _load_signed_build_manifest(
        signed_build_manifest,
        release_dir=release_root,
        release_version=release_version, expected_source=expected_source,
        business_scenario=business_scenario, business_gate=business_gate,
    )
    input_dir = evidence_root / "signed-gui-inputs"
    input_bundle = _stage_signed_gui_inputs(
        input_dir=input_dir,
        signed_build=signed_build,
        candidate_behavior=candidate_behavior,
        fixture_manifest=fixture_manifest,
        runtime_manifest=runtime_manifest,
        operation_manifest=operation_manifest,
        credential_refs=credential_refs,
        execution_input_dir=str(input_dir),
    )
    return write_sandbox_acceptance_script(
        release_dir=release_root,
        signed_build=signed_build,
        input_bundle=input_bundle,
        business_api_health_url=business_api_health_url,
        supabase_url=supabase_url,
        admin_api_url=admin_api_url,
        execution_release_root=str(release_root),
        execution_evidence_root=str(evidence_root),
        install_root=str(install_root),
        script_path=output,
        installer_mode=installer_mode,
    )


def main() -> int:
    if sys.argv[1:2] == ["audit-checkpoint"]:
        return _audit_checkpoint_cli(sys.argv[2:])
    parser = argparse.ArgumentParser(description="Generate Phase 9 Windows Sandbox config.")
    parser.add_argument(
        "--output",
        default=str(DEFAULT_ARTIFACT_DIR / "CostFlow-Phase9-Clean.wsb"),
        help="Path to write the .wsb config.",
    )
    parser.add_argument(
        "--release-dir",
        default=str(ROOT / "release_out"),
        help="Host release_out directory to map into the sandbox.",
    )
    parser.add_argument(
        "--evidence-dir",
        default=str(DEFAULT_ARTIFACT_DIR / "sandbox_evidence"),
        help="Host directory to receive Sandbox acceptance evidence.",
    )
    parser.add_argument(
        "--signed-build-manifest",
        type=Path,
        required=True,
        help="Immutable costflow.signed_build.v1 manifest inside --release-dir.",
    )
    parser.add_argument("--candidate-behavior", type=Path, required=True)
    parser.add_argument("--fixture-manifest", type=Path, required=True)
    parser.add_argument("--runtime-manifest", type=Path, required=True)
    parser.add_argument("--operation-manifest", type=Path, required=True)
    parser.add_argument("--release-version", choices=("2.2.2", "2.4.6"), default=RELEASE_VERSION)
    parser.add_argument("--source-commit")
    parser.add_argument("--source-tree")
    parser.add_argument("--business-scenario", type=Path)
    parser.add_argument("--business-gate", type=Path)
    parser.add_argument(
        "--business-api-health-url",
        default=DEFAULT_BUSINESS_API_HEALTH_URL,
        help="Loopback disposable Business API health endpoint used by Sandbox acceptance.",
    )
    parser.add_argument("--supabase-url", default=DEFAULT_SUPABASE_URL)
    parser.add_argument("--admin-api-url", default=DEFAULT_ADMIN_API_URL)
    parser.add_argument(
        "--execution-target",
        choices=("sandbox", "host"),
        default="sandbox",
    )
    parser.add_argument("--install-dir", type=Path)
    parser.add_argument(
        "--installer-mode", choices=("silent", "interactive"), default="silent",
        help="Current host only: show native Full Setup for install/cancel observation; requires separately authorized disposable snapshot-ready Windows session",
    )
    args = parser.parse_args()
    if args.installer_mode == "interactive" and (
        args.execution_target != "host" or args.release_version != "2.4.6"
    ):
        parser.error("interactive Full Setup requires --execution-target host --release-version 2.4.6")
    common = {
        "output_path": Path(args.output),
        "release_dir": Path(args.release_dir),
        "evidence_dir": Path(args.evidence_dir),
        "signed_build_manifest": args.signed_build_manifest,
        "candidate_behavior": args.candidate_behavior,
        "fixture_manifest": args.fixture_manifest,
        "runtime_manifest": args.runtime_manifest,
        "operation_manifest": args.operation_manifest,
        "business_api_health_url": args.business_api_health_url,
        "supabase_url": args.supabase_url,
        "admin_api_url": args.admin_api_url,
        "release_version": args.release_version,
    }
    if args.execution_target == "host":
        if args.install_dir is None:
            parser.error("--install-dir is required for --execution-target host")
        output = write_host_acceptance_script(
            **common,
            install_dir=args.install_dir,
            expected_source={"commit": args.source_commit, "tree": args.source_tree},
            business_scenario=args.business_scenario, business_gate=args.business_gate,
            installer_mode=args.installer_mode,
        )
    else:
        output = write_wsb_config(**common)
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
