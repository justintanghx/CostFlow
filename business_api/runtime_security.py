"""Static, fail-closed runtime topology verifier; never reads secrets or hosts."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

APP_PORTS = {8000, 5432}
SAFE_RESTART = {"unless-stopped", "always", "on-failure"}
SECRET_MARKERS = ("password=", "secret=", "token=", "apikey=", "api_key=", "postgresql://")


@dataclass(frozen=True)
class Finding:
    code: str
    path: str
    fix: str


def load_compose(path: str | Path) -> dict[str, Any]:
    value = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    if not isinstance(value, dict):
        raise ValueError("compose root must be a mapping")
    return value


def verify_runtime(compose: dict[str, Any], runtime: dict[str, Any]) -> list[Finding]:
    findings: list[Finding] = []
    services = compose.get("services") if isinstance(compose.get("services"), dict) else {}
    for name, service in services.items():
        if not isinstance(service, dict):
            continue
        for path, target_port, published, loopback in _published_ports(service):
            if target_port == 8000 and published and not loopback:
                findings.append(Finding("public_8000", f"services.{name}.{path}", "remove host API port 8000; expose TLS gateway only"))
            if target_port == 5432 and published and not loopback:
                findings.append(Finding("public_postgres", f"services.{name}.{path}", "remove PostgreSQL host port 5432"))
        findings.extend(_resource_findings(name, service))
        findings.extend(_secret_findings(name, service))
    findings.extend(_tls_findings(runtime))
    findings.extend(_swap_findings(runtime))
    return findings


def _published_ports(service: dict[str, Any]):
    for index, port in enumerate(service.get("ports") or []):
        path = f"ports[{index}]"
        if isinstance(port, str):
            pieces = port.split("/")[0].split(":")
            try:
                if len(pieces) == 1:
                    yield path, int(pieces[0]), False, False
                else:
                    yield path, int(pieces[-1]), True, pieces[0] in {"127.0.0.1", "::1"}
            except ValueError:
                continue
        elif isinstance(port, dict):
            try:
                yield path, int(port.get("target")), bool(port.get("published")), str(port.get("host_ip", "0.0.0.0")) in {"127.0.0.1", "::1"}
            except (TypeError, ValueError):
                continue


def _tls_findings(runtime: dict[str, Any]) -> list[Finding]:
    approved = set(runtime.get("approved_sans") or [])
    observed = set(runtime.get("certificate_sans") or [])
    expected_pin = str(runtime.get("expected_pin") or "")
    observed_pin = str(runtime.get("observed_pin") or "")
    findings = []
    if not runtime.get("tls_only"):
        findings.append(Finding("tls_required", "runtime.tls_only", "route clients only through TLS"))
    if not approved or not observed or not approved.issubset(observed):
        findings.append(Finding("certificate_san", "runtime.certificate_sans", "provide approved SANs and observed certificate SANs"))
    if not expected_pin or not observed_pin or expected_pin != observed_pin:
        findings.append(Finding("certificate_pin", "runtime.observed_pin", "provide matching expected and observed TLS pin"))
    return findings


def _swap_findings(runtime: dict[str, Any]) -> list[Finding]:
    required = runtime.get("min_swap_mb")
    actual = runtime.get("host_swap_mb")
    if required is None or actual is None:
        return [Finding("host_swap_missing", "runtime.host_swap_mb", "run host swap preflight and provide measured swap MB")]
    if int(actual) < int(required):
        return [Finding("host_swap_low", "runtime.host_swap_mb", "provision measured swap to configured minimum")]
    return []


def _resource_findings(name: str, service: dict[str, Any]) -> list[Finding]:
    limits = (((service.get("deploy") or {}).get("resources") or {}).get("limits") or {})
    findings = []
    if _memory_mb(limits.get("memory")) <= 0:
        findings.append(Finding("limit_memory", f"services.{name}.deploy.resources.limits.memory", "set positive bounded memory"))
    if _positive(limits.get("cpus")) <= 0:
        findings.append(Finding("limit_cpus", f"services.{name}.deploy.resources.limits.cpus", "set positive bounded cpus"))
    if int(limits.get("pids") or 0) <= 0:
        findings.append(Finding("limit_pids", f"services.{name}.deploy.resources.limits.pids", "set positive pids limit"))
    if service.get("restart") not in SAFE_RESTART:
        findings.append(Finding("restart_policy", f"services.{name}.restart", "use approved restart policy"))
    health = service.get("healthcheck") or {}
    if not health.get("test") or not health.get("timeout") or not health.get("retries") or not health.get("start_period"):
        findings.append(Finding("healthcheck", f"services.{name}.healthcheck", "set command, timeout, retries, and start_period"))
    return findings


def _secret_findings(name: str, service: dict[str, Any]) -> list[Finding]:
    findings = []
    for field in ("environment", "labels", "command"):
        value = service.get(field)
        for index, text in enumerate(_texts(value)):
            if any(marker in text.casefold() for marker in SECRET_MARKERS):
                findings.append(Finding("compose_secret", f"services.{name}.{field}[{index}]", "move literal secret from compose structure to external secret store"))
    return findings


def _texts(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [str(key) + "=" + str(val) for key, val in value.items()]
    if isinstance(value, list):
        return [str(item) for item in value]
    return [str(value)] if value is not None else []


def _positive(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0


def _memory_mb(value: Any) -> float:
    match = re.fullmatch(r"([0-9.]+)\s*([mMgG]?)", str(value or ""))
    if not match:
        return 0
    return float(match.group(1)) * (1024 if match.group(2).casefold() == "g" else 1)
