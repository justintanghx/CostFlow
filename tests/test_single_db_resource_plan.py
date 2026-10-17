"""Offline worksheet contracts; no production transfer, Docker or DB."""
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from scripts import phase9_local_dump_restore as mod

MIB = 1024**2
GIB = 1024**3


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
    assert plan["source_object_bytes"] == 174699150
    assert plan["resource_plan_status"] == "blocked"
    assert plan["source_added_to_root_bytes"] is None
    assert plan["postgres_cgroup_cap_bytes"] is plan["pgdata_tmpfs_cap_bytes"] is None
    assert "source_present_on_target" in plan["missing_inputs"]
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


@pytest.fixture
def cloud_resource_request(resource_request):
    """Known source observations plus selected test budgets, not measured peaks."""
    record = deepcopy(resource_request)
    record.update(resource_profile="cloud_disk_v1", source_bytes=174770406,
                  source_present_on_target=False, decoded_bytes=5000548963,
                  maximum_decoded_bytes=5 * GIB, memory_available_bytes=18183372800,
                  root_available_bytes=None, swap_free_bytes=0, swap_free_floor_bytes=0,
                  postgres_memory_mib=2048, pgdata_tmpfs_mib=0,
                  helper_memory_reserve_bytes=5 * GIB,
                  production_memory_reserve_bytes=4 * GIB, production_root_reserve_bytes=4 * GIB)
    record["cloud_disk"] = dict(
        volume_binding_reference="task-owned-volume-observation", volume_available_bytes=32028762112,
        memory_limit_bytes=16 * GIB, memory_current_bytes=128 * MIB,
        pgdata_budget_bytes=12 * GIB, wal_budget_bytes=2 * GIB, temp_budget_bytes=2 * GIB,
        image_peak_budget_bytes=2 * GIB, log_budget_bytes=64 * MIB,
        disk_enforcement="reserve_watch_only",
        source_sizes=dict(observed_at="2026-10-13T14:50:41.526284Z",
                          database_bytes=4273419055, heap_toast_bytes=3681263616,
                          index_bytes=578265088, largest_table_bytes=2692620288,
                          largest_index_bytes=340205568))
    observed = record["observed_at"]
    observation = dict(binding_reference="unit-only-physical-filesystem-evidence", observed_at=observed,
                       available_bytes=64 * GIB, reserve_bytes=4 * GIB)
    methods = dict(pgdata_budget_bytes="restore_peak_envelope", maximum_decoded_bytes="bounded_decode_cap",
                   image_peak_budget_bytes="additional_image_storage_envelope", log_budget_bytes="bounded_log_envelope",
                   helper_memory_reserve_bytes="concurrent_process_envelope",
                   production_memory_reserve_bytes="owner_selected_reserve", production_root_reserve_bytes="owner_selected_reserve")
    record["cloud_disk"]["capacity"] = dict(schema="costflow.cloud_disk_capacity.v2",
        placements=dict(source_input="scratch-fs", controller_scratch="scratch-fs",
                        docker_data="docker-fs", docker_images="image-fs"),
        filesystems={identity: dict(observation, binding_reference="unit-only-" + identity,
                                   windows_host_id=host, backing_reference="unit-only-vhdx-binding-" + identity)
                     for identity, host in (("scratch-fs", "host-D"), ("docker-fs", "host-C"), ("image-fs", "host-C"))},
        windows_hosts={identity: dict(observation, binding_reference="unit-only-" + identity) for identity in ("host-C", "host-D")},
        budget_basis={key: dict(selected_bytes=record.get(key, record["cloud_disk"].get(key)),
                               reference="unit-only-budget-evidence-" + key, evidence_sha256="b" * 64,
                               source_metadata_sha256=record["metadata_sha256"], method=method)
                      for key, method in methods.items()},
        phase_memory={name: dict(controller_bytes=256 * MIB, client_bytes=2 * GIB, concurrent_clients=2,
                                 probe_bytes=64 * MIB, other_helper_bytes=256 * MIB,
                                 postgres_bytes=2 * GIB if name == "restore_one_db_and_read_only_oracles" else 0,
                                 reference="unit-only-concurrency-evidence", evidence_sha256="c" * 64)
                      for name in ("retrieve_if_separately_authorized", "decode_existing_private_source",
                                   "restore_one_db_and_read_only_oracles")})
    return record


