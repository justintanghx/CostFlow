import ast
import hashlib
import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from tests import native_same_host_components_recovery as native
from tests.test_same_host_restore_diagnostic import inputs  # noqa: F401

NOW=datetime(2026,10,4,9,tzinfo=UTC)


def reviewed():
    return {"GITHUB_ACTIONS":"true","GITHUB_REPOSITORY":"justintanghx/CostFlow","GITHUB_REF":native.ACTIVATION_REF,
        "GITHUB_RUN_ATTEMPT":"1","MAX_INCREMENTAL_USD":"0","REVIEWED_PLAN":"GitHubFree","REVIEWED_ZERO_USD_STOP_USAGE":"true",
        "PARENT_REVIEW_SHA256":"1"*64,"BUDGET_REVIEW_UTC":NOW.isoformat(),"FREE_MINUTES_REMAINING":"15","RESERVED_ARTIFACT_BYTES":str(128*1024)}


@pytest.mark.parametrize("field,value", [("GITHUB_ACTIONS","false"),("GITHUB_REPOSITORY","other/repo"),
    ("GITHUB_REF",native.base.ACTIVATION_REF),
    ("GITHUB_REF","refs/heads/cloud/same-host-components-template0-20261004"),
    ("GITHUB_REF","refs/heads/cloud/same-host-components-repaired-20261004"),
    ("GITHUB_REF","refs/heads/cloud/same-host-components-qualify-20261004"),("GITHUB_RUN_ATTEMPT","2"),("MAX_INCREMENTAL_USD","1"),
    ("REVIEWED_PLAN","GitHubTeam"),("REVIEWED_ZERO_USD_STOP_USAGE","false"),("PARENT_REVIEW_SHA256",""),
    ("FREE_MINUTES_REMAINING",""),("FREE_MINUTES_REMAINING","14.9"),("FREE_MINUTES_REMAINING","NaN"),
    ("FREE_MINUTES_REMAINING","Infinity"),("FREE_MINUTES_REMAINING","2001"),("BUDGET_REVIEW_UTC",""),
    ("RESERVED_ARTIFACT_BYTES",""),("RESERVED_ARTIFACT_BYTES","131071"),("RESERVED_ARTIFACT_BYTES","NaN"),
    ("BUDGET_REVIEW_UTC","2026-10-04T09:00:00")])
def test_native_component_guard_rejects_wrong_activation_or_unknown_spend(field,value):
    environment=reviewed()
    environment[field]=value
    with pytest.raises(native.restore.RestoreFailure):
        native.reviewed_ci(environment,NOW)


def test_parent_review_has_exact_job_cost_and_expiry():
    result=native.reviewed_ci(reviewed(),NOW+timedelta(hours=6))
    assert result["worst_job_minutes"]==15 and result["max_incremental_usd"]==0
    assert result["current_billing_api_read"] is False
    for when in (NOW-timedelta(seconds=1),NOW+timedelta(hours=6,seconds=1)):
        with pytest.raises(native.restore.RestoreFailure):
            native.reviewed_ci(reviewed(),when)


def test_component_workflow_is_disabled_single_job_readonly_and_frozen():
    path=native.ROOT/".github/workflows/same-host-components-synthetic.yml"
    text=path.read_text()
    workflow=yaml.safe_load(text)
    jobs=workflow["jobs"]
    assert set(jobs)=={"linux"}
    job=jobs["linux"]
    assert job["if"].startswith("false &&") and job["timeout-minutes"]==15
    trigger=workflow.get("on",workflow.get(True))
    assert trigger["push"]["branches"]==[native.ACTIVATION_REF.removeprefix("refs/heads/")]
    assert "github.ref == '"+native.ACTIVATION_REF+"'" in job["if"]
    assert job["runs-on"]=="ubuntu-24.04" and workflow["permissions"]=={"contents":"read"}
    assert workflow["concurrency"]["group"]=="same-host-recovery-one-synthetic-qualification"
    assert all(job["env"][key]=="" for key in ("FROZEN_SOURCE_SHA","FROZEN_SOURCE_TREE","PARENT_REVIEW_SHA256","BUDGET_REVIEW_UTC","FREE_MINUTES_REMAINING","RESERVED_ARTIFACT_BYTES"))
    assert "workflow_dispatch" not in text and "secrets." not in text
    upload=job["steps"][-1]
    assert upload["with"]["retention-days"]==1
    assert upload["if"]=="always()"
    assert upload["with"]["path"].splitlines()==[
        "${{ steps.evidence.outputs.receipt_path }}",
        "${{ steps.evidence.outputs.delivery_path }}"]
    assert job["steps"][-2]["if"]=="always()" and "--preserve-receipt" in job["steps"][-2]["run"]
    assert all("@" in step["uses"] and len(step["uses"].split("@")[-1])==40 for step in job["steps"] if "uses" in step)
    assert "native_same_host_supabase_recovery.py --run" not in text


