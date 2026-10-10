"""Portable byte/control contracts; existing synthetic regression bytes never execute."""
import datetime
import hashlib
import io
import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import zipfile

import pytest
import yaml
from test_cloud_velopack_fixture import packaged_fixture as packaged_fixture

from scripts import cloud_unsigned_product as product

SOURCE_CHECK = product.cloud_dev.check_source


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def retained(tmp_path, monkeypatch, packaged_fixture):
    # Reuse the retained vpk mechanics test model, not a new runtime producer.
    monkeypatch.setattr(product, "VERSION", "0.0.2")
    _, full, portable, setup, _, _ = packaged_fixture
    source = {"commit": "a" * 40, "tree": "b" * 40}
    policy = json.loads((product.ROOT / "scripts/cloud_signing_policy.json").read_text())
    files = {".python-version": b"3.13.7", "costflow/__init__.py": b'__version__ = "0.0.2"',
             "CostFlow.spec": b"synthetic recipe", "scripts/cloud_dev.py": b"synthetic build recipe",
             "requirements/cloud-locks.json": b"synthetic dependency pins"}
    policy["source"].update(**source, release_version="0.0.2", lock_manifest_sha256=sha(files["requirements/cloud-locks.json"]))
    policy["recipe_sha256"] = {name: sha(files[name]) for name in policy["recipe_sha256"]}
    archive = tmp_path / "source.zip"
    with zipfile.ZipFile(archive, "x") as z:
        z.comment = source["commit"].encode()
        for name, raw in files.items():
            z.writestr(name, raw)
    result = {"source": source, "version": product.VERSION, "product_code_used": True,
              "self_test_executed": True, "pack_calls": 1, "patch_calls": 0,
              "packages": [{"path": path.name, **product.file_identity(path)} for path in (setup, full, portable)],
              "readback": {"full": {"content_digest": product.package_content_digest(full)}}, **product.FALSE_FLAGS}
    metadata = {name: b"public bounded regression data" for name in product.RETAINED_METADATA}
    metadata.update({"experiment.json": json.dumps(result).encode(), "policy.json": json.dumps(policy).encode()})
    transport = tmp_path / "retained.zip"
    reply = product.make_retained_transport(transport, archive, setup, full, metadata, result)
    return transport, reply, source, setup, full


def rewrite(path, members):
    with zipfile.ZipFile(path, "w") as z:
        for name, raw in members.items():
            z.writestr(name, raw)


def test_retains_actual_setup_bytes_and_reopens_its_embedded_full_once(retained, tmp_path):
    transport, result, source, setup, full = retained
    with zipfile.ZipFile(transport) as z:
        assert z.read("CostFlow-win-Setup.exe") == setup.read_bytes()
        assert not any(name.startswith("payload/") or name.endswith(".nupkg") for name in z.namelist())
    reply = product.read_retained_transport(transport, tmp_path / "independent", source)
    assert reply["all_transport_members_reopened"] and reply["all_full_members_reopened"]
    assert reply["embedded_full"] == product.file_identity(full)
    assert result["bytes"] == transport.stat().st_size and not any(reply[k] for k in product.FALSE_FLAGS)


