from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path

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
    assert backup["default_upload_failure_blocks_success"] is False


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
    assert not modules.intersection({"os", "subprocess", "socket", "urllib", "requests", "psycopg"})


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
