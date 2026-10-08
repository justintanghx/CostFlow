from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import uuid
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path, PureWindowsPath
from threading import Thread

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("server_rebuild_reference", ROOT / "scripts/server_rebuild_reference.py")
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)


@pytest.fixture
def reference():
    return mod.read_definition(mod.DEFAULT)


def test_checked_in_definition_validates_without_operational_readiness(reference):
    result = mod.validate(reference)
    assert result["definition_valid"] is True
    assert result["ready"] is False
    assert result["execution_supported"] is False
    assert result["production_parity"] == "unverified"
    assert result["services"] == 10
    assert result["migration_files"] == 86
    assert result["vendor_files"] == 11
    assert result["unreferenced_inputs"] == []
    assert result["secret_values_read"] is False


@pytest.mark.parametrize("mutation,code", [
    (None, None), ("missing_file", "migration_paths"),
    ("extra_file", "migration_paths"), ("backslash", "migration_paths"),
    ("reordered_paths", "migration_paths"), ("changed_bytes", "artifact_changed"),
])
def test_windows_migration_paths_keep_exact_inventory_and_bytes(reference, tmp_path, monkeypatch,
                                                              mutation, code):
    # Real source files and hash checks; only the relative-path representation
    # models Windows. This does not claim native Windows execution on Linux.
    rows = reference["migrations"]["numbered_business"]
    for row in reference["upstream"]["files"] + rows + reference["migrations"]["project_artifacts"]:
        destination = tmp_path / row["path"]
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / row["path"], destination)
    sql = tmp_path / "business_api/sql"
    if mutation == "missing_file":
        (tmp_path / rows[0]["path"]).unlink()
    elif mutation == "extra_file":
        (sql / "087_unlisted_fixture.sql").write_bytes(b"-- inert extra fixture\n")
    elif mutation == "backslash":
        rows[0]["path"] = rows[0]["path"].replace("/", "\\")
    elif mutation == "reordered_paths":
        rows[0]["path"], rows[1]["path"] = rows[1]["path"], rows[0]["path"]
    elif mutation == "changed_bytes":
        path = tmp_path / rows[0]["path"]
        path.write_bytes(path.read_bytes() + b"\n-- fixture-only drift\n")
    path_type = type(tmp_path)
    native_relative, native_glob = path_type.relative_to, path_type.glob
    def windows_relative(path, other):
        relative = native_relative(path, other)
        return PureWindowsPath(relative.as_posix()) if path.parent == sql and other == tmp_path else relative
    def reversed_glob(path, pattern):
        found = native_glob(path, pattern)
        return iter(reversed(list(found))) if path == sql else found
    monkeypatch.setattr(path_type, "relative_to", windows_relative)
    monkeypatch.setattr(path_type, "glob", reversed_glob)
    assert "\\" in str((sql / "001_probe.sql").relative_to(tmp_path))
    if code:
        with pytest.raises(mod.ReferenceError, match=code):
            mod.validate(reference, root=tmp_path)
    else:
        result = mod.validate(reference, root=tmp_path)
        assert result["migration_files"] == 86 and result["definition_valid"] is True
        assert result["ready"] is False and result["execution_supported"] is False
def test_recovery_audit_covers_exact_ten_services_and_known_backup_gap(reference):
    result = mod.recovery_audit(reference)
    assert set(result["services"]) == set(reference["services"])
    assert len(result["services"]) == 10
    assert result["production_calls"] == 0 and result["production_script_contents_observed"] is False
    assert result["production_recovery_qualified"] is False
    for row in result["services"].values():
        assert row["production_reconstructable"] is False
        assert row["source_files"] and row["migration_prerequisites"]
        assert row["unresolved_input_count"] > 0
    assert result["services"]["business_api"]["immutable_image_input"] == result["services"]["projection_job_executor"]["immutable_image_input"] == result["services"]["diagnostics_retention"]["immutable_image_input"]
    assert result["services"]["auth"]["secret_locator_inputs"]
    backup = result["repository_backup"]
    assert backup["default_database_arguments"] == ["postgres"]
    assert backup["default_globals_command_present"] is False
    assert backup["default_supabase_database_command_present"] is False
    assert backup["default_attachment_capture_defined"] is False
    assert backup["default_upload_failure_blocks_success"] is True
    assert backup["default_archive_listing_required"] is True


def test_recovery_audit_keeps_inert_definition_guards(reference):
    reference["production_parameters"]["db_postgres_password"]["value"] = "SENTINEL_SECRET"
    with pytest.raises(mod.ReferenceError, match="input_must_remain_external") as raised:
        mod.recovery_audit(reference)
    assert "SENTINEL_SECRET" not in str(raised.value)


@pytest.mark.parametrize("field,value", [("ready", True), ("execution_supported", True),
                                           ("production_parity", "verified")])
def test_definition_cannot_promote_itself_to_acceptance(reference, field, value):
    reference[field] = value
    with pytest.raises(mod.ReferenceError, match="inert_boundary"):
        mod.validate(reference)


@pytest.mark.parametrize("mutation,code", [
    ("enabled", "service_activation"), ("literal_secret", "input_reference"),
    ("populated_input", "input_must_remain_external"), ("missing_input", "missing_input"),
    ("cycle", "startup_cycle"), ("database_without_preflight", "database_preflight_required"),
    ("missing_migration", "migration_inventory"),
    ("changed_migration", "artifact_changed"), ("changed_vendor", "artifact_changed"),
    ("path_escape", "vendor_paths"), ("unbound_image", "business_worker_image_binding"),
    ("wrong_observed_version", "observed_versions"), ("extra_execution_field", "service_fields"),
])
def test_incomplete_or_effectful_definitions_fail_closed(reference, mutation, code):
    if mutation == "enabled":
        reference["services"]["diagnostics_retention"]["enabled_by_default"] = True
    elif mutation == "literal_secret":
        reference["services"]["auth"]["environment"]["GOTRUE_JWT_SECRET"] = "SENTINEL_SECRET"
    elif mutation == "populated_input":
        reference["production_parameters"]["auth_gotrue_jwt_secret"]["value"] = "SENTINEL_SECRET"
    elif mutation == "missing_input":
        del reference["production_parameters"]["auth_gotrue_jwt_secret"]
    elif mutation == "cycle":
        reference["services"]["auth"]["startup_after"] = ["business_api"]
    elif mutation == "database_without_preflight":
        reference["services"]["db"]["startup_after"] = []
    elif mutation == "missing_migration":
        reference["migrations"]["numbered_business"].pop()
    elif mutation == "changed_migration":
        reference["migrations"]["numbered_business"][0]["sha256"] = "0" * 64
    elif mutation == "changed_vendor":
        reference["upstream"]["files"][0]["sha256"] = "0" * 64
    elif mutation == "path_escape":
        reference["upstream"]["files"][0]["path"] = "../credential-file"
    elif mutation == "unbound_image":
        reference["services"]["projection_job_executor"]["image"] = {"input": "auth_image"}
    elif mutation == "wrong_observed_version":
        reference["observed_facts"]["versions"]["db"] = "postgres:15.8"
    elif mutation == "extra_execution_field":
        reference["services"]["auth"]["exec"] = "docker up"
    with pytest.raises(mod.ReferenceError, match=code) as error:
        mod.validate(reference)
    assert "SENTINEL_SECRET" not in str(error.value)