@pytest.mark.parametrize("change", ["source", "setup", "full_hash", "full_content", "roles", "flags", "duplicate", "extra", "truncate"])
def test_independent_transport_reader_refuses_corruption_scope_and_coverage(retained, tmp_path, change):
    transport, _, source, *_ = retained
    with zipfile.ZipFile(transport) as z:
        members = {name: z.read(name) for name in z.namelist()}
    manifest = json.loads(members["artifact-manifest.json"])
    if change == "source":
        source = {**source, "commit": "c" * 40}
    elif change == "setup":
        members["CostFlow-win-Setup.exe"] += b"mutated"
    elif change == "full_hash":
        manifest["embedded_full"]["sha256"] = "f" * 64
    elif change == "full_content":
        manifest["embedded_full"]["content_digest"]["sha256"] = "f" * 64
    elif change == "roles":
        manifest["retained_roles"] = ["portable"]
    elif change == "flags":
        manifest["release_qualified"] = True
    elif change == "extra":
        members["../private.key"] = b"synthetic"
    members["artifact-manifest.json"] = json.dumps(manifest).encode()
    rewrite(transport, members)
    if change == "duplicate":
        with zipfile.ZipFile(transport, "a") as z, pytest.warns(UserWarning):
            z.writestr("source.zip", members["source.zip"])
    elif change == "truncate":
        transport.write_bytes(transport.read_bytes()[:-32])
    with pytest.raises((product.ProductError, ValueError, zipfile.BadZipFile)):
        product.read_retained_transport(transport, tmp_path / "read", source)


def test_exact_stored_transport_cap_refuses_before_creating_file(retained, tmp_path, monkeypatch):
    transport, _, _, setup, full = retained
    with zipfile.ZipFile(transport) as z:
        metadata = {name: z.read(name) for name in product.RETAINED_METADATA}
        source = tmp_path / "copied-source.zip"
        source.write_bytes(z.read("source.zip"))
    result = json.loads(metadata["experiment.json"])
    monkeypatch.setitem(product.LIMITS, "transport_bytes", transport.stat().st_size - 1)
    destination = tmp_path / "oversized.zip"
    with pytest.raises(product.ProductError, match="RETAINED_TRANSPORT_CAP"):
        product.make_retained_transport(destination, source, setup, full, metadata, result)
    assert not destination.exists()


def test_actual_outer_zip_crc_digest_source_and_inner_byte_readback(retained, tmp_path):
    transport, _, source, *_ = retained
    summary = {"source": source, "run_id": "123", "attempt": 1, "passed": True,
               "checks_passed": True, "cleanup": {"complete": True},
               "transport": product.file_identity(transport), **product.FALSE_FLAGS}
    outer = tmp_path / "actual-api-artifact.zip"
    with zipfile.ZipFile(outer, "x") as z:
        z.write(transport, "unsigned-package.zip")
        z.writestr("summary.json", json.dumps(summary))
    result = product.read_diagnostic_artifact(outer, tmp_path / "outer-read", source, "123", sha(outer.read_bytes()))
    assert result["outer_zip_crc_and_all_members_read"] and result["inner"]["all_full_members_reopened"]
    with pytest.raises(product.ProductError, match="OUTER_HASH"):
        product.read_diagnostic_artifact(outer, tmp_path / "other-read", source, "123", "f" * 64)
    with pytest.raises(product.ProductError, match="OUTER_TERMINAL"):
        product.read_diagnostic_artifact(outer, tmp_path / "wrong-run", source, "124", sha(outer.read_bytes()))


