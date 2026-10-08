import json
import os
import tempfile
from pathlib import Path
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
                RestartPolicy={"Name": "no"}, NetworkMode=network["name"], Tmpfs={},
                LogConfig={"Type": "local", "Config": {"max-size": "16k", "max-file": "1", "compress": "false"}}),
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
            ("auth", "kong_auth", "business_ready", "admin_service", "ai_gateway")} | {"supavisor": 204},
        native_health_exit_codes=dict(db=0, kong=0, rest=0), admin_boundary=dict(unauthorized=401, docs=404, openapi=404),
        admin_workflow=dict(create=True, reset=True, disable=True, role_denied=True), ai_workers=2,
        auth_session_cases=15, session_sql_readbacks=5, session_rows=1, session_revoked=True,
        session_scope="current_protocol", seed_session_rows=2, seed_sessions_unchanged=True,
        total_session_rows=3, session_acl_verified=True, operator_users=2, verified_totp_factors=1,
        tls_versions=["TLSv1.2", "TLSv1.3"], bootstrap_jobs=bootstrap,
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


def test_ten_generated_database_config_matches_image_command_and_all_paths(ten_model, tmp_path):
    import re

    from scripts import phase9_local_dump_restore as restore
    owner = mod.TenServiceStack(ten_plan(ten_model), runner=lambda *a, **k: pytest.fail('configuration used Docker'))
    owner.private = tmp_path / 'owned'
    owner.private.mkdir(mode=0o700)
    try:
        mounts = mod._ten_database_files(owner)
        destinations = {destination: source for source, destination in mounts}
        assert len(destinations) == len(mounts) == len(restore.SUPABASE_IMAGE_DEFAULTS) + 4
        assert owner.plan['shipping_argv']['db'] == ['docker-entrypoint.sh', 'postgres', '-D', '/etc/postgresql']
        directory = owner.plan['shipping_argv']['db'][-1]
        primary = destinations[directory + '/postgresql.conf'].read_text()
        def setting(key):
            return re.findall(r'^' + re.escape(key) + r"\s*=\s*'([^']+)'", primary, re.MULTILINE)
        assert setting('data_directory') == ['/var/lib/postgresql/data']
        assert setting('hba_file') == [directory + '/pg_hba.conf']
        assert setting('ident_file') == [directory + '/pg_ident.conf']
        assert setting('unix_socket_directories') == ['/var/run/postgresql']
        includes = setting('include')
        assert includes == [directory + '/logging.conf', '/etc/postgresql-custom/wal-g.conf',
            '/etc/postgresql-custom/read-replica.conf', '/etc/postgresql-custom/supautils.conf']
        assert all(path in destinations for path in includes)
        assert destinations[setting('hba_file')[0]].read_text() == 'local all all trust\nhost all all 0.0.0.0/0 scram-sha-256\n'
        assert destinations[setting('ident_file')[0]].read_text() == ''
        assert destinations[directory + '/logging.conf'].read_text() == 'logging_collector=off\n'
        assert re.findall(r'^shared_buffers\s*=\s*(\S+)', primary, re.MULTILINE)[-1] == '32MB'
        assert all(path.stat().st_mode & 0o777 == 0o444 for path, _ in mounts)
        assert all('/etc/postgresql-custom/' + name in destinations for name in restore.SUPABASE_IMAGE_DEFAULTS)
        assert '/etc/postgresql-custom/postgresql.conf' not in destinations
    finally:
        # No container/process mutation occurred; retained explicit file cleanup.
        assert owner.cleanup()['complete']
    assert not owner.private.exists()


@pytest.fixture
def ten_target_parent():
    # /tmp may be a separate mount. Keep this owned orchestration-only target
    # beside the checkout, on the root filesystem required by the real guard.
    parent = Path(tempfile.mkdtemp(prefix="costflow-ten-test-", dir=mod.ROOT.parent))
    try:
        assert parent.stat().st_dev == Path("/").stat().st_dev
        yield parent
    finally:
        owned = parent / "owned"
        if owned.exists():
            owned.rmdir()
        parent.rmdir()


