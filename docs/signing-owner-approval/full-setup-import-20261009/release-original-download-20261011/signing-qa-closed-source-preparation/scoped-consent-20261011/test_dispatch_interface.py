"""Inert authenticated selector injection; no dispatch, credential or native I/O."""

import copy
import datetime as dates
import importlib.util
import io
import json
import socket
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parent
spec = importlib.util.spec_from_file_location("scope_fixture_only", ROOT / "test_scoped_consent.py")
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)
b = fixtures.b


@pytest.fixture(autouse=True)
def no_external_effects(monkeypatch):
    def deny(*args, **kwargs):
        raise AssertionError("No network/process/native operations in interface tests")
    monkeypatch.setattr(socket, "socket", deny)
    monkeypatch.setattr(socket, "create_connection", deny)
    monkeypatch.setattr(subprocess, "run", deny)
    monkeypatch.setattr(subprocess, "Popen", deny)


def selected(tmp, role="issuer"):
    h = fixtures.Harness(tmp)
    h.start = dates.datetime(2026, 10, 12, tzinfo=dates.UTC)
    h.qenv["BATCH_STARTED_UTC"] = h.stamp()
    for job in h.jobs.values(): job["started_at"] = h.start.isoformat().replace("+00:00", "Z")
    h.scope.update(scope_id=b.DECISION_ID, approved_utc=b.APPROVED_AT, product_source=b.DECISION_PRODUCT,
                   expires_utc=(h.start + dates.timedelta(seconds=3600)).isoformat().replace("+00:00", "Z"))
    for name in ("qa-approval.json", "outer-approval.json"):
        value=json.loads(h.parts[name]); value["source"]=b.DECISION_PRODUCT
        if name.startswith("qa"):
            value.update(scope_id=b.DECISION_ID, approved_utc=b.APPROVED_AT)
            (h.trust.ROOT/h.trust.TEMPLATE).write_bytes(h.raw(value))
        else: (h.outer.ROOT/"scripts/cloud_windows_outer_approval.disabled.json").write_bytes(h.raw(value))
        h.parts[name]=h.raw(value)
    h.scope["approval_hashes"]={"qa":b.digest(h.parts["qa-approval.json"]),"outer":b.digest(h.parts["outer-approval.json"])}
    h.freeze()
    pin_raw=b.encoded(h.config)
    env=dict(h.ienv if role=="issuer" else h.qenv)
    env.update(ISSUER_PIN_JSON=pin_raw.decode(),ISSUER_PIN_SHA256=b.digest(pin_raw),
               OWNER_AUTHORIZATION_JSON=h.parts["owner-authorization.json"].decode(),
               QA_APPROVAL_JSON=h.parts["qa-approval.json"].decode(),OUTER_APPROVAL_JSON=h.parts["outer-approval.json"].decode())
    inputs={"issuer_pin_json":env["ISSUER_PIN_JSON"],"issuer_pin_sha256":env["ISSUER_PIN_SHA256"],
            "owner_authorization_json":env["OWNER_AUTHORIZATION_JSON"],"owner_authorization_sha256":env["OWNER_AUTHORIZATION_SHA256"],
            "owner_batch_sha256":env["OWNER_BATCH_SHA256"]}
    if role=="issuer":inputs.update(qa_run_id="11",qa_approval_json=env["QA_APPROVAL_JSON"],outer_approval_json=env["OUTER_APPROVAL_JSON"])
    event={"repository":{"full_name":b.REPOSITORY},"sender":{"login":b.OWNER,"type":"User"},"ref":env["GITHUB_REF"],"inputs":inputs}
    event_path=tmp/"platform-event.json";event_path.write_bytes(b.encoded(event));env["GITHUB_EVENT_PATH"]=str(event_path)
    h.runs[11]["display_title"]=b.QA_DECISION_TITLE
    step_name=b.selector_step_name(env["OWNER_AUTHORIZATION_SHA256"],env["ISSUER_PIN_SHA256"])
    rid=22 if role=="issuer" else 11
    h.jobs[rid]["steps"]=[{"name":step_name,"status":"in_progress","conclusion":None}]
    original=h.open
    def open_metadata(url,headers,timeout):
        route=url.split(b.REPOSITORY+"/",1)[1]
        if route.startswith("actions/runs?"):
            rows=[copy.deepcopy(r) for r in [*h.runs.values(),*h.extra_runs]]
            return type("Reply",(),{"status":200,"headers":{},"stream":io.BytesIO(json.dumps({"total_count":len(rows),"workflow_runs":rows}).encode())})()
        return original(url,headers,timeout)
    h.open=open_metadata
    target=tmp/"fresh-materializer";target.mkdir()
    return h,env,event,event_path,target,rid