@pytest.fixture
def context(monkeypatch):
    monkeypatch.setattr(product.sys, "platform", "win32")
    monkeypatch.setattr(product.cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(product.cloud_dev, "check_source", lambda *args, **kwargs: None)
    monkeypatch.setattr(product.cloud_dev, "check_locks", lambda: None)
    return {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": product.signing.REPOSITORY,
        "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": product.DIAGNOSTIC_REF,
        "GITHUB_ACTOR": "justintanghx", "GITHUB_TRIGGERING_ACTOR": "justintanghx",
        "GITHUB_RUN_ATTEMPT": "1", "GITHUB_RUN_ID": "123", "RUNNER_OS": "Windows",
        "RUNNER_ARCH": "X64", "RUNNER_ENVIRONMENT": "github-hosted",
        "GITHUB_SHA": "a" * 40, "CF_SOURCE_SHA": "a" * 40, "CF_SOURCE_TREE": "b" * 40,
        "CF_WORKFLOW_SHA": "a" * 40, "CF_ZERO_SPEND_SHA256": "d" * 64,
        "CF_BUDGET_REVIEWED_AT": "2026-10-10T00:00:00Z", "CF_INCLUDED_UNITS": "113.3",
        "CF_INCLUDED_ARTIFACT_BYTES": str(product.LIMITS["upload_reserved_bytes"]),
        "CF_CONFIRM_UNSIGNED_BUILD": "true", "CF_ZERO_INCREMENTAL_SPEND": "true"}


@pytest.mark.parametrize("change", [None, "source", "tree", "ref", "event", "retry", "actor", "confirmation", "minutes", "storage", "old", "future", "nozone"])
def test_diagnostic_authority_is_explicit_current_source_and_fresh_allocation(context, change):
    now = datetime.datetime(2026, 10, 10, 0, 0, tzinfo=datetime.UTC)
    fields = {"source": ("CF_SOURCE_SHA", "e" * 40), "tree": ("CF_SOURCE_TREE", ""),
        "ref": ("GITHUB_REF", product.REF), "event": ("GITHUB_EVENT_NAME", "push"),
        "retry": ("GITHUB_RUN_ATTEMPT", "2"), "actor": ("GITHUB_TRIGGERING_ACTOR", "other"),
        "confirmation": ("CF_CONFIRM_UNSIGNED_BUILD", "false"), "minutes": ("CF_INCLUDED_UNITS", "79.9"),
        "storage": ("CF_INCLUDED_ARTIFACT_BYTES", str(product.LIMITS["upload_reserved_bytes"]-1)),
        "old": ("CF_BUDGET_REVIEWED_AT", "2026-10-09T22:59:59Z"),
        "future": ("CF_BUDGET_REVIEWED_AT", "2026-10-10T00:00:01Z"),
        "nozone": ("CF_BUDGET_REVIEWED_AT", "2026-10-10T00:00:00")}
    if change:
        key, value = fields[change]
        context[key] = value
        with pytest.raises(product.ProductError):
            product.diagnostic_authority(context, now=now)
    else:
        assert product.diagnostic_authority(context, now=now) == {"commit": "a"*40, "tree": "b"*40}


@pytest.mark.parametrize("change", [None, "duplicate", "retry", "public", "source", "oldpush"])
def test_diagnostic_run_history_has_one_private_current_run_not_consumed_v5(context, monkeypatch, change):
    context["GITHUB_TOKEN"] = "SYNTHETIC_READ_TOKEN"
    run = {"id":123, "run_attempt":1, "event":"workflow_dispatch", "head_sha":"a"*40,
           "head_branch":product.DIAGNOSTIC_REF.removeprefix("refs/heads/"), "path":product.DIAGNOSTIC_WORKFLOW,
           "actor":{"login":"justintanghx"}, "triggering_actor":{"login":"justintanghx"},
           "repository":{"private":True}}
    value = {"total_count":1, "workflow_runs":[run]}
    if change == "duplicate":
        value["total_count"] = 2
    elif change == "retry":
        run["run_attempt"] = 2
    elif change == "public":
        run["repository"]["private"] = False
    elif change == "source":
        run["head_sha"] = "f"*40
    elif change == "oldpush":
        run["event"] = "push"
    def response(transport, url, headers, deadline, **kwargs):
        assert "/workflows/375069873/runs?branch=prep%2Funsigned-package-retention-20261010" in url
        assert kwargs["retries"] == []
        return value
    monkeypatch.setattr(product.acquisition, "_json_response", response)
    monkeypatch.setattr(product.acquisition, "HttpTransport", lambda: object())
    if change:
        with pytest.raises(product.ProductError):
            product.diagnostic_run_once(context)
    else:
        product.diagnostic_run_once(context)


def test_build_children_never_receive_read_token_or_arbitrary_credentials():
    original = {"PATH":os.environ["PATH"], "GITHUB_TOKEN":"SYNTHETIC_TOKEN", "PRIVATE_SIGNING_KEY":"SYNTHETIC_KEY"}
    assert "GITHUB_TOKEN" not in product.diagnostic_environment(original)
    assert "PRIVATE_SIGNING_KEY" not in product.diagnostic_environment(original, artifact_reader=True)
    assert product.diagnostic_environment(original, artifact_reader=True)["GITHUB_TOKEN"] == "SYNTHETIC_TOKEN"


@pytest.mark.parametrize("path", ["setup_failure", "final_source_failure", "artifact_failure"])
def test_source_git_children_never_inherit_api_token_on_diagnostic_failures(context, tmp_path, monkeypatch, capsys, path):
    # Real local Git and portable child execution; build/pack/API stay synthetic.
    root = tmp_path / "source"
    root.mkdir()
    child_env = product.diagnostic_environment(os.environ)
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], env=child_env,
            stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, text=True).strip()
    git("init", "-q")
    material = root / product.cloud_dev.SOURCE_BYTE_MATERIALS[0]
    material.parent.mkdir(parents=True)
    material.write_text("3.13.7\n")
    git("add", material.relative_to(root).as_posix())
    git("-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid", "commit", "-qm", "Synthetic token boundary")
    context.update(CF_SOURCE_SHA=git("rev-parse", "HEAD"), CF_SOURCE_TREE=git("rev-parse", "HEAD^{tree}"),
        CF_BUDGET_REVIEWED_AT=datetime.datetime.now(datetime.UTC).isoformat(),
        GITHUB_TOKEN="DUMMY_API_TOKEN_BOUNDARY_SENTINEL", PRIVATE_SIGNING_KEY="DUMMY_OTHER_CREDENTIAL_SENTINEL")
    context["GITHUB_SHA"] = context["CF_WORKFLOW_SHA"] = context["CF_SOURCE_SHA"]
    for name, value in context.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(product.cloud_dev, "ROOT", root)
    monkeypatch.setattr(product.cloud_dev, "check_source", SOURCE_CHECK)
    original_run = subprocess.run
    git_children = []
    def child_run(args, **kwargs):
        env = kwargs["env"]
        assert "GITHUB_TOKEN" not in env and "PRIVATE_SIGNING_KEY" not in env
        assert not {context["GITHUB_TOKEN"], context["PRIVATE_SIGNING_KEY"]} & set(env.values())
        if args[0] == "git":
            git_children.append(args)
        return original_run(args, **kwargs)
    monkeypatch.setattr(product.subprocess, "run", child_run)
    def history(api_context):
        assert api_context["GITHUB_TOKEN"] == context["GITHUB_TOKEN"]
    monkeypatch.setattr(product, "diagnostic_run_once", history)
    monkeypatch.setattr(product.shutil, "which", lambda name: "SYNTHETIC_DOTNET_NEVER_EXECUTED")
    base = time.monotonic()
    monkeypatch.setattr(product, "diagnostic_deadline", lambda env, key="CF_OPERATION_DEADLINE": base+(5 if key=="CF_OPERATION_DEADLINE" else 10))
    def missing(destination, artifact_id, expected_sha, api_context, deadline):
        history(api_context)
        error = product.ProductError("UNSIGNED_PRODUCT_DIAGNOSTIC_ARTIFACT_REDIRECT_STATUS")
        error.http_status = 404
        raise error
    monkeypatch.setattr(product, "download_diagnostic_artifact", missing)
    def stage(label, args, output, env, deadline, report, **kwargs):
        report.setdefault("commands", []).append({"stage":label, "tree_cleanup_complete":True})
        if label == "artifact-readback":
            assert env["GITHUB_TOKEN"] == context["GITHUB_TOKEN"]
            assert "PRIVATE_SIGNING_KEY" not in env
            product.diagnostic_artifact_worker(output, 12, "a"*64)
            pytest.fail("Synthetic artifact must fail")
        subprocess.run([sys.executable, "-I", "-B", "-c",
            "import os; assert 'GITHUB_TOKEN' not in os.environ; assert 'PRIVATE_SIGNING_KEY' not in os.environ"],
            env=env, check=True, timeout=3)
        if label == "host-runtimes":
            (output / "host-runtimes.txt").write_text("Microsoft.NETCore.App 8.0.22 [synthetic]\n")
        elif label == "setup" and path == "setup_failure":
            raise product.ProductError("UNSIGNED_PRODUCT_DIAGNOSTIC_COMMAND_EXIT")
        elif label == "package":
            (output / "work/package/public").mkdir(parents=True)
            (output / "work/package/public/unsigned-package.zip").write_bytes(b"Synthetic stage data; no product bytes")
        elif label == "local-readback":
            product._write_diagnostic_json(output / "work/package/local-readback.json", {"passed":True})
            material.write_text("synthetic source drift\n")
    monkeypatch.setattr(product, "diagnostic_command", stage)
    output = tmp_path / "diagnostic"
    if path == "artifact_failure":
        output.mkdir()
        assert product.diagnostic_artifact(output, 12, "a"*64) == 1
        report = json.loads((output / "artifact-readback.json").read_text())
        assert report["readback"]["http_status"] == 404 and report["readback"]["cleanup"]["complete"]
    else:
        assert product.diagnostic_run(output) == 1
        report = json.loads((output / "public/summary.json").read_text())
        assert report["cleanup"]["complete"] and (output / "failure.zip").is_file()
        if path == "final_source_failure":
            assert "cleanup_failure_code" in report and report["checks_passed"]
    assert report["passed"] is False and len(git_children) >= 8
    assert any("hash-object" in args for args in git_children)  # Material-byte Git is also sanitized.
    captured = capsys.readouterr()
    visible = json.dumps(report) + captured.out + captured.err
    assert context["GITHUB_TOKEN"] not in visible and context["PRIVATE_SIGNING_KEY"] not in visible
    assert os.environ["GITHUB_TOKEN"] == context["GITHUB_TOKEN"]  # API authority was not cleared globally.