def test_component_plan_reuses_actual_accepted_image_without_old_single_db_lane():
    plan=native.plan()
    assert plan["image"]==native.base.IMAGE and plan["image_id"]==native.base.IMAGE_ID
    assert plan["jobs"]==1 and plan["maximum_active_pg_containers"]==1
    assert plan["work_deadline_seconds"]+plan["owned_cleanup_reserve_seconds"]<13*60
    assert plan["maximum_receipt_bytes"]<=plan["maximum_result_bytes"]==128*1024
    assert plan["production_pgdata_limit_defined"] is False and plan["old_single_database_lane_invoked"] is False
    assert plan["source_template"]=="template0" and plan["bootstrap_database_seeded_or_data_dumped"] is False
    assert plan["bootstrap_schema_only_dump"] is True and plan["maximum_toc_bytes"]==64*1024
    assert set(plan["source_databases"])=={"postgres","_supabase"}
    assert set(plan["source_databases"].values()).isdisjoint({"postgres","_supabase","template0","template1"})


@pytest.mark.parametrize("field,value", [
    ("extensions",["plpgsql","pg_graphql"]),("schemas",["graphql_public","public"]),
    ("event_triggers",1),("event_triggers",None),("relations",1),("routines",1),("types",1),("event_triggers",False),
])
def test_source_baseline_blocks_unexpected_bootstrap_state(field,value):
    baseline={"extensions":["plpgsql"],"schemas":["public"],"event_triggers":0,"relations":0,"routines":0,"types":0}
    baseline[field]=value
    with pytest.raises(native.restore.RestoreFailure,match="ci_source_template0_not_clean"):
        native.checked_source_baseline(json.dumps(baseline))


def test_synthetic_component_artifacts_use_real_helper_plan_validation(inputs):  # noqa: F811 -- reuse retained pytest fixture
    state=inputs["state"]
    dumps={"postgres":native.descriptor(inputs["dump"]),"_supabase":native.artifact(state,"pooler.dump",b"PGDMP-native-synthetic-pooler")}
    raw=native.artifact(state,"globals.raw.sql",native.GLOBALS.encode())
    outputs={name:(json.dumps({"fixture":name})+"\n").encode() for name in ("globals","postgres","_supabase")}
    plan,coverage=native.build_components(state,dumps,raw,outputs)
    coverage_path=state/"native-coverage.json"
    plan["coverage"]={"path":str(coverage_path),"sha256":native.base.write_private(coverage_path,coverage)}
    path=state/"native-components.json"
    sha=native.persist_component_plan(state,path.name,plan)["sha256"]
    assert list(json.loads(path.read_bytes())["databases"])==["postgres","_supabase"]
    budget={**inputs["budget"],"schema":"costflow.same_host_components_budget.v1","components_plan_sha256":sha,
        "image":native.IMAGE,"image_id":native.IMAGE_ID,"memory_mib":768,"pgdata_tmpfs_mib":256}
    resolved=native.restore._component_plan(path,sha,budget=budget)
    assert len(resolved["databases"])==2 and sum(len(rows) for rows in resolved["archive_members"].values())==6
    for name in dumps:
        assert resolved["databases"][name]["sequences"]==[{"schema":"public","name":"fixture_sequence","last_value":41,"is_called":False}]
        assert resolved["databases"][name]["oracle"]["expected_stdout_sha256"]==hashlib.sha256(outputs[name]).hexdigest()
    assert all(Path(value["path"]).stat().st_mode&0o777==0o600 for value in plan["archives"].values())


@pytest.mark.parametrize("change", ["missing_check","production","missing_cleanup","oversize"])
def test_receipt_cannot_promote_incomplete_or_production_results(tmp_path,change):
    record={"schema":"costflow.synthetic_components_ci_receipt.v2","status":"passed","owned_container_cleanup":True,
        "production_backup_restore_qualified":False,"full_stack_qualified":False,"production_data_used":False,
        "checks":dict.fromkeys(native.CHECKS,True)}
    if change=="missing_check":
        record["checks"].pop(native.CHECKS[-1])
    elif change=="production":
        record["production_data_used"]=True
    elif change=="missing_cleanup":
        record["owned_container_cleanup"]=False
    else:
        record["unbounded"]="x"*native.base.TEXT_MAX
    (tmp_path/"receipt.json").write_text(json.dumps(record))
    with pytest.raises(native.restore.RestoreFailure):
        native.validate(tmp_path)


