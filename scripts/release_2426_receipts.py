"""Local, fail-closed adapter for real image-only release observations.

No network, subprocess, credential or deployment operations. Input digests must
be selected by the coordinator from genuine process/observation producers.
Hashes authenticate bytes, not who created them. Never use test fixtures here.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import shlex
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

from scripts import release_226_feed as feed
from scripts import release_226_tail as tail

for _module, _digest in (
    (tail, "ec5731f8b1347d668140eece3602a74a97c4c3a3cfe1e8a744cc80910671acd8"),
    (feed, "62a9b7a093c2120d10abc2d433b2dc34084660509197d103cfed146974f22b96"),
):
    if hashlib.sha256(Path(_module.__file__).read_bytes()).hexdigest() != _digest:
        raise ValueError("Unreviewed release operator dependency")

SOURCE = ["36f55ef607eb120d8b7337203f5581efa480f212",
          "261a42fe5cce3d27679cd60ba6aa86eaa31de266",
          "13c4bcdaf5854f31128a7a6eef566bf1dd0186967bf495c707c95e6746c0c6af"]
CANDIDATE = "sha256:c1d55f1818e3c65d2ea4ae2462b1b34845199006f655dce573a77eded70ffc06"
RECOVERY = "sha256:611961328f949190c6f9aee6d8556077fadafdf34b5a2d54c790f8a43c3fd69d"
OPERATIONAL = "d17983cd5cc0e7a81b308faf931fd822a700b2dd"
ASSET_SET = "bc82568947e36e7f59ccc3371bb0bcf16b0bf4d7cbbf83d8c2730bdfcc258af8"
OBSERVER_SHA256 = "af03fabf764bbbdc402fa0a9940a467bfb30313ec46e957773ddea32c48e6d41"
MODULES = {"image_only_controller.py", "single_lock_release.py", "release_io.py",
           "production_deploy_gate.py", "artifact_identity.py", "backup_collector.py",
           "copy_extract.py", "rehearsal_entry.py"}
API, WORKER, GATEWAY = "costflow-business-api", "costflow-projection-job-executor", "supabase-kong"
UTC = timezone.utc  # noqa: UP017 - retain Python 3.10 runtime compatibility
MAX_AGE = timedelta(minutes=10)
ENVELOPE_SHA256 = "e776bcda690f0ceb80e4221ec9dcff2a8b02b7e1008efa75be928b8bc0ffe401"
SSH_PREFIX = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', 'costflow-prod']


def require(value, message):
    if not value:
        raise ValueError(message)


def timestamp(value):
    require(isinstance(value, str), "Missing timestamp")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(result.tzinfo is not None, "Naive timestamp")
    return result.astimezone(UTC)


def descriptor(path):
    return tail._file_descriptor(Path(path))


def bound(value, *, parse=True):
    require(isinstance(value, dict), "Missing file descriptor")
    actual = descriptor(value["path"])
    require(actual["sha256"] == value["sha256"], "Input digest drift")
    if "bytes" in value:
        require(actual["bytes"] == value["bytes"], "Input size drift")
    raw = Path(actual["path"]).read_bytes()
    return (json.loads(raw.decode("utf-8-sig")) if parse else raw), actual


def interval(record):
    start, end = timestamp(record["started_at"]), timestamp(record["finished_at"])
    require(start <= end, "Reversed time interval")
    return start, end


def successful_local(record, *, now=None, recent=False):
    """Local UTC is only compared with other actual local UTC samples."""
    start, end = interval(record)
    require(type(record['exit_code']) is int and record['exit_code'] == 0
            and record['outcome'] == 'completed' and record['transport_status'] == 'success'
            and record['readback_required'] is False and record['timeout'] is False
            and record['stream_errors'] == [], 'Process incomplete; unknown/readback required')
    if now is not None:
        require(end <= now and (not recent or now - end <= MAX_AGE), 'Local execution/readback stale')
    for key in ('stdout', 'stderr'):
        bound(record[key], parse=False)
    return start, end


def clock_interval(start, end):
    """Validate ordered server clock samples, never estimate a host clock offset."""
    for sample in (start, end):
        require(type(sample['monotonic_before_ns']) is int
                and type(sample['monotonic_after_ns']) is int
                and 0 <= sample['monotonic_before_ns'] <= sample['monotonic_after_ns'],
                'Invalid server monotonic clock sample')
    a, b = timestamp(start['utc']), timestamp(end['utc'])
    require(a <= b and start['monotonic_after_ns'] <= end['monotonic_before_ns'],
            'Reversed server clock')
    # datetime ISO timestamps have microsecond precision. This is its exact
    # quantization bound, not an allowed clock skew or a host offset tolerance.
    elapsed = (b - a) // timedelta(microseconds=1) * 1000
    lower = end['monotonic_before_ns'] - start['monotonic_after_ns']
    upper = end['monotonic_after_ns'] - start['monotonic_before_ns']
    require(lower - 1000 <= elapsed <= upper + 1000, 'Inconsistent server UTC/monotonic clocks')
    return a, b


def readback_context(value, *, plan, plan_digest, review_digest, target_root, now):
    """Validate an actual current original-SSH fetch, including its raw stdout.

    A read-only observer rehearsal passes review_digest=None. This API does not
    approve a deployment and cannot substitute for prepare_receipts().
    """
    record, desc = bound(value)
    require(record['schema'] == 'costflow.server_evidence_readback_execution.v1'
            and record['scope'] == 'production' and record['synthetic'] is False
            and record['producer'] == 'actual_process_supervisor', 'Not an actual server readback')
    successful_local(record, now=now, recent=True)
    require(record['transport_argv'] == SSH_PREFIX + ['sudo -n python3 -I -B -'],
            'Readback must use original SSH identity')
    script, script_desc = bound(record['script'], parse=False)
    require(record['bytes_written_to_pipe'] == len(script)
            and record['script_sha256'] == script_desc['sha256'], 'Readback script binding mismatch')
    payload, stdout = bound(record['stdout'])
    require(payload['schema'] == 'costflow.server_evidence_readback.v1'
            and payload['target_root'] == target_root
            and payload['plan_sha256'] == plan_digest
            and payload['review_sha256'] == review_digest
            and payload['daemon_id'] == plan['io']['daemon_id'], 'Readback target/plan mismatch')
    require(payload['captured_at'] == payload['captured_clock']['utc']
            and isinstance(payload['boot_id'], str) and bool(payload['boot_id']),
            'Missing current server clock')
    files = {}
    for entry in payload['files'].values():
        path = entry['path']
        require(path not in files and isinstance(path, str) and path.startswith('/')
                and '\\' not in path and all(p not in ('', '.', '..') for p in path.split('/')[1:]),
                'Duplicate/noncanonical readback path')
        raw = base64.b64decode(entry['base64'], validate=True)
        require(type(entry['bytes']) is int and entry['bytes'] == len(raw)
                and entry['sha256'] == hashlib.sha256(raw).hexdigest(), 'Readback raw bytes mismatch')
        files[path] = raw
    require(files, 'Empty current server readback')
    return {'payload': payload, 'files': files, 'execution': record, 'descriptor': desc, 'stdout': stdout}


def readback_file(context, local, remote):
    raw, desc = bound(local, parse=False)
    require(context['files'].get(remote) == raw, 'Evidence absent/drifted in current server readback')
    return desc


def server_envelope(value, *, role, phase, plan, plan_digest, review_digest,
                    target_root, envelope_digest, readback):
    started, sd = bound(value['started'])
    final, fd = bound(value['final'])
    require(started['schema'] == 'costflow.server_process_started.v1'
            and final['schema'] == 'costflow.server_process_final.v1', 'Missing server process envelope')
    for name in ('scope', 'role', 'phase', 'target_root', 'daemon_id', 'plan_sha256',
                 'review_sha256', 'source', 'operational_commit', 'producer_sha256',
                 'argv', 'started_clock', 'child_pid', 'boot_id', 'output_dir', 'timeout_seconds'):
        require(started[name] == final[name], 'Server envelope identity drift')
    require(final['scope'] == 'production' and final['role'] == role and final['phase'] == phase
            and final['target_root'] == target_root and final['daemon_id'] == plan['io']['daemon_id']
            and final['plan_sha256'] == plan_digest and final['review_sha256'] == review_digest
            and final['source'] == SOURCE and final['operational_commit'] == OPERATIONAL
            and final['producer_sha256'] == envelope_digest
            and final['boot_id'] == readback['payload']['boot_id'], 'Server process target/source mismatch')
    require(type(final['child_pid']) is int and final['child_pid'] > 0
            and final['started_sha256'] == sd['sha256'], 'Server process started binding mismatch')
    require(type(final['timeout_seconds']) in (int, float) and 0 < final['timeout_seconds'] <= 5400,
            'Invalid server process timeout')
    root = PurePosixPath(target_root)
    output = PurePosixPath(final['output_dir'])
    require(str(output) == final['output_dir'] and '..' not in output.parts
            and output.is_relative_to(root / 'process-envelopes') and output != root / 'process-envelopes',
            'Unapproved server envelope output')
    readback_file(readback, sd, str(output / 'started.json'))
    readback_file(readback, fd, str(output / 'final.json'))
    argv = final['argv']
    if role == 'controller':
        expected = ['python3', '-B', target_root + '/scripts/image_only_controller.py',
                    '--plan', target_root + '/plan.json', '--plan-sha256', plan_digest,
                    '--rehearsal', target_root + '/review.json', '--rehearsal-sha256', review_digest, '--apply']
    else:
        require(role == 'observer' and phase in {'before_deploy', 'after_deploy', 'after_canary'},
                'Unknown server process role')
        output = PurePosixPath(argv[-1])
        require(str(output) == argv[-1] and output.parent == root / 'observations'
                and output.suffix == '.json', 'Unapproved observer output')
        expected = ['python3', '-I', '-B', target_root + '/scripts/release_2426_observe.py',
                    '--plan', target_root + '/plan.json', '--plan-sha256', plan_digest,
                    '--phase', phase, '--output', str(output)]
    require(argv == expected, 'Server command differs from exact reviewed entry')
    require(type(final['exit_code']) is int and final['exit_code'] == 0
            and final['outcome'] == 'completed' and final['readback_required'] is False,
            'Server process failed/incomplete; unknown/readback required')
    a, b = clock_interval(final['started_clock'], final['finished_clock'])
    clock_interval(final['finished_clock'], readback['payload']['captured_clock'])
    return final, {'started': sd, 'final': fd}, (a, b)


def envelope_transport(argv, envelope):
    require(argv[:7] == SSH_PREFIX and len(argv) == 8, 'Wrong original SSH transport')
    command = shlex.split(argv[7])
    root = envelope['target_root']
    require(command[:5] == ['sudo', '-n', 'python3', '-B', root + '/scripts/release_2426_envelope.py']
            and len(command[5:]) % 2 == 0, 'Wrong server envelope command')
    flags = command[5::2]
    require(len(flags) == len(set(flags)), 'Duplicate server envelope argument')
    actual = dict(zip(flags, command[6::2], strict=True))
    expected = {'--role': envelope['role'], '--root': root, '--plan-sha256': envelope['plan_sha256'],
                '--output-dir': envelope['output_dir'], '--timeout': str(float(envelope['timeout_seconds'])),
                '--expected-helper-sha256': envelope['producer_sha256']}
    if envelope['review_sha256'] is not None:
        expected['--review-sha256'] = envelope['review_sha256']
    if envelope['role'] == 'observer':
        expected.update({'--phase': envelope['phase'], '--observation-output': envelope['argv'][-1]})
    require(actual == expected, 'Server envelope transport arguments drifted')


def observer_transport(value, envelope, *, now):
    record, desc = bound(value)
    require(record['schema'] == 'costflow.observer_execution.v1'
            and record['producer'] == 'actual_process_supervisor' and record['synthetic'] is False
            and record['scope'] == 'production' and record['argv'] == envelope['argv'],
            'Observer transport identity mismatch')
    envelope_transport(record['transport_argv'], envelope)
    require(record['server_envelope_output'] == envelope['output_dir']
            and record['envelope_sha256'] == envelope['producer_sha256'], 'Observer SSH binding mismatch')
    return successful_local(record, now=now), desc


def signed_identity(path):
    require(isinstance(ASSET_SET, str) and re.fullmatch(r"[0-9a-f]{64}", ASSET_SET) is not None, "Signed36f asset set not yet reviewed")
    require(isinstance(OPERATIONAL, str) and re.fullmatch(r"[0-9a-f]{40}", OPERATIONAL) is not None, "Operational source identity not yet reviewed")
    signed, binding, _assets, aset = tail._validate_signed_build(Path(path))
    require(tail.RELEASE_VERSION == "2.4.26" and tail.PREVIOUS_VERSION == "2.4.25",
            "Wrong release operator imports")
    require([binding["commit"], binding["tree"], binding["source_archive_sha256"]] == SOURCE,
            "Signed application source mismatch")
    require(signed["full_gate"]["status"] == "passed", "This release requires real full Gate")
    require(aset == ASSET_SET, "Immutable seven-asset set mismatch")
    return signed, binding, aset


def review_bundle(inputs):
    plan, pd = bound(inputs["plan"])
    review, rd = bound(inputs["review"])
    require(plan["operation"] == "deployment" and plan["migration_free"] is True,
            "Not migration-free deployment")
    require(plan["io"]["scope"] == "production" and plan["io"]["engine_mode"] == "classic",
            "Not the reviewed production target")
    require(plan["source"] == SOURCE and plan["candidate_image"] == CANDIDATE
            and plan["recovery_image"] == RECOVERY, "Fixed artifact identity mismatch")
    require(review["kind"] == "independently-reviewed-real-rehearsal"
            and review["result"] == "passed" and review["plan_sha256"] == pd["sha256"]
            and review["operational_commit"] == OPERATIONAL
            and review["application_candidate"] == SOURCE[0], "Review/plan/source mismatch")
    for name in ("candidate_image", "recovery_image", "recovery_source"):
        require(review[name] == plan[name], "Review artifact mismatch")
    hashes = review["operational_modules"]
    require(set(hashes) == MODULES, "Incomplete eight-module binding")
    for name, digest in hashes.items():
        require(descriptor(Path(inputs["module_root"]) / name)["sha256"] == digest,
                "Operational module bytes changed")
    require(review["controller_sha256"] == hashes["image_only_controller.py"],
            "Controller hash mismatch")
    require(plan["io"]["managed_names"] == [API, WORKER]
            and plan["io"]["gateway_name"] == GATEWAY, "Managed roles changed")
    inv = plan["protected_inventory"]
    require(inv["scope"] == "all-installed-images-and-running-services", "Role scope missing")
    for key, expected in (("roles", inv["source_report_sha256"]),
                          ("roles_review", inv["review_sha256"])):
        _, d = bound(inputs[key])
        require(d["sha256"] == expected, "Role-source binding mismatch")
    return plan, review, pd, rd


def materialized_probe(value, mapping):
    """Map only nested probe descriptors; retain original receipt bytes."""
    def remote(raw):
        require(isinstance(raw, str) and raw.startswith("/") and
                "\\" not in raw and all(p not in ("", ".", "..")
                for p in raw.split("/")[1:]), "Noncanonical remote path")
        return PurePosixPath(raw)

    def local(raw):
        p = Path(raw)
        require(p.is_absolute() and str(p) == raw and ".." not in p.parts,
                "Noncanonical local path")
        for component in (p, *p.parents):
            info = component.lstat()
            require(not stat.S_ISLNK(info.st_mode) and
                    not (getattr(info, "st_file_attributes", 0) & 0x400),
                    "Symlink/reparse evidence path")
        require(p.resolve(strict=True) == p, "Local alias")
        return p

    rr, lr = remote(mapping["remote_root"]), local(mapping["local_root"])
    require(lr.is_dir(), "Invalid local root")
    seen_remote, seen_local, result = set(), set(), None
    for entry in mapping["files"]:
        rd, ld = entry["remote"], entry["local"]
        rp, lp = remote(rd["path"]), local(ld["path"])
        require(rp != rr and rp.is_relative_to(rr) and lp != lr and
                lp.is_relative_to(lr), "Evidence outside approved roots")
        require(rp not in seen_remote and lp not in seen_local, "Duplicate mapping")
        seen_remote.add(rp)
        seen_local.add(lp)
        require(lp.is_file() and type(rd["bytes"]) is int and rd["bytes"] >= 0
                and rd["bytes"] == ld["bytes"] and rd["sha256"] == ld["sha256"],
                "Mapping identity mismatch")
        raw = lp.read_bytes()
        require(len(raw) == ld["bytes"] and hashlib.sha256(raw).hexdigest() == ld["sha256"],
                "Materialized bytes drift")
        require(local(ld["path"]) == lp, "Materialized path changed")
        if rd == value:
            result = raw
    require(result is not None, "Missing exact probe mapping")
    return result


def observation(value, *, phase, plan, plan_digest, observer_digest, now, materialization):
    approved_root = str(PurePosixPath(plan["observer_code"]["path"]).parent.parent / "observations")
    require(materialization["remote_root"] == approved_root, "Unapproved remote evidence root")
    obj, desc = bound(value)
    require(obj["schema"] == "costflow.release_tail_observation.v1"
            and obj["scope"] == "production" and obj["phase"] == phase,
            "Wrong observation scope/phase")
    require(obj["plan_sha256"] == plan_digest and obj["producer_sha256"] == observer_digest
            and obj["daemon_id"] == plan["io"]["daemon_id"], "Observer/plan/daemon mismatch")
    start, end = interval(obj)
    captured = timestamp(obj["captured_at"])
    require(start <= captured <= end <= now, "Observation timestamp mismatch")
    if phase != "before_deploy":
        require(now - end <= MAX_AGE, "Observation stale")
    services = obj["services"]
    require(set(services) == {API, WORKER, GATEWAY}, "Missing or extra service role")
    baseline = plan["protected_inventory"]["service_images"]
    for name, service in services.items():
        require(re.fullmatch(r"[0-9a-f]{64}", service["id"]) is not None
                and service["running"] is True, "Service identity/state invalid")
        expected = baseline[name] if phase == "before_deploy" or name == GATEWAY else CANDIDATE
        require(service["image"] == expected, "Wrong service image")
        if phase != "before_deploy" and name in {API, WORKER}:
            require(service["source"] == SOURCE, "Service source mismatch")
    require(services[API]["min_client_version"] == "2.4.0"
            and obj["business_api_min_client_version"] == "2.4.0", "Floor changed or unreadable")
    public = obj["public_version"]
    require(public["status"] == 200 and public["min_client_version"] == "2.4.0"
            and public["tls_verified"] is True
            and public["url"] == "https://api.costflowx.com/business-api/meta/version", "Public floor/TLS mismatch")
    require(start <= timestamp(public["captured_at"]) <= end, "Public floor time mismatch")
    require(set(obj["probes"]) == {"internal", "external"}, "Probe coverage incomplete")
    for role, probe in obj["probes"].items():
        require(probe["script_sha256"] == plan["probes"][role]["sha256"]
                and type(probe["exit_code"]) is int and probe["exit_code"] == 0, "Probe failed/drifted")
        a, b = interval(probe)
        require(start <= a <= b <= end, "Probe time mismatch")
        out = materialized_probe(probe["stdout"], materialization)
        err = materialized_probe(probe["stderr"], materialization)
        require(out.strip() == b"PASS" and not err.strip(), "Unexpected probe evidence")
    return obj, desc


def prepare_receipts(inputs, *, now=None):
    """Return two envelopes only after genuine, coordinator-selected raw evidence."""
    now = now or datetime.now(UTC)
    signed, binding, aset = signed_identity(inputs["signed_build"])
    plan, review, pd, rd = review_bundle(inputs)
    _, observer = bound(inputs["observer_code"], parse=False)
    require(observer["sha256"] == OBSERVER_SHA256, "Unreviewed observer code")
    _, helper = bound(inputs['envelope_code'], parse=False)
    require(helper['sha256'] == ENVELOPE_SHA256, 'Unreviewed server envelope code')
    root = review['target_local_input_root'].rstrip('/')
    readback = readback_context(inputs['current_readback'], plan=plan, plan_digest=pd['sha256'],
                               review_digest=rd['sha256'], target_root=root, now=now)
    server, server_desc, (server_start, server_end) = server_envelope(
        inputs['server_envelopes']['controller'], role='controller', phase=None, plan=plan,
        plan_digest=pd['sha256'], review_digest=rd['sha256'], target_root=root,
        envelope_digest=helper['sha256'], readback=readback)
    server_now = timestamp(readback['payload']['captured_at'])
    execution, ed = bound(inputs["execution"])
    require(execution["schema"] == "costflow.production_controller_execution.v1"
            and execution["scope"] == "production"
            and execution["producer"] == "actual_process_supervisor"
            and execution["synthetic"] is False, "Not a real production execution record")
    require(type(execution["exit_code"]) is int and execution["exit_code"] == 0
            and execution["outcome"] == "completed", "Controller did not complete successfully")
    require(execution["plan_sha256"] == pd["sha256"]
            and execution["review_sha256"] == rd["sha256"]
            and execution["operational_modules"] == review["operational_modules"]
            and execution["operational_commit"] == OPERATIONAL
            and execution["daemon_id"] == plan["io"]["daemon_id"], "Execution binding mismatch")
    argv = execution["argv"]
    require(argv == ["python3", "-B", root + "/scripts/image_only_controller.py",
                     "--plan", root + "/plan.json", "--plan-sha256", pd["sha256"],
                     "--rehearsal", root + "/review.json", "--rehearsal-sha256", rd["sha256"],
                     "--apply"], "Execution command differs from exact reviewed entry")
    started, finished = successful_local(execution, now=now, recent=True)
    envelope_transport(execution['transport_argv'], server)
    require(execution['envelope_helper'] == helper and execution['envelope_output_dir'] == server['output_dir'],
            'Execution server envelope binding mismatch')
    require(server_end <= timestamp(plan['transaction_deadline'])
            and server_now - server_end <= MAX_AGE, 'Server execution stale/outside window')
    state, sd = bound(inputs["state"])
    require(state["status"] == "deployed" and state["source"] == SOURCE
            and state["candidate"] == CANDIDATE and state["recovery"] == RECOVERY
            and state["recovery_source"] == plan["recovery_source"], "Not fixed deployed terminal")
    require(state["current"] == plan["protected_inventory"]["service_images"][API],
            "Original image mismatch")
    require(type(state["time"]) in (int, float), "Missing terminal timestamp")
    readback_file(readback, sd, plan['receipt_directory'].rstrip('/') + '/state.json')
    require(server_start <= datetime.fromtimestamp(state["time"], UTC) <= server_end,
            "Terminal state outside actual execution")
    before, bd = observation(inputs["before"], phase="before_deploy", plan=plan,
                             plan_digest=pd["sha256"], observer_digest=observer["sha256"], now=server_now, materialization=inputs["probe_materialization"])
    after, ad = observation(inputs["after"], phase="after_deploy", plan=plan,
                            plan_digest=pd["sha256"], observer_digest=observer["sha256"], now=server_now, materialization=inputs["probe_materialization"])
    envelope_evidence = {'controller': server_desc}
    transport_evidence, transports = {}, {}
    for phase, obj, desc in [('before_deploy', before, bd), ('after_deploy', after, ad)]:
        env, env_desc, (a, b) = server_envelope(inputs['server_envelopes'][phase], role='observer',
            phase=phase, plan=plan, plan_digest=pd['sha256'], review_digest=rd['sha256'],
            target_root=root, envelope_digest=helper['sha256'], readback=readback)
        require(a <= timestamp(obj['started_at']) <= timestamp(obj['finished_at']) <= b,
                'Observation outside server process envelope')
        readback_file(readback, desc, env['argv'][-1])
        transports[phase], transport_evidence[phase] = observer_transport(inputs['observer_executions'][phase], env, now=now)
        envelope_evidence[phase] = env_desc
    require(server_start - MAX_AGE <= timestamp(before["finished_at"]) <= server_start
            and server_end <= timestamp(after["started_at"]), "Before/after execution order invalid")
    require(transports['before_deploy'][1] <= started <= finished <= transports['after_deploy'][0]
            and transports['after_deploy'][1] <= interval(readback['execution'])[0],
            'Local observer/controller/readback causality invalid')
    require(before["services"][GATEWAY]["id"] == after["services"][GATEWAY]["id"],
            "Gateway replaced")
    require(all(before["services"][n]["id"] != after["services"][n]["id"] for n in (API, WORKER)),
            "Managed service replacement not observed")
    evidence = {"execution": ed, "state": sd, "before": bd, "after": ad,
                "plan": pd, "review": rd, "observer_code": observer,
                "envelope_code": helper, "server_envelopes": envelope_evidence,
                "observer_executions": transport_evidence, "current_readback": readback['descriptor'],
                "roles": descriptor(inputs["roles"]["path"]),
                "roles_review": descriptor(inputs["roles_review"]["path"])}
    common = {"release_version": "2.4.26", "binding": binding, "asset_set_sha256": aset,
              "ready": True, "terminal_status": "passed", "signed_build": signed,
              "generated_at": now.isoformat(), "evidence": evidence,
              "operational_commit": OPERATIONAL,
              "coverage_limits": "Bounded real read-only deployment probes; no new login, credentialed business, full restore or UI acceptance. Original full Gate and synthetic-auth A/B keep their original scope."}
    deploy = {**common, "schema": tail._PHASE_SCHEMAS["deploy"], "mode": "image_only_deployment",
              "target": "prod", "remote_writes": True, "installed_image": CANDIDATE,
              "min_client_version_before": "2.4.0", "min_client_version": "2.4.0",
              "migration_changed": False, "migration_evidence": "Exact reviewed migration-free controller/plan executed with exit zero; not a new live migration-ledger read."}
    smoke = {**common, "schema": tail._PHASE_SCHEMAS["smoke"],
             "mode": "bounded_readonly_post_deploy", "remote_writes": False,
             "full_entry_smoke": False, "coverage": ["health", "ready", "meta", "public_tls",
             "api_worker_image_source_running", "gateway_identity_running", "retained_floor"]}
    return deploy, smoke


def prepare_floor(inputs, *, now=None):
    now = now or datetime.now(UTC)
    pp = Path(inputs["prepared_manifest"])
    prepared = tail.load_prepared_manifest(pp)
    require([prepared["binding"][k] for k in ("commit", "tree", "source_archive_sha256")] == SOURCE,
            "Prepared application source mismatch")
    require(prepared["asset_set_sha256"] == ASSET_SET, "Prepared immutable asset-set mismatch")
    tail._validate_feed_readback(Path(inputs["feed_readback"]), prepared_path=pp.resolve(), prepared=prepared)
    cp = Path(inputs["canary"])
    tail._validate_canary(cp, prepared=prepared)
    canary = json.loads(cp.read_text(encoding="utf-8-sig"))
    deployment, dd = bound(prepared["evidence"]["deploy"])
    require(deployment["mode"] == "image_only_deployment" and deployment["installed_image"] == CANDIDATE,
            "Missing current image deployment")
    plan, review, pd, rd = review_bundle(inputs)
    require(deployment["evidence"]["plan"] == pd and deployment["evidence"]["review"] == rd,
            "Floor plan differs from accepted deployment")
    _, observer = bound(inputs["observer_code"], parse=False)
    require(observer["sha256"] == OBSERVER_SHA256, "Unreviewed observer code")
    require(observer == deployment["evidence"]["observer_code"], "Floor observer differs from deployment")
    _, helper = bound(inputs['envelope_code'], parse=False)
    require(helper['sha256'] == ENVELOPE_SHA256 and helper == deployment['evidence']['envelope_code'],
            'Unreviewed/different server envelope code')
    root = review['target_local_input_root'].rstrip('/')
    readback = readback_context(inputs['current_readback'], plan=plan, plan_digest=pd['sha256'],
                               review_digest=rd['sha256'], target_root=root, now=now)
    after, ad = observation(inputs["after_canary"], phase="after_canary", plan=plan,
                            plan_digest=pd["sha256"], observer_digest=observer["sha256"],
                            now=timestamp(readback['payload']['captured_at']), materialization=inputs["probe_materialization"])
    env, env_desc, (a, b) = server_envelope(inputs['server_envelopes']['after_canary'], role='observer',
        phase='after_canary', plan=plan, plan_digest=pd['sha256'], review_digest=rd['sha256'],
        target_root=root, envelope_digest=helper['sha256'], readback=readback)
    require(a <= timestamp(after['started_at']) <= timestamp(after['finished_at']) <= b,
            'Observation outside server process envelope')
    readback_file(readback, ad, env['argv'][-1])
    after_times, after_transport = observer_transport(inputs['observer_executions']['after_canary'], env, now=now)
    prior_env, _ = bound(deployment['evidence']['server_envelopes']['after_deploy']['final'])
    require(prior_env['boot_id'] == env['boot_id'], 'Server boot changed since deployment')
    clock_interval(prior_env['finished_clock'], env['started_clock'])
    prior_times, prior_transport = observer_transport(deployment['evidence']['observer_executions']['after_deploy'], prior_env, now=now)
    canary_execution, cd = bound(inputs['canary_execution'])
    require(canary_execution['schema'] == 'costflow.local_canary_execution.v1'
            and canary_execution['producer'] == 'actual_process_supervisor'
            and canary_execution['synthetic'] is False and canary_execution['canary'] == descriptor(cp),
            'Canary local execution binding mismatch; observation predates canary')
    canary_start, canary_end = successful_local(canary_execution, now=now)
    prior, _ = bound(deployment["evidence"]["after"])
    require(prior_times[1] <= canary_start <= timestamp(canary['verified_at']) <= canary_end <= after_times[0]
            and after_times[1] <= interval(readback['execution'])[0],
            "Floor observation predates canary")
    require(all(after["services"][n]["id"] == prior["services"][n]["id"] for n in (API, WORKER, GATEWAY)),
            "Service replaced since deployment")
    return {"schema": "costflow.product_recovery_floor.v1", "ready": True,
            "terminal_status": "passed", "release_version": "2.4.26", "binding": prepared["binding"],
            "asset_set_sha256": prepared["asset_set_sha256"], "mode": "retained_compatible_floor",
            "before": "2.4.0", "requested": "2.4.0", "remote_env_readback": "2.4.0",
            "business_api_readback": "2.4.0", "remote_writes": False, "service_restart_readback": False,
            "verified_after_canary": True, "verified_at": after["captured_at"],
            "feed_sha256": prepared["feed"]["sha256"], "deployment_evidence": prepared["evidence"]["deploy"],
            "post_promotion_canary": descriptor(cp), "server_image": CANDIDATE,
            "observation": ad, "observer_code": observer, "envelope_code": helper,
            "server_envelope": env_desc, "current_readback": readback['descriptor'],
            "observer_execution": after_transport, "prior_observer_execution": prior_transport,
            "canary_execution": cd}


def write_new(path, payload):
    with Path(path).open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, indent=2)
        handle.write("\n")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage", choices=("deploy-smoke", "floor"))
    p.add_argument("--inputs", type=Path, required=True)
    p.add_argument("--inputs-sha256", required=True)
    p.add_argument("--output-dir", type=Path, required=True)
    a = p.parse_args()
    inputs, _ = bound({"path": str(a.inputs), "sha256": a.inputs_sha256})
    require(not a.output_dir.exists(), "Output directory exists; reconcile, do not overwrite")
    if a.stage == "deploy-smoke":
        deploy, smoke = prepare_receipts(inputs)
        a.output_dir.mkdir()
        for name, payload in (("deploy", deploy), ("smoke", smoke)):
            path = a.output_dir / (name + ".json")
            write_new(path, payload)
            tail._validate_phase(path, phase=name, binding=deploy["binding"],
                                 asset_set_sha256=deploy["asset_set_sha256"])
    else:
        floor = prepare_floor(inputs)
        a.output_dir.mkdir()
        path = a.output_dir / "floor.json"
        write_new(path, floor)
        tail._validate_floor(path, prepared=tail.load_prepared_manifest(Path(inputs["prepared_manifest"])),
                             canary_path=Path(inputs["canary"]))


if __name__ == "__main__":
    main()