@pytest.fixture
def ten_execution(monkeypatch, tmp_path, ten_model, ten_target_parent):
    """Execution orchestration fixture. No provider/Docker qualification."""
    from copy import deepcopy

    from scripts import real_auth_recovery as recovery
    plan = ten_plan(ten_model)
    plan["target_root"] = str(ten_target_parent / "owned")
    ten_model.admission["cost"]["job_seconds_remaining"] = 900
    state = SimpleNamespace(events=[], fail=None, error=None, cleanup_fails=False, model=ten_model, plan=plan, created_inputs={})
    def step(name):
        state.events.append(name)
        if state.fail == name:
            raise state.error or mod.smoke.SmokeFailure("ten_service_test_failure_" + name)
    class Owner:
        def __init__(self, plan, **kwargs):
            self.plan = plan
            self.error_redactions = set()
            self.run_id = plan["run_id"]
            self.private, self.processes, self.container_ids = None, [], {}
            self.network_pending, self.cleanup_mode = False, False
            self.check = kwargs["check"]
            state.owner = self
        def snapshot(self):
            return {"run_id": self.run_id, "containers": dict(self.container_ids)}
        def inspect(self, kind, image):
            assert kind == "image"
            name = next(n for n, i in plan["images"].items() if i["id"] == image)
            data = plan["images"][name]
            labels = {"com.costflow.synthetic." + key.replace("_", "-"): data[key] for key in
                      ("source_commit", "source_tree", "source_archive_sha256", "build_recipe_sha256",
                       "dependency_inventory_sha256")} if name not in mod.TEN_VENDOR_IDS else {}
            return {"Id": image, "Os": "linux", "Architecture": "amd64", "Size": data.get("size_bytes"),
                    "Config": {"Labels": labels}}
        def create_network(self):
            self.network_pending = True
            step("network")
        def create_service(self, name, *a, **k):
            mod._ten_stage(self, name + "_create")
            state.created_inputs[name] = {"PGDATA": a[0].get("PGDATA"), "tmpfs": k.get("tmpfs", [])}
            self.container_ids[name] = f"{len(self.container_ids) + 1:064x}"
            step("create_" + name)
        def cleanup(self):
            step("cleanup")
            if self.private is not None:
                self.private.rmdir()
            return {"complete": not state.cleanup_fails, "errors": ["owned_cleanup_failed"] if state.cleanup_fails else [],
                    "resources": {"network": {"absent": not state.cleanup_fails}}}
    monkeypatch.setattr(mod, "TenServiceStack", Owner)
    monkeypatch.setattr(mod, "ten_service_plan", lambda *a, **k: deepcopy(plan))
    monkeypatch.setattr(mod, "ten_service_observation", lambda **k: deepcopy(ten_model.admission["observation"]))
    monkeypatch.setattr(mod, "_ten_inventory", lambda owner: {"foreign": ["preserved"]})
    monkeypatch.setattr(mod.shutil, "disk_usage", lambda p: SimpleNamespace(free=13 * mod.TEN_GIB))
    monkeypatch.setattr(recovery, "memory_headroom", lambda: {"effective_available_bytes": 6 * mod.TEN_GIB})
    monkeypatch.setattr(mod, "_ten_copy_helpers", lambda *a: step("helpers"))
    monkeypatch.setattr(mod, "_ten_deadline_probes", lambda *a: step("deadlines") or {"actual_probes": True})
    monkeypatch.setattr(mod, "_ten_database_files", lambda *a: [])
    def startup(owner, *args):
        step("seed")
        for name in mod.TEN_LIMITS:
            if name != "db":
                owner.create_service(name, {})
        return "synthetic-admin", "synthetic-business", "synthetic-pooler", {"seed": "current"}
    monkeypatch.setattr(mod, "_ten_start_services", startup)
    monkeypatch.setattr(mod, "_ten_health_schema", lambda *a: step("health_sql") or {})
    async def protocol(*args):
        step("auth_sql_tls")
        return {"details": {"current_protocol": True}}
    monkeypatch.setattr(mod, "_ten_protocol", protocol)
    monkeypatch.setattr(mod, "_ten_worker_flow", lambda *a: step("worker_sql_provider") or {})
    monkeypatch.setattr(mod, "_ten_retention", lambda *a: step("retention_sql") or {})
    def snapshot(*a, **k):
        step("snapshot")
        # A negative first epoch avoids waiting in this orchestration-only fixture.
        return {"network": deepcopy(ten_model.record["network"]),
                "snapshot": {"elapsed_seconds": -5, "containers": dict(state.owner.container_ids)}}
    monkeypatch.setattr(mod, "ten_service_snapshot", snapshot)
    def checker(record, **kwargs):
        step("receipt_check")
        assert record["cleanup"]["complete"] is True
        assert len(record["snapshots"]) == 2 and len(record["snapshots"][1]["containers"]) == 10
        assert record["readback"] == {"retention": {}}
        assert set(record["proofs"]) == set(ten_model.record["proofs"])
        assert all(proof["run_id"] == record["run_id"] for proof in record["proofs"].values())
        return {"execution_performed_by_checker": False}
    monkeypatch.setattr(mod, "ten_service_acceptance", checker)
    state.output = tmp_path / "private-receipt"
    state.run = lambda: mod.ten_service_execute({"admission": ten_model.admission, "deadline_helpers": {}},
        state.output, expected_commit=ten_model.commit, expected_tree=ten_model.tree)
    return state


