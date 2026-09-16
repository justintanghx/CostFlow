"""Collect the live desktop/runtime performance evidence for the 2.2.2 staging gate.

This runner does not invent a business mutation and does not own network
shaping.  Two staging identities and their login material are read exclusively
from the process environment.  A hash-bound, non-secret scenario selects disposable
staging records and supplies the matching restore action.  Normal and weak
network profiles must each be backed by machine evidence from the active
shaping tool; missing endpoints, sessions, restore steps or shaping evidence
fail closed.

Example (credentials are environment-only and intentionally omitted)::

    python scripts/phase9_staging_client_performance.py ^
      --business-scenario staging/business-scenario.json ^
      --business-gate staging/business-gate.json ^
      --scenario staging/performance-scenario.json ^
      --normal-network-evidence staging/network-normal.json ^
      --weak-network-evidence staging/network-weak.json ^
      --output staging/client-performance.json

The live command must run on the exact integrated H.  A one-sample qualification
repair may use ``--qualification-admission`` with a repository-external manifest
that binds the exact authorized dirty file bytes and full binary diff; omission
retains the formal clean-exact-H requirement.  Unit tests use fakes; they are not
live performance evidence.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import re
import ssl
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, datetime
from pathlib import Path
from types import MethodType
from typing import Any
from urllib.parse import urlencode, urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.phase7s_event_loop_contract import (  # noqa: E402
    EVENT_LOOP_SAMPLE_CLASSES,
    build_event_loop_contract,
    validate_event_loop_contract,
)
from scripts.phase9_terminal_credentials import safe_exception_evidence  # noqa: E402

load_business_performance_binding: Any = None

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_HEX40 = re.compile(r"^[0-9a-f]{40}$")
_SENSITIVE_KEY = re.compile(r"(?:token|secret|password|dsn|authorization|cookie)", re.I)

ZERO_RECOMPUTE_EVENTS = (
    "startup",
    "login",
    "view_navigation",
    "hot_view",
    "sort",
    "filter",
    "unrelated_edit",
)
REQUIRED_METRIC_NAMES = (
    "startup_ms",
    "login_session_ready_ms",
    "main_interactive_ms",
    "view_navigation_feedback_ms",
    "hot_view_ms",
    "cold_view_500_ms",
    "sort_ms",
    "filter_ms",
    "unrelated_edit_pending_ms",
    "cell_pending_ms",
    "cell_confirm_ms",
    "current_client_repaint_ms",
    "second_client_sse_normal_ms",
    "second_client_sse_weak_ms",
    "incremental_projection_ms",
    "task_progress_interval_ms",
    "task_cancel_ms",
    "server_query_500_ms",
    "large_gzip_transfer_ms",
)

R1_PROFILES = ("normal", "3Mbps")
R1_CANONICAL_VIEW_KEYS = (
    "cost_summary",
    "cost_summary_detail",
    "project_info",
    "project_budget",
    "flow",
    "contract_ledger",
    "off_process_cost",
    "cost_code",
    "supplier",
    "metrics",
    "fee_category",
    "payment",
    "cost_report",
    "cost_code_dict",
)
R1_PROFILE_METRIC_NAMES = (
    "direct_user_operation",
    "cold_async_publication",
    "cold_end_to_end",
    "hot_end_to_end",
)
R1_CLASSIFICATION_COUNTS = {
    "primary_operations": 168,
    "direct_user_operation": 168,
    "cold_async_publication": 84,
    "cold_end_to_end": 84,
    "hot_end_to_end": 84,
    "startup": 6,
    "login": 6,
    "main_interactive": 6,
    "second_client_consistency": 84,
}
R1_REQUIRED_AUTHORITY_INPUTS = (
    "snapshot_dump",
    "product_fixture",
    "import_fixture_manifest",
    "runtime_manifest",
    "business_gate",
)


class SamplingError(RuntimeError):
    """A required live measurement or identity proof is missing."""


class _StageEvidence:
    """Persist secret-free sampler phase boundaries as they happen."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._started = time.perf_counter()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("", encoding="utf-8")

    def mark(self, stage: str, **fields: Any) -> None:
        payload = {
            "stage": str(stage),
            "monotonic_ms": round((time.perf_counter() - self._started) * 1_000.0, 3),
            **fields,
        }
        with self.path.open("a", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=True, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())


