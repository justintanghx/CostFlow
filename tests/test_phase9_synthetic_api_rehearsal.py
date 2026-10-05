import json
from types import SimpleNamespace

import pytest

from scripts import phase9_synthetic_api_rehearsal as mod


def test_dry_run_creates_no_runtime_or_output(monkeypatch, tmp_path, capsys):
    def forbidden(*args, **kwargs):
        pytest.fail("dry-run reached runtime")

    monkeypatch.setattr(mod, "execute", forbidden)
    monkeypatch.setattr(mod.smoke, "docker_runner", forbidden)
    output = tmp_path / "unused"
    assert mod.main(["--output", str(output)]) == 0
    assert not output.exists()
    assert json.loads(capsys.readouterr().out)["mode"] == "dry-run"


def test_wrong_cwd_fails_before_output_or_docker(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    output = tmp_path / "unused"
    with pytest.raises(mod.smoke.SmokeFailure, match="unexpected_cwd"):
        mod.execute(output)
    assert not output.exists()


def test_repository_output_fails_before_runtime(monkeypatch):
    monkeypatch.chdir(mod.ROOT)
    with pytest.raises(mod.smoke.SmokeFailure, match="outside_checkout"):
        mod.execute(mod.ROOT / "unused-synthetic-output")
    assert not (mod.ROOT / "unused-synthetic-output").exists()


def test_missing_expected_source_configuration_creates_no_runtime(monkeypatch, tmp_path):
    monkeypatch.setattr(
        mod, "execute", lambda *a, **k: pytest.fail("missing configuration reached execution")
    )
    output = tmp_path / "unused"
    with pytest.raises(SystemExit) as error:
        mod.main(["--execute", "--output", str(output)])
    assert error.value.code == 2 and not output.exists()


@pytest.mark.parametrize(
    "change",
    [
        {"host": "203.0.113.1"},
        {"port": "5433"},
        {"dbname": "costflow_staging"},
        {"user": "supabase_admin"},
        {"options": "-c search_path=other"},
        {"password": ""},
    ],
)
def test_initializer_rejects_missing_or_alternate_runtime_binding(change):
    from psycopg.conninfo import make_conninfo

    parts = {
        "host": "127.0.0.1",
        "port": "5432",
        "dbname": "costflow_shadow",
        "user": "costflow_business",
        "password": "synthetic-only",
    }
    parts.update(change)
    with pytest.raises(mod.smoke.SmokeFailure, match="binding_refused"):
        mod.validate_synthetic_binding(make_conninfo(**parts), 5432)


def test_missing_runtime_configuration_is_refused_before_connection():
    with pytest.raises(mod.smoke.SmokeFailure, match="configuration_missing"):
        mod.validate_synthetic_binding("", 5432)


@pytest.mark.parametrize(
    "tables",
    [
        {"phase9_shadow_migrations"},
        {"source_transactions", "business_flow_projection_outputs"},
        {
            "source_transactions",
            "business_flow_projection_outputs",
            "phase9_shadow_migrations",
            "unexpected",
        },
    ],
)
def test_initializer_requires_exact_schema_inventory(tables):
    with pytest.raises(mod.smoke.SmokeFailure, match="schema_inventory_mismatch"):
        mod.require_schema_inventory(
            tables, {"source_transactions", "business_flow_projection_outputs"}
        )


@pytest.mark.parametrize("populated", ["sources", "outputs", "jobs", "flow_revision"])
def test_empty_initializer_refuses_existing_state(populated):
    counts = dict.fromkeys(("sources", "outputs", "jobs", "flow_revision"), 0)
    counts[populated] = 1
    with pytest.raises(mod.smoke.SmokeFailure, match="requires_empty_inputs"):
        mod.require_empty_projection_inputs(counts)


def test_expected_source_mismatch_is_red_without_docker(monkeypatch, tmp_path):
    monkeypatch.chdir(mod.ROOT)

    def read_git(command, **kwargs):
        if "status" in command:
            return ""
        if "HEAD^{tree}" in command:
            return "b" * 40
        if "--show-current" in command:
            return "synthetic-test"
        return "a" * 40

    monkeypatch.setattr(mod.subprocess, "check_output", read_git)
    monkeypatch.setattr(
        mod.smoke, "docker_runner", lambda *a, **k: pytest.fail("wrong source reached docker")
    )
    output = tmp_path / "source-mismatch"
    assert mod.execute(output, expected_commit="c" * 40, expected_tree="d" * 40) == 1
    receipt = json.loads((output / "result.json").read_text())
    assert receipt["status"] == "failed" and receipt["error"].endswith(
        "expected_source_identity_mismatch"
    )
    assert "container_id" not in receipt


def successful_jobs():
    return [
        dict(
            job_id=str(i),
            status="succeeded",
            output_revision=i + 1,
            finished_at="synthetic-time",
            last_error=None,
        )
        for i in range(5)
    ]


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "queued"),
        ("status", "running"),
        ("status", "failed"),
        ("status", "cancelled"),
        ("output_revision", None),
        ("output_revision", 0),
        ("finished_at", None),
        ("last_error", "actual-worker-error"),
    ],
)
def test_import_success_requires_terminal_persisted_results(field, value):
    jobs = successful_jobs()
    jobs[2][field] = value
    with pytest.raises(mod.smoke.SmokeFailure, match="successful_persisted_output"):
        mod.verify_import_jobs(jobs, [str(i) for i in range(5)])


