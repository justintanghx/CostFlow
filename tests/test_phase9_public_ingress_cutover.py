from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMMIT = "f" * 40
TREE = "e" * 40
ARCHIVE_SHA256 = "a" * 64
DOMAIN_HEALTH_URLS = {
    "supabase_auth": "https://api.costflowx.com/auth/v1/health",
    "business_api": "https://api.costflowx.com/business-api/health",
    "admin_api": "https://api.costflowx.com/admin-api/health",
    "ai_gateway": "https://api.costflowx.com/ai/health",
}


def _load_module():
    path = ROOT / "scripts" / "phase9_public_ingress_cutover.py"
    spec = importlib.util.spec_from_file_location("phase9_public_ingress_cutover", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, payload: object) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _binding() -> dict[str, str]:
    return {
        "commit": COMMIT,
        "tree": TREE,
        "source_archive_sha256": ARCHIVE_SHA256,
    }


def _full_entry_smoke() -> dict[str, object]:
    return {
        "observed_at": "2026-07-13T01:59:00Z",
        "urls": DOMAIN_HEALTH_URLS,
        "system_public_ca": True,
        "hostname_verified": True,
        "results": {
            name: {"url": url, "status_code": 200, "passed": True}
            for name, url in DOMAIN_HEALTH_URLS.items()
        },
    }


def _write_production_smoke(tmp_path: Path) -> Path:
    artifact = tmp_path / "production-smoke-machine.json"
    _write_json(artifact, {"checks": ["production_api_worker_migration"]})
    return _write_json(
        tmp_path / "production-smoke.json",
        {
            "schema": "costflow.release_evidence.v1",
            "evidence_type": "production_smoke",
            "release_version": "2.2.2",
            "binding": _binding(),
            "terminal_status": "passed",
            "ready": True,
            "full_entry_smoke": _full_entry_smoke(),
            "artifacts": [
                {
                    "label": "production_smoke_machine_result",
                    "path": str(artifact),
                    "sha256": _sha256(artifact),
                }
            ],
        },
    )


def _write_snapshots(tmp_path: Path, *, changed_internal: bool = False) -> tuple[Path, Path]:
    internal_before = {
        "networks": ["supabase_default"],
        "services": ["kong", "auth", "rest", "business_api", "admin", "ai"],
    }
    internal_after = dict(internal_before)
    if changed_internal:
        internal_after = {**internal_before, "services": ["kong", "auth"]}
    shared = {
        "schema": "costflow.public_8443_ingress_snapshot.v1",
        "legacy_public_endpoint": {"host": "124.223.205.189", "port": 8443},
        "server_machine_id_sha256": "b" * 64,
        "internal_health": {
            "kong": 200,
            "auth": 200,
            "business_api": 200,
            "admin_api": 200,
            "ai_gateway": 200,
        },
    }
    before = _write_json(
        tmp_path / "ingress-before.json",
        {
            **shared,
            "phase": "before",
            "captured_at": "2026-07-13T02:04:00Z",
            "public_ingress_rules": [
                {
                    "rule_identity": "public-https",
                    "sources": ["0.0.0.0/0", "::/0"],
                    "port": 443,
                    "protocol": "tcp",
                    "enabled": True,
                },
                {
                    "rule_identity": "legacy-public-https",
                    "sources": ["0.0.0.0/0", "::/0"],
                    "port": 8443,
                    "protocol": "tcp",
                    "enabled": True,
                },
            ],
            "internal_container_network": internal_before,
        },
    )
    after = _write_json(
        tmp_path / "ingress-after.json",
        {
            **shared,
            "phase": "after",
            "captured_at": "2026-07-13T02:04:30Z",
            "public_ingress_rules": [
                {
                    "rule_identity": "public-https",
                    "sources": ["0.0.0.0/0", "::/0"],
                    "port": 443,
                    "protocol": "tcp",
                    "enabled": True,
                },
                {
                    "rule_identity": "legacy-public-https",
                    "sources": ["0.0.0.0/0", "::/0"],
                    "port": 8443,
                    "protocol": "tcp",
                    "enabled": False,
                },
            ],
            "internal_container_network": internal_after,
        },
    )
    return before, after


