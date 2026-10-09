#!/usr/bin/env python3
"""Validate server references or resolve private staging Compose offline; never execute."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import stat
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

_build_spec = importlib.util.spec_from_file_location("service_build_inputs", Path(__file__).with_name("service_build_inputs.py"))
service_inputs = importlib.util.module_from_spec(_build_spec)
_build_spec.loader.exec_module(service_inputs)

ROOT = Path(__file__).resolve().parents[1]
UTC = timezone.utc  # noqa: UP017 -- shared private-file adapter also runs on server Python3.10.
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
    # Repository manifests use POSIX separators, independent of the host OS.
    require([row.get("path") for row in rows] == sorted(path.relative_to(root).as_posix() for path
            in (root / "business_api/sql").glob("[0-9][0-9][0-9]_*.sql")), "migration_paths")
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
        if build_files and ((root / build / "build-lock.json").exists()
                            or any(line.startswith("FROM python:") and "@sha256:" in line
                                   for line in (root / build_files[0]).read_text().splitlines())):
            try:
                inputs = service_inputs.verified_inputs(root / build)
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise ReferenceError("service_build_inputs_changed") from error
            build_files = [build + "/" + leaf for leaf in inputs["source_files"]]
        files = sorted(set(build_files + [service["source_definition"]]))
        rows[name] = {
            "source_files": [{"path": path, "sha256": hashlib.sha256((root / path).read_bytes()).hexdigest()} for path in files],
            "build_context": "." if build == "business_api" else build if build_files else None,
            "dockerfile_base": next((line[5:] for line in (root / build / "Dockerfile").read_text().splitlines() if line.startswith("FROM ")), None) if build_files else None,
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
            "default_image_inventory_defined": False,
            "default_upload_failure_blocks_success": bool(re.search(
                r'echo "backup_daily_copy_failed" >&2\s+exit 5', commands)),
            "default_archive_listing_required": bool(re.search(
                r'pg_restore --list.*?backup_archive_listing_failed.*?exit 4', commands, re.S)),
            "encrypted_copy_is_explicit_separate_operation": True,
            "literal_detection_is_not_execution_or_production_coverage_proof": True,
        },
        "required_private_evidence": ["all_database_scope_and_consistency_epoch", "globals_roles_memberships_settings",
            "files_configuration_tls_and_secret_custody", "attachments_or_independent_absence_inventory",
            "ten_container_current_and_rollback_image_identity", "independent_business_oracle",
            "existing_zero_cost_private_destination_and_bounded_retention", "actual_peak_disk_memory_swap_budget"],
    }


def _private_record(path, expected_sha256):
    require(isinstance(expected_sha256, str) and re.fullmatch(r"[0-9a-f]{64}", expected_sha256), "resolution_hash")
    with _private_parent(path) as (parent_fd, check_parent):
        check_parent()
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent_fd)
        try:
            before = os.fstat(fd)
            require(stat.S_ISREG(before.st_mode) and before.st_uid == os.geteuid()
                    and stat.S_IMODE(before.st_mode) == 0o600 and before.st_nlink == 1
                    and 0 < before.st_size <= 512 * 1024, "resolution_private_file")
            raw = os.read(fd, 512 * 1024 + 1)
            after = os.fstat(fd)
            def identity(info):
                return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            check_parent()
            require(len(raw) == before.st_size and identity(before) == identity(after)
                    == identity(os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)), "resolution_file_changed")
            require(hashlib.sha256(raw).hexdigest() == expected_sha256, "resolution_hash_mismatch")
            def invalid(_):
                raise ReferenceError("resolution_json")
            return json.loads(raw, object_pairs_hook=unique_object, parse_constant=invalid)
        finally:
            os.close(fd)


@contextmanager
def _private_parent(path):
    """Bind the complete no-follow directory chain; never reopen a pathname leaf."""
    require(path.is_absolute() and ".." not in path.parts and not path.is_relative_to(ROOT.resolve())
            and not path.is_symlink(), "resolution_private_path")
    fds, links = [], []
    try:
        parent_fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        fds.append(parent_fd)
        root_fd, root_info = parent_fd, os.fstat(parent_fd)
        require(not root_info.st_mode & 0o022, "resolution_private_ancestor")
        root_identity = (root_info.st_dev, root_info.st_ino, root_info.st_mode, root_info.st_uid)
        root_owner = root_info.st_uid  # Root ownership may be UID-mapped in the managed namespace.
        traversed = Path("/")
        for name in path.parts[1:-1]:
            try:
                child_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent_fd)
            except OSError as exc:
                raise ReferenceError("resolution_private_path") from exc
            fds.append(child_fd)
            info = os.fstat(child_fd)
            traversed /= name
            require(info.st_uid in {root_owner, os.geteuid()} and (not info.st_mode & 0o022
                    or (traversed == Path("/tmp") and info.st_uid == root_owner and info.st_mode & stat.S_ISVTX)), "resolution_private_ancestor")
            links.append((parent_fd, name, child_fd, (info.st_dev, info.st_ino, info.st_mode, info.st_uid)))
            parent_fd = child_fd
        parent = os.fstat(parent_fd)
        require(parent.st_uid == os.geteuid() and stat.S_IMODE(parent.st_mode) == 0o700, "resolution_private_directory")
        def check_parent():
            root_actual, root_opened = os.stat("/", follow_symlinks=False), os.fstat(root_fd)
            require((root_actual.st_dev, root_actual.st_ino, root_actual.st_mode, root_actual.st_uid)
                    == (root_opened.st_dev, root_opened.st_ino, root_opened.st_mode, root_opened.st_uid)
                    == root_identity, "resolution_parent_changed")
            for ancestor_fd, name, child_fd, accepted in links:
                expected = os.fstat(child_fd)
                actual = os.stat(name, dir_fd=ancestor_fd, follow_symlinks=False)
                require((actual.st_dev, actual.st_ino, actual.st_mode, actual.st_uid)
                        == (expected.st_dev, expected.st_ino, expected.st_mode, expected.st_uid) == accepted, "resolution_parent_changed")
            current = os.fstat(parent_fd)
            require(current.st_uid == os.geteuid() and stat.S_IMODE(current.st_mode) == 0o700, "resolution_parent_changed")
        yield parent_fd, check_parent
    finally:
        for fd in reversed(fds):
            os.close(fd)


def resolve_staging(definition, binding, *, reference_sha256, now=None):
    """Compile reviewed target metadata, not secret values or execution authority."""
    validate(definition)
    def closed(value, keys, field):
        require(type(value) is dict and set(value) == set(keys), field)
    def digest(value, field):
        require(type(value) is str and bool(re.fullmatch(r"[0-9a-f]{64}", value)), field)
    digest(reference_sha256, "resolution_reference_hash")
    closed(binding, {"schema", "reference_sha256", "target", "images", "services", "budget", "review", "startup"}, "resolution_fields")
    require(binding["schema"] == "costflow.staging_resolution.v1"
            and binding["reference_sha256"] == reference_sha256, "resolution_reference")
    target = binding["target"]
    closed(target, {"id", "environment", "private_root", "source_fingerprint_sha256", "fingerprint_sha256", "existing_nonproduction_host"}, "resolution_target")
    require(target["environment"] == "staging" and target["existing_nonproduction_host"] is True
            and type(target["id"]) is str and re.fullmatch(r"costflow-staging-[a-z0-9-]{8,40}", target["id"]), "resolution_target")
    for key in ("source_fingerprint_sha256", "fingerprint_sha256"):
        digest(target[key], "resolution_target_fingerprint")
    require(target["source_fingerprint_sha256"] != target["fingerprint_sha256"], "resolution_distinct_target")
    root = target["private_root"]
    require(type(root) is str and root in {"/srv/costflow-staging/" + target["id"],
                                          "/var/lib/costflow-staging/" + target["id"]}, "resolution_target_root")

    def target_path(value):
        require(type(value) is str and value.startswith(root + "/")
                and not any(part in {"", ".", ".."} for part in value.split("/")[1:])
                and bool(re.fullmatch(r"[A-Za-z0-9_./-]+", value)), "resolution_target_path")

    review = binding["review"]
    closed(review, {"source_configuration_sha256", "target_adaptation_sha256", "image_inventory_sha256",
                   "coverage_manifest_sha256", "independent_oracle_sha256", "owner_decision_sha256",
                   "retention_policy_sha256", "unsupported_source_features"}, "resolution_review")
    require(review["unsupported_source_features"] == [], "resolution_unsupported_source_features")
    for key in set(review) - {"unsupported_source_features"}:
        digest(review[key], "resolution_review_hash")
    startup = binding["startup"]
    closed(startup, {"scope", "target_fingerprint_sha256", "reference_sha256", "accepted_phases"}, "resolution_startup")
    require(type(startup["scope"]) is str and startup["scope"] in {"database", "application", "retention"}
            and startup["target_fingerprint_sha256"] == target["fingerprint_sha256"]
            and startup["reference_sha256"] == reference_sha256, "resolution_startup_identity")
    phases = {"preflight"}
    if startup["scope"] != "database":
        phases |= {"database_restore_or_empty_init_accepted", "application_schema_accepted", "pooler_metadata_accepted"}
    if startup["scope"] == "retention":
        phases.add("retention_policy_approved")
    closed(startup["accepted_phases"], phases, "resolution_startup_phases")
    for evidence in startup["accepted_phases"].values():
        digest(evidence, "resolution_startup_evidence")
    image_inputs = {service["image"]["input"] for service in definition["services"].values()}
    closed(binding["images"], image_inputs, "resolution_images")
    for image in binding["images"].values():
        closed(image, {"reference", "image_id", "platform"}, "resolution_image")
        require(type(image["reference"]) is str and re.fullmatch(r"[a-z0-9][a-z0-9._:/-]*@sha256:[0-9a-f]{64}", image["reference"])
                and type(image["image_id"]) is str and re.fullmatch(r"sha256:[0-9a-f]{64}", image["image_id"])
                and image["platform"] == "linux/amd64", "resolution_image_identity")
    closed(binding["services"], SERVICES, "resolution_services")
    compose = {"name": target["id"], "services": {}, "networks": {"isolated": {"internal": True}}}
    memory_total, cpu_total, disk_total = 0, 0, 0
    for name, source in definition["services"].items():
        service = binding["services"][name]
        closed(service, {"entrypoint", "command", "argv_sha256", "user", "env_file", "mounts", "read_only", "limits", "healthcheck"}, "resolution_service")
        for key in ("entrypoint", "command"):
            argv = service[key]
            require(type(argv) is list and len(argv) <= 64 and all(type(item) is str and 0 < len(item) <= 4096
                    and item.isascii() and not any(char in item for char in "\n\r\x00") for item in argv), "resolution_argv")
        require(bool(service["entrypoint"] or service["command"]), "resolution_argv")
        if name == "diagnostics_retention":
            argv = service["entrypoint"] + service["command"]
            targets = [argv[index + 1] if index + 1 < len(argv) else None
                       for index, token in enumerate(argv) if token == "--target"]
            targets.extend(token.partition("=")[2] for token in argv if token.startswith("--target="))
            require(targets == ["staging"] and "--i-understand-production" not in argv, "resolution_retention_target")
        argv_hash = hashlib.sha256(json.dumps({key: service[key] for key in ("entrypoint", "command")}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        require(service["argv_sha256"] == argv_hash, "resolution_argv_hash")
        require(type(service["user"]) is str and re.fullmatch(r"[0-9]{1,10}:[0-9]{1,10}", service["user"])
                and type(service["read_only"]) is bool, "resolution_process_identity")
        env = service["env_file"]
        closed(env, {"path", "sha256", "names", "target_only"}, "resolution_environment")
        target_path(env["path"])
        digest(env["sha256"], "resolution_environment_hash")
        names = env["names"]
        require(env["target_only"] is True and type(names) is list and len(names) <= 512
                and all(type(key) is str and re.fullmatch(r"[A-Z][A-Z0-9_]*", key) for key in names)
                and len(names) == len(set(names)) and set(source["environment"]) <= set(names), "resolution_environment_inventory")
        require(name != "diagnostics_retention" or "PHASE9_STAGING_DB_DSN" in names, "resolution_retention_environment")
        mounts = service["mounts"]
        require(type(mounts) is list and len(mounts) <= 64, "resolution_mounts")
        volumes, inputs, targets = [], set(), set()
        required_mounts = {mount["source"]["input"]: mount for mount in source["mounts"]}
        required_inputs = set(required_mounts)
        for mount in mounts:
            closed(mount, {"input", "source", "target", "read_only"}, "resolution_mount")
            target_path(mount["source"])
            dest = mount["target"]
            require(type(dest) is str and bool(re.fullmatch(r"/[A-Za-z0-9_./-]+", dest))
                    and not any(part in {"", ".", ".."} for part in dest.split("/")[1:])
                    and not any(dest == prefix or dest.startswith(prefix + "/") for prefix in ("/proc", "/sys", "/dev", "/var/run", "/run"))
                    and dest not in targets and type(mount["read_only"]) is bool
                    and type(mount["input"]) is str and mount["input"] in required_inputs | {"captured_extra"}, "resolution_mount_target")
            targets.add(dest)
            if mount["input"] in required_mounts:
                expected = required_mounts[mount["input"]]
                require(mount["input"] not in inputs, "resolution_duplicate_mount_input")
                require(not expected["target"].startswith("/") or dest == expected["target"], "resolution_required_mount_target")
                require(expected["access"] != "read-only" or mount["read_only"] is True, "resolution_mount_access")
                require(expected["access"] != "read-write" or mount["read_only"] is False, "resolution_mount_access")
            inputs.add(mount["input"])
            volumes.append({"type": "bind", "source": mount["source"], "target": dest, "read_only": mount["read_only"],
                            "bind": {"create_host_path": False}})
        require(required_inputs <= inputs, "resolution_required_mounts")
        limits = service["limits"]
        closed(limits, {"memory_mib", "cpu_millicores", "pids", "stop_grace_seconds", "writable_peak_bytes"}, "resolution_limits")
        for key, low, high in (("memory_mib", 32, 8192), ("cpu_millicores", 1, 16000), ("pids", 16, 1024),
                               ("stop_grace_seconds", 1, 120), ("writable_peak_bytes", 0, 2**50)):
            require(type(limits[key]) is int and low <= limits[key] <= high, "resolution_limits")
        require((service["read_only"] and all(mount["read_only"] for mount in mounts))
                or limits["writable_peak_bytes"] > 0, "resolution_writable_budget")
        memory_total += limits["memory_mib"] * 1024**2
        cpu_total += limits["cpu_millicores"]
        disk_total += limits["writable_peak_bytes"]
        image = binding["images"][source["image"]["input"]]
        compose["services"][name] = {"image": image["reference"], "platform": image["platform"],
            # Binding argv are effective container arguments, not Compose source.
            # Preserve shell substitutions (including Supavisor's pooler eval)
            # while preventing interpolation from the caller's environment.
            "pull_policy": "never", "entrypoint": [item.replace("$", "$$") for item in service["entrypoint"]],
            "command": [item.replace("$", "$$") for item in service["command"]], "user": service["user"],
            "env_file": [{"path": env["path"], "required": True, "format": "raw"}], "volumes": volumes,
            "read_only": service["read_only"], "cap_drop": ["ALL"], "security_opt": ["no-new-privileges:true"],
            "networks": ["isolated"], "profiles": ["owner-approved-staging"],
            "restart": "no", "logging": {"driver": "none"},
            "mem_limit": limits["memory_mib"] * 1024**2, "memswap_limit": limits["memory_mib"] * 1024**2,
            "cpus": limits["cpu_millicores"] / 1000, "pids_limit": limits["pids"], "stop_grace_period": str(limits["stop_grace_seconds"]) + "s"}
        probe = service["healthcheck"]
        if name in {"projection_job_executor", "diagnostics_retention"}:
            require(probe is None, "resolution_worker_health")
            compose["services"][name]["healthcheck"] = {"disable": True}
        else:
            closed(probe, {"test", "interval_seconds", "timeout_seconds", "start_period_seconds", "retries", "evidence_sha256"}, "resolution_healthcheck")
            test = probe["test"]
            require(type(test) is list and 2 <= len(test) <= 64 and test[0] == "CMD"
                    and all(type(item) is str and 0 < len(item) <= 4096 and item.isascii()
                            and not any(char in item for char in "\n\r\x00") for item in test), "resolution_health_test")
            for key, low, high in (("interval_seconds", 1, 60), ("timeout_seconds", 1, 10),
                                   ("start_period_seconds", 0, 120), ("retries", 1, 10)):
                require(type(probe[key]) is int and low <= probe[key] <= high, "resolution_health_bounds")
            require(probe["timeout_seconds"] <= probe["interval_seconds"], "resolution_health_bounds")
            digest(probe["evidence_sha256"], "resolution_health_evidence")
            compose["services"][name]["healthcheck"] = {"test": [item.replace("$", "$$") for item in test],
                "interval": str(probe["interval_seconds"]) + "s", "timeout": str(probe["timeout_seconds"]) + "s",
                "start_period": str(probe["start_period_seconds"]) + "s", "retries": probe["retries"]}
    budget = binding["budget"]
    budget_keys = {"observed_at", "cpu_allocation_millicores", "memory_available_bytes", "memory_reserve_bytes",
                   "helper_reserve_bytes", "root_available_bytes", "root_reserve_bytes", "additional_disk_peak_bytes",
                   "swap_free_bytes", "swap_floor_bytes", "single_filesystem_verified", "measurement_sha256", "max_incremental_usd"}
    closed(budget, budget_keys, "resolution_budget")
    digest(budget["measurement_sha256"], "resolution_budget_hash")
    require(budget["single_filesystem_verified"] is True and type(budget["max_incremental_usd"]) is int
            and budget["max_incremental_usd"] == 0, "resolution_existing_resource")
    for key in budget_keys - {"observed_at", "measurement_sha256", "single_filesystem_verified", "max_incremental_usd"}:
        require(type(budget[key]) is int and 0 <= budget[key] <= 2**60, "resolution_budget_number")
    require(type(budget["observed_at"]) is str, "resolution_observation_time")
    try:
        observed = datetime.fromisoformat(budget["observed_at"].replace("Z", "+00:00"))
    except ValueError as exc:
        raise ReferenceError("resolution_observation_time") from exc
    require(observed.tzinfo is not None and -60 <= ((now or datetime.now(UTC)) - observed).total_seconds() <= 300, "resolution_stale_capacity")
    require(budget["memory_reserve_bytes"] > 0 and budget["helper_reserve_bytes"] >= 128 * 1024**2
            and budget["root_reserve_bytes"] > 0 and budget["additional_disk_peak_bytes"] >= disk_total
            and budget["additional_disk_peak_bytes"] > 0, "resolution_complete_budget")
    require(cpu_total <= budget["cpu_allocation_millicores"]
            and memory_total + budget["memory_reserve_bytes"] + budget["helper_reserve_bytes"] <= budget["memory_available_bytes"]
            and budget["root_reserve_bytes"] + budget["additional_disk_peak_bytes"] <= budget["root_available_bytes"]
            and budget["swap_free_bytes"] >= budget["swap_floor_bytes"], "resolution_capacity_insufficient")
    included = {"db"} if startup["scope"] == "database" else SERVICES - {"diagnostics_retention"}
    if startup["scope"] == "retention":
        included = SERVICES
    compose["services"] = {name: service for name, service in compose["services"].items() if name in included}
    for name, service in compose["services"].items():
        dependencies = set(definition["services"][name]["startup_after"]) & included
        if name not in {"db", "kong"}:
            dependencies.add("db")
        if dependencies:
            service["depends_on"] = {dependency: {"condition": "service_healthy", "required": True}
                                      for dependency in sorted(dependencies)}
    compose["x-costflow"] = {"execution_supported": False, "production_parity": "unverified",
        "external_assertions_verified": False, "reference_sha256": reference_sha256,
        "startup_scope": startup["scope"], "accepted_phase_evidence": startup["accepted_phases"],
        "healthchecks_prove_bootstrap_or_application_semantics": False,
        "image_ids": {name: image["image_id"] for name, image in binding["images"].items()},
        "owner_phase_barriers": [phase["id"] for phase in definition["startup_phases"]],
        "startup_can_write_auth_and_pooler_migrations": True,
        "detached_lifetime_and_controller_loss_not_qualified": True,
        "multi_component_restore_requires_explicit_hash_bound_component_plan": True}
    return compose


def staging_resolution_template(definition, reference_sha256):
    """Derive a deliberately incomplete private binding from the retained inventory."""
    validate(definition)
    def probe(source):
        health = source["health"]
        if health.get("candidate_command"):
            return ["CMD", *health["candidate_command"]]
        if "http_path" in health and "port" in health:
            return ["CMD", "python", "-c", "import http.client,sys; "
                    f"c=http.client.HTTPConnection('127.0.0.1',{health['port']!r},timeout=3); "
                    f"c.request('GET',{health['http_path']!r}); "
                    "r=c.getresponse(); c.close(); sys.exit(0 if r.status==200 else 1)"]
        return None
    return {"schema": "costflow.staging_resolution.v1", "reference_sha256": reference_sha256,
        "startup": {"scope": "database", "target_fingerprint_sha256": None, "reference_sha256": reference_sha256,
                    "accepted_phases": {"preflight": None}},
        "target": {"id": None, "environment": "staging", "private_root": None,
                   "source_fingerprint_sha256": None, "fingerprint_sha256": None, "existing_nonproduction_host": None},
        "images": {name: {"reference": None, "image_id": None, "platform": "linux/amd64"}
                   for name in sorted({service["image"]["input"] for service in definition["services"].values()})},
        "services": {name: {"entrypoint": None, "command": None, "argv_sha256": None,
            "user": None, "read_only": None,
            "healthcheck": None if name in {"projection_job_executor", "diagnostics_retention"} else
                {"test": probe(source),
                 "interval_seconds": 10, "timeout_seconds": 5, "start_period_seconds": 30,
                 "retries": 5, "evidence_sha256": None},
            "env_file": {"path": None, "sha256": None,
                         "names": sorted(set(source["environment"]) | ({"PHASE9_STAGING_DB_DSN"} if name == "diagnostics_retention" else set())),
                         "target_only": None},
            "mounts": [{"input": mount["source"]["input"], "source": None,
                        "target": mount["target"] if mount["target"].startswith("/") else None,
                        "read_only": {"read-only": True, "read-write": False}.get(mount["access"])} for mount in source["mounts"]],
            "limits": dict.fromkeys(("memory_mib", "cpu_millicores", "pids", "stop_grace_seconds", "writable_peak_bytes"))}
            for name, source in definition["services"].items()},
        "budget": dict.fromkeys(("observed_at", "cpu_allocation_millicores", "memory_available_bytes", "memory_reserve_bytes",
            "helper_reserve_bytes", "root_available_bytes", "root_reserve_bytes", "additional_disk_peak_bytes",
            "swap_free_bytes", "swap_floor_bytes", "single_filesystem_verified", "measurement_sha256", "max_incremental_usd")),
        "review": dict.fromkeys(("source_configuration_sha256", "target_adaptation_sha256", "image_inventory_sha256",
            "coverage_manifest_sha256", "independent_oracle_sha256", "owner_decision_sha256", "retention_policy_sha256",
            "unsupported_source_features"))}


def _write_private_compose(path, compose):
    raw = (json.dumps(compose, indent=2, sort_keys=True) + "\n").encode()
    with _private_parent(path) as (parent_fd, check_parent):
        check_parent()
        fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=parent_fd)
        try:
            with os.fdopen(fd, "wb", closefd=False) as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(fd)
            os.fsync(parent_fd)
            check_parent()
            actual, opened = os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False), os.fstat(fd)
            require((actual.st_dev, actual.st_ino) == (opened.st_dev, opened.st_ino)
                    and opened.st_uid == os.geteuid() and stat.S_IMODE(opened.st_mode) == 0o600
                    and opened.st_nlink == 1, "resolution_output_changed")
        finally:
            os.close(fd)
    return hashlib.sha256(raw).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--definition", type=Path, default=DEFAULT)
    parser.add_argument("--synthetic-plan", action="store_true",
                        help="Show derived nonsecret component defaults; no execution or credential generation")
    parser.add_argument("--recovery-audit", action="store_true", help="List ten-service source references and unresolved recovery evidence; offline only")
    parser.add_argument("--resolve-staging", type=Path, help="Private reviewed target binding; no target/env files are read")
    parser.add_argument("--expected-resolution-sha256")
    parser.add_argument("--compose-out", type=Path, help="Exclusive new0600 Compose JSON in existing private0700 directory outside Git")
    parser.add_argument("--staging-template", action="store_true", help="Emit an incomplete nonsecret binding; nulls must be resolved privately")
    args = parser.parse_args()
    try:
        definition = read_definition(args.definition)
        reference_bytes = args.definition.read_bytes()
        require(json.loads(reference_bytes, object_pairs_hook=unique_object) == definition, "definition_changed")
        reference_sha256 = hashlib.sha256(reference_bytes).hexdigest()
        result = validate(definition)
        if args.resolve_staging is not None:
            require(args.compose_out is not None and args.expected_resolution_sha256 is not None
                    and not args.synthetic_plan and not args.recovery_audit and not args.staging_template, "resolution_arguments")
            resolved = resolve_staging(definition, _private_record(args.resolve_staging, args.expected_resolution_sha256),
                                       reference_sha256=reference_sha256)
            result["staging_compose_sha256"] = _write_private_compose(args.compose_out, resolved)
            result["resolved_staging_services"] = len(resolved["services"])
            result["external_assertions_verified"] = False
            result["staging_resolution_sha256"] = args.expected_resolution_sha256
        else:
            require(args.compose_out is None and args.expected_resolution_sha256 is None, "resolution_arguments")
        if args.synthetic_plan:
            result["synthetic_development"] = definition["synthetic_development"]
        if args.recovery_audit:
            result["recovery_audit"] = recovery_audit(definition)
        if args.staging_template:
            require(not args.synthetic_plan and not args.recovery_audit, "resolution_arguments")
            result = staging_resolution_template(definition, reference_sha256)
        print(json.dumps(result, sort_keys=True))
        return 0
    except (ReferenceError, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        code = str(exc) if isinstance(exc, ReferenceError) else "definition_invalid"
        print(json.dumps({"definition_valid": False, "ready": False, "error_code": code}),
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
