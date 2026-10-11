"""Offline worksheet contracts; no production transfer, Docker or DB."""
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from scripts import phase9_local_dump_restore as mod

MIB = 1024**2


@pytest.fixture
def resource_request():
    return dict(schema="costflow.single_db_resource_request.v1", metadata_sha256="a" * 64,
        source_bytes=174699150, source_present_on_target=True, observed_at=datetime.now(UTC).isoformat(),
        memory_available_bytes=1774362624, root_available_bytes=13866549248, swap_free_bytes=204800,
        swap_free_floor_bytes=0, production_memory_reserve_bytes=1024 * MIB,
        production_root_reserve_bytes=8 * 1024**3, helper_memory_reserve_bytes=128 * MIB,
        maximum_decoded_bytes=4 * 1024**3, decoded_bytes=None, postgres_memory_mib=512,
        pgdata_tmpfs_mib=256, heap_bytes=None, wal_bytes=None, index_bytes=None, temp_bytes=None)


def test_metadata_length_does_not_infer_decoded_or_pgdata(resource_request):
    plan = mod.single_db_resource_plan(resource_request)
    assert plan["source_object_bytes"] == 174699150
    assert plan["source_added_to_root_bytes"] == 0
    assert plan["combined_pgdata_peak_bytes"] is plan["decoded_bytes"] is None
    assert plan["resource_blockers"] == ["decoded_length_unmeasured", "heap_wal_index_temp_peaks_unmeasured"]
    assert plan["restore_admitted"] is plan["transfer_performed"] is plan["execution_performed"] is False
    assert plan["tmpfs_is_inside_postgres_cap"] is True and plan["tmpfs_counted_as_root_disk"] is False
    assert plan["phases"]["restore_one_db_and_read_only_oracles"]["memory_required_with_production_reserve_bytes"] == 1744830464
    assert plan["phases"]["decode_existing_private_source"]["additional_root_peak_bytes"] == 4 * 1024**3 + 4 * MIB


def test_absent_source_adds_exact_object_bytes_without_authorizing_retrieval(resource_request):
    resident = mod.single_db_resource_plan(resource_request)
    resource_request["source_present_on_target"] = False
    absent = mod.single_db_resource_plan(resource_request)
    for name, phase in resident["phases"].items():
        assert absent["phases"][name]["additional_root_peak_bytes"] - phase["additional_root_peak_bytes"] == 174699150
    assert absent["transfer_performed"] is False and absent["restore_admitted"] is False


def test_larger_pg_cap_exceeds_historical_memory(resource_request):
    resource_request.update(postgres_memory_mib=768, pgdata_tmpfs_mib=512)
    plan = mod.single_db_resource_plan(resource_request)
    assert not plan["phases"]["restore_one_db_and_read_only_oracles"]["fits_observed_memory"]
    assert "phase_exceeds_selected_production_reserve" in plan["resource_blockers"]


def test_each_measured_pgdata_component_counts_once(resource_request):
    resource_request.update(decoded_bytes=300 * MIB, heap_bytes=100 * MIB, wal_bytes=32 * MIB,
                   index_bytes=50 * MIB, temp_bytes=10 * MIB)
    plan = mod.single_db_resource_plan(resource_request)
    assert plan["combined_pgdata_peak_bytes"] == 192 * MIB
    assert plan["resource_blockers"] == []
    assert plan["phases"]["restore_one_db_and_read_only_oracles"]["additional_root_peak_bytes"] == 304 * MIB
    assert plan["restore_admitted"] is False  # Resource arithmetic is never authority/coverage.
    resource_request["index_bytes"] = 200 * MIB
    assert "pgdata_peak_exceeds_retained_tmpfs_cap" in mod.single_db_resource_plan(resource_request)["resource_blockers"]


def test_stale_observation_and_swap_floor_are_separate_blockers(resource_request):
    resource_request["observed_at"] = (datetime.now(UTC) - timedelta(seconds=301)).isoformat()
    resource_request["swap_free_floor_bytes"] = MIB
    plan = mod.single_db_resource_plan(resource_request)
    assert "fresh_owner_resource_observation_required" in plan["resource_blockers"]
    assert "swap_below_owner_selected_floor" in plan["resource_blockers"]


@pytest.mark.parametrize("change", [
    {"source_bytes": True}, {"source_present_on_target": "yes"}, {"maximum_decoded_bytes": 4 * 1024**3 + 1},
    {"postgres_memory_mib": 256}, {"pgdata_tmpfs_mib": 513}, {"pgdata_tmpfs_mib": 512},
    {"helper_memory_reserve_bytes": 127 * MIB}, {"production_memory_reserve_bytes": 0},
    {"decoded_bytes": 4 * 1024**3 + 1}, {"metadata_sha256": "not-a-hash"}, {"unexpected": "not-closed"},
])
def test_retained_bounds_and_closed_input_cannot_be_relaxed(resource_request, change):
    record = deepcopy(resource_request)
    record.update(change)
    with pytest.raises(mod.RestoreFailure):
        mod.single_db_resource_plan(record)