@pytest.mark.parametrize("behavior", ["normal", "hang", "overflow", "cancel", "cleanup_failure"])
def test_existing_owner_bounds_real_portable_children_and_sanitizes_receipts(tmp_path, monkeypatch, behavior):
    from scripts import cloud_wrapper_checkpoint as wrapper

    report = {}
    sentinel = "SYNTHETIC_PRIVATE_LOG_MUST_NOT_ENTER_RECEIPT"
    body = f"print({sentinel!r}, flush=True)"
    if behavior == "overflow":
        monkeypatch.setitem(product.DIAGNOSTIC_LIMITS, "log_bytes", 64)
        body += ";print('x'*10000,flush=True);import time;time.sleep(10)"
    elif behavior in {"hang", "cancel"}:
        body += ";import time;time.sleep(10)"
    if behavior == "cleanup_failure":
        original = wrapper.OwnedCommand.close
        def fail(self):
            original(self)
            raise RuntimeError("SYNTHETIC_UNSAFE_CLEANUP_TEXT")
        monkeypatch.setattr(wrapper.OwnedCommand, "close", fail)
    cancel_thread = None
    if behavior == "cancel":
        def cancel():
            time.sleep(0.1)
            os.kill(os.getpid(), signal.SIGTERM)
            os.kill(os.getpid(), signal.SIGTERM)
        cancel_thread = threading.Thread(target=cancel)
        cancel_thread.start()
    args = [sys.executable, "-I", "-B", "-c", body]
    if behavior == "normal":
        product.diagnostic_command("portable-contract", args, tmp_path, product.diagnostic_environment(os.environ), time.monotonic()+2, report)
    else:
        with pytest.raises((RuntimeError, product.ProductError)):
            product.diagnostic_command("portable-contract", args, tmp_path, product.diagnostic_environment(os.environ), time.monotonic()+0.4, report)
    if cancel_thread:
        cancel_thread.join()
    row = report["commands"][0]
    assert row["tree_cleanup_complete"] is (behavior != "cleanup_failure")
    assert sentinel not in json.dumps(report) and "SYNTHETIC_UNSAFE" not in json.dumps(report)
    if behavior == "hang":
        assert row["timed_out"] is True
    if behavior == "cancel":
        assert row["cancel_requests"] >= 1
    if behavior == "overflow":
        assert row["capture_overflow"] is True and row["log_bytes"] <= 64