def test_ten_executor_calls_current_oracles_and_cleanup(ten_execution):
    state = ten_execution
    result = state.run()
    assert result["status"] == "passed"
    db = state.created_inputs['db']
    assert state.plan['shipping_argv']['db'][-2:] == ['-D', '/etc/postgresql']
    assert db['PGDATA'] == '/var/lib/postgresql/data'
    tmpfs = dict(db['tmpfs'])
    assert tmpfs[db['PGDATA']] == 'rw,nosuid,nodev,size=256m,mode=0700,uid=105,gid=106'
    assert tmpfs['/etc/postgresql-custom'] == 'rw,nosuid,nodev,size=16m,mode=0755,uid=105,gid=106'
    assert tmpfs['/var/run/postgresql'] == 'rw,nosuid,nodev,size=8m,uid=105,gid=106'
    assert [e.removeprefix("create_") for e in state.events if e.startswith("create_")] == list(mod.TEN_LIMITS)
    assert state.events.index("auth_sql_tls") < state.events.index("worker_sql_provider") < state.events.index("cleanup")
    assert state.events[-1] == "receipt_check" and state.events.count("snapshot") == 2
    assert not state.owner.private.exists()
    receipt = json.loads((state.output / "receipt.json").read_text())
    assert receipt["execution_performed"] is True and receipt["production_recovery_qualified"] is False
    assert receipt["runtime_started_at"] != state.model.admission["observation"]["observed_at"]


def test_ten_executor_rejects_target_on_another_filesystem(ten_execution, monkeypatch):
    target = Path(ten_execution.plan["target_root"])
    original_stat = os.stat
    root_device = Path("/").stat().st_dev
    def other_filesystem(path, *args, **kwargs):
        result = original_stat(path, *args, **kwargs)
        if isinstance(path, (str, os.PathLike)) and Path(path) == target:
            values = list(result)
            values[2] = root_device + 1
            return os.stat_result(values)
        return result
    with monkeypatch.context() as scoped:
        scoped.setattr(mod.os, "stat", other_filesystem)
        result = ten_execution.run()
    receipt = json.loads((ten_execution.output / "receipt.json").read_text())
    assert result["status"] == "failed"
    assert receipt["failure_diagnostic"]["reason"] == "ten_service_target_filesystem"
    assert receipt["failure_diagnostic"]["stage"] == "runtime_target"
    assert result["ten_service_qualified"] is False
    assert ten_execution.events == ["cleanup"]
    assert not target.exists()


@pytest.mark.parametrize("failure", ["helpers", "deadlines", "network", "create_db", "seed", "create_auth",
    "create_diagnostics_retention", "health_sql", "snapshot", "auth_sql_tls", "worker_sql_provider", "retention_sql"])
def test_ten_executor_failures_always_cleanup_and_never_qualify(ten_execution, failure):
    state = ten_execution
    state.fail = failure
    result = state.run()
    assert result["status"] == "failed" and result["ten_service_qualified"] is False
    assert state.events[-1] == "cleanup" and not state.owner.private.exists()
    assert "receipt_check" not in state.events


def test_ten_executor_uncertain_cleanup_cannot_pass(ten_execution):
    ten_execution.cleanup_fails = True
    result = ten_execution.run()
    assert result["status"] == "cleanup_incomplete" and result["ten_service_qualified"] is False
    assert "receipt_check" not in ten_execution.events


@pytest.mark.parametrize("failure,stage", [("helpers", "deadline_helpers"), ("deadlines", "deadline_probes"),
    ("network", "private_network"), ("create_db", "db_create"), ("seed", "db_relay"), ("create_auth", "auth_create"),
    ("create_diagnostics_retention", "diagnostics_retention_create"), ("health_sql", "health_native"),
    ("snapshot", "snapshot_first"), ("auth_sql_tls", "auth_protocol"), ("worker_sql_provider", "worker_bootstrap"),
    ("retention_sql", "retention_sql")])
@pytest.mark.parametrize("error", [KeyError("private-secret-never-export"),
    mod.psycopg.errors.UndefinedTable("postgresql://synthetic:private-secret-never-export@127.0.0.1/db")])