@pytest.mark.parametrize("role",["qa","issuer"])
def test_authenticated_owner_selection_materializes_originals_without_source_rewrite(tmp_path,role):
    h,env,event,path,target,rid=selected(tmp_path,role)
    source_before=b.Path(b.__file__).read_bytes()
    proof=b.dispatch_materialize(env,target,h.modules,transport=h,clock=h.clock,now=h.now)
    destination=target/("costflow-qa-exact-run-owner" if role=="issuer" else "costflow-qa-exact-run-receiver")
    assert (destination/"owner-authorization.json").read_bytes()==h.parts["owner-authorization.json"]
    assert (destination/"issuer-pin.json").read_bytes()==env["ISSUER_PIN_JSON"].encode()
    assert proof["approval"] is False and proof["actor"]==b.OWNER and proof["approved_utc"]==b.APPROVED_AT
    assert proof["owner_authorization_sha256"]==env["OWNER_AUTHORIZATION_SHA256"]
    assert b.Path(b.__file__).read_bytes()==source_before
    if role=="issuer":assert (destination/"material/qa-approval.json").read_bytes()==h.parts["qa-approval.json"]


@pytest.mark.parametrize("case,code",[("sender","DISPATCH_ORIGIN"),("metadata_actor","RUN_PROVENANCE"),
    ("source","RUN_PROVENANCE"),("event_selector","DISPATCH_INPUT_DRIFT"),("body_drift","DISPATCH_HASH"),
    ("pin_drift","CONFIG_HASH"),("step_selector","DISPATCH_STEP_PROOF"),("decision","APPROVED_DECISION"),
    ("second_decision_run","DECISION_ALREADY_CONSUMED")])
def test_self_consistent_data_without_correct_independent_provenance_rejects(tmp_path,case,code):
    h,env,event,path,target,rid=selected(tmp_path)
    if case=="sender":event["sender"]["login"]="other"
    if case=="metadata_actor":h.runs[rid]["actor"]["login"]="other"
    if case=="source":h.runs[rid]["head_sha"]="0"*40
    if case=="event_selector":event["inputs"]["owner_authorization_sha256"]="0"*64
    if case=="body_drift":env["OWNER_AUTHORIZATION_JSON"]+=" "
    if case=="pin_drift":env["ISSUER_PIN_JSON"]+=" "
    if case=="step_selector":h.jobs[rid]["steps"][0]["name"]=b.selector_step_name("0"*64,env["ISSUER_PIN_SHA256"])
    if case=="decision":
        grant=json.loads(env["OWNER_AUTHORIZATION_JSON"]);grant["scope_id"]="0"*64
        raw=h.raw(grant);env["OWNER_AUTHORIZATION_JSON"]=raw.decode();env["OWNER_AUTHORIZATION_SHA256"]=b.digest(raw)
        config=json.loads(env["ISSUER_PIN_JSON"]);config["owner_authorization_sha256"]=b.digest(raw)
        pin=b.encoded(config);env["ISSUER_PIN_JSON"]=pin.decode();env["ISSUER_PIN_SHA256"]=b.digest(pin)
    if case=="second_decision_run":
        row=copy.deepcopy(h.runs[11]);row.update(id=33,run_number=32);h.extra_runs.append(row)
    path.write_bytes(b.encoded(event))
    with pytest.raises(b.Rejected,match=code):b.dispatch_materialize(env,target,h.modules,transport=h,clock=h.clock,now=h.now)
    assert not (target/"costflow-qa-exact-run-owner").exists()


def test_frozen_workflow_bytes_use_selector_parameters_and_expand_no_permission():
    for p in (ROOT/"candidate/.github/workflows").glob("*.yml"):
        raw=p.read_bytes();workflow=yaml.safe_load(raw);job=next(iter(workflow["jobs"].values()))
        assert workflow["permissions"]=={} and job["permissions"]=={"actions":"read"} and job["if"] is False
        inputs=workflow["on"]["workflow_dispatch"]["inputs"]
        assert {"owner_authorization_sha256","issuer_pin_json","issuer_pin_sha256"}<=inputs.keys()
        step=next(s for s in job["steps"] if s.get("name","").startswith("Select prior grant"))
        assert step["env"]["ISSUER_PIN_JSON"]=="${{ inputs.issuer_pin_json }}"
        assert step["env"]["ISSUER_PIN_SHA256"]=="${{ inputs.issuer_pin_sha256 }}"
        assert step["env"]["OWNER_AUTHORIZATION_SHA256"]=="${{ inputs.owner_authorization_sha256 }}"
        assert '"materialize"' in step["run"]
        # Different valid runtime values are carried as data; no source substitution.
        for variant in ("a"*64,"b"*64):
            runtime={"owner_authorization_sha256":variant,"issuer_pin_sha256":"c"*64,"issuer_pin_json":"{}"}
            assert runtime["owner_authorization_sha256"].encode() not in raw
            assert p.read_bytes()==raw