def test_missing_import_job_cannot_be_replaced_by_successful_bootstrap():
    jobs = successful_jobs()
    jobs[-1]["job_id"] = "real-bootstrap-job"
    with pytest.raises(mod.smoke.SmokeFailure, match="import_job_missing"):
        mod.verify_import_jobs(jobs, [str(i) for i in range(5)])


def test_all_five_import_jobs_allow_separately_reported_bootstrap():
    jobs = successful_jobs() + [dict(job_id="real-bootstrap-job")]
    mod.verify_import_jobs(jobs, [str(i) for i in range(5)])


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "running"),
        ("output_revision", None),
        ("output_revision", 0),
        ("finished_at", None),
        ("last_error", "actual-worker-error"),
    ],
)
def test_cold_start_requires_terminal_persisted_results(field, value):
    jobs = successful_jobs()[:4]
    for job, kind in zip(
        jobs,
        (
            "rebuild_vendor_resolution",
            "recalculate_supplier_rollups",
            "recalculate_project_rollups",
            "recalculate_contract_rollups",
        ),
        strict=True,
    ):
        job["job_type"] = kind
    mod.verify_cold_start_jobs(jobs)
    jobs[2][field] = value
    with pytest.raises(mod.smoke.SmokeFailure, match="successful_persisted_output"):
        mod.verify_cold_start_jobs(jobs)


@pytest.mark.parametrize("complete,revision", [(False, "cost_summary:1"), (True, "cost_summary:0")])
def test_cold_start_readback_requires_complete_actual_revision(complete, revision):
    payload = dict(
        source_complete=True,
        projection_revision="cost_summary:1",
        rows=[dict(row_key="project-1", values=dict(summary_dynamic_cost=0))],
    )
    mod.verify_cold_start_readback(payload)
    payload.update(source_complete=complete, projection_revision=revision)
    with pytest.raises(mod.smoke.SmokeFailure, match="api_readback_mismatch"):
        mod.verify_cold_start_readback(payload)


@pytest.mark.parametrize("mismatch", ["time", "command", "run"])
def test_unowned_process_is_never_signalled(monkeypatch, mismatch):
    process = SimpleNamespace(
        pid=123,
        args=["python", "synthetic"],
        poll=lambda: None,
        terminate=lambda: pytest.fail("unowned process signalled"),
    )
    identity = SimpleNamespace(
        create_time=lambda: 2 if mismatch == "time" else 1,
        cmdline=lambda: ["other"] if mismatch == "command" else process.args,
        environ=lambda: {"COSTFLOW_SYNTHETIC_RUN_ID": "other" if mismatch == "run" else "owned"},
    )
    monkeypatch.setattr(mod.psutil, "Process", lambda pid: identity)
    with pytest.raises(mod.smoke.SmokeFailure, match="ownership_mismatch"):
        mod.stop_owned_process(process, 1, "owned")