def test_cloud_known_dump_can_be_budgeted_without_pretending_peaks_are_measured(cloud_resource_request):
    before = deepcopy(cloud_resource_request)
    plan = mod.single_db_resource_plan(cloud_resource_request)
    assert cloud_resource_request == before
    assert plan["resource_plan_status"] == "arithmetic_complete_not_admitted"
    assert plan["resource_blockers"] == []
    assert plan["decoded_bytes"] == 5000548963 and plan["maximum_decoded_bytes"] == 5 * GIB
    assert plan["combined_pgdata_peak_bytes"] is None
    assert plan["unmeasured_restore_peaks"] == ["heap_bytes", "index_bytes", "temp_bytes", "wal_bytes"]
    assert plan["source_sizes"]["heap_toast_bytes"] == 3681263616
    assert plan["source_storage_reference_bytes"] == 4273419055
    assert plan["source_sizes_match_dump_snapshot"] is plan["source_sizes_are_restore_oracle"] is False
    assert plan["effective_memory_available_bytes"] == 16 * GIB - 128 * MIB
    assert plan["proposed_runtime_limits"]["swap_bytes"] == 0
    for field in ("ready", "execution_supported", "restore_admitted", "transfer_performed",
                  "execution_performed", "runtime_limits_enforced", "owned_failure_cleanup_verified",
                  "aggregate_disk_hard_quota_verified", "volume_binding_verified"):
        assert plan[field] is False
    assert plan["reserve_watch_stop_overshoot_possible"] is True


def test_cloud_selection_does_not_relax_retained_four_gib_limit(resource_request):
    resource_request.update(decoded_bytes=4 * GIB, heap_bytes=100 * MIB,
                            wal_bytes=32 * MIB, index_bytes=50 * MIB, temp_bytes=10 * MIB)
    plan = mod.single_db_resource_plan(resource_request)
    assert plan["resource_plan_status"] == "arithmetic_complete_not_admitted"
    assert plan["ready"] is plan["execution_supported"] is False
    for decoded in (4 * GIB + 1, 5000548963):
        resource_request["decoded_bytes"] = decoded
        with pytest.raises(mod.RestoreFailure, match="single_db_retained_limits_rejected"):
            mod.single_db_resource_plan(resource_request)


def test_cloud_split_domains_count_pgdata_wal_temp_and_source_once(cloud_resource_request):
    plan = mod.single_db_resource_plan(cloud_resource_request)
    phase = plan["phases"]["restore_one_db_and_read_only_oracles"]
    domains = phase["filesystem_budgets"]
    assert domains["scratch-fs"]["additional_bytes"] == 174770406 + 5000548963 + 4 * MIB
    assert domains["docker-fs"]["additional_bytes"] == 12 * GIB + 64 * MIB
    assert domains["image-fs"]["additional_bytes"] == 2 * GIB
    assert domains["docker-fs"]["required_with_reserve_bytes"] == 16 * GIB + 64 * MIB
    host = phase["windows_host_budgets"]["host-C"]
    assert host["additional_growth_bytes"] == 14 * GIB + 64 * MIB
    assert host["required_with_reserve_bytes"] == 18 * GIB + 64 * MIB
    cloud_resource_request["cloud_disk"]["wal_budget_bytes"] = 3 * GIB
    changed = mod.single_db_resource_plan(cloud_resource_request)
    assert changed["phases"] == plan["phases"]  # WAL is a subset of the unchanged PGDATA allowance.
    cloud_resource_request["source_present_on_target"] = True
    resident = mod.single_db_resource_plan(cloud_resource_request)
    for name in plan["phases"]:
        assert (plan["phases"][name]["filesystem_budgets"]["scratch-fs"]["additional_bytes"]
                - resident["phases"][name]["filesystem_budgets"]["scratch-fs"]["additional_bytes"]) == 174770406


@pytest.mark.parametrize("field", [
    "memory_limit_bytes", "memory_current_bytes",
    "pgdata_budget_bytes", "wal_budget_bytes", "temp_budget_bytes", "image_peak_budget_bytes",
    "log_budget_bytes", "disk_enforcement",
])
def test_cloud_unknown_required_budget_remains_blocked(cloud_resource_request, field):
    cloud_resource_request["cloud_disk"][field] = None
    plan = mod.single_db_resource_plan(cloud_resource_request)
    assert plan["resource_plan_status"] == "blocked"
    assert "cloud_disk." + field in plan["missing_inputs"]
    assert "resource_inputs_missing" in plan["resource_blockers"]
    assert plan["ready"] is plan["execution_supported"] is False