def test_duplicate_json_boundary_cannot_be_shadowed(tmp_path):
    path = tmp_path / "definition.json"
    path.write_text('{"ready":false,"ready":true}')
    with pytest.raises(mod.ReferenceError, match="duplicate_json_key"):
        mod.read_definition(path)


def test_no_execution_or_secret_store_modules_are_imported():
    import ast

    tree = ast.parse((ROOT / "scripts/server_rebuild_reference.py").read_text())
    modules = {item.name.split(".")[0] for node in ast.walk(tree)
               if isinstance(node, ast.Import) for item in node.names}
    modules |= {node.module.split(".")[0] for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom) and node.module}
    assert not modules.intersection({"subprocess", "socket", "urllib", "requests", "psycopg"})
    assert "environ" not in {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}


def test_vendor_archive_is_exact_read_only_source_material(reference):
    paths = {row["upstream_path"] for row in reference["upstream"]["files"]}
    assert "LICENSE" in paths
    assert "docker/volumes/pooler/pooler.exs" in paths
    assert "docker/volumes/db/_supabase.sql" in paths
    assert reference["upstream"]["compatibility_with_observed_versions"] == "unverified"
    candidate = copy.deepcopy(reference)
    candidate["upstream"]["compatibility_with_observed_versions"] = "verified"
    with pytest.raises(mod.ReferenceError, match="upstream_binding"):
        mod.validate(candidate)
    json.dumps(reference)


def test_synthetic_defaults_remove_owner_form_without_promoting_parity(reference):
    result = mod.validate(reference)
    assert result["production_parameter_inventory"] == 152
    assert result["production_owner_discovery_bundles"] == 4
    assert result["synthetic_owner_form_fields"] == 0
    assert (result["synthetic_fixed_defaults"], result["synthetic_runtime_generated"],
            result["synthetic_not_applicable"]) == (17, 15, 120)
    assert all(item["value"] is None for item in reference["production_parameters"].values())


@pytest.mark.parametrize("path,value,code", [
    (("extra_secret",), "SENTINEL_SECRET", "synthetic_profile_fields"),
    (("provider", "extra_secret"), "SENTINEL_SECRET", "synthetic_provider_fields"),
    (("qualification_scope",), "full parity", "synthetic_safety_description"),
    (("no_external_calls",), [], "synthetic_safety_description"),
    (("fresh_run_requirements",), ["SENTINEL_SECRET"], "synthetic_safety_description"),
    (("production_parity",), True, "synthetic_scope"),
    (("exact_container_gate_qualified",), True, "synthetic_scope"),
    (("full_auth_stack_accepted",), True, "synthetic_scope"),
    (("provider", "url"), "https://mirror.invalid/auth", "synthetic_provider_identity"),
    (("provider", "migrations"), 0, "synthetic_provider_identity"),
    (("postgres", "transport"), "public port", "synthetic_postgres_identity"),
    (("fixed_parameters", "db_image"), "postgres:latest", "synthetic_resource_boundary"),
    (("fixed_parameters", "db_resources", "persistent_volumes"), True, "synthetic_resource_boundary"),
    (("fixed_parameters", "auth_resources", "max_pool"), 99, "synthetic_resource_boundary"),
    (("fixed_parameters", "existing_resource_budget", "new_hosts"), 1, "synthetic_resource_boundary"),
    (("fixed_parameters", "auth_gotrue_jwt_admin_roles"), "authenticated", "synthetic_fixed_settings"),
    (("auth_role_contract", "superuser"), True, "synthetic_role_boundary"),
    (("auth_role_contract", "search_path"), "public", "synthetic_role_boundary"),
    (("generate_at_run", "auth_gotrue_jwt_secret"), "SENTINEL_SECRET", "synthetic_generation_recipes"),
])
def test_component_boundary_mutations_fail_closed(reference, path, value, code):
    target = reference["synthetic_development"]
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(mod.ReferenceError, match=code) as error:
        mod.validate(reference)
    assert "SENTINEL_SECRET" not in str(error.value)


def test_synthetic_and_discovery_partitions_cannot_drop_parameters(reference):
    reference["synthetic_development"]["not_applicable_parameters"].pop()
    with pytest.raises(mod.ReferenceError, match="synthetic_resolution_partition"):
        mod.validate(reference)


def test_discovery_bundles_cannot_duplicate_parameters(reference):
    bundles = reference["production_discovery_bundles"]
    bundles["database_recovery"]["parameters"].append(bundles["deployed_configuration"]["parameters"][0])
    with pytest.raises(mod.ReferenceError, match="production_discovery_partition"):
        mod.validate(reference)


