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
    require(value.get("schema") == "costflow.server_rebuild_reference.v2"
            and value.get("mode") == "parameterized-definition-only"
            and value.get("ready") is False and value.get("execution_supported") is False
            and value.get("production_parity") == "unverified", "inert_boundary")
    require(set(value) == {"schema", "mode", "ready", "production_parity", "execution_supported",
                          "observed_facts", "upstream", "services", "production_parameters",
                          "startup_phases", "migrations", "backup_restore",
                          "out_of_scope_services", "no_effects", "synthetic_development",
                          "production_discovery_bundles"}, "definition_fields")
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
    inputs = value.get("production_parameters")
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
    profile = value.get("synthetic_development", {})
    require(isinstance(profile, dict) and set(profile) == {
        "name", "owner_form_fields", "execution_supported", "qualification_scope", "provider",
        "postgres", "fixed_parameters", "generate_at_run", "not_applicable_parameters",
        "disabled_services", "no_external_calls", "auth_role_contract", "fresh_run_requirements",
        "exact_container_gate_qualified", "full_auth_stack_accepted", "production_parity"},
        "synthetic_profile_fields")
    require(profile.get("qualification_scope") == "Official upstream release binary + ordinary cached PG15.8 component; not Docker image, full stack or production parity"
            and profile.get("no_external_calls") == ["SMTP", "OAuth", "auth hooks", "AI providers",
                "production feeds", "production APIs", "Docker Hub"]
            and profile.get("fresh_run_requirements") == [
                "verified official artifact/version/source-matched migrations",
                "verified cached image and exact private network/container endpoint",
                "fresh synthetic DB + fresh result directory",
                "generated credentials held in memory; owned temporary PG env file deleted",
                "native provider owned127listener/PID/create-time/nonce/cmdline/resource bounds",
                "actual login/token/session/refresh/logout SQL readback; exact-ID cleanup and closed listener"],
            "synthetic_safety_description")
    require(profile.get("name") == "official-gotrue-component"
            and profile.get("owner_form_fields") == 0 and profile.get("execution_supported") is False
            and profile.get("exact_container_gate_qualified") is False
            and profile.get("full_auth_stack_accepted") is False
            and profile.get("production_parity") is False, "synthetic_scope")
    provider = profile.get("provider", {})
    require(isinstance(provider, dict) and set(provider) == {"mode", "tag", "source_commit",
        "url", "archive_sha256", "binary_sha256", "embedded_go_toolchain", "migrations",
        "container_image_identity"}, "synthetic_provider_fields")
    require(provider.get("mode") == "official-release-artifact"
            and provider.get("tag") == "v2.189.0"
            and provider.get("source_commit") == "4fa66ba71d8c55b5c95cd5635766ed8bbae6d96a"
            and provider.get("archive_sha256") == "5d077774a7e0614d39d17e67b31dc4e39895af9b20fd42a282c97b8f4d4b1db4"
            and provider.get("binary_sha256") == "1771cbeb74f247b614b8aba0f1a5dfb603cfe0877e42c0af806868921954272c"
            and provider.get("url") == "https://github.com/supabase/auth/releases/download/v2.189.0/auth-v2.189.0-x86.tar.gz"
            and provider.get("embedded_go_toolchain") == "go1.25.8"
            and provider.get("migrations") == 69
            and provider.get("container_image_identity") is None, "synthetic_provider_identity")
    fixed = profile.get("fixed_parameters", {})
    generated = profile.get("generate_at_run", {})
    unused = profile.get("not_applicable_parameters", [])
    require(isinstance(fixed, dict) and isinstance(generated, dict) and isinstance(unused, list)
            and len(unused) == len(set(unused)), "synthetic_resolution_shape")
    groups = [set(fixed), set(generated), set(unused)]
    require(set.union(*groups) == set(inputs) and not groups[0].intersection(groups[1])
            and not groups[0].intersection(groups[2]) and not groups[1].intersection(groups[2]),
            "synthetic_resolution_partition")
    require(all(inputs[name]["kind"] not in {"secret_locator", "existing_key_locator"}
                for name in fixed), "synthetic_literal_secret")
    require(fixed.get("auth_gotrue_api_host") == "127.0.0.1"
            and fixed.get("db_postgres_db") == "costflow_shadow"
            and fixed.get("auth_gotrue_disable_signup") == "true"
            and fixed.get("existing_resource_budget", {}).get("max_incremental_usd") == 0,
            "synthetic_isolation")
    require(profile.get("postgres") == {
        "mode": "ordinary-cached-image",
        "image_id": "sha256:f5d14bcd5e0c590ecdb08b07284fb9470d3b94df5ee55da61964c3e88068fd1d",
        "server_version_num": 150008,
        "transport": "exact owned internal bridge endpoint, no published PG ports; refuse inherited libpq routing"},
        "synthetic_postgres_identity")
    require(fixed.get("db_image") == "registry-1.docker.io/library/postgres@sha256:2c0d947901cfeaee8121e4f2f60fc55a4d1d6835708a21c9c70fec8eaf3f3dcb"
            and fixed.get("db_command") == {"entrypoint": "cached image default", "override": []}
            and fixed.get("db_resources") == {"cpus": 1, "memory_mib": 768, "pids": 128,
                "restart": "no", "persistent_volumes": False, "pgdata_tmpfs_mib": 512}
            and fixed.get("auth_resources") == {"cpu_seconds": 90, "address_space_mib": 2048,
                "nofile": 256, "gomaxprocs": 1, "gomemlimit_mib": 128, "max_pool": 2,
                "max_idle_pool": 1}
            and fixed.get("existing_resource_budget") == {"max_incremental_usd": 0,
                "new_hosts": 0, "new_services": 0, "max_wall_seconds": 300},
            "synthetic_resource_boundary")
    require({name: setting for name, setting in fixed.items() if name not in {
        "db_image", "db_command", "db_resources", "auth_resources", "existing_resource_budget"}}
        == {"db_postgres_db": "costflow_shadow", "db_postgres_user": "postgres",
            "db_pgport": "5432", "db_jwt_exp": "900", "auth_gotrue_api_host": "127.0.0.1",
            "auth_gotrue_disable_signup": "true", "auth_gotrue_jwt_admin_roles": "service_role",
            "auth_gotrue_jwt_aud": "authenticated", "auth_gotrue_jwt_default_group_name": "authenticated",
            "auth_gotrue_jwt_exp": "900", "auth_gotrue_external_email_enabled": "true",
            "auth_gotrue_mailer_autoconfirm": "true"}, "synthetic_fixed_settings")
    require(profile.get("auth_role_contract") == {"role": "supabase_auth_admin",
        "schema_owner": "auth", "search_path": "auth,public", "superuser": False,
        "createdb": False, "createrole": False, "replication": False, "bypassrls": False},
        "synthetic_role_boundary")
    require(generated == {
        "db_postgres_password": "run_random_password",
        "auth_gotrue_db_database_url": "owned_private_pg_uri",
        "auth_gotrue_jwt_secret": "run_random_hs256_secret",
        "auth_gotrue_api_port": "reserve_loopback_port",
        "auth_api_external_url": "allocated_provider_loopback_url",
        "auth_gotrue_site_url": "allocated_provider_loopback_url",
        "auth_gotrue_jwt_issuer": "allocated_provider_loopback_url",
        "auth_gotrue_uri_allow_list": "allocated_provider_loopback_url",
        "auth_command": "verified_official_artifact_path",
        "network_and_bindings": "owned_internal_bridge_and_loopback_provider",
        "db_effective_environment": "fixed_db_settings_plus_ram_secrets",
        "auth_effective_environment": "fixed_provider_settings_plus_ram_secrets",
        "schema_baseline": "fresh_owned_auth_schema_role_search_path_pgcrypto",
        "image_provenance": "cached_pg_inspect_and_official_asset_sha256",
        "application_readiness": "actual_component_protocol_and_verified_cleanup"},
        "synthetic_generation_recipes")
    require(set(profile.get("disabled_services", [])) == SERVICES - {"db", "auth"}
            and "auth_image" in unused and "auth_gotrue_smtp_pass" in unused
            and all(name in unused for name in inputs if name.startswith(("ai_gateway_", "diagnostics_retention_", "supavisor_"))),
            "synthetic_optional_services")
    bundles = value.get("production_discovery_bundles", {})
    require(isinstance(bundles, dict) and set(bundles) == {"deployed_configuration", "database_recovery",
            "persistence_and_custody", "approved_target_and_policy"}, "production_discovery_bundles")
    collected = []
    for bundle in bundles.values():
        require(isinstance(bundle, dict) and isinstance(bundle.get("purpose"), str)
                and isinstance(bundle.get("parameters"), list), "production_discovery_bundle")
        collected.extend(bundle["parameters"])
    require(len(collected) == len(set(collected)) and set(collected) == set(inputs),
            "production_discovery_partition")
    return {"definition_valid": True, "ready": False, "execution_supported": False,
            "production_parity": "unverified", "services": len(services),
            "migration_files": len(rows), "vendor_files": len(archived),
            "production_parameter_inventory": len(inputs), "production_owner_discovery_bundles": len(bundles),
            "synthetic_owner_form_fields": 0, "synthetic_fixed_defaults": len(fixed),
            "synthetic_runtime_generated": len(generated), "synthetic_not_applicable": len(unused),
            "secret_values_read": False,
            "unreferenced_inputs": sorted(set(inputs) - used)}