@pytest.mark.skipif(sys.platform != "linux", reason="Portable process-group proof requires /proc")
@pytest.mark.parametrize("cooperative", [False, True])
def test_owned_timeout_keeps_honest_grandchild_cleanup_gate(tmp_path, cooperative):
    import psutil

    pid_file = tmp_path / "grandchild.pid"
    body = ("import pathlib,signal,subprocess,sys,time; "
            "p=subprocess.Popen([sys.executable,'-I','-B','-c','import time;time.sleep(20)']); "
            + ("signal.signal(signal.SIGINT,lambda *_:(p.wait(),sys.exit(0))); " if cooperative else "")
            + f"pathlib.Path({str(pid_file)!r}).write_text(str(p.pid)); time.sleep(20)")
    report = {}
    with pytest.raises((product.ProductError, product.signing.PreparationError)) as error:
        product.diagnostic_command("grandchild-contract", [sys.executable,"-I","-B","-c",body],
            tmp_path, product.diagnostic_environment(os.environ), time.monotonic()+0.5, report)
    pid = int(pid_file.read_text())
    assert not psutil.pid_exists(pid) or psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    if cooperative:
        assert str(error.value)=="UNSIGNED_PRODUCT_DIAGNOSTIC_COMMAND_TIMEOUT"
        assert report["commands"][0]["tree_cleanup_complete"] is True
    else:
        # Some container init processes leave the killed descendant as a zombie.
        # The shared owner must refuse success in that observable case.
        incomplete=isinstance(error.value,product.signing.PreparationError)
        assert report["commands"][0]["tree_cleanup_complete"] is (not incomplete)
        if incomplete:
            assert error.value.code=="WRAPPER_TREE_CLEANUP_INCOMPLETE"