def test_ten_unexpected_exceptions_keep_exact_phase_type_and_source_without_private_text(ten_execution, failure, stage, error):
    state = ten_execution
    state.fail, state.error = failure, error
    result = state.run()
    receipt = json.loads((state.output / "receipt.json").read_text())
    diagnostic = receipt["failure_diagnostic"]
    assert result["ten_service_qualified"] is False and receipt["cleanup"]["complete"] is True
    assert diagnostic["stage"] == stage and diagnostic["exception_type"] == type(error).__name__
    assert diagnostic["reason"] == ("database_exception" if isinstance(error, mod.psycopg.Error) else "python_exception")
    assert diagnostic["source_frames"] and all(f["file"] == "scripts/phase9_synthetic_api_rehearsal.py" for f in diagnostic["source_frames"])
    assert "private-secret" not in json.dumps(diagnostic) and "postgresql://" not in json.dumps(diagnostic)
    if isinstance(error, mod.psycopg.Error):
        assert diagnostic["sqlstate"] == "42P01"


def test_ten_cleanup_exception_preserves_primary_runtime_diagnostic(ten_execution):
    state = ten_execution
    state.fail, state.error = "cleanup", PermissionError(13, "private-secret")
    result = state.run()
    receipt = json.loads((state.output / "receipt.json").read_text())
    assert result["ten_service_qualified"] is False
    assert receipt["cleanup_diagnostic"]["stage"] == "runtime_cleanup"
    assert receipt["cleanup_diagnostic"]["exception_type"] == "PermissionError"
    assert receipt["cleanup_diagnostic"]["errno"] == 13
    assert "private-secret" not in json.dumps(receipt["cleanup_diagnostic"])


def test_ten_admission_exception_attaches_diagnostic_before_any_owner_or_mutation(ten_execution, monkeypatch):
    monkeypatch.setattr(mod, "ten_service_observation", lambda **kwargs: (_ for _ in ()).throw(KeyError("private-secret")))
    with pytest.raises(KeyError) as caught:
        ten_execution.run()
    assert caught.value.costflow_ten_diagnostic["stage"] == "runtime_observation"
    assert caught.value.costflow_ten_diagnostic["exception_type"] == "KeyError"
    assert ten_execution.events == [] and not ten_execution.output.exists()


@pytest.mark.parametrize("field,value", [("Type", "none"), ("max-size", "1g"), ("max-file", "10"),
                                        ("compress", "true"), ("compress", None)])
def test_ten_container_diagnostics_refuse_unbounded_logging(ten_model, field, value):
    logs = ten_model.record["snapshots"][0]["containers"]["db"]["HostConfig"]["LogConfig"]
    (logs if field == "Type" else logs["Config"])[field] = value
    with pytest.raises(mod.smoke.SmokeFailure, match="diagnostic_log_bound"):
        ten_check(ten_model)


@pytest.mark.parametrize("target", ["db_ready", "db_bootstrap_identity", "db_login_roles", "db_owner_roles",
    "db_role_passwords", "db_shadow_create", "db_seed_schema", "db_auth_schema", "db_pooler_database",
    "db_pooler_schema", "db_initializer"])
def test_ten_each_real_DB_prelude_branch_preserves_failure_phase(monkeypatch, target):
    from scripts import phase9_local_dump_restore as restore
    owner = SimpleNamespace(container_ids={"db": "a" * 64}, verify_relays=lambda: None)
    def boundary(*args, **kwargs):
        if owner.stage == target:
            raise mod.psycopg.OperationalError("password=private-secret DSN=postgresql://private-secret")
    owner.wait_exec = boundary
    class Cursor:
        def __init__(self, row):
            self.row = row
        def fetchone(self):
            return self.row
    class Connection:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def execute(self, query):
            boundary()
            return Cursor(("postgres", "supabase_admin", "150008") if str(query).startswith("select current_database") else (0,))
    monkeypatch.setattr(mod.psycopg, "connect", lambda *args, **kwargs: Connection())
    monkeypatch.setattr(restore, "_ensure_login_least_privilege_roles", boundary)
    monkeypatch.setattr(restore, "_ensure_nologin_owner_roles", boundary)
    monkeypatch.setattr(mod.smoke, "seed_database", boundary)
    monkeypatch.setattr(mod, "_ten_session_state", lambda *args: ([tuple([None] * 11)] * 2,
        {"session_acl_verified": True}))
    async def initialize(*args):
        boundary()
    monkeypatch.setattr(mod, "initialize_owned_empty_flow", initialize)
    passwords = {role: "private-secret" for role in ("supabase_admin", "costflow_business", "supabase_auth_admin",
        "authenticator", "ai_gw", "pgbouncer")}
    with pytest.raises(mod.psycopg.OperationalError) as caught:
        mod._ten_seed(owner, 5432, passwords)
    diagnostic = mod._ten_failure(caught.value, owner.stage, owner)
    assert diagnostic["stage"] == target and diagnostic["exception_type"] == "OperationalError"
    assert diagnostic["source_frames"] and "private-secret" not in json.dumps(diagnostic)