def test_owned_process_over_memory_bound_can_still_be_cleaned(monkeypatch):
    state = {"running": True, "signals": 0}

    def terminate():
        state["signals"] += 1
        state["running"] = False

    process = SimpleNamespace(
        pid=123,
        args=["python", "synthetic"],
        returncode=0,
        poll=lambda: None if state["running"] else 0,
        terminate=terminate,
        wait=lambda timeout: 0,
    )
    identity = SimpleNamespace(
        create_time=lambda: 1,
        cmdline=lambda: process.args,
        environ=lambda: {"COSTFLOW_SYNTHETIC_RUN_ID": "owned"},
        memory_info=lambda: SimpleNamespace(rss=9999999999),
    )
    monkeypatch.setattr(mod.psutil, "Process", lambda pid: identity)
    monkeypatch.setattr(mod.psutil, "pid_exists", lambda pid: False)
    with pytest.raises(mod.smoke.SmokeFailure, match="memory_bound"):
        mod.verify_owned_process(process, 1, "owned")
    assert mod.stop_owned_process(process, 1, "owned")["process_absent"]
    assert state["signals"] == 1


# These are model records, not runtime receipts. Production/ten-service
# qualification must remain false even when the consistency checker passes.
@pytest.fixture
def ten_model():
    from copy import deepcopy
    from datetime import UTC, datetime, timedelta

    commit, tree, run = "a" * 40, "b" * 40, "c" * 32
    now = datetime.now(UTC).replace(microsecond=0)
    obs = dict(schema="costflow.ten-service.observation.v1", observed_at=now.isoformat(),
        repository="justintanghx/CostFlow", github_run_id="37277861168", github_job="postgres-linux",
        source_commit=commit, source_tree=tree, source_dirty=False, storage_driver="overlay2",
        snapshotter_type=None, same_filesystem=True, root_available_bytes=14 * mod.TEN_GIB,
        available_memory_bytes=6 * mod.TEN_GIB, cpu_millicores=2000,
        cached_pg=dict(id=mod.TEN_PG_ID, repo_digests=[mod.TEN_PG_REF], os="linux", architecture="amd64"))
    cost = dict(observed_at=now.isoformat(), owner_evidence_sha256="d" * 64,
        repository_visibility="private", existing_authorized_job=True, standard_runner=True,
        github_run_id=obs["github_run_id"], github_job=obs["github_job"], max_incremental_usd=0,
        included_minutes_remaining=15, job_seconds_remaining=900)
    acquired = dict(schema="costflow.ten-service.admission.v1", phase="acquisition", observation=deepcopy(obs),
        cost=deepcopy(cost), run_id=run, target_root="/srv/costflow-staging/costflow-staging-gh-" + run)
    acquired["observation"]["observed_at"] = (now - timedelta(seconds=20)).isoformat()
    acquired["cost"]["observed_at"] = acquired["observation"]["observed_at"]
    acquisition_plan = mod.ten_service_plan(acquired, expected_commit=commit, expected_tree=tree,
                                           now=now - timedelta(seconds=20))
    def samples(last, free):
        return [dict(elapsed_seconds=n, root_available_bytes=free, available_memory_bytes=2 * mod.TEN_GIB)
                for n in range(0, last + 1, 2)]
    images = {name: dict(id=identity, platform="linux/amd64", cache_readback=True, declared_volumes=[])
              for name, identity in mod.TEN_VENDOR_IDS.items()}
    for n, name in enumerate(("business_api", "admin_service", "ai_gateway"), 1):
        images[name] = dict(id="sha256:" + str(n) * 64, platform="linux/amd64", cache_readback=True,
            source_commit=commit, source_tree=tree, size_bytes=180 * 1024**2, declared_volumes=[],
            source_archive_sha256="e" * 64, build_recipe_sha256="f" * 64, dependency_inventory_sha256="0" * 64)
    for name in ("projection_job_executor", "diagnostics_retention"):
        images[name] = deepcopy(images["business_api"])
    argv = deepcopy(mod.TEN_COMMANDS)
    argv["diagnostics_retention"] = ["python", "-m", "business_api.diagnostics_retention_scheduler",
                                     "--apply", "--loop", "--target", "staging"]
    admission = deepcopy(acquired)
    admission.update(phase="runtime", observation=deepcopy(obs), cost=deepcopy(cost), images=images,
        shipping_argv=argv, lifetime_proof=dict(wrapper_sha256="1" * 64, pid1_is_supervising_parent=True,
            ordinary_child_term_exit=143, ignoring_child_kill_exit=137, detached_probe_absence_verified=True),
        acquisition=dict(admission=acquired, plan_sha256=mod.smoke.digest(acquisition_plan),
            readback_sha256="2" * 64, resource_samples=samples(20, 13 * mod.TEN_GIB)))
    admission["observation"]["root_available_bytes"] = 13 * mod.TEN_GIB
    plan = mod.ten_service_plan(admission, expected_commit=commit, expected_tree=tree, now=now)
    network = dict(name="cf-ten-" + run, id="3" * 64, internal=True, label=run)
    containers = {}
    for index, (name, limits) in enumerate(plan["services"].items(), 1):
        containers[name] = dict(Id=f"{index:064x}", Image=images[name]["id"], RestartCount=0,
            State=dict(Running=True, Status="running", OOMKilled=False, Error="", StartedAt=now.isoformat()),
            Config=dict(User="999:999" if name == "db" else "10001:10001", Entrypoint=deepcopy(mod.TEN_ENTRYPOINT),
                Cmd=deepcopy(argv[name]), Labels={mod.TEN_LABEL: run}),
            HostConfig=dict(Memory=limits["memory_mib"] * 1024**2, MemorySwap=limits["memory_mib"] * 1024**2,
                NanoCpus=limits["cpu_millicores"] * 1_000_000, PidsLimit=128, Privileged=False, ReadonlyRootfs=True,
                CapDrop=["ALL"], CapAdd=None, SecurityOpt=["no-new-privileges:true"],
                RestartPolicy={"Name": "no"}, NetworkMode=network["name"], Tmpfs={}),
            NetworkSettings=dict(Ports={"8080/tcp": None}, Networks={network["name"]: {"NetworkID": network["id"]}}),
            Mounts=[dict(Type="bind", Source=plan["target_root"] + "/deadline/busybox", Destination="/deadline/busybox")])
    proof = dict(run_id=run, github_run_id=obs["github_run_id"], source_commit=commit, source_tree=tree,
                 plan_sha256=mod.smoke.digest(plan), record_sha256="4" * 64)
    bootstrap = successful_jobs()[:4]
    for job, kind in zip(bootstrap, ("rebuild_vendor_resolution", "recalculate_supplier_rollups",
                                    "recalculate_project_rollups", "recalculate_contract_rollups"), strict=True):
        job["job_type"] = kind
    readback = dict(postgres_version_num=150008, auth_migrations=69, pooler_tenants=1,
        pooler_metadata_tables=5, migration_ledger_rows=74, session_column_type="uuid", ai_table_count=5,
        ai_provider_secret_rows=0, health_statuses={n: 200 for n in
            ("auth", "kong_auth", "business_ready", "admin_service", "ai_gateway", "supavisor")},
        native_health_exit_codes=dict(db=0, kong=0, rest=0), admin_boundary=dict(unauthorized=401, docs=404, openapi=404),
        admin_workflow=dict(create=True, reset=True, disable=True, role_denied=True), ai_workers=2,
        auth_session_cases=15, session_sql_rows=17, tls_versions=["TLSv1.2", "TLSv1.3"], bootstrap_jobs=bootstrap,
        import_jobs=successful_jobs(), expected_import_job_ids=[str(i) for i in range(5)],
        project_sql_total="50.00", project_provider_total="50.00", protected_before_sha256="5" * 64,
        protected_after_sha256="5" * 64, retention=dict(old_remaining=0, current_remaining=1, deleted_audit=1, target="staging"))
    record = dict(schema="costflow.ten-service.acceptance.v1", admission=admission, run_id=run,
        plan_sha256=mod.smoke.digest(plan), network=network,
        snapshots=[dict(elapsed_seconds=n, containers=deepcopy(containers)) for n in (10, 16)],
        proofs={field: deepcopy(proof) for field in ("image_inventory", "shipping_argv", "intrinsic_deadlines",
            "schema_oracle", "sql_readback", "auth_tls_protocol", "http_readback", "job_readback",
            "retention_readback", "cleanup_readback")}, readback=readback,
        resource_samples=samples(20, 12 * mod.TEN_GIB), elapsed_seconds=20, production_calls=0, provider_calls=0,
        cleanup=dict(complete=True, errors=[], absent_container_ids=[c["Id"] for c in containers.values()],
            network_absent=True, helper_processes_reaped=True, private_files_absent=True,
            owned_new_images_absent=True, baseline_inventory_restored=True))
    return SimpleNamespace(commit=commit, tree=tree, now=now, acquisition=acquired,
                           admission=admission, record=record, containers=containers)


