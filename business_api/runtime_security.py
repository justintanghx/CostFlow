"""Static verifier for the final runtime topology; no host/network access."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Finding:
    code: str
    fix: str


def verify_runtime(config: dict[str, Any]) -> list[Finding]:
    findings: list[Finding] = []
    ports = {str(port) for port in config.get("published_ports", [])}
    if any(port.endswith(":8000") or port == "8000" for port in ports):
        findings.append(Finding("public_8000", "remove public 8000 publish; expose only TLS gateway"))
    if any(port.endswith(":5432") or port == "5432" for port in ports):
        findings.append(Finding("public_postgres", "remove PostgreSQL host port publish"))
    if not config.get("tls_only"):
        findings.append(Finding("tls_required", "route clients only through TLS listener"))
    approved = set(config.get("approved_sans", []))
    if not approved.issubset(set(config.get("certificate_sans", []))):
        findings.append(Finding("certificate_san", "issue certificate containing every approved IP/domain SAN"))
    if config.get("certificate_pin") != config.get("expected_pin"):
        findings.append(Finding("certificate_pin", "update approved TLS pin to certificate fingerprint"))
    limits = config.get("limits", {})
    for key in ("memory", "cpus", "pids", "restart", "healthcheck"):
        if not limits.get(key):
            findings.append(Finding(f"limit_{key}", f"set container {key} limit"))
    if int(config.get("host_swap_mb", 0)) < int(config.get("min_swap_mb", 1024)):
        findings.append(Finding("host_swap", "provision minimum configured host swap"))
    if config.get("compose_contains_secret"):
        findings.append(Finding("compose_secret", "move secrets to external secret store; do not print env values"))
    return findings


def repair_checklist(config: dict[str, Any]) -> list[str]:
    return [finding.fix for finding in verify_runtime(config)]