@pytest.mark.parametrize("target", ["tls_material", "tls_relays", "tls_health", "tls_rejections", "tls_protocol"])
def test_ten_real_TLS_callback_branches_keep_failure_phase(monkeypatch, target):
    import asyncio
    import ssl

    import httpx

    from scripts import real_auth_recovery as recovery
    owner = SimpleNamespace(check=lambda: None, container_ids={"business_api": "a" * 64, "admin_service": "b" * 64})
    def boundary():
        if owner.stage == target:
            raise ssl.SSLError("Authorization: Bearer private-secret")
    def relay(*args, **kwargs):
        boundary()
        return 12345
    owner.owned_loopback_port = relay
    def material(*args):
        boundary()
        return Path("synthetic-cert"), Path("synthetic-key")
    monkeypatch.setattr(recovery, "tls_material", material)
    monkeypatch.setattr(recovery, "verified_context", lambda *args: True)
    monkeypatch.setattr(recovery, "tls_rejections", lambda *args: boundary())
    async def wait(*args, **kwargs):
        boundary()
    monkeypatch.setattr(mod.auth_stack, "wait_http", wait)
    async def protocol(*args, **kwargs):
        await kwargs["on_active_session"]("synthetic-user", SimpleNamespace(session_id="synthetic-session"), "private-secret")
    monkeypatch.setattr(mod.auth_stack.contract, "protocol", protocol)
    original_client = httpx.AsyncClient
    def handler(request):
        if request.url.scheme == "https":
            boundary()
        return httpx.Response(401 if request.url.path == "/admin/users" else 404, json={})
    monkeypatch.setattr(mod.httpx, "AsyncClient", lambda **kwargs: original_client(**kwargs, transport=httpx.MockTransport(handler)))
    with pytest.raises(ssl.SSLError) as caught:
        asyncio.run(mod._ten_protocol(owner, "private-dsn", "private-anon", "private-service"))
    diagnostic = mod._ten_failure(caught.value, owner.stage, owner)
    assert diagnostic["stage"] == target and diagnostic["exception_type"] == "SSLError"
    assert "private-secret" not in json.dumps(diagnostic)