def ten_plan(model, request=None):
    return mod.ten_service_plan(request or model.admission, expected_commit=model.commit,
                                expected_tree=model.tree, now=model.now)


def ten_check(model):
    return mod.ten_service_acceptance(model.record, expected_commit=model.commit, expected_tree=model.tree)


def test_ten_service_budget_and_success_do_not_qualify_runtime(ten_model):
    acquired = ten_plan(ten_model, ten_model.acquisition)
    runtime = ten_plan(ten_model)
    assert acquired["added_disk_peak_bytes"] == 5 * mod.TEN_GIB
    assert runtime["added_disk_peak_bytes"] == mod.TEN_GIB
    assert sum(v["memory_mib"] for v in runtime["services"].values()) == 3264
    assert sum(v["cpu_millicores"] for v in runtime["services"].values()) == 2000
    assert runtime["root_reserve_bytes"] == 8 * mod.TEN_GIB
    assert runtime["preparation_seconds"] + runtime["whole_stage_seconds"] + runtime["cleanup_reserve_seconds"] == 900
    result = ten_check(ten_model)
    assert result["evidence_consistency_valid"] and result["canonical_service_count"] == 10
    assert result["ten_service_qualified"] is result["protocol_evidence_independently_verified"] is False
    assert result["production_recovery_qualified"] is result["execution_performed_by_checker"] is False