@pytest.mark.parametrize("location,field,value", [
    ("request", "resource_profile", "cloud_disk_v2"),
    ("request", "maximum_decoded_bytes", 5 * GIB + 1),
    ("request", "maximum_decoded_bytes", 4 * GIB),
    ("request", "decoded_bytes", True),
    ("request", "decoded_bytes", 0),
    ("request", "postgres_memory_mib", 4097),
    ("request", "pgdata_tmpfs_mib", 128),
    ("request", "swap_free_floor_bytes", 1),
    ("disk", "pgdata_budget_bytes", -1),
    ("disk", "wal_budget_bytes", 12 * GIB),
    ("disk", "memory_current_bytes", 16 * GIB + 1),
    ("disk", "volume_available_bytes", 1.5),
    ("disk", "disk_enforcement", "hard_quota"),
    ("disk", "unexpected", 1),
    ("source", "heap_toast_bytes", True),
])
def test_cloud_illegal_or_unsupported_inputs_are_rejected(cloud_resource_request, location, field, value):
    target = {"request": cloud_resource_request, "disk": cloud_resource_request["cloud_disk"],
              "source": cloud_resource_request["cloud_disk"]["source_sizes"]}[location]
    target[field] = value
    with pytest.raises(mod.RestoreFailure):
        mod.single_db_resource_plan(cloud_resource_request)


def test_cloud_disk_reserve_is_required_at_the_exact_capacity_boundary(cloud_resource_request):
    required = mod.single_db_resource_plan(cloud_resource_request)["phases"]["restore_one_db_and_read_only_oracles"]["filesystem_budgets"]["docker-fs"]["required_with_reserve_bytes"]
    cloud_resource_request["cloud_disk"]["capacity"]["filesystems"]["docker-fs"]["available_bytes"] = required
    assert mod.single_db_resource_plan(cloud_resource_request)["resource_plan_status"] == "arithmetic_complete_not_admitted"
    cloud_resource_request["cloud_disk"]["capacity"]["filesystems"]["docker-fs"]["available_bytes"] -= 1
    plan = mod.single_db_resource_plan(cloud_resource_request)
    assert "phase_exceeds_selected_target_reserve" in plan["resource_blockers"]
    assert plan["ready"] is plan["execution_supported"] is False


def test_cloud_cgroup_usage_and_source_sizes_can_block_fitting_host_numbers(cloud_resource_request):
    cloud_resource_request["cloud_disk"]["memory_current_bytes"] = 16 * GIB
    plan = mod.single_db_resource_plan(cloud_resource_request)
    assert plan["effective_memory_available_bytes"] == 0
    assert "phase_exceeds_selected_target_reserve" in plan["resource_blockers"]
    cloud_resource_request["cloud_disk"]["memory_current_bytes"] = 128 * MIB
    cloud_resource_request["cloud_disk"]["pgdata_budget_bytes"] = 6 * GIB
    cloud_resource_request["cloud_disk"]["capacity"]["budget_basis"]["pgdata_budget_bytes"]["selected_bytes"] = 6 * GIB
    plan = mod.single_db_resource_plan(cloud_resource_request)
    assert "source_sizes_exceed_selected_pgdata_budget" in plan["resource_blockers"]


def test_cloud_observed_peaks_feed_back_into_the_selected_budget(cloud_resource_request):
    cloud_resource_request["wal_bytes"] = 2 * GIB + 1
    plan = mod.single_db_resource_plan(cloud_resource_request)
    assert "observed_components_exceed_selected_budget" in plan["resource_blockers"]
    assert plan["combined_pgdata_peak_bytes"] is None


def test_cloud_partial_source_sizes_do_not_discard_a_known_database_size(cloud_resource_request):
    cloud_resource_request["cloud_disk"]["source_sizes"]["index_bytes"] = None
    cloud_resource_request["cloud_disk"]["pgdata_budget_bytes"] = 6 * GIB
    cloud_resource_request["cloud_disk"]["capacity"]["budget_basis"]["pgdata_budget_bytes"]["selected_bytes"] = 6 * GIB
    plan = mod.single_db_resource_plan(cloud_resource_request)
    assert plan["source_storage_reference_bytes"] == 4273419055
    assert "source_sizes_exceed_selected_pgdata_budget" in plan["resource_blockers"]