@pytest.mark.parametrize("failure", [None, "package", "process_cleanup", "filesystem_cleanup"])
def test_diagnostic_whole_route_retains_success_or_honest_failure_and_one_pack(tmp_path, retained, monkeypatch, failure):
    transport, _, source, *_ = retained
    monkeypatch.setattr(product, "diagnostic_authority", lambda context: source)
    monkeypatch.setattr(product, "diagnostic_run_once", lambda context: None)
    monkeypatch.setattr(product.shutil, "which", lambda name: "SYNTHETIC_DOTNET_NEVER_EXECUTED")
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    base = time.monotonic()
    monkeypatch.setattr(product, "diagnostic_deadline", lambda context, key="CF_OPERATION_DEADLINE": base+(5 if key=="CF_OPERATION_DEADLINE" else 10))
    calls = []
    def stage(label, args, output, env, deadline, report, **kwargs):
        calls.append((label,args))
        report.setdefault("commands",[]).append({"stage":label,"tree_cleanup_complete":failure!="process_cleanup"})
        (output/"work/synthetic-stage-data.txt").write_text("owned portable control-plane data")
        if label=="host-runtimes":
            (output/"host-runtimes.txt").write_text("Microsoft.NETCore.App 8.0.22 [synthetic runtime path]")
        package = output/"work/package"
        if label=="package":
            (package/"public").mkdir(parents=True)
            if failure=="package":
                product._write_diagnostic_json(package/"package-failure.json",{"failure_code":"RETAINED_TRANSPORT_CAP","passed":False,
                    "retention_measurement":{"transport_bytes":249561089,"transport_cap_bytes":249561088,"excess_bytes":1}})
                raise product.ProductError("UNSIGNED_PRODUCT_DIAGNOSTIC_COMMAND_EXIT")
            (package/"public/unsigned-package.zip").write_bytes(transport.read_bytes())
        elif label=="local-readback":
            result=product.read_retained_transport(package/"public/unsigned-package.zip",package/"local-readback",source)
            product._write_diagnostic_json(package/"local-readback.json",result)
    monkeypatch.setattr(product,"diagnostic_command",stage)
    if failure=="filesystem_cleanup":
        def reject(work,deadline,report):
            report["cleanup"]={"complete":False}
            raise product.ProductError("UNSIGNED_PRODUCT_DIAGNOSTIC_CLEANUP_DRIFT")
        monkeypatch.setattr(product,"diagnostic_cleanup",reject)
    output=tmp_path/"whole-diagnostic"
    code=product.diagnostic_run(output)
    summary=json.loads((output/"public/summary.json").read_text())
    assert sum(label=="package" for label,_ in calls)==1
    build_args=next(args for label,args in calls if label=="build")
    assert "build-unsigned" in build_args and "--expected-commit" in build_args
    assert not any("--approval" in args for _,args in calls)
    assert all(summary[k] is False for k in product.FALSE_FLAGS)
    if failure:
        assert code==1 and summary["passed"] is False and (output/"failure.zip").is_file()
        assert not (output/"public/unsigned-package.zip").exists()
        if failure=="package":
            assert summary["package_failure"]["retention_measurement"]["excess_bytes"]==1
    else:
        assert code==0 and summary["passed"] is True and not (output/"work").exists()
        assert product.select_diagnostic_upload(output)==output/"public"