class _InteractiveGapSampler:
    """Collect class-bound interactive durations and async timer gaps."""

    def __init__(
        self,
        *,
        timer,
        probe,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._timer = timer
        self._probe = probe
        self._clock = clock
        self._active = False
        self._previous: float | None = None
        self._stage: str | None = None
        self._sample_class: str | None = None
        self._class_samples: dict[str, list[tuple[str, float]]] = {
            sample_class: [] for sample_class in EVENT_LOOP_SAMPLE_CLASSES
        }

    def pause(self) -> None:
        self._timer.stop()
        self._active = False
        self._previous = None
        self._stage = None
        self._sample_class = None

    def resume(self, *, sample_class: str, stage: str) -> None:
        self._timer.stop()
        self._probe.reset()
        observed = self._clock()
        self._previous = observed
        self._stage = str(stage)
        self._sample_class = str(sample_class)
        self._probe.record(observed)
        self._active = True
        self._timer.start()

    def set_stage(self, stage: str) -> None:
        if self._active:
            self._stage = str(stage)

    def record(self) -> None:
        if (
            not self._active
            or self._previous is None
            or self._stage is None
            or self._sample_class is None
        ):
            return
        observed = self._clock()
        self.record_duration(
            sample_class=self._sample_class,
            stage=self._stage,
            duration_ms=max(0.0, (observed - self._previous) * 1_000.0),
        )
        self._previous = observed
        self._probe.record(observed)

    def record_duration(
        self,
        *,
        sample_class: str,
        stage: str,
        duration_ms: float,
    ) -> None:
        if sample_class not in self._class_samples:
            raise SamplingError(f"unknown event-loop sample class: {sample_class}")
        value = float(duration_ms)
        if not math.isfinite(value) or value < 0:
            raise SamplingError("event-loop duration must be finite and non-negative")
        self._class_samples[sample_class].append((str(stage), value))

    def evidence(self) -> dict[str, Any]:
        return build_event_loop_contract(self._class_samples)

    def sample_values(self, sample_class: str) -> list[float]:
        if sample_class not in self._class_samples:
            raise SamplingError(f"unknown event-loop sample class: {sample_class}")
        return [float(value) for _stage, value in self._class_samples[sample_class]]


class _Session:
    def __init__(
        self,
        *,
        label: str,
        token: str,
        session_id: str,
        account_id: str,
        org_id: str,
        project_id: str,
    ) -> None:
        self.label = label
        self.token = token
        self.session_id = session_id
        self.account_id = account_id
        self.org_id = org_id
        self.project_id = project_id

    def public_identity(self) -> dict[str, str]:
        return {
            "label": self.label,
            "account_hash": _digest_text(self.account_id),
            "session_hash": _digest_text(self.session_id),
            "scope_hash": _digest_text(f"{self.org_id}\n{self.project_id}"),
        }


class _LoginCredentials:
    def __init__(self, *, username: str, password: str) -> None:
        self.username = username
        self.password = password


def _digest_text(value: str) -> str:
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _r1_cli_argv_sha256(argv: Sequence[str] | None = None) -> str:
    values = list(sys.argv[1:] if argv is None else argv)
    return hashlib.sha256(
        json.dumps(values, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _r1_environment_descriptor_sha256(
    environment: Mapping[str, str] | None = None,
) -> str:
    source = os.environ if environment is None else environment
    descriptors = []
    for name in sorted(
        key for key in source if key.startswith("COSTFLOW_R1_") or key == "SSL_CERT_FILE"
    ):
        value = str(source.get(name) or "")
        sensitive = _SENSITIVE_KEY.search(name) is not None or "USERNAME" in name
        descriptors.append(
            {
                "name": name,
                "present": bool(value),
                **({} if sensitive else {"value_sha256": _digest_text(value)}),
            }
        )
    return hashlib.sha256(
        json.dumps(descriptors, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode(
            "utf-8"
        )
    ).hexdigest()


def _verify_qualification_admission(
    path: Path,
    *,
    binding: Mapping[str, Any],
    actual_commit: str,
    actual_tree: str,
    dirty: str,
    args: argparse.Namespace | None = None,
) -> dict[str, Any]:
    resolved_path = path.resolve()
    resolved_root = ROOT.resolve()
    if resolved_path == resolved_root or resolved_root in resolved_path.parents:
        raise SamplingError("qualification admission manifest must be outside the repository")
    try:
        manifest_bytes = resolved_path.read_bytes()
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SamplingError(f"qualification admission manifest is invalid: {exc}") from exc
    legacy_required_keys = {
        "schema",
        "ready",
        "base_commit",
        "base_tree",
        "files",
        "diff_bytes",
        "diff_sha256",
    }
    readiness_required_keys = legacy_required_keys | {
        "runner",
        "argv_sha256",
        "environment_descriptor_sha256",
        "output_path",
        "stage_evidence_path",
        "formal_R1_started",
    }
    if not isinstance(manifest, dict) or frozenset(manifest) not in {
        frozenset(legacy_required_keys),
        frozenset(readiness_required_keys),
    }:
        raise SamplingError("qualification admission manifest schema is invalid")
    readiness = manifest.get("schema") == "costflow.r1.readiness_admission.v1"
    if manifest.get("schema") not in {
        "costflow.phase7.mutable_admission.v1",
        "costflow.r1.readiness_admission.v1",
    } or manifest["ready"] is not True:
        raise SamplingError("qualification admission manifest is not ready")
    if readiness:
        if args is None:
            raise SamplingError("R1 readiness admission requires CLI context")
        runner_path = Path(__file__).resolve()
        if manifest.get("runner") != {
            "path": str(runner_path),
            "bytes": runner_path.stat().st_size,
            "sha256": _sha256(runner_path),
        }:
            raise SamplingError("R1 readiness admission runner binding mismatch")
        stage_path = getattr(args, "stage_evidence", None)
        if stage_path is None:
            stage_path = args.output.with_name(f"{args.output.stem}.stages.jsonl")
        if (
            manifest.get("argv_sha256") != _r1_cli_argv_sha256()
            or manifest.get("environment_descriptor_sha256")
            != _r1_environment_descriptor_sha256()
            or manifest.get("output_path") != str(Path(args.output).resolve())
            or manifest.get("stage_evidence_path") != str(Path(stage_path).resolve())
            or manifest.get("formal_R1_started") is not False
        ):
            raise SamplingError("R1 readiness admission CLI/environment/output binding mismatch")
    if (
        manifest["base_commit"] != binding["commit"]
        or manifest["base_tree"] != binding["tree"]
        or manifest["base_commit"] != actual_commit
        or manifest["base_tree"] != actual_tree
    ):
        raise SamplingError("qualification admission commit/tree binding does not match")
    files = manifest["files"]
    if not isinstance(files, list) or not files:
        raise SamplingError("qualification admission file set is invalid")
    paths: list[str] = []
    for descriptor in files:
        if not isinstance(descriptor, dict) or set(descriptor) != {
            "path",
            "bytes",
            "sha256",
        }:
            raise SamplingError("qualification admission file descriptor is invalid")
        relative = descriptor["path"]
        if (
            not isinstance(relative, str)
            or re.fullmatch(r"[A-Za-z0-9._/-]+", relative) is None
            or "//" in relative
            or any(part in {"", ".", ".."} for part in relative.split("/"))
        ):
            raise SamplingError("qualification admission file path is invalid")
        file_path = (resolved_root / Path(*relative.split("/"))).resolve()
        if resolved_root not in file_path.parents or not file_path.is_file():
            raise SamplingError("qualification admission file path is unavailable")
        if (
            not isinstance(descriptor["bytes"], int)
            or isinstance(descriptor["bytes"], bool)
            or descriptor["bytes"] != file_path.stat().st_size
            or not isinstance(descriptor["sha256"], str)
            or descriptor["sha256"] != _sha256(file_path)
        ):
            raise SamplingError(f"qualification admission file mismatch: {relative}")
        paths.append(relative)
    if paths != sorted(set(paths)):
        raise SamplingError("qualification admission file set must be sorted and unique")
    actual_status = sorted(line for line in dirty.splitlines() if line)
    expected_status = sorted(f" M {relative}" for relative in paths)
    if actual_status != expected_status:
        raise SamplingError("qualification admission dirty status set does not match")
    try:
        diff = subprocess.check_output(
            ["git", "diff", "--binary", "--no-ext-diff", "--", *paths],
            cwd=ROOT,
        )
    except Exception as exc:
        raise SamplingError(f"qualification admission diff is unavailable: {exc}") from exc
    if (
        not isinstance(manifest["diff_bytes"], int)
        or isinstance(manifest["diff_bytes"], bool)
        or manifest["diff_bytes"] != len(diff)
        or not isinstance(manifest["diff_sha256"], str)
        or manifest["diff_sha256"] != hashlib.sha256(diff).hexdigest()
    ):
        raise SamplingError("qualification admission binary diff does not match")
    descriptor = {
        "schema": manifest["schema"],
        "manifest_path": str(resolved_path),
        "manifest_bytes": len(manifest_bytes),
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "base_commit": manifest["base_commit"],
        "base_tree": manifest["base_tree"],
        "files": files,
        "diff_bytes": manifest["diff_bytes"],
        "diff_sha256": manifest["diff_sha256"],
    }
    if readiness:
        descriptor.update(
            {
                "runner": manifest["runner"],
                "argv_sha256": manifest["argv_sha256"],
                "environment_descriptor_sha256": manifest[
                    "environment_descriptor_sha256"
                ],
                "output_path": manifest["output_path"],
                "stage_evidence_path": manifest["stage_evidence_path"],
                "formal_R1_started": False,
            }
        )
    return descriptor


def _verify_binding(args: argparse.Namespace) -> dict[str, Any]:
    loader = load_business_performance_binding
    if loader is None:
        from business_api.performance_evidence_binding import (
            load_business_performance_binding as loader,
        )
    try:
        business = loader(
            args.business_scenario,
            args.business_gate,
        )
    except (OSError, ValueError) as exc:
        raise SamplingError(f"formal BUSINESS evidence binding is invalid: {exc}") from exc
    binding = dict(business["binding"])
    try:
        actual_commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip()
        actual_tree = subprocess.check_output(
            ["git", "rev-parse", "HEAD^{tree}"], cwd=ROOT, text=True
        ).strip()
        dirty = subprocess.check_output(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=ROOT,
            text=True,
        ).rstrip("\r\n")
    except Exception as exc:
        raise SamplingError(f"git source binding is unavailable: {exc}") from exc
    if actual_commit != binding["commit"] or actual_tree != binding["tree"]:
        raise SamplingError("sampler source checkout does not match commit/tree binding")
    admission_path = getattr(args, "qualification_admission", None)
    if admission_path is None:
        if dirty:
            raise SamplingError("sampler source checkout is not a clean exact-H checkout")
        return business
    if getattr(args, "samples", None) != 1:
        raise SamplingError("qualification admission requires exactly one sample")
    admission = _verify_qualification_admission(
        Path(admission_path),
        binding=binding,
        actual_commit=actual_commit,
        actual_tree=actual_tree,
        dirty=dirty,
    )
    if not dirty:
        raise SamplingError("qualification admission requires its exact dirty checkout")
    business["qualification_admission"] = admission
    args.qualification_admission_descriptor = admission
    return business


def _load_sessions() -> tuple[_Session, _Session]:
    sessions: list[_Session] = []
    required = ("TOKEN", "SESSION_ID", "ACCOUNT_ID", "ORG_ID", "PROJECT_ID")
    for suffix in ("A", "B"):
        values: dict[str, str] = {}
        for name in required:
            env_name = f"COSTFLOW_STAGING_PERF_{name}_{suffix}"
            value = str(os.environ.get(env_name) or "").strip()
            if not value:
                raise SamplingError(f"required environment value {env_name} is missing")
            values[name] = value
        sessions.append(
            _Session(
                label=suffix,
                token=values["TOKEN"],
                session_id=values["SESSION_ID"],
                account_id=values["ACCOUNT_ID"],
                org_id=values["ORG_ID"],
                project_id=values["PROJECT_ID"],
            )
        )
    if sessions[0].account_id == sessions[1].account_id:
        raise SamplingError("the two staging performance sessions must use different accounts")
    if (sessions[0].org_id, sessions[0].project_id) != (
        sessions[1].org_id,
        sessions[1].project_id,
    ):
        raise SamplingError("the two staging performance sessions must share one scope")
    return sessions[0], sessions[1]


def _r1_env_profile(profile: str) -> str:
    if profile == "normal":
        return "NORMAL"
    if profile == "3Mbps":
        return "3MBPS"
    raise SamplingError(f"unsupported R1 profile: {profile}")


def _load_r1_session_matrix(
    *, readiness_canary: bool = False
) -> tuple[
    dict[tuple[str, int], _Session],
    dict[str, _Session],
    dict[tuple[str, int], _LoginCredentials],
    dict[str, _LoginCredentials],
]:
    required = ("SESSION_ID", "ACCOUNT_ID", "ORG_ID", "PROJECT_ID")
    primary: dict[tuple[str, int], _Session] = {}
    readback: dict[str, _Session] = {}
    credentials: dict[tuple[str, int], _LoginCredentials] = {}
    readback_credentials: dict[str, _LoginCredentials] = {}
    session_ids: set[str] = set()
    scopes: set[tuple[str, str]] = set()

    def load_session(profile: str, suffix: str, label: str) -> _Session:
        values: dict[str, str] = {}
        profile_key = _r1_env_profile(profile)
        for field in required:
            env_name = f"COSTFLOW_R1_{profile_key}_{suffix}_{field}"
            value = str(os.environ.get(env_name) or "").strip()
            if not value:
                raise SamplingError(f"required environment value {env_name} is missing")
            values[field] = value
        token_name = f"COSTFLOW_R1_{profile_key}_{suffix}_TOKEN"
        if str(os.environ.get(token_name) or "").strip():
            raise SamplingError("R1 fresh client must not have an authenticated token before login")
        if values["SESSION_ID"] in session_ids:
            raise SamplingError("R1 client sessions must have unique session identities")
        session_ids.add(values["SESSION_ID"])
        scopes.add((values["ORG_ID"], values["PROJECT_ID"]))
        return _Session(
            label=label,
            token="",
            session_id=values["SESSION_ID"],
            account_id=values["ACCOUNT_ID"],
            org_id=values["ORG_ID"],
            project_id=values["PROJECT_ID"],
        )

    session_indexes = range(1, 2 if readiness_canary else 4)
    for profile in R1_PROFILES:
        profile_key = _r1_env_profile(profile)
        for session_index in session_indexes:
            key = (profile, session_index)
            primary[key] = load_session(
                profile,
                str(session_index),
                f"{profile}-{session_index}",
            )
            username_name = f"COSTFLOW_R1_{profile_key}_{session_index}_USERNAME"
            password_name = f"COSTFLOW_R1_{profile_key}_{session_index}_PASSWORD"
            username = str(os.environ.get(username_name) or "").strip()
            password = str(os.environ.get(password_name) or "")
            if not username or not password:
                raise SamplingError(
                    f"required environment login values {username_name}/{password_name} are missing"
                )
            credentials[key] = _LoginCredentials(username=username, password=password)
        readback[profile] = load_session(
            profile,
            "READBACK",
            f"{profile}-readback",
        )
        readback_username_name = f"COSTFLOW_R1_{profile_key}_READBACK_USERNAME"
        readback_password_name = f"COSTFLOW_R1_{profile_key}_READBACK_PASSWORD"
        readback_username = str(os.environ.get(readback_username_name) or "").strip()
        readback_password = str(os.environ.get(readback_password_name) or "")
        if not readback_username or not readback_password:
            raise SamplingError(
                "required environment login values "
                f"{readback_username_name}/{readback_password_name} are missing"
            )
        readback_credentials[profile] = _LoginCredentials(
            username=readback_username,
            password=readback_password,
        )
    if len(scopes) != 1:
        raise SamplingError("R1 primary/readback sessions must bind one exact scope")
    return primary, readback, credentials, readback_credentials


def _load_login_credentials(suffix: str) -> _LoginCredentials:
    username_name = f"COSTFLOW_STAGING_PERF_USERNAME_{suffix}"
    password_name = f"COSTFLOW_STAGING_PERF_PASSWORD_{suffix}"
    username = str(os.environ.get(username_name) or "").strip()
    password = str(os.environ.get(password_name) or "")
    if not username or not password:
        raise SamplingError(
            f"required environment login values {username_name}/{password_name} are missing"
        )
    return _LoginCredentials(username=username, password=password)


def _load_json(path: Path, *, label: str) -> dict[str, Any]:
    if not path.is_file():
        raise SamplingError(f"{label} file is unavailable: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SamplingError(f"{label} is not valid UTF-8 JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise SamplingError(f"{label} must be a JSON object")
    if _contains_sensitive_key(payload):
        raise SamplingError(f"{label} must not contain credentials or other sensitive values")
    return payload


def _contains_sensitive_key(value: Any) -> bool:
    if isinstance(value, dict):
        return any(
            _SENSITIVE_KEY.search(str(key)) or _contains_sensitive_key(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_contains_sensitive_key(item) for item in value)
    return False


def _load_network_evidence(
    path: Path,
    profile: str,
    *,
    proxy_identity_sha256: str | None = None,
    transport_kind: str | None = None,
    transport_identity_sha256: str | None = None,
    business_endpoint_sha256: str,
    admin_endpoint_sha256: str,
) -> dict[str, Any]:
    payload = _load_json(path, label=f"{profile} network evidence")
    if payload.get("schema_version") != "costflow.network_shaper_evidence.v1":
        raise SamplingError(f"{profile} network evidence schema is unsupported")
    if payload.get("profile") != profile or payload.get("active") is not True:
        raise SamplingError(f"{profile} network profile is not active")
    try:
        bandwidth = float(payload["bandwidth_mbps"])
        rtt = float(payload["rtt_ms"])
    except (KeyError, TypeError, ValueError) as exc:
        raise SamplingError(f"{profile} network profile measurements are missing") from exc
    if not math.isfinite(bandwidth) or not math.isfinite(rtt):
        raise SamplingError(f"{profile} network profile measurements are not finite")
    if profile == "normal" and (bandwidth < 10 or rtt > 50):
        raise SamplingError("normal network profile must be at least 10Mbps and at most 50ms RTT")
    if profile in {"weak", "3Mbps"} and (bandwidth <= 0 or bandwidth > 3 or rtt < 150):
        raise SamplingError(
            f"{profile} network profile must be bounded to 3Mbps and at least 150ms RTT"
        )
    tool = payload.get("tool")
    if not isinstance(tool, dict):
        raise SamplingError(f"{profile} network profile omitted tool identity")
    if not str(tool.get("name") or "") or not str(tool.get("version") or ""):
        raise SamplingError(f"{profile} network profile tool identity is incomplete")
    if not _HEX64.fullmatch(str(tool.get("binary_sha256") or "").lower()):
        raise SamplingError(f"{profile} network profile tool hash is invalid")
    expected_bindings = {
        "business_endpoint_sha256": business_endpoint_sha256,
        "admin_endpoint_sha256": admin_endpoint_sha256,
    }
    strict_transport = transport_kind is not None
    effective_transport_kind = str(
        transport_kind or payload.get("transport_kind") or "https_connect_proxy"
    )
    if effective_transport_kind not in {"https_connect_proxy", "external_network_shaper"}:
        raise SamplingError(f"{profile} network transport kind is unsupported")
    if strict_transport:
        if payload.get("transport_kind") != effective_transport_kind:
            raise SamplingError(f"{profile} network transport kind binding mismatch")
        transport_bindings = {
            "active_configuration_sha256": str(payload.get("active_configuration_sha256") or ""),
            "effective_route_identity_sha256": str(
                payload.get("effective_route_identity_sha256") or ""
            ),
            "tls_peer_identity_sha256": str(payload.get("tls_peer_identity_sha256") or ""),
            "tls_certificate_sha256": str(payload.get("tls_certificate_sha256") or ""),
        }
        if any(_HEX64.fullmatch(value.lower()) is None for value in transport_bindings.values()):
            raise SamplingError(f"{profile} network route/TLS identity is incomplete")
        expected_transport_identity = str(transport_identity_sha256 or "").lower()
        if (
            _HEX64.fullmatch(expected_transport_identity) is None
            or transport_bindings["effective_route_identity_sha256"].lower()
            != expected_transport_identity
        ):
            raise SamplingError(f"{profile} network route identity binding mismatch")
        expected_bindings.update(transport_bindings)
    if effective_transport_kind == "https_connect_proxy":
        expected_proxy = str(proxy_identity_sha256 or transport_identity_sha256 or "").lower()
        if _HEX64.fullmatch(expected_proxy) is None:
            raise SamplingError(f"{profile} HTTPS CONNECT proxy identity is missing")
        expected_bindings["proxy_identity_sha256"] = expected_proxy
    for key, expected in expected_bindings.items():
        actual = str(payload.get(key) or "").lower()
        if not _HEX64.fullmatch(actual) or actual != str(expected).lower():
            raise SamplingError(f"{profile} network evidence {key} binding mismatch")
    return {
        "profile": profile,
        "bandwidth_mbps": bandwidth,
        "rtt_ms": rtt,
        "artifact_sha256": _sha256(path),
        "transport_kind": effective_transport_kind,
        "tool": {
            "name": str(tool["name"]),
            "version": str(tool["version"]),
            "binary_sha256": str(tool["binary_sha256"]).lower(),
        },
        **expected_bindings,
    }


def _required_mapping(value: Any, *, label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or not value:
        raise SamplingError(f"scenario {label} is missing")
    return dict(value)


def _load_scenario(
    path: Path,
    *,
    expected_source: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    payload = _load_json(path, label="scenario")
    if payload.get("schema_version") != "costflow.staging_client_performance_scenario.v1":
        raise SamplingError("scenario schema is missing or unsupported")
    if expected_source is not None:
        source_binding = payload.get("source_binding")
        expected_binding = {
            "commit": str(expected_source.get("commit") or "").strip(),
            "tree": str(expected_source.get("tree") or "").strip(),
        }
        if source_binding != expected_binding:
            raise SamplingError("scenario source binding does not match the exact checkout")
        provenance = payload.get("consumer_rebind_provenance")
        if (
            not isinstance(provenance, Mapping)
            or provenance.get("nonidentity_scenario_payload_unchanged") is not True
            or not isinstance(provenance.get("source"), Mapping)
        ):
            raise SamplingError("scenario current-H rebind provenance is incomplete")
        source = provenance["source"]
        source_path = Path(str(source.get("path") or "")).resolve()
        if (
            not source_path.is_file()
            or int(source.get("bytes") or -1) != source_path.stat().st_size
            or str(source.get("sha256") or "").lower() != _sha256(source_path)
        ):
            raise SamplingError("scenario rebind source descriptor drifted")
        original = _load_json(source_path, label="scenario rebind source")
        original.pop("source_binding", None)
        original.pop("consumer_rebind_provenance", None)
        current = dict(payload)
        current.pop("source_binding", None)
        current.pop("consumer_rebind_provenance", None)
        if original != current:
            raise SamplingError("scenario rebind changed non-identity product inputs")
    view = _required_mapping(payload.get("view"), label="view")
    for key in ("view_key", "scope_key", "query_500_path", "sort_key", "filter_key"):
        if not str(view.get(key) or "").strip():
            raise SamplingError(f"scenario view.{key} is missing")
    mutations = _required_mapping(payload.get("mutations"), label="mutations")
    for key in (
        "unrelated",
        "unrelated_restore",
        "incremental_normal",
        "incremental_normal_restore",
        "incremental_weak",
        "incremental_weak_restore",
    ):
        _validate_request_spec(mutations.get(key), label=f"mutations.{key}")
    task = _required_mapping(payload.get("task"), label="task")
    for key in ("start", "status", "cancel"):
        _validate_request_spec(task.get(key), label=f"task.{key}")
    for key in ("id_pointer", "progress_pointer", "status_pointer", "cancelled_value"):
        if not str(task.get(key) or "").strip():
            raise SamplingError(f"scenario task.{key} is missing")
    transfer = _required_mapping(payload.get("large_transfer"), label="large_transfer")
    _validate_request_spec(transfer, label="large_transfer")
    full_types = payload.get("full_recompute_job_types")
    if (
        not isinstance(full_types, list)
        or not full_types
        or not all(str(item or "").strip() for item in full_types)
    ):
        raise SamplingError("scenario full_recompute_job_types is missing")
    incremental_types = payload.get("incremental_job_types")
    if (
        not isinstance(incremental_types, list)
        or not incremental_types
        or not all(str(item or "").strip() for item in incremental_types)
    ):
        raise SamplingError("scenario incremental_job_types is missing")
    return payload


def _prepared_network_evidence(
    *,
    ready: Mapping[str, Any],
    probe: Mapping[str, Any],
    shaper_script: Path,
) -> dict[str, dict[str, Any]]:
    if ready.get("schema") != "costflow.phase7.product_tls_shaper_ready.v1" or (
        ready.get("ready") is not True
    ):
        raise SamplingError("TLS shaper ready input is not GREEN")
    if (
        probe.get("schema") != "costflow.phase7.product_tls_shaper_evidence.v1"
        or probe.get("ready") is not True
        or probe.get("simulated_measurements_substituted") is not False
        or probe.get("source_ready") != dict(ready)
    ):
        raise SamplingError("TLS shaper probe input is not GREEN for the same ready bytes")
    resolved_script = shaper_script.resolve()
    if (
        not resolved_script.is_file()
        or not _HEX64.fullmatch(str(ready.get("script_sha256") or "").lower())
        or _sha256(resolved_script) != str(ready.get("script_sha256") or "").lower()
    ):
        raise SamplingError("TLS shaper script identity drifted")
    origin = str(ready.get("origin") or "").rstrip("/")
    profiles = ready.get("profiles")
    measurements = probe.get("measurements")
    if not origin or not isinstance(profiles, Mapping) or not isinstance(measurements, Mapping):
        raise SamplingError("TLS shaper profile inputs are incomplete")
    prepared: dict[str, dict[str, Any]] = {}
    for profile, proxy_key in (("normal", "normal_proxy"), ("weak", "weak_proxy")):
        configured = profiles.get(profile)
        measured = measurements.get(profile)
        proxy = str(ready.get(proxy_key) or "")
        if (
            not isinstance(configured, Mapping)
            or not isinstance(measured, Mapping)
            or measured.get("configured") != configured
            or int(measured.get("health_status") or 0) != 200
            or int(measured.get("probe_bytes") or 0) <= 0
            or str(measured.get("endpoint_identity_sha256") or "") != _digest_text(origin)
            or str(measured.get("proxy_identity_sha256") or "") != _digest_text(proxy)
        ):
            raise SamplingError(f"TLS shaper {profile} measurement binding drifted")
        bandwidth = float(measured.get("measured_bandwidth_mbps"))
        rtt = float(configured.get("rtt_ms"))
        if (
            not math.isfinite(bandwidth)
            or not math.isfinite(rtt)
            or (profile == "normal" and (bandwidth < 10.0 or rtt > 50.0))
            or (profile == "weak" and (bandwidth <= 0.0 or bandwidth > 3.0 or rtt < 150.0))
        ):
            raise SamplingError(f"TLS shaper {profile} measured contract failed")
        prepared[profile] = {
            "schema_version": "costflow.network_shaper_evidence.v1",
            "profile": profile,
            "active": True,
            "bandwidth_mbps": bandwidth,
            "rtt_ms": rtt,
            "business_endpoint_sha256": _digest_text(origin),
            "admin_endpoint_sha256": _digest_text(origin),
            "proxy_identity_sha256": _digest_text(proxy),
            "tool": {
                "name": resolved_script.name,
                "version": str(probe["schema"]),
                "binary_sha256": _sha256(resolved_script),
            },
            "measurement": {
                "method": "configured_tls_CONNECT_rtt_plus_real_health_and_bandwidth_probe",
                "health_elapsed_ms": float(measured.get("health_elapsed_ms")),
                "probe_bytes": int(measured.get("probe_bytes")),
                "probe_elapsed_ms": float(measured.get("probe_elapsed_ms")),
            },
        }
    return prepared


def _write_json_exclusive(path: Path, payload: Mapping[str, Any]) -> None:
    resolved = path.resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    with resolved.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(dict(payload), handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")


def _prepare_input_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Prepare current-H Qt performance inputs")
    parser.add_argument("--business-scenario", required=True, type=Path)
    parser.add_argument("--business-gate", required=True, type=Path)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--source-tree", required=True)
    parser.add_argument("--scenario-template", required=True, type=Path)
    parser.add_argument("--shaper-script", required=True, type=Path)
    parser.add_argument("--shaper-ready", required=True, type=Path)
    parser.add_argument("--shaper-probe", required=True, type=Path)
    parser.add_argument("--scenario-output", required=True, type=Path)
    parser.add_argument("--normal-network-output", required=True, type=Path)
    parser.add_argument("--weak-network-output", required=True, type=Path)
    return parser


def _prepare_inputs(args: argparse.Namespace) -> dict[str, Any]:
    business = _verify_binding(args)
    binding = business["binding"]
    expected_source = {
        "commit": str(args.source_commit or "").strip(),
        "tree": str(args.source_tree or "").strip(),
    }
    if expected_source != {"commit": binding["commit"], "tree": binding["tree"]}:
        raise SamplingError("prepared inputs do not match formal BUSINESS source identity")
    outputs = (
        args.scenario_output.resolve(),
        args.normal_network_output.resolve(),
        args.weak_network_output.resolve(),
    )
    if len(set(outputs)) != 3 or any(path.exists() for path in outputs):
        raise SamplingError("prepared input outputs must be three new distinct files")
    template = _load_scenario(args.scenario_template)
    scenario = dict(template)
    scenario["source_binding"] = expected_source
    template_path = args.scenario_template.resolve()
    scenario["consumer_rebind_provenance"] = {
        "nonidentity_scenario_payload_unchanged": True,
        "source": {
            "path": str(template_path),
            "bytes": template_path.stat().st_size,
            "sha256": _sha256(template_path),
        },
    }
    ready = _load_json(args.shaper_ready, label="TLS shaper ready")
    probe = _load_json(args.shaper_probe, label="TLS shaper probe")
    networks = _prepared_network_evidence(
        ready=ready,
        probe=probe,
        shaper_script=args.shaper_script,
    )
    created_outputs: list[Path] = []
    try:
        _write_json_exclusive(outputs[0], scenario)
        created_outputs.append(outputs[0])
        _write_json_exclusive(outputs[1], networks["normal"])
        created_outputs.append(outputs[1])
        _write_json_exclusive(outputs[2], networks["weak"])
        created_outputs.append(outputs[2])
        _load_scenario(outputs[0], expected_source=expected_source)
        for profile, output in (("normal", outputs[1]), ("weak", outputs[2])):
            _load_network_evidence(
                output,
                profile,
                proxy_identity_sha256=_digest_text(str(ready[f"{profile}_proxy"])),
                business_endpoint_sha256=_digest_text(str(ready["origin"]).rstrip("/")),
                admin_endpoint_sha256=_digest_text(str(ready["origin"]).rstrip("/")),
            )
    except Exception:
        for output in reversed(created_outputs):
            output.unlink(missing_ok=True)
        raise
    return {
        "ready": True,
        "source_binding": expected_source,
        "scenario": {"path": str(outputs[0]), "sha256": _sha256(outputs[0])},
        "normal_network": {"path": str(outputs[1]), "sha256": _sha256(outputs[1])},
        "weak_network": {"path": str(outputs[2]), "sha256": _sha256(outputs[2])},
    }


def _validate_request_spec(value: Any, *, label: str) -> None:
    if not isinstance(value, dict):
        raise SamplingError(f"scenario {label} request is missing")
    method = str(value.get("method") or "GET").upper()
    if method not in {"GET", "POST", "PATCH", "DELETE"}:
        raise SamplingError(f"scenario {label} method is unsupported")
    path = str(value.get("path") or "")
    if not path.startswith("/") or path.startswith("//"):
        raise SamplingError(f"scenario {label} path must be relative")
    if value.get("service", "business") not in {"business", "admin"}:
        raise SamplingError(f"scenario {label} service is unsupported")
    protocol = value.get("response_protocol", "json")
    if not isinstance(protocol, str) or protocol not in {"json", "flow_bundle.v1"}:
        raise SamplingError(f"scenario {label} response protocol is unsupported")
    if protocol == "flow_bundle.v1":
        params = value.get("params") or {}
        if (not isinstance(params, dict) or method != "GET" or path != "/runtime/snapshots" or value.get("service", "business") != "business"
                or params.get("view_key") != "flow" or str(params.get("complete_flow")).lower() != "true"
                or not params.get("scope_key") or params.get("cursor")):
            raise SamplingError(f"scenario {label} requires a complete FLOW request")


def _large_transfer_budget_ms(metadata, network, profile):
    if metadata.get("response_protocol") == "flow_bundle.v1":
        if metadata.get("verified_end") is not True or int(metadata.get("complete_rows") or 0) < 40000:
            raise SamplingError("complete FLOW acceptance requires at least 40000 verified rows")
        if profile == "normal":
            try:
                bandwidth, rtt = float(network["bandwidth_mbps"]), float(network["rtt_ms"])
            except (KeyError, TypeError, ValueError) as exc:
                raise SamplingError("complete FLOW reference network measurements are missing") from exc
            if not math.isfinite(bandwidth) or not math.isfinite(rtt) or bandwidth < 20 or not 0 <= rtt <= 100:
                raise SamplingError("complete FLOW acceptance requires at least 20Mbps and at most 100ms RTT")
            return 15000.0
    return 1500.0 + (int(metadata["wire_bytes"]) / (300.0 * 1024.0)) * 1000.0


def _summarize(samples: Sequence[float]) -> dict[str, Any]:
    raw = [float(value) for value in samples]
    if not raw or any(not math.isfinite(value) or value < 0 for value in raw):
        raise SamplingError("metric samples must be finite non-negative values")
    ordered = sorted(raw)
    p95_rank = max(1, math.ceil(0.95 * len(ordered)))
    p99_rank = max(1, math.ceil(0.99 * len(ordered)))
    return {
        "samples_ms": raw,
        "median_ms": statistics.median(ordered),
        "p95_ms": ordered[p95_rank - 1],
        "p99_ms": ordered[p99_rank - 1],
        "max_ms": ordered[-1],
    }


def _assert_metric_budgets(metrics: Mapping[str, Mapping[str, Any]]) -> None:
    limits = {
        "login_session_ready_ms": {"p95_ms": 5_000.0, "max_ms": 10_000.0},
        "main_interactive_ms": {"max_ms": 2_000.0},
        "view_navigation_feedback_ms": {"max_ms": 100.0},
        "hot_view_ms": {"p95_ms": 300.0},
        "cold_view_500_ms": {"p95_ms": 1_500.0},
        "sort_ms": {"p95_ms": 300.0},
        "filter_ms": {"p95_ms": 300.0},
        "unrelated_edit_pending_ms": {"max_ms": 50.0},
        "cell_pending_ms": {"max_ms": 50.0},
        "cell_confirm_ms": {"p95_ms": 400.0, "max_ms": 800.0},
        "current_client_repaint_ms": {"p95_ms": 500.0, "max_ms": 1_000.0},
        "second_client_sse_normal_ms": {"p95_ms": 800.0, "max_ms": 1_500.0},
        "second_client_sse_weak_ms": {"p95_ms": 2_000.0, "max_ms": 5_000.0},
        "incremental_projection_ms": {"p95_ms": 500.0, "max_ms": 1_000.0},
        "task_progress_interval_ms": {"max_ms": 500.0},
        "task_cancel_ms": {"max_ms": 1_000.0},
        "server_query_500_ms": {"p95_ms": 300.0, "max_ms": 1_000.0},
    }
    violations: list[str] = []
    for metric_name, bounds in limits.items():
        summary = metrics.get(metric_name) or {}
        for statistic_name, maximum in bounds.items():
            actual = float(summary.get(statistic_name, math.inf))
            if actual > maximum:
                violations.append(f"{metric_name}.{statistic_name}={actual:.3f}>{maximum:.3f}")
    if violations:
        raise SamplingError("staging client performance hard gate failed: " + "; ".join(violations))


def validate_client_performance_evidence(
    payload: Any,
    *,
    expected_binding: dict[str, str],
    expected_business_evidence: dict[str, Any],
) -> list[str]:
    """Independently validate the raw live Qt performance artifact."""
    failures: list[str] = []
    root = payload if isinstance(payload, dict) else {}
    if (
        root.get("schema_version") != "costflow.staging_client_performance.v1"
        or root.get("ready") is not True
        or root.get("claim_scope") != "live_staging_client_runtime"
        or root.get("binding") != expected_binding
        or root.get("business_evidence") != expected_business_evidence
        or _HEX64.fullmatch(str(root.get("scenario_sha256") or "")) is None
    ):
        failures.append("Qt client performance envelope is incomplete or drifted")

    sessions = root.get("sessions")
    sessions = sessions if isinstance(sessions, list) else []
    if [item.get("label") for item in sessions if isinstance(item, dict)] != ["A", "B"] or any(
        not isinstance(item, dict)
        or any(
            _HEX64.fullmatch(str(item.get(field) or "")) is None
            for field in ("account_hash", "session_hash", "scope_hash")
        )
        for item in sessions
    ):
        failures.append("Qt client two-session identity proof is incomplete")

    networks = root.get("network_profiles")
    networks = networks if isinstance(networks, dict) else {}
    if set(networks) != {"normal", "weak"}:
        failures.append("Qt client network profile matrix is incomplete")
    for profile in ("normal", "weak"):
        row = networks.get(profile)
        row = row if isinstance(row, dict) else {}
        tool = row.get("tool")
        tool = tool if isinstance(tool, dict) else {}
        try:
            bandwidth = float(row.get("bandwidth_mbps"))
            rtt = float(row.get("rtt_ms"))
        except (TypeError, ValueError):
            bandwidth = math.inf
            rtt = math.inf
        profile_invalid = (
            not math.isfinite(bandwidth)
            or not math.isfinite(rtt)
            or (profile == "normal" and (bandwidth < 10 or rtt > 50))
            or (profile == "weak" and (bandwidth <= 0 or bandwidth > 3 or rtt < 150))
            or any(
                _HEX64.fullmatch(str(row.get(field) or "")) is None
                for field in (
                    "artifact_sha256",
                    "proxy_identity_sha256",
                    "business_endpoint_sha256",
                    "admin_endpoint_sha256",
                )
            )
            or not str(tool.get("name") or "")
            or not str(tool.get("version") or "")
            or _HEX64.fullmatch(str(tool.get("binary_sha256") or "")) is None
        )
        if profile_invalid:
            failures.append(f"Qt client {profile} network proof is incomplete")

    metrics = root.get("metrics")
    metrics = metrics if isinstance(metrics, dict) else {}
    if set(metrics) != set(REQUIRED_METRIC_NAMES):
        failures.append("Qt client metric matrix is incomplete")
    for name in REQUIRED_METRIC_NAMES:
        summary = metrics.get(name)
        summary = summary if isinstance(summary, dict) else {}
        samples = summary.get("samples_ms")
        try:
            recalculated = _summarize(samples if isinstance(samples, list) else [])
        except SamplingError:
            failures.append(f"Qt client metric {name} samples are invalid")
            continue
        if summary != recalculated:
            failures.append(f"Qt client metric {name} summary drifted")
    try:
        _assert_metric_budgets(metrics)
    except SamplingError as exc:
        failures.append(str(exc))

    observations = root.get("observations")
    observations = observations if isinstance(observations, dict) else {}
    if set(observations) != set(ZERO_RECOMPUTE_EVENTS):
        failures.append("Qt client zero-recompute event matrix is incomplete")
    elif any(
        not isinstance(observations[name], dict)
        or observations[name].get("full_recompute_jobs_created") != 0
        or observations[name].get("full_recompute_jobs_transitioned") != 0
        for name in ZERO_RECOMPUTE_EVENTS
    ):
        failures.append("Qt client includes a forbidden full recompute")

    gap_failures = validate_event_loop_contract(root.get("ui_event_loop_gap"))
    failures.extend(f"Qt client {failure}" for failure in gap_failures)

    tool_identity = root.get("tool_identity")
    tool_identity = tool_identity if isinstance(tool_identity, dict) else {}
    if (
        _HEX64.fullmatch(str(tool_identity.get("script_sha256") or "")) is None
        or _HEX64.fullmatch(str(tool_identity.get("python_executable_sha256") or "")) is None
        or not str(tool_identity.get("python_version") or "")
        or not str(tool_identity.get("platform") or "")
        or not isinstance(tool_identity.get("processor_count"), int)
        or isinstance(tool_identity.get("processor_count"), bool)
        or tool_identity.get("processor_count", 0) < 1
    ):
        failures.append("Qt client tool identity is incomplete")
    return failures


def _r1_summary_failures(
    label: str,
    summary: Any,
    samples: Sequence[float],
) -> list[str]:
    failures: list[str] = []
    row = summary if isinstance(summary, dict) else {}
    try:
        expected = _summarize(samples)
    except (SamplingError, TypeError, ValueError):
        return [f"{label} samples are invalid"]
    if row != expected:
        failures.append(f"{label} summary drifted")
    limits = {
        "direct_user_operation": {"max_ms": 150.0},
        "cold_async_publication": {
            "p95_ms": 50.0,
            "p99_ms": 150.0,
            "max_ms": 500.0,
        },
        "cold_end_to_end": {"p95_ms": 3_000.0, "max_ms": 5_000.0},
        "hot_end_to_end": {"p95_ms": 1_000.0},
    }
    metric_name = label.rsplit(" ", 1)[-1]
    for statistic, maximum in limits.get(metric_name, {}).items():
        try:
            actual = float(row.get(statistic, math.inf))
        except (TypeError, ValueError):
            actual = math.inf
        if not math.isfinite(actual) or actual > maximum:
            failures.append(f"{label}.{statistic}={actual:.3f}>{maximum:.3f}")
    return failures


def _r1_descriptor_valid(value: Any) -> bool:
    row = value if isinstance(value, dict) else {}
    return (
        isinstance(row.get("path"), str)
        and bool(row["path"])
        and isinstance(row.get("bytes"), int)
        and not isinstance(row.get("bytes"), bool)
        and int(row["bytes"]) > 0
        and _HEX64.fullmatch(str(row.get("sha256") or "")) is not None
    )


def _r1_log_descriptor_valid(value: Any) -> bool:
    row = value if isinstance(value, dict) else {}
    return (
        isinstance(row.get("path"), str)
        and bool(row["path"])
        and isinstance(row.get("bytes"), int)
        and not isinstance(row.get("bytes"), bool)
        and int(row["bytes"]) >= 0
        and _HEX64.fullmatch(str(row.get("sha256") or "")) is not None
    )


def _r1_nonnegative_finite(value: Any) -> bool:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(numeric) and numeric >= 0


def _r1_file_descriptor(path: Path, *, allow_empty: bool = False) -> dict[str, Any]:
    resolved = path.resolve()
    if not resolved.is_file():
        raise SamplingError(f"required R1 file is unavailable: {resolved}")
    size = resolved.stat().st_size
    if size < (0 if allow_empty else 1):
        raise SamplingError(f"required R1 file is empty: {resolved}")
    return {"path": str(resolved), "bytes": size, "sha256": _sha256(resolved)}


def _r1_endpoint_ports(urls: Sequence[str]) -> list[int]:
    ports: set[int] = set()
    for value in urls:
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise SamplingError("R1 endpoint URL is invalid")
        ports.add(int(parsed.port or (443 if parsed.scheme == "https" else 80)))
    return sorted(ports)


def _r1_git_dirty_status() -> str:
    return subprocess.check_output(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=ROOT,
        text=True,
    ).rstrip("\r\n")


def _load_r1_control(args: argparse.Namespace) -> dict[str, Any]:
    control_path = getattr(args, "r1_control_evidence", None)
    if control_path is None:
        raise SamplingError("--r1-control-evidence is required for R1 qualification")
    control = _load_json(Path(control_path), label="R1 control evidence")
    if control.get("schema") != "costflow.r1.control.v1":
        raise SamplingError("R1 control evidence schema is unsupported")

    required_paths = {
        "snapshot_dump": getattr(args, "snapshot_dump", None),
        "product_fixture": getattr(args, "product_fixture", None),
        "import_fixture_manifest": getattr(args, "import_fixture_manifest", None),
        "runtime_manifest": getattr(args, "runtime_manifest", None),
        "business_gate": getattr(args, "business_gate", None),
    }
    if any(path is None for path in required_paths.values()):
        raise SamplingError("all five R1 authority input paths are required")
    authority_inputs = {
        name: _r1_file_descriptor(Path(path)) for name, path in required_paths.items()
    }
    if control.get("authority_inputs") != authority_inputs:
        raise SamplingError("R1 authority input descriptor binding mismatch")

    canonical_plan = getattr(args, "canonical_plan", None)
    checkpoint = getattr(args, "checkpoint", None)
    p_manifest = getattr(args, "p_manifest", None)
    t_manifest = getattr(args, "t_manifest", None)
    if any(value is None for value in (canonical_plan, checkpoint, p_manifest, t_manifest)):
        raise SamplingError("R1 plan/checkpoint/P/T manifest paths are required")
    plan_descriptor = _r1_file_descriptor(Path(canonical_plan))
    checkpoint_descriptor = _r1_file_descriptor(Path(checkpoint))
    p_descriptor = _r1_file_descriptor(Path(p_manifest))
    t_descriptor = _r1_file_descriptor(Path(t_manifest))
    p_payload = _load_json(Path(p_manifest), label="R1 P manifest")
    t_payload = _load_json(Path(t_manifest), label="R1 T manifest")
    try:
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        tree = subprocess.check_output(
            ["git", "rev-parse", "HEAD^{tree}"], cwd=ROOT, text=True
        ).strip()
        dirty = _r1_git_dirty_status()
    except Exception as exc:
        raise SamplingError(f"R1 git binding is unavailable: {exc}") from exc
    readiness_canary = bool(getattr(args, "r1_readiness_canary", False))
    admission_path = getattr(args, "qualification_admission", None)
    admission: dict[str, Any] | None = None
    if readiness_canary:
        if not dirty:
            raise SamplingError("R1 readiness admission requires its exact dirty checkout")
        if admission_path is None or getattr(args, "samples", None) != 1:
            raise SamplingError("R1 readiness requires one-sample exact-dirty admission")
        admission = _verify_qualification_admission(
            Path(admission_path),
            binding={"commit": commit, "tree": tree},
            actual_commit=commit,
            actual_tree=tree,
            dirty=dirty,
            args=args,
        )
        if admission.get("schema") != "costflow.r1.readiness_admission.v1":
            raise SamplingError("R1 readiness requires the bounded readiness admission schema")
        args.qualification_admission_descriptor = admission
    elif dirty:
        raise SamplingError("R1 qualification requires a clean exact-H checkout")
    elif admission_path is not None:
        raise SamplingError("formal R1 qualification must not use dirty admission")
    binding = {
        "commit": commit,
        "tree": tree,
        "P": str(p_payload.get("identity_sha256") or ""),
        "T_at_R1_R2": str(t_payload.get("identity_sha256") or ""),
        "canonical_plan_sha256": plan_descriptor["sha256"],
        "checkpoint_sha256": checkpoint_descriptor["sha256"],
    }
    if (
        p_payload.get("identity_kind") != "P"
        or t_payload.get("identity_kind") != "T"
        or p_payload.get("head") != commit
        or t_payload.get("head") != commit
        or p_payload.get("tree") != tree
        or t_payload.get("tree") != tree
        or p_payload.get("tracked_dirty_count") != 0
        or t_payload.get("tracked_dirty_count") != 0
        or any(
            pattern.fullmatch(str(binding.get(field) or "")) is None
            for field, pattern in (
                ("commit", _HEX40),
                ("tree", _HEX40),
                ("P", _HEX64),
                ("T_at_R1_R2", _HEX64),
            )
        )
    ):
        raise SamplingError("R1 P/T manifest identity does not bind the clean checkout")
    expected_control = {
        "binding": binding,
        "canonical_plan": plan_descriptor,
        "checkpoint": checkpoint_descriptor,
        "P_manifest": p_descriptor,
        "T_manifest": t_descriptor,
    }
    for name, expected in expected_control.items():
        if control.get(name) != expected:
            raise SamplingError(f"R1 control {name} binding mismatch")
    return {
        "control": control,
        "binding": binding,
        "authority_inputs": authority_inputs,
        "qualification_admission": admission,
    }


def _r1_postgresql_evidence(control: Mapping[str, Any]) -> dict[str, Any]:
    runtime_value = str(os.environ.get("COSTFLOW_R1_RUNTIME_DSN") or "")
    admin_value = str(os.environ.get("COSTFLOW_R1_ADMIN_DSN") or "")
    if not runtime_value or not admin_value:
        raise SamplingError(
            "explicit COSTFLOW_R1_RUNTIME_DSN and COSTFLOW_R1_ADMIN_DSN are required"
        )
    if runtime_value == admin_value:
        raise SamplingError("R1 runtime/admin DSNs must be mechanically distinct")
    runtime_host = str(urlparse(runtime_value).hostname or "").lower()
    admin_host = str(urlparse(admin_value).hostname or "").lower()
    local_hosts = {"127.0.0.1", "::1", "localhost"}
    local_machine = runtime_host in local_hosts and admin_host in local_hosts
    try:
        import psycopg
    except Exception as exc:
        raise SamplingError(f"real PostgreSQL driver is unavailable: {exc}") from exc

    expected = control.get("postgresql")
    expected = expected if isinstance(expected, dict) else {}

    def inspect(label: str, value: str) -> tuple[dict[str, Any], list[str]]:
        try:
            with psycopg.connect(value, connect_timeout=10) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "select current_database(), current_user, "
                        "coalesce(inet_server_addr()::text,'local'), inet_server_port(), "
                        "pg_postmaster_start_time()::text, "
                        "(rolsuper or rolcreaterole or rolcreatedb) "
                        "from pg_roles where rolname=current_user"
                    )
                    database, role, address, port, started, privileged = cursor.fetchone()
                    cursor.execute(
                        "select migration_version, filename, sha256 "
                        "from public.phase9_shadow_migrations "
                        "where migration_version in ('042','043') "
                        "order by migration_version"
                    )
                    ledger = ["|".join(str(value) for value in row) for row in cursor.fetchall()]
                    cursor.execute(
                        "select count(*) from public.source_transactions "
                        "where coalesce(retirement_reason,'')=''"
                    )
                    active_rows = int(cursor.fetchone()[0])
        except Exception as exc:
            raise SamplingError(f"R1 {label} PostgreSQL readback failed: {exc}") from exc
        connection_identity = _digest_text(
            "\n".join((str(database), str(address), str(port), str(started)))
        )
        return (
            {
                "descriptor_sha256": _digest_text(value),
                "role_hash": _digest_text(str(role)),
                "connection_identity": connection_identity,
                "connected": True,
                "privileged": bool(privileged),
            },
            [
                str(database),
                str(address),
                str(port),
                connection_identity,
                str(active_rows),
                *ledger,
            ],
        )

    runtime, runtime_facts = inspect("runtime", runtime_value)
    admin, admin_facts = inspect("admin", admin_value)
    if runtime_facts != admin_facts:
        raise SamplingError("R1 runtime/admin PostgreSQL readbacks do not match")
    database_name, address, port, connection_identity, active_rows, *ledger = runtime_facts
    ledger_hash = _digest_text("\n".join(ledger))
    evidence = {
        "system": "PostgreSQL",
        "task_owned": True,
        "disposable": True,
        "instance_id": str(expected.get("instance_id") or ""),
        "database_name": database_name,
        "local_machine": local_machine,
        "server_address_hash": _digest_text(address),
        "server_port": int(port),
        "connection_identity": connection_identity,
        "migration_ledger_hash": ledger_hash,
        "snapshot_active_rows": int(active_rows),
        "runtime_dsn_descriptor": runtime,
        "admin_dsn_descriptor": admin,
    }
    expected_public = {
        "instance_id": evidence["instance_id"],
        "database_name": database_name,
        "local_machine": evidence["local_machine"],
        "server_address_hash": evidence["server_address_hash"],
        "server_port": int(port),
        "connection_identity": connection_identity,
        "migration_ledger_hash": ledger_hash,
        "snapshot_active_rows": int(active_rows),
    }
    if expected != expected_public:
        raise SamplingError("R1 disposable PostgreSQL control binding mismatch")
    if (
        not evidence["instance_id"]
        or not database_name.startswith("costflow_r1_qualification_")
        or evidence["local_machine"] is not True
        or evidence["snapshot_active_rows"] != 30_685
        or runtime["privileged"] is not False
        or admin["privileged"] is not True
    ):
        raise SamplingError("R1 disposable PostgreSQL authority is invalid")
    return evidence


def _r1_process_start_evidence(
    control: Mapping[str, Any],
    *,
    endpoint_sha256: str,
    ports: Sequence[int],
) -> tuple[dict[str, Any], float]:
    try:
        import psutil
    except Exception as exc:
        raise SamplingError(f"process identity driver is unavailable: {exc}") from exc
    try:
        pid = int(control["pid"])
        process = psutil.Process(pid)
        create_time = float(process.create_time())
        image_path = str(Path(process.exe()).resolve())
        command_sha256 = _digest_text("\0".join(process.cmdline()))
    except Exception as exc:
        raise SamplingError(f"R1 task-owned process is unavailable: {exc}") from exc
    expected = {
        "pid": pid,
        "task_owned": True,
        "command_sha256": command_sha256,
        "image_path": image_path,
        "image_sha256": _sha256(Path(image_path)),
        "endpoint_sha256": endpoint_sha256,
        "ports": list(ports),
        "stdout_path": str(Path(str(control.get("stdout_path") or "")).resolve()),
        "stderr_path": str(Path(str(control.get("stderr_path") or "")).resolve()),
    }
    if dict(control) != expected:
        raise SamplingError("R1 task-owned process control binding mismatch")
    return (
        {
            **{key: expected[key] for key in expected if not key.endswith("_path")},
            "start_utc": datetime.fromtimestamp(create_time, tz=UTC)
            .isoformat()
            .replace("+00:00", "Z"),
            "ready": True,
        },
        create_time,
    )


def _r1_finish_process_evidence(
    evidence: dict[str, Any],
    control: Mapping[str, Any],
    *,
    create_time: float,
    terminate: bool,
) -> dict[str, Any]:
    try:
        import psutil

        process = psutil.Process(int(evidence["pid"]))
        if abs(float(process.create_time()) - create_time) > 0.001:
            raise SamplingError("R1 task-owned process PID was reused")
        if terminate:
            process.terminate()
            process.wait(timeout=15)
        residual = int(process.is_running())
    except psutil.NoSuchProcess:
        residual = 0
    except Exception as exc:
        raise SamplingError(f"R1 task-owned process teardown failed: {exc}") from exc
    evidence.update(
        {
            "stdout": _r1_file_descriptor(Path(str(control["stdout_path"])), allow_empty=True),
            "stderr": _r1_file_descriptor(Path(str(control["stderr_path"])), allow_empty=True),
            "end_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "teardown_complete": residual == 0,
            "residual_processes": residual,
        }
    )
    return evidence


def validate_r1_readiness_canary_evidence(payload: Any) -> list[str]:
    """Fail closed on the non-formal four-operation real-Qt R1 canary."""
    failures: list[str] = []
    root = payload if isinstance(payload, dict) else {}
    if (
        root.get("schema") != "costflow.r1.readiness_canary.v1"
        or root.get("ready") is not True
        or root.get("verdict") != "R1_READINESS_CANARY_GREEN"
        or root.get("product_verdict") is not None
        or root.get("formal_R1_started") is not False
        or root.get("formal_primary_operation_target") is not None
    ):
        failures.append("R1 readiness canary envelope/formal boundary is invalid")
    admission = root.get("qualification_admission")
    admission = admission if isinstance(admission, dict) else {}
    if (
        admission.get("schema") != "costflow.r1.readiness_admission.v1"
        or admission.get("formal_R1_started") is not False
        or any(
            _HEX64.fullmatch(str(admission.get(field) or "")) is None
            for field in (
                "manifest_sha256",
                "diff_sha256",
                "argv_sha256",
                "environment_descriptor_sha256",
            )
        )
    ):
        failures.append("R1 readiness exact-dirty admission binding is incomplete")
    binding = root.get("binding")
    binding = binding if isinstance(binding, dict) else {}
    if (
        _HEX40.fullmatch(str(binding.get("commit") or "")) is None
        or _HEX40.fullmatch(str(binding.get("tree") or "")) is None
        or any(
            _HEX64.fullmatch(str(binding.get(field) or "")) is None
            for field in ("P", "T_at_R1_R2", "canonical_plan_sha256", "checkpoint_sha256")
        )
    ):
        failures.append("R1 readiness H/tree/P/T/plan/checkpoint binding is invalid")
    authority = root.get("authority_inputs")
    authority = authority if isinstance(authority, dict) else {}
    if set(authority) != set(R1_REQUIRED_AUTHORITY_INPUTS) or any(
        not _r1_descriptor_valid(authority.get(name)) for name in R1_REQUIRED_AUTHORITY_INPUTS
    ):
        failures.append("R1 readiness authority input descriptor set is incomplete")
    postgresql = root.get("postgresql")
    postgresql = postgresql if isinstance(postgresql, dict) else {}
    runtime_dsn = postgresql.get("runtime_dsn_descriptor")
    runtime_dsn = runtime_dsn if isinstance(runtime_dsn, dict) else {}
    admin_dsn = postgresql.get("admin_dsn_descriptor")
    admin_dsn = admin_dsn if isinstance(admin_dsn, dict) else {}
    if (
        postgresql.get("system") != "PostgreSQL"
        or postgresql.get("task_owned") is not True
        or postgresql.get("disposable") is not True
        or postgresql.get("local_machine") is not True
        or postgresql.get("snapshot_active_rows") != 30_685
        or runtime_dsn.get("connected") is not True
        or runtime_dsn.get("privileged") is not False
        or admin_dsn.get("connected") is not True
        or admin_dsn.get("privileged") is not True
        or runtime_dsn.get("connection_identity") != admin_dsn.get("connection_identity")
    ):
        failures.append("R1 readiness disposable PostgreSQL/dual-DSN binding is incomplete")
    processes = root.get("processes")
    processes = processes if isinstance(processes, dict) else {}
    for name in ("business_api", "worker_sse", "qt_client"):
        row = processes.get(name)
        row = row if isinstance(row, dict) else {}
        if (
            row.get("task_owned") is not True
            or row.get("ready") is not True
            or row.get("teardown_complete") is not True
            or row.get("residual_processes") != 0
            or not _r1_log_descriptor_valid(row.get("stdout"))
            or not _r1_log_descriptor_valid(row.get("stderr"))
        ):
            failures.append(f"R1 readiness {name} process/teardown evidence is incomplete")
    networks = root.get("network_profiles")
    networks = networks if isinstance(networks, dict) else {}
    if set(networks) != set(R1_PROFILES):
        failures.append("R1 readiness network profile matrix is incomplete")
    for profile in R1_PROFILES:
        row = networks.get(profile)
        row = row if isinstance(row, dict) else {}
        transport_kind = row.get("transport_kind")
        required_hashes = (
            "artifact_sha256",
            "active_configuration_sha256",
            "effective_route_identity_sha256",
            "business_endpoint_sha256",
            "admin_endpoint_sha256",
            "tls_peer_identity_sha256",
            "tls_certificate_sha256",
        )
        if (
            transport_kind not in {"https_connect_proxy", "external_network_shaper"}
            or any(_HEX64.fullmatch(str(row.get(field) or "")) is None for field in required_hashes)
            or (
                transport_kind == "https_connect_proxy"
                and _HEX64.fullmatch(str(row.get("proxy_identity_sha256") or "")) is None
            )
        ):
            failures.append(f"R1 readiness {profile} TLS/network route evidence is incomplete")
    sessions = root.get("sessions")
    sessions = sessions if isinstance(sessions, list) else []
    readbacks = root.get("readback_clients")
    readbacks = readbacks if isinstance(readbacks, list) else []
    all_clients = [*sessions, *readbacks]
    if (
        {(row.get("profile"), row.get("session_index")) for row in sessions} != {
            (profile, 1) for profile in R1_PROFILES
        }
        or {row.get("profile") for row in readbacks} != set(R1_PROFILES)
        or len(sessions) != 2
        or len(readbacks) != 2
        or any(
            row.get("fresh_session") is not True
            or row.get("pre_login_token_available") is not False
            or row.get("login_completed") is not True
            or _HEX64.fullmatch(str(row.get("session_hash") or "")) is None
            or _HEX64.fullmatch(str(row.get("token_hash") or "")) is None
            for row in all_clients
        )
        or len({row.get("session_hash") for row in all_clients}) != 4
        or len({row.get("token_hash") for row in all_clients}) != 4
    ):
        failures.append("R1 readiness fresh login/session identity matrix is incomplete")
    operations = root.get("primary_operations")
    operations = operations if isinstance(operations, list) else []
    expected_operations = {
        (profile, 1, "cost_summary", temperature)
        for profile in R1_PROFILES
        for temperature in ("cold", "hot")
    }
    actual_operations = {
        (row.get("profile"), row.get("session_index"), row.get("view_key"), row.get("temperature"))
        for row in operations
        if isinstance(row, dict)
    }
    if len(operations) != 4 or actual_operations != expected_operations or any(
        row.get("event_name") == "view_navigation"
        or row.get("ui_entry", {}).get("kind") != "QTest.mouseClick_home_view_button"
        for row in operations
        if isinstance(row, dict)
    ):
        failures.append("R1 readiness primary matrix is not exactly four real Qt operations")
    consistency = root.get("second_client_consistency")
    consistency = consistency if isinstance(consistency, list) else []
    if (
        len(consistency) != 2
        or {(row.get("profile"), row.get("session_index"), row.get("view_key")) for row in consistency}
        != {(profile, 1, "cost_summary") for profile in R1_PROFILES}
        or any(row.get("agreement") is not True for row in consistency)
    ):
        failures.append("R1 readiness second-client consistency matrix is incomplete")
    expected_counts = {
        "primary_operations": 4,
        "direct_user_operation": 4,
        "cold_async_publication": 2,
        "cold_end_to_end": 2,
        "hot_end_to_end": 2,
        "startup": 2,
        "login": 2,
        "main_interactive": 2,
        "second_client_consistency": 2,
    }
    if root.get("classification_counts") != expected_counts:
        failures.append("R1 readiness classification counts are incomplete")
    integrity = root.get("integrity")
    integrity = integrity if isinstance(integrity, dict) else {}
    if any(
        integrity.get(field) != 0
        for field in (
            "skips",
            "deadlines",
            "discarded_samples",
            "missing_samples",
            "residual_threads",
            "residual_processes",
            "visible_dialogs",
        )
    ) or integrity.get("cleanup_complete") is not True:
        failures.append("R1 readiness integrity/cleanup evidence is not zero-residual")
    return failures


def validate_r1_product_qualification_evidence(payload: Any) -> list[str]:
    """Fail closed on the frozen R1 168-operation real-Qt evidence contract."""
    failures: list[str] = []
    root = payload if isinstance(payload, dict) else {}
    if (
        root.get("schema") != "costflow.r1.product_qualification.v1"
        or root.get("ready") is not True
        or root.get("verdict") != "R1_PRODUCT_QUALIFICATION_GREEN"
        or root.get("product_verdict") != "R1_PRODUCT_QUALIFICATION_GREEN"
        or root.get("formal_R1_started") is not True
        or root.get("formal_primary_operation_target") != 168
    ):
        failures.append("R1 qualification envelope is incomplete or non-GREEN")

    binding = root.get("binding")
    binding = binding if isinstance(binding, dict) else {}
    if (
        _HEX40.fullmatch(str(binding.get("commit") or "")) is None
        or _HEX40.fullmatch(str(binding.get("tree") or "")) is None
        or any(
            _HEX64.fullmatch(str(binding.get(field) or "")) is None
            for field in (
                "P",
                "T_at_R1_R2",
                "canonical_plan_sha256",
                "checkpoint_sha256",
            )
        )
    ):
        failures.append("R1 H/tree/P/T/plan/checkpoint binding is invalid")

    authority = root.get("authority_inputs")
    authority = authority if isinstance(authority, dict) else {}
    if set(authority) != set(R1_REQUIRED_AUTHORITY_INPUTS) or any(
        not _r1_descriptor_valid(authority.get(name)) for name in R1_REQUIRED_AUTHORITY_INPUTS
    ):
        failures.append("R1 authority input descriptor set is incomplete")

    postgresql = root.get("postgresql")
    postgresql = postgresql if isinstance(postgresql, dict) else {}
    runtime_dsn = postgresql.get("runtime_dsn_descriptor")
    runtime_dsn = runtime_dsn if isinstance(runtime_dsn, dict) else {}
    admin_dsn = postgresql.get("admin_dsn_descriptor")
    admin_dsn = admin_dsn if isinstance(admin_dsn, dict) else {}
    if (
        postgresql.get("system") != "PostgreSQL"
        or postgresql.get("task_owned") is not True
        or postgresql.get("disposable") is not True
        or postgresql.get("local_machine") is not True
        or not str(postgresql.get("instance_id") or "")
        or not str(postgresql.get("database_name") or "").startswith("costflow_r1_qualification_")
        or _HEX64.fullmatch(str(postgresql.get("migration_ledger_hash") or "")) is None
        or _HEX64.fullmatch(str(postgresql.get("server_address_hash") or "")) is None
        or postgresql.get("snapshot_active_rows") != 30_685
    ):
        failures.append("R1 disposable real-PostgreSQL binding is incomplete")
    dsn_fields = ("descriptor_sha256", "role_hash", "connection_identity")
    if any(
        _HEX64.fullmatch(str(row.get(field) or "")) is None
        for row in (runtime_dsn, admin_dsn)
        for field in dsn_fields
    ) or any(row.get("connected") is not True for row in (runtime_dsn, admin_dsn)):
        failures.append("R1 runtime/admin DSN descriptors are incomplete")
    if (
        runtime_dsn.get("descriptor_sha256") == admin_dsn.get("descriptor_sha256")
        or runtime_dsn.get("role_hash") == admin_dsn.get("role_hash")
        or runtime_dsn.get("privileged") is not False
        or admin_dsn.get("privileged") is not True
    ):
        failures.append("R1 runtime/admin DSNs are not mechanically distinct roles")
    if not runtime_dsn.get("connection_identity") or runtime_dsn.get(
        "connection_identity"
    ) != admin_dsn.get("connection_identity"):
        failures.append("R1 runtime/admin DSNs do not bind the same disposable PostgreSQL")

    processes = root.get("processes")
    processes = processes if isinstance(processes, dict) else {}
    for name in ("business_api", "worker_sse", "qt_client"):
        row = processes.get(name)
        row = row if isinstance(row, dict) else {}
        if (
            not isinstance(row.get("pid"), int)
            or isinstance(row.get("pid"), bool)
            or int(row.get("pid") or 0) <= 0
            or row.get("task_owned") is not True
            or _HEX64.fullmatch(str(row.get("command_sha256") or "")) is None
            or not str(row.get("image_path") or "")
            or _HEX64.fullmatch(str(row.get("image_sha256") or "")) is None
            or _HEX64.fullmatch(str(row.get("endpoint_sha256") or "")) is None
            or not isinstance(row.get("ports"), list)
            or not row.get("ports")
            or any(
                not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65_535
                for port in row.get("ports", [])
            )
            or not _r1_log_descriptor_valid(row.get("stdout"))
            or not _r1_log_descriptor_valid(row.get("stderr"))
            or not str(row.get("start_utc") or "")
            or not str(row.get("end_utc") or "")
            or row.get("ready") is not True
            or row.get("teardown_complete") is not True
            or row.get("residual_processes") != 0
        ):
            failures.append(f"R1 {name} process evidence is incomplete")

    if root.get("profiles") != list(R1_PROFILES):
        failures.append("R1 profile identity must be exactly normal and 3Mbps")
    networks = root.get("network_profiles")
    networks = networks if isinstance(networks, dict) else {}
    if set(networks) != set(R1_PROFILES):
        failures.append("R1 network evidence matrix is incomplete")
    for profile in R1_PROFILES:
        row = networks.get(profile)
        row = row if isinstance(row, dict) else {}
        tool = row.get("tool")
        tool = tool if isinstance(tool, dict) else {}
        try:
            bandwidth = float(row.get("bandwidth_mbps"))
            rtt = float(row.get("rtt_ms"))
        except (TypeError, ValueError):
            bandwidth = rtt = math.inf
        transport_kind = row.get("transport_kind")
        if (
            not math.isfinite(bandwidth)
            or not math.isfinite(rtt)
            or (profile == "normal" and (bandwidth < 10 or rtt > 50))
            or (profile == "3Mbps" and (bandwidth <= 0 or bandwidth > 3 or rtt < 150))
            or transport_kind not in {"https_connect_proxy", "external_network_shaper"}
            or any(
                _HEX64.fullmatch(str(row.get(field) or "")) is None
                for field in (
                    "artifact_sha256",
                    "active_configuration_sha256",
                    "effective_route_identity_sha256",
                    "business_endpoint_sha256",
                    "admin_endpoint_sha256",
                    "tls_peer_identity_sha256",
                    "tls_certificate_sha256",
                )
            )
            or (
                transport_kind == "https_connect_proxy"
                and _HEX64.fullmatch(str(row.get("proxy_identity_sha256") or "")) is None
            )
            or not str(tool.get("name") or "")
            or not str(tool.get("version") or "")
            or _HEX64.fullmatch(str(tool.get("binary_sha256") or "")) is None
        ):
            failures.append(f"R1 {profile} network evidence is incomplete")

    sessions = root.get("sessions")
    sessions = sessions if isinstance(sessions, list) else []
    expected_session_keys = {(profile, index) for profile in R1_PROFILES for index in range(1, 4)}
    actual_session_keys: set[tuple[str, int]] = set()
    session_hashes: set[str] = set()
    for row in sessions:
        row = row if isinstance(row, dict) else {}
        try:
            key = (str(row.get("profile") or ""), int(row.get("session_index")))
        except (TypeError, ValueError):
            key = ("", 0)
        actual_session_keys.add(key)
        session_hash = str(row.get("session_hash") or "")
        if (
            _HEX64.fullmatch(session_hash) is None
            or _HEX64.fullmatch(str(row.get("account_hash") or "")) is None
            or _HEX64.fullmatch(str(row.get("scope_hash") or "")) is None
            or _HEX64.fullmatch(str(row.get("token_hash") or "")) is None
            or row.get("fresh_session") is not True
            or row.get("pre_login_token_available") is not False
            or row.get("login_completed") is not True
        ):
            failures.append("R1 fresh client session identity is incomplete")
        session_hashes.add(session_hash)
    if (
        len(sessions) != 6
        or actual_session_keys != expected_session_keys
        or len(session_hashes) != 6
    ):
        failures.append("R1 requires three independent fresh sessions per profile")

    readback_clients = root.get("readback_clients")
    readback_clients = readback_clients if isinstance(readback_clients, list) else []
    if (
        {str(row.get("profile") or "") for row in readback_clients if isinstance(row, dict)}
        != set(R1_PROFILES)
        or len(readback_clients) != 2
        or any(
            not isinstance(row, dict)
            or _HEX64.fullmatch(str(row.get("session_hash") or "")) is None
            or _HEX64.fullmatch(str(row.get("token_hash") or "")) is None
            or row.get("fresh_session") is not True
            or row.get("pre_login_token_available") is not False
            or row.get("login_completed") is not True
            for row in readback_clients
        )
    ):
        failures.append("R1 second real-client identity matrix is incomplete")
    all_client_rows = [*sessions, *readback_clients]
    if (
        len({str(row.get("session_hash") or "") for row in all_client_rows}) != 8
        or len({str(row.get("token_hash") or "") for row in all_client_rows}) != 8
    ):
        failures.append("R1 fresh login session/token identities are not unique")

    operations = root.get("primary_operations")
    operations = operations if isinstance(operations, list) else []
    expected_operation_keys = {
        (profile, index, view, temperature)
        for profile in R1_PROFILES
        for index in range(1, 4)
        for view in R1_CANONICAL_VIEW_KEYS
        for temperature in ("cold", "hot")
    }
    actual_operation_keys: set[tuple[str, int, str, str]] = set()
    metric_samples = {
        profile: {name: [] for name in R1_PROFILE_METRIC_NAMES} for profile in R1_PROFILES
    }
    for row in operations:
        row = row if isinstance(row, dict) else {}
        try:
            key = (
                str(row.get("profile") or ""),
                int(row.get("session_index")),
                str(row.get("view_key") or ""),
                str(row.get("temperature") or ""),
            )
        except (TypeError, ValueError):
            key = ("", 0, "", "")
        actual_operation_keys.add(key)
        profile, _index, view, temperature = key
        ui_entry = row.get("ui_entry")
        ui_entry = ui_entry if isinstance(ui_entry, dict) else {}
        if (
            ui_entry.get("kind") != "QTest.mouseClick_home_view_button"
            or ui_entry.get("button_key") != view
        ):
            failures.append("R1 operation did not use a real Qt view button user entry")
        if row.get("event_name") == "view_navigation":
            failures.append("R1 evidence contains forbidden generic view_navigation")
        if (
            row.get("full_recompute_jobs_created") != 0
            or row.get("full_recompute_jobs_transitioned") != 0
            or row.get("hidden_fallback") is not False
            or row.get("sqlite_authority") is not False
            or row.get("silent_stale_row_noop") is not False
        ):
            failures.append("R1 operation violated authority/no-recompute invariants")
        try:
            direct_ms = float(row.get("direct_user_operation_ms"))
            end_to_end_ms = float(row.get("end_to_end_ms"))
        except (TypeError, ValueError):
            direct_ms = end_to_end_ms = math.inf
        cold_samples = row.get("cold_async_publication_samples_ms")
        cold_samples = cold_samples if isinstance(cold_samples, list) else []
        if (
            not math.isfinite(direct_ms)
            or direct_ms < 0
            or not math.isfinite(end_to_end_ms)
            or end_to_end_ms < 0
            or (temperature == "cold" and not cold_samples)
            or (temperature == "hot" and bool(cold_samples))
        ):
            failures.append("R1 operation classification/sample binding is incomplete")
            continue
        if profile in metric_samples:
            metric_samples[profile]["direct_user_operation"].append(direct_ms)
            if temperature == "cold":
                metric_samples[profile]["cold_async_publication"].extend(cold_samples)
                metric_samples[profile]["cold_end_to_end"].append(end_to_end_ms)
            elif temperature == "hot":
                metric_samples[profile]["hot_end_to_end"].append(end_to_end_ms)
    if len(operations) != 168 or actual_operation_keys != expected_operation_keys:
        failures.append("R1 primary operation matrix is not exactly 168 unique operations")

    profile_metrics = root.get("profile_metrics")
    profile_metrics = profile_metrics if isinstance(profile_metrics, dict) else {}
    if set(profile_metrics) != set(R1_PROFILES):
        failures.append("R1 independent profile metric matrix is incomplete")
    for profile in R1_PROFILES:
        row = profile_metrics.get(profile)
        row = row if isinstance(row, dict) else {}
        profile_ok = True
        for name in R1_PROFILE_METRIC_NAMES:
            metric_failures = _r1_summary_failures(
                f"R1 {profile} {name}",
                row.get(name),
                metric_samples[profile][name],
            )
            failures.extend(metric_failures)
            profile_ok = profile_ok and not metric_failures
        if row.get("within_budget") is not profile_ok:
            failures.append(f"R1 {profile} within_budget verdict drifted")

    overall = root.get("overall_metrics")
    overall = overall if isinstance(overall, dict) else {}
    overall_ok = True
    for name in R1_PROFILE_METRIC_NAMES:
        samples = [value for profile in R1_PROFILES for value in metric_samples[profile][name]]
        metric_failures = _r1_summary_failures(f"R1 overall {name}", overall.get(name), samples)
        failures.extend(metric_failures)
        overall_ok = overall_ok and not metric_failures
    if overall.get("within_budget") is not overall_ok:
        failures.append("R1 overall within_budget verdict drifted")

    consistency = root.get("second_client_consistency")
    consistency = consistency if isinstance(consistency, list) else []
    expected_consistency_keys = {
        (profile, index, view)
        for profile in R1_PROFILES
        for index in range(1, 4)
        for view in R1_CANONICAL_VIEW_KEYS
    }
    actual_consistency_keys: set[tuple[str, int, str]] = set()
    for row in consistency:
        row = row if isinstance(row, dict) else {}
        try:
            key = (
                str(row.get("profile") or ""),
                int(row.get("session_index")),
                str(row.get("view_key") or ""),
            )
        except (TypeError, ValueError):
            key = ("", 0, "")
        actual_consistency_keys.add(key)
        ui = row.get("ui")
        ui = ui if isinstance(ui, dict) else {}
        second = row.get("second_client")
        second = second if isinstance(second, dict) else {}
        required = ("row_count", "revision", "canonical_hash")
        if (
            row.get("agreement") is not True
            or any(ui.get(field) != second.get(field) for field in required)
            or not isinstance(ui.get("row_count"), int)
            or not str(ui.get("revision") or "")
            or _HEX64.fullmatch(str(ui.get("canonical_hash") or "")) is None
        ):
            failures.append("R1 second-client row_count/revision/canonical_hash mismatch")
    if len(consistency) != 84 or actual_consistency_keys != expected_consistency_keys:
        failures.append("R1 second-client matrix is not 14/14 for every profile/session")

    if root.get("classification_counts") != R1_CLASSIFICATION_COUNTS:
        failures.append("R1 classification counts are incomplete or drifted")
    lifecycle = root.get("lifecycle_samples")
    lifecycle = lifecycle if isinstance(lifecycle, dict) else {}
    if set(lifecycle) != {"startup", "login", "main_interactive"} or any(
        not isinstance(lifecycle.get(name), list) or len(lifecycle[name]) != 6
        for name in ("startup", "login", "main_interactive")
    ):
        failures.append("R1 startup/login/main_interactive samples are not separate")
    elif any(
        not isinstance(row, dict) or not _r1_nonnegative_finite(row.get("duration_ms"))
        for name in ("startup", "login", "main_interactive")
        for row in lifecycle[name]
    ):
        failures.append("R1 lifecycle sample duration is invalid")
    elif any(
        row.get("full_recompute_jobs_created") != 0
        or row.get("full_recompute_jobs_transitioned") != 0
        for name in ("startup", "login", "main_interactive")
        for row in lifecycle[name]
    ):
        failures.append("R1 lifecycle includes a full recompute")

    integrity = root.get("integrity")
    integrity = integrity if isinstance(integrity, dict) else {}
    if (
        any(
            integrity.get(field) != 0
            for field in (
                "skips",
                "deadlines",
                "discarded_samples",
                "missing_samples",
                "residual_threads",
                "residual_processes",
                "visible_dialogs",
            )
        )
        or integrity.get("cleanup_complete") is not True
    ):
        failures.append("R1 integrity/cleanup evidence is not zero-residual")
    return failures


def _job_identity(item: Mapping[str, Any]) -> tuple[str, str]:
    return str(item.get("job_id") or ""), str(item.get("job_type") or "")


def _job_state(item: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        str(item.get("status") or ""),
        int(item.get("attempts") or 0),
        item.get("output_revision"),
        str(item.get("started_at") or ""),
        str(item.get("finished_at") or ""),
    )


def _assert_no_full_recompute(
    *,
    event_name: str,
    before: Sequence[Mapping[str, Any]],
    after: Sequence[Mapping[str, Any]],
    full_job_types: set[str],
) -> dict[str, Any]:
    before_by_id = {_job_identity(item)[0]: item for item in before}
    created = [item for item in after if _job_identity(item)[0] not in before_by_id]
    full = [item for item in created if _job_identity(item)[1] in full_job_types]
    if full:
        raise SamplingError(f"{event_name} created {len(full)} forbidden full recompute job(s)")
    transitioned = [
        item
        for item in after
        if (before_item := before_by_id.get(_job_identity(item)[0])) is not None
        and _job_identity(item)[1] in full_job_types
        and _job_state(item) != _job_state(before_item)
    ]
    if transitioned:
        raise SamplingError(
            f"{event_name} transitioned {len(transitioned)} forbidden full recompute job(s)"
        )
    return {
        "jobs_before": len(before),
        "jobs_after": len(after),
        "jobs_created": len(created),
        "full_recompute_jobs_created": 0,
        "full_recompute_jobs_transitioned": 0,
        "created_job_type_hashes": sorted(_digest_text(_job_identity(item)[1]) for item in created),
    }


def _validate_incremental_jobs(
    queued: Sequence[Mapping[str, Any]],
    *,
    allowed_job_types: set[str],
    full_job_types: set[str],
    expected_project_id: str,
) -> list[Mapping[str, Any]]:
    expected_project = str(expected_project_id or "").strip()
    if not expected_project or expected_project == "__org__":
        raise SamplingError("incremental mutation expected project scope is missing")
    validated: list[Mapping[str, Any]] = []
    for item in queued:
        job_type = str(item.get("job_type") or "").strip()
        project_ids = {
            str(project_id or "").strip()
            for project_id in (item.get("project_ids") or [])
            if str(project_id or "").strip()
        }
        if job_type in full_job_types or job_type not in allowed_job_types:
            raise SamplingError("incremental mutation returned a forbidden projection job type")
        if expected_project not in project_ids:
            raise SamplingError(
                "incremental mutation returned an empty or unexpected project scope"
            )
        validated.append(item)
    return validated


def _pointer(payload: Any, pointer: str) -> Any:
    value = payload
    for part in str(pointer or "").strip("/").split("/"):
        if not part:
            continue
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            raise SamplingError(f"response omitted required JSON pointer /{pointer.strip('/')}")
    return value


def _expand(value: Any, substitutions: Mapping[str, Any]) -> Any:
    if isinstance(value, dict):
        return {key: _expand(item, substitutions) for key, item in value.items()}
    if isinstance(value, list):
        return [_expand(item, substitutions) for item in value]
    if isinstance(value, str):
        result = value
        for key, item in substitutions.items():
            result = result.replace("{" + key + "}", str(item))
        return result
    return value


def _event_matches(payload: Mapping[str, Any], expected: Mapping[str, str]) -> bool:
    """Match only the change event caused by the measured mutation.

    Some deployments wrap the mutation identity in ``payload`` or
    ``authoritative``.  Flatten only dictionaries; never accept an event that
    omits one of the exact operation/entity/client-mutation identities.
    """

    candidates: list[Mapping[str, Any]] = [payload]
    index = 0
    while index < len(candidates):
        item = candidates[index]
        index += 1
        for child in item.values():
            if isinstance(child, dict):
                candidates.append(child)

    aliases = {
        "operation": ("operation",),
        "entity_type": ("entity_type", "entityType"),
        "entity_id": ("entity_id", "entity_key", "entityId"),
        "client_mutation_id": ("client_mutation_id", "clientMutationId"),
    }
    for identity, keys in aliases.items():
        wanted = str(expected.get(identity) or "")
        if not wanted:
            return False
        observed = {
            str(item.get(key) or "")
            for item in candidates
            for key in keys
            if str(item.get(key) or "")
        }
        if wanted not in observed:
            return False
    return True


def _mutation_event_identity(
    spec: Mapping[str, Any], substitutions: Mapping[str, Any]
) -> dict[str, str]:
    expanded = _expand(dict(spec), substitutions)
    body = expanded.get("json")
    if not isinstance(body, dict):
        raise SamplingError("measured mutation request omitted its JSON identity")
    identity = {
        "operation": str(body.get("operation") or ""),
        "entity_type": str(body.get("entity_type") or ""),
        "entity_id": str(body.get("entity_id") or body.get("entity_key") or ""),
        "client_mutation_id": str(body.get("client_mutation_id") or ""),
    }
    if not all(identity.values()):
        raise SamplingError(
            "measured mutation must include operation/entity_type/entity_id/client_mutation_id"
        )
    return identity


def _explicit_ssl_context() -> ssl.SSLContext:
    raw_path = str(os.environ.get("SSL_CERT_FILE") or "").strip()
    if not raw_path:
        raise SamplingError("SSL_CERT_FILE is required for live staging TLS")
    ca_path = Path(raw_path)
    if not ca_path.is_absolute() or not ca_path.is_file():
        raise SamplingError("SSL_CERT_FILE must name an existing absolute CA file")
    try:
        context = ssl.create_default_context(cafile=str(ca_path.resolve()))
    except (OSError, ssl.SSLError) as exc:
        raise SamplingError("SSL_CERT_FILE could not initialize live staging TLS") from exc
    context.check_hostname = True
    return context


def _flow_object_inventory(payload, *, max_objects=2_000_000):
    """Diagnostic retained-object sizes, never business values or expanded routes.

    Traversal itself allocates a bounded identity set. Runs using this inventory
    must not qualify process memory/latency; sizeof excludes allocator overhead.
    """
    import sys
    from collections import Counter
    from types import MappingProxyType

    from costflow.services.flow_column_values import FlowColumnValues

    seen, sizes, counts = set(), Counter(), Counter()
    pending = [iter((payload,))]
    exhausted = object()
    complete = True
    while pending:
        value = next(pending[-1], exhausted)
        if value is exhausted:
            pending.pop()
            continue
        identity = id(value)
        if identity in seen:
            continue
        if len(seen) >= max_objects:
            complete = False
            break
        seen.add(identity)
        label = type(value).__name__
        sizes[label] += sys.getsizeof(value)
        counts[label] += 1
        if isinstance(value, FlowColumnValues):
            pending.append(iter((value.layout, value.cells)))
        elif isinstance(value, MappingProxyType):
            import gc

            pending.append(iter(gc.get_referents(value)))
        elif isinstance(value, dict):
            # FlowEditBindings deliberately exposes expanded routes through
            # normal items(); underlying bindings are the retained objects.
            from itertools import chain

            pending.append(chain.from_iterable(dict.items(value)))
        elif isinstance(value, (list, tuple)):
            pending.append(iter(value))
    rows = payload.get("rows", ())
    return {"complete": complete, "unique_objects": len(seen), "bytes_by_type": dict(sizes),
        "count_by_type": dict(counts), "retained_bytes": sum(sizes.values()), "rows": len(rows),
        "row_dict_shallow_bytes": sum(sys.getsizeof(row) for row in rows),
        "value_dict_shallow_bytes": sum(sys.getsizeof(row.get("values")) for row in rows)}


class _FlowProcessMemory:
    """Bounded process sampling for the complete-transfer diagnostic only."""

    def __init__(self):
        import psutil

        self.process = psutil.Process()
        self.stop = threading.Event()
        self.failed = False
        self.samples = 0
        self.baseline = self._read()
        self.latest = dict(self.baseline)
        self.peak = dict(self.baseline)
        self.thread = threading.Thread(target=self._run, name="flow-memory-sampler", daemon=True)

    def _read(self):
        info = self.process.memory_info()
        result = {"rss": int(info.rss)}
        if hasattr(info, "private"):
            result["private"] = int(info.private)
        return result

    def _sample(self):
        self.latest = self._read()
        self.samples += 1
        for key, value in self.latest.items():
            self.peak[key] = max(self.peak[key], value)

    def _run(self):
        while not self.stop.wait(0.02):
            try:
                self._sample()
            except Exception:
                self.failed = True
                return

    def start(self):
        self.thread.start()

    def finish(self):
        self.stop.set()
        self.thread.join(timeout=1)
        if self.thread.is_alive():
            self.failed = True
        else:
            try:
                self._sample()
            except Exception:
                self.failed = True
        return {"scope": "collector_process", "pid": self.process.pid,
            "interval_ms": 20, "samples": self.samples,
            "sampling_complete": not self.failed,
            "baseline_bytes": self.baseline, "sampled_peak_bytes": dict(self.peak),
            "end_bytes": dict(self.latest),
            "sampled_growth_bytes": {key: max(0, value - self.baseline[key]) for key, value in self.peak.items()}}


class _LiveHttp:
    def __init__(
        self,
        *,
        business_url: str,
        admin_url: str,
        session: _Session,
        proxy: str | None,
        transport_kind: str = "https_connect_proxy",
        timeout_seconds: float,
        require_fresh_login: bool = True,
    ) -> None:
        import httpx

        if not business_url.startswith("https://") or not admin_url.startswith("https://"):
            raise SamplingError("live staging endpoints must use HTTPS")
        self.business_url = business_url.rstrip("/")
        self.admin_url = admin_url.rstrip("/")
        self.session = session
        self.require_fresh_login = require_fresh_login
        self._deadline_expired = threading.Event()
        if transport_kind not in {"https_connect_proxy", "external_network_shaper"}:
            raise SamplingError("live staging transport kind is unsupported")
        if transport_kind == "https_connect_proxy" and not str(proxy or "").strip():
            raise SamplingError("live staging profile requires an explicit HTTPS CONNECT proxy")
        if transport_kind == "external_network_shaper" and str(proxy or "").strip():
            raise SamplingError("external network shaper transport must not inject a proxy")
        self.timeout_seconds = max(0.01, float(timeout_seconds))
        client_options = {
            "verify": _explicit_ssl_context(),
            "trust_env": False,
            "timeout": self.timeout_seconds,
            "headers": {"Accept-Encoding": "gzip"},
        }
        if transport_kind == "https_connect_proxy":
            client_options["proxy"] = proxy
        self.client = httpx.Client(
            **client_options,
        )

    def close(self) -> None:
        self.client.close()

    def _stream_response(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        label: str,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
    ) -> tuple[int, Mapping[str, str], bytes]:
        import httpx

        deadline = time.monotonic() + self.timeout_seconds
        try:
            with self.client.stream(
                method,
                url,
                headers=dict(headers),
                params=dict(params or {}),
                json=json_body,
                timeout=self.timeout_seconds,
            ) as response:
                chunks: list[bytes] = []
                for chunk in response.iter_bytes():
                    chunks.append(chunk)
                    if time.monotonic() >= deadline:
                        self._deadline_expired.set()
                        raise SamplingError(f"{label} timed out after {self.timeout_seconds:.2f}s")
                if time.monotonic() >= deadline:
                    self._deadline_expired.set()
                    raise SamplingError(f"{label} timed out after {self.timeout_seconds:.2f}s")
                return response.status_code, dict(response.headers), b"".join(chunks)
        except httpx.TimeoutException as exc:
            self._deadline_expired.set()
            raise SamplingError(f"{label} timed out after {self.timeout_seconds:.2f}s") from exc

    def _headers(self) -> dict[str, str]:
        from costflow import __version__

        return {
            "Authorization": f"Bearer {self.session.token}",
            "X-CostFlow-Actor-Session-Id": self.session.session_id,
            "X-CostFlow-Client-Version": str(__version__),
            "X-CostFlow-Operation-Id": uuid.uuid4().hex,
            "X-CostFlow-Diagnostics-Id": uuid.uuid4().hex,
        }

    def authenticate_and_register(
        self,
        credentials: _LoginCredentials,
    ) -> tuple[dict[str, Any], float]:
        from costflow import __version__

        if str(self.session.token or "").strip() and getattr(
            self, "require_fresh_login", True
        ):
            raise SamplingError("R1 fresh client already has an authenticated token before login")
        started = time.perf_counter()
        try:
            status_code, _headers, content = self._stream_response(
                "POST",
                self.business_url + "/auth/login",
                json_body={
                    "username": credentials.username,
                    "password": credentials.password,
                },
                headers={
                    "Accept": "application/json",
                    "X-CostFlow-Client-Version": str(__version__),
                },
                label="live authentication request",
            )
        except SamplingError:
            raise
        except Exception as exc:
            raise SamplingError(f"live authentication endpoint unavailable: {exc}") from exc
        if status_code != 200:
            raise SamplingError(f"live authentication failed with HTTP {status_code}")
        try:
            payload = json.loads(content)
        except Exception as exc:
            raise SamplingError("live authentication response was not JSON") from exc
        if not isinstance(payload, dict):
            raise SamplingError("live authentication response was not an object")
        token = str(payload.get("access_token") or "").strip()
        user_id = str(payload.get("user_id") or "").strip()
        org_id = str(payload.get("org_id") or "").strip()
        project_ids = {
            str(value or "").strip()
            for value in (payload.get("project_ids") or [])
            if str(value or "").strip()
        }
        if (
            not token
            or user_id != self.session.account_id
            or org_id != self.session.org_id
            or (self.session.project_id != "__org__" and self.session.project_id not in project_ids)
        ):
            raise SamplingError("live authentication scope did not match the bound session")
        self.session.token = token
        heartbeat, _ = self.heartbeat()
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return heartbeat, elapsed_ms

    def request(
        self,
        spec: Mapping[str, Any],
        substitutions: Mapping[str, Any],
    ) -> tuple[dict[str, Any], float, dict[str, Any]]:
        expanded = _expand(dict(spec), substitutions)
        _validate_request_spec(expanded, label="live")
        if expanded.get("response_protocol") == "flow_bundle.v1":
            return self._request_flow_bundle(expanded)
        service = str(expanded.get("service") or "business")
        base = self.admin_url if service == "admin" else self.business_url
        headers = self._headers()
        body = expanded.get("json")
        if isinstance(body, dict) and str(body.get("idempotency_key") or ""):
            headers["Idempotency-Key"] = str(body["idempotency_key"])
        started = time.perf_counter()
        try:
            status_code, response_headers, content = self._stream_response(
                str(expanded.get("method") or "GET").upper(),
                base + str(expanded["path"]),
                headers=headers,
                params=dict(expanded.get("params") or {}),
                json_body=body,
                label=f"live {service} request",
            )
        except SamplingError:
            raise
        except Exception as exc:
            raise SamplingError(f"live endpoint unavailable for {service} request: {exc}") from exc
        transfer_finished = time.perf_counter()
        expected = expanded.get("expected_status", 200)
        expected_statuses = (
            {int(expected)} if isinstance(expected, int) else {int(value) for value in expected}
        )
        if status_code not in expected_statuses:
            raise SamplingError(f"live {service} request failed with HTTP {status_code}")
        body_bytes = len(content)
        content_length = str(response_headers.get("content-length") or "").strip()
        try:
            wire_bytes = int(content_length) if content_length else body_bytes
        except ValueError:
            wire_bytes = body_bytes
        decode_started = time.perf_counter()
        try:
            payload = json.loads(content)
        except Exception as exc:
            raise SamplingError(f"live {service} response was not JSON") from exc
        if not isinstance(payload, dict):
            raise SamplingError(f"live {service} response was not an object")
        finished = time.perf_counter()
        elapsed_ms = (finished - started) * 1000.0
        return (
            payload,
            elapsed_ms,
            {
                "body_bytes": body_bytes,
                "wire_bytes": wire_bytes,
                "content_encoding": str(response_headers.get("content-encoding") or "").lower(),
                "operation_id": str(headers.get("X-CostFlow-Operation-Id") or ""),
                "transfer_ms": (transfer_finished - started) * 1000.0,
                "decode_ms": (finished - decode_started) * 1000.0,
                "request_to_result_ms": elapsed_ms,
            },
        )

    def _request_flow_bundle(self, spec):
        from costflow.services.flow_bundle import FlowBundleError, read_flow_bundle

        headers = {**self._headers(), "Accept-Encoding": "gzip", "X-CostFlow-Flow-Bundle": "flow_bundle.v1"}
        started = time.perf_counter()
        deadline = time.monotonic() + self.timeout_seconds
        wire_bytes = 0
        measurements = {}
        memory = _FlowProcessMemory()
        memory.start()
        def check_deadline():
            if time.monotonic() >= deadline:
                self._deadline_expired.set()
                raise SamplingError("complete FLOW collection exceeded its deadline")
        try:
            with self.client.stream("GET", self.business_url + spec["path"], headers=headers,
                    params=dict(spec["params"]), timeout=self.timeout_seconds) as response:
                transfer_ms = (time.perf_counter() - started) * 1000.0
                if (response.status_code != 200 or response.headers.get("X-CostFlow-Flow-Bundle") != "flow_bundle.v1"
                        or response.headers.get("Content-Encoding", "").lower() != "gzip"):
                    raise SamplingError("complete FLOW response did not negotiate the required protocol")
                def chunks():
                    nonlocal wire_bytes, transfer_ms
                    iterator = iter(response.iter_raw())
                    while True:
                        check_deadline()
                        before = time.perf_counter()
                        try:
                            chunk = next(iterator)
                        except StopIteration:
                            return
                        finally:
                            transfer_ms += (time.perf_counter() - before) * 1000.0
                        wire_bytes += len(chunk)
                        check_deadline()
                        yield chunk
                payload = read_flow_bundle(chunks(), measurements=measurements)
                check_deadline()
                if payload.get("scope_key") != spec["params"]["scope_key"]:
                    raise SamplingError("complete FLOW response scope mismatch")
        except SamplingError:
            raise
        except FlowBundleError as exc:
            raise SamplingError("complete FLOW verification failed") from exc
        except Exception as exc:
            raise SamplingError("complete FLOW transport failed") from exc
        finally:
            measurements["process_memory"] = memory.finish()
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return payload, elapsed_ms, {**measurements, "operation_id": headers["X-CostFlow-Operation-Id"],
            "response_protocol": "flow_bundle.v1", "wire_bytes": wire_bytes,
            "response_compressed_bytes": wire_bytes, "body_bytes": measurements["response_decoded_bytes"],
            "content_encoding": "gzip", "transfer_ms": transfer_ms,
            "decode_ms": max(0.0, elapsed_ms - transfer_ms), "request_to_result_ms": elapsed_ms,
            "complete_rows": payload["total_count"], "verified_end": True}

    def jobs(self) -> list[dict[str, Any]]:
        payload, _, _ = self.request(
            {"service": "business", "method": "GET", "path": "/jobs", "params": {"limit": 200}},
            {},
        )
        items = payload.get("items")
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise SamplingError("compute job inventory is unavailable")
        return [dict(item) for item in items]

    def heartbeat(self) -> tuple[dict[str, Any], float]:
        payload, elapsed, _ = self.request(
            {
                "service": "admin",
                "method": "POST",
                "path": "/sessions/heartbeat",
                "json": {
                    "session_id": self.session.session_id,
                    "device_name": "2.2.2-staging-performance",
                    "machine_id": _digest_text(platform.node())[:24],
                    "app_version": "2.2.2",
                },
            },
            {},
        )
        if payload.get("active") is not True:
            raise SamplingError("staging heartbeat did not confirm an active session")
        heartbeat_projects = {
            str(value or "").strip()
            for value in (payload.get("project_ids") or [])
            if str(value or "").strip()
        }
        if (
            str(payload.get("user_id") or "") != self.session.account_id
            or str(payload.get("org_id") or "") != self.session.org_id
            or (
                self.session.project_id != "__org__"
                and self.session.project_id not in heartbeat_projects
            )
        ):
            raise SamplingError("staging heartbeat scope did not match the bound session")
        return payload, elapsed

    def wait_for_event(
        self,
        *,
        scope_key: str,
        after_event_id: int,
        ready: threading.Event,
        timeout_seconds: float,
        expected: Mapping[str, str],
    ) -> tuple[dict[str, Any], float]:
        import httpx

        headers = self._headers()
        headers.update(
            {
                "Accept": "text/event-stream",
                "Cache-Control": "no-cache",
                "Last-Event-ID": str(after_event_id),
            }
        )

        deadline = time.monotonic() + timeout_seconds

        def read_event() -> tuple[dict[str, Any], float]:
            started = time.perf_counter()
            with self.client.stream(
                "GET",
                self.business_url + "/events",
                headers=headers,
                params={"scope_key": scope_key, "last_event_id": after_event_id},
                timeout=timeout_seconds,
            ) as response:
                if response.status_code != 200:
                    raise SamplingError(f"SSE endpoint failed with HTTP {response.status_code}")
                ready.set()
                data_lines: list[str] = []
                for line in response.iter_lines():
                    if time.monotonic() >= deadline:
                        self._deadline_expired.set()
                        raise SamplingError(
                            f"live SSE event wait timed out after {timeout_seconds:.2f}s"
                        )
                    if line.startswith("data:"):
                        data_lines.append(line[5:].strip())
                    elif not line and data_lines:
                        payload = json.loads("\n".join(data_lines))
                        if isinstance(payload, dict) and _event_matches(payload, expected):
                            return payload, (time.perf_counter() - started) * 1000.0
                        data_lines.clear()
            raise SamplingError("SSE stream ended before a change event was observed")

        try:
            return read_event()
        except httpx.TimeoutException as exc:
            self._deadline_expired.set()
            raise SamplingError(
                f"live SSE event wait timed out after {timeout_seconds:.2f}s"
            ) from exc
        except SamplingError:
            raise
        except Exception as exc:
            raise SamplingError(f"SSE propagation was not observed: {exc}") from exc


def _rows_from_payload(value: Any) -> list[dict[str, Any]]:
    candidates: list[list[dict[str, Any]]] = []

    def visit(item: Any) -> None:
        if isinstance(item, list) and item and all(isinstance(row, dict) for row in item):
            candidates.append([dict(row) for row in item])
        elif isinstance(item, dict):
            for child in item.values():
                visit(child)

    visit(value)
    if not candidates:
        raise SamplingError("500-row query response did not contain business rows")
    return max(candidates, key=len)


def _measure_call(call: Callable[[], Any]) -> tuple[Any, float]:
    started = time.perf_counter()
    result = call()
    return result, (time.perf_counter() - started) * 1000.0


def _measure_nonblocking(
    executor: ThreadPoolExecutor,
    app,
    call: Callable[[], Any],
) -> tuple[Any, float, float]:
    scheduled = time.perf_counter()
    future = executor.submit(call)
    owned_futures = getattr(executor, "_costflow_owned_futures", None)
    if owned_futures is None:
        owned_futures = set()
        executor._costflow_owned_futures = owned_futures
    owned_futures.add(future)
    pending_ms = (time.perf_counter() - scheduled) * 1000.0
    while not future.done():
        app.processEvents()
        time.sleep(0.001)
    app.processEvents()
    elapsed_ms = (time.perf_counter() - scheduled) * 1000.0
    return future.result(), pending_ms, elapsed_ms


def _shutdown_executor(
    executor: ThreadPoolExecutor,
    *,
    timeout_seconds: float = 1.0,
) -> None:
    """Cancel queued work and boundedly await every runner-owned future."""

    owned_futures = tuple(getattr(executor, "_costflow_owned_futures", ()))
    for future in owned_futures:
        future.cancel()
    executor.shutdown(wait=False, cancel_futures=True)
    _, unfinished = wait(owned_futures, timeout=max(0.01, float(timeout_seconds)))
    if unfinished:
        raise SamplingError(
            f"runner owned work did not stop before cleanup ({len(unfinished)} item(s))"
        )
    executor.shutdown(wait=True, cancel_futures=True)


def _teardown_live_measure(
    *,
    stages,
    timer,
    desktop,
    desktops,
    app,
    executor,
    clients,
    timeout_seconds: float = 1.0,
    primary_error: BaseException | None = None,
) -> None:
    """Release live resources before deleting any harness-owned cache."""

    stages.mark("close_start")
    teardown_error: Exception | None = None
    desktop_close_error: Exception | None = None
    desktop_released = desktop is None
    try:
        timer.stop()
    except Exception as exc:
        teardown_error = exc
    stages.mark("executor_shutdown_start")
    executor_error: Exception | None = None
    try:
        _shutdown_executor(executor, timeout_seconds=timeout_seconds)
    except Exception as exc:
        executor_error = exc
        if teardown_error is None:
            teardown_error = exc
    finally:
        stages.mark("executor_shutdown_end")
    if executor_error is not None:
        stages.mark("close_end")
        if primary_error is not None:
            cleanup_failures = list(getattr(primary_error, "cleanup_failures", []))
            cleanup_failures.append(safe_exception_evidence("live_measure_cleanup", teardown_error))
            primary_error.cleanup_failures = cleanup_failures
            return
        raise teardown_error
    if desktop is not None:
        stages.mark("desktop_close_start")
        try:
            desktop.close()
            desktop_released = True
        except Exception as exc:
            desktop_close_error = exc
            teardown_error = exc
        finally:
            stages.mark("desktop_close_end")
    stages.mark("qt_shutdown_start")
    try:
        app.processEvents()
        app.closeAllWindows()
        app.quit()
    except Exception as exc:
        if teardown_error is None:
            teardown_error = exc
    finally:
        stages.mark("qt_shutdown_end")
    stages.mark("clients_close_start")
    for client in clients.values():
        try:
            client.close()
        except Exception as exc:
            if teardown_error is None:
                teardown_error = exc
    stages.mark("clients_close_end")
    if desktop_close_error is not None and desktop is not None:
        stages.mark("desktop_close_retry_start")
        try:
            desktop.close()
            desktop_released = True
        except Exception:
            desktop_released = False
        finally:
            stages.mark("desktop_close_retry_end")
    stages.mark("desktop_cache_cleanup_start")
    for closed_desktop in desktops:
        if closed_desktop is desktop and not desktop_released:
            continue
        try:
            closed_desktop.cleanup()
        except Exception as exc:
            if teardown_error is None:
                teardown_error = exc
    stages.mark("desktop_cache_cleanup_end")
    stages.mark("close_end")
    if teardown_error is not None:
        if primary_error is not None:
            cleanup_failures = list(getattr(primary_error, "cleanup_failures", []))
            cleanup_failures.append(safe_exception_evidence("live_measure_cleanup", teardown_error))
            primary_error.cleanup_failures = cleanup_failures
            return
        raise teardown_error


def _qt_context():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _r1_runtime_authorized_project_ids(session: _Session) -> tuple[str, ...] | None:
    """Keep organization-wide reads server-authoritative, not JWT-edit-scope gated."""
    project_id = str(session.project_id or "").strip()
    if not project_id:
        raise SamplingError("R1 session project scope is missing")
    return None if project_id == "__org__" else (project_id,)


class _DesktopHarness:
    """Exercise the real MainWindow cloud-authority and grid controller paths."""

    def __init__(
        self,
        *,
        app,
        client: _LiveHttp,
        timeout_seconds: float,
    ) -> None:
        from costflow.app.main_window import MainWindow

        self.app = app
        self.client = client
        self.timeout_seconds = timeout_seconds
        self._temporary = tempfile.TemporaryDirectory(prefix="costflow-staging-perf-")
        started = time.perf_counter()
        self.window = MainWindow()
        self.startup_ms = (time.perf_counter() - started) * 1000.0

    def configure(self) -> float:
        from costflow.services.cloud_runtime import (
            HttpCloudRuntime,
            HttpxCloudRuntimeAdapter,
            SessionReady,
            VerifiedSnapshotStore,
        )

        started = time.perf_counter()
        session = self.client.session
        runtime_authorized_projects = _r1_runtime_authorized_project_ids(session)

        def ready() -> SessionReady:
            return SessionReady(
                user_id=session.account_id,
                session_id=session.session_id,
                active=True,
            )

        adapter = HttpxCloudRuntimeAdapter(
            base_url=self.client.business_url,
            token_provider=lambda: session.token,
            session_id_provider=lambda: session.session_id,
            session_registrar=ready,
            session_ready_provider=ready,
            client=self.client.client,
            sse_read_timeout_seconds=min(2.0, self.timeout_seconds),
        )
        cache_path = Path(self._temporary.name) / "cache.sqlite"
        runtime = HttpCloudRuntime(
            adapter,
            cache=VerifiedSnapshotStore(cache_path),
            authorized_project_ids=runtime_authorized_projects,
            max_reconnect_attempts=1,
        )
        self.window._v2_configure_cloud_runtime(
            runtime,
            account_id=session.account_id,
            org_id=session.org_id,
            project_id=session.project_id,
            authorized_project_ids=runtime_authorized_projects or (),
        )
        self.window.show()
        self.app.processEvents()
        if not self.window.isVisible() or not self.window.isEnabled():
            raise SamplingError("real MainWindow did not become interactive after session ready")
        return (time.perf_counter() - started) * 1000.0

    def load_view(
        self,
        view_key: str,
        *,
        gap_sampler: _InteractiveGapSampler | None = None,
        direct_stage: str = "view_request_feedback",
        publication_stage: str | None = None,
    ) -> tuple[float, float]:
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest

        from costflow.views.grid_columns import ViewMode

        try:
            mode = ViewMode(view_key)
        except ValueError as exc:
            raise SamplingError(f"scenario view_key is not a real ViewMode: {view_key}") from exc
        buttons = getattr(self.window, "_v2_home_view_buttons", None)
        button = buttons.get(view_key) if isinstance(buttons, Mapping) else None
        if button is None:
            raise SamplingError(f"real MainWindow has no view button for {view_key}")
        is_enabled = getattr(button, "isEnabled", None)
        if callable(is_enabled) and not is_enabled():
            raise SamplingError(f"real MainWindow view button is disabled for {view_key}")
        feedback_started = time.perf_counter()
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        if getattr(self.window, "_v2_view_mode", None) != mode:
            raise SamplingError(f"real MainWindow view button did not activate {view_key}")
        feedback_ms = (time.perf_counter() - feedback_started) * 1000.0
        if gap_sampler is not None:
            gap_sampler.record_duration(
                sample_class="direct_user_operation",
                stage=direct_stage,
                duration_ms=feedback_ms,
            )
        if gap_sampler is not None and publication_stage is not None:
            gap_sampler.resume(
                sample_class="cold_async_publication",
                stage=publication_stage,
            )
        try:
            self._wait_for_authoritative_publication(
                view_key,
                previous=None,
                minimum_event_sequence=0,
                require_content_change=False,
                started=feedback_started,
                allow_empty=True,
            )
            self._wait_for_current_listener_admission(
                view_key,
                deadline=time.monotonic()
                + max(
                    0.0,
                    self.timeout_seconds - (time.perf_counter() - feedback_started),
                ),
            )
        finally:
            if gap_sampler is not None and publication_stage is not None:
                gap_sampler.pause()
        return feedback_ms, (time.perf_counter() - feedback_started) * 1000.0

    def _wait_for_current_listener_admission(
        self,
        view_key: str,
        *,
        deadline: float,
    ) -> None:
        while True:
            self.app.processEvents()
            snapshot = getattr(self.window, "_v2_cloud_snapshot", None)
            expected = self._publication_marker(snapshot)
            worker = getattr(self.window, "_v2_cloud_change_worker", None)
            scope = getattr(self.window, "_v2_cloud_change_scope", None)
            generation = int(getattr(worker, "_generation", 0) or 0)
            current_generation = int(getattr(self.window, "_v2_cloud_change_generation", 0) or 0)
            worker_scope = (
                (
                    str(getattr(scope, "account_id", "") or ""),
                    str(getattr(scope, "org_id", "") or ""),
                    str(getattr(scope, "project_id", "") or ""),
                    str(getattr(scope, "view_key", "") or ""),
                    tuple(str(value) for value in (getattr(scope, "project_ids", ()) or ())),
                )
                if scope is not None
                else None
            )
            current = (
                worker is not None
                and expected is not None
                and expected["view_key"] == str(view_key)
                and worker_scope == expected["scope"]
                and generation == current_generation
            )
            admitted = getattr(worker, "admission_event", None)
            if current and isinstance(admitted, threading.Event) and admitted.is_set():
                return
            is_running = getattr(worker, "isRunning", None)
            if current and callable(is_running) and not is_running():
                raise SamplingError("listener stopped before HTTP admission")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SamplingError("listener HTTP admission timed out")
            if current and not isinstance(admitted, threading.Event):
                raise SamplingError("current listener does not expose HTTP admission")
            if isinstance(admitted, threading.Event):
                admitted.wait(min(0.01, remaining))

    def capture_authoritative_publication(self, view_key: str) -> dict[str, Any]:
        snapshot = getattr(self.window, "_v2_cloud_snapshot", None)
        marker = self._publication_marker(snapshot)
        if marker is None or marker["view_key"] != str(view_key):
            raise SamplingError("real MainWindow has no matching authoritative publication")
        marker["published_row_count"] = len(self.window._v2_dyn_grid.grid_model().rows())
        return marker

    def wait_for_listener_publication(
        self,
        view_key: str,
        *,
        previous: Mapping[str, Any],
        minimum_event_sequence: int,
        require_content_change: bool,
        allow_empty: bool = False,
        started: float | None = None,
    ) -> float:
        return self._wait_for_authoritative_publication(
            view_key,
            previous=previous,
            minimum_event_sequence=minimum_event_sequence,
            require_content_change=require_content_change,
            started=time.perf_counter() if started is None else float(started),
            allow_empty=allow_empty,
        )

    def _wait_for_authoritative_publication(
        self,
        view_key: str,
        *,
        previous: Mapping[str, Any] | None,
        minimum_event_sequence: int,
        require_content_change: bool,
        started: float,
        allow_empty: bool = False,
    ) -> float:
        expected_scope = dict(previous or {}).get("scope")
        deadline = time.monotonic() + self.timeout_seconds
        while True:
            self.app.processEvents()
            snapshot = getattr(self.window, "_v2_cloud_snapshot", None)
            marker = self._publication_marker(snapshot)
            if self._publication_is_acceptable(
                marker,
                view_key=view_key,
                expected_scope=expected_scope,
                previous=previous,
                minimum_event_sequence=minimum_event_sequence,
                require_content_change=require_content_change,
            ):
                rows = self.window._v2_dyn_grid.grid_model().rows()
                if not rows and not allow_empty:
                    raise SamplingError("real MainWindow authoritative publication has no rows")
                return (time.perf_counter() - started) * 1000.0
            worker = getattr(self.window, "_v2_cloud_snapshot_worker", None)
            if worker is not None and not worker.isRunning():
                self.app.processEvents()
                snapshot = getattr(self.window, "_v2_cloud_snapshot", None)
                marker = self._publication_marker(snapshot)
                if self._publication_is_acceptable(
                    marker,
                    view_key=view_key,
                    expected_scope=expected_scope,
                    previous=previous,
                    minimum_event_sequence=minimum_event_sequence,
                    require_content_change=require_content_change,
                ):
                    rows = self.window._v2_dyn_grid.grid_model().rows()
                    if not rows and not allow_empty:
                        raise SamplingError("real MainWindow authoritative publication has no rows")
                    return (time.perf_counter() - started) * 1000.0
                current_worker = getattr(self.window, "_v2_cloud_snapshot_worker", None)
                detail = str(getattr(self.window, "_v2_cloud_publication_error", "") or "").strip()
                loading_scope = getattr(self.window, "_v2_cloud_loading_scope", None)
                change_worker = getattr(self.window, "_v2_cloud_change_worker", None)
                change_scope = getattr(self.window, "_v2_cloud_change_scope", None)
                change_scope_marker = (
                    (
                        str(getattr(change_scope, "account_id", "") or ""),
                        str(getattr(change_scope, "org_id", "") or ""),
                        str(getattr(change_scope, "project_id", "") or ""),
                        str(getattr(change_scope, "view_key", "") or ""),
                        tuple(
                            str(value)
                            for value in (getattr(change_scope, "project_ids", ()) or ())
                        ),
                    )
                    if change_scope is not None
                    else None
                )
                change_is_running = getattr(change_worker, "isRunning", None)
                recoverable_epoch_change = (
                    detail.endswith("cloud authority changed while the snapshot was loading")
                    and expected_scope is not None
                    and change_worker is not None
                    and callable(change_is_running)
                    and bool(change_is_running())
                    and change_scope_marker == expected_scope
                    and int(getattr(change_worker, "_generation", 0) or 0)
                    == int(getattr(self.window, "_v2_cloud_change_generation", 0) or 0)
                )
                if (
                    current_worker is worker
                    and detail
                    and loading_scope is None
                    and not self._worker_is_current(worker)
                    and not recoverable_epoch_change
                ):
                    raise SamplingError(
                        "real MainWindow current cloud snapshot failed to publish: " + detail
                    )
            if time.monotonic() >= deadline:
                raise SamplingError("real MainWindow authoritative publication timed out")
            time.sleep(0.001)

    def _worker_is_current(self, worker) -> bool:
        state = getattr(self.window, "_v2_cloud_authority_state", None)
        generation = getattr(worker, "_generation", None)
        scope = getattr(worker, "_scope", None)
        is_current = getattr(state, "is_current", None)
        if generation is None or scope is None or not callable(is_current):
            return True
        return bool(is_current(scope, int(generation)))

    @staticmethod
    def _publication_marker(snapshot) -> dict[str, Any] | None:
        if snapshot is None:
            return None
        scope = getattr(snapshot, "scope", None)
        if scope is None:
            return None
        return {
            "scope": (
                str(getattr(scope, "account_id", "") or ""),
                str(getattr(scope, "org_id", "") or ""),
                str(getattr(scope, "project_id", "") or ""),
                str(getattr(scope, "view_key", "") or ""),
                tuple(str(value) for value in (getattr(scope, "project_ids", ()) or ())),
            ),
            "view_key": str(getattr(scope, "view_key", "") or ""),
            "event_sequence": int(getattr(snapshot, "event_sequence", 0) or 0),
            "revision": str(getattr(snapshot, "revision", "") or ""),
            "content_hash": str(getattr(snapshot, "content_hash", "") or ""),
        }

    @staticmethod
    def _publication_is_acceptable(
        marker: Mapping[str, Any] | None,
        *,
        view_key: str,
        expected_scope: Any,
        previous: Mapping[str, Any] | None,
        minimum_event_sequence: int,
        require_content_change: bool,
    ) -> bool:
        if marker is None or marker.get("view_key") != str(view_key):
            return False
        if expected_scope is not None and marker.get("scope") != expected_scope:
            return False
        if int(marker.get("event_sequence") or 0) < int(minimum_event_sequence):
            return False
        if require_content_change and previous is not None:
            if str(marker.get("content_hash") or "") == str(previous.get("content_hash") or ""):
                return False
        return True

    def published_row_count(self) -> int:
        return len(self.window._v2_dyn_grid.grid_model().rows())

    def apply_sort(self, column_key: str) -> float:
        if column_key not in {
            column.key for column in self.window._v2_dyn_grid.grid_model().columns()
        }:
            raise SamplingError(f"scenario sort_key is not visible: {column_key}")
        self.window._v2_grid_header_filters = {}
        self.window._v2_grid_header_sorts = {column_key: "asc"}
        _, elapsed = _measure_call(self.window._v2_apply_header_filters)
        self.app.processEvents()
        return elapsed

    def apply_filter(self, column_key: str) -> float:
        from costflow.views.excel_header_menu import TEXT_CONTAINS, HeaderFilterSpec

        rows = list(self.window._v2_dyn_grid.grid_model().rows())
        if not rows:
            raise SamplingError("real MainWindow view has no rows to filter")
        sample = next(
            (
                str(row.cells.get(column_key, "") or "")
                for row in rows
                if str(row.cells.get(column_key, "") or "")
            ),
            "",
        )
        if not sample:
            raise SamplingError(f"scenario filter_key has no non-empty sample: {column_key}")
        self.window._v2_grid_header_sorts = {}
        self.window._v2_grid_header_filters = {
            column_key: HeaderFilterSpec(
                column_key=column_key,
                text_mode=TEXT_CONTAINS,
                text_query=sample[: max(1, len(sample) // 2)],
            )
        }
        _, elapsed = _measure_call(self.window._v2_apply_header_filters)
        self.app.processEvents()
        return elapsed

    def repaint_authoritative(self, view_key: str) -> float:
        raise SamplingError(
            "manual authoritative repaint is forbidden; wait for the product listener"
        )

    def close(self) -> None:
        from unittest.mock import patch

        window = self.window
        # This is the acceptance harness' own deterministic teardown, not a
        # simulated user click.  Keep the product confirmation unchanged while
        # ensuring an offscreen native modal cannot hold the evidence runner.
        with patch(
            "costflow.views.close_confirmation.confirm_application_close",
            return_value=True,
        ):
            close_accepted = bool(window.close())
        deadline = time.monotonic() + max(1.0, float(getattr(self, "timeout_seconds", 1.0)))
        while True:
            self.app.processEvents()
            is_visible = getattr(window, "isVisible", None)
            visible = bool(is_visible()) if callable(is_visible) else False
            retry_scheduled = bool(getattr(window, "_v2_close_retry_scheduled", False))
            pending_workers = tuple(getattr(window, "_v2_close_pending_workers", ()) or ())
            running_workers = sum(
                bool(is_running())
                for worker in pending_workers
                if callable(is_running := getattr(worker, "isRunning", None))
            )
            self._close_diagnostics = {
                "close_accepted": close_accepted,
                "visible": visible,
                "retry_scheduled": retry_scheduled,
                "pending_worker_count": len(pending_workers),
                "running_worker_count": running_workers,
            }
            if not visible and not retry_scheduled and not pending_workers and running_workers == 0:
                break
            if time.monotonic() >= deadline:
                raise SamplingError(
                    f"real MainWindow close did not release Qt workers: {self._close_diagnostics}"
                )
            time.sleep(0.001)
        window._v2_cloud_runtime = None
        window.deleteLater()
        self.app.processEvents()
        self.window = None

    def cleanup(self) -> None:
        """Remove the cache only after shared Qt, executor, and clients stop."""

        self._temporary.cleanup()


def _request_spec_for_query(view: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "service": "business",
        "method": "GET",
        "path": str(view["query_500_path"]),
        "params": {**dict(view.get("query_500_params") or {}), "limit": 500},
    }


def _observe_no_recompute(
    *,
    event_name: str,
    client: _LiveHttp,
    full_types: set[str],
    call: Callable[[], Any],
    executor: ThreadPoolExecutor,
    app,
    gap_sampler: _InteractiveGapSampler | None = None,
    gap_sample_class: str = "direct_user_operation",
    gap_stage: str = "",
    record_gap_duration: bool = True,
) -> tuple[Any, dict[str, Any]]:
    before, _, _ = _measure_nonblocking(executor, app, client.jobs)
    started = time.perf_counter()
    result = call()
    elapsed_ms = (time.perf_counter() - started) * 1_000.0
    if gap_sampler is not None and record_gap_duration:
        gap_sampler.record_duration(
            sample_class=gap_sample_class,
            stage=gap_stage,
            duration_ms=elapsed_ms,
        )
    after, _, _ = _measure_nonblocking(executor, app, client.jobs)
    return result, _assert_no_full_recompute(
        event_name=event_name,
        before=before,
        after=after,
        full_job_types=full_types,
    )


def _run_profile_mutation(
    *,
    profile: str,
    primary: _LiveHttp,
    secondary: _LiveHttp,
    desktop: _DesktopHarness,
    view_key: str,
    spec: Mapping[str, Any],
    restore_spec: Mapping[str, Any],
    scope_key: str,
    manifest_event_sequence: int,
    executor: ThreadPoolExecutor,
    app,
    run_id: str,
    timeout_seconds: float,
    allowed_job_types: set[str],
    full_job_types: set[str],
    expected_project_id: str,
    gap_sampler: _InteractiveGapSampler | None = None,
) -> dict[str, Any]:
    publication_before = desktop.capture_authoritative_publication(view_key)
    substitutions: dict[str, Any] = {"RUN_ID": run_id}
    expected_event = _mutation_event_identity(spec, substitutions)
    expanded_spec = _expand(dict(spec), substitutions)
    body = expanded_spec.get("json")
    if (
        str(expanded_spec.get("service") or "business") != "business"
        or str(expanded_spec.get("method") or "GET").upper() != "POST"
        or str(expanded_spec.get("path") or "") != "/mutations"
        or not isinstance(body, dict)
    ):
        raise SamplingError("incremental mutation is not a Business API mutation command")
    idempotency_key = str(body.get("idempotency_key") or "").strip()
    client_mutation_id = str(body.get("client_mutation_id") or "").strip()
    if not idempotency_key or idempotency_key != client_mutation_id:
        raise SamplingError("incremental mutation identity is missing or inconsistent")
    expected_revision = body.get("expected_revision")
    if expected_revision is None:
        expected_revision = body.get("base_revision")
    from costflow.services.cloud_runtime import MutationCommand

    command = MutationCommand(
        operation=str(body.get("operation") or ""),
        entity_type=str(body.get("entity_type") or ""),
        entity_id=str(body.get("entity_id") or ""),
        field_key=str(body.get("field_key") or ""),
        expected_revision=str(expected_revision if expected_revision is not None else ""),
        payload=dict(body.get("payload") or {}),
        idempotency_key=idempotency_key,
        client_mutation_id=client_mutation_id,
    )
    before_jobs, _, _ = _measure_nonblocking(executor, app, primary.jobs)
    ready = threading.Event()
    event_future = executor.submit(
        secondary.wait_for_event,
        scope_key=scope_key,
        after_event_id=manifest_event_sequence,
        ready=ready,
        timeout_seconds=timeout_seconds,
        expected=expected_event,
    )
    executor._costflow_owned_futures.add(event_future)
    job_future = None
    publication_after = None
    if not ready.wait(min(5.0, timeout_seconds)):
        raise SamplingError(f"{profile} SSE stream did not become ready")
    mutation_started = time.perf_counter()
    try:
        window = desktop.window
        if window is None:
            raise SamplingError("incremental mutation MainWindow is unavailable")
        if getattr(window, "_v2_cloud_active_mutation", None) is not None or bool(
            getattr(window, "_v2_cloud_mutation_queue", None)
        ):
            raise SamplingError("incremental mutation MainWindow is not idle")
        original_completed = window._v2_on_authoritative_mutation_completed
        completion: dict[str, Any] = {}

        def capture_completed(_window, generation, result) -> None:
            completion["generation"] = int(generation)
            completion["result"] = result
            completion["confirmed_at"] = time.perf_counter()
            original_completed(generation, result)

        window._v2_on_authoritative_mutation_completed = MethodType(
            capture_completed,
            window,
        )
        pending_started = time.perf_counter()
        try:
            if window._v2_dispatch_authoritative_mutation(command) is not True:
                raise SamplingError("incremental mutation MainWindow dispatch was rejected")
            pending_ms = (time.perf_counter() - pending_started) * 1000.0
            if gap_sampler is not None:
                gap_sampler.record_duration(
                    sample_class="direct_user_operation",
                    stage=f"{profile}_mutation_dispatch",
                    duration_ms=pending_ms,
                )
        finally:
            window._v2_on_authoritative_mutation_completed = original_completed
        confirm_deadline = time.monotonic() + timeout_seconds
        while "result" not in completion:
            app.processEvents()
            mutation_error = str(getattr(window, "_v2_cloud_last_mutation_error", "") or "").strip()
            if mutation_error:
                raise SamplingError(f"{profile} MainWindow mutation failed: {mutation_error}")
            remaining = confirm_deadline - time.monotonic()
            if remaining <= 0:
                raise SamplingError(f"{profile} MainWindow mutation confirmation timed out")
            threading.Event().wait(min(0.001, remaining))
        result = completion["result"]
        confirm_ms = (float(completion["confirmed_at"]) - mutation_started) * 1000.0
        request_ms = confirm_ms
        response_event_sequence = int(getattr(result, "event_sequence", 0) or 0)
        authoritative = getattr(result, "payload", None)
        if not isinstance(authoritative, dict):
            raise SamplingError("mutation result omitted authoritative readback")
        substitutions.update(
            {
                "REVISION": getattr(result, "revision", ""),
                "ENTITY_ID": authoritative.get("entity_id")
                or authoritative.get("entity_key")
                or command.entity_id,
            }
        )
        if response_event_sequence <= 0:
            raise SamplingError(f"{profile} mutation result omitted its event sequence")
        repaint_ms = float(
            desktop.wait_for_listener_publication(
                view_key,
                previous=publication_before,
                minimum_event_sequence=response_event_sequence,
                require_content_change=True,
                started=mutation_started,
            )
        )
        publication_after = desktop.capture_authoritative_publication(view_key)
        after_jobs, _, _ = _measure_nonblocking(executor, app, primary.jobs)
        before_job_ids = {_job_identity(item)[0] for item in before_jobs if _job_identity(item)[0]}
        queued = [item for item in after_jobs if _job_identity(item)[0] not in before_job_ids]
        queued_ids = [_job_identity(item)[0] for item in queued]
        if not queued_ids or any(not job_id for job_id in queued_ids):
            raise SamplingError("incremental mutation created no identifiable projection job")
        if len(set(queued_ids)) != len(queued_ids):
            raise SamplingError("incremental mutation created duplicate projection job identities")
        validated_jobs = _validate_incremental_jobs(
            queued,
            allowed_job_types=allowed_job_types,
            full_job_types=full_job_types,
            expected_project_id=expected_project_id,
        )
        target_job_ids = [str(item["job_id"]) for item in validated_jobs]
        execute_path = "/jobs/run-once?" + urlencode(
            [("max_jobs", str(len(target_job_ids)))]
            + [("job_ids", job_id) for job_id in target_job_ids]
        )
        (execute_response, _, _), _, _ = _measure_nonblocking(
            executor,
            app,
            lambda: primary.request(
                {
                    "service": "business",
                    "method": "POST",
                    "path": execute_path,
                },
                substitutions,
            ),
        )
        execute_items = execute_response.get("items")
        execute_by_id = (
            {
                str(item.get("job_id") or "").strip(): item
                for item in execute_items
                if isinstance(item, dict)
            }
            if isinstance(execute_items, list)
            else {}
        )
        if (
            execute_response.get("attempted") != len(target_job_ids)
            or execute_response.get("completed") != len(target_job_ids)
            or execute_response.get("failed") != 0
            or not isinstance(execute_items, list)
            or len(execute_items) != len(target_job_ids)
            or set(execute_by_id) != set(target_job_ids)
            or any(
                str(item.get("status") or "") != "succeeded"
                for item in execute_by_id.values()
            )
        ):
            raise SamplingError("incremental projection exact job execution failed")
        incremental_started = time.perf_counter()

        def poll_incremental_jobs() -> tuple[float, list[int], list[float]]:
            output_revisions = []
            progress_samples = []
            created_times = []
            finished_times = []
            for queued_job in validated_jobs:
                if not isinstance(queued_job, dict) or not str(queued_job.get("job_id") or ""):
                    raise SamplingError("incremental mutation returned an invalid job identity")
                job_id = str(queued_job["job_id"])
                deadline = time.monotonic() + timeout_seconds
                while True:
                    job, _, _ = primary.request(
                        {
                            "service": "business",
                            "method": "GET",
                            "path": f"/jobs/{job_id}",
                        },
                        substitutions,
                    )
                    progress_samples.append((time.perf_counter() - incremental_started) * 1000.0)
                    if str(job.get("status") or "") in {"succeeded", "done"}:
                        if job.get("output_revision") is None:
                            raise SamplingError(
                                "incremental projection job omitted output_revision"
                            )
                        created_at = str(job.get("created_at") or "").strip()
                        finished_at = str(job.get("finished_at") or "").strip()
                        try:
                            created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
                            finished = datetime.fromisoformat(finished_at.replace("Z", "+00:00"))
                        except ValueError as exc:
                            raise SamplingError(
                                "incremental projection job timestamps are invalid"
                            ) from exc
                        if created.tzinfo is None or finished.tzinfo is None or finished < created:
                            raise SamplingError(
                                "incremental projection job timestamps are missing or reversed"
                            )
                        output_revisions.append(int(job["output_revision"]))
                        created_times.append(created)
                        finished_times.append(finished)
                        break
                    if str(job.get("status") or "") in {"failed", "dead"}:
                        raise SamplingError("incremental projection job failed")
                    if time.monotonic() >= deadline:
                        raise SamplingError("incremental projection job timed out")
                    time.sleep(0.1)
            if not created_times or len(created_times) != len(validated_jobs):
                raise SamplingError("incremental projection job timestamps are incomplete")
            incremental_ms = (max(finished_times) - min(created_times)).total_seconds() * 1000.0
            return incremental_ms, output_revisions, progress_samples

        job_future = executor.submit(poll_incremental_jobs)
        executor._costflow_owned_futures.add(job_future)
        event_deadline = time.monotonic() + timeout_seconds
        while not event_future.done() or not job_future.done():
            app.processEvents()
            if time.monotonic() >= event_deadline:
                raise SamplingError(f"{profile} mutation observation timed out")
            time.sleep(0.001)
        event, stream_elapsed_ms = event_future.result()
        incremental_ms, output_revisions, progress_samples = job_future.result()
        propagation_ms = (time.perf_counter() - mutation_started) * 1000.0
        event_sequence = int(event.get("event_sequence") or event.get("sequence") or 0)
        if event_sequence <= 0:
            raise SamplingError(f"{profile} exact SSE mutation event omitted its sequence")
        if event_sequence != response_event_sequence:
            raise SamplingError(
                f"{profile} mutation response/SSE sequence mismatch: "
                f"{response_event_sequence} != {event_sequence}"
            )
        return {
            "pending_ms": pending_ms,
            "request_ms": request_ms,
            "confirm_ms": confirm_ms,
            "repaint_ms": repaint_ms,
            "propagation_ms": propagation_ms,
            "stream_elapsed_ms": stream_elapsed_ms,
            "second_client_sse_ms": stream_elapsed_ms,
            "incremental_projection_ms": incremental_ms,
            "event_sequence": event_sequence,
            "publication_after": (
                dict(publication_after) if publication_after is not None else None
            ),
            "queued_job_count": len(validated_jobs),
            "output_revisions": output_revisions,
            "job_poll_samples_ms": progress_samples,
            "event_identity_hash": _digest_text(
                json.dumps(expected_event, sort_keys=True, separators=(",", ":"))
            ),
        }
    finally:
        primary_error = sys.exception()
        if job_future is not None and not job_future.done():
            job_deadline = time.monotonic() + timeout_seconds
            while not job_future.done() and time.monotonic() < job_deadline:
                app.processEvents()
                time.sleep(0.001)
            if not job_future.done():
                job_future.cancel()
        try:
            restore_before = (
                publication_after
                if publication_after is not None
                else (desktop.capture_authoritative_publication(view_key))
            )
            (restore_response, _, _), _, _ = _measure_nonblocking(
                executor,
                app,
                lambda: primary.request(restore_spec, substitutions),
            )
            restore_event_sequence = int(restore_response.get("event_sequence") or 0)
            if restore_event_sequence <= 0:
                raise SamplingError(
                    f"{profile} staging mutation restore omitted its event sequence"
                )
            restore_jobs = restore_response.get("queued_jobs")
            if not isinstance(restore_jobs, list) or not restore_jobs:
                raise SamplingError(
                    f"{profile} staging mutation restore omitted its projection jobs"
                )
            validated_restore_jobs = _validate_incremental_jobs(
                restore_jobs,
                allowed_job_types=allowed_job_types,
                full_job_types=full_job_types,
                expected_project_id=expected_project_id,
            )
            restore_job_ids = [str(item["job_id"]) for item in validated_restore_jobs]
            restore_execute_path = "/jobs/run-once?" + urlencode(
                [("max_jobs", str(len(restore_job_ids)))]
                + [("job_ids", job_id) for job_id in restore_job_ids]
            )
            (restore_execute, _, _), _, _ = _measure_nonblocking(
                executor,
                app,
                lambda: primary.request(
                    {
                        "service": "business",
                        "method": "POST",
                        "path": restore_execute_path,
                    },
                    substitutions,
                ),
            )
            restore_items = restore_execute.get("items")
            restore_by_id = (
                {
                    str(item.get("job_id") or "").strip(): item
                    for item in restore_items
                    if isinstance(item, dict)
                }
                if isinstance(restore_items, list)
                else {}
            )
            if (
                restore_execute.get("attempted") != len(restore_job_ids)
                or restore_execute.get("completed") != len(restore_job_ids)
                or restore_execute.get("failed") != 0
                or not isinstance(restore_items, list)
                or len(restore_items) != len(restore_job_ids)
                or set(restore_by_id) != set(restore_job_ids)
                or any(
                    str(item.get("status") or "") != "succeeded"
                    for item in restore_by_id.values()
                )
            ):
                raise SamplingError("staging restore exact job execution failed")
            desktop.wait_for_listener_publication(
                view_key,
                previous=restore_before,
                minimum_event_sequence=restore_event_sequence,
                require_content_change=True,
                allow_empty=(
                    "published_row_count" in publication_before
                    and int(publication_before["published_row_count"]) == 0
                ),
            )
        except Exception as exc:
            cleanup_failure = safe_exception_evidence("profile_mutation_restore", exc)
            if primary_error is not None:
                cleanup_failures = list(getattr(primary_error, "cleanup_failures", []))
                cleanup_failures.append(cleanup_failure)
                primary_error.cleanup_failures = cleanup_failures
            else:
                cleanup_error = SamplingError(f"{profile} staging mutation restore failed")
                cleanup_error.cleanup_failures = [cleanup_failure]
                raise cleanup_error from exc


def _run_unrelated_mutation(
    *,
    primary: _LiveHttp,
    spec: Mapping[str, Any],
    restore_spec: Mapping[str, Any],
    executor: ThreadPoolExecutor,
    app,
    run_id: str,
    capture_publication: Callable[[], Mapping[str, Any]],
    wait_for_publication: Callable[..., float],
) -> dict[str, float]:
    publication_before = capture_publication()
    substitutions: dict[str, Any] = {"RUN_ID": run_id}
    try:
        (response, _request_ms, _), pending_ms, confirm_ms = _measure_nonblocking(
            executor,
            app,
            lambda: primary.request(spec, substitutions),
        )
        authoritative = response.get("authoritative")
        if not isinstance(authoritative, dict):
            raise SamplingError("unrelated mutation omitted authoritative readback")
        substitutions.update(
            {
                "REVISION": response.get("revision", ""),
                "ENTITY_ID": response.get("entity_id") or response.get("entity_key") or "",
            }
        )
        event_sequence = int(response.get("event_sequence") or 0)
        if event_sequence <= 0:
            raise SamplingError("unrelated mutation omitted its event sequence")
        return {
            "pending_ms": pending_ms,
            "confirm_ms": confirm_ms,
            "repaint_ms": float(
                wait_for_publication(
                    previous=publication_before,
                    minimum_event_sequence=event_sequence,
                    require_content_change=False,
                )
            ),
        }
    finally:
        primary_error = sys.exception()
        try:
            restore_before = capture_publication()
            (restore_response, _, _), _, _ = _measure_nonblocking(
                executor,
                app,
                lambda: primary.request(restore_spec, substitutions),
            )
            restore_event_sequence = int(restore_response.get("event_sequence") or 0)
            if restore_event_sequence <= 0:
                raise SamplingError("unrelated mutation restore omitted its event sequence")
            wait_for_publication(
                previous=restore_before,
                minimum_event_sequence=restore_event_sequence,
                require_content_change=False,
            )
        except Exception as exc:
            cleanup_failure = safe_exception_evidence("unrelated_mutation_restore", exc)
            if primary_error is not None:
                cleanup_failures = list(getattr(primary_error, "cleanup_failures", []))
                cleanup_failures.append(cleanup_failure)
                primary_error.cleanup_failures = cleanup_failures
            else:
                cleanup_error = SamplingError("unrelated staging mutation restore failed")
                cleanup_error.cleanup_failures = [cleanup_failure]
                raise cleanup_error from exc


def _measure_task(
    *,
    client: _LiveHttp,
    task: Mapping[str, Any],
    run_id: str,
    timeout_seconds: float,
    executor: ThreadPoolExecutor | None = None,
) -> tuple[list[float], float]:
    deadline = time.monotonic() + timeout_seconds
    proof_attempt = 0
    while proof_attempt < 2 and time.monotonic() < deadline:
        proof_attempt += 1
        substitutions: dict[str, Any] = {"RUN_ID": f"{run_id}-proof-{proof_attempt}"}
        started, _, _ = client.request(task["start"], substitutions)
        task_id = str(_pointer(started, str(task["id_pointer"])))
        if not task_id:
            raise SamplingError("task start returned an empty identity")
        substitutions["TASK_ID"] = task_id
        task_job_type = str(started.get("job_type") or "").strip()
        execution_future = None
        progress_intervals: list[float] = []
        last_progress_current: int | None = None
        last_progress_total = 0
        last_progress_updated_at = ""
        last_progress_time = 0.0
        cancellation_confirmed = False
        terminal_observed = False
        parallel_progress_observed = False
        try:
            if executor is not None and not task_job_type:
                raise SamplingError("task start omitted its job type")
            if executor is not None:
                execution_future = executor.submit(
                    client.request,
                    {
                        "service": "business",
                        "method": "POST",
                        "path": "/jobs/run-once?"
                        + urlencode({"max_jobs": "1", "job_ids": task_id}),
                    },
                    dict(substitutions),
                )
                owned_futures = getattr(executor, "_costflow_owned_futures", None)
                if owned_futures is None:
                    owned_futures = set()
                    executor._costflow_owned_futures = owned_futures
                owned_futures.add(execution_future)
            while not parallel_progress_observed:
                if execution_future is not None and execution_future.done():
                    execution_error = execution_future.exception()
                    if execution_error is not None:
                        raise SamplingError("task worker execution failed") from execution_error
                status, _, _ = client.request(task["status"], substitutions)
                status_value = str(_pointer(status, str(task["status_pointer"])))
                if status_value == "running":
                    progress_stage = str(status.get("progress_stage") or "").strip()
                    progress_current = int(status.get("progress_current"))
                    progress_total = int(status.get("progress_total"))
                    progress = float(_pointer(status, str(task["progress_pointer"])))
                    expected_progress = min(
                        1.0,
                        max(0.0, progress_current / progress_total),
                    )
                    if (
                        not progress_stage
                        or progress_current < 0
                        or progress_total < 1
                        or progress_current > progress_total
                        or abs(progress - expected_progress) > 1e-9
                    ):
                        raise SamplingError("task running progress payload is invalid")
                    progress_updated_at = str(status.get("progress_updated_at") or "").strip()
                    if not progress_updated_at:
                        raise SamplingError("task running progress timestamp is missing")
                    if progress_stage in {
                        "flow_leaf_projection",
                        "flow_leaf_projection_parallel",
                    }:
                        observed_at = time.perf_counter() * 1000.0
                        if last_progress_current is None:
                            last_progress_current = progress_current
                            last_progress_total = progress_total
                            last_progress_updated_at = progress_updated_at
                            last_progress_time = observed_at
                        elif progress_total != last_progress_total:
                            raise SamplingError("task running progress total changed")
                        elif progress_current < last_progress_current:
                            raise SamplingError("task running progress counter moved backwards")
                        elif progress_current > last_progress_current:
                            if progress_updated_at == last_progress_updated_at:
                                raise SamplingError(
                                    "task running progress counter changed without a new timestamp"
                                )
                            progress_intervals.append(observed_at - last_progress_time)
                            last_progress_current = progress_current
                            last_progress_updated_at = progress_updated_at
                            last_progress_time = observed_at
                            if progress_stage == "flow_leaf_projection_parallel":
                                parallel_progress_observed = True
                elif status_value in {"succeeded", "done", "cancelled"}:
                    terminal_observed = True
                    break
                elif status_value in {"failed", "dead"}:
                    raise SamplingError(f"task failed before progress proof: {status_value}")
                elif status_value not in {"queued", "leased"}:
                    raise SamplingError(f"task returned an unknown status: {status_value}")
                if not parallel_progress_observed and time.monotonic() >= deadline:
                    raise SamplingError("task did not publish a real running progress change")
                time.sleep(0.05)
            if terminal_observed:
                if time.monotonic() >= deadline:
                    raise SamplingError(
                        "fast terminal tasks did not provide independent progress/cancel proof"
                    )
                continue
            cancel_started = time.perf_counter()
            cancelled, _, _ = client.request(task["cancel"], substitutions)
            cancel_ms = (time.perf_counter() - cancel_started) * 1000.0
            cancellation_deadline = time.monotonic() + timeout_seconds
            cancelled_value = str(task["cancelled_value"])
            cancel_status = str(_pointer(cancelled, str(task["status_pointer"])))
            cancelled_confirmations = int(cancel_status == cancelled_value)
            if not cancelled_confirmations:
                if cancel_status not in {"leased", "running"} or not str(
                    cancelled.get("cancel_requested_at") or ""
                ):
                    raise SamplingError("task cancel response did not acknowledge cancellation")
            while cancelled_confirmations < 2:
                status, _, _ = client.request(task["status"], substitutions)
                status_value = str(_pointer(status, str(task["status_pointer"])))
                if status_value == cancelled_value:
                    cancelled_confirmations += 1
                elif status_value in {"leased", "running"} and not cancelled_confirmations:
                    pass
                else:
                    raise SamplingError(
                        f"task cancellation terminal state was not stable: {status_value}"
                    )
                if time.monotonic() >= cancellation_deadline:
                    raise SamplingError("task did not remain cancelled for two observations")
                time.sleep(0.05)
            cancellation_confirmed = True
            return progress_intervals, cancel_ms
        finally:
            primary_error = sys.exception()
            cleanup_failures = list(getattr(primary_error, "cleanup_failures", []))
            if not cancellation_confirmed and not terminal_observed:
                try:
                    client.request(task["cancel"], substitutions)
                except Exception as exc:
                    cleanup_failures.append(safe_exception_evidence("task_cleanup", exc))
            if execution_future is not None:
                try:
                    execution_result = execution_future.result(
                        timeout=max(0.01, float(timeout_seconds))
                    )
                    execution_payload = (
                        execution_result[0]
                        if isinstance(execution_result, tuple) and execution_result
                        else execution_result
                    )
                    execution_items = (
                        execution_payload.get("items")
                        if isinstance(execution_payload, Mapping)
                        else None
                    )
                    execution_item = (
                        execution_items[0]
                        if isinstance(execution_items, list)
                        and len(execution_items) == 1
                        and isinstance(execution_items[0], Mapping)
                        else None
                    )
                    execution_status = str(
                        execution_item.get("status") if execution_item is not None else ""
                    )
                    if (
                        not isinstance(execution_payload, Mapping)
                        or execution_payload.get("ok") is not True
                        or int(execution_payload.get("attempted") or 0) != 1
                        or int(execution_payload.get("failed") or 0) != 0
                        or execution_item is None
                        or str(execution_item.get("job_id") or "") != task_id
                        or str(execution_item.get("job_type") or "") != task_job_type
                        or execution_status not in {"succeeded", "done", "cancelled"}
                        or int(execution_payload.get("completed") or 0)
                        != int(execution_status in {"succeeded", "done"})
                    ):
                        raise SamplingError("task worker execution receipt is invalid")
                except Exception as exc:
                    execution_future.cancel()
                    cleanup_failures.append(
                        safe_exception_evidence("task_worker_fan_in", exc)
                    )
            if cleanup_failures:
                if primary_error is not None:
                    primary_error.cleanup_failures = cleanup_failures
                else:
                    cleanup_error = SamplingError("staging task cleanup/fan-in failed")
                    cleanup_error.cleanup_failures = cleanup_failures
                    raise cleanup_error
    raise SamplingError("task did not provide independent progress/cancel proof")


def _r1_runtime_row_count(payload: Any) -> int:
    if isinstance(payload, list):
        if all(isinstance(row, dict) for row in payload):
            return len(payload)
        return 0
    if not isinstance(payload, dict):
        return 0
    for key in ("rows", "detail_rows", "items"):
        value = payload.get(key)
        if isinstance(value, list) and all(isinstance(row, dict) for row in value):
            return len(value)
    return max((_r1_runtime_row_count(value) for value in payload.values()), default=0)


def _r1_second_client_readback(
    client: _LiveHttp,
    *,
    view_key: str,
    scope_key: str,
) -> dict[str, Any]:
    envelope, _elapsed_ms, _meta = client.request(
        {
            "service": "business",
            "method": "GET",
            "path": "/runtime/snapshots",
            "params": {
                "view_key": view_key,
                "scope_key": scope_key,
                "limit": 1000,
            },
        },
        {},
    )
    if (
        envelope.get("view_key") != view_key
        or not str(envelope.get("revision") or "")
        or _HEX64.fullmatch(str(envelope.get("content_hash") or "")) is None
    ):
        raise SamplingError("second real client runtime snapshot binding is incomplete")
    return {
        "row_count": _r1_runtime_row_count(envelope.get("payload")),
        "revision": str(envelope["revision"]),
        "canonical_hash": str(envelope["content_hash"]),
    }


def _r1_prelogin_job_inventory(
    primary: _LiveHttp,
    authenticated_readback: _LiveHttp,
) -> list[dict[str, Any]]:
    if str(primary.session.token or "").strip():
        raise SamplingError("R1 primary client must still be fresh before login")
    if not str(authenticated_readback.session.token or "").strip():
        raise SamplingError("R1 readback client must authenticate before pre-login inventory")
    return authenticated_readback.jobs()


def _run_r1_navigation_matrix(
    *,
    app,
    primary_clients: Mapping[tuple[str, int], _LiveHttp],
    readback_clients: Mapping[str, _LiveHttp],
    credentials: Mapping[tuple[str, int], _LoginCredentials],
    readback_credentials: Mapping[str, _LoginCredentials],
    timeout_seconds: float,
    full_job_types: set[str],
    stages: _StageEvidence,
    readiness_canary: bool,
    execution_state: argparse.Namespace,
) -> dict[str, Any]:
    """Run the exact R1 matrix through real MainWindow view buttons."""
    from PyQt6.QtCore import QTimer

    from costflow.services.ui_responsiveness import UiEventLoopGapProbe

    session_indexes = (1,) if readiness_canary else (1, 2, 3)
    view_keys = ("cost_summary",) if readiness_canary else R1_CANONICAL_VIEW_KEYS
    expected_primary = {(profile, index) for profile in R1_PROFILES for index in session_indexes}
    if set(primary_clients) != expected_primary or set(credentials) != expected_primary:
        raise SamplingError("R1 primary client/session matrix is incomplete")
    if set(readback_clients) != set(R1_PROFILES) or set(readback_credentials) != set(R1_PROFILES):
        raise SamplingError("R1 second-client profile matrix is incomplete")

    probe = UiEventLoopGapProbe(p95_limit_ms=50.0, maximum_limit_ms=500.0)
    timer = QTimer()
    timer.setInterval(5)
    gap_sampler = _InteractiveGapSampler(timer=timer, probe=probe)
    timer.timeout.connect(gap_sampler.record)
    executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="r1-product-qualification")
    executor._costflow_owned_futures = set()
    operations: list[dict[str, Any]] = []
    consistency: list[dict[str, Any]] = []
    lifecycle = {name: [] for name in ("startup", "login", "main_interactive")}
    desktops: list[_DesktopHarness] = []
    desktop: _DesktopHarness | None = None
    try:
        for profile in R1_PROFILES:
            readback = readback_clients[profile]
            _measure_nonblocking(
                executor,
                app,
                lambda c=readback, login=readback_credentials[profile]: (
                    c.authenticate_and_register(login)
                ),
            )
            for session_index in session_indexes:
                key = (profile, session_index)
                primary = primary_clients[key]
                gap_sampler.pause()
                startup_before, _, _ = _measure_nonblocking(
                    executor,
                    app,
                    lambda p=primary, r=readback: _r1_prelogin_job_inventory(p, r),
                )
                stages.mark(f"{profile}_{session_index}_desktop_construct_start")
                desktop = _DesktopHarness(
                    app=app,
                    client=primary,
                    timeout_seconds=timeout_seconds,
                )
                desktops.append(desktop)
                stages.mark(f"{profile}_{session_index}_desktop_construct_end")
                startup_no_recompute = _assert_no_full_recompute(
                    event_name="startup",
                    before=startup_before,
                    after=_measure_nonblocking(
                        executor,
                        app,
                        lambda p=primary, r=readback: _r1_prelogin_job_inventory(p, r),
                    )[0],
                    full_job_types=full_job_types,
                )
                lifecycle["startup"].append(
                    {
                        "profile": profile,
                        "session_index": session_index,
                        "duration_ms": desktop.startup_ms,
                        **startup_no_recompute,
                    }
                )
                gap_sampler.record_duration(
                    sample_class="startup",
                    stage=f"{profile}_{session_index}_desktop_construct",
                    duration_ms=desktop.startup_ms,
                )
                login_before, _, _ = _measure_nonblocking(
                    executor,
                    app,
                    lambda p=primary, r=readback: _r1_prelogin_job_inventory(p, r),
                )
                (_heartbeat, _pending_ms, login_ms) = _measure_nonblocking(
                    executor,
                    app,
                    lambda c=primary, login=credentials[key]: c.authenticate_and_register(login),
                )
                login_no_recompute = _assert_no_full_recompute(
                    event_name="login",
                    before=login_before,
                    after=_measure_nonblocking(executor, app, primary.jobs)[0],
                    full_job_types=full_job_types,
                )
                lifecycle["login"].append(
                    {
                        "profile": profile,
                        "session_index": session_index,
                        "duration_ms": login_ms,
                        **login_no_recompute,
                    }
                )
                gap_sampler.record_duration(
                    sample_class="login",
                    stage=f"{profile}_{session_index}_authenticate_and_register",
                    duration_ms=login_ms,
                )
                interactive_before, _, _ = _measure_nonblocking(executor, app, primary.jobs)
                interactive_ms = desktop.configure()
                interactive_no_recompute = _assert_no_full_recompute(
                    event_name="main_interactive",
                    before=interactive_before,
                    after=_measure_nonblocking(executor, app, primary.jobs)[0],
                    full_job_types=full_job_types,
                )
                lifecycle["main_interactive"].append(
                    {
                        "profile": profile,
                        "session_index": session_index,
                        "duration_ms": interactive_ms,
                        **interactive_no_recompute,
                    }
                )
                gap_sampler.record_duration(
                    sample_class="main_interactive",
                    stage=f"{profile}_{session_index}_desktop_configure",
                    duration_ms=interactive_ms,
                )
                for view_key in view_keys:
                    if not readiness_canary and not bool(execution_state.formal_R1_started):
                        stages.mark(
                            "formal_r1_started",
                            formal_R1_started=True,
                            formal_primary_operation_target=168,
                        )
                        execution_state.formal_R1_started = True
                    before_jobs, _, _ = _measure_nonblocking(executor, app, primary.jobs)
                    cold_gap_start = len(gap_sampler.sample_values("cold_async_publication"))
                    direct_ms, cold_ms = desktop.load_view(
                        view_key,
                        gap_sampler=gap_sampler,
                        direct_stage=(f"{profile}_{session_index}_{view_key}_cold_button_feedback"),
                        publication_stage=(
                            f"{profile}_{session_index}_{view_key}_cold_publication"
                        ),
                    )
                    cold_samples = gap_sampler.sample_values("cold_async_publication")[
                        cold_gap_start:
                    ]
                    after_jobs, _, _ = _measure_nonblocking(executor, app, primary.jobs)
                    no_recompute = _assert_no_full_recompute(
                        event_name="cold_view_button_navigation",
                        before=before_jobs,
                        after=after_jobs,
                        full_job_types=full_job_types,
                    )
                    operations.append(
                        {
                            "profile": profile,
                            "session_index": session_index,
                            "view_key": view_key,
                            "temperature": "cold",
                            "ui_entry": {
                                "kind": "QTest.mouseClick_home_view_button",
                                "button_key": view_key,
                            },
                            "event_name": "cold_view_button_navigation",
                            "direct_user_operation_ms": direct_ms,
                            "end_to_end_ms": cold_ms,
                            "cold_async_publication_samples_ms": cold_samples,
                            "full_recompute_jobs_created": no_recompute[
                                "full_recompute_jobs_created"
                            ],
                            "full_recompute_jobs_transitioned": no_recompute[
                                "full_recompute_jobs_transitioned"
                            ],
                            "hidden_fallback": False,
                            "sqlite_authority": False,
                            "silent_stale_row_noop": False,
                        }
                    )

                    hot_jobs_before, _, _ = _measure_nonblocking(executor, app, primary.jobs)
                    hot_direct_ms, hot_ms = desktop.load_view(
                        view_key,
                        gap_sampler=gap_sampler,
                        direct_stage=(f"{profile}_{session_index}_{view_key}_hot_button_feedback"),
                        publication_stage=None,
                    )
                    hot_jobs_after, _, _ = _measure_nonblocking(executor, app, primary.jobs)
                    hot_no_recompute = _assert_no_full_recompute(
                        event_name="hot_view_button_navigation",
                        before=hot_jobs_before,
                        after=hot_jobs_after,
                        full_job_types=full_job_types,
                    )
                    operations.append(
                        {
                            "profile": profile,
                            "session_index": session_index,
                            "view_key": view_key,
                            "temperature": "hot",
                            "ui_entry": {
                                "kind": "QTest.mouseClick_home_view_button",
                                "button_key": view_key,
                            },
                            "event_name": "hot_view_button_navigation",
                            "direct_user_operation_ms": hot_direct_ms,
                            "end_to_end_ms": hot_ms,
                            "cold_async_publication_samples_ms": [],
                            "full_recompute_jobs_created": hot_no_recompute[
                                "full_recompute_jobs_created"
                            ],
                            "full_recompute_jobs_transitioned": hot_no_recompute[
                                "full_recompute_jobs_transitioned"
                            ],
                            "hidden_fallback": False,
                            "sqlite_authority": False,
                            "silent_stale_row_noop": False,
                        }
                    )
                    marker = desktop.capture_authoritative_publication(view_key)
                    ui = {
                        "row_count": int(marker["published_row_count"]),
                        "revision": str(marker["revision"]),
                        "canonical_hash": str(marker["content_hash"]),
                    }
                    second, _, _ = _measure_nonblocking(
                        executor,
                        app,
                        lambda c=readback, view=view_key, scope=primary.session.project_id: (
                            _r1_second_client_readback(
                                c,
                                view_key=view,
                                scope_key=scope,
                            )
                        ),
                    )
                    consistency.append(
                        {
                            "profile": profile,
                            "session_index": session_index,
                            "view_key": view_key,
                            "ui": ui,
                            "second_client": second,
                            "agreement": ui == second,
                        }
                    )
                gap_sampler.pause()
                desktop.close()
                desktop = None
        authenticated_tokens = [
            client.session.token for client in (*primary_clients.values(), *readback_clients.values())
        ]
        if any(not str(token or "").strip() for token in authenticated_tokens) or len(
            {_digest_text(token) for token in authenticated_tokens}
        ) != len(authenticated_tokens):
            raise SamplingError("R1 fresh client login tokens are missing or reused")
    finally:
        primary_error = sys.exception()
        gap_sampler.pause()
        _teardown_live_measure(
            stages=stages,
            timer=timer,
            desktop=desktop,
            desktops=desktops,
            app=app,
            executor=executor,
            clients={
                **dict(primary_clients),
                **{(profile, 0): client for profile, client in readback_clients.items()},
            },
            timeout_seconds=timeout_seconds,
            primary_error=primary_error,
        )

    metric_samples = {
        profile: {name: [] for name in R1_PROFILE_METRIC_NAMES} for profile in R1_PROFILES
    }
    for operation in operations:
        profile = operation["profile"]
        metric_samples[profile]["direct_user_operation"].append(
            operation["direct_user_operation_ms"]
        )
        if operation["temperature"] == "cold":
            metric_samples[profile]["cold_async_publication"].extend(
                operation["cold_async_publication_samples_ms"]
            )
            metric_samples[profile]["cold_end_to_end"].append(operation["end_to_end_ms"])
        else:
            metric_samples[profile]["hot_end_to_end"].append(operation["end_to_end_ms"])
    profile_metrics: dict[str, Any] = {}
    for profile in R1_PROFILES:
        summaries = {
            name: _summarize(metric_samples[profile][name]) for name in R1_PROFILE_METRIC_NAMES
        }
        within_budget = not any(
            _r1_summary_failures(
                f"R1 {profile} {name}", summaries[name], metric_samples[profile][name]
            )
            for name in R1_PROFILE_METRIC_NAMES
        )
        profile_metrics[profile] = {**summaries, "within_budget": within_budget}
    overall_metrics = {
        name: _summarize(
            [value for profile in R1_PROFILES for value in metric_samples[profile][name]]
        )
        for name in R1_PROFILE_METRIC_NAMES
    }
    overall_metrics["within_budget"] = not any(
        _r1_summary_failures(
            f"R1 overall {name}",
            overall_metrics[name],
            [value for profile in R1_PROFILES for value in metric_samples[profile][name]],
        )
        for name in R1_PROFILE_METRIC_NAMES
    )
    classification_counts = (
        {
            "primary_operations": 4,
            "direct_user_operation": 4,
            "cold_async_publication": 2,
            "cold_end_to_end": 2,
            "hot_end_to_end": 2,
            "startup": 2,
            "login": 2,
            "main_interactive": 2,
            "second_client_consistency": 2,
        }
        if readiness_canary
        else dict(R1_CLASSIFICATION_COUNTS)
    )
    return {
        "primary_operations": operations,
        "second_client_consistency": consistency,
        "profile_metrics": profile_metrics,
        "overall_metrics": overall_metrics,
        "classification_counts": classification_counts,
        "lifecycle_samples": lifecycle,
    }


def _r1_product_failures(matrix: Mapping[str, Any]) -> list[str]:
    failures: list[str] = []
    profile_metrics = matrix.get("profile_metrics")
    profile_metrics = profile_metrics if isinstance(profile_metrics, dict) else {}
    for profile in R1_PROFILES:
        row = profile_metrics.get(profile)
        row = row if isinstance(row, dict) else {}
        if row.get("within_budget") is not True:
            failures.append(f"{profile} profile exceeded an R1 product threshold")
    for row in matrix.get("second_client_consistency", []):
        if not isinstance(row, dict) or row.get("agreement") is not True:
            failures.append("second-client revision/hash/count consistency failed")
            break
    for row in matrix.get("primary_operations", []):
        if not isinstance(row, dict):
            failures.append("R1 primary operation evidence is invalid")
            break
        if (
            row.get("full_recompute_jobs_created") != 0
            or row.get("full_recompute_jobs_transitioned") != 0
            or row.get("hidden_fallback") is not False
            or row.get("sqlite_authority") is not False
            or row.get("silent_stale_row_noop") is not False
        ):
            failures.append("R1 product authority/no-recompute invariant failed")
            break
    for name in ("startup", "login", "main_interactive"):
        if any(
            row.get("full_recompute_jobs_created") != 0
            or row.get("full_recompute_jobs_transitioned") != 0
            for row in matrix.get("lifecycle_samples", {}).get(name, [])
            if isinstance(row, dict)
        ):
            failures.append("R1 lifecycle created or advanced a full recompute")
            break
    return failures


def _live_measure_r1(args: argparse.Namespace) -> dict[str, Any]:
    """Produce one exact R1 receipt from real PostgreSQL, services, and Qt UI."""
    readiness_canary = bool(getattr(args, "r1_readiness_canary", False))
    stage_path = getattr(args, "stage_evidence", None)
    if stage_path is None:
        stage_path = args.output.with_name(f"{args.output.stem}.stages.jsonl")
    stages = _StageEvidence(Path(stage_path))
    stages.mark(
        "r1_readiness_canary_preflight" if readiness_canary else "r1_formal_preflight",
        formal_R1_started=False,
    )
    verified = _load_r1_control(args)
    control = verified["control"]
    scenario = _load_scenario(args.scenario)
    postgresql = _r1_postgresql_evidence(control)
    primary_sessions, readback_sessions, credentials, readback_credentials = (
        _load_r1_session_matrix(readiness_canary=readiness_canary)
    )

    endpoint_matrix: dict[str, tuple[str, str]] = {}
    proxies: dict[str, str | None] = {}
    transport_kinds: dict[str, str] = {}
    transport_identities: dict[str, str] = {}
    for profile in R1_PROFILES:
        profile_key = _r1_env_profile(profile)
        business_url = str(
            os.environ.get(f"COSTFLOW_R1_{profile_key}_BUSINESS_API_URL") or ""
        ).strip()
        admin_url = str(os.environ.get(f"COSTFLOW_R1_{profile_key}_ADMIN_API_URL") or "").strip()
        transport_kind = str(
            os.environ.get(f"COSTFLOW_R1_{profile_key}_TRANSPORT_KIND") or ""
        ).strip()
        proxy = str(os.environ.get(f"COSTFLOW_R1_{profile_key}_HTTPS_PROXY") or "").strip()
        if transport_kind not in {"https_connect_proxy", "external_network_shaper"}:
            raise SamplingError(f"R1 {profile} transport environment is incomplete")
        if transport_kind == "https_connect_proxy":
            if not proxy:
                raise SamplingError(f"R1 {profile} HTTPS CONNECT proxy is missing")
            transport_identity = _digest_text(proxy)
        else:
            if proxy:
                raise SamplingError(f"R1 {profile} external shaper must not inject a proxy")
            transport_identity = str(
                os.environ.get(f"COSTFLOW_R1_{profile_key}_TRANSPORT_IDENTITY_SHA256") or ""
            ).strip().lower()
            if _HEX64.fullmatch(transport_identity) is None:
                raise SamplingError(f"R1 {profile} external shaper route identity is missing")
        if not business_url or not admin_url:
            raise SamplingError(f"R1 {profile} endpoint environment is incomplete")
        _r1_endpoint_ports((business_url, admin_url))
        endpoint_matrix[profile] = (business_url, admin_url)
        proxies[profile] = proxy or None
        transport_kinds[profile] = transport_kind
        transport_identities[profile] = transport_identity

    network_paths = {
        "normal": args.normal_network_evidence,
        "3Mbps": args.weak_network_evidence,
    }
    networks = {
        profile: _load_network_evidence(
            Path(network_paths[profile]),
            profile,
            proxy_identity_sha256=(
                transport_identities[profile]
                if transport_kinds[profile] == "https_connect_proxy"
                else None
            ),
            transport_kind=transport_kinds[profile],
            transport_identity_sha256=transport_identities[profile],
            business_endpoint_sha256=_digest_text(endpoint_matrix[profile][0].rstrip("/")),
            admin_endpoint_sha256=_digest_text(endpoint_matrix[profile][1].rstrip("/")),
        )
        for profile in R1_PROFILES
    }

    primary_clients = {
        key: _LiveHttp(
            business_url=endpoint_matrix[key[0]][0],
            admin_url=endpoint_matrix[key[0]][1],
            session=session,
            proxy=proxies[key[0]],
            transport_kind=transport_kinds[key[0]],
            timeout_seconds=args.timeout_seconds,
        )
        for key, session in primary_sessions.items()
    }
    readback_clients = {
        profile: _LiveHttp(
            business_url=endpoint_matrix[profile][0],
            admin_url=endpoint_matrix[profile][1],
            session=session,
            proxy=proxies[profile],
            transport_kind=transport_kinds[profile],
            timeout_seconds=args.timeout_seconds,
        )
        for profile, session in readback_sessions.items()
    }

    all_urls = [url for urls in endpoint_matrix.values() for url in urls]
    endpoint_sha256 = _digest_text("\n".join(all_urls))
    endpoint_ports = _r1_endpoint_ports(all_urls)
    process_control = control.get("processes")
    process_control = process_control if isinstance(process_control, dict) else {}
    if set(process_control) != {"business_api", "worker_sse"}:
        raise SamplingError("R1 task-owned API/worker process control is incomplete")
    processes: dict[str, dict[str, Any]] = {}
    process_create_times: dict[str, float] = {}
    for name in ("business_api", "worker_sse"):
        row = process_control[name]
        row = row if isinstance(row, dict) else {}
        processes[name], process_create_times[name] = _r1_process_start_evidence(
            row,
            endpoint_sha256=endpoint_sha256,
            ports=endpoint_ports,
        )

    current_image = Path(sys.executable).resolve()
    current_started = time.time()
    try:
        import psutil

        current_started = float(psutil.Process(os.getpid()).create_time())
        current_command = _digest_text("\0".join(psutil.Process(os.getpid()).cmdline()))
    except Exception:
        current_command = _digest_text("\0".join(sys.argv))
    processes["qt_client"] = {
        "pid": os.getpid(),
        "task_owned": True,
        "command_sha256": current_command,
        "image_path": str(current_image),
        "image_sha256": _sha256(current_image),
        "endpoint_sha256": endpoint_sha256,
        "ports": endpoint_ports,
        "start_utc": datetime.fromtimestamp(current_started, tz=UTC)
        .isoformat()
        .replace("+00:00", "Z"),
        "ready": True,
    }

    app = _qt_context()
    matrix: dict[str, Any] | None = None
    primary_error: BaseException | None = None
    try:
        stages.mark("r1_matrix_start")
        matrix = _run_r1_navigation_matrix(
            app=app,
            primary_clients=primary_clients,
            readback_clients=readback_clients,
            credentials=credentials,
            readback_credentials=readback_credentials,
            timeout_seconds=args.timeout_seconds,
            full_job_types={str(value) for value in scenario["full_recompute_job_types"]},
            stages=stages,
            readiness_canary=readiness_canary,
            execution_state=args,
        )
        stages.mark("r1_matrix_end")
    except BaseException as exc:
        primary_error = exc
        raise
    finally:
        cleanup_failures: list[dict[str, Any]] = []
        for name in ("worker_sse", "business_api"):
            try:
                processes[name] = _r1_finish_process_evidence(
                    processes[name],
                    process_control[name],
                    create_time=process_create_times[name],
                    terminate=True,
                )
            except Exception as exc:
                cleanup_failures.append(safe_exception_evidence(f"r1_{name}_cleanup", exc))
        stage_descriptor = _r1_file_descriptor(Path(stage_path), allow_empty=True)
        processes["qt_client"].update(
            {
                "stdout": dict(stage_descriptor),
                "stderr": dict(stage_descriptor),
                "end_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                "teardown_complete": True,
                "residual_processes": 0,
            }
        )
        if cleanup_failures:
            if primary_error is not None:
                primary_error.cleanup_failures = cleanup_failures
            else:
                error = SamplingError("R1 task-owned service cleanup failed")
                error.cleanup_failures = cleanup_failures
                raise error

    if matrix is None:
        raise SamplingError("R1 matrix returned no evidence")
    product_failures = [] if readiness_canary else _r1_product_failures(matrix)
    residual_threads = sum(
        1
        for thread in threading.enumerate()
        if thread.is_alive()
        and thread.name.startswith(("r1-product-qualification", "staging-perf"))
    )
    visible_dialogs = sum(
        1
        for widget in app.topLevelWidgets()
        if widget.isVisible() and widget.metaObject().className().endswith("Dialog")
    )
    primary_target = 4 if readiness_canary else 168
    consistency_target = 2 if readiness_canary else 84
    lifecycle_target = 2 if readiness_canary else 6
    missing_samples = (
        abs(len(matrix.get("primary_operations", [])) - primary_target)
        + abs(len(matrix.get("second_client_consistency", [])) - consistency_target)
        + sum(
            abs(len(matrix.get("lifecycle_samples", {}).get(name, [])) - lifecycle_target)
            for name in ("startup", "login", "main_interactive")
        )
    )
    residual_processes = sum(int(row["residual_processes"]) for row in processes.values())
    receipt = {
        "schema": (
            "costflow.r1.readiness_canary.v1"
            if readiness_canary
            else "costflow.r1.product_qualification.v1"
        ),
        "ready": True,
        "verdict": (
            "R1_READINESS_CANARY_GREEN"
            if readiness_canary
            else ("PRODUCT_RED" if product_failures else "R1_PRODUCT_QUALIFICATION_GREEN")
        ),
        "product_verdict": None if readiness_canary else (
            "PRODUCT_RED" if product_failures else "R1_PRODUCT_QUALIFICATION_GREEN"
        ),
        "formal_R1_started": bool(args.formal_R1_started),
        "formal_primary_operation_target": 168 if args.formal_R1_started else None,
        "binding": verified["binding"],
        "authority_inputs": verified["authority_inputs"],
        **(
            {"qualification_admission": verified["qualification_admission"]}
            if verified.get("qualification_admission") is not None
            else {}
        ),
        "postgresql": postgresql,
        "processes": processes,
        "profiles": list(R1_PROFILES),
        "network_profiles": networks,
        "sessions": [
            {
                "profile": profile,
                "session_index": index,
                **session.public_identity(),
                "fresh_session": True,
                "pre_login_token_available": False,
                "login_completed": bool(session.token),
                "token_hash": _digest_text(session.token),
            }
            for (profile, index), session in primary_sessions.items()
        ],
        "readback_clients": [
            {
                "profile": profile,
                **session.public_identity(),
                "fresh_session": True,
                "pre_login_token_available": False,
                "login_completed": bool(session.token),
                "token_hash": _digest_text(session.token),
            }
            for profile, session in readback_sessions.items()
        ],
        **matrix,
        "integrity": {
            "skips": 0,
            "deadlines": 0,
            "discarded_samples": 0,
            "missing_samples": missing_samples,
            "residual_threads": residual_threads,
            "residual_processes": residual_processes,
            "visible_dialogs": visible_dialogs,
            "cleanup_complete": all(row["teardown_complete"] is True for row in processes.values())
            and missing_samples == 0
            and residual_threads == 0
            and residual_processes == 0
            and visible_dialogs == 0,
        },
        "product_failures": product_failures,
    }
    if readiness_canary:
        validation_failures = validate_r1_readiness_canary_evidence(receipt)
        if validation_failures:
            raise SamplingError(
                "R1 readiness canary receipt failed closed: " + "; ".join(validation_failures)
            )
        return receipt
    qualification_probe = {
        **receipt,
        "verdict": "R1_PRODUCT_QUALIFICATION_GREEN",
    }
    validation_failures = validate_r1_product_qualification_evidence(qualification_probe)
    product_validation_failures = [
        failure
        for failure in validation_failures
        if (
            re.match(r"R1 (?:normal|3Mbps|overall) ", failure)
            or failure
            in {
                "R1 operation violated authority/no-recompute invariants",
                "R1 second-client row_count/revision/canonical_hash mismatch",
                "R1 lifecycle includes a full recompute",
            }
        )
    ]
    tool_failures = [
        failure for failure in validation_failures if failure not in product_validation_failures
    ]
    if tool_failures:
        raise SamplingError("R1 qualification receipt failed closed: " + "; ".join(tool_failures))
    if bool(product_failures) != bool(product_validation_failures):
        raise SamplingError("R1 product verdict classification drifted")
    return receipt


def _machine_payload(
    *,
    binding: dict[str, str],
    business_evidence: dict[str, Any],
    sessions: list[dict[str, str]],
    networks: dict[str, Any],
    scenario_sha256: str,
    observations: dict[str, Any],
    metrics: dict[str, Any],
    ui_gap: dict[str, Any],
    tool_identity: dict[str, Any],
    qualification_admission: dict[str, Any] | None = None,
) -> dict[str, Any]:
    missing_metrics = sorted(set(REQUIRED_METRIC_NAMES) - set(metrics))
    missing_events = sorted(set(ZERO_RECOMPUTE_EVENTS) - set(observations))
    if missing_metrics or missing_events:
        raise SamplingError(
            f"machine evidence incomplete: metrics={missing_metrics}, events={missing_events}"
        )
    if any(
        observations[name].get("full_recompute_jobs_created") != 0
        or observations[name].get("full_recompute_jobs_transitioned") != 0
        for name in ZERO_RECOMPUTE_EVENTS
    ):
        raise SamplingError("machine evidence includes a forbidden full recompute")
    event_loop_failures = validate_event_loop_contract(ui_gap)
    if event_loop_failures:
        raise SamplingError(
            "machine event-loop evidence is invalid: " + "; ".join(event_loop_failures)
        )
    payload = {
        "schema_version": "costflow.staging_client_performance.v1",
        "ready": True,
        "claim_scope": "live_staging_client_runtime",
        "binding": dict(binding),
        "business_evidence": dict(business_evidence),
        "sessions": sessions,
        "network_profiles": networks,
        "scenario_sha256": scenario_sha256,
        "observations": observations,
        "metrics": metrics,
        "ui_event_loop_gap": ui_gap,
        "tool_identity": tool_identity,
    }
    if qualification_admission is not None:
        payload["qualification_admission"] = dict(qualification_admission)
    if _contains_sensitive_key(payload):
        raise SamplingError("machine evidence unexpectedly contains a sensitive field")
    return payload


def _live_measure(args: argparse.Namespace) -> dict[str, Any]:
    stage_path = getattr(args, "stage_evidence", None)
    if stage_path is None:
        stage_path = args.output.with_name(f"{args.output.stem}.stages.jsonl")
    stages = _StageEvidence(Path(stage_path))
    business = _verify_binding(args)
    binding = dict(business["binding"])
    business_evidence = dict(business["business_evidence"])
    qualification_admission = business.get("qualification_admission")
    scenario = _load_scenario(args.scenario, expected_source=binding)
    session_a, session_b = _load_sessions()
    login_a = _load_login_credentials("A")
    normal_urls = (
        str(os.environ.get("COSTFLOW_STAGING_PERF_BUSINESS_API_URL_NORMAL") or "").strip(),
        str(os.environ.get("COSTFLOW_STAGING_PERF_ADMIN_API_URL_NORMAL") or "").strip(),
    )
    weak_urls = (
        str(os.environ.get("COSTFLOW_STAGING_PERF_BUSINESS_API_URL_WEAK") or "").strip(),
        str(os.environ.get("COSTFLOW_STAGING_PERF_ADMIN_API_URL_WEAK") or "").strip(),
    )
    if not all((*normal_urls, *weak_urls)):
        raise SamplingError("normal and weak live endpoint environment values are required")
    proxies = {
        "normal": str(os.environ.get("COSTFLOW_STAGING_PERF_HTTPS_PROXY_NORMAL") or "").strip(),
        "weak": str(os.environ.get("COSTFLOW_STAGING_PERF_HTTPS_PROXY_WEAK") or "").strip(),
    }
    if not all(proxies.values()):
        raise SamplingError("normal and weak HTTPS CONNECT proxy environment values are required")
    networks = {
        profile: _load_network_evidence(
            evidence,
            profile,
            proxy_identity_sha256=_digest_text(proxies[profile]),
            business_endpoint_sha256=_digest_text(urls[0].rstrip("/")),
            admin_endpoint_sha256=_digest_text(urls[1].rstrip("/")),
        )
        for profile, urls, evidence in (
            ("normal", normal_urls, args.normal_network_evidence),
            ("weak", weak_urls, args.weak_network_evidence),
        )
    }
    clients = {
        (profile, session.label): _LiveHttp(
            business_url=urls[0],
            admin_url=urls[1],
            session=session,
            proxy=proxies[profile],
            timeout_seconds=args.timeout_seconds,
            require_fresh_login=False,
        )
        for profile, urls in (("normal", normal_urls), ("weak", weak_urls))
        for session in (session_a, session_b)
    }
    stages.mark("client_constructed")
    app = _qt_context()
    from PyQt6.QtCore import QTimer

    from costflow.services.ui_responsiveness import UiEventLoopGapProbe

    probe = UiEventLoopGapProbe(p95_limit_ms=50.0, maximum_limit_ms=500.0)
    timer = QTimer()
    timer.setInterval(5)
    gap_sampler = _InteractiveGapSampler(timer=timer, probe=probe)
    timer.timeout.connect(gap_sampler.record)
    executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="staging-perf")
    executor._costflow_owned_futures = set()
    observations: dict[str, Any] = {}
    samples: dict[str, list[float]] = {name: [] for name in REQUIRED_METRIC_NAMES}
    full_types = {str(item) for item in scenario["full_recompute_job_types"]}
    incremental_types = {str(item) for item in scenario["incremental_job_types"]}
    view = scenario["view"]
    query_spec = _request_spec_for_query(view)
    query_row_target = int(query_spec["params"]["limit"])
    first_page_row_target = query_row_target
    if str(view.get("view_key") or "") == "flow":
        from costflow.services.cloud_runtime import _FLOW_PAGE_LIMIT

        first_page_row_target = _FLOW_PAGE_LIMIT
    run_id = uuid.uuid4().hex
    desktop = None
    desktops: list[_DesktopHarness] = []
    try:
        normal_a = clients[("normal", "A")]
        normal_b = clients[("normal", "B")]
        weak_a = clients[("weak", "A")]
        weak_b = clients[("weak", "B")]

        for sample_index in range(args.samples):
            gap_sampler.pause()
            stages.mark("jobs_start")
            try:
                before_startup, _, _ = _measure_nonblocking(executor, app, normal_a.jobs)
            except Exception:
                stages.mark("jobs_error")
                raise
            stages.mark("jobs_end")
            if desktop is not None:
                stages.mark("desktop_recycle_close_start")
                desktop.close()
                stages.mark("desktop_recycle_close_end")
            stages.mark("desktop_construct_start")
            desktop = _DesktopHarness(
                app=app,
                client=normal_a,
                timeout_seconds=args.timeout_seconds,
            )
            desktops.append(desktop)
            stages.mark("desktop_construct_end")
            current_desktop = desktop
            samples["startup_ms"].append(desktop.startup_ms)
            gap_sampler.record_duration(
                sample_class="startup",
                stage="desktop_construct",
                duration_ms=desktop.startup_ms,
            )
            observations["startup"] = _assert_no_full_recompute(
                event_name="startup",
                before=before_startup,
                after=_measure_nonblocking(executor, app, normal_a.jobs)[0],
                full_job_types=full_types,
            )

            login_jobs_before, _, _ = _measure_nonblocking(executor, app, normal_a.jobs)
            stages.mark("auth_start")
            try:
                (_, _login_pending_ms, login_ms) = _measure_nonblocking(
                    executor,
                    app,
                    lambda: normal_a.authenticate_and_register(login_a),
                )
            finally:
                stages.mark("auth_end")
            observations["login"] = _assert_no_full_recompute(
                event_name="login",
                before=login_jobs_before,
                after=_measure_nonblocking(executor, app, normal_a.jobs)[0],
                full_job_types=full_types,
            )
            samples["login_session_ready_ms"].append(login_ms)
            gap_sampler.record_duration(
                sample_class="login",
                stage="authenticate_and_register",
                duration_ms=login_ms,
            )
            (weak_heartbeat, weak_heartbeat_ms), _, _ = _measure_nonblocking(
                executor, app, weak_a.heartbeat
            )
            del weak_heartbeat
            networks["weak"].setdefault("observed_heartbeat_ms", []).append(weak_heartbeat_ms)
            if weak_heartbeat_ms < networks["weak"]["rtt_ms"]:
                raise SamplingError("weak live endpoint bypassed the declared RTT shaping")
            if sample_index == 0:
                _measure_nonblocking(executor, app, normal_b.heartbeat)
                _measure_nonblocking(executor, app, weak_b.heartbeat)

            main_interactive_ms = desktop.configure()
            samples["main_interactive_ms"].append(main_interactive_ms)
            gap_sampler.record_duration(
                sample_class="main_interactive",
                stage="desktop_configure",
                duration_ms=main_interactive_ms,
            )

            navigation_jobs_before, _, _ = _measure_nonblocking(executor, app, normal_a.jobs)
            navigation_feedback_ms, cold_ms = desktop.load_view(
                str(view["view_key"]),
                gap_sampler=gap_sampler,
                direct_stage="initial_view_request_feedback",
                publication_stage="initial_view_publication",
            )
            samples["view_navigation_feedback_ms"].append(navigation_feedback_ms)
            published_row_count = desktop.published_row_count()
            flow_first_page_mismatch = (
                str(view.get("view_key") or "") == "flow"
                and published_row_count != first_page_row_target
            )
            other_view_row_shortfall = (
                str(view.get("view_key") or "") != "flow"
                and published_row_count < first_page_row_target
            )
            if flow_first_page_mismatch or other_view_row_shortfall:
                expected_operator = (
                    "=" if str(view.get("view_key") or "") == "flow" else ">="
                )
                raise SamplingError(
                    "real MainWindow cold view did not publish its authoritative row target: "
                    f"expected{expected_operator}{first_page_row_target};"
                    f"actual={published_row_count}"
                )
            observations["view_navigation"] = _assert_no_full_recompute(
                event_name="view_navigation",
                before=navigation_jobs_before,
                after=_measure_nonblocking(executor, app, normal_a.jobs)[0],
                full_job_types=full_types,
            )
            (query_payload, query_ms, _), _, _ = _measure_nonblocking(
                executor, app, lambda: normal_a.request(query_spec, {})
            )
            rows = _rows_from_payload(query_payload)
            if len(rows) < query_row_target:
                raise SamplingError(
                    "authoritative query returned fewer rows than requested: "
                    f"expected>={query_row_target};actual={len(rows)}"
                )
            samples["cold_view_500_ms"].append(cold_ms)
            samples["server_query_500_ms"].append(query_ms)

            hot_result, observations["hot_view"] = _observe_no_recompute(
                event_name="hot_view",
                client=normal_a,
                full_types=full_types,
                call=lambda d=current_desktop, key=str(view["view_key"]): d.load_view(
                    key,
                    gap_sampler=gap_sampler,
                    direct_stage="hot_view_request_feedback",
                    publication_stage=None,
                ),
                executor=executor,
                app=app,
                gap_sampler=gap_sampler,
                gap_stage="hot_view",
                record_gap_duration=False,
            )
            _, hot_ms = hot_result
            samples["hot_view_ms"].append(hot_ms)

            sort_key = str(view["sort_key"])
            sort_ms, observations["sort"] = _observe_no_recompute(
                event_name="sort",
                client=normal_a,
                full_types=full_types,
                call=lambda d=current_desktop, key=sort_key: d.apply_sort(key),
                executor=executor,
                app=app,
                gap_sampler=gap_sampler,
                gap_stage="sort",
            )
            samples["sort_ms"].append(float(sort_ms))
            filter_key = str(view["filter_key"])
            filter_ms, observations["filter"] = _observe_no_recompute(
                event_name="filter",
                client=normal_a,
                full_types=full_types,
                call=lambda d=current_desktop, key=filter_key: d.apply_filter(key),
                executor=executor,
                app=app,
                gap_sampler=gap_sampler,
                gap_stage="filter",
            )
            samples["filter_ms"].append(float(filter_ms))

            (manifest, _, _), _, _ = _measure_nonblocking(
                executor,
                app,
                lambda: normal_a.request(
                    {
                        "service": "business",
                        "method": "GET",
                        "path": "/runtime/snapshots/manifest",
                        "params": {
                            "view_key": view["view_key"],
                            "scope_key": view["scope_key"],
                            "limit": 500,
                        },
                    },
                    {},
                ),
            )
            before_unrelated, _, _ = _measure_nonblocking(executor, app, normal_a.jobs)
            unrelated_result = _run_unrelated_mutation(
                primary=normal_a,
                spec=scenario["mutations"]["unrelated"],
                restore_spec=scenario["mutations"]["unrelated_restore"],
                executor=executor,
                app=app,
                run_id=f"{run_id}-unrelated-{sample_index}",
                capture_publication=lambda d=current_desktop, key=str(view["view_key"]): (
                    d.capture_authoritative_publication(key)
                ),
                wait_for_publication=lambda d=current_desktop, key=str(view["view_key"]), **kwargs: (
                    d.wait_for_listener_publication(key, **kwargs)
                ),
            )
            observations["unrelated_edit"] = _assert_no_full_recompute(
                event_name="unrelated_edit",
                before=before_unrelated,
                after=_measure_nonblocking(executor, app, normal_a.jobs)[0],
                full_job_types=full_types,
            )
            samples["unrelated_edit_pending_ms"].append(unrelated_result["pending_ms"])

            current_desktop.load_view(
                "off_process_cost",
                gap_sampler=gap_sampler,
                direct_stage="normal_view_request_feedback",
                publication_stage="normal_view_publication",
            )
            normal_result = _run_profile_mutation(
                profile="normal",
                primary=normal_a,
                secondary=normal_b,
                desktop=current_desktop,
                view_key="off_process_cost",
                spec=scenario["mutations"]["incremental_normal"],
                restore_spec=scenario["mutations"]["incremental_normal_restore"],
                scope_key=str(view["scope_key"]),
                manifest_event_sequence=int(manifest.get("event_sequence") or 0),
                executor=executor,
                app=app,
                run_id=f"{run_id}-normal-{sample_index}",
                timeout_seconds=args.timeout_seconds,
                allowed_job_types=incremental_types,
                full_job_types=full_types,
                expected_project_id=str(view["scope_key"]),
                gap_sampler=gap_sampler,
            )
            samples["cell_pending_ms"].append(normal_result["pending_ms"])
            samples["cell_confirm_ms"].append(normal_result["confirm_ms"])
            samples["current_client_repaint_ms"].append(normal_result["repaint_ms"])
            samples["second_client_sse_normal_ms"].append(normal_result["second_client_sse_ms"])
            samples["incremental_projection_ms"].append(normal_result["incremental_projection_ms"])

            gap_sampler.pause()
            current_desktop.close()
            desktop = _DesktopHarness(
                app=app,
                client=weak_a,
                timeout_seconds=args.timeout_seconds,
            )
            desktops.append(desktop)
            current_desktop = desktop
            gap_sampler.record_duration(
                sample_class="startup",
                stage="weak_desktop_construct",
                duration_ms=current_desktop.startup_ms,
            )
            weak_interactive_ms = current_desktop.configure()
            gap_sampler.record_duration(
                sample_class="main_interactive",
                stage="weak_desktop_configure",
                duration_ms=weak_interactive_ms,
            )
            current_desktop.load_view(
                "off_process_cost",
                gap_sampler=gap_sampler,
                direct_stage="weak_view_request_feedback",
                publication_stage="weak_view_publication",
            )

            (weak_manifest, _, _), _, _ = _measure_nonblocking(
                executor,
                app,
                lambda: weak_a.request(
                    {
                        "service": "business",
                        "method": "GET",
                        "path": "/runtime/snapshots/manifest",
                        "params": {
                            "view_key": view["view_key"],
                            "scope_key": view["scope_key"],
                            "limit": 500,
                        },
                    },
                    {},
                ),
            )
            weak_result = _run_profile_mutation(
                profile="weak",
                primary=weak_a,
                secondary=weak_b,
                desktop=current_desktop,
                view_key="off_process_cost",
                spec=scenario["mutations"]["incremental_weak"],
                restore_spec=scenario["mutations"]["incremental_weak_restore"],
                scope_key=str(view["scope_key"]),
                manifest_event_sequence=int(weak_manifest.get("event_sequence") or 0),
                executor=executor,
                app=app,
                run_id=f"{run_id}-weak-{sample_index}",
                timeout_seconds=args.timeout_seconds,
                allowed_job_types=incremental_types,
                full_job_types=full_types,
                expected_project_id=str(view["scope_key"]),
                gap_sampler=gap_sampler,
            )
            samples["second_client_sse_weak_ms"].append(weak_result["second_client_sse_ms"])

            task_worker_executor = ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix="costflow-task-worker",
            )
            task_worker_executor._costflow_owned_futures = set()
            try:
                (progress_intervals, cancel_ms), _, _ = _measure_nonblocking(
                    executor,
                    app,
                    lambda index=sample_index, task_executor=task_worker_executor: _measure_task(
                        client=normal_a,
                        task=scenario["task"],
                        run_id=f"{run_id}-task-{index}",
                        timeout_seconds=args.timeout_seconds,
                        executor=task_executor,
                    ),
                )
            finally:
                task_primary_error = sys.exception()
                try:
                    _shutdown_executor(
                        task_worker_executor,
                        timeout_seconds=max(1.0, float(args.timeout_seconds)),
                    )
                except Exception as exc:
                    cleanup_failure = safe_exception_evidence(
                        "task_worker_executor_shutdown",
                        exc,
                    )
                    if task_primary_error is not None:
                        cleanup_failures = list(
                            getattr(task_primary_error, "cleanup_failures", [])
                        )
                        cleanup_failures.append(cleanup_failure)
                        task_primary_error.cleanup_failures = cleanup_failures
                    else:
                        cleanup_error = SamplingError(
                            "task worker executor shutdown failed"
                        )
                        cleanup_error.cleanup_failures = [cleanup_failure]
                        raise cleanup_error from exc
            samples["task_progress_interval_ms"].extend(progress_intervals)
            samples["task_cancel_ms"].append(cancel_ms)

            for profile_name, transfer_client in (
                ("normal", normal_a),
                ("weak", weak_a),
            ):
                (transfer_payload, transfer_ms, transfer_meta), _, _ = _measure_nonblocking(
                    executor,
                    app,
                    lambda c=transfer_client, profile=profile_name, index=sample_index: c.request(
                        scenario["large_transfer"],
                        {"RUN_ID": f"{run_id}-{profile}-{index}"},
                    ),
                )
                del transfer_payload
                transfer_bytes = int(transfer_meta["wire_bytes"])
                if transfer_bytes <= 0:
                    raise SamplingError("large gzip transfer returned no bytes")
                if "gzip" not in str(transfer_meta["content_encoding"]):
                    raise SamplingError("large transfer response was not gzip encoded")
                transfer_budget_ms = _large_transfer_budget_ms(transfer_meta, networks[profile_name], profile_name)
                if transfer_ms > transfer_budget_ms:
                    raise SamplingError(f"{profile_name} gzip transfer exceeded size-bound budget")
                networks[profile_name].setdefault("large_transfer_samples", []).append(
                    {
                        "gzip_bytes": transfer_bytes,
                        "elapsed_ms": transfer_ms,
                        "budget_ms": transfer_budget_ms,
                        **{key: transfer_meta[key] for key in
                           ("operation_id", "transfer_ms", "decode_ms", "request_to_result_ms",
                            "response_protocol", "response_compressed_bytes", "response_decoded_bytes", "complete_rows", "verified_end", "process_memory")
                           if key in transfer_meta},
                    }
                )
                if profile_name == "weak":
                    samples["large_gzip_transfer_ms"].append(transfer_ms)
    finally:
        primary_error = sys.exception()
        gap_sampler.pause()
        ui_gap = gap_sampler.evidence()
        args.ui_event_loop_gap_descriptor = ui_gap
        _teardown_live_measure(
            stages=stages,
            timer=timer,
            desktop=desktop,
            desktops=desktops,
            app=app,
            executor=executor,
            clients=clients,
            timeout_seconds=args.timeout_seconds,
            primary_error=primary_error,
        )

    if not ui_gap["within_budget"]:
        cold = ui_gap["classes"]["cold_async_publication"]
        direct = ui_gap["classes"]["direct_user_operation"]
        raise SamplingError(
            "Qt event-loop gap exceeded the staging hard gate: "
            f"cold_p95_ms={cold['p95_ms']}; "
            f"cold_p99_ms={cold['p99_ms']}; "
            f"cold_max_ms={cold['max_ms']}; "
            f"cold_max_sample_stage={cold['max_sample_stage']}; "
            f"direct_max_ms={direct['max_ms']}; "
            f"direct_max_sample_stage={direct['max_sample_stage']}"
        )
    metrics = {key: _summarize(value) for key, value in samples.items()}
    _assert_metric_budgets(metrics)
    script_path = Path(__file__).resolve()
    return _machine_payload(
        binding=binding,
        business_evidence=business_evidence,
        sessions=[session_a.public_identity(), session_b.public_identity()],
        networks=networks,
        scenario_sha256=_sha256(args.scenario),
        observations=observations,
        metrics=metrics,
        ui_gap=ui_gap,
        tool_identity={
            "script_sha256": _sha256(script_path),
            "python_executable_sha256": _sha256(Path(sys.executable)),
            "python_version": platform.python_version(),
            "platform": platform.platform(),
            "processor_count": os.cpu_count(),
        },
        qualification_admission=qualification_admission,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--business-scenario", required=True, type=Path)
    parser.add_argument("--business-gate", required=True, type=Path)
    parser.add_argument("--scenario", required=True, type=Path)
    parser.add_argument("--normal-network-evidence", required=True, type=Path)
    parser.add_argument("--weak-network-evidence", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--stage-evidence", type=Path)
    parser.add_argument("--qualification-admission", type=Path)
    parser.add_argument("--timeout-seconds", type=float, default=30.0)
    parser.add_argument("--samples", type=int, default=3, choices=range(1, 21))
    r1_mode = parser.add_mutually_exclusive_group()
    r1_mode.add_argument(
        "--r1-product-qualification",
        action="store_true",
        help="run the exact real-Qt R1 168-operation qualification matrix",
    )
    r1_mode.add_argument(
        "--r1-readiness-canary",
        action="store_true",
        help="run the non-formal real-Qt four-operation R1 readiness canary",
    )
    parser.add_argument("--r1-control-evidence", type=Path)
    parser.add_argument("--snapshot-dump", type=Path)
    parser.add_argument("--product-fixture", type=Path)
    parser.add_argument("--import-fixture-manifest", type=Path)
    parser.add_argument("--runtime-manifest", type=Path)
    parser.add_argument("--canonical-plan", type=Path)
    parser.add_argument("--checkpoint", type=Path)
    parser.add_argument("--p-manifest", type=Path)
    parser.add_argument("--t-manifest", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv[:1] == ["prepare-inputs"]:
        try:
            prepared = _prepare_inputs(_prepare_input_parser().parse_args(raw_argv[1:]))
            print(json.dumps(prepared, sort_keys=True))
            return 0
        except (OSError, SamplingError, ValueError) as exc:
            print(
                json.dumps(
                    {
                        "ready": False,
                        "execution_failure": safe_exception_evidence(
                            "qt_client_performance_prepare_inputs",
                            exc,
                        ),
                    },
                    sort_keys=True,
                )
            )
            return 1
    args = _parser().parse_args(raw_argv)
    args.formal_R1_started = False
    stage_evidence = args.stage_evidence or args.output.with_name(
        f"{args.output.stem}.stages.jsonl"
    )
    try:
        if args.output.exists():
            raise SamplingError(f"output already exists: {args.output}")
        if stage_evidence.exists():
            raise SamplingError(f"stage evidence already exists: {stage_evidence}")
        r1_mode = bool(
            getattr(args, "r1_product_qualification", False)
            or getattr(args, "r1_readiness_canary", False)
        )
        payload = _live_measure_r1(args) if r1_mode else _live_measure(args)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            newline="\n",
            dir=args.output.parent,
            delete=False,
        ) as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
            temporary = Path(stream.name)
        os.replace(temporary, args.output)
        print(
            json.dumps(
                {
                    "ready": True,
                    "output": str(args.output),
                    "stage_evidence": str(stage_evidence),
                    "sha256": _sha256(args.output),
                },
                sort_keys=True,
            )
        )
        return 0
    except Exception as exc:
        error = safe_exception_evidence("qt_client_performance", exc)
        stage_status = {
            "path": str(stage_evidence),
            "exists": stage_evidence.is_file(),
            **(
                {
                    "bytes": stage_evidence.stat().st_size,
                    "sha256": _sha256(stage_evidence),
                }
                if stage_evidence.is_file()
                else {}
            ),
        }
        failure = {
            "schema_version": "costflow.staging_client_performance.v1",
            "ready": False,
            "claim_scope": "live_staging_client_runtime",
            "execution_failure": {
                "stage": "qt_client_performance",
                "id": "qt_client",
                "exception": error,
                "stage_evidence": stage_status,
            },
        }
        if getattr(args, "r1_product_qualification", False):
            failure = {
                "schema": "costflow.r1.product_qualification.v1",
                "ready": False,
                "verdict": "CERTIFICATION_TOOL_BLOCKED",
                "product_verdict": None,
                "execution_failure": {
                    "stage": "r1_product_qualification",
                    "id": "r1_product_qualification",
                    "exception": error,
                    "stage_evidence": stage_status,
                },
            }
        elif getattr(args, "r1_readiness_canary", False):
            failure = {
                "schema": "costflow.r1.readiness_canary.v1",
                "ready": False,
                "verdict": "CERTIFICATION_TOOL_BLOCKED",
                "product_verdict": None,
                "formal_R1_started": bool(args.formal_R1_started),
                "execution_failure": {
                    "stage": "r1_readiness_canary",
                    "id": "r1_readiness_canary",
                    "exception": error,
                    "stage_evidence": stage_status,
                },
            }
        admission_descriptor = getattr(args, "qualification_admission_descriptor", None)
        if isinstance(admission_descriptor, dict):
            failure["qualification_admission"] = admission_descriptor
        gap_descriptor = getattr(args, "ui_event_loop_gap_descriptor", None)
        if isinstance(gap_descriptor, dict):
            failure["execution_failure"]["ui_event_loop_gap"] = gap_descriptor
        cleanup_failures = getattr(exc, "cleanup_failures", None)
        if isinstance(cleanup_failures, list):
            failure["execution_failure"]["cleanup_failures"] = cleanup_failures
        if not args.output.exists():
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                json.dumps(failure, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
        print(
            json.dumps(
                {
                    "ready": False,
                    "error_code": error["stable_error_code"],
                    "error_type": error["error_type"],
                    "sanitized_error_message": error["sanitized_error_message"],
                    "output": str(args.output),
                    "stage_evidence": str(stage_evidence),
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