def test_cloud_stale_target_observation_blocks_declared_fitting_budgets(cloud_resource_request):
    cloud_resource_request["observed_at"] = (datetime.now(UTC) - timedelta(seconds=301)).isoformat()
    plan = mod.single_db_resource_plan(cloud_resource_request)
    assert "fresh_owner_resource_observation_required" in plan["resource_blockers"]
    assert plan["ready"] is plan["execution_supported"] is False


def test_cloud_cli_is_offline_and_never_grants_execution(monkeypatch, tmp_path, cloud_resource_request):
    import hashlib
    import io
    import json

    def forbidden(*args, **kwargs):
        pytest.fail("cloud resource worksheet reached runtime")

    monkeypatch.setattr(mod.subprocess, "run", forbidden)
    monkeypatch.setattr(mod.subprocess, "Popen", forbidden)
    monkeypatch.setattr(mod, "_diagnostic_capacity", forbidden)
    source = tmp_path / "cloud-request.json"
    raw = (json.dumps(cloud_resource_request) + "\n").encode()
    source.write_bytes(raw)
    source.chmod(0o600)
    output = io.StringIO()
    assert mod.main(["--single-db-resource-plan", "--request-json", str(source),
                     "--expected-request-sha256", hashlib.sha256(raw).hexdigest()], stdout=output) == 0
    plan = json.loads(output.getvalue())
    assert plan["resource_plan_status"] == "arithmetic_complete_not_admitted"
    assert plan["ready"] is plan["execution_supported"] is plan["execution_performed"] is False
    output = io.StringIO()
    assert mod.main(["--single-db-resource-plan", "--request-json", str(source),
                     "--expected-request-sha256", "0" * 64], stdout=output) == 2
    rejected = json.loads(output.getvalue())
    assert rejected["ready"] is rejected["execution_supported"] is rejected["execution_performed"] is False


def test_legacy_single_volume_never_proves_new_capacity_domains(cloud_resource_request):
    del cloud_resource_request["cloud_disk"]["capacity"]
    cloud_resource_request["cloud_disk"]["volume_available_bytes"] = 2**60
    plan = mod.single_db_resource_plan(cloud_resource_request)
    assert plan["resource_plan_status"] == "blocked"
    assert "storage_domains_and_budget_basis_required" in plan["resource_blockers"]
    assert plan["legacy_volume_available_bytes_used_for_capacity"] is False
    assert plan["phases"] == {}


def test_legacy_volume_and_root_numbers_cannot_override_bound_domains(cloud_resource_request):
    before = mod.single_db_resource_plan(cloud_resource_request)
    cloud_resource_request["cloud_disk"].update(volume_available_bytes=None, volume_binding_reference=None)
    cloud_resource_request["root_available_bytes"] = 0
    after = mod.single_db_resource_plan(cloud_resource_request)
    assert after["resource_plan_status"] == "arithmetic_complete_not_admitted"
    assert after["phases"] == before["phases"]


def test_same_filesystem_and_same_windows_host_are_counted_once(cloud_resource_request):
    capacity = cloud_resource_request["cloud_disk"]["capacity"]
    capacity["placements"] = dict.fromkeys(capacity["placements"], "scratch-fs")
    capacity["filesystems"] = {"scratch-fs": capacity["filesystems"]["scratch-fs"]}
    capacity["windows_hosts"] = {"host-D": capacity["windows_hosts"]["host-D"]}
    plan = mod.single_db_resource_plan(cloud_resource_request)
    phase = plan["phases"]["restore_one_db_and_read_only_oracles"]
    expected = 174770406 + 5000548963 + 14 * GIB + 68 * MIB
    logical = phase["filesystem_budgets"]["scratch-fs"]
    host = phase["windows_host_budgets"]["host-D"]
    assert logical["additional_bytes"] == host["additional_growth_bytes"] == expected
    assert logical["required_with_reserve_bytes"] == host["required_with_reserve_bytes"] == expected + 4 * GIB
    assert plan["resource_plan_status"] == "arithmetic_complete_not_admitted"


