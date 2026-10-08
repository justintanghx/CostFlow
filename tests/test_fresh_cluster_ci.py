"""Acquisition and receipt contracts; never pull or start a real Docker service."""
import copy
import json
import os
import shlex
import signal
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

import pytest

if sys.platform != "linux":
    pytest.skip("fresh-cluster Docker owner requires Linux signals and rlimits", allow_module_level=True)

from scripts import fresh_cluster_ci as ci  # noqa: E402 -- Linux-only owner APIs


def manifest():
    return json.loads(ci.TEMPLATE.read_text())


def source():
    return {"head": "a" * 40, "tree": "b" * 40, "python_version": "3.13.7",
        "lock_manifest_sha256": ci.stack.LOCK_MANIFEST_SHA}


def blocked_receipt():
    return {"schema": ci.SCHEMA, "source": source(), "status": "blocked",
        "production_restore_accepted": False, "release_qualified": False,
        "full_stack_qualified": False, "real_auth_accepted": False,
        "synthetic_fresh_cluster_accepted": False}


def test_cold_profile_refuses_preexisting_image_before_any_pull(monkeypatch):
    monkeypatch.setattr(ci, "absent", lambda _ref: False)
    monkeypatch.setattr(ci, "command", lambda *_args, **_kwargs: pytest.fail("pull forbidden"))
    with pytest.raises(ci.pg.Blocked, match="preexisting_image"):
        ci.acquire(manifest(), [], lambda: None, float("inf"))


@pytest.mark.parametrize("failure", ["rate_limited", "command_timeout", "command_failed"])
def test_acquisition_failure_stops_without_retry_and_retains_removal_target(monkeypatch, failure):
    monkeypatch.setattr(ci, "absent", lambda _ref: True)
    calls, saved, journal = [], [], []
    def failed(args, **_kwargs):
        calls.append(args)
        raise ci.pg.Blocked("acquisition:" + failure)
    monkeypatch.setattr(ci, "command", failed)
    with pytest.raises(ci.pg.Blocked, match=failure):
        ci.acquire(manifest(), journal, lambda: saved.append(copy.deepcopy(journal)), float("inf"))
    assert len(calls) == len(journal) == len(saved) == 1
    assert calls[0] == ["pull", "--quiet", "--platform", "linux/amd64", journal[0]["reference"]]
    assert saved[0][0]["pull_completed"] is False