def _argv_hash(service):
    return hashlib.sha256(json.dumps({key: service[key] for key in ("entrypoint", "command")},
                                    sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@pytest.fixture
def resolution(reference):
    reference_sha = hashlib.sha256(mod.DEFAULT.read_bytes()).hexdigest()
    binding = mod.staging_resolution_template(reference, reference_sha)
    root = "/srv/costflow-staging/costflow-staging-synthetic-test"
    binding["target"].update(id="costflow-staging-synthetic-test", private_root=root,
                             source_fingerprint_sha256="1" * 64, fingerprint_sha256="2" * 64,
                             existing_nonproduction_host=True)
    for number, image in enumerate(binding["images"].values(), 1):
        image.update(reference="registry.invalid/synthetic/image@sha256:" + f"{number:064x}",
                     image_id="sha256:" + f"{number + 20:064x}")
    for name, service in binding["services"].items():
        service.update(entrypoint=[], command=["/synthetic/never-executed", name], user="998:998", read_only=True)
        if name == "diagnostics_retention":
            service["command"].extend(["--target", "staging"])
        service["argv_sha256"] = _argv_hash(service)
        if service["healthcheck"] is not None:
            service["healthcheck"].update(test=["CMD", "/synthetic/never-executed", name], evidence_sha256="6" * 64)
        service["env_file"].update(path=root + "/env/" + name + ".env", sha256="3" * 64, target_only=True)
        for mount in service["mounts"]:
            mount.update(source=root + "/mounts/" + mount["input"],
                         read_only=False if name == "db" and mount["input"] in {"pgdata_path", "postgres_custom_config_path"} else True)
            mount["target"] = mount["target"] or "/synthetic/" + mount["input"]
        service["limits"].update(memory_mib=64, cpu_millicores=100, pids=64,
                                  stop_grace_seconds=5, writable_peak_bytes=1024**2 if name == "db" else 0)
    binding["budget"].update(observed_at=datetime.now(UTC).isoformat(), cpu_allocation_millicores=1000,
        memory_available_bytes=1024**3, memory_reserve_bytes=128 * 1024**2, helper_reserve_bytes=128 * 1024**2,
        root_available_bytes=5 * 1024**3, root_reserve_bytes=3 * 1024**3, additional_disk_peak_bytes=1024**3,
        swap_free_bytes=0, swap_floor_bytes=0, single_filesystem_verified=True,
        measurement_sha256="4" * 64, max_incremental_usd=0)
    for key in binding["review"]:
        binding["review"][key] = [] if key == "unsupported_source_features" else "5" * 64
    binding["startup"].update(scope="retention", target_fingerprint_sha256="2" * 64,
        accepted_phases={phase: "7" * 64 for phase in ("preflight", "database_restore_or_empty_init_accepted",
            "application_schema_accepted", "pooler_metadata_accepted", "retention_policy_approved")})
    return binding


def _resolve(reference, resolution):
    return mod.resolve_staging(reference, resolution, reference_sha256=hashlib.sha256(mod.DEFAULT.read_bytes()).hexdigest())


def test_generated_template_is_complete_inventory_but_cannot_resolve(reference):
    template = mod.staging_resolution_template(reference, hashlib.sha256(mod.DEFAULT.read_bytes()).hexdigest())
    assert set(template["services"]) == mod.SERVICES
    assert len(template["images"]) == 8
    assert template["budget"]["memory_available_bytes"] is None
    assert template["review"]["unsupported_source_features"] is None
    assert template["services"]["db"]["mounts"][0]["target"] == "/var/lib/postgresql/data"
    assert template["services"]["db"]["mounts"][0]["read_only"] is False
    assert template["services"]["db"]["mounts"][1]["read_only"] is False
    with pytest.raises(mod.ReferenceError, match="resolution_target"):
        _resolve(reference, template)


def test_resolver_preserves_closed_ten_service_isolation_and_inert_scope(reference, resolution):
    compose = _resolve(reference, resolution)
    assert set(compose["services"]) == mod.SERVICES
    assert compose["networks"] == {"isolated": {"internal": True}}
    for name, service in compose["services"].items():
        assert not set(service).intersection({"build", "ports", "privileged", "devices", "network_mode", "environment"})
        assert service["pull_policy"] == "never"
        assert service["mem_limit"] == service["memswap_limit"] == 64 * 1024**2
        assert service["cap_drop"] == ["ALL"] and service["security_opt"] == ["no-new-privileges:true"]
        assert service["profiles"] == ["owner-approved-staging"]
        assert service["restart"] == "no"
        assert service["env_file"][0]["format"] == "raw"
        assert service["command"] == resolution["services"][name]["command"]
        assert all(mount["bind"]["create_host_path"] is False for mount in service["volumes"])
    images = [compose["services"][name]["image"] for name in ("business_api", "projection_job_executor", "diagnostics_retention")]
    assert len(set(images)) == 1
    assert compose["x-costflow"]["execution_supported"] is False
    assert compose["x-costflow"]["external_assertions_verified"] is False
    assert compose["x-costflow"]["detached_lifetime_and_controller_loss_not_qualified"] is True
    assert compose["x-costflow"]["multi_component_restore_requires_explicit_hash_bound_component_plan"] is True
    assert compose["x-costflow"]["owner_phase_barriers"] == [phase["id"] for phase in reference["startup_phases"]]


@pytest.mark.parametrize("scope,expected", [("database", {"db"}), ("application", mod.SERVICES - {"diagnostics_retention"})])
def test_startup_scope_omits_unaccepted_services_even_with_wildcard_profiles(reference, resolution, scope, expected):
    startup = resolution["startup"]
    startup["scope"] = scope
    startup["accepted_phases"].pop("retention_policy_approved")
    if scope == "database":
        startup["accepted_phases"] = {"preflight": "7" * 64}
    compose = _resolve(reference, resolution)
    assert set(compose["services"]) == expected
    assert all(set(s.get("depends_on", {})) <= expected for s in compose["services"].values())


def test_healthy_edges_preserve_manual_phase_acceptance_and_do_not_invent_worker_health(reference, resolution):
    services = _resolve(reference, resolution)["services"]
    assert services["auth"]["depends_on"] == {"db": {"condition": "service_healthy", "required": True}}
    assert set(services["kong"]["depends_on"]) == {"auth", "rest"}
    assert set(services["business_api"]["depends_on"]) == {"db", "auth", "rest", "kong"}
    assert set(services["projection_job_executor"]["depends_on"]) == {"db", "business_api"}
    for service in services.values():
        assert all(edge == {"condition": "service_healthy", "required": True} for edge in service.get("depends_on", {}).values())
    assert services["projection_job_executor"]["healthcheck"] == services["diagnostics_retention"]["healthcheck"] == {"disable": True}


def test_health_template_derives_candidates_without_claiming_image_verification(reference):
    template = mod.staging_resolution_template(reference, "1" * 64)
    for name, service in template["services"].items():
        if name in {"projection_job_executor", "diagnostics_retention"}:
            assert service["healthcheck"] is None
        else:
            assert service["healthcheck"]["test"][0] == "CMD"
            assert service["healthcheck"]["evidence_sha256"] is None
            if name in {"business_api", "admin_service", "ai_gateway"}:
                test = service["healthcheck"]["test"]
                assert test[1:3] == ["python", "-c"]
                assert repr(reference["services"][name]["health"]["http_path"]) in test[3]
                assert "timeout=3" in test[3]


@pytest.mark.parametrize("status,expected", [(200, 0), (503, 1)])
def test_derived_http_probe_rejects_failure_even_with_python_optimization(reference, status, expected):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status)
            self.end_headers()

        def log_message(self, *_args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            reference["services"]["business_api"]["health"]["port"] = server.server_port
            probe = mod.staging_resolution_template(reference, "1" * 64)["services"]["business_api"]["healthcheck"]["test"]
            result = subprocess.run([mod.sys.executable, *probe[2:]], capture_output=True, timeout=5,
                                    env={**os.environ, "PYTHONOPTIMIZE": "1"})
            assert result.returncode == expected and not result.stdout and not result.stderr
        finally:
            server.shutdown()
            thread.join(timeout=2)
            assert not thread.is_alive()


@pytest.mark.parametrize("mutation,code", [("missing_phase", "resolution_startup_phases"),
    ("wrong_target", "resolution_startup_identity"), ("wrong_reference", "resolution_startup_identity"),
    ("missing_evidence", "resolution_startup_evidence"), ("invalid_scope", "resolution_startup_identity"),
    ("unhashable_scope", "resolution_startup_identity"),
    ("shell_probe", "resolution_health_test"), ("unbounded_probe", "resolution_health_bounds"),
    ("bool_probe", "resolution_health_bounds"), ("unreviewed_probe", "resolution_health_evidence"),
    ("worker_probe", "resolution_worker_health")])
def test_startup_and_health_binding_rejects_unaccepted_or_unbounded_configuration(reference, resolution, mutation, code):
    startup, probe = resolution["startup"], resolution["services"]["db"]["healthcheck"]
    if mutation == "missing_phase":
        del startup["accepted_phases"]["application_schema_accepted"]
    elif mutation == "wrong_target":
        startup["target_fingerprint_sha256"] = "0" * 64
    elif mutation == "wrong_reference":
        startup["reference_sha256"] = "0" * 64
    elif mutation == "missing_evidence":
        startup["accepted_phases"]["pooler_metadata_accepted"] = None
    elif mutation == "invalid_scope":
        startup["scope"] = "all"
    elif mutation == "unhashable_scope":
        startup["scope"] = []
    elif mutation == "shell_probe":
        probe["test"][0] = "CMD-SHELL"
    elif mutation == "unbounded_probe":
        probe["retries"] = 11
    elif mutation == "bool_probe":
        probe["timeout_seconds"] = True
    elif mutation == "unreviewed_probe":
        probe["evidence_sha256"] = None
    elif mutation == "worker_probe":
        resolution["services"]["projection_job_executor"]["healthcheck"] = probe
    with pytest.raises(mod.ReferenceError, match=code):
        _resolve(reference, resolution)


@pytest.mark.parametrize("mutation,code", [
    ("extra_root", "resolution_fields"), ("missing_service", "resolution_services"),
    ("missing_image", "resolution_images"), ("floating_image", "resolution_image_identity"),
    ("wrong_platform", "resolution_image_identity"), ("reference_mismatch", "resolution_reference"),
    ("production", "resolution_target"), ("same_host", "resolution_distinct_target"),
    ("paid_target", "resolution_target"), ("arbitrary_compose", "resolution_service"),
    ("argv_control_character", "resolution_argv"), ("argv_hash", "resolution_argv_hash"),
    ("missing_env", "resolution_environment_inventory"), ("source_env", "resolution_target_path"),
    ("env_escape", "resolution_target_path"), ("env_not_target", "resolution_environment_inventory"),
    ("missing_mount", "resolution_required_mounts"), ("wrong_mount", "resolution_required_mount_target"),
    ("duplicate_mount_input", "resolution_duplicate_mount_input"), ("host_socket", "resolution_target_path"),
    ("unsafe_mount_target", "resolution_mount_target"), ("mount_write", "resolution_mount_access"),
    ("required_writable_mount_readonly", "resolution_mount_access"),
    ("writable_no_budget", "resolution_writable_budget"), ("writable_mount_no_budget", "resolution_writable_budget"),
    ("production_retention", "resolution_retention_target"), ("duplicate_retention_target", "resolution_retention_target"),
    ("missing_retention_env", "resolution_retention_environment"),
    ("bool_limit", "resolution_limits"),
    ("unknown_features", "resolution_unsupported_source_features"),
    ("bool_budget", "resolution_budget_number"), ("paid_budget", "resolution_existing_resource"),
    ("unknown_filesystem", "resolution_existing_resource"), ("cpu", "resolution_capacity_insufficient"),
    ("memory", "resolution_capacity_insufficient"), ("disk", "resolution_capacity_insufficient"),
    ("swap", "resolution_capacity_insufficient"), ("stale", "resolution_stale_capacity"),
    ("future", "resolution_stale_capacity"), ("naive_time", "resolution_stale_capacity"),
    ("nonstring_time", "resolution_observation_time"), ("omitted_disk_peak", "resolution_complete_budget"),
])
def test_resolution_rejects_incomplete_unsafe_or_unadmitted_binding(reference, resolution, mutation, code):
    target, services, budget = resolution["target"], resolution["services"], resolution["budget"]
    db, auth = services["db"], services["auth"]
    if mutation == "extra_root":
        resolution["secret"] = "SENTINEL_SECRET"
    elif mutation == "missing_service":
        del services["auth"]
    elif mutation == "missing_image":
        del resolution["images"]["auth_image"]
    elif mutation == "floating_image":
        resolution["images"]["auth_image"]["reference"] = "supabase/gotrue:latest"
    elif mutation == "wrong_platform":
        resolution["images"]["auth_image"]["platform"] = "linux/arm64"
    elif mutation == "reference_mismatch":
        resolution["reference_sha256"] = "0" * 64
    elif mutation == "production":
        target["environment"] = "production"
    elif mutation == "same_host":
        target["fingerprint_sha256"] = target["source_fingerprint_sha256"]
    elif mutation == "paid_target":
        target["existing_nonproduction_host"] = False
    elif mutation == "arbitrary_compose":
        auth["privileged"] = True
    elif mutation == "argv_control_character":
        auth["command"] = ["\x00SENTINEL_SECRET"]
    elif mutation == "argv_hash":
        auth["argv_sha256"] = "0" * 64
    elif mutation == "missing_env":
        auth["env_file"]["names"].remove("GOTRUE_DB_DATABASE_URL")
    elif mutation == "source_env":
        auth["env_file"]["path"] = "/opt/costflow/.env"
    elif mutation == "env_escape":
        auth["env_file"]["path"] = target["private_root"] + "/env/../source.env"
    elif mutation == "env_not_target":
        auth["env_file"]["target_only"] = False
    elif mutation == "missing_mount":
        db["mounts"].pop(0)
    elif mutation == "wrong_mount":
        db["mounts"][0]["target"] = "/wrong-pgdata"
    elif mutation == "duplicate_mount_input":
        mount = copy.deepcopy(db["mounts"][0])
        mount["target"] = "/second-pgdata"
        db["mounts"].append(mount)
    elif mutation == "host_socket":
        db["mounts"][0]["source"] = "/var/run/docker.sock"
    elif mutation == "unsafe_mount_target":
        db["mounts"][0]["target"] = "/run/docker.sock"
    elif mutation == "mount_write":
        services["supavisor"]["mounts"][0]["read_only"] = False
    elif mutation == "required_writable_mount_readonly":
        db["mounts"][0]["read_only"] = True
    elif mutation == "writable_no_budget":
        auth["read_only"] = False
    elif mutation == "writable_mount_no_budget":
        db["limits"]["writable_peak_bytes"] = 0
    elif mutation in {"production_retention", "duplicate_retention_target"}:
        retention = services["diagnostics_retention"]
        if mutation == "production_retention":
            retention["command"][-1] = "prod"
        else:
            retention["command"].append("--target=prod")
        retention["argv_sha256"] = _argv_hash(retention)
    elif mutation == "missing_retention_env":
        services["diagnostics_retention"]["env_file"]["names"].remove("PHASE9_STAGING_DB_DSN")
    elif mutation == "bool_limit":
        auth["limits"]["cpu_millicores"] = True
    elif mutation == "unknown_features":
        resolution["review"]["unsupported_source_features"] = ["host-network"]
    elif mutation == "bool_budget":
        budget["memory_available_bytes"] = True
    elif mutation == "paid_budget":
        budget["max_incremental_usd"] = 1
    elif mutation == "unknown_filesystem":
        budget["single_filesystem_verified"] = False
    elif mutation == "cpu":
        budget["cpu_allocation_millicores"] = 999
    elif mutation == "memory":
        budget["memory_available_bytes"] = 895 * 1024**2
    elif mutation == "disk":
        budget["root_available_bytes"] = 4 * 1024**3 - 1
    elif mutation == "swap":
        budget["swap_floor_bytes"] = 1
    elif mutation in {"stale", "future", "naive_time"}:
        timestamp = datetime.now(UTC) + timedelta(seconds={"stale": -301, "future": 120, "naive_time": 0}[mutation])
        budget["observed_at"] = timestamp.replace(tzinfo=None).isoformat() if mutation == "naive_time" else timestamp.isoformat()
    elif mutation == "nonstring_time":
        budget["observed_at"] = 123
    elif mutation == "omitted_disk_peak":
        auth.update(read_only=False)
        auth["limits"]["writable_peak_bytes"] = budget["additional_disk_peak_bytes"] + 1
    with pytest.raises(mod.ReferenceError, match=code) as raised:
        _resolve(reference, resolution)
    assert "SENTINEL_SECRET" not in str(raised.value)


def _private_json(tmp_path, value):
    tmp_path.chmod(0o700)
    path = tmp_path / "binding.json"
    raw = json.dumps(value).encode()
    path.write_bytes(raw)
    path.chmod(0o600)
    return path, hashlib.sha256(raw).hexdigest()


def test_private_binding_and_output_are_exclusive_and_hash_bound(tmp_path, reference, resolution):
    path, expected = _private_json(tmp_path, resolution)
    loaded = mod._private_record(path, expected)
    compose = _resolve(reference, loaded)
    output = tmp_path / "compose.json"
    written_sha = mod._write_private_compose(output, compose)
    assert output.stat().st_mode & 0o777 == 0o600
    assert hashlib.sha256(output.read_bytes()).hexdigest() == written_sha
    assert json.loads(output.read_bytes()) == compose
    with pytest.raises(FileExistsError):
        mod._write_private_compose(output, compose)
    assert hashlib.sha256(output.read_bytes()).hexdigest() == written_sha


@pytest.mark.parametrize("mutation,code", [("mode", "resolution_private_file"), ("directory", "resolution_private_directory"),
    ("symlink", "resolution_private_path"), ("hardlink", "resolution_private_file"), ("hash", "resolution_hash_mismatch"),
    ("oversize", "resolution_private_file"), ("empty", "resolution_private_file"), ("changed", "resolution_file_changed"),
    ("duplicate", "duplicate_json_key"), ("nan", "resolution_json")])
def test_private_binding_rejects_unsafe_identity_and_json(tmp_path, resolution, monkeypatch, mutation, code):
    path, expected = _private_json(tmp_path, resolution)
    if mutation == "mode":
        path.chmod(0o644)
    elif mutation == "directory":
        tmp_path.chmod(0o755)
    elif mutation == "symlink":
        link = tmp_path / "link.json"
        link.symlink_to(path)
        path = link
    elif mutation == "hardlink":
        os.link(path, tmp_path / "link.json")
    elif mutation == "hash":
        expected = "0" * 64
    elif mutation in {"oversize", "empty", "duplicate", "nan"}:
        raw = {"oversize": b"x" * (512 * 1024 + 1), "empty": b"", "duplicate": b'{"x":1,"x":2}', "nan": b'{"x":NaN}'}[mutation]
        path.write_bytes(raw)
        expected = hashlib.sha256(raw).hexdigest()
    elif mutation == "changed":
        original_read = mod.os.read
        def changing_read(fd, length):
            raw = original_read(fd, length)
            path.write_bytes(raw + b" ")
            return raw
        monkeypatch.setattr(mod.os, "read", changing_read)
    with pytest.raises(mod.ReferenceError, match=code):
        mod._private_record(path, expected)


def test_private_output_requires_existing_private_directory(tmp_path, reference, resolution):
    tmp_path.chmod(0o755)
    with pytest.raises(mod.ReferenceError, match="resolution_private_directory"):
        mod._write_private_compose(tmp_path / "compose.json", _resolve(reference, resolution))
    with pytest.raises(mod.ReferenceError, match="resolution_private_path"):
        mod._write_private_compose(ROOT / "should-never-exist.json", {})
    assert not (ROOT / "should-never-exist.json").exists()


@pytest.mark.parametrize("mode", ["input", "output"])
def test_private_io_binds_parent_chain_and_rejects_replacement(tmp_path, resolution, monkeypatch, mode):
    private = tmp_path / "accepted"
    private.mkdir(mode=0o700)
    path, expected = _private_json(private, resolution)
    moved = tmp_path / "preserved-owned-original"
    original_open = mod.os.open
    replaced = False
    def replacing_open(name, flags, *args, **kwargs):
        nonlocal replaced
        if name in {"binding.json", "compose.json"} and "dir_fd" in kwargs and not replaced:
            replaced = True
            private.rename(moved)
            private.mkdir(mode=0o700)
        return original_open(name, flags, *args, **kwargs)
    monkeypatch.setattr(mod.os, "open", replacing_open)
    with pytest.raises(mod.ReferenceError, match="resolution_parent_changed"):
        if mode == "input":
            mod._private_record(path, expected)
        else:
            mod._write_private_compose(private / "compose.json", {})
    assert not (private / "compose.json").exists()
    assert not (private / "binding.json").exists()
    if mode == "output":
        assert (moved / "compose.json").stat().st_mode & 0o777 == 0o600


def test_private_io_rejects_writable_ancestor_and_ancestor_symlink(tmp_path, resolution):
    ancestor = tmp_path / "unsafe"
    ancestor.mkdir(mode=0o777)
    ancestor.chmod(0o777)
    private = ancestor / "private"
    private.mkdir(mode=0o700)
    path, expected = _private_json(private, resolution)
    with pytest.raises(mod.ReferenceError, match="resolution_private_ancestor"):
        mod._private_record(path, expected)
    ancestor.chmod(0o700)
    alias = tmp_path / "ancestor-alias"
    alias.symlink_to(ancestor, target_is_directory=True)
    with pytest.raises(mod.ReferenceError, match="resolution_private_path"):
        mod._private_record(alias / "private" / path.name, expected)


def test_private_io_rejects_writable_root_directory(tmp_path, resolution, monkeypatch):
    path, expected = _private_json(tmp_path, resolution)
    root = Path("/").stat()
    original_fstat = mod.os.fstat
    def writable_root(fd):
        info = original_fstat(fd)
        if (info.st_dev, info.st_ino) == (root.st_dev, root.st_ino):
            fields = list(info)
            fields[0] |= 0o022
            return os.stat_result(fields)
        return info
    monkeypatch.setattr(mod.os, "fstat", writable_root)
    with pytest.raises(mod.ReferenceError, match="resolution_private_ancestor"):
        mod._private_record(path, expected)


def test_cli_resolves_private_metadata_without_reading_target_env_or_invoking_docker(tmp_path, reference, resolution, monkeypatch, capsys):
    path, expected = _private_json(tmp_path, resolution)
    output = tmp_path / "compose.json"
    monkeypatch.setattr(mod.sys, "argv", ["server_rebuild_reference.py", "--resolve-staging", str(path),
        "--expected-resolution-sha256", expected, "--compose-out", str(output)])
    assert mod.main() == 0
    report = json.loads(capsys.readouterr().out)
    assert report["resolved_staging_services"] == 10 and report["ready"] is False
    assert report["staging_resolution_sha256"] == expected
    assert "/srv/costflow" not in json.dumps(report)
    assert report["secret_values_read"] is False
    resolution["services"]["auth"]["privileged"] = True
    path.write_text(json.dumps(resolution))
    monkeypatch.setattr(mod.sys, "argv", ["server_rebuild_reference.py", "--resolve-staging", str(path),
        "--expected-resolution-sha256", hashlib.sha256(path.read_bytes()).hexdigest(), "--compose-out", str(tmp_path / "rejected.json")])
    assert mod.main() == 2
    assert not (tmp_path / "rejected.json").exists()
    assert json.loads(capsys.readouterr().err)["error_code"] == "resolution_service"


def test_compose_native_parser_accepts_generated_synthetic_config_without_daemon_or_environment_reads(tmp_path, reference, resolution):
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("Docker CLI/Compose parser unavailable; no daemon or image is needed")
    path = tmp_path / "synthetic-compose.json"
    path.write_text(json.dumps(_resolve(reference, resolution)))
    run = subprocess.run([docker, "compose", "--env-file", "/dev/null", "-f", str(path), "--profile", "*",
        "config", "--no-env-resolution", "--no-interpolate", "--format", "json"], check=False, capture_output=True,
        text=True, timeout=15, env={"PATH": "/usr/local/bin:/usr/bin:/bin"})
    assert run.returncode == 0, run.stderr
    parsed = json.loads(run.stdout)
    assert set(parsed["services"]) == mod.SERVICES
    assert parsed["networks"]["isolated"]["internal"] is True
    assert parsed["services"]["db"]["mem_limit"] == parsed["services"]["db"]["memswap_limit"]
    assert parsed["services"]["auth"]["env_file"][0]["format"] == "raw"


def test_resolver_escapes_effective_shell_argv_without_changing_hash_bound_input(reference, resolution):
    service = resolution["services"]["supavisor"]
    service["command"] = reference["services"]["supavisor"]["candidate_command"]
    service["entrypoint"] = ["/literal/$PATH/${HOME}/$$"]
    service["argv_sha256"] = _argv_hash(service)
    original = copy.deepcopy(resolution)
    rendered = _resolve(reference, resolution)["services"]["supavisor"]
    assert resolution == original
    assert rendered["command"] == [x.replace("$", "$$") for x in service["command"]]
    assert rendered["entrypoint"] == ["/literal/$$PATH/$${HOME}/$$$$"]
    assert '"$$(cat /etc/pooler/pooler.exs)"' in rendered["command"][-1]


@pytest.mark.parametrize("migration_rc,eval_rc,expected_rc", [(0, 0, 0), (7, 0, 7), (0, 9, 9)])
def test_native_compose_preserves_pooler_shell_and_stops_failed_stages(
        tmp_path, reference, resolution, migration_rc, eval_rc, expected_rc):
    """One cached Ubuntu shell fixture per case; not a Supavisor/DB migration."""
    image = os.environ.get("COSTFLOW_TEST_COMPOSE_IMAGE")
    if not image:
        pytest.skip("existing cached synthetic image not explicitly selected")
    assert "@sha256:" in image
    docker = shutil.which("docker")
    assert docker is not None
    environment = {"PATH": "/usr/local/bin:/usr/bin:/bin", "DOCKER_HOST": "unix:///var/run/docker.sock",
                   "POOLER_TENANT_ID": "HOST-MUST-NOT-BE-INTERPOLATED"}
    inspected = subprocess.run([docker, "image", "inspect", image], capture_output=True, text=True,
                               timeout=10, env=environment)
    assert inspected.returncode == 0, "selected cached image unavailable; no pull allowed"
    identity = json.loads(inspected.stdout)[0]
    assert image in identity["RepoDigests"] and identity["Architecture"] == "amd64" and identity["Os"] == "linux"
    service = resolution["services"]["supavisor"]
    service["command"] = reference["services"]["supavisor"]["candidate_command"]
    service["argv_sha256"] = _argv_hash(service)
    rendered = _resolve(reference, resolution)
    # Translate only this one service into the selected public shell fixture.
    # All ten canonical services are separately tested by the native parser.
    fixture = copy.deepcopy(rendered["services"]["supavisor"])
    project = "costflow-compose-shell-" + uuid.uuid4().hex[:12]
    fixture.update(image=image, user=f"{os.geteuid()}:{os.getegid()}", env_file=[], volumes=[],
                   network_mode="none", mem_limit=64 * 1024**2, memswap_limit=64 * 1024**2,
                   cpus=0.25, pids_limit=32, stop_grace_period="2s",
                   environment={"POOLER_TENANT_ID": "synthetic-target", "MIGRATION_RC": str(migration_rc),
                                "EVAL_RC": str(eval_rc)},
                   tmpfs=["/app:rw,exec,nosuid,size=1m,mode=1777", "/etc/pooler:rw,noexec,nosuid,size=1m,mode=1777"])
    fixture.pop("networks")
    fixture.pop("depends_on", None)  # This translates one isolated shell, not its DB dependency.
    bootstrap = r'''set -eu
mkdir -p /app/bin
printf '%s\n' '#!/bin/sh' 'printf "MIGRATE\n"; exit "${MIGRATION_RC:-0}"' > /app/bin/migrate
printf '%s\n' '#!/bin/sh' 'test "$1" = eval; printf "EVAL:%s:%s\n" "$2" "$POOLER_TENANT_ID"; exit "${EVAL_RC:-0}"' > /app/bin/supavisor
printf '%s\n' '#!/bin/sh' 'printf "SERVER\n"' > /app/bin/server
printf '%s' 'SYNTHETIC-POOLER-CONTENT' > /etc/pooler/pooler.exs
chmod 700 /app/bin/migrate /app/bin/supavisor /app/bin/server
exec "$@"
'''
    fixture["entrypoint"] = ["/usr/bin/timeout", "--signal=TERM", "--kill-after=2s", "20s",
                             "/bin/sh", "-c", bootstrap.replace("$", "$$"), "fixture"]
    path = tmp_path / "native-shell-compose.json"
    path.write_text(json.dumps({"name": project, "services": {"supavisor": fixture}}))
    path.chmod(0o600)
    command = [docker, "compose", "--env-file", "/dev/null", "-f", str(path), "run", "--no-deps",
               "--pull", "never", "--name", project, "-T", "supavisor"]
    list_owned = [docker, "container", "ls", "--all", "--filter", "name=^/" + project + "$", "--format", "{{.ID}}"]
    absent = subprocess.run(list_owned, capture_output=True, text=True, timeout=10, env=environment)
    assert absent.returncode == 0 and absent.stdout.strip() == ""
    observation = {"case": [migration_rc, eval_rc], "image_id": identity["Id"], "image_reference": image,
                   "supavisor_or_database_migrations_qualified": False}
    try:
        run = subprocess.run(command, capture_output=True, text=True, timeout=30, env=environment)
        observation.update(actual_returncode=run.returncode, stdout_lines=run.stdout.splitlines(),
                           stderr_bytes=len(run.stderr.encode()))
        assert run.returncode == expected_rc, run.stderr
        expected = ["MIGRATE"]
        if migration_rc == 0:
            expected.append("EVAL:SYNTHETIC-POOLER-CONTENT:synthetic-target")
            if eval_rc == 0:
                expected.append("SERVER")
        assert run.stdout.splitlines() == expected
        readback = subprocess.run([docker, "container", "inspect", project], capture_output=True,
                                 text=True, timeout=10, env=environment)
        assert readback.returncode == 0
        state = json.loads(readback.stdout)[0]
        assert state["Config"]["Cmd"] == service["command"]
        assert state["State"]["Running"] is False and state["State"]["ExitCode"] == expected_rc
        assert state["HostConfig"]["NetworkMode"] == "none" and state["HostConfig"]["ReadonlyRootfs"] is True
        assert state["HostConfig"]["Memory"] == state["HostConfig"]["MemorySwap"] == 64 * 1024**2
        assert state["Image"] == identity["Id"]
        assert state["HostConfig"]["NanoCpus"] == 250_000_000 and state["HostConfig"]["PidsLimit"] == 32
        assert state["HostConfig"]["CapDrop"] == ["ALL"]
        assert state["HostConfig"]["SecurityOpt"] == ["no-new-privileges:true"]
        assert state["HostConfig"]["Tmpfs"] == {
            "/app": "rw,exec,nosuid,size=1m,mode=1777", "/etc/pooler": "rw,noexec,nosuid,size=1m,mode=1777"}
        assert not state["HostConfig"]["Binds"] and not state["HostConfig"]["PortBindings"]
        observation.update(container_id=state["Id"], effective_command_matches=True,
                           read_only_root=True, network="none", memory_bytes=state["HostConfig"]["Memory"],
                           intrinsic_timeout_seconds=20, nano_cpus=state["HostConfig"]["NanoCpus"],
                           pids_limit=state["HostConfig"]["PidsLimit"], tmpfs=state["HostConfig"]["Tmpfs"],
                           cap_drop=state["HostConfig"]["CapDrop"], security_opt=state["HostConfig"]["SecurityOpt"])
    finally:
        readback = subprocess.run([docker, "container", "inspect", project], capture_output=True,
                                 text=True, timeout=10, env=environment)
        if readback.returncode == 0:
            state = json.loads(readback.stdout)[0]
            assert state["Config"]["Labels"]["com.docker.compose.project"] == project
            removed = subprocess.run([docker, "container", "rm", "--force", state["Id"]], capture_output=True,
                                     timeout=10, env=environment)
            assert removed.returncode == 0
        gone = subprocess.run(list_owned, capture_output=True, text=True, timeout=10, env=environment)
        assert gone.returncode == 0 and gone.stdout.strip() == ""
        observation["owned_container_absent"] = True
        observation["successful_filtered_absence_readback"] = True
        destination = os.environ.get("COSTFLOW_TEST_COMPOSE_EVIDENCE")
        if destination:
            with open(destination, "a", encoding="utf-8") as stream:
                stream.write(json.dumps(observation, sort_keys=True) + "\n")


@pytest.mark.parametrize("mode", ["delayed", "unhealthy", "exited"])
def test_native_compose_waits_for_health_and_blocks_dependents_on_failure(
        tmp_path, reference, resolution, mode):
    """Cached shell probes exercise Compose ordering; no vendor/application startup."""
    image = os.environ.get("COSTFLOW_TEST_COMPOSE_IMAGE")
    if not image:
        pytest.skip("existing cached synthetic image not explicitly selected")
    assert "@sha256:" in image
    docker = shutil.which("docker")
    assert docker is not None
    environment = {"PATH": "/usr/local/bin:/usr/bin:/bin", "DOCKER_HOST": "unix:///var/run/docker.sock"}
    def invoke(argv, timeout=15):
        return subprocess.run([docker, *argv], capture_output=True, text=True, timeout=timeout, env=environment)
    identity = invoke(["image", "inspect", image])
    assert identity.returncode == 0, "selected cached image unavailable; no pull allowed"
    identity = json.loads(identity.stdout)[0]
    assert image in identity["RepoDigests"] and identity["Architecture"] == "amd64"
    generated = _resolve(reference, resolution)
    project = "costflow-compose-health-" + uuid.uuid4().hex[:12]
    services = {name: copy.deepcopy(generated["services"][name]) for name in ("db", "auth")}
    for service in services.values():
        service.update(image=image, user=f"{os.geteuid()}:{os.getegid()}", env_file=[], volumes=[],
            network_mode="none", mem_limit=64 * 1024**2, memswap_limit=64 * 1024**2,
            cpus=0.25, pids_limit=32, stop_grace_period="2s",
            entrypoint=["/usr/bin/timeout", "--signal=TERM", "--kill-after=2s", "20s"],
            command=["/bin/sh", "-c", "sleep 18"],
            healthcheck={"test": ["CMD", "/bin/true"], "interval": "1s", "timeout": "1s", "retries": 3})
        service.pop("networks")
    services["db"]["tmpfs"] = ["/ready:rw,noexec,nosuid,size=1m,mode=1777"]
    services["db"]["healthcheck"]["test"] = ["CMD", "/usr/bin/test", "-f", "/ready/accepted"]
    if mode == "delayed":
        services["db"]["command"][-1] = "sleep 2; touch /ready/accepted; sleep 16"
    elif mode == "exited":
        services["db"]["command"][-1] = "exit 7"
    path = tmp_path / "native-health-compose.json"
    path.write_text(json.dumps({"name": project, "services": services}))
    path.chmod(0o600)
    select = ["container", "ls", "--all", "--filter", "label=com.docker.compose.project=" + project,
              "--format", "{{.ID}}"]
    before = invoke(select)
    assert before.returncode == 0 and not before.stdout.strip()
    observation = {"case": mode, "image_reference": image, "image_id": identity["Id"],
                   "vendor_health_or_application_readiness_qualified": False}
    states = []
    try:
        run = invoke(["compose", "--env-file", "/dev/null", "-f", str(path),
                      "--profile", "owner-approved-staging", "up", "-d", "--pull", "never",
                      "--wait", "--wait-timeout", "8"], timeout=20)
        listed = invoke(select)
        assert listed.returncode == 0 and listed.stdout.strip()
        inspected = invoke(["container", "inspect", *listed.stdout.split()])
        assert inspected.returncode == 0
        states = json.loads(inspected.stdout)
        by_service = {state["Config"]["Labels"]["com.docker.compose.service"]: state for state in states}
        assert set(by_service) <= {"db", "auth"} and "db" in by_service
        for state in states:
            assert state["Config"]["Labels"]["com.docker.compose.project"] == project
            assert state["Image"] == identity["Id"]
            assert state["HostConfig"]["NetworkMode"] == "none" and not state["HostConfig"]["PortBindings"]
            assert state["HostConfig"]["Memory"] == state["HostConfig"]["MemorySwap"] == 64 * 1024**2
            assert state["HostConfig"]["ReadonlyRootfs"] is True and not state["HostConfig"]["Binds"]
        db = by_service["db"]["State"]
        if mode == "delayed":
            assert run.returncode == 0 and db["Health"]["Status"] == "healthy"
            auth = by_service["auth"]["State"]
            first_healthy = next(row["End"] for row in db["Health"]["Log"] if row["ExitCode"] == 0)
            assert auth["Running"] and auth["Health"]["Status"] == "healthy"
            assert datetime.fromisoformat(auth["StartedAt"]) >= datetime.fromisoformat(first_healthy)
            observation.update(dependent_started_after_healthy=True)
        else:
            assert run.returncode != 0
            if "auth" in by_service:
                auth = by_service["auth"]["State"]
                assert not auth["Running"] and auth["StartedAt"].startswith("0001-")
            assert db["Health"]["Status"] == "unhealthy" if mode == "unhealthy" else db["ExitCode"] == 7
            observation.update(dependent_never_started=True)
        observation.update(actual_returncode=run.returncode,
                           container_ids=[state["Id"] for state in states], intrinsic_timeout_seconds=20)
    finally:
        listed = invoke(select)
        assert listed.returncode == 0
        if listed.stdout.strip():
            inspected = invoke(["container", "inspect", *listed.stdout.split()])
            assert inspected.returncode == 0
            owned = json.loads(inspected.stdout)
            assert all(state["Config"]["Labels"]["com.docker.compose.project"] == project
                       and state["Image"] == identity["Id"] for state in owned)
            removed = invoke(["container", "rm", "--force", *[state["Id"] for state in owned]])
            assert removed.returncode == 0
        gone = invoke(select)
        assert gone.returncode == 0 and not gone.stdout.strip()
        observation["owned_container_absent"] = True
        destination = os.environ.get("COSTFLOW_TEST_COMPOSE_EVIDENCE")
        if destination:
            with open(destination, "a", encoding="utf-8") as stream:
                stream.write(json.dumps(observation, sort_keys=True) + "\n")