def test_two_vhdx_on_one_host_do_not_each_receive_the_hosts_free_capacity(cloud_resource_request):
    capacity = cloud_resource_request["cloud_disk"]["capacity"]
    for item in capacity["filesystems"].values():
        item["windows_host_id"] = "host-C"
    del capacity["windows_hosts"]["host-D"]
    # Every logical filesystem fits; their shared physical backing does not.
    capacity["windows_hosts"]["host-C"]["available_bytes"] = 20 * GIB
    plan = mod.single_db_resource_plan(cloud_resource_request)
    phase = plan["phases"]["restore_one_db_and_read_only_oracles"]
    assert all(v["fits_observed_available"] for v in phase["filesystem_budgets"].values())
    assert phase["windows_host_budgets"]["host-C"]["fits_observed_available"] is False
    assert plan["resource_plan_status"] == "blocked"


@pytest.mark.parametrize("kind,identity", [("filesystems", "scratch-fs"), ("filesystems", "docker-fs"),
                                           ("filesystems", "image-fs"), ("windows_hosts", "host-C"), ("windows_hosts", "host-D")])
def test_each_capacity_domain_enforces_full_reserve_boundary(cloud_resource_request, kind, identity):
    capacity = cloud_resource_request["cloud_disk"]["capacity"]
    key = "filesystem_budgets" if kind == "filesystems" else "windows_host_budgets"
    report = mod.single_db_resource_plan(cloud_resource_request)
    required = max(phase[key][identity]["required_with_reserve_bytes"] for phase in report["phases"].values())
    capacity[kind][identity]["available_bytes"] = required
    assert mod.single_db_resource_plan(cloud_resource_request)["resource_plan_status"] == "arithmetic_complete_not_admitted"
    capacity[kind][identity]["available_bytes"] -= 1
    assert mod.single_db_resource_plan(cloud_resource_request)["resource_plan_status"] == "blocked"


@pytest.mark.parametrize("kind,identity,field", [
    ("filesystems", "scratch-fs", "windows_host_id"), ("filesystems", "scratch-fs", "backing_reference"),
    ("filesystems", "docker-fs", "available_bytes"), ("filesystems", "image-fs", "reserve_bytes"),
    ("windows_hosts", "host-C", "available_bytes"), ("windows_hosts", "host-D", "binding_reference"),
])
def test_unknown_backing_or_domain_is_blocked_despite_large_logical_capacity(cloud_resource_request, kind, identity, field):
    cloud_resource_request["cloud_disk"]["capacity"][kind][identity][field] = None
    plan = mod.single_db_resource_plan(cloud_resource_request)
    assert plan["resource_plan_status"] == "blocked"
    assert "resource_inputs_missing" in plan["resource_blockers"]
    assert any(identity + "." + field in path for path in plan["missing_inputs"])


@pytest.mark.parametrize("kind,identity", [("filesystems", "scratch-fs"), ("filesystems", "docker-fs"),
                                          ("filesystems", "image-fs"), ("windows_hosts", "host-C"), ("windows_hosts", "host-D")])
@pytest.mark.parametrize("age", [301, -61, None])
def test_each_logical_and_backing_observation_must_be_fresh(cloud_resource_request, kind, identity, age):
    now = datetime.now(UTC)
    cloud_resource_request["cloud_disk"]["capacity"][kind][identity]["observed_at"] = (
        None if age is None else (now - timedelta(seconds=age)).isoformat())
    plan = mod.single_db_resource_plan(cloud_resource_request, now=now)
    assert plan["resource_plan_status"] == "blocked" and plan["observed_resource_numbers_fresh"] is False
    assert "fresh_storage_and_backing_observations_required" in plan["resource_blockers"]


@pytest.mark.parametrize("age", [300, -60])
def test_exact_freshness_boundary_is_accepted(cloud_resource_request, age):
    now = datetime.now(UTC)
    cloud_resource_request["observed_at"] = (now - timedelta(seconds=age)).isoformat()
    capacity = cloud_resource_request["cloud_disk"]["capacity"]
    for item in [*capacity["filesystems"].values(), *capacity["windows_hosts"].values()]:
        item["observed_at"] = cloud_resource_request["observed_at"]
    assert mod.single_db_resource_plan(cloud_resource_request, now=now)["resource_plan_status"] == "arithmetic_complete_not_admitted"