def test_exact_digest_and_image_id_readback(monkeypatch):
    m = manifest()
    monkeypatch.setattr(ci, "absent", lambda _ref: True)
    calls = []
    monkeypatch.setattr(ci, "command", lambda args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setattr(ci.stack, "local_images", lambda _m: m["compatibility_evidence"]["image_ids"])
    journal = []
    assert ci.acquire(m, journal, lambda: None, float("inf")) == m["compatibility_evidence"]["image_ids"]
    assert len(calls) == len(journal) == 4
    assert all(e["pull_completed"] for e in journal)
    assert all(args[-1].endswith(m["images"][entry["service"]]["digest"])
        and kwargs["timeout"] == 120 for (args, kwargs), entry in zip(calls, journal, strict=True))


def test_wrong_qualified_id_is_rejected(monkeypatch):
    monkeypatch.setattr(ci, "absent", lambda _ref: True)
    monkeypatch.setattr(ci, "command", lambda *_a, **_k: b"")
    monkeypatch.setattr(ci.stack, "local_images", lambda _m: {})
    with pytest.raises(ci.pg.Blocked, match="qualified_image_id_mismatch"):
        ci.acquire(manifest(), [], lambda: None, float("inf"))


def test_cleanup_reserve_blocks_pull(monkeypatch):
    monkeypatch.setattr(ci, "absent", lambda _ref: True)
    monkeypatch.setattr(ci, "command", lambda *_a, **_k: pytest.fail("pull forbidden"))
    with pytest.raises(ci.pg.Blocked, match="cleanup_reserve"):
        ci.acquire(manifest(), [], lambda: None, ci.time.monotonic() + 479)


def test_cleanup_never_removes_changed_or_preexisting_identity(monkeypatch):
    monkeypatch.setattr(ci, "absent", lambda _ref: False)
    calls = []
    def inspect(args, **_kwargs):
        calls.append(args)
        assert args[:2] == ["image", "inspect"]
        return b'[{"Id":"different"}]'
    monkeypatch.setattr(ci, "command", inspect)
    r = ci.cleanup_images([{"reference": "approved@digest", "image_id": "expected", "service": "postgres", "pull_completed": True}])
    assert r["complete"] is False and len(calls) == 1


def test_cleanup_requires_positive_ref_and_id_absence(monkeypatch):
    state, calls = {"present": True}, []
    monkeypatch.setattr(ci, "absent", lambda _ref: not state["present"])
    def command(args, **_kwargs):
        calls.append(args)
        if args[:2] == ["image", "rm"]:
            state["present"] = False
            return b""
        return b'[{"Id":"expected"}]'
    monkeypatch.setattr(ci, "command", command)
    assert ci.cleanup_images([{"reference": "approved@digest", "image_id": "expected", "service": "postgres", "pull_completed": True}])["complete"]
    assert calls[-1] == ["image", "rm", "approved@digest"]


@pytest.mark.parametrize("raw", [b"HTTP429", b"toomanyrequests", b"pull rate limit reached"])
def test_pull_error_is_sanitized_and_rate_limit_classified(monkeypatch, raw):
    def run(_args, **kwargs):
        kwargs["stderr"].write(raw + b"\nprivate-vendor-text")
        return subprocess.CompletedProcess([], 1)
    monkeypatch.setattr(ci.subprocess, "run", run)
    with pytest.raises(ci.pg.Blocked, match="^acquisition:rate_limited$"):
        ci.command(["pull", "--quiet", "approved@digest"])


def test_daemon_error_never_means_image_absence(monkeypatch):
    def run(_args, **kwargs):
        kwargs["stderr"].write(b"Cannot connect to Docker daemon")
        return subprocess.CompletedProcess([], 1)
    monkeypatch.setattr(ci.subprocess, "run", run)
    with pytest.raises(ci.pg.Blocked):
        ci.absent("approved@digest")


def test_receipt_allowlist_excludes_private_binary_and_rejects_oversize(tmp_path):
    (tmp_path / "ci-receipt.json").write_text(json.dumps(blocked_receipt()))
    (tmp_path / "private.dump").write_bytes(b"private")
    assert ci.validate(tmp_path) == [tmp_path / "ci-receipt.json"]
    (tmp_path / "manifest.json").write_text('"' + 'x' * ci.TEXT_LIMIT + '"')
    with pytest.raises(ci.pg.Blocked, match="text_bound"):
        ci.validate(tmp_path)


def test_hidden_ancestor_preflight_precedes_pull_and_runtime(monkeypatch, tmp_path):
    monkeypatch.setattr(ci.pg, "ci_budget", lambda *_a, **_k: {})
    monkeypatch.setattr(ci.stack, "verify_source", lambda _m: source())
    def blocked():
        raise ci.stack.contract.RehearsalBlocked("fresh_cluster:hidden_memory_ancestors")
    monkeypatch.setattr(ci.recovery, "fresh_headroom", blocked)
    monkeypatch.setattr(ci, "acquire", lambda *_a: pytest.fail("pull forbidden"))
    monkeypatch.setattr(ci.stack, "execute", lambda *_a, **_k: pytest.fail("runtime forbidden"))
    r = ci.run(tmp_path / "receipt", "a" * 40, "b" * 40, ci.time.monotonic() + 1000)
    assert r["failure"] == "fresh_cluster:hidden_memory_ancestors"
    assert r["runtime_attempted"] is r["real_auth_accepted"] is r["synthetic_fresh_cluster_accepted"] is False
    assert r["images"] == [] and r["image_cleanup"]["complete"] is True


def test_compatibility_is_bound_to_canonical_git_bytes():
    m = ci.qualified_manifest("a" * 40, "b" * 40)
    assert m["compatibility_evidence"]["path"] == "docs/rehearsal/container-auth-20261002/compatibility-result.json"
    assert manifest()["compatibility_evidence"]["path"].startswith("/tmp/")


@pytest.mark.parametrize("deadline", [None, float("nan"), float("inf"), -1, 0])
def test_unbounded_deadline_rejected_before_mutation(monkeypatch, tmp_path, deadline):
    monkeypatch.setattr(ci.pg, "ci_budget", lambda *_a, **_k: {})
    with pytest.raises(ci.pg.Blocked, match="bounded_absolute_deadline"):
        ci.run(tmp_path / "not-created", "a" * 40, "b" * 40, deadline)
    assert not (tmp_path / "not-created").exists()


@pytest.mark.parametrize("raw,missing", [
    (b'[]\nError response from daemon: No such image: exact@digest\n', True),
    (b'[]\nError response from daemon: No such image: different@digest\n', False),
    (b'[]\nCannot connect: No such image: exact@digest\n', False),
    (b'[]\nError response from daemon: No such image: exact@digest\nextra-error', False),
])
def test_missing_image_classification_is_exact(monkeypatch, raw, missing):
    def run(args, **kwargs):
        assert args[:3] == ['docker', '--host', 'unix:///var/run/docker.sock']
        kwargs['stderr'].write(raw)
        return subprocess.CompletedProcess([], 1)
    monkeypatch.setattr(ci.subprocess, 'run', run)
    if missing:
        assert ci.absent('exact@digest') is True
    else:
        with pytest.raises(ci.pg.Blocked):
            ci.absent('exact@digest')


def test_command_timeout_is_clamped_to_absolute_budget(monkeypatch):
    def run(_args, **kwargs):
        assert 0 < kwargs['timeout'] <= 0.5
        return subprocess.CompletedProcess([], 0)
    monkeypatch.setattr(ci.subprocess, 'run', run)
    token = ci.DEADLINE.set(ci.time.monotonic() + 0.5)
    try:
        ci.command(['info'], timeout=120)
    finally:
        ci.DEADLINE.reset(token)


def test_incomplete_daemon_pull_is_never_complete_cleanup(monkeypatch):
    monkeypatch.setattr(ci, 'absent', lambda _ref: True)
    result = ci.cleanup_images([{'service':'postgres','reference':'exact@digest',
        'image_id':'known', 'pull_completed':False}])
    assert result['complete'] is False
    assert result['errors'] == ['postgres:pull_completion_unverified']
    assert 'not observed' in result['disposal_policy']


def success_files(output):
    m = ci.qualified_manifest('a' * 40, 'b' * 40)
    ids = m['compatibility_evidence']['image_ids']
    outer = blocked_receipt() | {'status':'protocol_passed','real_auth_accepted':True,
        'synthetic_fresh_cluster_accepted':True,'runtime_attempted':True,
        'runtime_cleanup_complete':True,'image_cleanup':{'complete':True,'errors':[],'references_checked':4},'image_ids':ids,
        'images':[{'service':name,'image_id':ids[name],'reference':ci.stack.image_reference(name,image),
            'pull_completed':True} for name,image in m['images'].items()]}
    cleanup = {'complete':True,'overall_deadline_met':True}
    journals, plans = {}, {}
    for owner_index,(name,count) in enumerate([('source',4),('target',6)]):
        run_id = str(owner_index) * 32
        network = 'cf-auth-' + run_id
        containers = [{'name':network + '-' + service,'image_id':image_id}
            for service,image_id in ids.items()]
        processes = [{'pid':100 + owner_index * 100 + i,'create_time':1000.0 + i,
            'port':40000 + owner_index * 1000 + i if i < 4 else None} for i in range(count)]
        ports = [{'service':service,'port':40000 + owner_index * 1000 + i}
            for i,service in enumerate(['postgres-relay','kong-relay','business','admin'])]
        journals[name] = {'run_id':run_id,'network':network,'network_creation_attempted':True,
            'containers':containers,'processes':processes,'ports':ports}
        plans[name] = {'network':network,'containers':[c['name'] for c in containers]}
        if name == 'target':
            plans[name]['run_id'] = run_id
        cleanup[name] = {'complete':True,'errors':[],'private_files_absent':True,'private_directory_absent':True,
            'resources':{'processes':[p | {'absent':True} for p in processes],
                'containers':[c | {'id':f'{owner_index * 10 + i:064x}','absent':True} for i,c in enumerate(containers)],
                'network':{'name':network,'id':f'{owner_index + 100:064x}','absent':True},
                'ports':[p | {'closed':True,'host':'127.0.0.1'} for p in ports]}}
    journals['source']['fresh_cluster_target'] = journals['target']
    runtime = {'source':source(),'status':'protocol_passed','real_auth_accepted':True,
        'run_id':journals['source']['run_id'],'owned_resource_plan':plans['source'] | {'target':plans['target']},
        'synthetic_fresh_cluster_accepted':True,'cleanup':cleanup,'image_ids':copy.deepcopy(ids),
        'protocol':{'protocol_checks':json.loads((ci.ROOT /
            'docs/rehearsal/container-auth-qualified-20261002/full-result.json').read_text())['protocol']['protocol_checks'], 'synthetic_recovery':
            dict.fromkeys(ci.recovery.FRESH_PROOF_FIELDS, True) | {'tls_versions':['TLSv1.2','TLSv1.3']}}}
    (output / 'runtime').mkdir()
    for path, data in [('ci-receipt.json',outer),('manifest.json',m),('runtime/result.json',runtime),
            ('runtime/owned-resources.json',journals['source'])]:
        (output / path).write_text(json.dumps(data))
    return outer, runtime


@pytest.mark.parametrize('mutation', ['bad_source','missing_proof','bad_tls','missing_cleanup','wrong_image','runtime_flag'])
def test_forged_success_receipt_is_rejected(tmp_path, mutation):
    outer, runtime = success_files(tmp_path)
    if mutation == 'bad_source':
        runtime['source']['head'] = 'c' * 40
    elif mutation == 'missing_proof':
        runtime['protocol']['synthetic_recovery'].pop(ci.recovery.FRESH_PROOF_FIELDS[0])
    elif mutation == 'bad_tls':
        runtime['protocol']['synthetic_recovery']['tls_versions'] = ['TLSv1.2']
    elif mutation == 'missing_cleanup':
        outer['image_cleanup']['complete'] = False
    elif mutation == 'wrong_image':
        runtime['image_ids']['kong'] = 'changed'
    else:
        runtime['synthetic_fresh_cluster_accepted'] = False
    (tmp_path / 'ci-receipt.json').write_text(json.dumps(outer))
    (tmp_path / 'runtime/result.json').write_text(json.dumps(runtime))
    with pytest.raises(ci.pg.Blocked, match='complete_fresh_proof'):
        ci.validate(tmp_path)


def test_consistent_complete_receipt_validates(tmp_path):
    success_files(tmp_path)
    assert len(ci.validate(tmp_path)) == 4


@pytest.mark.parametrize('mutation', ['missing','empty','repeated_process','changed_creation',
    'repeated_container','repeated_listener','wrong_network','missing_pid'])
def test_success_journal_requires_unique_bound_resource_identities(tmp_path, mutation):
    _, runtime = success_files(tmp_path)
    path = tmp_path / 'runtime/owned-resources.json'
    journal = json.loads(path.read_text())
    if mutation == 'missing':
        path.unlink()
    elif mutation == 'empty':
        path.write_text('{}')
    else:
        if mutation == 'repeated_process':
            journal['processes'][1] = journal['processes'][0]
        elif mutation == 'changed_creation':
            journal['processes'][0]['create_time'] += 1
        elif mutation == 'repeated_container':
            journal['containers'][1] = journal['containers'][0]
        elif mutation == 'repeated_listener':
            journal['ports'][1] = journal['ports'][0]
        elif mutation == 'wrong_network':
            journal['fresh_cluster_target']['network'] = journal['network']
        else:
            runtime['cleanup']['target']['resources']['processes'][0].pop('pid')
            (tmp_path / 'runtime/result.json').write_text(json.dumps(runtime))
        path.write_text(json.dumps(journal))
    with pytest.raises(ci.pg.Blocked, match='receipt:'):
        ci.validate(tmp_path)


def test_wrapper_work_and_cleanup_fit_inside_workflow_step():
    started = ci.time.monotonic()
    with ci.ci_signals(started + 1500) as effective:
        assert effective - ci.time.monotonic() <= 900
        assert signal.getitimer(signal.ITIMER_REAL)[0] <= 750
        assert effective - started < 17 * 60


def test_false_acceptance_and_frozen_source_required(monkeypatch, tmp_path):
    r = blocked_receipt()
    r['real_auth_accepted'] = True
    (tmp_path / 'ci-receipt.json').write_text(json.dumps(r))
    with pytest.raises(ci.pg.Blocked, match='false_acceptance'):
        ci.validate(tmp_path)
    r['real_auth_accepted'] = False
    (tmp_path / 'ci-receipt.json').write_text(json.dumps(r))
    monkeypatch.setenv('FROZEN_SOURCE_SHA', 'c' * 40)
    with pytest.raises(ci.pg.Blocked, match='frozen_source'):
        ci.validate(tmp_path)


@pytest.mark.parametrize('mode', ['timeout','cancel','output_bound'])
def test_real_private_child_is_stopped_and_reaped(monkeypatch, tmp_path, mode):
    pid_path = tmp_path / 'child.pid'
    run = subprocess.run
    body = f"import os,time,signal; from pathlib import Path; Path({str(pid_path)!r}).write_text(str(os.getpid())); "
    if mode == 'cancel':
        body += 'os.kill(os.getppid(),signal.SIGTERM);time.sleep(10)'
    elif mode == 'timeout':
        body += 'time.sleep(10)'
    else:
        body += "os.write(1,b'x'*100000)"
    def private_child(_args, **kwargs):
        return run([sys.executable, '-c', body], **kwargs)
    monkeypatch.setattr(ci.subprocess, 'run', private_child)
    with ci.ci_signals(ci.time.monotonic() + 1000):
        with pytest.raises(ci.pg.Blocked):
            ci.command(['fake-private-fixture'], timeout=0.1 if mode == 'timeout' else 2)
    pid = int(pid_path.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_earlier_caller_timer_is_preserved_with_elapsed_time():
    old_timer = signal.getitimer(signal.ITIMER_REAL)
    old_handler = signal.getsignal(signal.SIGALRM)
    try:
        signal.setitimer(signal.ITIMER_REAL, 800)
        started = ci.time.monotonic()
        with ci.ci_signals(started + 1500) as effective:
            assert effective <= started + 800
            assert 0 < signal.getitimer(signal.ITIMER_REAL)[0] <= 650
        assert 0 < signal.getitimer(signal.ITIMER_REAL)[0] <= 800
        assert signal.getsignal(signal.SIGALRM) == old_handler
    finally:
        signal.setitimer(signal.ITIMER_REAL, *old_timer)


def stub_success(monkeypatch):
    monkeypatch.setattr(ci.pg, 'ci_budget', lambda *_a, **_k: {})
    monkeypatch.setattr(ci.stack, 'verify_source', lambda _m: source())
    monkeypatch.setattr(ci.recovery, 'fresh_headroom', lambda: {})
    monkeypatch.setattr(ci, 'acquire', lambda m, *_a: m['compatibility_evidence']['image_ids'])
    monkeypatch.setattr(ci.stack, 'execute', lambda *_a, **_k: {'status':'protocol_passed',
        'real_auth_accepted':True,'synthetic_fresh_cluster_accepted':True,'cleanup':{'complete':True}})


def test_pending_cancel_keeps_final_cleanup_evidence_and_false_acceptance(monkeypatch, tmp_path):
    stub_success(monkeypatch)
    def cancelled_cleanup(_journal):
        os.kill(os.getpid(), signal.SIGTERM)
        return {'complete':True, 'errors':[], 'references_checked':0}
    monkeypatch.setattr(ci, 'cleanup_images', cancelled_cleanup)
    deadline = ci.time.monotonic() + 1000
    with ci.ci_signals(deadline) as effective:
        r = ci.run(tmp_path / 'receipt', 'a' * 40, 'b' * 40, effective)
    assert r['image_cleanup']['complete'] is True
    assert r['failure'] == 'ci:interrupted'
    assert r['image_cleanup']['attempted'] is True
    assert r['cancellation'] == {'requested':True, 'signals':['SIGTERM'], 'stage':'image_cleanup'}
    assert r['real_auth_accepted'] is r['synthetic_fresh_cluster_accepted'] is False
    assert json.loads((tmp_path / 'receipt/ci-receipt.json').read_text()) == r


@pytest.mark.parametrize('threaded', [False, True])
@pytest.mark.parametrize('cancel_stage', ['image_cleanup', 'receipt'])
def test_real_process_signal_is_deferred_through_cleanup_and_receipt(tmp_path, threaded, cancel_stage):
    # The threaded case explicitly leaves another OS thread unmasked. A fresh
    # subprocess makes the single-thread control real, without hiding the race
    # by moving the retained in-process regression into a serial-only lane.
    code = 'import sys;sys.path.insert(0,sys.argv[1]);\n' + dedent('''
        import json,os,signal,threading,time
        from pathlib import Path
        from scripts import fresh_cluster_ci as ci
        ci.pg.ci_budget=lambda *a,**k:{}
        ci.stack.verify_source=lambda m:{'head':'a'*40,'tree':'b'*40,'python_version':'3.13.7',
            'lock_manifest_sha256':ci.stack.LOCK_MANIFEST_SHA}
        ci.recovery.fresh_headroom=lambda:{}
        ci.acquire=lambda m,*a:m['compatibility_evidence']['image_ids']
        ci.stack.execute=lambda *a,**k:{'status':'protocol_passed','real_auth_accepted':True,
            'synthetic_fresh_cluster_accepted':True,'cleanup':{'complete':True}}
        threaded=sys.argv[3]=='True'; cancel_stage=sys.argv[4]
        stop=threading.Event();ready=threading.Event();thread=None
        def worker():
            signal.pthread_sigmask(signal.SIG_UNBLOCK,ci.pg.CANCEL_SIGNALS)
            assert not set(ci.pg.CANCEL_SIGNALS).intersection(signal.pthread_sigmask(signal.SIG_BLOCK,[]))
            ready.set();assert stop.wait(5)
        if threaded:
            thread=threading.Thread(target=worker);thread.start();assert ready.wait(2)
        else:
            assert len(list(Path('/proc/self/task').iterdir()))==1
        completed=[];seen=[];writes=[];write_text=Path.write_text
        def cleanup(journal):
            assert ci.DEADLINE.get()==effective
            if cancel_stage=='image_cleanup':
                os.kill(os.getpid(),signal.SIGTERM)
                time.sleep(.05)
                assert (signal.SIGTERM not in signal.sigpending()) if threaded else (signal.SIGTERM in signal.sigpending())
            completed.append(True)
            return {'complete':True,'errors':[],'references_checked':0}
        def write(path,payload,*a,**k):
            if path.name=='ci-receipt.json':
                writes.append(json.loads(payload))
                if len(writes)==2 and cancel_stage=='receipt':
                    os.kill(os.getpid(),signal.SIGTERM)
                    time.sleep(.05)
            return write_text(path,payload,*a,**k)
        ci.cleanup_images=cleanup;Path.write_text=write
        original_handlers={sig:signal.getsignal(sig) for sig in ci.pg.CANCEL_SIGNALS}
        original_mask=signal.pthread_sigmask(signal.SIG_BLOCK,[])
        try:
            with ci.ci_signals(time.monotonic()+1000) as effective:
                original=signal.getsignal(signal.SIGTERM)
                def delivery(signum,frame):
                    seen.append(json.loads((Path(sys.argv[2])/'ci-receipt.json').read_text()))
                    original(signum,frame)
                signal.signal(signal.SIGTERM,delivery)
                receipt=ci.run(Path(sys.argv[2]),'a'*40,'b'*40,effective)
            assert completed==[True] and seen
            assert all(s['image_cleanup']['complete'] for s in seen)
            if cancel_stage=='image_cleanup':
                assert all(s['real_auth_accepted'] is False for s in seen)
            assert receipt['failure']=='ci:interrupted'
            assert receipt['error_type']=='Blocked' and receipt['failure_stage']==cancel_stage
            assert receipt['cancellation']=={'requested':True,'signals':['SIGTERM'],'stage':cancel_stage}
            assert receipt['image_cleanup']['attempted'] and receipt['image_cleanup']['complete']
            assert receipt['real_auth_accepted'] is receipt['synthetic_fresh_cluster_accepted'] is False
            assert json.loads((Path(sys.argv[2])/'ci-receipt.json').read_text())==receipt
            assert ci.DEADLINE.get() is None and not ci.WORK_ALARM.get()
            assert signal.pthread_sigmask(signal.SIG_BLOCK,[])==original_mask
            assert {sig:signal.getsignal(sig) for sig in ci.pg.CANCEL_SIGNALS}==original_handlers
        finally:
            stop.set()
            if thread:thread.join(2);assert not thread.is_alive()
    ''')
    result = subprocess.run([sys.executable, '-I', '-B', '-c', code, str(ci.ROOT),
        str(tmp_path / 'receipt'), str(threaded), cancel_stage], timeout=10, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('error,code,kind', [
    (ci.pg.Blocked('cleanup:fixture_failed'), 'cleanup:fixture_failed', 'Blocked'),
    (OSError('private diagnostic'), 'ci:image_cleanup_failed', 'OSError'),
    (KeyboardInterrupt(), 'ci:image_cleanup_failed', 'KeyboardInterrupt'),
])
def test_cleanup_exception_retains_incomplete_evidence_and_stage(monkeypatch, tmp_path, error, code, kind):
    stub_success(monkeypatch)
    def cleanup(_journal):
        raise error
    monkeypatch.setattr(ci, 'cleanup_images', cleanup)
    r = ci.run(tmp_path / 'receipt', 'a' * 40, 'b' * 40, ci.time.monotonic() + 1000)
    assert r['status'] == 'cleanup_incomplete'
    assert r['image_cleanup'] == {'attempted':True, 'complete':False, 'errors':[code], 'references_checked':0}
    assert r['failure'] == code and r['failure_stage'] == 'image_cleanup' and r['error_type'] == kind
    assert r['cancellation'] == {'requested':False, 'signals':[]}
    assert r['real_auth_accepted'] is r['synthetic_fresh_cluster_accepted'] is False
    assert json.loads((tmp_path / 'receipt/ci-receipt.json').read_text()) == r
    assert 'private diagnostic' not in json.dumps(r)


@pytest.mark.parametrize('cancel', [False, True])
def test_final_receipt_write_failure_is_not_cancellation_or_success(monkeypatch, tmp_path, cancel):
    stub_success(monkeypatch)
    cleanup_calls, writes, write_text = [], [], Path.write_text
    def cleanup(_journal):
        cleanup_calls.append(True)
        return {'complete':True, 'errors':[], 'references_checked':0}
    def write(path, payload, *args, **kwargs):
        if path.name == 'ci-receipt.json':
            writes.append(json.loads(payload))
            if len(writes) == 2:
                if cancel:
                    os.kill(os.getpid(), signal.SIGTERM)
                    ci.time.sleep(.05)
                raise OSError('private storage detail')
        return write_text(path, payload, *args, **kwargs)
    monkeypatch.setattr(ci, 'cleanup_images', cleanup)
    monkeypatch.setattr(Path, 'write_text', write)
    with ci.ci_signals(ci.time.monotonic() + 1000) as effective:
        with pytest.raises(ci.pg.Blocked, match='^ci:receipt_write_failed$'):
            ci.run(tmp_path / 'receipt', 'a' * 40, 'b' * 40, effective)
    assert cleanup_calls == [True] and len(writes) == 2
    assert writes[-1]['image_cleanup']['complete'] is True
    assert writes[-1]['cancellation']['requested'] is False
    assert json.loads((tmp_path / 'receipt/ci-receipt.json').read_text())['real_auth_accepted'] is False
    with pytest.raises(ci.pg.Blocked, match='^receipt:uncommitted$'):
        ci.validate(tmp_path / 'receipt')
    assert ci.DEADLINE.get() is None and not ci.WORK_ALARM.get()


def test_cancelled_success_with_failed_correction_cannot_validate_old_green(monkeypatch, tmp_path):
    stub_success(monkeypatch)
    proof = tmp_path / 'proof'
    proof.mkdir()
    outer, runtime = success_files(proof)
    def acquire(_manifest, journal, *_args):
        journal.extend(copy.deepcopy(outer['images']))
        return outer['image_ids']
    def execute(_manifest, output, **_kwargs):
        output.mkdir()
        for name in ('result.json', 'owned-resources.json'):
            (output / name).write_bytes((proof / 'runtime' / name).read_bytes())
        return runtime
    monkeypatch.setattr(ci, 'acquire', acquire)
    monkeypatch.setattr(ci.stack, 'execute', execute)
    monkeypatch.setattr(ci, 'cleanup_images', lambda _journal: {
        'complete':True, 'errors':[], 'references_checked':4})
    writes, write_text = [], Path.write_text
    def write(path, payload, *args, **kwargs):
        if path.name == 'ci-receipt.json':
            writes.append(json.loads(payload))
            if len(writes) == 2:
                os.kill(os.getpid(), signal.SIGTERM)
                ci.time.sleep(.05)
            if len(writes) == 3:
                raise OSError('correction failed before writing')
        return write_text(path, payload, *args, **kwargs)
    monkeypatch.setattr(Path, 'write_text', write)
    output = tmp_path / 'receipt'
    with ci.ci_signals(ci.time.monotonic() + 1000) as effective:
        with pytest.raises(ci.pg.Blocked, match='^ci:receipt_write_failed$'):
            ci.run(output, 'a' * 40, 'b' * 40, effective)
    assert len(writes) == 3 and writes[1]['synthetic_fresh_cluster_accepted'] is True
    assert writes[2]['cancellation']['requested'] and writes[2]['synthetic_fresh_cluster_accepted'] is False
    # The failed write leaves a byte-valid, fully proven old success. Independent
    # validation must still reject it, including a workflow's always() path.
    assert json.loads((output / 'ci-receipt.json').read_text())['synthetic_fresh_cluster_accepted'] is True
    with pytest.raises(ci.pg.Blocked, match='^receipt:uncommitted$'):
        ci.validate(output)
    validator = subprocess.run([sys.executable, '-I', '-B', str(ci.ROOT / 'scripts/fresh_cluster_ci.py'),
        '--output', str(output), '--validate-only'], timeout=10, text=True, capture_output=True)
    assert validator.returncode != 0 and 'receipt:uncommitted' in validator.stderr
    assert ci.DEADLINE.get() is None and not ci.WORK_ALARM.get()


def test_success_cleanup_keeps_acceptance_and_original_deadline(monkeypatch, tmp_path):
    stub_success(monkeypatch)
    deadline = ci.time.monotonic() + 1000
    def cleanup(_journal):
        assert ci.DEADLINE.get() == deadline
        return {'complete':True, 'errors':[], 'references_checked':0}
    monkeypatch.setattr(ci, 'cleanup_images', cleanup)
    r = ci.run(tmp_path / 'receipt', 'a' * 40, 'b' * 40, deadline)
    assert r['status'] == 'protocol_passed' and 'failure' not in r
    assert r['image_cleanup'] == {'attempted':True, 'complete':True, 'errors':[], 'references_checked':0}
    assert r['real_auth_accepted'] is r['synthetic_fresh_cluster_accepted'] is True
    assert r['cancellation'] == {'requested':False, 'signals':[]}
    assert json.loads((tmp_path / 'receipt/ci-receipt.json').read_text()) == r
    assert not (tmp_path / 'receipt/ci-receipt.pending').exists()


def test_receipt_commit_failure_leaves_validation_blocked(monkeypatch, tmp_path):
    stub_success(monkeypatch)
    monkeypatch.setattr(ci, 'cleanup_images', lambda _journal: {'complete':True, 'errors':[], 'references_checked':0})
    unlink = Path.unlink
    def fail_commit(path, *args, **kwargs):
        if path.name == 'ci-receipt.pending':
            raise OSError('commit failed')
        return unlink(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'unlink', fail_commit)
    with pytest.raises(ci.pg.Blocked, match='^ci:receipt_write_failed$'):
        ci.run(tmp_path / 'receipt', 'a' * 40, 'b' * 40, ci.time.monotonic() + 1000)
    assert json.loads((tmp_path / 'receipt/ci-receipt.json').read_text())['synthetic_fresh_cluster_accepted'] is True
    with pytest.raises(ci.pg.Blocked, match='^receipt:uncommitted$'):
        ci.validate(tmp_path / 'receipt')


@pytest.mark.parametrize('symlink', [False, True])
def test_pending_receipt_guard_rejects_even_fully_proven_success(tmp_path, symlink):
    success_files(tmp_path)
    assert len(ci.validate(tmp_path)) == 4
    pending = tmp_path / 'ci-receipt.pending'
    if symlink:
        pending.symlink_to(tmp_path / 'absent')
    else:
        pending.touch()
    with pytest.raises(ci.pg.Blocked, match='^receipt:uncommitted$'):
        ci.validate(tmp_path)


@pytest.mark.parametrize('mode,threaded', [
    ('nested', False), ('nested', True), ('observer', False), ('observer', True),
    ('body', False), ('install', False), ('restore_fault', False),
    ('restore_cancel', True), ('restore_cancel_body', True),
    ('outer_exception', False), ('worker', True),
])
def test_deferred_observer_restores_handlers_masks_and_error_boundaries(tmp_path, mode, threaded):
    code = 'import sys;sys.path.insert(0,sys.argv[1]);\n' + dedent('''
        import os,signal,threading,time
        from unittest.mock import patch
        from scripts import private_postgres_source as pg
        mode=sys.argv[2];threaded=sys.argv[3]=='True'
        initial={sig:signal.getsignal(sig) for sig in pg.CANCEL_SIGNALS}
        mask=signal.pthread_sigmask(signal.SIG_BLOCK,[])
        calls=[];observed=[];stop=threading.Event();ready=threading.Event()
        def handler(signum,frame):
            calls.append(signum)
            raise pg.Blocked('runtime:fixture_cancelled')
        for sig in pg.CANCEL_SIGNALS:signal.signal(sig,handler)
        def observer(sig):
            observed.append(sig)
            if mode in ('observer','body'):raise ValueError('observer failed')
        def worker():
            signal.pthread_sigmask(signal.SIG_UNBLOCK,pg.CANCEL_SIGNALS)
            if mode=='worker':
                before=signal.pthread_sigmask(signal.SIG_BLOCK,[])
                try:
                    with pg.defer_cancellation(on_cancel=observer):
                        raise AssertionError('non-main observer admitted')
                except pg.Blocked as error:
                    assert str(error)=='runtime:cancellation_main_thread_required'
                assert before==signal.pthread_sigmask(signal.SIG_BLOCK,[])
            ready.set();assert stop.wait(5)
        thread=None
        if threaded:thread=threading.Thread(target=worker);thread.start();assert ready.wait(2)
        original=signal.signal;install_calls=[];restore_injected=[]
        def change(sig,target):
            install_calls.append((sig,target))
            if mode=='install' and len(install_calls)==2:raise OSError('partial install failed')
            if mode=='restore_fault' and target is handler and not restore_injected:
                restore_injected.append(True);raise OSError('one restore failed')
            result=original(sig,target)
            if mode in ('restore_cancel','restore_cancel_body') and sig==signal.SIGTERM and target is handler:
                os.kill(os.getpid(),signal.SIGTERM);time.sleep(.05)
            return result
        error=None
        try:
            if mode!='worker':
                try:
                    with patch.object(signal,'signal',change):
                        if mode=='outer_exception':
                            try:raise LookupError('outer handled error')
                            except LookupError:
                                with pg.defer_cancellation(on_cancel=observer):
                                    os.kill(os.getpid(),signal.SIGTERM)
                        else:
                            with pg.defer_cancellation(on_cancel=observer):
                                if mode=='nested':
                                    with pg.defer_cancellation(on_cancel=lambda sig:observed.append(('inner',sig))):
                                        os.kill(os.getpid(),signal.SIGTERM);time.sleep(.05)
                                elif mode in ('observer','body'):
                                    os.kill(os.getpid(),signal.SIGTERM)
                                    if mode=='body':raise RuntimeError('original body error')
                                    time.sleep(.05)
                                elif mode=='restore_cancel_body':raise RuntimeError('original body error')
                except BaseException as caught:error=caught
                expected={'observer':ValueError,'body':RuntimeError,'install':OSError,'restore_fault':OSError,
                    'restore_cancel_body':RuntimeError}.get(mode,pg.Blocked)
                assert type(error) is expected,(mode,type(error),error)
                if expected is pg.Blocked:assert str(error)=='runtime:fixture_cancelled'
                if mode in ('body','restore_cancel_body'):assert str(error)=='original body error'
                if mode=='nested':
                    assert signal.SIGTERM in observed and ('inner',signal.SIGTERM) in observed
                    assert calls==[signal.SIGTERM]
            assert signal.pthread_sigmask(signal.SIG_BLOCK,[])==mask
            assert all(signal.getsignal(sig) is handler for sig in pg.CANCEL_SIGNALS)
        finally:
            stop.set()
            if thread:thread.join(2);assert not thread.is_alive()
            for sig,old in initial.items():original(sig,old)
            signal.pthread_sigmask(signal.SIG_SETMASK,mask)
    ''')
    result = subprocess.run([sys.executable, '-I', '-B', '-c', code, str(ci.ROOT), mode, str(threaded)],
        timeout=10, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr


def test_cleanup_deadline_is_not_extended_for_cancellation(monkeypatch, tmp_path):
    stub_success(monkeypatch)
    deadline = ci.time.monotonic() + 1000
    calls = []
    def cleanup(_journal):
        calls.append(ci.DEADLINE.get())
        monkeypatch.setattr(ci.time, 'monotonic', lambda: deadline)
        return {'complete':True, 'errors':[], 'references_checked':0}
    monkeypatch.setattr(ci, 'cleanup_images', cleanup)
    r = ci.run(tmp_path / 'receipt', 'a' * 40, 'b' * 40, deadline)
    assert calls == [deadline] and r['image_cleanup']['complete']
    assert r['status'] == 'cleanup_incomplete' and r['failure'] == 'ci:absolute_deadline'
    assert r['failure_stage'] == 'image_cleanup' and r['error_type'] == 'Blocked'
    assert r['real_auth_accepted'] is r['synthetic_fresh_cluster_accepted'] is False
    assert json.loads((tmp_path / 'receipt/ci-receipt.json').read_text()) == r


def test_workflow_remains_inactive_and_upload_requires_validation():
    text = (Path(__file__).resolve().parents[1] / ".github/workflows/synthetic-fresh-cluster.yml").read_text()
    assert "false && github.repository" in text and "github.event.created == true" in text
    assert "github.run_attempt == 1" in text and "timeout-minutes: 30" in text
    assert "FROZEN_SOURCE_SHA: ''" in text and "FROZEN_MANIFEST_SHA256: ''" in text
    assert "steps.receipt.outcome == 'success'" in text and "retention-days: 1" in text
    assert "workflow_dispatch" not in text and "actions/cache" not in text


def test_workflow_doctor_invocation_is_accepted_by_real_cli():
    # A can run in the optional SDK sidecar. Doctor must use the application
    # interpreter retained before CI creates that sidecar, with no setup,
    # Docker, network or database operation.
    text = (ci.ROOT / ".github/workflows/synthetic-fresh-cluster.yml").read_text()
    lines = [line.strip() for line in text.splitlines() if "scripts/cloud_dev.py doctor" in line]
    assert len(lines) == 1
    arguments = shlex.split(lines[0])
    arguments[0] = os.environ.get("COSTFLOW_TEST_APPLICATION_PYTHON", sys.executable)
    result = subprocess.run(arguments, cwd=ci.ROOT, timeout=20, check=False,
        text=True, capture_output=True, env=os.environ | {"PYTHONDONTWRITEBYTECODE":"1"})
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout[result.stdout.index("{\n"):])
    assert report["python"] == report["required_python"] == "3.13.7"
    assert report["release_qualified"] is False
    assert report["runtime"] == {"active_locked_requirements": 113, "lock_mismatches": 0,
        "optional_tencent_sdk_in_application_venv": False, "pip_check": "passed"}


def test_workflow_doctor_uses_explicit_application_interpreter(monkeypatch):
    application_python = os.environ.get("COSTFLOW_TEST_APPLICATION_PYTHON", sys.executable)
    monkeypatch.setenv("COSTFLOW_TEST_APPLICATION_PYTHON", application_python)
    monkeypatch.setattr(sys, "executable", "sdk-sidecar-must-not-run-application-doctor")
    test_workflow_doctor_invocation_is_accepted_by_real_cli()