def _write_probe_runner_attestation(tmp_path: Path, *, egress_ip: str = "8.8.8.8") -> Path:
    return _write_json(
        tmp_path / "probe-runner.json",
        {
            "schema": "costflow.public_probe_runner.v1",
            "terminal_status": "passed",
            "ready": True,
            "network_origin": "public_internet",
            "runner_machine_id_sha256": "c" * 64,
            "server_machine_id_sha256": "b" * 64,
            "egress_ip": egress_ip,
            "egress_ip_sha256": hashlib.sha256(egress_ip.encode("utf-8")).hexdigest(),
            "observed_at": "2026-07-13T02:04:55Z",
        },
    )


def _write_post_close_probe(tmp_path: Path, *, egress_ip: str = "8.8.8.8") -> Path:
    runner = _write_probe_runner_attestation(tmp_path, egress_ip=egress_ip)
    return _write_json(
        tmp_path / "post-close-probe.json",
        {
            "schema": "costflow.public_ingress_probe.v1",
            "terminal_status": "passed",
            "ready": True,
            "observed_at": "2026-07-13T02:05:00Z",
            "network_origin": "external",
            "origin_machine_id_sha256": "c" * 64,
            "runner_attestation": {
                "path": str(runner),
                "sha256": _sha256(runner),
            },
            "legacy_tcp": {
                "host": "124.223.205.189",
                "port": 8443,
                "reachable": False,
            },
            "domain_https": _full_entry_smoke(),
        },
    )


