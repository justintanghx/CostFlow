#!/usr/bin/env python3
"""Validate an inert, parameterized server definition. No rendering or execution."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT = ROOT / "deployment/server-reference/runtime.reference.json"
VERSIONS = {
    "db": "supabase/postgres:15.8.1.085",
    "auth": "supabase/gotrue:v2.189.0",
    "kong": "kong/kong:3.9.1",
    "rest": "postgrest/postgrest:v14.12",
    "supavisor": "supabase/supavisor:2.9.5",
}
VENDOR_PATHS = {
    "LICENSE", "docker/docker-compose.yml", "docker/docker-compose.kong.yml",
    "docker/docker-compose.pg15.yml", "docker/volumes/api/kong.yml",
    "docker/volumes/api/kong-entrypoint.sh", "docker/volumes/pooler/pooler.exs",
    "docker/volumes/db/roles.sql", "docker/volumes/db/jwt.sql",
    "docker/volumes/db/_supabase.sql", "docker/volumes/db/pooler.sql",
}
PROJECT_PATHS = {
    "admin_service/schema.sql", "business_api/sql/032_runtime_role_acl_closure.sql",
    "admin_service/ai_gateway_role.sql", "business_api/docker-compose.snippet.yml",
    "business_api/kong-route.snippet.yml", "admin_service/docker-compose.snippet.yml",
    "admin_service/kong-route.snippet.yml", "ai_gateway/config.py", "ai_gateway/store.py",
    "scripts/phase9_local_dump_restore.py", "scripts/staging_restore_binding.py",
    "business_api/Dockerfile", "admin_service/Dockerfile", "ai_gateway/Dockerfile",
    "scripts/phase9_shadow_gate.py",
}
SERVICES = set(VERSIONS) | {
    "business_api", "admin_service", "ai_gateway", "projection_job_executor",
    "diagnostics_retention",
}
KINDS = {
    "secret_locator", "reviewed_setting", "image_digest", "reviewed_command",
    "resource_budget", "persistent_path", "reviewed_config_path", "existing_key_locator",
    "reviewed_network_inventory", "reviewed_image_inventory", "reviewed_database_inventory",
    "reviewed_schema_inventory", "reviewed_restore_evidence", "existing_target_approval",
    "zero_cost_budget", "reviewed_deletion_policy", "reviewed_configuration_inventory",
    "reviewed_gate_evidence", "reviewed_environment_inventory",
}


class ReferenceError(ValueError):
    """Field codes only: never reproduce configuration or secret input text."""


def require(ok, code):
    if not ok:
        raise ReferenceError(code)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate_json_key")
        result[key] = value
    return result


def read_definition(path):
    require(not path.is_symlink() and path.is_file(), "definition_file")
    require(path.stat().st_size <= 512 * 1024, "definition_size")
    try:
        return json.loads(path.read_bytes(), object_pairs_hook=unique_object)
    except (json.JSONDecodeError, UnicodeError) as exc:
        raise ReferenceError("definition_json") from exc


def checked_artifact(row, root):
    require(isinstance(row, dict), "artifact_shape")
    name = row.get("path")
    require(isinstance(name, str), "artifact_path")
    relative = Path(name)
    require(not relative.is_absolute() and ".." not in relative.parts
            and "\\" not in name and bool(name), "artifact_path")
    path = root / relative
    require(not any((root / Path(*relative.parts[:index])).is_symlink()
                    for index in range(1, len(relative.parts) + 1)), "artifact_symlink")
    require(path.resolve().is_relative_to(root.resolve()) and path.is_file(), "artifact_file")
    expected = row.get("sha256")
    require(isinstance(expected, str) and re.fullmatch(r"[0-9a-f]{64}", expected), "artifact_hash")
    require(hashlib.sha256(path.read_bytes()).hexdigest() == expected, "artifact_changed")


def validate(value, *, root=ROOT):
    require(isinstance(value, dict), "definition_shape")
    require(value.get("schema") == "costflow.server_rebuild_reference.v1"
            and value.get("mode") == "parameterized-definition-only"
            and value.get("ready") is False and value.get("execution_supported") is False
            and value.get("production_parity") == "unverified", "inert_boundary")
    require(set(value) == {"schema", "mode", "ready", "production_parity", "execution_supported",
                          "observed_facts", "upstream", "services", "required_inputs",
                          "startup_phases", "migrations", "backup_restore",
                          "out_of_scope_services", "no_effects"}, "definition_fields")
    observed = value.get("observed_facts", {})
    require(observed.get("versions") == VERSIONS
            and observed.get("image_digests_verified") is False, "observed_versions")
    upstream = value.get("upstream", {})
    require(upstream.get("repository") == "https://github.com/supabase/supabase"
            and upstream.get("commit") == "43ffe6b067772a7cfa0ff975bbac6f44b5d59708"
            and upstream.get("compatibility_with_observed_versions") == "unverified",
            "upstream_binding")
    archived = upstream.get("files")
    require(isinstance(archived, list) and len(archived) == 11, "vendor_inventory")
    require(len({row.get("path") for row in archived if isinstance(row, dict)}) == 11,
            "vendor_inventory")
    require({row.get("upstream_path") for row in archived} == VENDOR_PATHS
            and {row.get("path") for row in archived}
            == {"deployment/server-reference/vendor/supabase/" + name for name in VENDOR_PATHS},
            "vendor_paths")
    for row in archived:
        require(row["path"] == "deployment/server-reference/vendor/supabase/" + row["upstream_path"],
                "vendor_paths")
        checked_artifact(row, root)
    inputs = value.get("required_inputs")
    require(isinstance(inputs, dict) and bool(inputs), "inputs_shape")
    for name, entry in inputs.items():
        require(re.fullmatch(r"[a-z][a-z0-9_]*", name)
                and isinstance(entry, dict)
                and set(entry) == {"kind", "owner", "purpose", "value"}
                and entry.get("kind") in KINDS
                and all(isinstance(entry.get(key), str) and entry[key].strip()
                        for key in ("owner", "purpose"))
                and entry.get("value") is None, "input_must_remain_external")
    used = set()

    def reference(entry, kinds=None):
        require(isinstance(entry, dict) and set(entry) == {"input"}, "input_reference")
        name = entry["input"]
        require(isinstance(name, str) and name in inputs, "missing_input")
        require(kinds is None or inputs[name]["kind"] in kinds, "input_kind")
        used.add(name)

    services = value.get("services")
    require(isinstance(services, dict) and set(services) == SERVICES, "service_inventory")
    graph = {}
    for name, service in services.items():
        require(isinstance(service, dict) and service.get("enabled_by_default") is False
                and service.get("configuration_verified") is False, "service_activation")
        require(service.get("observed_tag") == VERSIONS.get(name)
                and service.get("observed_fact") is (name in VERSIONS), "service_observation")
        require(set(service) <= {"image", "observed_tag", "observed_fact", "command", "environment",
                                 "mounts", "resources", "network", "startup_after", "health",
                                 "enabled_by_default", "configuration_verified", "hazard",
                                 "effective_environment", "source_definition", "candidate_command",
                                 "candidate_command_verified"}
                and service.get("candidate_command_verified") is False, "service_fields")
        reference(service.get("effective_environment"), {"reviewed_environment_inventory"})
        reference(service.get("image"), {"image_digest"})
        reference(service.get("command"), {"reviewed_command"})
        reference(service.get("resources"), {"resource_budget"})
        reference(service.get("network"), {"reviewed_network_inventory"})
        env = service.get("environment")
        require(isinstance(env, dict), "environment_shape")
        for key, entry in env.items():
            require(re.fullmatch(r"[A-Z][A-Z0-9_]*", key), "environment_key")
            reference(entry, {"secret_locator", "reviewed_setting"})
            if any(token in key for token in ("PASSWORD", "SECRET", "DSN", "DATABASE_URL")):
                reference(entry, {"secret_locator"})
        mounts = service.get("mounts")
        require(isinstance(mounts, list), "mount_shape")
        for mount in mounts:
            require(isinstance(mount, dict) and bool(mount.get("target"))
                    and mount.get("access") in {"read-write", "read-only", "review-required"},
                    "mount_shape")
            reference(mount.get("source"), {"persistent_path", "reviewed_config_path",
                                            "existing_key_locator"})
        health = service.get("health")
        require(isinstance(health, dict) and isinstance(health.get("kind"), str)
                and health.get("verified_for_observed_image", False) is False
                and health.get("verified_for_reference_image", False) is False, "health_claim")
        graph[name] = service.get("startup_after")
    require(graph["db"] == ["preflight"], "database_preflight_required")
    phases = value.get("startup_phases")
    require(isinstance(phases, list) and len(phases) == 6, "startup_phases")
    for phase in phases:
        require(isinstance(phase, dict) and isinstance(phase.get("id"), str)
                and phase["id"] not in graph and bool(phase.get("contract")), "startup_phase")
        graph[phase["id"]] = phase.get("after")
    for dependencies in graph.values():
        require(isinstance(dependencies, list) and all(isinstance(item, str) and item in graph
                                                      for item in dependencies), "startup_dependency")
    seen, visiting = set(), set()

    def visit(name):
        require(name not in visiting, "startup_cycle")
        if name not in seen:
            visiting.add(name)
            for parent in graph[name]:
                visit(parent)
            visiting.remove(name)
            seen.add(name)

    for name in graph:
        visit(name)
    migrations = value.get("migrations", {})
    rows = migrations.get("numbered_business")
    require(isinstance(rows, list) and [row.get("version") for row in rows]
            == [f"{index:03}" for index in range(1, 87)], "migration_inventory")
    require([row.get("path") for row in rows] == [str(path.relative_to(root)) for path
            in sorted((root / "business_api/sql").glob("[0-9][0-9][0-9]_*.sql"))], "migration_paths")
    require(migrations.get("empty_bootstrap_complete") is False
            and migrations.get("synthetic_fixture_is_production_baseline") is False
            and migrations.get("raw_ai_role_sql_executable") is False, "migration_boundary")
    artifacts = migrations.get("project_artifacts")
    require(isinstance(artifacts, list) and len(artifacts) == len(PROJECT_PATHS)
            and {row.get("path") for row in artifacts} == PROJECT_PATHS, "project_inventory")
    for row in rows + artifacts:
        checked_artifact(row, root)
    for name in ("database_scope", "backup_restore_binding", "schema_baseline", "target_approval",
                 "existing_resource_budget", "retention_policy", "image_provenance",
                 "source_configuration_comparison", "application_readiness"):
        require(name in inputs, "missing_owner_prerequisite")
        used.add(name)
    require(services["projection_job_executor"]["image"] == services["business_api"]["image"]
            == services["diagnostics_retention"]["image"], "business_worker_image_binding")
    require(set(inputs) == used, "unreferenced_input")
    backup = value.get("backup_restore", {})
    require(backup.get("scope_required_input") == "database_scope"
            and backup.get("binding_required_input") == "backup_restore_binding"
            and isinstance(backup.get("coverage"), list) and len(backup["coverage"]) >= 6,
            "restore_boundary")
    return {"definition_valid": True, "ready": False, "execution_supported": False,
            "production_parity": "unverified", "services": len(services),
            "migration_files": len(rows), "vendor_files": len(archived),
            "unresolved_inputs": len(inputs), "secret_values_read": False,
            "unreferenced_inputs": sorted(set(inputs) - used)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--definition", type=Path, default=DEFAULT)
    args = parser.parse_args()
    try:
        print(json.dumps(validate(read_definition(args.definition)), sort_keys=True))
        return 0
    except (ReferenceError, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        code = str(exc) if isinstance(exc, ReferenceError) else "definition_invalid"
        print(json.dumps({"definition_valid": False, "ready": False, "error_code": code}),
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