def test_literal_cleanup_refuses_link_without_deleting_target(tmp_path):
    work = tmp_path / "owned"
    work.mkdir()
    foreign = tmp_path / "foreign.txt"
    foreign.write_text("preserve")
    (work / "link").symlink_to(foreign)
    report = {}
    with pytest.raises(product.ProductError, match="CLEANUP_LINK"):
        product.diagnostic_cleanup(work, time.monotonic()+1, report)
    assert foreign.read_text() == "preserve" and report["cleanup"]["complete"] is False


def test_artifact_worker_failure_reason_and_numeric_http_status_survive_cleanup(tmp_path, monkeypatch):
    source = {"commit":"a"*40,"tree":"b"*40}
    monkeypatch.setattr(product,"diagnostic_authority",lambda context:source)
    monkeypatch.setattr(product,"diagnostic_deadline",lambda *args:time.monotonic()+240)
    def missing(*args):
        error=product.ProductError("UNSIGNED_PRODUCT_DIAGNOSTIC_ARTIFACT_REDIRECT_STATUS")
        error.http_status=404
        raise error
    monkeypatch.setattr(product,"download_diagnostic_artifact",missing)
    with pytest.raises(product.ProductError,match="ACTUAL_ARTIFACT_READBACK"):
        product.diagnostic_artifact_worker(tmp_path,12,"a"*64)
    worker=json.loads((tmp_path/"artifact-worker.json").read_text())
    assert worker["passed"] is False and worker["http_status"]==404
    assert worker["cleanup"]["complete"] is True and not (tmp_path/"artifact-work").exists()
    monkeypatch.setenv("GITHUB_TOKEN","SYNTHETIC_READ_TOKEN")
    def child_failure(label,args,output,env,deadline,report,**kwargs):
        report.setdefault("commands",[]).append({"tree_cleanup_complete":True})
        raise product.ProductError("UNSIGNED_PRODUCT_DIAGNOSTIC_COMMAND_EXIT")
    monkeypatch.setattr(product,"diagnostic_command",child_failure)
    assert product.diagnostic_artifact(tmp_path,12,"a"*64)==1
    terminal=json.loads((tmp_path/"artifact-readback.json").read_text())
    assert terminal["passed"] is False and terminal["readback"]["http_status"]==404