@pytest.mark.parametrize("target,field,value,code", [
    ("observation", "storage_driver", "vfs", "cow_storage"),
    ("observation", "same_filesystem", False, "filesystem_budget"),
    ("observation", "root_available_bytes", 9 * mod.TEN_GIB - 1, "capacity_insufficient"),
    ("observation", "available_memory_bytes", 4544 * 1024**2 - 1, "capacity_insufficient"),
    ("observation", "cpu_millicores", 1999, "capacity_insufficient"),
    ("observation", "source_tree", "0" * 40, "source_identity"),
    ("observation", "observed_at", "2001-01-01T00:00:00+00:00", "stale_observation"),
    ("cost", "max_incremental_usd", True, "zero_cost"),
    ("cost", "max_incremental_usd", 1, "zero_cost"),
    ("cost", "included_minutes_remaining", 11, "zero_cost"),
    ("cost", "job_seconds_remaining", 689, "zero_cost"),
    ("cost", "github_run_id", "37082582776", "zero_cost"),
    ("cost", "existing_authorized_job", False, "zero_cost"),
])
def test_ten_admission_refuses_guessed_capacity_or_cost(ten_model, target, field, value, code):
    ten_model.admission[target][field] = value
    with pytest.raises(mod.smoke.SmokeFailure, match=code):
        ten_plan(ten_model)


def test_ten_acquisition_requires_thirteen_gib_and_rejects_lost_sampling(ten_model):
    ten_model.acquisition["observation"]["root_available_bytes"] = 13 * mod.TEN_GIB - 1
    with pytest.raises(mod.smoke.SmokeFailure, match="capacity_insufficient"):
        ten_plan(ten_model, ten_model.acquisition)
    ten_model.acquisition["observation"]["root_available_bytes"] = 14 * mod.TEN_GIB
    del ten_model.admission["acquisition"]["resource_samples"][3]
    with pytest.raises(mod.smoke.SmokeFailure, match="resource_reserve"):
        ten_plan(ten_model)