@pytest.fixture
def complete_receipt():
    record={"schema":"costflow.synthetic_components_ci_receipt.v2","status":"passed","owned_container_cleanup":True,
        "production_backup_restore_qualified":False,"full_stack_qualified":False,"production_data_used":False,
        "checks":dict.fromkeys(("exact_image_id","native_clean_template0_sources",
            "native_pg_restore_failure_cleanup","native_late_oracle_failure_cleanup"),True),
        "cases":{case:{"expectation":"passed","owned_cleanup_and_reserve_verified":True} for case in native.plan()["cases"]},
        "source_fixture_baselines":{name:{"extensions":["plpgsql"],"schemas":["public"],"event_triggers":0,
            "relations":0,"routines":0,"types":0} for name in native.SOURCE_DATABASES},
        "bootstrap_graphql_catalog":{"extension":None,"routine_count":0,"routines":None},
        "dump_toc_summaries":{name:{**native.summarize_toc(b"1; 0 0 SCHEMA - public supabase_admin\n"),
            "dump_bytes":5,"dump_sha256":"1"*64} for name in ("bootstrap",*native.SOURCE_DATABASES)}}
    record["checks"].update(dict.fromkeys(native.POSITIVE_COMPONENT_CHECKS,True))
    native.SQLJournal(record)
    return record


def test_complete_positive_receipt_preserves_files_flag_and_required_metadata(tmp_path,complete_receipt):
    record=complete_receipt
    path=tmp_path/"receipt.json"
    path.write_text(json.dumps(record))
    assert native.validate(tmp_path)["checks"]["native_files_and_final_tree"] is True
    record["checks"].pop("native_files_and_final_tree")
    path.write_text(json.dumps(record))
    with pytest.raises(native.restore.RestoreFailure,match="receipt_complete"):
        native.validate(tmp_path)


def test_native_operation_labels_are_accepted_in_complete_receipt(tmp_path,complete_receipt):
    run=next(node for node in ast.parse(Path(native.__file__).read_text()).body
        if isinstance(node,ast.FunctionDef) and node.name=="run")
    labels=set()
    for node in ast.walk(run):
        if isinstance(node,ast.Call):
            values={key.arg:key.value.value for key in node.keywords
                if isinstance(key.value,ast.Constant) and type(key.value.value) is str}
            if "operation" in values:
                labels.add((values.get("stage","source"),values["operation"]))
        elif isinstance(node,ast.Assign) and any(isinstance(target,ast.Name) and target.id=="sql_context" for target in node.targets):
            if isinstance(node.value,ast.Tuple) and all(isinstance(value,ast.Constant) and type(value.value) is str
                    for value in node.value.elts[:2]):
                labels.add(tuple(value.value for value in node.value.elts[:2]))
    assert labels
    journal=native.SQLJournal(complete_receipt)
    for stage,operation in sorted(labels):
        journal.record({"stage":stage,"operation":operation,"returncode":0,"sqlstate":None})
    path=tmp_path/"receipt.json"
    path.write_text(json.dumps(complete_receipt))
    native.validate(tmp_path)
    journal.data["events"][0]["operation"]="source_template0_baseline"
    path.write_text(json.dumps(complete_receipt))
    with pytest.raises(native.restore.RestoreFailure,match="receipt_sql_operation_contract"):
        native.validate(tmp_path)


@pytest.mark.parametrize("fault", ["missing_dump_sha","missing_dump_bytes","invalid_dump_sha","boolean_dump_bytes",
    "boolean_toc_bytes","boolean_count","missing_toc_field","unknown_toc_field","inconsistent_selection",
    "empty_catalog","boolean_routine_count","missing_catalog","catalog_rows_mismatch"])