@pytest.mark.parametrize("wrong_owner,observer_denied", [(False, False), (True, False), (False, True)])
def test_ten_container_logs_are_bounded_fixed_classifications_and_owned_only(monkeypatch, ten_model, wrong_owner, observer_denied):
    import subprocess
    import sys
    import time
    from copy import deepcopy

    from scripts.ten_service_cloud_ci import runtime_container_metadata
    def failed_start(*args, **kwargs):
        return subprocess.CompletedProcess(args[0], 1, "", "OCI runtime create failed: permission denied (os error 13) /private")
    owner = mod.TenServiceStack(ten_plan(ten_model), **({"runner": failed_start} if observer_denied else {}))
    owner.deadline = time.monotonic() + 5
    owner.stage = "db_start"
    owner.containers = [(owner.network + "-db", owner.image_ids["db"])]
    info = deepcopy(ten_model.containers["db"])
    info["Config"]["Labels"][mod.auth_stack.LABEL] = "foreign" if wrong_owner else owner.run_id
    info["State"]["ExitCode"] = 1
    info["State"].update(Error="failed to initialize logging driver: password=private-secret /srv/private-token",
                         Status="created", Pid=0)
    monkeypatch.setattr(owner, "inspect", lambda *args, **kwargs: info)
    primary = None
    original_stop = owner.stop_startup_observer
    if observer_denied:
        with pytest.raises(mod.auth_stack.contract.RehearsalBlocked) as caught:
            owner.docker("start", info["Id"])
        primary = mod._ten_failure(caught.value, owner.stage, owner)
        def denied(process, created):
            raise mod.psutil.AccessDenied(process.pid)
        monkeypatch.setattr(owner, "stop_startup_observer", denied)
    original_popen = subprocess.Popen
    calls = []
    def popen(argv, **kwargs):
        if argv[0] == "git":
            return original_popen(argv, **kwargs)
        assert argv[:5] == ["docker", "--host", "unix:///var/run/docker.sock", "logs", "--tail"]
        calls.append(argv)
        return original_popen([sys.executable, "-I", "-c", "import sys;sys.stdout.write('FATAL: password authentication failed Authorization: Bearer private-secret postgresql://u:private-secret@host/db '+ 'private-token'*4000)"], **kwargs)
    monkeypatch.setattr(mod.subprocess, "Popen", popen)
    try:
        records = runtime_container_metadata(mod.ROOT, owner.failure_containers())
    finally:
        monkeypatch.setattr(owner, "stop_startup_observer", original_stop)
        for process, created in owner.startup_observers:
            original_stop(process, created)
    assert "private-secret" not in json.dumps(records) and "private-token" not in json.dumps(records)
    assert "postgresql://" not in json.dumps(records) and "Authorization" not in json.dumps(records)
    if wrong_owner:
        assert calls == [] and records[0]["diagnostic_failure"]["reason"] == "ten_service_diagnostic_owner"
        assert "state_error" not in records[0]
    else:
        assert records[0]["state_error"]["text"] == "failed to initialize logging driver: credential=<redacted> <host-path>"
        assert records[0]["state_status"] == "created" and records[0]["state_pid"] == 0
        logs = records[0]["log_summary"]
        assert len(calls) == 1 and 0 < logs["captured_bytes"] <= 16384
        assert "postgres_fatal" in logs["codes"] and "postgres_authentication_failed" in logs["codes"]
        assert logs["capture_limit"] == "byte_ceiling"
        if observer_denied:
            assert records[0]["diagnostic_failure"]["exception_type"] == "AccessDenied"
            assert logs["observer_pid"] == owner.startup_observers[0][0].pid
            from scripts.ten_service_cloud_ci import runtime_evidence_diagnostics
            evidence = {"failure_diagnostic": primary, "container_diagnostics": records}
            for _ in range(3):
                evidence = runtime_evidence_diagnostics(mod.ROOT, evidence)
            assert evidence["failure_diagnostic"] == primary
            assert primary["reason"] == "docker_command_rejected"
            assert primary["command"]["codes"] == ["oci_runtime_create_failed", "permission_denied"]
            assert primary["command"]["os_error_numbers"] == [13]
        assert all(not mod.psutil.pid_exists(process.pid) for process, _ in owner.startup_observers)


def test_ten_execution_does_not_accept_supplied_receipts(ten_execution):
    request = {"admission": ten_execution.model.admission, "deadline_helpers": {}, "proofs": {"forged": True}}
    with pytest.raises(mod.smoke.SmokeFailure, match="execution_inputs"):
        mod.ten_service_execute(request, ten_execution.output, expected_commit=ten_execution.model.commit,
                                expected_tree=ten_execution.model.tree)
    assert ten_execution.events == [] and not ten_execution.output.exists()


def test_ten_executor_cloud_guard_precedes_all_mutation(monkeypatch, tmp_path, ten_model):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(mod, "TenServiceStack", lambda *a, **k: pytest.fail("CI guard reached owner"))
    with pytest.raises(mod.smoke.SmokeFailure, match="existing_ci_job"):
        mod.ten_service_execute({"admission": ten_model.admission, "deadline_helpers": {}}, tmp_path / "unused",
            expected_commit=ten_model.commit, expected_tree=ten_model.tree)
    assert not (tmp_path / "unused").exists()


@pytest.mark.parametrize("field,value", [("cpu_millicores", 1999), ("available_memory_bytes", 4544 * 1024**2 - 1),
                                      ("root_available_bytes", 9 * mod.TEN_GIB - 1)])
def test_ten_executor_capacity_drift_refuses_before_mutation(ten_execution, field, value):
    ten_execution.model.admission["observation"][field] = value
    with pytest.raises(mod.smoke.SmokeFailure, match="capacity_changed"):
        ten_execution.run()
    assert ten_execution.events == [] and not ten_execution.output.exists()


def test_ten_executor_requires_explicit_cli_apply(monkeypatch, tmp_path):
    monkeypatch.setattr(mod, "ten_service_execute", lambda *a, **k: pytest.fail("missing --execute reached runtime"))
    with pytest.raises(SystemExit):
        mod.main(["--ten-service-run", str(tmp_path / "input"), "--expected-commit", "a" * 40,
                  "--expected-tree", "b" * 40, "--output", str(tmp_path / "output")])


def test_ten_totp_standard_sha1_vector():
    # RFC6238 SHA1 example at59s, retaining its final six decimal digits.
    assert mod._ten_totp("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", 59) == "287082"