@pytest.mark.parametrize("change,code", [
    ("pg", "exact_cached_pg"), ("vendor", "vendor_image_identity"), ("missing", "complete_image_set"),
    ("big", "local_build_identity"), ("source", "local_build_identity"), ("shared", "shared_business_image"),
    ("retention", "retention_scope"), ("db_init", "shipping_argv"), ("pooler_init", "shipping_argv"),
    ("deadline", "intrinsic_deadline_proof"), ("other_acquisition", "acquisition_binding"),
])
def test_ten_exact_images_and_shipping_initializers_are_required(ten_model, change, code):
    request = ten_model.admission
    if change == "pg":
        request["observation"]["cached_pg"]["id"] = "sha256:" + "0" * 64
    elif change == "vendor":
        request["images"]["auth"]["id"] = "sha256:" + "0" * 64
    elif change == "missing":
        del request["images"]["admin_service"]
    elif change == "big":
        request["images"]["admin_service"]["size_bytes"] = 512 * 1024**2 + 1
    elif change == "source":
        request["images"]["admin_service"]["source_tree"] = "0" * 40
    elif change == "shared":
        request["images"]["projection_job_executor"]["id"] = "sha256:" + "0" * 64
    elif change == "retention":
        request["shipping_argv"]["diagnostics_retention"][-1] = "production"
    elif change == "db_init":
        request["shipping_argv"]["db"] = ["postgres"]
    elif change == "pooler_init":
        request["shipping_argv"]["supavisor"] = ["/app/bin/server"]
    elif change == "deadline":
        request["lifetime_proof"]["pid1_is_supervising_parent"] = False
    else:
        request["acquisition"]["plan_sha256"] = "0" * 64
    with pytest.raises(mod.smoke.SmokeFailure, match=code):
        ten_plan(ten_model)


@pytest.mark.parametrize("change,code", [
    ("nine", "common_running_window"), ("historical", "container_identity"), ("stopped", "container_identity"),
    ("oom", "container_identity"), ("published", "runtime_constraints"), ("external_net", "runtime_constraints"),
    ("root", "numeric_user"), ("no_parent", "deadline_argv"), ("volume", "unowned_mount"),
    ("source_mount", "unowned_mount"), ("destination_traversal", "unowned_mount"),
    ("restart", "container_restarted"), ("short", "common_running_window"),
    ("identity_swap", "container_replaced"), ("nan_time", "snapshot_time"),
    ("old_proof", "proof_run_binding"), ("missing_job", "import_job_missing"),
    ("admin", "protocol_readback"), ("tls", "protocol_readback"), ("sql", "durable_readback"),
    ("cleanup", "cleanup_or_scope"), ("provider", "cleanup_or_scope"),
    ("reserve", "resource_reserve"), ("gap", "resource_reserve"), ("growth", "disk_growth_budget"),
])
def test_ten_cannot_combine_partial_or_unsafe_native_evidence(ten_model, change, code):
    r = ten_model.record
    c = r["snapshots"][1]["containers"]["db"]
    if change == "nine":
        del r["snapshots"][1]["containers"]["admin_service"]
    elif change == "historical":
        c["Config"]["Labels"][mod.TEN_LABEL] = "0" * 32
    elif change == "stopped":
        c["State"]["Running"] = False
    elif change == "oom":
        c["State"]["OOMKilled"] = True
    elif change == "published":
        c["NetworkSettings"]["Ports"] = {"5432/tcp": [{"HostIp": "0.0.0.0", "HostPort": "5432"}]}
    elif change == "external_net":
        c["NetworkSettings"]["Networks"]["bridge"] = {}
    elif change == "root":
        c["Config"]["User"] = "0:0"
    elif change == "no_parent":
        c["Config"]["Entrypoint"] = ["/deadline/busybox", "timeout", "600"]
    elif change == "volume":
        c["Mounts"][0]["Type"] = "volume"
    elif change == "source_mount":
        c["Mounts"][0]["Source"] = "/var/run/docker.sock"
    elif change == "destination_traversal":
        c["Mounts"][0]["Destination"] = "/deadline/../var/run/docker.sock"
    elif change == "restart":
        from datetime import timedelta
        c["State"]["StartedAt"] = (ten_model.now + timedelta(seconds=1)).isoformat()
    elif change == "short":
        r["snapshots"][1]["elapsed_seconds"] = 14
    elif change == "identity_swap":
        other = r["snapshots"][1]["containers"]["auth"]
        c["Id"], other["Id"] = other["Id"], c["Id"]
    elif change == "nan_time":
        r["snapshots"][1]["elapsed_seconds"] = float("nan")
    elif change == "old_proof":
        r["proofs"]["auth_tls_protocol"]["github_run_id"] = "37082582776"
    elif change == "missing_job":
        r["readback"]["import_jobs"].pop()
    elif change == "admin":
        r["readback"]["admin_workflow"]["disable"] = False
    elif change == "tls":
        r["readback"]["tls_versions"] = ["TLSv1.2"]
    elif change == "sql":
        r["readback"]["project_sql_total"] = "0.00"
    elif change == "cleanup":
        r["cleanup"]["complete"] = False
    elif change == "provider":
        r["provider_calls"] = 1
    elif change == "reserve":
        r["resource_samples"][3]["root_available_bytes"] = 8 * mod.TEN_GIB - 1
    elif change == "gap":
        del r["resource_samples"][3]
    elif change == "growth":
        r["resource_samples"][3]["root_available_bytes"] = 12 * mod.TEN_GIB - 1
    with pytest.raises(mod.smoke.SmokeFailure, match=code):
        ten_check(ten_model)


