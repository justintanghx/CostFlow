"""Static, fail-closed runtime topology verifier; never reads secrets or hosts."""

from __future__ import annotations

import math
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

APP_PORTS = {8000, 5432}
SAFE_RESTART = {"unless-stopped", "always", "on-failure"}
SECRET_MARKERS = ("password=", "secret=", "token=", "apikey=", "api_key=", "postgresql://")
SECRET_FLAGS = {"password", "secret", "token", "apikey", "api_key", "dsn"}
SECRET_FLAG_SUFFIXES = ("_password", "_secret", "_token")
VARIABLE_REFERENCE = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}")
MEMORY_VALUE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*([mMgG]?)")
DURATION_PART = re.compile(r"([0-9]+(?:\.[0-9]+)?)(ns|us|ms|s|m|h)", re.IGNORECASE)
HTTP_URL = re.compile(
    r"https?://(?:\[[0-9A-Fa-f:]+\]|[A-Za-z0-9_.-]+)(?::[0-9]+)?/[^\s'\";)]*",
    re.IGNORECASE,
)
PYTHON_HTTP_MARKERS = (
    "urllib.request",
    "urlopen(",
    "requests.get(",
    "requests.head(",
    "httpx.get(",
    "httpx.head(",
)
READINESS_PATH = re.compile(r"/(?:health|healthz|ready|readiness)(?:/|$|\?)", re.IGNORECASE)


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
            value = port.split("/", 1)[0]
            host_ip = ""
            if value.startswith("["):
                bracket = value.find("]")
                if bracket < 0 or not value[bracket + 1 :].startswith(":"):
                    continue
                host_ip = value[1:bracket]
                pieces = value[bracket + 2 :].split(":")
            else:
                pieces = value.split(":")
                if len(pieces) >= 3:
                    host_ip = pieces[0]
            try:
                yield path, int(pieces[-1]), True, host_ip in {"127.0.0.1", "::1"}
            except ValueError:
                continue
        elif isinstance(port, dict):
            try:
                yield path, int(port.get("target")), True, str(port.get("host_ip", "0.0.0.0")) in {"127.0.0.1", "::1"}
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
        return [
            Finding(
                "host_swap_missing",
                "runtime.host_swap_mb",
                "run host swap preflight and provide measured swap MB",
            )
        ]
    required_mb = _finite_positive(required)
    actual_mb = _finite_positive(actual)
    if required_mb is None or actual_mb is None:
        return [
            Finding(
                "host_swap_invalid",
                "runtime.host_swap_mb",
                "provide positive numeric min_swap_mb and measured host_swap_mb values",
            )
        ]
    if actual_mb < required_mb:
        return [
            Finding(
                "host_swap_low",
                "runtime.host_swap_mb",
                "provision measured swap to configured minimum",
            )
        ]
    return []


def _resource_findings(name: str, service: dict[str, Any]) -> list[Finding]:
    limits = (((service.get("deploy") or {}).get("resources") or {}).get("limits") or {})
    findings = []
    if _memory_mb(limits.get("memory")) <= 0:
        findings.append(
            Finding(
                "limit_memory",
                f"services.{name}.deploy.resources.limits.memory",
                "set positive bounded memory with M or G units",
            )
        )
    if _finite_positive(limits.get("cpus")) is None:
        findings.append(
            Finding(
                "limit_cpus",
                f"services.{name}.deploy.resources.limits.cpus",
                "set positive finite bounded cpus",
            )
        )
    if _positive_integer(limits.get("pids")) is None:
        findings.append(
            Finding(
                "limit_pids",
                f"services.{name}.deploy.resources.limits.pids",
                "set positive integer pids limit",
            )
        )
    if service.get("restart") not in SAFE_RESTART:
        findings.append(Finding("restart_policy", f"services.{name}.restart", "use approved restart policy"))
    if not _valid_healthcheck(service.get("healthcheck"), name):
        findings.append(
            Finding(
                "healthcheck",
                f"services.{name}.healthcheck",
                "set an enabled command with positive interval, timeout, start_period, and retries",
            )
        )
    return findings


def _secret_findings(name: str, service: dict[str, Any]) -> list[Finding]:
    findings = []
    environment = service.get("environment")
    if isinstance(environment, dict):
        for index, (key, value) in enumerate(environment.items()):
            if _sensitive_environment_value(key, value):
                findings.append(_secret_finding(name, "environment", index))
    else:
        for index, text in enumerate(_texts(environment)):
            if _contains_literal_secret(text):
                findings.append(_secret_finding(name, "environment", index))

    for index, text in enumerate(_texts(service.get("labels"))):
        if _contains_literal_secret(text):
            findings.append(_secret_finding(name, "labels", index))

    command = service.get("command")
    tokens = _command_tokens(command)
    index = 0
    while index < len(tokens):
        token = tokens[index]
        normalized_flag = token.casefold().lstrip("-").replace("-", "_")
        if _is_secret_flag(normalized_flag):
            if index + 1 < len(tokens) and not _is_external_reference(tokens[index + 1]):
                findings.append(_secret_finding(name, "command", index))
            index += 2
            continue
        if _contains_literal_secret(token):
            findings.append(_secret_finding(name, "command", index))
        index += 1
    return findings