def test_passed_receipt_blocks_missing_or_invalid_source_metadata(tmp_path,complete_receipt,fault):
    summary=complete_receipt["dump_toc_summaries"]["bootstrap"]
    if fault=="missing_dump_sha":
        summary.pop("dump_sha256")
    elif fault=="missing_dump_bytes":
        summary.pop("dump_bytes")
    elif fault=="invalid_dump_sha":
        summary["dump_sha256"]="x"*64
    elif fault=="boolean_dump_bytes":
        summary["dump_bytes"]=True
    elif fault=="boolean_toc_bytes":
        summary["toc_bytes"]=True
    elif fault=="boolean_count":
        summary["entry_count"]=True
    elif fault=="missing_toc_field":
        summary.pop("toc_sha256")
    elif fault=="unknown_toc_field":
        summary["unexpected"]="private-looking-text"
    elif fault=="inconsistent_selection":
        summary["graphql_wrapper_acl_count"]=1
    elif fault=="empty_catalog":
        complete_receipt["bootstrap_graphql_catalog"]={}
    elif fault=="boolean_routine_count":
        complete_receipt["bootstrap_graphql_catalog"]["routine_count"]=False
    elif fault=="missing_catalog":
        complete_receipt.pop("bootstrap_graphql_catalog")
    else:
        complete_receipt["bootstrap_graphql_catalog"]["routine_count"]=1
    (tmp_path/"receipt.json").write_text(json.dumps(complete_receipt))
    with pytest.raises(native.restore.RestoreFailure):
        native.validate(tmp_path)


def test_passed_receipt_rejects_graphql_entries_in_clean_fixture(tmp_path,complete_receipt):
    complete_receipt["dump_toc_summaries"]["postgres"]={
        **native.summarize_toc(b"1; 0 0 EXTENSION - pg_graphql supabase_admin\n"),
        "dump_bytes":5,"dump_sha256":"1"*64}
    (tmp_path/"receipt.json").write_text(json.dumps(complete_receipt))
    with pytest.raises(native.restore.RestoreFailure,match="receipt_clean_fixture_graphql_in_dump"):
        native.validate(tmp_path)


def test_toc_summary_records_only_fixed_public_graphql_metadata_and_binds_full_bytes():
    raw=b"""; dump header
1; 0 0 EXTENSION - pg_graphql supabase_admin
2; 0 0 ACL graphql_public FUNCTION graphql(\"operationName\" text, query text, variables jsonb, extensions jsonb) supabase_admin
3; 0 0 TABLE DATA public unrelated_name secret-looking-unselected-value
"""
    result=native.summarize_toc(raw)
    assert result["toc_sha256"]==hashlib.sha256(raw).hexdigest() and result["entry_count"]==3
    assert result["graphql_wrapper_definition_count"]==0 and result["graphql_wrapper_acl_count"]==1
    assert result["pg_graphql_extension_count"]==1 and len(result["selected_public_graphql_entries"])==2
    assert "secret-looking" not in json.dumps(result) and result["sql_or_data_rows_recorded"] is False


def test_toc_summary_does_not_select_similar_extension_or_function_names():
    raw=b"1; 0 0 EXTENSION - pg_graphql_extra supabase_admin\n2; 0 0 FUNCTION graphql_public graphql_extra(text) supabase_admin\n"
    summary=native.summarize_toc(raw)
    assert summary["entry_count"]==2 and summary["selected_public_graphql_entries"]==[]
    assert summary["pg_graphql_extension_count"]==summary["graphql_wrapper_definition_count"]==0


@pytest.mark.parametrize("owner", ["","-","supabase_admin"])
def test_toc_summary_counts_exact_extension_with_empty_or_present_owner(owner):
    raw=("2; 3079 16390 EXTENSION - pg_graphql "+owner+"\n").encode()
    summary=native.summarize_toc(raw)
    assert summary["pg_graphql_extension_count"]==1
    assert summary["selected_public_graphql_entries"]==[raw.decode().rstrip("\n")]
    native.validate_toc_summary({**summary,"dump_bytes":5,"dump_sha256":"1"*64},complete=True)


@pytest.mark.parametrize("raw", [b"",b"x"*(native.TOC_MAX+1),
    b"1; 0 0 ACL graphql_public FUNCTION graphql("+b"x"*256+b") supabase_admin",
    b"1; 0 0 EXTENSION - pg_graphql supabase_admin\n"*9])
def test_toc_summary_stops_on_unknown_or_oversized_selection(raw):
    with pytest.raises(native.restore.RestoreFailure):
        native.summarize_toc(raw)


def test_disabled_run_rejects_before_file_or_process_mutation(tmp_path,monkeypatch):
    monkeypatch.setattr(native.os,"environ",{})
    def forbidden(*_,**__):
        pytest.fail("unapproved run must not touch Docker or create output")
    monkeypatch.setattr(native.subprocess,"check_output",forbidden)
    target=tmp_path/"no-output"
    assert native.main(["--run","--output",str(target)])==2
    assert not target.exists()