def test_offline_cli_never_connects_or_starts_runtime(monkeypatch, tmp_path, resource_request):
    import hashlib
    import io
    import json
    source = tmp_path / "private-request.json"
    raw = (json.dumps(resource_request) + "\n").encode()
    source.write_bytes(raw)
    source.chmod(0o600)
    def forbidden(*a, **k):
        pytest.fail("resource worksheet reached runtime")
    monkeypatch.setattr(mod.subprocess, "run", forbidden)
    output = io.StringIO()
    code = mod.main(["--single-db-resource-plan", "--request-json", str(source),
                     "--expected-request-sha256", hashlib.sha256(raw).hexdigest()], stdout=output)
    result = json.loads(output.getvalue())
    assert code == 0 and result["execution_performed"] is result["restore_admitted"] is False
    output = io.StringIO()
    assert mod.main(["--single-db-resource-plan", "--request-json", str(source),
                    "--expected-request-sha256", "0" * 64], stdout=output) == 2


def test_incomplete_checked_in_template_produces_blocked_math_without_defaults():
    import json
    template = mod.ROOT / "deployment/server-reference/single-db.resource.template.json"
    plan = mod.single_db_resource_plan(json.loads(template.read_bytes()))
    assert plan["source_object_bytes"] is None
    assert plan["resource_plan_status"] == "blocked"
    assert plan["source_added_to_root_bytes"] is None
    assert plan["postgres_cgroup_cap_bytes"] is plan["pgdata_tmpfs_cap_bytes"] is None
    assert "source_present_on_target" in plan["missing_inputs"]
    assert "source_bytes" in plan["missing_inputs"]
    for phase in plan["phases"].values():
        assert phase["fits_observed_root"] is phase["fits_observed_memory"] is None
        assert phase["root_required_with_production_reserve_bytes"] is None
        assert phase["memory_required_with_production_reserve_bytes"] is None
    assert plan["restore_admitted"] is plan["execution_performed"] is plan["transfer_performed"] is False


@pytest.mark.parametrize("field", [
    "metadata_sha256", "source_bytes", "source_present_on_target", "observed_at",
    "memory_available_bytes", "root_available_bytes", "swap_free_bytes", "swap_free_floor_bytes",
    "production_memory_reserve_bytes", "production_root_reserve_bytes", "helper_memory_reserve_bytes",
    "maximum_decoded_bytes", "postgres_memory_mib", "pgdata_tmpfs_mib",
])
def test_one_unknown_required_input_blocks_otherwise_fitting_plan(resource_request, field):
    resource_request.update(decoded_bytes=300*MIB, heap_bytes=128*MIB, wal_bytes=32*MIB,
                            index_bytes=16*MIB, temp_bytes=16*MIB)
    assert mod.single_db_resource_plan(resource_request)["resource_blockers"] == []
    resource_request[field] = None
    plan = mod.single_db_resource_plan(resource_request)
    assert plan["resource_plan_status"] == "blocked"
    assert field in plan["missing_inputs"] and "resource_inputs_missing" in plan["resource_blockers"]
    assert plan["restore_admitted"] is False
    if field == "production_memory_reserve_bytes":
        assert all(p["fits_observed_memory"] is None for p in plan["phases"].values())
    if field == "production_root_reserve_bytes":
        assert all(p["fits_observed_root"] is None for p in plan["phases"].values())


def test_aggregate_diagnostic_does_not_supply_independent_oracle_or_component_budget(resource_request):
    resource_request["decoded_bytes"] = 300 * MIB
    plan = mod.single_db_resource_plan(resource_request)
    assert plan["diagnostic_verification_scope"] == "aggregate_counts_only_without_restore_components"
    assert plan["independent_oracle_entry"] == "--same-host-diagnostic --restore-components"
    bare = plan["phases"]["restore_one_db_and_read_only_oracles"]["additional_root_peak_bytes"]
    assert plan["component_minimum_additional_root_bytes"] == bare + 16 * MIB
    assert plan["component_extra_artifacts_and_file_tmpfs_budgeted"] is False
    assert plan["source_daily_eligibility_verified"] is False


def test_incomplete_cli_cannot_probe_runtime_or_turn_null_into_authority(monkeypatch, tmp_path):
    import hashlib
    import io
    import json
    raw = (mod.ROOT / "deployment/server-reference/single-db.resource.template.json").read_bytes()
    source = tmp_path / "incomplete.json"
    source.write_bytes(raw)
    source.chmod(0o600)
    def forbidden(*args, **kwargs):
        pytest.fail("incomplete worksheet probed a runtime")
    monkeypatch.setattr(mod.subprocess, "run", forbidden)
    monkeypatch.setattr(mod, "_diagnostic_capacity", forbidden)
    output = io.StringIO()
    assert mod.main(["--single-db-resource-plan", "--request-json", str(source),
                     "--expected-request-sha256", hashlib.sha256(raw).hexdigest()], stdout=output) == 0
    plan = json.loads(output.getvalue())
    assert plan["resource_plan_status"] == "blocked" and plan["observed_resource_numbers_fresh"] is False
    assert plan["restore_admitted"] is False and plan["execution_performed"] is False