def _write_rollback_plan(tmp_path: Path) -> Path:
    tool = tmp_path / "tccli.exe"
    tool.write_bytes(b"tccli test executable")
    tool_version = _write_json(
        tmp_path / "tccli-version.json",
        {"executable": "tccli", "version": "3.0.test", "exit_code": 0},
    )
    operations = {
        "close": [
            {
                "rule_identity": "legacy-public-https",
                "protocol": "tcp",
                "port": 8443,
                "argv": [
                    "tccli",
                    "lighthouse",
                    "DeleteFirewallRules",
                    "--InstanceId",
                    "lhins-test",
                    "--FirewallRules.0.Protocol",
                    "TCP",
                    "--FirewallRules.0.Port",
                    "8443",
                    "--region",
                    "ap-shanghai",
                ],
            }
        ],
        "reopen": [
            {
                "rule_identity": "legacy-public-https",
                "protocol": "tcp",
                "port": 8443,
                "argv": [
                    "tccli",
                    "lighthouse",
                    "CreateFirewallRules",
                    "--InstanceId",
                    "lhins-test",
                    "--FirewallRules.0.Protocol",
                    "TCP",
                    "--FirewallRules.0.Port",
                    "8443",
                    "--region",
                    "ap-shanghai",
                ],
            }
        ],
        "verify_reopened": [
            {
                "rule_identity": "legacy-public-https",
                "protocol": "tcp",
                "port": 8443,
                "argv": [
                    "tccli",
                    "lighthouse",
                    "DescribeFirewallRules",
                    "--InstanceId",
                    "lhins-test",
                    "--region",
                    "ap-shanghai",
                ],
            }
        ],
    }
    original_rules = [
        {
            "rule_identity": "legacy-public-https",
            "sources": ["0.0.0.0/0", "::/0"],
            "port": 8443,
            "protocol": "tcp",
            "enabled": True,
        }
    ]
    canonical_operations = json.dumps(
        operations, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    canonical_rules = json.dumps(
        original_rules, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    provider_readback = _write_json(
        tmp_path / "provider-firewall-readback.json",
        {
            "provider": "tencentcloud_lighthouse",
            "action": "DescribeFirewallRules",
            "request_id_sha256": "d" * 64,
            "firewall_version": 7,
            "public_rule_identities": ["legacy-public-https"],
            "original_public_rules_sha256": hashlib.sha256(
                canonical_rules.encode("utf-8")
            ).hexdigest(),
        },
    )
    validation = _write_json(
        tmp_path / "reopen-8443-validation.json",
        {
            "schema": "costflow.public_8443_reopen_validation.v1",
            "mode": "provider_read_only",
            "exit_code": 0,
            "validated_at": "2026-07-13T02:00:30Z",
            "public_rule_identities": ["legacy-public-https"],
            "protocol": "tcp",
            "port": 8443,
            "command_set_sha256": hashlib.sha256(
                canonical_operations.encode("utf-8")
            ).hexdigest(),
            "original_public_rules_sha256": hashlib.sha256(
                canonical_rules.encode("utf-8")
            ).hexdigest(),
            "tool": {
                "executable": "tccli",
                "resolved_path": str(tool),
                "resolved_path_sha256": _sha256(tool),
                "available": True,
            },
            "tool_version_artifact": {
                "path": str(tool_version),
                "sha256": _sha256(tool_version),
            },
            "auth_context": {
                "provider": "tencentcloud",
                "verified": True,
                "principal_fingerprint_sha256": "e" * 64,
                "secrets_emitted": False,
            },
            "provider_readback_artifact": {
                "path": str(provider_readback),
                "sha256": _sha256(provider_readback),
            },
            "elapsed_ms": 842,
        },
    )
    return _write_json(
        tmp_path / "reopen-8443.json",
        {
            "schema": "costflow.public_8443_reopen_plan.v1",
            "scope": "public_8443_only",
            "public_rule_identities": ["legacy-public-https"],
            "operations": operations,
            "validation_artifact": {
                "path": str(validation),
                "sha256": _sha256(validation),
            },
            "internal_container_changes": [],
        },
    )


def _write_failure_reopen(
    tmp_path: Path,
    *,
    rollback_plan: Path,
    post_close_probe: Path,
) -> Path:
    rollback_payload = json.loads(rollback_plan.read_text(encoding="utf-8"))
    reopen_operations = rollback_payload["operations"]["reopen"]
    return _write_json(
        tmp_path / "failure-reopen.json",
        {
            "schema": "costflow.public_8443_failure_reopen.v1",
            "terminal_status": "passed",
            "ready": True,
            "scope": "public_8443_only",
            "completed_at": "2026-07-13T02:05:30Z",
            "triggered_by_post_close_probe_sha256": _sha256(post_close_probe),
            "rollback_plan_sha256": _sha256(rollback_plan),
            "public_rule_identities": ["legacy-public-https"],
            "original_public_rules_sha256": hashlib.sha256(
                json.dumps(
                    [
                        {
                            "rule_identity": "legacy-public-https",
                            "sources": ["0.0.0.0/0", "::/0"],
                            "port": 8443,
                            "protocol": "tcp",
                            "enabled": True,
                        }
                    ],
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                ).encode("utf-8")
            ).hexdigest(),
            "reopen_command_set_sha256": hashlib.sha256(
                json.dumps(
                    reopen_operations,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                ).encode("utf-8")
            ).hexdigest(),
            "exit_code": 0,
            "internal_container_changes": [],
            "readback": {
                "public_8443_open": True,
                "public_rule_identities": ["legacy-public-https"],
                "internal_container_network_sha256": hashlib.sha256(
                    json.dumps(
                        {
                            "networks": ["supabase_default"],
                            "services": [
                                "kong",
                                "auth",
                                "rest",
                                "business_api",
                                "admin",
                                "ai",
                            ],
                        },
                        sort_keys=True,
                        separators=(",", ":"),
                        ensure_ascii=False,
                    ).encode("utf-8")
                ).hexdigest(),
            },
        },
    )


def _collect(tmp_path: Path, *, changed_internal: bool = False):
    module = _load_module()
    before, after = _write_snapshots(tmp_path, changed_internal=changed_internal)
    return module.collect_public_ingress_cutover_evidence(
        production_smoke_path=_write_production_smoke(tmp_path),
        before_snapshot_path=before,
        after_snapshot_path=after,
        post_close_probe_path=_write_post_close_probe(tmp_path),
        rollback_plan_path=_write_rollback_plan(tmp_path),
        expected_commit=COMMIT,
        expected_tree=TREE,
        expected_source_archive_sha256=ARCHIVE_SHA256,
    )


def test_cutover_evidence_binds_smoke_and_proves_public_only_8443_closure(
    tmp_path: Path,
) -> None:
    payload = _collect(tmp_path)

    assert payload["schema"] == "costflow.release_evidence.v1"
    assert payload["evidence_type"] == "public_ingress_cutover"
    assert payload["terminal_status"] == "passed"
    assert payload["ready"] is True
    gate = payload["public_ingress_cutover"]
    assert gate["production_smoke_sha256"] == _sha256(tmp_path / "production-smoke.json")
    assert gate["public_8443_open_before"] is True
    assert gate["public_8443_open_after"] is False
    assert gate["internal_container_network_unchanged"] is True
    assert gate["other_public_ingress_unchanged"] is True
    assert gate["legacy_public_endpoint_reachable"] is False
    assert gate["new_domain_full_entry_healthy"] is True
    assert gate["reopen_plan_preserved"] is True
    assert gate["legacy_2_2_1_transition_retained"] is False
    assert len(payload["artifacts"]) == 6


def test_cutover_evidence_rejects_nonterminal_external_probe(tmp_path: Path) -> None:
    module = _load_module()
    before, after = _write_snapshots(tmp_path)
    probe = _write_post_close_probe(tmp_path)
    probe_payload = json.loads(probe.read_text(encoding="utf-8"))
    probe_payload.update({"terminal_status": "failed", "ready": False})
    _write_json(probe, probe_payload)

    payload = module.collect_public_ingress_cutover_evidence(
        production_smoke_path=_write_production_smoke(tmp_path),
        before_snapshot_path=before,
        after_snapshot_path=after,
        post_close_probe_path=probe,
        rollback_plan_path=_write_rollback_plan(tmp_path),
        expected_commit=COMMIT,
        expected_tree=TREE,
        expected_source_archive_sha256=ARCHIVE_SHA256,
    )

    assert payload["ready"] is False
    assert any("not terminal passed" in item for item in payload["blocking_failures"])
    assert payload["public_ingress_cutover"]["failure_reopen_required"] is True
    assert payload["public_ingress_cutover"]["failure_reopen_proven"] is False
    assert any("failure reopen proof is missing" in item for item in payload["blocking_failures"])


def test_cutover_failure_binds_actual_reopen_proof_to_failed_probe_and_plan(
    tmp_path: Path,
) -> None:
    module = _load_module()
    before, after = _write_snapshots(tmp_path)
    probe = _write_post_close_probe(tmp_path)
    probe_payload = json.loads(probe.read_text(encoding="utf-8"))
    probe_payload.update({"terminal_status": "failed", "ready": False})
    _write_json(probe, probe_payload)
    rollback = _write_rollback_plan(tmp_path)
    failure_reopen = _write_failure_reopen(
        tmp_path,
        rollback_plan=rollback,
        post_close_probe=probe,
    )

    payload = module.collect_public_ingress_cutover_evidence(
        production_smoke_path=_write_production_smoke(tmp_path),
        before_snapshot_path=before,
        after_snapshot_path=after,
        post_close_probe_path=probe,
        rollback_plan_path=rollback,
        failure_reopen_path=failure_reopen,
        expected_commit=COMMIT,
        expected_tree=TREE,
        expected_source_archive_sha256=ARCHIVE_SHA256,
    )

    assert payload["ready"] is False
    gate = payload["public_ingress_cutover"]
    assert gate["failure_reopen_required"] is True
    assert gate["failure_reopen_proven"] is True
    assert not any("failure reopen proof" in item for item in payload["blocking_failures"])
    assert any(item["label"] == "failure_reopen" for item in payload["artifacts"])


def test_cutover_evidence_fails_when_internal_container_topology_changes(
    tmp_path: Path,
) -> None:
    payload = _collect(tmp_path, changed_internal=True)

    assert payload["ready"] is False
    assert any("internal container network changed" in item for item in payload["blocking_failures"])


def test_cutover_evidence_fails_without_exact_reopen_operations(tmp_path: Path) -> None:
    module = _load_module()
    before, after = _write_snapshots(tmp_path)
    rollback = _write_rollback_plan(tmp_path)
    rollback_payload = json.loads(rollback.read_text(encoding="utf-8"))
    rollback_payload["operations"]["reopen"] = []
    _write_json(rollback, rollback_payload)

    payload = module.collect_public_ingress_cutover_evidence(
        production_smoke_path=_write_production_smoke(tmp_path),
        before_snapshot_path=before,
        after_snapshot_path=after,
        post_close_probe_path=_write_post_close_probe(tmp_path),
        rollback_plan_path=rollback,
        expected_commit=COMMIT,
        expected_tree=TREE,
        expected_source_archive_sha256=ARCHIVE_SHA256,
    )

    assert payload["ready"] is False
    assert any("operations.reopen" in item for item in payload["blocking_failures"])


def test_cutover_evidence_treats_restricted_external_cidr_as_public(tmp_path: Path) -> None:
    module = _load_module()
    before, after = _write_snapshots(tmp_path)
    after_payload = json.loads(after.read_text(encoding="utf-8"))
    after_payload["public_ingress_rules"][1]["sources"] = ["203.0.113.0/24"]
    after_payload["public_ingress_rules"][1]["enabled"] = True
    _write_json(after, after_payload)

    payload = module.collect_public_ingress_cutover_evidence(
        production_smoke_path=_write_production_smoke(tmp_path),
        before_snapshot_path=before,
        after_snapshot_path=after,
        post_close_probe_path=_write_post_close_probe(tmp_path),
        rollback_plan_path=_write_rollback_plan(tmp_path),
        expected_commit=COMMIT,
        expected_tree=TREE,
        expected_source_archive_sha256=ARCHIVE_SHA256,
    )

    assert payload["ready"] is False
    assert any("still exposes" in item for item in payload["blocking_failures"])


def test_cutover_evidence_binds_probe_to_snapshot_endpoint_and_external_machine(
    tmp_path: Path,
) -> None:
    module = _load_module()
    before, after = _write_snapshots(tmp_path)
    probe = _write_post_close_probe(tmp_path)
    probe_payload = json.loads(probe.read_text(encoding="utf-8"))
    probe_payload["legacy_tcp"]["host"] = "203.0.113.44"
    probe_payload["origin_machine_id_sha256"] = "b" * 64
    _write_json(probe, probe_payload)

    payload = module.collect_public_ingress_cutover_evidence(
        production_smoke_path=_write_production_smoke(tmp_path),
        before_snapshot_path=before,
        after_snapshot_path=after,
        post_close_probe_path=probe,
        rollback_plan_path=_write_rollback_plan(tmp_path),
        expected_commit=COMMIT,
        expected_tree=TREE,
        expected_source_archive_sha256=ARCHIVE_SHA256,
    )

    assert payload["ready"] is False
    assert any("exact before-snapshot endpoint" in item for item in payload["blocking_failures"])
    assert any("distinct external machine" in item for item in payload["blocking_failures"])


def test_cutover_evidence_rejects_private_lan_probe_runner(tmp_path: Path) -> None:
    module = _load_module()
    before, after = _write_snapshots(tmp_path)
    probe = _write_post_close_probe(tmp_path, egress_ip="192.168.1.20")

    payload = module.collect_public_ingress_cutover_evidence(
        production_smoke_path=_write_production_smoke(tmp_path),
        before_snapshot_path=before,
        after_snapshot_path=after,
        post_close_probe_path=probe,
        rollback_plan_path=_write_rollback_plan(tmp_path),
        expected_commit=COMMIT,
        expected_tree=TREE,
        expected_source_archive_sha256=ARCHIVE_SHA256,
    )

    assert payload["ready"] is False
    assert any("globally routable" in item for item in payload["blocking_failures"])


def test_cutover_evidence_rejects_unbound_rollback_validation(tmp_path: Path) -> None:
    module = _load_module()
    before, after = _write_snapshots(tmp_path)
    rollback = _write_rollback_plan(tmp_path)
    rollback_payload = json.loads(rollback.read_text(encoding="utf-8"))
    validation = Path(rollback_payload["validation_artifact"]["path"])
    validation_payload = json.loads(validation.read_text(encoding="utf-8"))
    validation_payload["original_public_rules_sha256"] = "0" * 64
    _write_json(validation, validation_payload)
    rollback_payload["validation_artifact"]["sha256"] = _sha256(validation)
    _write_json(rollback, rollback_payload)

    payload = module.collect_public_ingress_cutover_evidence(
        production_smoke_path=_write_production_smoke(tmp_path),
        before_snapshot_path=before,
        after_snapshot_path=after,
        post_close_probe_path=_write_post_close_probe(tmp_path),
        rollback_plan_path=rollback,
        expected_commit=COMMIT,
        expected_tree=TREE,
        expected_source_archive_sha256=ARCHIVE_SHA256,
    )

    assert payload["ready"] is False
    assert any("original public rules" in item for item in payload["blocking_failures"])


def test_cutover_evidence_rejects_missing_real_provider_tool(tmp_path: Path) -> None:
    module = _load_module()
    before, after = _write_snapshots(tmp_path)
    rollback = _write_rollback_plan(tmp_path)
    rollback_payload = json.loads(rollback.read_text(encoding="utf-8"))
    validation = Path(rollback_payload["validation_artifact"]["path"])
    validation_payload = json.loads(validation.read_text(encoding="utf-8"))
    Path(validation_payload["tool"]["resolved_path"]).unlink()

    payload = module.collect_public_ingress_cutover_evidence(
        production_smoke_path=_write_production_smoke(tmp_path),
        before_snapshot_path=before,
        after_snapshot_path=after,
        post_close_probe_path=_write_post_close_probe(tmp_path),
        rollback_plan_path=rollback,
        expected_commit=COMMIT,
        expected_tree=TREE,
        expected_source_archive_sha256=ARCHIVE_SHA256,
    )

    assert payload["ready"] is False
    assert any("provider tool" in item for item in payload["blocking_failures"])


def test_cutover_evidence_rejects_self_written_exit_zero_validation(
    tmp_path: Path,
) -> None:
    module = _load_module()
    before, after = _write_snapshots(tmp_path)
    rollback = _write_rollback_plan(tmp_path)
    rollback_payload = json.loads(rollback.read_text(encoding="utf-8"))
    validation = Path(rollback_payload["validation_artifact"]["path"])
    validation_payload = json.loads(validation.read_text(encoding="utf-8"))
    validation_payload.pop("tool_version_artifact")
    validation_payload.pop("auth_context")
    validation_payload.pop("provider_readback_artifact")
    validation_payload.pop("elapsed_ms")
    _write_json(validation, validation_payload)
    rollback_payload["validation_artifact"]["sha256"] = _sha256(validation)
    _write_json(rollback, rollback_payload)

    payload = module.collect_public_ingress_cutover_evidence(
        production_smoke_path=_write_production_smoke(tmp_path),
        before_snapshot_path=before,
        after_snapshot_path=after,
        post_close_probe_path=_write_post_close_probe(tmp_path),
        rollback_plan_path=rollback,
        expected_commit=COMMIT,
        expected_tree=TREE,
        expected_source_archive_sha256=ARCHIVE_SHA256,
    )

    assert payload["ready"] is False
    failures = "\n".join(payload["blocking_failures"])
    assert "provider tool version" in failures
    assert "authentication context" in failures
    assert "firewall readback" in failures
    assert "elapsed_ms" in failures


def test_cutover_evidence_rejects_non_provider_reopen_commands(tmp_path: Path) -> None:
    module = _load_module()
    before, after = _write_snapshots(tmp_path)
    rollback = _write_rollback_plan(tmp_path)
    rollback_payload = json.loads(rollback.read_text(encoding="utf-8"))
    rollback_payload["operations"]["reopen"][0]["argv"] = [
        "python",
        "-c",
        "print('reopened')",
    ]
    validation = Path(rollback_payload["validation_artifact"]["path"])
    validation_payload = json.loads(validation.read_text(encoding="utf-8"))
    validation_payload["command_set_sha256"] = hashlib.sha256(
        json.dumps(
            rollback_payload["operations"],
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()
    _write_json(validation, validation_payload)
    rollback_payload["validation_artifact"]["sha256"] = _sha256(validation)
    _write_json(rollback, rollback_payload)

    payload = module.collect_public_ingress_cutover_evidence(
        production_smoke_path=_write_production_smoke(tmp_path),
        before_snapshot_path=before,
        after_snapshot_path=after,
        post_close_probe_path=_write_post_close_probe(tmp_path),
        rollback_plan_path=rollback,
        expected_commit=COMMIT,
        expected_tree=TREE,
        expected_source_archive_sha256=ARCHIVE_SHA256,
    )

    assert payload["ready"] is False
    assert any(
        "expected tccli Lighthouse provider action" in item
        for item in payload["blocking_failures"]
    )


def test_live_probe_uses_snapshot_endpoint_and_proves_distinct_machine(
    tmp_path: Path, monkeypatch
) -> None:
    module = _load_module()
    before, _ = _write_snapshots(tmp_path)
    addresses: list[tuple[str, int]] = []

    def refuse_connection(address, *, timeout):
        addresses.append(address)
        raise OSError("closed")

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(module, "_local_machine_id_sha256", lambda: "c" * 64)
    monkeypatch.setattr(module.socket, "create_connection", refuse_connection)
    monkeypatch.setattr(module.urllib.request, "urlopen", lambda *_args, **_kwargs: Response())

    payload = module.collect_live_probe(
        before_snapshot_path=before,
        runner_attestation_path=_write_probe_runner_attestation(tmp_path),
        timeout=1.0,
    )

    assert addresses == [("124.223.205.189", 8443)]
    assert payload["ready"] is True
    assert payload["origin_machine_id_sha256"] == "c" * 64
    assert payload["network_origin"] == "external"


def test_live_probe_fails_closed_on_server_machine(tmp_path: Path, monkeypatch) -> None:
    module = _load_module()
    before, _ = _write_snapshots(tmp_path)

    monkeypatch.setattr(module, "_local_machine_id_sha256", lambda: "b" * 64)
    monkeypatch.setattr(
        module.socket,
        "create_connection",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("closed")),
    )

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(module.urllib.request, "urlopen", lambda *_args, **_kwargs: Response())

    payload = module.collect_live_probe(
        before_snapshot_path=before,
        runner_attestation_path=_write_probe_runner_attestation(tmp_path),
        timeout=1.0,
    )

    assert payload["ready"] is False
    assert payload["network_origin"] == "server_machine"