def test_ten_observer_refuses_current_cloud_before_any_docker_read(ten_model):
    with pytest.raises(mod.smoke.SmokeFailure, match="existing_ci_job"):
        mod.ten_service_observation(expected_commit=ten_model.commit, expected_tree=ten_model.tree,
            environ={}, runner=lambda *a, **k: pytest.fail("non-CI observer invoked a command"))


def test_ten_observer_reads_cached_metadata_only_and_omits_proxy_env(monkeypatch, tmp_path, ten_model):
    from scripts import real_auth_recovery as recovery
    calls = []
    monkeypatch.setattr(recovery, "memory_headroom", lambda: {"effective_available_bytes": 6 * mod.TEN_GIB})
    info = dict(DockerRootDir=str(tmp_path), MemTotal=8 * mod.TEN_GIB, NCPU=4, Driver="overlay2",
                DriverStatus=[], HTTPProxy="secret-proxy-sentinel")
    image = dict(Id=mod.TEN_PG_ID, RepoDigests=[mod.TEN_PG_REF], Os="linux", Architecture="amd64", Size=123,
                 Config=dict(Env=["PASSWORD=secret-env-sentinel"], Volumes={}))
    def runner(command, **kwargs):
        calls.append(command)
        assert kwargs["timeout"] == 20
        if command[0] == "git":
            value = "" if "status" in command else ten_model.tree if "HEAD^{tree}" in command else ten_model.commit
        else:
            assert command[1:3] in (["info", "--format"], ["image", "inspect"])
            value = json.dumps(info if command[1] == "info" else image)
        return SimpleNamespace(returncode=0, stdout=value)
    result = mod.ten_service_observation(expected_commit=ten_model.commit, expected_tree=ten_model.tree, runner=runner,
        environ=dict(GITHUB_ACTIONS="true", GITHUB_REPOSITORY="justintanghx/CostFlow", GITHUB_RUN_ID="37277861168",
                     GITHUB_JOB="postgres-linux", RUNNER_TEMP=str(tmp_path)))
    assert len(calls) == 5 and result["registry_requests"] == result["docker_mutations"] == 0
    assert "secret-" not in json.dumps(result)


