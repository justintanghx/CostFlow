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
        "PARENT_REVIEW_SHA256":"1"*64,"BUDGET_REVIEW_UTC":NOW.isoformat(),"FREE_MINUTES_REMAINING":"15","FREE_STORAGE_BYTES_REMAINING":str(128*1024)}


@pytest.mark.parametrize("field,value", [("GITHUB_ACTIONS","false"),("GITHUB_REPOSITORY","other/repo"),
    ("GITHUB_REF",native.base.ACTIVATION_REF),("GITHUB_RUN_ATTEMPT","2"),("MAX_INCREMENTAL_USD","1"),
    ("REVIEWED_PLAN","GitHubTeam"),("REVIEWED_ZERO_USD_STOP_USAGE","false"),("PARENT_REVIEW_SHA256",""),
    ("FREE_MINUTES_REMAINING",""),("FREE_MINUTES_REMAINING","14.9"),("FREE_MINUTES_REMAINING","NaN"),
    ("FREE_MINUTES_REMAINING","Infinity"),("FREE_MINUTES_REMAINING","2001"),("BUDGET_REVIEW_UTC",""),
    ("FREE_STORAGE_BYTES_REMAINING",""),("FREE_STORAGE_BYTES_REMAINING","131071"),("FREE_STORAGE_BYTES_REMAINING","NaN"),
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
    assert job["runs-on"]=="ubuntu-24.04" and workflow["permissions"]=={"contents":"read"}
    assert workflow["concurrency"]["group"]=="same-host-recovery-one-synthetic-qualification"
    assert all(job["env"][key]=="" for key in ("FROZEN_SOURCE_SHA","FROZEN_SOURCE_TREE","PARENT_REVIEW_SHA256","BUDGET_REVIEW_UTC","FREE_MINUTES_REMAINING","FREE_STORAGE_BYTES_REMAINING"))
    assert "workflow_dispatch" not in text and "secrets." not in text
    upload=job["steps"][-1]
    assert upload["with"]["retention-days"]==1
    assert upload["with"]["path"]=="${{ runner.temp }}/components-recovery-receipt/receipt.json"
    assert all("@" in step["uses"] and len(step["uses"].split("@")[-1])==40 for step in job["steps"] if "uses" in step)
    assert "native_same_host_supabase_recovery.py --run" not in text


def test_component_plan_reuses_actual_accepted_image_without_old_single_db_lane():
    plan=native.plan()
    assert plan["image"]==native.base.IMAGE and plan["image_id"]==native.base.IMAGE_ID
    assert plan["jobs"]==1 and plan["maximum_active_pg_containers"]==1
    assert plan["work_deadline_seconds"]+plan["owned_cleanup_reserve_seconds"]<13*60
    assert plan["maximum_receipt_bytes"]<=plan["maximum_result_bytes"]==128*1024
    assert plan["production_pgdata_limit_defined"] is False and plan["old_single_database_lane_invoked"] is False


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
    record={"schema":"costflow.synthetic_components_ci_receipt.v1","status":"passed","owned_container_cleanup":True,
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