def _is_secret_flag(normalized_flag: str) -> bool:
    return normalized_flag in SECRET_FLAGS or normalized_flag.endswith(SECRET_FLAG_SUFFIXES)


def _secret_finding(name: str, field: str, index: int) -> Finding:
    return Finding(
        "compose_secret",
        f"services.{name}.{field}[{index}]",
        "move literal secret from compose structure to external secret store",
    )


def _sensitive_environment_value(key: Any, value: Any) -> bool:
    normalized = str(key).casefold().replace("-", "_")
    if normalized.endswith("_file") and _is_external_reference(value):
        return False
    key_is_sensitive = any(part in normalized for part in SECRET_FLAGS)
    if key_is_sensitive:
        return not _is_external_reference(value) and str(value or "") != ""
    return _contains_literal_secret(f"{key}={value}")


def _contains_literal_secret(value: Any) -> bool:
    text = str(value or "").strip()
    lowered = text.casefold()
    for marker in SECRET_MARKERS:
        position = lowered.find(marker)
        if position < 0:
            continue
        candidate = text[position + len(marker) :].strip()
        if marker == "postgresql://":
            return not _is_external_reference(text)
        return bool(candidate) and not _is_external_reference(candidate)
    return False


def _is_external_reference(value: Any) -> bool:
    text = str(value or "").strip()
    return bool(
        VARIABLE_REFERENCE.fullmatch(text)
        or text.startswith("/run/secrets/")
        or text.startswith("file:/run/secrets/")
    )


def _command_tokens(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    if isinstance(value, str):
        try:
            return shlex.split(value)
        except ValueError:
            return [value]
    return []


def _texts(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [str(key) + "=" + str(val) for key, val in value.items()]
    if isinstance(value, list):
        return [str(item) for item in value]
    return [str(value)] if value is not None else []


def _finite_positive(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) and parsed > 0 else None


def _positive_integer(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if isinstance(value, float) and not value.is_integer():
        return None
    return parsed if parsed > 0 else None


def _memory_mb(value: Any) -> float:
    match = MEMORY_VALUE.fullmatch(str(value or "").strip())
    if not match:
        return 0
    parsed = _finite_positive(match.group(1))
    if parsed is None:
        return 0
    return parsed * (1024 if match.group(2).casefold() == "g" else 1)


def _valid_healthcheck(value: Any, service_name: str) -> bool:
    if not isinstance(value, dict):
        return False
    if "disable" in value and value.get("disable") is not False:
        return False
    test = value.get("test")
    if isinstance(test, str):
        command = test.strip()
        valid_test = bool(command) and command.casefold() != "none"
    elif isinstance(test, (list, tuple)):
        valid_test = (
            len(test) >= 2
            and str(test[0]).casefold() in {"cmd", "cmd-shell"}
            and all(str(part).strip() for part in test[1:])
        )
        command = " ".join(str(part) for part in test[1:]) if valid_test else ""
    else:
        valid_test = False
        command = ""
    return bool(
        valid_test
        and _is_http_readiness_probe(command, service_name)
        and _duration_seconds(value.get("interval")) > 0
        and _duration_seconds(value.get("timeout")) > 0
        and _duration_seconds(value.get("start_period")) > 0
        and _positive_integer(value.get("retries")) is not None
    )


def _is_http_readiness_probe(command: str, service_name: str) -> bool:
    if not _invokes_http_client(command):
        return False
    allowed_hosts = {"localhost", "127.0.0.1", "::1", service_name.casefold()}
    for match in HTTP_URL.finditer(command):
        parsed = urlsplit(match.group(0))
        if parsed.hostname and parsed.hostname.casefold() in allowed_hosts and READINESS_PATH.search(parsed.path):
            return True
    return False


def _invokes_http_client(command: str) -> bool:
    try:
        tokens = shlex.split(command)
    except ValueError:
        return False
    if not tokens:
        return False
    executable = tokens[0].replace("\\", "/").rsplit("/", 1)[-1].casefold().removesuffix(".exe")
    lowered = command.casefold()
    if executable in {"curl", "wget"}:
        return True
    if re.fullmatch(r"python(?:\d+(?:\.\d+)?)?", executable):
        return any(marker in lowered for marker in PYTHON_HTTP_MARKERS)
    if executable in {"powershell", "pwsh"}:
        return "invoke-webrequest" in lowered
    return False


def _duration_seconds(value: Any) -> float:
    text = str(value or "").strip()
    if not text:
        return 0
    scales = {"ns": 1e-9, "us": 1e-6, "ms": 1e-3, "s": 1, "m": 60, "h": 3600}
    position = 0
    total = 0.0
    for match in DURATION_PART.finditer(text):
        if match.start() != position:
            return 0
        amount = _finite_positive(match.group(1))
        if amount is None:
            return 0
        total += amount * scales[match.group(2).casefold()]
        position = match.end()
    return total if position == len(text) and math.isfinite(total) else 0
