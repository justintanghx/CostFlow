from __future__ import annotations

import pytest

from business_api.runtime_security import load_compose, verify_runtime


def _runtime(**updates):
    value = {
        "tls_only": True,
        "approved_sans": ["api.example"],
        "certificate_sans": ["api.example"],
        "expected_pin": "pin",
        "observed_pin": "pin",
        "min_swap_mb": 1024,
        "host_swap_mb": 1024,
    }
    value.update(updates)
    return value


def _good_service():
    return {
        "ports": ["443:443/tcp"],
        "deploy": {
            "resources": {"limits": {"memory": "1G", "cpus": "1.0", "pids": 256}}
        },
        "restart": "unless-stopped",
        "healthcheck": {
            "test": ["CMD", "python", "-c", "readiness_probe()"],
            "interval": "30s",
            "timeout": "5s",
            "retries": 3,
            "start_period": "10s",
        },
    }


def _codes(compose, runtime=None):
    return {item.code for item in verify_runtime(compose, runtime or _runtime())}


def test_good_compose_and_checked_override_are_hardened():
    override = load_compose("business_api/runtime-security.override.yml")
    service = override["services"]["business_api"]
    service["ports"] = ["443:443/tcp"]

    assert not verify_runtime({"services": {"business_api": service}}, _runtime())
    probe = service["healthcheck"]["test"]
    assert probe[:2] == ["CMD", "python"]
    assert "http://127.0.0.1:8000/health" in probe[-1]


@pytest.mark.parametrize(
    ("limit_name", "bad_value", "expected_code"),
    [
        ("memory", "not-memory", "limit_memory"),
        ("memory", "NaN", "limit_memory"),
        ("cpus", "not-cpu", "limit_cpus"),
        ("cpus", "inf", "limit_cpus"),
        ("cpus", True, "limit_cpus"),
        ("pids", "not-a-number", "limit_pids"),
        ("pids", -1, "limit_pids"),
        ("pids", True, "limit_pids"),
    ],
)
def test_resource_limits_report_invalid_or_nonpositive_values_without_raising(
    limit_name: str,
    bad_value,
    expected_code: str,
):
    service = _good_service()
    service["deploy"]["resources"]["limits"][limit_name] = bad_value

    assert expected_code in _codes({"services": {"api": service}})


def test_swap_reports_low_and_invalid_values_without_raising():
    assert "host_swap_low" in _codes(
        {"services": {"api": _good_service()}},
        _runtime(min_swap_mb=1024, host_swap_mb=512),
    )
    assert "host_swap_invalid" in _codes(
        {"services": {"api": _good_service()}},
        _runtime(min_swap_mb="invalid", host_swap_mb="unknown"),
    )
    assert "host_swap_invalid" in _codes(
        {"services": {"api": _good_service()}},
        _runtime(min_swap_mb=0, host_swap_mb=-1),
    )


@pytest.mark.parametrize(
    "healthcheck",
    [
        {"test": ["NONE"], "interval": "30s", "timeout": "5s", "retries": 3, "start_period": "10s"},
        {"disable": True, "test": ["CMD", "true"], "interval": "30s", "timeout": "5s", "retries": 3, "start_period": "10s"},
        {"disable": "true", "test": ["CMD", "true"], "interval": "30s", "timeout": "5s", "retries": 3, "start_period": "10s"},
        {"test": True, "interval": "30s", "timeout": "5s", "retries": 3, "start_period": "10s"},
        {"test": ["CMD", "true"], "interval": "later", "timeout": "5s", "retries": 3, "start_period": "10s"},
        {"test": ["CMD", "true"], "interval": "30s", "timeout": "0s", "retries": 3, "start_period": "10s"},
        {"test": ["CMD", "true"], "interval": "30s", "timeout": "5s", "retries": 0, "start_period": "10s"},
        {"test": ["CMD", "true"], "interval": "30s", "timeout": "5s", "retries": "many", "start_period": "10s"},
        {"test": ["CMD", "true"], "interval": "30s", "timeout": "5s", "retries": 3, "start_period": "invalid"},
    ],
)
def test_healthcheck_rejects_disabled_none_and_invalid_truthy_fields(healthcheck):
    service = _good_service()
    service["healthcheck"] = healthcheck

    assert "healthcheck" in _codes({"services": {"api": service}})


def test_secret_scan_ignores_variable_and_external_references():
    service = _good_service()
    service.update(
        {
            "environment": {
                "DB_PASSWORD": "${DB_PASSWORD}",
                "API_TOKEN": "${API_TOKEN}",
                "DB_PASSWORD_FILE": "/run/secrets/db_password",
            },
            "command": ["server", "--token", "${API_TOKEN}"],
            "labels": {"database": "${DATABASE_URL}"},
        }
    )

    assert "compose_secret" not in _codes({"services": {"api": service}})


@pytest.mark.parametrize(
    "command",
    [
        [
            "server",
            "--token",
            "literal-token-value",
            "--password",
            "literal-password-value",
        ],
        "server --token literal-token-value --password literal-password-value",
    ],
)
def test_secret_scan_detects_split_flag_value_literals_without_emitting_values(command):
    service = _good_service()
    service["command"] = command

    findings = verify_runtime({"services": {"api": service}}, _runtime())
    secret_findings = [item for item in findings if item.code == "compose_secret"]

    assert len(secret_findings) == 2
    assert all("literal-" not in item.path and "literal-" not in item.fix for item in secret_findings)


def test_bad_fixtures_report_every_control_and_safe_paths_only():
    bad = {
        "services": {
            "api": {
                "ports": ["0.0.0.0:8000:8000/tcp", {"target": 5432, "published": 5432}],
                "environment": {"DB_PASSWORD": "literal-value"},
                "labels": {"url": "postgresql://literal-host"},
                "command": ["--token", "literal-value"],
                "deploy": {
                    "resources": {"limits": {"memory": "0", "cpus": "0", "pids": "bad"}}
                },
                "restart": "no",
                "healthcheck": {"test": []},
            }
        }
    }
    findings = verify_runtime(
        bad,
        _runtime(
            tls_only=False,
            approved_sans=[],
            certificate_sans=[],
            expected_pin="",
            observed_pin="",
            host_swap_mb=None,
        ),
    )
    codes = {item.code for item in findings}
    assert {
        "public_8000",
        "public_postgres",
        "tls_required",
        "certificate_san",
        "certificate_pin",
        "limit_memory",
        "limit_cpus",
        "limit_pids",
        "restart_policy",
        "healthcheck",
        "host_swap_missing",
        "compose_secret",
    } <= codes
    assert all("literal-" not in item.path and "literal-" not in item.fix for item in findings)