def recovery_audit(definition, *, root=ROOT):
    """Derive a source-only gap inventory from the retained definition; no host I/O."""
    validate(definition, root=root)
    parameters = definition["production_parameters"]

    def referenced(value):
        if isinstance(value, dict):
            return ({value["input"]} if set(value) == {"input"} else
                    set().union(*(referenced(item) for item in value.values())))
        if isinstance(value, list):
            return set().union(*(referenced(item) for item in value))
        return set()

    rows = {}
    for name, service in definition["services"].items():
        refs = referenced(service)
        build = "business_api" if name in {"business_api", "projection_job_executor", "diagnostics_retention"} else name
        build_files = [build + "/Dockerfile", build + "/requirements.txt"] if build in {"business_api", "admin_service", "ai_gateway"} else []
        files = sorted(set(build_files + [service["source_definition"]]))
        rows[name] = {
            "source_files": [{"path": path, "sha256": hashlib.sha256((root / path).read_bytes()).hexdigest()} for path in files],
            "build_context": "." if build == "business_api" else build if build_files else None,
            "dockerfile_base": next((line[5:] for line in (root / build_files[0]).read_text().splitlines() if line.startswith("FROM ")), None) if build_files else None,
            "observed_tag": service["observed_tag"], "immutable_image_input": service["image"]["input"],
            "image_identity_verified": False, "configuration_verified": service["configuration_verified"],
            "command_input": service["command"]["input"], "startup_after": service["startup_after"],
            "secret_locator_inputs": sorted(ref for ref in refs if parameters[ref]["kind"] in {"secret_locator", "existing_key_locator"}),
            "configuration_inputs": sorted(ref for ref in refs if parameters[ref]["kind"] not in {"secret_locator", "existing_key_locator", "image_digest"}),
            "unresolved_input_count": len(refs), "production_reconstructable": False,
            "migration_prerequisites": {
                "db": "Restore mapped globals, every discovered database, settings and extensions; never empty-init restored PGDATA.",
                "auth": "GoTrue owns auth migrations; restore roles/search_path and auth schema before version-specific startup writes.",
                "kong": "No SQL migrations; exact declarative routes, plugins, JWT and TLS configuration required.",
                "rest": "No domain migration runner; verify schemas, authenticator/anon roles, ACL/RLS and schema cache.",
                "supavisor": "Supavisor owns _supabase/_supavisor metadata migrations and tenant configuration; both database scopes required.",
                "business_api": "Established baseline plus exact ledger; retained checksum-bound 013..086 only, no synthetic baseline substitution.",
                "admin_service": "admin_service/schema.sql UUID compatibility and 032 ACL/RLS; no drop/recreate of incompatible restored tables.",
                "ai_gateway": "Private ai_gw role provisioning and privilege readback; raw role SQL is not a hardened migration executor.",
                "projection_job_executor": "Shared Business image/schema; durable job and least-privilege lease recovery before worker startup.",
                "diagnostics_retention": "Shared Business schema; independent deletion-policy/target approval before any retention schedule.",
            }[name],
        }
    backup = (root / "admin_service/backup.sh").read_bytes()
    default = backup.decode().partition('\nBACKUP_DIR="')[2]
    require(bool(default), "backup_default_route_missing")
    commands = "\n".join(line for line in default.splitlines() if not line.lstrip().startswith("#"))
    return {
        "schema": "costflow.source_recovery_audit.v1", "mode": "offline_repository_only",
        "production_calls": 0, "production_script_contents_observed": False,
        "production_recovery_qualified": False, "services": rows,
        "migration_guards": {key: definition["migrations"][key] for key in (
            "empty_bootstrap_complete", "baseline_required_input", "synthetic_fixture_is_production_baseline",
            "raw_ai_role_sql_executable", "ledger_policy", "retained_engine", "role_verification")},
        "numbered_migration_inventory_count": len(definition["migrations"]["numbered_business"]),
        "upstream_compatibility": definition["upstream"]["compatibility_with_observed_versions"],
        "repository_backup": {
            "path": "admin_service/backup.sh", "sha256": hashlib.sha256(backup).hexdigest(),
            "default_database_arguments": re.findall(r"pg_dump\s+.*?-d\s+([a-zA-Z0-9_]+)", commands),
            "default_globals_command_present": "pg_dumpall" in commands,
            "default_supabase_database_command_present": bool(re.search(r"-d\s+_supabase(?:\s|$)", commands)),
            "default_attachment_capture_defined": False, "default_configuration_capture_defined": False,
            "default_image_inventory_defined": False, "default_upload_failure_blocks_success": False,
            "encrypted_copy_is_explicit_separate_operation": True,
            "literal_detection_is_not_execution_or_production_coverage_proof": True,
        },
        "required_private_evidence": ["all_database_scope_and_consistency_epoch", "globals_roles_memberships_settings",
            "files_configuration_tls_and_secret_custody", "attachments_or_independent_absence_inventory",
            "ten_container_current_and_rollback_image_identity", "independent_business_oracle",
            "existing_zero_cost_private_destination_and_bounded_retention", "actual_peak_disk_memory_swap_budget"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--definition", type=Path, default=DEFAULT)
    parser.add_argument("--synthetic-plan", action="store_true",
                        help="Show derived nonsecret component defaults; no execution or credential generation")
    parser.add_argument("--recovery-audit", action="store_true", help="List ten-service source references and unresolved recovery evidence; offline only")
    args = parser.parse_args()
    try:
        definition = read_definition(args.definition)
        result = validate(definition)
        if args.synthetic_plan:
            result["synthetic_development"] = definition["synthetic_development"]
        if args.recovery_audit:
            result["recovery_audit"] = recovery_audit(definition)
        print(json.dumps(result, sort_keys=True))
        return 0
    except (ReferenceError, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        code = str(exc) if isinstance(exc, ReferenceError) else "definition_invalid"
        print(json.dumps({"definition_valid": False, "ready": False, "error_code": code}),
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