@pytest.mark.parametrize("discovery", ["a"*12,"a"*64+"\n"+"b"*64,"bad-id"])
def test_cleanup_rejects_truncated_multiline_or_unknown_id_before_remove(discovery):
    calls=[]
    def runner(argv,**_):
        calls.append(argv)
        assert argv[1]=="ps" and "--no-trunc" in argv
        return subprocess.CompletedProcess(argv,0,stdout=discovery,stderr="")
    with pytest.raises(native.restore.RestoreFailure,match="ci_cleanup_full_owned_id_required"):
        native.cleanup_owned_name(runner,"fixture-name","fixture-run","1"*64)
    assert len(calls)==1


def test_cleanup_verifies_and_removes_exact_full_owned_id_then_requires_absence():
    calls=[]
    cid="a"*64
    def runner(argv,**_):
        calls.append(argv)
        if argv[1]=="ps":
            assert "--no-trunc" in argv
            output=cid if len(calls)==1 else ""
        elif argv[1]=="inspect":
            output=f"{cid}|/fixture-name|{native.IMAGE_ID}|fixture-run|{'1'*64}"
        else:
            assert argv==["docker","rm","--force",cid]
            output=""
        return subprocess.CompletedProcess(argv,0,stdout=output,stderr="")
    native.cleanup_owned_name(runner,"fixture-name","fixture-run","1"*64)
    assert [call[1] for call in calls]==["ps","inspect","rm","ps"]


@pytest.mark.parametrize("command,tool", [(["docker","exec","a"*64,"psql"],"psql"),
    (["docker","exec","-i","a"*64,"psql"],"psql"),
    (["docker","exec","--user","0:0","a"*64,"pg_restore"],"pg_restore"),
    (["docker","exec","-i","--user","0:0","a"*64,"psql"],"psql"),
    (["docker","exec","--privileged","a"*64,"psql"],"docker")])
def test_candidate_exec_diagnostics_do_not_misclassify_stdin_or_root_forms(command,tool):
    assert native.command_tool(command)==tool
    if tool!="docker":
        assert native.command_operation(command)=="exec_"+tool


@pytest.mark.parametrize("error", [OSError(13,"synthetic private message"),subprocess.TimeoutExpired("private argv",1),native.restore.RestoreFailure("command_timed_out")])
def test_persistent_sql_error_observer_cannot_mask_original_exception(error):
    record={}
    journal=native.SQLJournal(record)
    journal.observer("globals","apply_globals")(returncode=None,stderr=b"",stderr_bytes=0,error=error)
    event=journal.data["events"][0]
    assert event["returncode"] is None and event["sqlstate"] is None
    assert event["exception_type"]==type(error).__name__
    assert "private" not in json.dumps(record)


def test_sqlstate_observer_uses_only_explicit_verbose_server_code_and_retains_bounded_safe_stderr():
    record={}
    journal=native.SQLJournal(record)
    journal.observer("globals","executor_before_globals")(returncode=3,
        stderr=b'psql:<stdin>:2: ERROR:  42703: column "rolconfig" does not exist\nLOCATION:  errorMissingColumn, parse_relation.c:3665\n',stderr_bytes=125,error=None)
    event=journal.data["events"][0]
    assert event["returncode"]==3 and event["sqlstate"]=="42703" and "rolconfig" in event["stderr"]
    assert native.restore._component_sqlstate(b'ERROR: column 42703 does not exist') is None
    secret=native.SQLJournal({})
    secret.observer("globals","apply_globals")(returncode=3,stderr=b'ERROR: password=synthetic-value',stderr_bytes=32,error=None)
    assert "synthetic-value" not in json.dumps(secret.data)


def test_sql_journal_stops_before_capacity_and_never_evicts_prior_operations():
    journal=native.SQLJournal({})
    for _ in range(20):
        journal.require_room()
        journal.observer("database","database_oracle")(returncode=0,stderr=b"",stderr_bytes=0,error=None)
    original=list(journal.data["events"])
    journal.data["synthetic_test_padding"]="x"*(native.SQL_JOURNAL_MAX-native.journal_bytes(journal.data)-400)
    with pytest.raises(native.restore.RestoreFailure,match="ci_sql_journal_bound"):
        journal.require_room()
    with pytest.raises(native.restore.RestoreFailure,match="ci_sql_journal_bound"):
        journal.observer("database","restore_dump")(returncode=1,stderr=b"x"*4096,stderr_bytes=4096,error=None)
    assert native.journal_bytes(journal.data)<=native.SQL_JOURNAL_MAX
    assert journal.data["events"][:-1]==original and journal.data["events"][-1]["returncode"]==1
    assert journal.data["events"][-1]["stderr_truncated"] is True