def test_historical_decoded_length_and_live_database_size_cannot_replace_restore_peak_basis(cloud_resource_request):
    cloud_resource_request["decoded_bytes"] = 5114422667
    cloud_resource_request["cloud_disk"]["source_sizes"]["database_bytes"] = int(3.77 * GIB)
    plan = mod.single_db_resource_plan(cloud_resource_request)
    assert plan["decoded_bytes"] == 5114422667 and plan["combined_pgdata_peak_bytes"] is None
    assert plan["pgdata_budget_bytes"] == 12 * GIB
    assert plan["budget_evidence_independently_verified"] is False
    cloud_resource_request["cloud_disk"]["capacity"]["budget_basis"]["pgdata_budget_bytes"] = None
    plan = mod.single_db_resource_plan(cloud_resource_request)
    assert plan["resource_plan_status"] == "blocked"
    assert "cloud_disk.capacity.budget_basis.pgdata_budget_bytes" in plan["missing_inputs"]


@pytest.mark.parametrize("method", ["decoded_length", "source_database_size"])
def test_observation_kind_is_not_a_restore_peak_envelope(cloud_resource_request, method):
    cloud_resource_request["cloud_disk"]["capacity"]["budget_basis"]["pgdata_budget_bytes"]["method"] = method
    with pytest.raises(mod.RestoreFailure, match="capacity_contract_rejected"):
        mod.single_db_resource_plan(cloud_resource_request)


@pytest.mark.parametrize("field", ["selected_bytes", "source_metadata_sha256", "evidence_sha256", "reference"])
def test_budget_basis_unknown_or_changed_is_never_silently_accepted(cloud_resource_request, field):
    evidence = cloud_resource_request["cloud_disk"]["capacity"]["budget_basis"]["pgdata_budget_bytes"]
    evidence[field] = None
    assert mod.single_db_resource_plan(cloud_resource_request)["resource_plan_status"] == "blocked"
    evidence[field] = 13 * GIB if field == "selected_bytes" else "0" * 64 if field == "source_metadata_sha256" else ""
    with pytest.raises(mod.RestoreFailure, match="capacity_contract_rejected"):
        mod.single_db_resource_plan(cloud_resource_request)


def test_memory_accounts_serial_pg_and_concurrent_clients_without_decoder_double_count(cloud_resource_request):
    plan = mod.single_db_resource_plan(cloud_resource_request)
    decode = plan["phases"]["decode_existing_private_source"]
    restore = plan["phases"]["restore_one_db_and_read_only_oracles"]
    assert decode["postgres_running_budget_bytes"] == 0
    assert restore["postgres_running_budget_bytes"] == 2 * GIB
    assert decode["helper_process_envelope_bytes"] == restore["helper_process_envelope_bytes"] == 4 * GIB + 512 * MIB
    assert decode["additional_memory_budget_bytes"] == 5 * GIB + 64 * MIB
    assert restore["additional_memory_budget_bytes"] == 7 * GIB + 64 * MIB
    memory = cloud_resource_request["cloud_disk"]["capacity"]["phase_memory"]
    memory["decode_existing_private_source"]["concurrent_clients"] = 3
    plan = mod.single_db_resource_plan(cloud_resource_request)
    assert "phase_helper_envelope_exceeds_selected_reserve" in plan["resource_blockers"]


@pytest.mark.parametrize("key,value", [("controller_bytes", 255 * MIB), ("client_bytes", 2 * GIB - 1),
                                      ("concurrent_clients", 1), ("probe_bytes", 64 * MIB - 1), ("other_helper_bytes", 256 * MIB - 1)])
def test_existing_process_envelopes_cannot_be_lowered_to_fit(cloud_resource_request, key, value):
    cloud_resource_request["cloud_disk"]["capacity"]["phase_memory"]["decode_existing_private_source"][key] = value
    plan = mod.single_db_resource_plan(cloud_resource_request)
    assert "phase_memory_below_existing_process_envelope" in plan["resource_blockers"]


@pytest.mark.parametrize("kind,identity", [("filesystems", "scratch-fs"), ("windows_hosts", "host-C")])
def test_selected_disk_reserve_is_not_lowered_for_either_domain(cloud_resource_request, kind, identity):
    cloud_resource_request["cloud_disk"]["capacity"][kind][identity]["reserve_bytes"] = 4 * GIB - 1
    assert "storage_domain_reserve_below_selected_floor" in mod.single_db_resource_plan(cloud_resource_request)["resource_blockers"]