def test_ten_checker_rejects_old_seventeen_rows_claim(ten_model):
    readback = ten_model.record["readback"]
    readback.pop("session_sql_readbacks")
    readback["session_sql_rows"] = 17
    with pytest.raises(mod.smoke.SmokeFailure, match="protocol_readback"):
        ten_check(ten_model)


@pytest.mark.parametrize("failure_stage", [None, "create", "start"])
def test_ten_actual_create_adapter_and_retained_partial_cleanup(ten_model, tmp_path, failure_stage):
    import subprocess
    from copy import deepcopy
    plan = ten_plan(ten_model)
    service = "db" if failure_stage == "start" else "auth"
    plan["target_root"] = str(tmp_path / "owned")
    state = SimpleNamespace(containers={"foreign": {"Id": "f" * 64}}, network=None, commands=[])
    def docker(command, **kwargs):
        args = command[3:]
        state.commands.append(args)
        assert kwargs["env"] == mod.auth_stack.clean_env()
        def opt(key):
            return args[args.index(key) + 1]
        found = None
        if args[:2] == ["network", "inspect"]:
            found = state.network
        elif args[:2] == ["container", "inspect"]:
            found = next((v for n, v in state.containers.items() if args[2] in {n, v["Id"]}), None)
        elif args[:2] == ["network", "create"]:
            state.network = {"Id": "3" * 64, "Internal": True, "Containers": {}, "Labels":
                dict(args[i + 1].split("=", 1) for i, arg in enumerate(args) if arg == "--label")}
            return SimpleNamespace(returncode=0, stdout=state.network["Id"], stderr="")
        elif args[:2] == ["network", "rm"]:
            assert args[-1] == state.network["Id"] and not state.network["Containers"]
            state.network = None
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        elif args[0] == "create":
            assert "--pull=never" in args and opt("--platform") == "linux/amd64"
            assert opt("--restart") == "no" and opt("--log-driver") == "local"
            assert args.count("--log-opt") == 3
            assert all(option in args for option in ("max-size=16k", "max-file=1", "compress=false"))
            assert "--publish" not in args and "--volume" not in args
            image = plan["images"][service]["id"]
            info = deepcopy(ten_model.containers[service])
            info["Id"] = "a" * 64
            info["Config"].update(User=opt("--user"), Entrypoint=[opt("--entrypoint")], Cmd=args[args.index(image) + 1:],
                Labels=dict(args[i + 1].split("=", 1) for i, arg in enumerate(args) if arg == "--label"))
            info["Mounts"] = []
            info["State"]["Running"] = False
            state.containers[opt("--name")] = info
            state.network["Containers"][info["Id"]] = {}
            if failure_stage == "create":
                raise subprocess.TimeoutExpired(command, 1)
            return SimpleNamespace(returncode=0, stdout=info["Id"], stderr="")
        elif args[0] == "start":
            info = next(v for v in state.containers.values() if v["Id"] == args[1])
            if failure_stage == "start":
                info["State"].update(Running=False, ExitCode=128, OOMKilled=False)
                error = "Error response from daemon: OCI runtime create failed: error mounting /private: permission denied (os error 13) "
                return SimpleNamespace(returncode=1, stdout="", stderr=error + "x" * (257 - len(error)))
            info["State"]["Running"] = True
            return SimpleNamespace(returncode=0, stdout=info["Id"], stderr="")
        elif args[0] == "rm":
            assert args[1:3] == ["--force", "--volumes"] and args[-1] != "f" * 64
            key = next(n for n, v in state.containers.items() if v["Id"] == args[-1])
            state.network["Containers"].pop(state.containers.pop(key)["Id"])
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        else:
            pytest.fail("unexpected mutation " + args[0])
        return SimpleNamespace(returncode=0 if found else 1, stdout=json.dumps([found]) if found else "",
                               stderr="" if found else "Error: No such object: " + args[-1])
    owner = mod.TenServiceStack(plan, runner=docker)
    owner.private = tmp_path / "owned"
    owner.private.mkdir(mode=0o700)
    owner.create_network()
    mounts = mod._ten_database_files(owner) if service == 'db' else ()
    try:
        if failure_stage == "create":
            with pytest.raises(mod.auth_stack.contract.RehearsalBlocked, match="command_failed"):
                owner.create_service(service, {"SYNTHETIC_TOKEN": "private_fixture_value"}, mounts=mounts)
        elif failure_stage == "start":
            with pytest.raises(mod.auth_stack.contract.RehearsalBlocked, match="command_rejected") as caught:
                owner.create_service(service, {"SYNTHETIC_TOKEN": "private_fixture_value"}, mounts=mounts)
            diagnostic = mod._ten_failure(caught.value, owner.stage, owner)
            assert diagnostic["stage"] == "db_start" and diagnostic["reason"] == "docker_command_rejected"
            assert diagnostic["command"]["exit_code"] == 1 and diagnostic["command"]["captured_bytes"] == 257
            assert diagnostic["command"]["codes"] == ['docker_start_rejected', 'mount_failed', 'oci_runtime_create_failed', 'permission_denied']
            assert diagnostic["command"]["os_error_numbers"] == [13]
            container = next(v for n, v in state.containers.items() if n != "foreign")
            assert container["State"]["ExitCode"] == 128 and not container["State"]["OOMKilled"]
        else:
            identity = owner.create_service(service, {"SYNTHETIC_TOKEN": "private_fixture_value"}, mounts=mounts)
            assert owner.container_ids == {service: identity}
        assert len(owner.containers) == 1  # Registered even on ambiguous create failure.
        command = next(c for c in state.commands if c[0] == "create")
        if service == 'db':
            bind_options = [command[i + 1] for i, arg in enumerate(command) if arg == '--mount']
            assert len(bind_options) == len(mounts)
            assert all('dst=/etc/postgresql/' + name + ',readonly' in ' '.join(bind_options)
                for name in ('postgresql.conf', 'pg_hba.conf', 'pg_ident.conf', 'logging.conf'))
            image = plan['images']['db']['id']
            assert command[command.index(image) + 1:] == mod.TEN_ENTRYPOINT[1:] + plan['shipping_argv']['db']
        assert "private_fixture_value" not in " ".join(command)
        assert Path(command[command.index("--env-file") + 1]).stat().st_mode & 0o777 == 0o600
    finally:
        result = owner.cleanup()
    assert result["complete"] is True
    assert set(state.containers) == {"foreign"} and state.network is None and not owner.private.exists()