def test_isolated_cases_collect_three_outcomes_after_first_unexpected_sql_failure():
    calls=[]
    outcomes={}
    failures=[]
    def execute(case):
        calls.append(("execute",case))
        if case=="positive":
            raise native.restore.RestoreFailure("component_sql_execution_failed")
        outcomes[case]={"expectation":"passed"}
    passed=native.run_isolated_cases(["positive","corrupt","late"],execute=execute,
        cleanup=lambda case:calls.append(("cleanup",case)),capacity=lambda:None,outcomes=outcomes,
        on_failure=lambda case,error:failures.append((case,error.error_code)))
    assert passed is False and list(outcomes)==["positive","corrupt","late"]
    assert calls==[(action,case) for case in ("positive","corrupt","late") for action in ("execute","cleanup")]
    assert outcomes["positive"]["owned_cleanup_and_reserve_verified"] is True
    assert failures==[("positive","component_sql_execution_failed")]


@pytest.mark.parametrize("gate", ["cleanup","capacity","diagnostic_storage_binding_changed","ci_sql_journal_bound"])
def test_isolated_cases_stop_and_name_unrun_siblings_when_safety_is_unknown(gate):
    outcomes={}
    executions=[]
    def execute(case):
        executions.append(case)
        if gate not in {"cleanup","capacity"}:
            raise native.restore.RestoreFailure(gate)
    def cleanup(case):
        if gate=="cleanup":
            raise native.restore.RestoreFailure("ci_owned_absence_failed")
    def capacity():
        if gate=="capacity":
            raise native.restore.RestoreFailure("ci_component_reserve")
    with pytest.raises(native.restore.RestoreFailure):
        native.run_isolated_cases(["positive","corrupt","late"],execute=execute,cleanup=cleanup,capacity=capacity,outcomes=outcomes)
    assert executions==["positive"]
    assert outcomes["corrupt"]["status"]==outcomes["late"]["status"]=="not_run_unsafe"


def test_final_receipt_trims_only_rolling_diagnostics_preserving_sql_cases_and_cleanup(tmp_path):
    receipt={"status":"blocked","owned_container_cleanup":True,"cases":{"positive":{"error_code":"synthetic"}},
        "synthetic_test_other_bound_facts":"x"*(12*1024)}
    journal=native.SQLJournal(receipt)
    journal.data["synthetic_test_padding"]="j"*(31*1024)
    diagnostics=native.base.Diagnostics(receipt)
    for _ in range(30):
        diagnostics.append({"kind":"command","stderr":"d"*700})
    journal_before=json.dumps(journal.data)
    native.fit_receipt_diagnostics(receipt,diagnostics)
    native.base.write_receipt(receipt,diagnostics,{"output":tmp_path,"written":False})
    raw=(tmp_path/"receipt.json").read_bytes()
    record=json.loads(raw)
    assert len(raw)<=native.base.TEXT_MAX and record["sql_journal"]==json.loads(journal_before)
    assert record["owned_container_cleanup"] is True and record["cases"]==receipt["cases"]
    assert record["diagnostics"]["events_dropped"]>0


def test_fixed_source_and_three_case_journal_has_room_without_dropping_operations():
    journal=native.SQLJournal({})
    phases=[("source",19),("components_positive",28),("corrupt_secondary_dump",15),("late_primary_oracle_drift",26)]
    for case,count in phases:
        journal.case=case
        for index in range(count):
            journal.require_room()
            # Representative fixed SQL inputs; createdb/restore commands have no stdin hash.
            payload=b"synthetic" if index%4 else None
            error=b"pg_restore: error: unsupported version (0.0) in file header\n" if case=="corrupt_secondary_dump" and index==count-1 else b""
            journal.observer("database" if case!="source" else "source","database_oracle_final",1,payload)(
                returncode=1 if error else 0,stderr=error,stderr_bytes=len(error),error=None)
    assert len(journal.data["events"])==88 and native.journal_bytes(journal.data)<=native.SQL_JOURNAL_MAX
    assert {event["case"] for event in journal.data["events"]}=={case for case,_ in phases}