@pytest.mark.parametrize("change", [None, "redirect", "token_redirect", "source", "hash", "size", "second_redirect"])
def test_supported_artifact_download_checks_identity_caps_and_strips_redirect_credentials(tmp_path, monkeypatch, context, change):
    context["GITHUB_TOKEN"] = "SYNTHETIC_READ_TOKEN"
    raw = b"synthetic artifact transport contract only"
    metadata = {"id":12,"expired":False,"name":"costflow-unsigned-package-123-attempt1",
                "digest":"sha256:"+sha(raw),"size_in_bytes":len(raw),
                "workflow_run":{"id":123,"head_sha":"a"*40,"head_branch":product.DIAGNOSTIC_REF.removeprefix("refs/heads/")}}
    if change == "source":
        metadata["workflow_run"]["head_sha"] = "e"*40
    elif change == "hash":
        raw += b"corrupt"
    elif change == "size":
        metadata["size_in_bytes"] = product.LIMITS["upload_reserved_bytes"]+1
    monkeypatch.setattr(product.acquisition, "_json_response", lambda *args, **kwargs: metadata)
    calls = []
    class Response(io.BytesIO):
        status = 200
    class Opener:
        def open(self, request, timeout):
            calls.append(request)
            if len(calls) == 1:
                assert request.get_header("Authorization") == "Bearer SYNTHETIC_READ_TOKEN"
                location = "https://fixed.blob.core.windows.net/path?sig=SYNTHETIC_SIGNED_URL"
                if change == "redirect":
                    location = "https://unreviewed.invalid/path"
                elif change == "token_redirect":
                    location = "https://user:password@fixed.blob.core.windows.net/path"
                raise urllib.error.HTTPError(request.full_url,302,"found",{"Location":location},None)
            assert request.get_header("Authorization") is None
            if change == "second_redirect":
                raise urllib.error.HTTPError(request.full_url,302,"found",{"Location":"https://other.invalid"},None)
            return Response(raw)
    monkeypatch.setattr(product.urllib.request, "build_opener", lambda *args: Opener())
    if change:
        with pytest.raises(product.ProductError) as error:
            product.download_diagnostic_artifact(tmp_path/"artifact.zip",12,metadata["digest"][7:],context,time.monotonic()+2)
        assert "SYNTHETIC" not in str(error.value)
    else:
        reply = product.download_diagnostic_artifact(tmp_path/"artifact.zip",12,sha(raw),context,time.monotonic()+2)
        assert reply == {"bytes":len(raw),"sha256":sha(raw)} and len(calls)==2


def test_registered_job_is_owner_gated_real_build_only_bounded_and_not_release_authority():
    workflow = yaml.safe_load((product.ROOT/product.DIAGNOSTIC_WORKFLOW).read_text())
    assert workflow["permissions"] == {"contents":"read","actions":"read"}
    job = workflow["jobs"]["unsigned_package_retention"]
    assert job["if"].startswith("github.repository == 'justintanghx/CostFlow' &&") and job["timeout-minutes"] == 40
    assert job["runs-on"] == "windows-2025" and "core.autocrlf" in job["env"].values()
    text = json.dumps(workflow)
    assert "secrets." not in text and "cache@" not in text and "generic_producer" not in text
    uploads = [s for s in job["steps"] if "actions/upload-artifact@" in s.get("uses","")]
    assert len(uploads)==2 and all(s["with"]["retention-days"]==1 for s in uploads)
    assert product.DIAGNOSTIC_LIMITS["operation_seconds"]+product.DIAGNOSTIC_LIMITS["cleanup_seconds"]+product.DIAGNOSTIC_LIMITS["upload_seconds"]+product.DIAGNOSTIC_LIMITS["artifact_readback_seconds"]+product.DIAGNOSTIC_LIMITS["post_seconds"] == 40*60
    assert product.LIMITS["transport_bytes"] + product.ARTIFACT_RECEIPT_RESERVE < product.LIMITS["upload_reserved_bytes"]