def test_materializer_replay_preserves_existing_originals(tmp_path):
    h,env,event,path,target,rid=selected(tmp_path)
    b.dispatch_materialize(env,target,h.modules,transport=h,clock=h.clock,now=h.now)
    original={p.relative_to(target):p.read_bytes() for p in target.rglob("*") if p.is_file()}
    with pytest.raises(b.Rejected,match="DISPATCH_REPLAY"):
        b.dispatch_materialize(env,target,h.modules,transport=h,clock=h.clock,now=h.now)
    assert original=={p.relative_to(target):p.read_bytes() for p in target.rglob("*") if p.is_file()}


@pytest.mark.parametrize("failure",["history","timeout"])
def test_provenance_must_complete_within_bounded_read_window(tmp_path,failure):
    h,env,event,path,target,rid=selected(tmp_path)
    original=h.open
    def stale(url,headers,timeout):
        if failure=="timeout":h.t+=61
        return original(url,headers,timeout)
    h.open=stale
    if failure=="history":h.incomplete_history=True
    with pytest.raises(b.Rejected):
        b.dispatch_materialize(env,target,h.modules,transport=h,clock=h.clock,now=h.now)
    assert not (target/"costflow-qa-exact-run-owner").exists()


def test_selector_publication_absent_then_queued_then_visible_same_run(tmp_path):
    h,env,event,path,target,rid=selected(tmp_path)
    started = h.clock()
    exact=dict(h.jobs[rid]["steps"][0]);h.jobs[rid]["steps"]=[]
    transitions=[]
    def publish(seconds):
        transitions.append(seconds);h.t+=seconds
        h.jobs[rid]["steps"]=[dict(exact,status="queued" if len(transitions)==1 else "in_progress")]
    proof=b.dispatch_materialize(env,target,h.modules,transport=h,clock=h.clock,now=h.now,pause=publish)
    assert proof["run_id"]==str(rid) and transitions==[1.0,1.0] and h.t-started==2


def test_selector_never_published_expires_original_deadline_without_write(tmp_path):
    h,env,event,path,target,rid=selected(tmp_path);h.jobs[rid]["steps"]=[]
    started = h.clock()
    def pending(seconds):h.t+=seconds
    with pytest.raises(b.Rejected):
        b.dispatch_materialize(env,target,h.modules,transport=h,clock=h.clock,now=h.now,pause=pending)
    assert h.t-started==60 and not (target/"costflow-qa-exact-run-owner").exists()


@pytest.mark.parametrize("conflict",["duplicate","terminal_step","cancelled_run","changed_source"])
def test_selector_conflicts_reject_immediately_without_wait(tmp_path,conflict):
    h,env,event,path,target,rid=selected(tmp_path)
    started = h.clock()
    if conflict=="duplicate":h.jobs[rid]["steps"]*=2
    if conflict=="terminal_step":h.jobs[rid]["steps"][0].update(status="completed",conclusion="failure")
    if conflict=="cancelled_run":h.runs[rid].update(status="completed",conclusion="cancelled")
    if conflict=="changed_source":h.runs[rid]["head_sha"]="0"*40
    def forbidden(seconds):raise AssertionError("Conflict must reject immediately")
    with pytest.raises(b.Rejected):
        b.dispatch_materialize(env,target,h.modules,transport=h,clock=h.clock,now=h.now,pause=forbidden)
    assert h.t==started and not (target/"costflow-qa-exact-run-owner").exists()


def test_selector_wait_reauthenticates_actor_after_publication_delay(tmp_path):
    h,env,event,path,target,rid=selected(tmp_path);h.jobs[rid]["steps"]=[]
    started = h.clock()
    def conflict(seconds):
        h.t+=seconds;h.runs[rid]["actor"]["login"]="other"
    with pytest.raises(b.Rejected,match="RUN_PROVENANCE"):
        b.dispatch_materialize(env,target,h.modules,transport=h,clock=h.clock,now=h.now,pause=conflict)
    assert h.t-started==1 and not (target/"costflow-qa-exact-run-owner").exists()