@pytest.mark.parametrize("role_status", [403, 401])
def test_ten_admin_role_oracle_runs_before_disable(role_status):
    import asyncio
    import base64

    import httpx
    state = {"disabled": False, "operator": "11111111-1111-1111-1111-111111111111",
             "target": "22222222-2222-2222-2222-222222222222"}
    def handler(request):
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else {}
        if path == "/auth/v1/admin/users" and method == "POST":
            state["operator_email"] = body["email"]
            return httpx.Response(200, json={"id": state["operator"]})
        if path == "/admin/users" and method == "POST":
            state["old_password"] = body["password"]
            return httpx.Response(200, json={"user_id": state["target"]})
        if path == "/auth/v1/token":
            if body["email"] == state["operator_email"]:
                return httpx.Response(200, json={"access_token": "synthetic-operator-token"})
            if body["password"] == state["old_password"]:
                return httpx.Response(400, json={})
            return httpx.Response(400 if state["disabled"] else 200, json={"access_token": "synthetic-editor-token"})
        if path == "/auth/v1/factors":
            return httpx.Response(200, json={"id": state["target"], "totp": {"secret": "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"}})
        if path.endswith("/challenge"):
            return httpx.Response(200, json={"id": "synthetic-challenge"})
        if path.endswith("/verify"):
            claims = base64.urlsafe_b64encode(json.dumps({"sub": state["operator"], "aal": "aal2"}).encode()).decode().rstrip("=")
            return httpx.Response(200, json={"access_token": "fixture." + claims + ".signature"})
        if path.endswith("/password"):
            return httpx.Response(200, json={})
        if path == "/admin/users" and method == "GET":
            assert state["disabled"] is False
            state["role_checked"] = True
            return httpx.Response(role_status, json={})
        if path.endswith("/active"):
            assert state["role_checked"] is True
            state["disabled"] = True
            return httpx.Response(200, json={})
        if path == "/auth/v1/admin/users/" + state["target"]:
            return httpx.Response(200, json={"banned_until": "synthetic-ban", "app_metadata": {"role": "editor"}})
        pytest.fail("unexpected HTTP workflow " + path)
    async def run():
        async with httpx.AsyncClient(base_url="http://fixture", transport=httpx.MockTransport(handler)) as client:
            return await mod._ten_admin_workflow(client, client, "synthetic-anon", "synthetic-service")
    if role_status == 403:
        result = asyncio.run(run())
        assert all(result.values()) and state["disabled"] is True
    else:
        with pytest.raises(mod.smoke.SmokeFailure, match="non_admin_accepted"):
            asyncio.run(run())
        assert state["disabled"] is False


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
    monkeypatch.setattr(mod, "ten_service_cpu_headroom", lambda **k: {"effective_millicores": 2000,
                        "hierarchy_complete": True})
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