def test_ten_snapshot_collects_only_owned_metadata_and_refuses_secret_command(monkeypatch, ten_model):
    from copy import deepcopy
    obs = deepcopy(ten_model.admission["observation"])
    monkeypatch.setattr(mod, "ten_service_observation", lambda **k: obs)
    infos = deepcopy(list(ten_model.containers.values()))
    for info in infos:
        info["Config"]["Env"] = ["PASSWORD=secret-env-sentinel"]
        info["Config"]["Labels"]["unknown"] = "secret-label-sentinel"
    ids = {name: info["Id"] for name, info in ten_model.containers.items()}
    network = dict(Id=ten_model.record["network"]["id"], Internal=True,
                   Labels={mod.TEN_LABEL: ten_model.admission["run_id"]}, Containers={v: {} for v in ids.values()})
    calls = []
    def runner(command, **kwargs):
        calls.append(command)
        assert command[:3] in (["docker", "network", "inspect"], ["docker", "container", "inspect"])
        return SimpleNamespace(returncode=0, stdout=json.dumps([network] if command[1] == "network" else infos))
    result = mod.ten_service_snapshot(ten_model.admission, ids, expected_commit=ten_model.commit,
                                     expected_tree=ten_model.tree, runner=runner)
    assert len(calls) == 2 and "secret-" not in json.dumps(result)
    infos[0]["Config"]["Cmd"] = ["secret-command-sentinel"]
    with pytest.raises(mod.smoke.SmokeFailure, match="deadline_argv"):
        mod.ten_service_snapshot(ten_model.admission, ids, expected_commit=ten_model.commit,
                                 expected_tree=ten_model.tree, runner=runner)


def test_ten_cli_private_hash_gate_and_no_execute(monkeypatch, tmp_path, ten_model, capsys):
    import hashlib
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    record = private / "admission.json"
    raw = json.dumps(ten_model.admission).encode()
    record.write_bytes(raw)
    record.chmod(0o600)
    base = ["--ten-service-plan", str(record), "--expected-commit", ten_model.commit, "--expected-tree", ten_model.tree]
    monkeypatch.setattr(mod, "execute", lambda *a, **k: pytest.fail("ten mode reached execution"))
    assert mod.main(base + ["--expected-record-sha256", "0" * 64]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "blocked"
    output = private / "plan.json"
    assert mod.main(base + ["--expected-record-sha256", hashlib.sha256(raw).hexdigest(), "--output", str(output)]) == 0
    assert output.stat().st_mode & 0o777 == 0o600
    assert json.loads(output.read_text())["execution_performed"] is False
    with pytest.raises(SystemExit) as error:
        mod.main(base + ["--execute"])
    assert error.value.code == 2


@pytest.mark.parametrize("field", ["image_environment", "deadline_environment", "retention_dsn"])
def test_ten_never_echoes_unknown_environment_or_secret_command_fields(ten_model, field):
    if field == "image_environment":
        ten_model.admission["images"]["admin_service"]["Env"] = ["PRIVATE_SENTINEL=unpublishable"]
    elif field == "deadline_environment":
        ten_model.admission["lifetime_proof"]["Env"] = ["PRIVATE_SENTINEL=unpublishable"]
    else:
        ten_model.admission["shipping_argv"]["diagnostics_retention"] += ["--dsn", "PRIVATE_SENTINEL"]
    with pytest.raises(mod.smoke.SmokeFailure):
        ten_plan(ten_model)


def test_ten_runtime_cost_margin_is_rechecked_after_preparation(ten_model):
    ten_model.admission["cost"].update(included_minutes_remaining=12, job_seconds_remaining=690)
    assert ten_plan(ten_model)["new_spending"] == 0
    ten_model.acquisition["cost"]["included_minutes_remaining"] = 14
    with pytest.raises(mod.smoke.SmokeFailure, match="zero_cost_job_margin"):
        ten_plan(ten_model, ten_model.acquisition)


@pytest.mark.parametrize("field", ["images", "shipping_argv", "lifetime_proof"])
def test_ten_acquisition_cannot_echo_unvalidated_runtime_fields(ten_model, field):
    ten_model.acquisition[field] = {"secret": "PRIVATE_SENTINEL"}
    with pytest.raises(mod.smoke.SmokeFailure, match="acquisition_metadata_only"):
        ten_plan(ten_model, ten_model.acquisition)