@pytest.mark.parametrize("where", ["disk_sum", "client_product", "source_sum", "component_sum"])
def test_checked_aggregate_arithmetic_blocks_overflow(cloud_resource_request, where):
    disk = cloud_resource_request["cloud_disk"]
    if where == "disk_sum":
        disk["pgdata_budget_bytes"] = 2**60
        disk["capacity"]["budget_basis"]["pgdata_budget_bytes"]["selected_bytes"] = 2**60
    elif where == "client_product":
        disk["capacity"]["phase_memory"]["decode_existing_private_source"]["concurrent_clients"] = 2**60
    elif where == "source_sum":
        disk["source_sizes"].update(heap_toast_bytes=2**60, index_bytes=2**60)
    else:
        cloud_resource_request.update(heap_bytes=2**60, wal_bytes=2**60, index_bytes=0, temp_bytes=0)
    plan = mod.single_db_resource_plan(cloud_resource_request)
    assert plan["resource_plan_status"] == "blocked"
    assert "resource_arithmetic_overflow" in plan["resource_blockers"]
    assert plan["ready"] is plan["execution_supported"] is plan["restore_admitted"] is False


@pytest.mark.parametrize("field,value", [("available_bytes", True), ("reserve_bytes", -1), ("available_bytes", 2**60 + 1)])
def test_domain_numeric_contract_rejects_invalid_or_overflowing_inputs(cloud_resource_request, field, value):
    cloud_resource_request["cloud_disk"]["capacity"]["filesystems"]["scratch-fs"][field] = value
    with pytest.raises(mod.RestoreFailure, match="capacity_contract_rejected"):
        mod.single_db_resource_plan(cloud_resource_request)


def test_duplicate_physical_observation_aliases_are_rejected(cloud_resource_request):
    capacity = cloud_resource_request["cloud_disk"]["capacity"]
    capacity["windows_hosts"]["host-D"]["binding_reference"] = capacity["windows_hosts"]["host-C"]["binding_reference"]
    with pytest.raises(mod.RestoreFailure, match="capacity_contract_rejected"):
        mod.single_db_resource_plan(cloud_resource_request)


@pytest.mark.parametrize("field", ["metadata_sha256", "observed_at", "production_root_reserve_bytes",
                                 "helper_memory_reserve_bytes", "postgres_memory_mib"])
def test_unknown_outer_bindings_block_even_with_complete_domain_numbers(cloud_resource_request, field):
    cloud_resource_request[field] = None
    plan = mod.single_db_resource_plan(cloud_resource_request)
    assert plan["resource_plan_status"] == "blocked" and field in plan["missing_inputs"]


@pytest.mark.parametrize("field", ["reference", "evidence_sha256", "client_bytes"])
def test_each_phase_requires_its_own_memory_input_basis(cloud_resource_request, field):
    cloud_resource_request["cloud_disk"]["capacity"]["phase_memory"]["decode_existing_private_source"][field] = None
    plan = mod.single_db_resource_plan(cloud_resource_request)
    assert plan["resource_plan_status"] == "blocked"
    assert "cloud_disk.capacity.phase_memory.decode_existing_private_source" in plan["missing_inputs"]


def test_host_reserve_preserves_largest_child_floor_without_summing_duplicate_reserves(cloud_resource_request):
    capacity = cloud_resource_request["cloud_disk"]["capacity"]
    capacity["filesystems"]["docker-fs"]["reserve_bytes"] = 8 * GIB
    phase = mod.single_db_resource_plan(cloud_resource_request)["phases"]["restore_one_db_and_read_only_oracles"]
    host = phase["windows_host_budgets"]["host-C"]
    assert host["required_with_reserve_bytes"] == host["additional_growth_bytes"] + 8 * GIB


@pytest.mark.parametrize("phase,value", [("decode_existing_private_source", 2 * GIB),
                                       ("restore_one_db_and_read_only_oracles", 2 * GIB - 1)])
def test_phase_pg_envelope_binds_the_existing_cap_and_serial_order(cloud_resource_request, phase, value):
    cloud_resource_request["cloud_disk"]["capacity"]["phase_memory"][phase]["postgres_bytes"] = value
    with pytest.raises(mod.RestoreFailure, match="capacity_contract_rejected"):
        mod.single_db_resource_plan(cloud_resource_request)
